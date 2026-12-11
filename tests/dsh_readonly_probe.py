"""Optional offline acceptance against an installed, supported DSH ACP package.

Run outside unittest discovery with local arguments::

    python -B -W default tests/dsh_readonly_probe.py --entry DSH_ENTRY --scratch-root SCRATCH_DIR

Requirements: Node, OpenSSL, Python 3.11+, a verified DSH rc.1 or rc.5
installation, and a writable local scratch root whose child directories are
not protected by the persona policy (Windows AppData/Temp is protected).
All models, cards, credentials and documents are synthetic. HTTPS is confined
to numeric loopback, and the generated CA is trusted only by the DSH child.
The temporary profile, certificate, local sessions and test data are removed.
This is an explicit acceptance probe and is not run by unittest discovery.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import dsh, persona  # noqa: E402

TOOL = "mcp__byoh__read_document"
DOCUMENT = "SYNTHETIC DOCUMENT CONTENT FOR OFFLINE ACCEPTANCE"
PRELUDE = "我先查阅一下附档。"
MISSING_REPLY = "无法读取 missing.md，先按主卡继续。"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--entry", required=True, type=Path, help="Official DSH lib/bin.js launcher"
    )
    parser.add_argument(
        "--scratch-root",
        required=True,
        type=Path,
        help="Writable, non-protected local directory",
    )
    args = parser.parse_args()
    node, openssl = shutil.which("node"), shutil.which("openssl")
    if (
        not node
        or not openssl
        or not args.entry.is_file()
        or not args.scratch_root.is_dir()
    ):
        parser.error(
            "Node, OpenSSL, the DSH launcher and an existing scratch root are required"
        )

    # Copy only platform essentials; all credential references and homes below
    # point to this test's own generated values and temporary directories.
    allowed = ("SystemRoot", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "TEMP", "TMP")
    child_env = {k: os.environ[k] for k in allowed if k in os.environ}
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    provider_id = "offline-" + secrets.token_hex(4)
    model_id = "test-" + secrets.token_hex(4)
    requests = []
    errors = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            try:
                length = int(self.headers["Content-Length"])
                if length > 2_000_000 or self.path != "/v1/chat/completions":
                    raise ValueError("Unexpected request")
                data = json.loads(self.rfile.read(length))
                messages = data.get("messages", [])
                names = [
                    item.get("function", {}).get("name")
                    for item in data.get("tools", [])
                ]
                if names != [TOOL] or data.get("model") != model_id or not messages:
                    raise ValueError("Unexpected model or offered tools")
                last_role = messages[-1].get("role")
                results = [
                    item.get("content")
                    for item in messages
                    if item.get("role") == "tool"
                ]
                requests.append(
                    {"tools": names, "last_role": last_role, "tool_results": results}
                )
                if last_role == "tool":
                    if expected_status == "failed":
                        if "无法打开人格卡或文档" not in str(results[-1]):
                            raise ValueError("Missing document error not delivered")
                    elif DOCUMENT not in str(results[-1]):
                        raise ValueError("Missing synthetic document result")
                    delta = {
                        "role": "assistant",
                        "content": json.dumps({"text": expected_reply}),
                    }
                    finish = "stop"
                elif last_role == "user":
                    delta = {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_" + secrets.token_hex(8),
                                "type": "function",
                                "function": {
                                    "name": TOOL,
                                    "arguments": json.dumps({"path": requested_path}),
                                },
                            }
                        ],
                    }
                    finish = "tool_calls"
                else:
                    raise ValueError("Unexpected message role")
                chunks = [
                    {
                        "id": "offline",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": model_id,
                        "choices": [
                            {"index": 0, "delta": delta, "finish_reason": None}
                        ],
                    },
                    {
                        "id": "offline",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": model_id,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                    },
                ]
                if finish == "tool_calls":
                    chunks.insert(
                        0,
                        {
                            **chunks[0],
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"role": "assistant", "content": PRELUDE},
                                    "finish_reason": None,
                                }
                            ],
                        },
                    )
                payload = (
                    "".join("data: " + json.dumps(x) + "\n\n" for x in chunks)
                    + "data: [DONE]\n\n"
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (KeyError, ValueError, OSError, TypeError) as exc:
                errors.append(str(exc))
                self.send_error(400, "Invalid synthetic test request")

    with tempfile.TemporaryDirectory(
        prefix="byoh-dsh-offline-", dir=args.scratch_root.resolve()
    ) as directory:
        root = Path(directory)
        home, workspace, exchange, carddir = (
            root / x for x in ("home", "workspace", "exchange", "persona")
        )
        for folder in (home, workspace, exchange, carddir):
            folder.mkdir()
        card = carddir / "persona.md"
        card.write_text("A friendly invented character.", encoding="utf8")
        (carddir / "notes.md").write_text(DOCUMENT, encoding="utf8")
        cert, key = root / "cert.pem", root / "private.pem"
        subprocess.run(
            [
                openssl,
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-keyout",
                str(key),
                "-out",
                str(cert),
                "-days",
                "1",
                "-nodes",
                "-subj",
                "/CN=127.0.0.1",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
            ],
            check=True,
            capture_output=True,
            env=child_env,
            timeout=20,
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = None
        try:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(cert, key)
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            child_env.update(
                USERPROFILE=str(home),
                HOME=str(home),
                NODE_EXTRA_CA_CERTS=str(cert),
                BYOH_OFFLINE_TEST_KEY="synthetic-placeholder",
            )
            profile = home / "profiles" / "acp"
            profile.mkdir(parents=True)
            provider = {
                "apiKeyEnv": "BYOH_OFFLINE_TEST_KEY",
                "api": "openai-completions",
                "baseURL": f"https://127.0.0.1:{server.server_port}/v1",
                "models": [
                    {"id": model_id, "name": "Offline test", "contextWindow": 32768}
                ],
            }
            (profile / "cordis.patch.yml").write_text(
                json.dumps(
                    [
                        {
                            "id": "llm-pi-ai",
                            "config": {"providers": {provider_id: provider}},
                        },
                        {
                            "id": "acp",
                            "config": {"provider": provider_id, "model": model_id},
                        },
                    ]
                ),
                encoding="utf8",
            )
            cfg = {
                "agent": "dsh",
                "node": str(Path(node).resolve()),
                "entry": str(args.entry.resolve()),
                "home": str(home),
                "workspace": str(workspace),
                "profile": "acp",
                "model": f"{provider_id}/{model_id}",
                "session": None,
            }
            with (
                patch.dict(os.environ, child_env, clear=True),
                patch.object(dsh, "environment", return_value=child_env),
            ):
                report = persona.configure(exchange, card)
                if report.get("documents") is not True:
                    raise RuntimeError(
                        "Scratch root is protected by the persona policy; choose another root"
                    )
                turn = {
                    "target": {"room": "synthetic", "seat": "s", "generation": 1},
                    "job": {
                        "id": "synthetic-job",
                        "seat": "s",
                        "channel": "ooc",
                        "event": {"id": 1},
                    },
                    "context": persona.enrich({"snapshot": {}}, exchange),
                }
                spec = persona.mcp_server(exchange, turn)
                if not spec or spec.get("name") != "byoh":
                    raise RuntimeError("Bundled document reader was not mounted")
                material = json.dumps(
                    {
                        "job": turn["job"],
                        "context": {
                            "snapshot": {},
                            "master_card": turn["context"]["master_card"],
                        },
                    }
                )
                sid = None
                for mode, requested_path, expected_status, expected_reply in (
                    ("new", "notes.md", "completed", "Acknowledged."),
                    ("resume", "notes.md", "completed", "Acknowledged."),
                    ("resume-missing", "missing.md", "failed", MISSING_REPLY),
                ):
                    events = []
                    prelude = []
                    with dsh.ACP(cfg, root / "sessions") as peer:
                        actual, _ = peer.open(sid, document_server=spec)
                        if actual != cfg["model"]:
                            raise RuntimeError("Wrong model selected")
                        sid = peer.sid
                        get_frame = peer.frames.get

                        def tracked_get(*args, **kwargs):
                            frame = get_frame(*args, **kwargs)
                            message = json.loads(frame)
                            item = message.get("params", {}).get("update", {})
                            if (
                                not events
                                and item.get("sessionUpdate") == "agent_message_chunk"
                            ):
                                prelude.append(item["content"]["text"])
                            if item.get("sessionUpdate") in (
                                "tool_call",
                                "tool_call_update",
                            ):
                                events.append(item)
                            return frame

                        peer.frames.get = tracked_get
                        answer = dsh._answer(peer, material, peer.document_material)
                        expected_material = (
                            [DOCUMENT] if expected_status == "completed" else []
                        )
                        if (
                            answer != {"text": expected_reply}
                            or peer.document_material != expected_material
                        ):
                            raise RuntimeError(
                                "Document result or final response was not verified"
                            )
                    if (
                        PRELUDE not in "".join(prelude)
                        or len(events) != 2
                        or events[0].get("sessionUpdate") != "tool_call"
                        or events[0].get("title") != TOOL
                        or events[0].get("rawInput") != {"path": requested_path}
                        or events[1].get("sessionUpdate") != "tool_call_update"
                        or events[1].get("status") != expected_status
                        or events[0].get("toolCallId") != events[1].get("toolCallId")
                    ):
                        raise RuntimeError("Tool lifecycle was not fully correlated")
                    print(
                        f"{mode}: one allowed tool, prelude, {expected_status} result and reply verified"
                    )
            if errors or [x["last_role"] for x in requests] != ["user", "tool"] * 3:
                raise RuntimeError("Unexpected mock-provider request sequence")
        finally:
            if thread is not None:
                server.shutdown()
                thread.join(timeout=5)
            server.server_close()
    if root.exists():
        raise RuntimeError("Temporary probe directory was not removed")
    print("PASS: isolated local HTTPS probe; temporary state removed")


if __name__ == "__main__":
    main()
