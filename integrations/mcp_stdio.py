"""MCP stdio endpoint for a single seat's local BYOH file exchange."""

import argparse
import json
import math
import os
import re
import stat
import sys
import tempfile
import time
from pathlib import Path


VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
TURN_KEY = re.compile(r"[0-9a-f]{64}")
MEMORY_ENTRIES = {
    "type": "array",
    "maxItems": 20,
    "items": {
        "type": "object",
        "properties": {
            "text": {"type": "string", "minLength": 1, "maxLength": 4000},
            "event": {
                "type": ["string", "integer"],
                "description": "ID of a visible source event",
            },
        },
        "required": ["text", "event"],
        "additionalProperties": False,
    },
}
TOOLS = [
    {
        "name": "next_turn",
        "description": "Read the pending step and the seat's context. The previous step's referee results are in job.action_receipts.",
        "inputSchema": {
            "type": "object",
            "properties": {"wait": {"type": "integer", "minimum": 0, "maximum": 30}},
            "additionalProperties": False,
        },
    },
    {
        "name": "reply",
        "description": "Answer the active step by its returned key. Set continue to read the referee's results before your final reply.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                "text": {"type": "string", "minLength": 1, "maxLength": 16000},
                "intents": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "properties": {
                            "op": {"type": "string"},
                            "data": {"type": "object"},
                        },
                        "required": ["op", "data"],
                    },
                },
                "continue": {"type": "boolean"},
                "aside": {
                    "type": "string",
                    "maxLength": 1000,
                    "description": "Optional out-of-character remark rendered in parentheses",
                },
                "memory": {
                    "type": "object",
                    "properties": {
                        "campaign": MEMORY_ENTRIES,
                        "persona": MEMORY_ENTRIES,
                    },
                    "additionalProperties": False,
                },
            },
            "required": ["key", "text"],
            "additionalProperties": False,
        },
    },
]


def regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    reparse = getattr(info, "st_file_attributes", 0) & getattr(
        stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400
    )
    return stat.S_ISREG(info.st_mode) and not reparse and info.st_nlink == 1


