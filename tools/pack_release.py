"""Build release archives from one pinned Git commit, never from live data."""
import argparse
import gzip
import hashlib
import io
import json
import re
import shlex
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release_info as releases
from tools.windows_runtime import build_runtime
from tools.linux_runtime import build_linux

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = "tools/release/"
INTRO = "README.txt"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def source_at(ref):
    revision = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("无法确定提交号")
    snapshot = git("-c", "core.autocrlf=false", "archive", "--format=tar", revision)
    with tarfile.open(fileobj=io.BytesIO(snapshot)) as src:
        files = {m.name: src.extractfile(m).read() for m in src if m.isfile()}
    for name in ("tools/pack_release.py", "tools/windows_runtime.py", "tools/linux_runtime.py", "release_info.py"):
        local = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
        if files.get(name) != local:
            raise ValueError(f"请先检出与目标提交一致的打包工具 {name}")
    return revision, files


def runtime_files(files):
    """Reuse explicit Docker inputs. Only the tracked static web tree is recursive."""
    names = {"LICENSE"}
    for line in files["Dockerfile"].decode().splitlines():
        if not line.startswith("COPY "):
            continue
        for item in shlex.split(line)[1:-1]:
            if item == "web":
                names.update(n for n in files if n.startswith("web/"))
            else:
                names.add(item)
    for name in names:
        path = Path(name)
        if (path.is_absolute() or ".." in path.parts or path.name.startswith(".")
                or name.startswith(("data/", "tests/", "evidence/"))
                or path.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".pem", ".key", ".log", ".deployer", ".pyc", ".pyo"}
                or name.endswith(".updates.json")):
            raise ValueError(f"不打包本地文件 {name}")
    result = {n: files[n] for n in sorted(names)}
    result["manager.py"] = files[TEMPLATES + "manager.py"]
    return result


