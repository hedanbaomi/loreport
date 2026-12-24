"""Build an isolated 64-bit Windows runtime without pip or host site packages."""

import hashlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

# SHA-256 from https://www.python.org/downloads/release/python-31411/
# and https://pypi.org/pypi/{project}/{version}/json (urls[].digests.sha256).
ARTIFACTS = (
    (
        "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
        "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964",
    ),
    (
        "https://files.pythonhosted.org/packages/50/e2/"
        "7ad17747517e4c813dca78257d6bb593466f8231baf1384bc98d92745edb/"
        "pillow-13.0.0-cp314-cp314-win_amd64.whl",
        "f7cbb7a64e7ec664775195e4f81923bc8a93d9451b963f844e59118f63147a7a",
    ),
    (
        "https://files.pythonhosted.org/packages/04/4b/"
        "29cac41a4d98d144bf5f6d33995617b185d14b22401f75ca86f384e87ff1/"
        "h11-0.16.0-py3-none-any.whl",
        "63cf8bbe7522de3bf65932fda1d9c2772064ffb3dae62d55932da54b31cb6c86",
    ),
)


def _verified_bytes(cache: Path, url: str, digest: str) -> bytes:
    path = cache / url.rsplit("/", 1)[1]
    cached = path.exists()
    if cached:
        data = path.read_bytes()
    else:
        with urlopen(url, timeout=60) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"SHA-256 mismatch for {path.name} ({'cache' if cached else 'download'})")
    if not cached:
        with TemporaryDirectory(dir=cache) as temp:
            part = Path(temp) / path.name
            part.write_bytes(data)
            part.replace(path)
    return data


def build_runtime(target: Path, cache: Path) -> None:
    """Populate a new or empty runtime next to server.py, reusing verified archives."""
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"Runtime directory must be empty: {target}")
    cache.mkdir(parents=True, exist_ok=True)
    archives = [_verified_bytes(cache, url, digest) for url, digest in ARTIFACTS]
    target.mkdir(parents=True, exist_ok=True)
    for data in archives:
        # These pinned wheels install at the archive root. Keep all dist-info licenses.
        with ZipFile(io.BytesIO(data)) as archive:
            archive.extractall(target)
    (target / "python314._pth").write_bytes(b"python314.zip\n.\n..\n")
    (target / "SOURCES.txt").write_bytes(
        "".join(f"{digest}  {url}\n" for url, digest in ARTIFACTS).encode("ascii")
    )
