"""Exercise room fanout on a private test server. Results are printed as JSON."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
from threading import Event, Lock, Thread
import time
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import room
from server import make_server
from storage import encode, load_room, save, uid


def run(minutes, count, seats):
    sample = []
    errors = []
    lock = Lock()
    stop = Event()
    with tempfile.TemporaryDirectory(prefix="byoh-load-") as temp:
        with make_server("127.0.0.1", 0, Path(temp) / "db.sqlite") as service:
            # Seed authenticated sessions outside the measured interval.
            groups = []
            with service.app.db.transaction(True) as con:
                for r in range(count):
                    players = []
                    for n in range(seats):
                        user = {"id": uid(), "name": f"load-{r}-{n}"}
                        con.execute(
                            "INSERT INTO users(id,name,salt,password) VALUES(?,?,?,?)",
                            (user["id"], user["name"], b"", b""),
                        )
                        key = service.app.db.session(con, user["id"])
                        if n == 0:
                            rid = room.create(con, user, {"name": f"table-{r}"})["id"]
                            state = load_room(con, rid)
                        else:
                            seat = room.make_seat(user["id"], user["name"], "pl")
                            state["seats"][seat["id"]] = seat
                            con.execute(
                                "INSERT INTO members VALUES(?,?,?)",
                                (rid, user["id"], seat["id"]),
                            )
                        players.append(key)
                    save(con, state)
                    groups.append((rid, players, state["revision"]))
            server_thread = Thread(target=service.serve_forever, daemon=True)
            server_thread.start()
            base = f"http://127.0.0.1:{service.server_port}/api/rooms/"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            def api(rid, token, suffix, data=None):
                req = urllib.request.Request(
                    base + rid + suffix,
                    None if data is None else encode(data).encode(),
                    {"Cookie": "byoh=" + token, "Content-Type": "application/json"},
                )
                with opener.open(req, timeout=15) as res:
                    return json.load(res)

            def reader(rid, token, rev):
                seen = set()
                while not stop.is_set():
                    try:
                        view = api(rid, token, f"?after={rev}&wait=2")
                        if view.get("unchanged"):
                            continue
                        rev = view["revision"]
                        now = time.time_ns()
                        for e in view["events"]:
                            tag = e["text"].split("/")
                            if len(tag) != 3:
                                continue
                            if tag[0] != rid:
                                raise AssertionError("cross-room event")
                            if e["id"] in seen:
                                raise AssertionError("duplicate event")
                            seen.add(e["id"])
                            with lock:
                                sample.append((now - int(tag[2])) / 1e6)
                    except Exception as error:
                        with lock:
                            errors.append(type(error).__name__ + ":" + str(error))
                        stop.set()
                return len(seen)

            sent = 0
            with (
                ThreadPoolExecutor(max_workers=count * seats) as readers,
                ThreadPoolExecutor(max_workers=count) as writers,
            ):
                pending = [
                    readers.submit(reader, rid, token, rev)
                    for rid, keys, rev in groups
                    for token in keys
                ]
                start = time.monotonic()
                cpu = time.process_time()
                try:
                    for tick in range(round(minutes * 60)):
                        if stop.is_set():
                            break

                        def write(group):
                            rid, keys, _ = group
                            api(
                                rid,
                                keys[tick % seats],
                                "/action",
                                {
                                    "op": "chat.send",
                                    "id": uid(),
                                    "data": {
                                        "channel": "ic",
                                        "text": f"{rid}/{tick}/{time.time_ns()}",
                                    },
                                },
                            )

                        list(writers.map(write, groups))
                        sent += len(groups)
                        stop.wait(max(0, start + tick + 1 - time.monotonic()))
                    for _ in range(30):
                        if len(sample) >= sent * seats or errors:
                            break
                        time.sleep(0.1)
                finally:
                    stop.set()
                received = sum(f.result() for f in pending)
            elapsed = time.monotonic() - start
            service.shutdown()
            server_thread.join()
            values = sorted(sample)
            report = {
                "rooms": count,
                "seats": count * seats,
                "sent": sent,
                "received": received,
                "expected": sent * seats,
                "seconds": round(elapsed, 1),
                "p95_ms": round(values[max(0, int(len(values) * 0.95) - 1)], 2)
                if values
                else None,
                "cpu_seconds_clients_and_server": round(time.process_time() - cpu, 2),
                "sqlite_bytes": sum(
                    f.stat().st_size for f in Path(temp).glob("db.sqlite*")
                ),
                "errors": errors[:4],
            }
            print(json.dumps(report), flush=True)
            if received != sent * seats or errors:
                raise SystemExit(1)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--minutes", type=float, default=1)
    p.add_argument("--rooms", type=int, default=10)
    p.add_argument("--seats", type=int, default=6)
    p.add_argument(
        "--mixed", action="store_true", help="run the isolated mixed workload"
    )
    p.add_argument("--seconds", type=int, default=20, help="mixed workload duration")
    args = p.parse_args()
    if args.mixed:
        from room_load_mixed import run_mixed

        run_mixed(args.seconds, args.rooms, args.seats)
    else:
        run(args.minutes, args.rooms, args.seats)
