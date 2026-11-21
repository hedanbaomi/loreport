"""Isolated, synthetic mixed workload for room_load.py; requires psutil."""

import json
import math
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import psutil
import game
import room
import scenes
from storage import Database, encode, load_room, save, uid


def percentiles(values):
    values = sorted(values)
    return {
        "n": len(values),
        **{
            f"p{p}_ms": round(values[max(0, math.ceil(len(values) * p / 100) - 1)], 2)
            if values
            else None
            for p in (50, 95, 99)
        },
    }


def run_mixed(seconds, count, seats):
    if seconds < 1 or count < 1 or seats < 2:
        raise ValueError("seconds and rooms must be positive; seats must be >= 2")
    root = Path(__file__).resolve().parents[1]
    samples = {
        k: [] for k in ("room_long_poll", "bridge_state", "room_write", "delivery")
    }
    seed_bytes = []
    errors, groups, received = [], [], {}
    lock, stop = threading.Lock(), threading.Event()
    with tempfile.TemporaryDirectory(prefix="loreport-mixed-") as tmp:
        dbpath = Path(tmp) / "load.sqlite"
        db = Database(dbpath)
        with db.transaction(True) as con:
            for r in range(count):
                keys, seatids = [], []
                for n in range(seats):
                    user = {"id": uid(), "name": f"load-{r}-{n}"}
                    con.execute(
                        "INSERT INTO users(id,name,salt,password) VALUES(?,?,?,?)",
                        (user["id"], user["name"], b"", b""),
                    )
                    keys.append(db.session(con, user["id"]))
                    if n == 0:
                        rid = room.create(con, user, {"name": f"load-{r}"})["id"]
                        state = load_room(con, rid)
                        seatids.append(next(iter(state["seats"])))
                    else:
                        seat = room.make_seat(user["id"], user["name"], "pl")
                        state["seats"][seat["id"]] = seat
                        seatids.append(seat["id"])
                        con.execute(
                            "INSERT INTO members VALUES(?,?,?)",
                            (rid, user["id"], seat["id"]),
                        )
                bot = room.make_seat(
                    state["owner"], "load-bot", "pl", "ai", "load-persona"
                )
                bot["status"] = "online"
                state["seats"][bot["id"]] = bot
                lease = room.issue_key(con, state, bot, "lease")
                g = game._state(state)
                for i in range(40):
                    cardid = f"card-{i:03d}"
                    g["cards"][cardid] = {
                        "id": cardid,
                        "seat": seatids[i % seats],
                        "name": cardid,
                        "npc": False,
                        "public": False,
                        "core": {
                            "HP": 80,
                            "HP_MAX": 100,
                            **{f"stat-{j}": j for j in range(30)},
                        },
                        "archive": {
                            f"section-{j}": (f"synthetic-{i}-{j}-" * 90)
                            for j in range(8)
                        },
                        "statuses": [],
                        "shares": {},
                    }

                def emit(*args, **kwargs):
                    pass

                kp = state["seats"][seatids[0]]
                scenes.apply(
                    state,
                    kp,
                    "scene.create",
                    {"kind": "map", "name": "synthetic map"},
                    emit,
                )
                scenes.apply(
                    state,
                    kp,
                    "scene.create",
                    {"kind": "board", "name": "synthetic board"},
                    emit,
                )
                m, b = state["scenes"]["items"]
                m["fog"] = False
                m["tokens"] = [
                    {
                        "id": f"token-{i}",
                        "name": f"token-{i}",
                        "x": i * 7 % 1000,
                        "y": i * 11 % 1000,
                        "visibility": "all",
                        "seat": None,
                    }
                    for i in range(80)
                ]
                m["marks"] = [
                    {
                        "id": f"mark-{i}",
                        "kind": "note",
                        "text": "synthetic map note " * 8,
                        "x": i * 7 % 1000,
                        "y": i * 11 % 1000,
                        "visibility": "all",
                    }
                    for i in range(80)
                ]
                b["nodes"] = [
                    {
                        "id": f"node-{i}",
                        "text": "synthetic board note " * 12,
                        "x": i * 7,
                        "y": i * 11,
                        "visibility": "all",
                    }
                    for i in range(120)
                ]
                b["edges"] = [
                    {
                        "id": f"edge-{i}",
                        "from": f"node-{i}",
                        "to": f"node-{i + 1}",
                        "visibility": "all",
                    }
                    for i in range(119)
                ]
                save(con, state)
                seed_bytes.append(len(encode(state).encode("utf-8")))
                groups.append((rid, keys, lease, state["revision"]))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        proc = subprocess.Popen(
            [
                sys.executable,
                "-u",
                str(root / "server.py"),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--db",
                str(dbpath),
            ],
            cwd=root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        base = f"http://127.0.0.1:{port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError("server exited during startup")
                try:
                    with socket.create_connection(("127.0.0.1", port), 0.1):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("server startup timeout")
            process = psutil.Process(proc.pid)
            # Keep an idle connection open so SQLite does not remove its WAL
            # between short-lived server connections; it holds no transaction.
            observer = sqlite3.connect(dbpath, timeout=30)
            observer.execute("SELECT count(*) FROM sqlite_master").fetchone()
            maxima = {
                "rss_bytes": 0,
                "os_threads": 0,
                "sqlite_bytes": 0,
                "wal_bytes": 0,
            }

            def sizes():
                return {
                    "sqlite_bytes": dbpath.stat().st_size if dbpath.exists() else 0,
                    "wal_bytes": Path(str(dbpath) + "-wal").stat().st_size
                    if Path(str(dbpath) + "-wal").exists()
                    else 0,
                }

            def monitor():
                while not stop.is_set():
                    try:
                        values = {
                            "rss_bytes": process.memory_info().rss,
                            "os_threads": process.num_threads(),
                            **sizes(),
                        }
                        for key, value in values.items():
                            maxima[key] = max(maxima[key], value)
                    except (OSError, psutil.Error):
                        pass
                    stop.wait(0.1)

            def api(path, token, category, payload=None, bearer=False):
                headers = {
                    "Content-Type": "application/json",
                    ("Authorization" if bearer else "Cookie"): (
                        "Bearer " if bearer else "byoh="
                    )
                    + token,
                }
                request = urllib.request.Request(
                    base + path,
                    None if payload is None else encode(payload).encode(),
                    headers,
                )
                start = time.perf_counter()
                try:
                    with opener.open(request, timeout=30) as response:
                        return json.load(response)
                finally:
                    with lock:
                        samples[category].append((time.perf_counter() - start) * 1000)

            def reader(rid, key, rev, index):
                seen = set()
                while not stop.is_set():
                    try:
                        view = api(
                            f"/api/rooms/{rid}?after={rev}&wait=2",
                            key,
                            "room_long_poll",
                        )
                        if view.get("unchanged"):
                            continue
                        rev = view["revision"]
                        for event in view["events"]:
                            tag = event["text"].split("/")
                            if len(tag) != 3:
                                continue
                            if tag[0] != rid or event["id"] in seen:
                                raise AssertionError("cross-room or duplicate event")
                            seen.add(event["id"])
                            with lock:
                                samples["delivery"].append(
                                    (time.time_ns() - int(tag[2])) / 1e6
                                )
                    except Exception as exc:
                        with lock:
                            errors.append(f"reader: {type(exc).__name__}: {exc}")
                        stop.set()
                received[(rid, index)] = len(seen)

            def bridge(lease):
                since = None
                while not stop.is_set():
                    try:
                        view = api(
                            "/api/bridge/state"
                            + ("" if since is None else f"?since={since}"),
                            lease,
                            "bridge_state",
                            bearer=True,
                        )
                        if view.get("eventsNext") is not None:
                            raise AssertionError("bridge event pagination required")
                        since = view.get("cursor")
                        stop.wait(0.5)
                    except Exception as exc:
                        with lock:
                            errors.append(f"bridge: {type(exc).__name__}: {exc}")
                        stop.set()

            def write(group, tick):
                rid, keys, _, _ = group
                api(
                    f"/api/rooms/{rid}/action",
                    keys[tick % seats],
                    "room_write",
                    {
                        "op": "chat.send",
                        "id": uid(),
                        "data": {
                            "channel": "ic",
                            "text": f"{rid}/{tick}/{time.time_ns()}",
                        },
                    },
                )

            # Check actual authenticated seat projections before the timed run.
            for rid, keys, lease, _ in groups:
                player = api(f"/api/rooms/{rid}", keys[1], "room_long_poll")
                cards = {card["id"]: card for card in player["game"]["cards"]}
                if not cards["card-001"].get("archive") or cards["card-000"].get(
                    "archive"
                ):
                    raise AssertionError("seat-private card projection mismatch")
                bot = api("/api/bridge/state", lease, "bridge_state", bearer=True)
                if bot["view"]["id"] != rid:
                    raise AssertionError("bridge room access mismatch")
            for values in samples.values():
                values.clear()
            cold_sizes = sizes()
            initial_cpu = sum(process.cpu_times()[:2])
            monitor_thread = threading.Thread(target=monitor)
            monitor_thread.start()
            start = time.monotonic()
            sent = 0
            with (
                ThreadPoolExecutor(max_workers=count * seats + count) as clients,
                ThreadPoolExecutor(max_workers=count) as writers,
            ):
                futures = [
                    clients.submit(reader, rid, key, rev, i)
                    for rid, keys, _, rev in groups
                    for i, key in enumerate(keys)
                ]
                futures += [clients.submit(bridge, lease) for _, _, lease, _ in groups]
                try:
                    for tick in range(seconds):
                        if stop.is_set():
                            break
                        jobs = [writers.submit(write, group, tick) for group in groups]
                        for job in jobs:
                            job.result()
                            sent += 1
                        stop.wait(max(0, start + tick + 1 - time.monotonic()))
                    deadline = time.monotonic() + 15
                    while (
                        len(samples["delivery"]) < sent * seats
                        and not errors
                        and time.monotonic() < deadline
                    ):
                        time.sleep(0.1)
                except Exception as exc:
                    errors.append(f"write: {type(exc).__name__}: {exc}")
                finally:
                    stop.set()
                for future in futures:
                    future.result()
            monitor_thread.join()
            elapsed = time.monotonic() - start
            cpu = sum(process.cpu_times()[:2]) - initial_cpu
            end_sizes = sizes()
            checkpoint = list(observer.execute("PRAGMA wal_checkpoint(TRUNCATE)"))[0]
            after_checkpoint = sizes()
            observer.close()
            report = {
                "configuration": {
                    "rooms": count,
                    "human_seats_per_room": seats,
                    "bridges_per_room": 1,
                    "write_ticks": seconds,
                    "write_interval_seconds": 1,
                    "bridge_interval_seconds": 0.5,
                    "room_wait_seconds": 2,
                    "fixture_per_room": {
                        "cards": 40,
                        "archive_sections_per_card": 8,
                        "map_tokens": 80,
                        "map_marks": 80,
                        "board_nodes": 120,
                        "board_edges": 119,
                    },
                    "serialized_room_seed_bytes": seed_bytes,
                },
                "access_checks": {
                    "player_own_archive_visible": True,
                    "other_seat_archive_hidden": True,
                    "bridge_room_matches": True,
                },
                "sent": sent,
                "expected_writes": count * seconds,
                "received": sum(received.values()),
                "expected_deliveries": sent * seats,
                "per_reader_deliveries": sorted(received.values()),
                "latency": {key: percentiles(value) for key, value in samples.items()},
                "elapsed_seconds_including_drain": round(elapsed, 3),
                "server_process": {
                    "cpu_seconds": round(cpu, 3),
                    "peak_sampled_rss_bytes": maxima["rss_bytes"],
                    "peak_sampled_os_threads": maxima["os_threads"],
                    "sampling_interval_seconds": 0.1,
                },
                "storage": {
                    "cold_before_workload": cold_sizes,
                    "peak_sampled": {
                        k: maxima[k] for k in ("sqlite_bytes", "wal_bytes")
                    },
                    "end_before_checkpoint": end_sizes,
                    "after_truncate_checkpoint": after_checkpoint,
                    "checkpoint_result": checkpoint,
                },
                "errors": errors,
                "environment": {
                    "python": sys.version,
                    "psutil": psutil.__version__,
                    "server_pid": proc.pid,
                    "isolated_loopback": True,
                    "temporary_database": True,
                },
            }
            print(json.dumps(report, ensure_ascii=False), flush=True)
            if (
                errors
                or sent != count * seconds
                or sum(received.values()) != sent * seats
                or any(n != seconds for n in received.values())
            ):
                raise SystemExit(1)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
