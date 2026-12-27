"""Local input/output and unambiguous object selection."""
import json
import os
from pathlib import Path
import sys
import tempfile

from .errors import CLIError


def add_payload(parser):
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--data", help="JSON 对象")
    source.add_argument("--data-file", "--json-file", dest="data_file", metavar="FILE", help="UTF-8 JSON 文件")
    source.add_argument("--data-stdin", "--stdin", dest="data_stdin", action="store_true", help="从 stdin 读取 JSON 对象")


def read_text(filename):
    try:
        return Path(filename).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise CLIError("无法读取 UTF-8 输入文件", 2) from exc


def payload(args):
    raw = getattr(args, "data", None)
    if getattr(args, "data_file", None):
        raw = read_text(args.data_file)
    if getattr(args, "data_stdin", False):
        raw = sys.stdin.read().removeprefix("\ufeff")
    if raw is None:
        return {}
    try:
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError()
        json.dumps(value, allow_nan=False)
    except (ValueError, RecursionError) as exc:
        raise CLIError("输入必须是合法的 JSON 对象", 2) from exc
    return value


def atomic_write(path, data):
    target = Path(path)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".loreport-", delete=False) as out:
            tmp = Path(out.name)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, target)
    except OSError as exc:
        raise CLIError("无法原子写入输出文件", 2) from exc
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def select(items, ref, label):
    if not ref:
        raise CLIError(f"请指定{label}", 2)
    for item in items:
        if item["id"] == ref:
            return item
    matches = [item for item in items if item.get("name") == ref]
    if len(matches) == 1:
        return matches[0]
    if matches:
        ids = ", ".join(item["id"] for item in matches)
        raise CLIError(f"{label}重名，请使用候选 ID：{ids}", 2)
    raise CLIError(f"当前账号没有匹配的{label}", 2)


def optional_room(p):
    p.add_argument("room_arg", nargs="?", metavar="ROOM", help="房间 ID 或唯一名称；默认使用 --room 或 use 选择的房间")


def input_text(value, stdin):
    if stdin and value is not None:
        raise CLIError("正文和 --stdin 只能指定一项", 2)
    text = sys.stdin.read() if stdin else value
    if not text or not text.strip():
        raise CLIError("请提供正文或从 stdin 输入", 2)
    return text
