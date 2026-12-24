"""Public release metadata shared by the server watcher and local package manager.

Source deployments have no marker. Only the offline packager writes one.
All upstream names and download paths are derived here, never supplied by a client.
"""
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

REPOSITORY = "https://github.com/hedanbaomi/loreport"
LATEST = "https://api.github.com/repos/hedanbaomi/loreport/releases/latest"
WINDOWS = "Loreport-Windows-x64.zip"
SERVER = "Loreport-Server.tar.gz"
LINUX = "Loreport-Linux-x64.tar.gz"
ASSETS = (WINDOWS, LINUX, SERVER)
MARKER = "loreport-release.json"
MAX_METADATA = 2 * 1024 * 1024
MAX_ASSET = 256 * 1024 * 1024


def version_key(tag):
    if not isinstance(tag, str) or not re.fullmatch(r"v(?:0|[1-9][0-9]{0,7})(?:\.(?:0|[1-9][0-9]{0,7})){2}", tag):
        raise ValueError("正式版本号应为 v主版本.次版本.修订号")
    return tuple(int(v) for v in tag[1:].split("."))


def page_url(tag):
    version_key(tag)
    return f"{REPOSITORY}/releases/tag/{tag}"


def asset_url(tag, asset):
    version_key(tag)
    if asset not in ASSETS:
        raise ValueError("未知的安装包类型")
    return f"{REPOSITORY}/releases/download/{tag}/{asset}"


def current_bytes(tag, asset):
    # FINDSTR /X in the Windows launcher requires a CRLF-terminated line.
    asset_url(tag, asset)
    return tag.encode("ascii") + (bytes((13, 10)) if asset == WINDOWS else bytes((10,)))


def read_install(root=Path(__file__).resolve().parent):
    path = Path(root) / MARKER
    if path.is_symlink():
        raise ValueError("安装包标记无效")
    try:
        with path.open("rb") as source:
            raw = source.read(2049)
    except FileNotFoundError:
        return None
    try:
        if len(raw) > 2048:
            raise ValueError()
        info = json.loads(raw.decode("utf8"))
        if not isinstance(info, dict) or info.keys() != {"format", "tag", "revision", "asset"}:
            raise ValueError()
        if type(info["format"]) is not int or info["format"] != 1:
            raise ValueError()
        if not re.fullmatch("[a-f0-9]{40}", info["revision"]):
            raise ValueError()
        asset_url(info["tag"], info["asset"])
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("安装包标记无效，请重新下载完整发布包") from exc
    return info


class _FixedAPI(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _validated(data, asset):
    if not isinstance(data, dict) or data.get("draft") is not False or data.get("prerelease") is not False:
        raise ValueError("未收到正式版信息")
    tag = data.get("tag_name")
    expected = asset_url(tag, asset)
    files = data.get("assets")
    if not isinstance(files, list):
        raise ValueError("缺少发布文件列表")
    matches = [f for f in files if isinstance(f, dict) and f.get("name") == asset]
    if len(matches) != 1:
        raise ValueError("未找到唯一匹配的发布包")
    item = matches[0]
    size = item.get("size")
    digest = item.get("digest")
    if (item.get("state") != "uploaded" or item.get("browser_download_url") != expected
            or type(size) is not int or not 1 <= size <= MAX_ASSET
            or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
        raise ValueError("发布包来源、大小或摘要无效")
    return {"tag": tag, "url": expected, "size": size, "sha256": digest[7:]}


def fetch_latest(asset, etag=""):
    if asset not in ASSETS:
        raise ValueError("未知的安装包类型")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Loreport-Releases/1.0"}
    tag_pattern = r'(?:W/)?"[A-Za-z0-9._:-]{1,128}"'
    if etag and re.fullmatch(tag_pattern, etag):
        headers["If-None-Match"] = etag
    req = urllib.request.Request(LATEST, headers=headers)
    try:
        response = urllib.request.build_opener(_FixedAPI()).open(req, timeout=8)
    except urllib.error.HTTPError as exc:
        with exc:
            if exc.code == 304 and "If-None-Match" in headers and exc.geturl() == LATEST:
                return None, etag
            raise
    with response:
        if (response.status != 200 or response.geturl() != LATEST
                or response.headers.get_content_type() != "application/json"):
            raise ValueError("未识别的 GitHub 发布信息")
        raw = response.read(MAX_METADATA + 1)
        if len(raw) > MAX_METADATA:
            raise ValueError("发布信息超过大小限制")
        new_tag = response.headers.get("ETag", "")
    return _validated(json.loads(raw.decode("utf8")), asset), new_tag if re.fullmatch(tag_pattern, new_tag) else ""
