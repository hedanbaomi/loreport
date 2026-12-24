"""Local commands shipped inside each release. No service endpoint installs code."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from contextlib import closing, contextmanager
from urllib.parse import urlsplit

import release_info as releases

APP = Path(__file__).resolve().parent
ROOT = APP.parent.parent
MANIFEST = "package-files.json"
MAX_UNPACKED = 512 * 1024 * 1024
MAX_ENTRIES = 5000
CDN = {"github.com", "release-assets.githubusercontent.com",
       "objects.githubusercontent.com", "github-releases.githubusercontent.com"}


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _join(root, name):
    # Both release formats must produce ordinary portable filenames.
    if chr(92) in name:
        raise ValueError("发布文件名不允许反斜杠")
    for part in name.split("/"):
        if (not part or part in (".", "..") or part.endswith((" ", "."))
                or re.search(r'[\x00-\x1f<>:"\|?*]', part)
                or re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", part.split(".")[0], re.I)):
            raise ValueError("发布包包含不支持的文件名")
    return root.joinpath(*name.split("/"))


def verify(app, expected=None):
    info = releases.read_install(app)
    if not info or (expected and any(info[k] != v for k, v in expected.items())):
        raise ValueError("请从官方发布包启动，版本或平台不匹配")
    if (app / MANIFEST).is_symlink():
        raise ValueError("发布包校验清单无效")
    files = json.loads((app / MANIFEST).read_text(encoding="utf8"))
    required = {"server.py", "admin.py", "manager.py", "release_info.py", releases.MARKER,
                "web/v3/index.html", "LICENSE"}
    if info["asset"] == releases.WINDOWS:
        required.add("runtime/python.exe")
    elif info["asset"] == releases.LINUX:
        required.add("runtime/bin/python3")
    else:
        required.update({"Dockerfile", "compose.yaml", "requirements.txt"})
    if not isinstance(files, dict) or not required.issubset(files):
        raise ValueError("发布包缺少必要文件")
    for name, digest in files.items():
        path = _join(app, name)
        if not path.is_file() or path.is_symlink() or sha(path) != digest:
            raise ValueError(f"程序文件已更改或缺失，保留原安装。请通过源码合并定制内容。文件 {name}")
    for path in app.rglob("*"):
        name = path.relative_to(app).as_posix()
        if path.is_symlink() or (path.is_file() and name != MANIFEST and name not in files
                                and not (path.suffix == ".pyc" and "__pycache__" in path.parts)):
            raise ValueError(f"检测到额外的程序文件，请先核对定制内容。文件 {name}")
    return info


@contextmanager
def exclusive(root, *, management=False):
    # Use OS locks so crashes don't leave a stale "running" marker.
    # Local admin commands may coexist with the server. Updates need both locks.
    name = ".loreport-admin.lock" if management else ".loreport.lock"
    with (root / name).open("a+b") as lock:
        if not lock.tell():
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            message = "正在管理账号或更新幕间，请稍后重试。" if management else "正在运行或更新幕间。请先停止本机服务后重试。"
            raise RuntimeError(message) from exc
        yield


class _Downloads(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.scheme != "https" or parsed.netloc.lower() not in CDN:
            raise ValueError("发布附件重定向到了未知地址")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(meta, path):
    req = urllib.request.Request(meta["url"], headers={"User-Agent": "Loreport-Installer/1.0"})
    opener = urllib.request.build_opener(_Downloads())
    size = 0
    digest = hashlib.sha256()
    with opener.open(req, timeout=60) as response, path.open("xb") as out:
        if response.status != 200:
            raise ValueError("GitHub 未返回完整发布包")
        while block := response.read(512 * 1024):
            size += len(block)
            if size > meta["size"] or size > releases.MAX_ASSET:
                raise ValueError("发布包大小不符")
            digest.update(block)
            out.write(block)
    if size != meta["size"] or digest.hexdigest() != meta["sha256"]:
        raise ValueError("发布包长度或 SHA-256 校验失败")


def unpack(archive, target, tag, asset):
    """Only prepare the version subtree. Never extract over data or the launcher."""
    prefix = f"Loreport/versions/{tag}/"
    names = set()
    used = 0

    def store(name, size, reader):
        nonlocal used
        used += size
        folded = name.casefold()
        if (size < 0 or used > MAX_UNPACKED or len(names) >= MAX_ENTRIES or folded in names):
            raise ValueError("发布包包含重复文件或解压后过大")
        names.add(folded)
        _join(target, name)
        if not name.startswith(prefix):
            if name.startswith("Loreport/versions/"):
                raise ValueError("附件内的程序版本不一致")
            return
        path = _join(target, name[len(prefix):])
        path.parent.mkdir(exist_ok=True, parents=True)
        with path.open("xb") as dst:
            shutil.copyfileobj(reader, dst)
        if path.stat().st_size != size:
            raise ValueError("附件内文件大小不符")

    if asset == releases.WINDOWS:
        with zipfile.ZipFile(archive) as z:
            for f in z.infolist():
                if f.is_dir() or stat.S_IFMT(f.external_attr >> 16) not in (0, stat.S_IFREG):
                    raise ValueError("不支持的 ZIP 条目")
                with z.open(f) as stream:
                    store(f.filename, f.file_size, stream)
    elif asset in (releases.SERVER, releases.LINUX):
        with tarfile.open(archive, "r|gz") as t:
            for f in t:
                if not f.isfile() or f.issparse():
                    raise ValueError("不支持的 tar 条目")
                with t.extractfile(f) as stream:
                    store(f.name, f.size, stream)
    else:
        raise ValueError("未知的安装包类型")
    info = verify(target, {"tag": tag, "asset": asset})
    if asset == releases.LINUX:
        (target / "runtime/bin/python3").chmod(0o755)
    return info


def backup(db, folder):
    if not db.is_file():
        return None
    folder.mkdir(exist_ok=True, parents=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=folder, prefix=time.strftime("%Y%m%d-%H%M%S-"),
                                     suffix=".partial", delete=False) as f:
        path = Path(f.name)
    try:
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as live:
            with closing(sqlite3.connect(path)) as snap:
                live.backup(snap)
                snap.execute("PRAGMA journal_mode=DELETE")
                if snap.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("数据库备份完整性检查失败，未切换程序版本")
        handoff = path.with_suffix(".sqlite3")
        path.replace(handoff)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    print(f"已备份数据库 {handoff}")
    return handoff


def update(root, app, check_only=False):
    info = releases.read_install(app)
    if not info:
        raise ValueError("源码安装请通过源码更新")
    active = root / "CURRENT"
    if active.is_symlink() or active.read_text("ascii").strip() != info["tag"]:
        raise ValueError("当前版本已经切换，请重新运行")
    versions = root / "versions"
    if versions.is_symlink() or app != versions / info["tag"]:
        raise ValueError("发布目录与版本标记不一致")
    verify(app)
    asset = info["asset"]
    print(f"已安装 {info['tag']}，正在检查 GitHub 正式版…", flush=True)
    meta, _ = releases.fetch_latest(asset)
    tag = meta["tag"]
    if releases.version_key(tag) <= releases.version_key(info["tag"]):
        print(f"暂无更新。GitHub 正式版为 {tag}。")
        return
    print(f"发现 {tag}  {meta['url']}", flush=True)
    if check_only:
        return
    destination = versions / tag
    expected = {"tag": tag, "asset": asset}
    with tempfile.TemporaryDirectory(dir=versions, prefix=".upgrade-") as tmp:
        staged = Path(tmp) / "payload"
        archive = Path(tmp) / asset
        download(meta, archive)
        unpack(archive, staged, tag, asset)
        if destination.is_symlink():
            raise ValueError("目标版本目录无效")
        if destination.exists():
            verify(destination, expected)
            if sha(destination / MANIFEST) != sha(staged / MANIFEST):
                raise ValueError("本机同名版本和正式版不一致，未覆盖")
        else:
            staged.rename(destination)
        backup(root / "data" / "byoh.sqlite3", root / "data" / "backups")
        tmp_marker = Path(tmp) / "current"
        tmp_marker.write_bytes(releases.current_bytes(tag, asset))
        os.replace(tmp_marker, active)
    print(f"已切换到 {tag}，旧版本仍在 versions 目录。请重新启动幕间。")
    if asset == releases.SERVER:
        print("使用 Docker 的站点请先备份数据卷，再执行 ./loreport docker up -d --build。")


def environment(root, app):
    """Prepare per-version dependencies outside the immutable program files."""
    env = root / "envs" / app.name
    if Path(sys.prefix).resolve() == env.resolve():
        return
    python = env / "bin/python"
    ready = env / ".ready"
    if not ready.is_file() or not python.is_file():
        with exclusive(root):
            print("首次启动，正在安装运行依赖…", flush=True)
            subprocess.run([sys.executable, "-m", "venv", str(env)], check=True)
            subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check",
                            "--only-binary=:all:", "-r", str(app / "requirements.txt")], check=True)
            ready.write_text(app.name, encoding="ascii")
    os.execv(python, [str(python), "-B", str(app / "manager.py"), *sys.argv[1:]])


def main(args):
    info = releases.read_install(APP)
    if not info or APP.name != info["tag"] or (ROOT / "CURRENT").read_text("ascii").strip() != APP.name:
        raise ValueError("请从发布包根目录启动当前版本")
    command, *params = args or ["start"]
    if command in ("help", "--help", "-h"):
        print("幕间", APP.name, "\nstart [服务参数]   admin [管理命令]   check   update   backup   verify   version")
        return
    if command in ("start", "admin"):
        if info["asset"] == releases.SERVER:
            environment(ROOT, APP)
        module = "server" if command == "start" else "admin"
        sys.argv = [module + ".py", "--db", str(ROOT / "data/byoh.sqlite3"), *params]
        with exclusive(ROOT, management=command == "admin"):
            if (ROOT / "CURRENT").read_text("ascii").strip() != APP.name:
                raise RuntimeError("版本已切换，请重新启动")
            runpy.run_module(module, run_name="__main__")
        return
    if params:
        raise ValueError("此命令不接受附加参数")
    if command == "version":
        print(f"Loreport {info['tag']} ({info['revision']})")
    elif command == "verify":
        verify(APP)
        print(f"{APP.name} 程序文件校验通过")
    elif command == "backup":
        if not backup(ROOT / "data/byoh.sqlite3", ROOT / "data/backups"):
            raise ValueError("当前目录没有原生安装的数据库。Docker 用户请备份数据卷。")
    elif command == "check":
        update(ROOT, APP, check_only=True)
    elif command == "update":
        with exclusive(ROOT), exclusive(ROOT, management=True):
            update(ROOT, APP)
    else:
        raise ValueError("命令无效，请使用 help 查看用法")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        print("已停止")
    except urllib.error.HTTPError as exc:
        sys.exit(f"GitHub 返回 HTTP {exc.code}，暂未更新。请稍后重试。")
    except (OSError, sqlite3.Error, ValueError, RuntimeError, tarfile.TarError, zipfile.BadZipFile,
            http.client.HTTPException, subprocess.CalledProcessError, RecursionError) as exc:
        sys.exit(f"操作未完成。{exc}")