def active(directory):
    manifest = directory / "active.json"
    if not regular(manifest):
        return []
    try:
        document = json.loads(manifest.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if not isinstance(document, dict):
        raise ValueError("invalid active manifest")
    if "expires" in document:
        expires = document["expires"]
        if (
            type(expires) not in (int, float)
            or expires <= time.time()
            or (type(expires) is float and not math.isfinite(expires))
        ):
            return []
    keys = document.get("active", [])
    if not isinstance(keys, list):
        raise ValueError("invalid active manifest")
    return [k for k in keys if isinstance(k, str) and TURN_KEY.fullmatch(k)]


def tool(directory, name, args):
    if not isinstance(args, dict):
        raise ValueError("tool arguments must be an object")
    if name == "next_turn":
        wait = args.get("wait", 0)
        if type(wait) is not int or not 0 <= wait <= 30 or set(args) - {"wait"}:
            raise ValueError("wait must be an integer from 0 to 30")
        until = time.monotonic() + wait
        while True:
            for key in active(directory):
                path = directory / (key + ".request.json")
                response = directory / (key + ".response.json")
                if not regular(path) or response.exists():
                    continue
                try:
                    value = json.loads(path.read_text(encoding="utf-8"))
                except FileNotFoundError:
                    continue
                if key not in active(directory) or response.exists():
                    continue
                return {
                    "key": key,
                    "job": value["job"],
                    "context": value.get("context", {}),
                }
            if time.monotonic() >= until:
                return {"waiting": True}
            time.sleep(0.25)
    if name != "reply":
        raise ValueError("unknown tool")
    key = args.get("key")
    if not isinstance(key, str) or not TURN_KEY.fullmatch(key):
        raise ValueError("invalid turn key")
    req = directory / (key + ".request.json")
    dest = directory / (key + ".response.json")
    if key not in active(directory) or not regular(req):
        raise ValueError("turn not active")
    text = args.get("text")
    intents = args.get("intents", [])
    if (
        set(args) - {"key", "text", "intents", "memory", "continue", "aside"}
        or not isinstance(text, str)
        or not text.strip()
        or len(text) > 16000
        or not isinstance(intents, list)
        or len(intents) > 20
    ):
        raise ValueError("invalid response")
    if any(
        not isinstance(intent, dict)
        or not isinstance(intent.get("op"), str)
        or not isinstance(intent.get("data"), dict)
        for intent in intents
    ):
        raise ValueError("invalid intent")
    result = {"text": text, "intents": intents}
    if "aside" in args:
        if not isinstance(args["aside"], str) or len(args["aside"]) > 1000:
            raise ValueError("invalid out-of-character remark")
        result["aside"] = args["aside"]
    if "continue" in args:
        if type(args["continue"]) is not bool:
            raise ValueError("continue must be a boolean")
        result["continue"] = args["continue"]
    if "memory" in args:
        memory = args["memory"]
        if not isinstance(memory, dict) or set(memory) - {"campaign", "persona"}:
            raise ValueError("invalid memory proposal")
        for entries in memory.values():
            if not isinstance(entries, list) or len(entries) > 20:
                raise ValueError("invalid memory entries")
            for entry in entries:
                if (
                    not isinstance(entry, dict)
                    or set(entry) != {"text", "event"}
                    or not isinstance(entry["text"], str)
                    or not entry["text"].strip()
                    or len(entry["text"]) > 4000
                    or type(entry["event"]) not in (str, int)
                    or not 0 < len(str(entry["event"])) <= 200
                ):
                    raise ValueError("invalid memory entry")
        result["memory"] = memory
    if dest.exists():
        if regular(dest) and json.loads(dest.read_text(encoding="utf-8")) == result:
            return {"queued": True}
        raise ValueError("turn already answered")
    fd, tempname = tempfile.mkstemp(dir=directory, prefix=".mcp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(result, out, ensure_ascii=False)
        if key not in active(directory) or not regular(req):
            raise ValueError("turn not active")
        os.link(tempname, dest)
    finally:
        os.unlink(tempname)
    return {"queued": True}


def serve(directory, source, sink):
    initialized = False
    for raw in source:
        message = {}
        try:
            message = json.loads(raw)
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise ValueError("invalid JSON-RPC request")
            if "id" not in message:
                continue
            method = message.get("method")
            params = message.get("params", {})
            if not isinstance(params, dict):
                raise ValueError("params must be an object")
            if method == "initialize":
                requested = params.get("protocolVersion")
                result = {
                    "protocolVersion": requested
                    if requested in VERSIONS
                    else VERSIONS[0],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "byoh-seat", "version": "1.0.0"},
                }
                initialized = True
            elif method == "ping":
                result = {}
            elif initialized and method == "tools/list":
                result = {"tools": TOOLS}
            elif initialized and method == "tools/call":
                try:
                    answer = tool(
                        directory, params.get("name"), params.get("arguments", {})
                    )
                    result = {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(answer, ensure_ascii=False),
                            }
                        ]
                    }
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    result = {
                        "isError": True,
                        "content": [{"type": "text", "text": str(exc)}],
                    }
            else:
                raise LookupError("method not found")
            response = {"jsonrpc": "2.0", "id": message["id"], "result": result}
        except json.JSONDecodeError:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "invalid JSON"},
            }
        except (ValueError, LookupError, TypeError) as exc:
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id") if isinstance(message, dict) else None,
                "error": {
                    "code": -32601 if isinstance(exc, LookupError) else -32600,
                    "message": str(exc),
                },
            }
        sink.write(json.dumps(response, ensure_ascii=True) + "\n")
        sink.flush()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="BYOH 席位 MCP stdio 接入")
    p.add_argument("--exchange", required=True, type=Path)
    args = p.parse_args()
    directory = args.exchange.resolve(strict=True)
    if not directory.is_dir():
        p.error("exchange must be an existing private seat directory")
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    serve(directory, sys.stdin, sys.stdout)