def encoded(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf8")


def batch(text):
    return text.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii")


def contents(files, revision, tag, asset, cache):
    releases.asset_url(tag, asset)
    app = runtime_files(files)
    app[releases.MARKER] = encoded({"tag": tag, "revision": revision, "asset": asset, "format": 1})
    app["SOURCE.txt"] = (f"GNU AGPL-3.0\n{releases.REPOSITORY}/tree/{revision}\n"
                         f"{releases.REPOSITORY}/archive/{revision}.tar.gz\n").encode("ascii")
    root = {"CURRENT": releases.current_bytes(tag, asset)}
    if asset == releases.WINDOWS:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "runtime"
            build_runtime(target, cache)
            for p in target.rglob("*"):
                if p.is_file():
                    app["runtime/" + p.relative_to(target).as_posix()] = p.read_bytes()
        root["loreport.cmd"] = batch(files[TEMPLATES + "loreport.cmd"].decode("ascii"))
        for name, cmd in (("Start.cmd", "start --open-browser"), ("Update.cmd", "update")):
            wait = "pause" if name == "Update.cmd" else "if errorlevel 1 pause"
            root[name] = batch('@echo off\nsetlocal DisableDelayedExpansion\npushd "%~dp0" || exit /b 1\n'
                               f'call loreport.cmd {cmd}\n{wait}\npopd\n')
        doc = "windows.txt"
    elif asset == releases.LINUX:
        root["loreport"] = files[TEMPLATES + "loreport"]
        app.update(build_linux(cache))
        doc = "linux.txt"
    else:
        root["loreport"] = files[TEMPLATES + "loreport"]
        app["docker_backup.py"] = files[TEMPLATES + "docker_backup.py"]
        app["compose.yaml"] = files[TEMPLATES + "compose.yaml"].replace(b"@TAG@", tag.encode("ascii"))
        app[".dockerignore"] = files[".dockerignore"].rstrip() + b"\n!loreport-release.json\n!LICENSE\n!SOURCE.txt\n"
        docker = files["Dockerfile"]
        if docker.count(b"COPY web ./web\n") != 1:
            raise ValueError("Dockerfile 入口已变更，请核对发布清单")
        app["Dockerfile"] = docker.replace(
            b"COPY web ./web\n",
            b"COPY web ./web\nCOPY loreport-release.json LICENSE SOURCE.txt ./\n"
            b"RUN chmod -R a+rX /app/web\n",
        )
        doc = "server.txt"
    root[INTRO] = (files[TEMPLATES + doc].decode("utf8").replace("@TAG@", tag)
                   .replace("@REVISION@", revision)).encode("utf-8-sig")
    app["package-files.json"] = encoded({name: digest(body) for name, body in app.items()})
    root.update({f"versions/{tag}/{name}": data for name, data in app.items()})
    return {"Loreport/" + name: body for name, body in root.items()}


def make_archive(entries, asset, dest):
    """Write only regular files, in stable order with deterministic timestamps."""
    if asset == releases.WINDOWS:
        with ZipFile(dest, "w", compression=ZIP_DEFLATED, compresslevel=9) as z:
            for name, body in sorted(entries.items()):
                info = ZipInfo(name)
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                z.writestr(info, body, compress_type=ZIP_DEFLATED, compresslevel=9)
        with ZipFile(dest) as z:
            if z.testzip() or len(z.namelist()) != len(entries):
                raise ValueError("Windows 归档校验失败")
    else:
        with dest.open("wb") as output:
            with gzip.GzipFile(fileobj=output, mode="wb", filename="", mtime=0) as gz:
                with tarfile.open(fileobj=gz, mode="w|", format=tarfile.PAX_FORMAT) as tar:
                    for name, body in sorted(entries.items()):
                        item = tarfile.TarInfo(name)
                        item.mode = 0o755 if name == "Loreport/loreport" or name.endswith("/runtime/bin/python3") else 0o644
                        item.size = len(body)
                        tar.addfile(item, io.BytesIO(body))
        with tarfile.open(dest, "r|gz") as tar:
            for item in tar:
                if tar.extractfile(item).read() != entries[item.name]:
                    raise ValueError("服务器归档校验失败")
    if not 0 < dest.stat().st_size <= releases.MAX_ASSET:
        raise ValueError("发布包超出大小限制")


def build(ref, tag, out, cache, assets=releases.ASSETS):
    releases.version_key(tag)
    revision, files = source_at(ref)
    out.mkdir(parents=True, exist_ok=True)
    wanted = [*assets, "SHA256SUMS"]
    if any((out / name).exists() for name in wanted):
        raise FileExistsError("输出目录里已有发布包，请使用新目录")
    print(f"Building {tag} from {revision}", flush=True)
    with tempfile.TemporaryDirectory(dir=out) as temp:
        folder = Path(temp)
        lines = []
        for asset in assets:
            entries = contents(files, revision, tag, asset, cache)
            dest = folder / asset
            make_archive(entries, asset, dest)
            lines.append(f"{digest(dest.read_bytes())}  {asset}\n")
            print(asset, len(entries), "files", dest.stat().st_size, "bytes", flush=True)
        (folder / "SHA256SUMS").write_bytes("".join(lines).encode("ascii"))
        for name in wanted:
            (folder / name).replace(out / name)
    print("".join(lines), end="")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ref", default="HEAD", help="要发布的 Git 提交")
    ap.add_argument("--tag", required=True, help="正式标签，例如 v0.1.0")
    ap.add_argument("--output", required=True, type=Path, help="发布文件的输出目录")
    ap.add_argument("--cache", type=Path, default=Path.home() / ".cache/loreport-release",
                    help="经校验的运行依赖缓存")
    ap.add_argument("--server-only", action="store_true", help="只构建服务器包，不下载嵌入式运行环境")
    opts = ap.parse_args()
    build(opts.ref, opts.tag, opts.output, opts.cache, (releases.SERVER,) if opts.server_only else releases.ASSETS)
