"""Opt-in real-time loopback acceptance: python -B tests/cloud_network_idle.py."""

import json
from pathlib import Path
import sys
import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server
from test_cloud_stdio_live import CloudStdioLiveTests


def measure():
    live = CloudStdioLiveTests()
    counts = {"state_wait": 0, "state_no_wait": 0}
    dispatch = server.Handler.dispatch

    async def observe(handler):
        url = urlsplit(handler.path)
        if url.path == "/api/bridge/state":
            counts["state_wait" if "wait" in parse_qs(url.query) else "state_no_wait"] += 1
        return await dispatch(handler)

    def send(identifier, method, **params):
        row = {"id": identifier, "method": method, "params": params}
        live.proc.stdin.write(json.dumps(row).encode() + b"\n")
        live.proc.stdin.flush()

    def check_status(waiting):
        state = live.call("status")
        for flag in ("paired", "online", "leaseVerified", "ready"):
            live.assertIs(state[flag], True, flag)
        live.assertIs(state["waiting"], waiting)
        live.assertTrue(state["target"] == target)

    try:
        live.setUp()
        live.call("pair", code=live.code())
        live.owner.api(live.path + "/room", {"room": live.room, "role": "pl"})
        target = live.ready(live.room)
        check_status(False)
        with patch.object(server.Handler, "dispatch", observe):
            start = time.perf_counter()
            send("idle", "wait", timeout=30)
            # Check midway so each pipe read stays inside the fixture's 18-second deadline.
            time.sleep(15)
            check_status(True)
            reply = live.read()
            elapsed = time.perf_counter() - start
            live.assertTrue(reply == {"id": "idle", "ok": True, "result": {"waiting": True, "events": []}})
            live.assertTrue(29.9 <= elapsed <= 33)
        check_status(False)

        send("second", "wait", timeout=30)
        start = time.perf_counter()
        check_status(True)
        send("stop", "cancel", id="second")
        replies = {row["id"]: row for row in (live.read(), live.read())}
        live.assertIs(replies["second"]["ok"], False)
        live.assertTrue(replies["second"]["error"]["code"] == "cancelled")
        live.assertIs(replies["stop"]["ok"], True)
        live.assertIs(replies["stop"]["result"]["cancelled"], True)
        check_status(False)
        control = time.perf_counter() - start
        live.assertLess(control, 2)
        live.shutdown()
        return {"idle_seconds": round(elapsed, 3), "control_ms": round(control * 1000, 1), **counts}
    finally:
        live.doCleanups()


if __name__ == "__main__":
    try:
        print(json.dumps(measure()))
    except Exception as exc:
        # Responses, request parameters and exception text may contain credentials.
        line = exc.__traceback__.tb_next
        raise SystemExit(f"Idle acceptance failed ({type(exc).__name__}, line {line.tb_lineno})") from None
