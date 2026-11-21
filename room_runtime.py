"""Application-owned terminal work, action receipts and recent seat activity."""

import time
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from threading import RLock


PRESENCE_TTL = 45


class RoomRuntime:
    def __init__(self, *, clock=time.time, monotonic=time.monotonic):
        self.clock = clock
        self.monotonic = monotonic
        self._lock = RLock()
        self._records = defaultdict(dict)
        self._receipts = {}
        self._presence = {}
        self._next_purge = 0

    def transaction(self, *, write=False):
        return RuntimeTransaction(self, write)

    def _purge(self):
        now = self.monotonic()
        if now < self._next_purge:
            return
        self._next_purge = now + PRESENCE_TTL
        wall = self.clock()
        for rid, bucket in list(self._records.items()):
            for record_id, row in list(bucket.items()):
                if row["expires"] <= wall:
                    del bucket[record_id]
            if not bucket:
                del self._records[rid]
        for key, (expires, _, _) in list(self._receipts.items()):
            if expires <= wall:
                del self._receipts[key]
        for key, expires in list(self._presence.items()):
            if expires < now:
                del self._presence[key]


class RuntimeTransaction:
    def __init__(self, runtime, write):
        self._runtime = runtime
        self._write = write
        self._locked = False
        self._records = defaultdict(dict)
        self._receipts = {}
        self._presence = {}

    @contextmanager
    def _private_guard(self):
        runtime = self._runtime
        if self._write:
            # A following writer can acquire SQLite immediately after commit.
            # Keep it from reading the relay until the current writer publishes.
            if not self._locked:
                runtime._lock.acquire()
                self._locked = True
            runtime._purge()
            yield
        else:
            with runtime._lock:
                runtime._purge()
                yield

    def _require_write(self):
        if not self._write:
            raise RuntimeError("Terminal writes require a write transaction")

    def expires(self, ttl):
        return self._runtime.clock() + ttl

    def _record(self, rid, record_id):
        pending = self._records.get(rid, {})
        record = pending.get(record_id)
        if record is None:
            record = self._runtime._records.get(rid, {}).get(record_id)
        if record is not None and record["expires"] > self._runtime.clock():
            return record
        return None

    def record(self, rid, record_id):
        with self._private_guard():
            return deepcopy(self._record(rid, record_id))

    def records(self, rid):
        with self._private_guard():
            records = {
                **self._runtime._records.get(rid, {}),
                **self._records.get(rid, {}),
            }
            now = self._runtime.clock()
            return {
                record_id: deepcopy(record)
                for record_id, record in records.items()
                if record["expires"] > now
            }

    def add_record(self, rid, record):
        self._require_write()
        with self._private_guard():
            self._records[rid][record["id"]] = deepcopy(record)

    def update_record(self, rid, record_id, **changes):
        self._require_write()
        with self._private_guard():
            record = self._record(rid, record_id)
            if record:
                self._records[rid][record_id] = {**record, **changes}

    def receipt(self, rid, sid, client_id):
        with self._private_guard():
            key = (rid, sid, client_id)
            receipt = self._receipts.get(key) or self._runtime._receipts.get(key)
            if receipt:
                expires, signature, result = receipt
                if expires > self._runtime.clock():
                    return signature, deepcopy(result)
        return None

    def save_receipt(self, rid, sid, client_id, signature, result):
        self._require_write()
        with self._private_guard():
            record = self._record(rid, result["id"])
            if record:
                self._receipts[(rid, sid, client_id)] = (
                    record["expires"],
                    signature,
                    deepcopy(result),
                )

    def seen(self, rid, sid):
        key = (rid, sid)
        self._presence[key] = self._runtime.monotonic() + PRESENCE_TTL

    def recently_seen(self, rid, sid):
        key = (rid, sid)
        runtime = self._runtime
        with runtime._lock:
            runtime._purge()
            expires = max(self._presence.get(key, -1), runtime._presence.get(key, -1))
            return expires >= runtime.monotonic()

    def commit(self):
        if not (self._records or self._receipts or self._presence):
            return
        runtime = self._runtime
        with runtime._lock:
            runtime._purge()
            for rid, records in self._records.items():
                runtime._records[rid].update(records)
            runtime._receipts.update(self._receipts)
            for key, expires in self._presence.items():
                runtime._presence[key] = max(expires, runtime._presence.get(key, -1))

    def close(self):
        self._records.clear()
        self._receipts.clear()
        self._presence.clear()
        if self._locked:
            self._locked = False
            self._runtime._lock.release()
