"""Opt-in wall clock check: python -B tests/cloud_network_latency.py BUNDLE [--legacy]."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile
import threading
import time


def measure(bundle, digest, context, root, legacy, phase, delay):
    timings = []
    paths = []

    def elapsed():
        return round(time.monotonic() - start, 3)

    def stall(connection):
        # A read here observes the peer giving up, so the retry gap excludes the timed-out attempt.
        row = {"start": elapsed()}
        timings.append(row)
        connection.settimeout(delay)
        try:
            if connection.recv(1):
                raise ValueError("Unexpected pipelined bytes")
        except TimeoutError:
            return True
        except ConnectionError:
            pass
        finally:
            row["end"] = elapsed()
            connection.settimeout(10)
        return False

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_CONNECT(self):
            if self.path != "cloud.invalid:443":
                self.send_error(403)
                return
            if phase == "connect" and not paths and not stall(self.connection):
                return
            self.send_response_only(200)
            self.end_headers()
            with context.wrap_socket(self.connection, server_side=True) as tls:
                Endpoint(tls, self.client_address, self.server)

        def do_GET(self):
            paths.append(self.path.partition("?")[0])
            data = {"sha256": digest, "cloudStdio": {"version": 1}, "webPairing": {"version": 1}}
            if self.path == "/agent/manifest.json":
                if phase == "first_byte" and not stall(self.connection):
                    return
                data["package"] = "/agent/byoh-agent.pyz"
                if not legacy:
                    data["networkProbe"] = {"version": 1}
            elif match := re.fullmatch(r"/api/bridge/health\?nonce=([0-9a-f]{32})", self.path):
                data["nonce"] = match[1]
            else:
                self.send_error(404)
                return
            payload = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    home = root / f"{phase}-{delay}"
    home.mkdir()
    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as proxy:
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "PATH") if k in os.environ}
        env.update(HOME=str(home), USERPROFILE=str(home), TEMP=str(home), TMP=str(home), TMPDIR=str(home),
                   HTTPS_PROXY=f"http://127.0.0.1:{proxy.server_port}", SSL_CERT_FILE=str(root / "cert.pem"))
        command = [sys.executable, "-I", "-B", str(bundle), "doctor", "--server", "https://cloud.invalid",
                   "--transport", "cloud-stdio", "--self-test"]
        if not legacy:
            command.append("--network-diagnostics")
        start = time.monotonic()
        thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(command, input=b"", cwd=home, env=env, capture_output=True, timeout=delay + 30)
            total = elapsed()
        finally:
            proxy.shutdown()
            thread.join()
    report = json.loads(result.stdout)
    caps = report["capabilities"]
    durations = [round(t["end"] - t["start"], 3) for t in timings]
    gap = round(timings[1]["start"] - timings[0]["end"], 3) if len(timings) == 2 else None
    measured = None
    if legacy:
        passed = (result.returncode == 1 and report["error"]["code"] == "site_unreachable"
                  and caps.get("networkError") == "timeout" and gap is not None and 0.9 <= gap <= 2
                  and all(7.8 <= d <= 9 for d in durations)
                  and paths == (["/agent/manifest.json"] * 2 if phase == "first_byte" else []))
    else:
        trace = report["networkDiagnostics"]
        first = trace["attemptDetails"][0]
        field = "proxyTunnelMs" if phase == "connect" else "firstByteMs"
        measured = first["timings"][field]
        passed = (result.returncode == 0 and report["ok"] and caps["httpsOutbound"] and caps["serverStatus"]
                  and caps["liveVerified"] and trace["attempts"] == 2 and first["proxyUsed"]
                  and measured is not None and delay * 1000 - 60 <= measured <= delay * 1000 + 3000
                  and paths == ["/agent/manifest.json", "/api/bridge/health"]
                  and len(durations) == 1 and durations[0] >= delay - 0.05)
    return {"phase": phase, "delay": delay, "elapsed": total, "attempts": len(timings),
            "durations": durations, "measuredStageMs": measured, "retryGap": gap, "paths": paths, "exit": result.returncode,
            "error": report.get("error", {}).get("code"), "networkError": caps.get("networkError"), "passed": passed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--openssl", default="openssl")
    parser.add_argument("--legacy", action="store_true", help="expect two eight-second timeouts per stalled phase")
    args = parser.parse_args()
    bundle = args.bundle.resolve(strict=True)
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    cases = [("connect", 18), ("first_byte", 25)]
    if not args.legacy:
        cases.extend([("first_byte", 40), ("first_byte", 55)])
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        cert, key = root / "cert.pem", root / "key.pem"
        subprocess.run([args.openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=cloud.invalid", "-addext", "subjectAltName=DNS:cloud.invalid",
                        "-keyout", str(key), "-out", str(cert)], capture_output=True, check=True, timeout=20)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        with ThreadPoolExecutor(max_workers=len(cases)) as pool:
            futures = [pool.submit(measure, bundle, digest, context, root, args.legacy, *case) for case in cases]
            rows = [task.result() for task in futures]
    print(json.dumps({"python": sys.version.split()[0], "sha256": digest,
                      "legacy": args.legacy, "seconds": rows}, indent=2))
    return 0 if all(row["passed"] for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
