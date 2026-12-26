"""Per-service wakeups and request throttling."""

import asyncio
import threading
import time
from collections import OrderedDict, defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass

from room_runtime import RoomRuntime


@dataclass(frozen=True)
class PollTarget:
    room: str
    seat: str
    users: tuple
    credential: str
    bridge: bool
    revision: int
    expires: float


class RevisionBus:
    """Index active waiters by room, seat, credential and account."""

    def __init__(self):
        self._guard = threading.Lock()
        self._loop = None
        self._waiters = defaultdict(set)
        self._recent = OrderedDict()
        self._generation = 0
        self._discarded_through = 0

    def checkpoint(self):
        return self._generation

    def attach(self, loop):
        with self._guard:
            if self._loop is not None:
                raise RuntimeError("runtime already serving")
            self._loop = loop

    def detach(self, loop):
        with self._guard:
            if self._loop is loop:
                self._loop = None

    @contextmanager
    def subscribe(self, target, checkpoint):
        event = asyncio.Event()
        waiter = (target.revision, event)
        keys = [
            ("room", target.room),
            ("seat", target.room, target.seat),
            ("credential", target.credential),
        ]
        keys.extend(("account", user, target.bridge) for user in target.users)
        for key in keys:
            self._waiters[key].add(waiter)
            latest = self._recent.get(key)
            if latest:
                sequence, revision = latest
                if (revision is None and sequence > checkpoint) or (
                    revision is not None and revision > target.revision
                ):
                    event.set()
        try:
            # A concurrent commit evicted from the bounded history is covered
            # with one indexed recheck. Normally the initial auth probe suffices.
            yield event, self._discarded_through > checkpoint
        finally:
            for key in keys:
                group = self._waiters[key]
                group.discard(waiter)
                if not group:
                    del self._waiters[key]

    def _publish(self, keys, revision=None):
        with self._guard:
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._deliver, keys, revision)

    def _deliver(self, keys, revision):
        self._generation += 1
        for key in keys:
            previous = self._recent.get(key)
            if revision is not None and previous and revision <= previous[1]:
                continue
            self._recent[key] = self._generation, revision
            self._recent.move_to_end(key)
            if len(self._recent) > 4096:
                _, (sequence, _) = self._recent.popitem(last=False)
                self._discarded_through = max(self._discarded_through, sequence)
            for after, event in self._waiters.get(key, ()):
                if revision is None or after < revision:
                    event.set()

    def room_changed(self, room, revision, *, seats=None):
        keys = (
            (("room", room),)
            if seats is None
            else tuple(("seat", room, seat) for seat in seats)
        )
        if keys:
            self._publish(keys, revision)

    def credential_changed(self, credential):
        self._publish((("credential", credential),))

    def user_changed(self, user, *, include_bridge=False):
        keys = [("account", user, False)]
        if include_bridge:
            keys.append(("account", user, True))
        self._publish(keys)


class AppRuntime:
    def __init__(self, *, rooms=None, bus=None, monotonic=time.monotonic):
        self.rooms = RoomRuntime() if rooms is None else rooms
        self.bus = RevisionBus() if bus is None else bus
        self.monotonic = monotonic
        self._lock = threading.Lock()
        self._attempts = {}
        self._prune_at = 0

    def throttle(self, key, *, limit=45):
        now = self.monotonic()
        with self._lock:
            deadline = now - 60
            if now >= self._prune_at:
                self._attempts = {
                    key: times
                    for key, times in self._attempts.items()
                    if times[-1] >= deadline
                }
                self._prune_at = now + 60
            times = self._attempts.setdefault(key, deque())
            while times and times[0] < deadline:
                times.popleft()
            if len(times) >= limit:
                raise ValueError("尝试过于频繁，请稍后再试")
            times.append(now)
