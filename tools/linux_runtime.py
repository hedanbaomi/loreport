"""Pin a relocatable Linux x86-64 CPython and retain its upstream license set."""
import io
import sys
import tarfile
from pathlib import PurePosixPath
from zipfile import ZipFile

from tools.windows_runtime import ARTIFACTS as WINDOWS_ARTIFACTS, _verified_bytes

BASE = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
NAME = "cpython-3.14.11%2B20261215-x86_64-unknown-linux-gnu-"
# Digests published on the upstream release and on PyPI for the matching wheel.
ARTIFACTS = (
    (BASE + NAME + "install_only_stripped.tar.gz",
     "af8720bd1e0d71d84f3da6cbf0d8ac93fc1bc381e868f173c880a3f134bd0b19"),
    # The stripped archive omits the licenses directory. Read it from the same full build.
    (BASE + NAME + "pgo%2Blto-full.tar.zst",
     "10dca0b1914c61388687fa58b5df47b9aed7ced8aa0738c19775577d65a8ea74"),
    ("https://files.pythonhosted.org/packages/1d/f2/"
     "1371707ce438ba9a43f9d24089828494ec6f9396e28cd7903aa704dd6306/"
     "pillow-13.0.0-cp314-cp314-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl",
     "e91c2b1cbeae768c98752e67e717e283d68dae45717b41f2d91eaee648e37b7d"),
    WINDOWS_ARTIFACTS[2],  # h11 is a platform-independent Python wheel.
)


def _runtime_file(name):
    if "__pycache__" in PurePosixPath(name).parts or name.endswith((".pyc", ".pyo")):
        return False
    if name in {"bin/python3.14", "lib/libpython3.14.so.1.0", "lib/libncursesw.so.6", "lib/libpython3.so"}:
        return True
    prefix = "lib/python3.14/"
    if not name.startswith(prefix):
        return False
    relative = name[len(prefix):]
    return not relative.startswith((
        "site-packages/", "config-", "ensurepip/", "tkinter/", "idlelib/", "turtledemo/",
        "test/", "venv/", "dbm/", "lib-dynload/_dbm.", "lib-dynload/_tkinter.",
    ))


def build_linux(cache):
    if sys.version_info < (3, 14):
        raise RuntimeError("构建 Linux 离线版需要 Python 3.14+ 读取上游许可文件")
    cache.mkdir(parents=True, exist_ok=True)
    files = {}
    for index, (url, digest) in enumerate(ARTIFACTS):
        stream = io.BytesIO(_verified_bytes(cache, url, digest))
        if index < 2:
            with tarfile.open(fileobj=stream, mode="r|gz" if index == 0 else "r|zst") as src:
                for item in src:
                    if not item.isfile() or not item.name.startswith("python/"):
                        continue
                    name = item.name[7:]
                    include = _runtime_file(name) if index == 0 else name.startswith("licenses/LICENSE.")
                    if include:
                        files[name] = src.extractfile(item).read()
        else:
            with ZipFile(stream) as wheel:
                for item in wheel.infolist():
                    if not item.is_dir():
                        files["lib/python3.14/site-packages/" + item.filename] = wheel.read(item)
    if not {"bin/python3.14", "lib/libpython3.14.so.1.0", "lib/python3.14/LICENSE.txt",
            "licenses/LICENSE.cpython.txt", "licenses/LICENSE.openssl-3.txt"}.issubset(files):
        raise ValueError("缺少 Linux 运行文件或许可声明")
    if any(PurePosixPath(n).is_absolute() or ".." in PurePosixPath(n).parts for n in files):
        raise ValueError("Linux 运行文件路径不正确")
    # Keep the bootstrap path stable when CPython changes minor versions.
    files["bin/python3"] = files.pop("bin/python3.14")
    files["SOURCES.txt"] = (
        "CPython 3.14.11, python-build-standalone 20261215, Pillow 13.0.0, h11 0.16.0\n"
        "Runtime subset without pip, build tools or GUI support. Licenses from the matching full archive.\n"
        + "".join(f"{h}  {u}\n" for u, h in ARTIFACTS)
    ).encode("ascii")
    return {"runtime/" + path: body for path, body in files.items()}
