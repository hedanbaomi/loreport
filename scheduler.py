"""Persisted room-local AI scheduling; callers serialize room transactions."""

import copy
import json
import math
import re
import threading
import time
import uuid

import puzzles
from storage import combat_state


JOB_TTL = 600
HOST_PAUSE = 1.5
HOST_MAX_WAIT = 5.0
HOST_BATCH_SIZE = 12
HOST_BATCH_BYTES = 16000
HOST_BACKLOG = 128
MAX_INTENTS = 20
MAX_STAGED_BYTES = 9 * 1024 * 1024
_PROCESS = uuid.uuid4().hex
_ASIDE = re.compile(r"\([^()（）\n]{1,80}\)|（[^()（）\n]{1,80}）")
_CLEANING = threading.local()


def _state(room):
    return room.setdefault("scheduler", {"jobs": {}, "drafts": {}, "chains": {}})


def _closed(room, channel=None):
    return room["settings"].get("frozen") or (room.get("archived") and channel == "ic")


def _campaign_intent(op):
    return op.startswith(("game.", "scene.", "module."))


def _campaign_closed(room):
    return room.get("archived") or room.get("kind") == "lounge"


def wake_mode(room, seat):
    # Older seats have no explicit preference marker. Keep manual/free choices
    # and upgrade only the former default of campaign AI hosts.
    mode = seat.get("wake", "mention")
    if (seat.get("kind") == "ai" and seat.get("role") == "kp"
            and room.get("kind") != "lounge" and mode == "mention"
            and not seat.get("_wakeExplicit")):
        return "host"
    return mode


def auto_host(room, seat, *, retain_offline=False):
    return (
        seat and seat.get("kind") == "ai" and seat.get("role") == "kp"
        and wake_mode(room, seat) == "host" and not _campaign_closed(room)
        and not _closed(room) and _limit(room, "ic") > 0
        and (accepts_jobs(seat) or (retain_offline and seat.get("status") == "offline"))
    )


def _combat_round(room):
    # Ending the action and opening a reaction do not change the acting unit.
    game = combat_state(room)
    if game.get("mode") == "combat":
        return [game.get("round"), game.get("current")]
    return None


def _turn_seat(game):
    if game.get("mode") != "combat":
        return None
    if reaction := game.get("reaction"):
        return reaction["seat"]
    unit = game.get("currentUnit") or {}
    if not game.get("ended") and unit.get("active", True):
        return unit.get("controller") or unit.get("seat")
    return None


def _out_of_turn(game, seat):
    return (
        seat.get("kind") == "ai"
        and seat.get("role") == "pl"
        and game.get("mode") == "combat"
        and _turn_seat(game) != seat["id"]
    )


def check_chat(room, seat, channel, text):
    if (
        channel == "ic"
        and seat.get("kind") == "ai"
        and _out_of_turn(combat_state(room), seat)
        and not _ASIDE.fullmatch(text.strip())
    ):
        raise PermissionError("请等主持人点名或轮到你行动")


def _referee(work):
    return work.get("referee") or work.get("combatKind") == "referee"


def _handling_combat(work):
    return bool(work.get("combatRound") or _referee(work)
                or work.get("handoff", {}).get("kind") == "referee")


def _control_unit(room, game):
    unit = game.get("currentUnit") or {}
    if unit and "playerCard" not in unit:
        # Summaries persisted before this release lack card ownership.
        from game import hot_summary

        return hot_summary(room.get("game", {})).get("currentUnit") or {}
    return unit


def _npc_window(room, game):
    """Bind one NPC advance to the controller and turn present at dispatch."""
    unit = _control_unit(room, game)
    if (game.get("mode") != "combat" or not unit or not unit.get("active")
            or game.get("ended") or game.get("reaction") or game.get("encounterWaiting")
            or unit.get("seat") or unit.get("controller") or game.get("current") in room["seats"]):
        return None
    if unit.get("npcControl") is None:
        return None
    return [room.get("scheduler", {}).get("turn", 0), game["round"], game["current"], unit["npcControl"]]


def _npc_authority(room, game, work):
    return (bool(work.get("npcTurn")) and "advancedTo" not in work
            and work["npcTurn"] == _npc_window(room, game))


def check_intent(room, seat, op, data, *, work_id=None):
    if _campaign_closed(room) and _campaign_intent(op):
        raise PermissionError("当前只开放场外交流和档案查阅")
    game = combat_state(room)
    # Delegated combat administration cannot override another player's turn.
    if seat.get("kind") == "ai" and seat.get("role") in ("kp", "assistant") and game.get("mode") == "combat":
        state = _state(room)
        if op == "game.next" and game.get("encounterRulings"):
            raise PermissionError("尚有本回合的战棋行动待裁定，请先处理")
        ruling = False
        for lane in ("jobs", "drafts"):
            for work in state[lane].values():
                if work["seat"] != seat["id"]:
                    # Other hosts may already have taken their batch out of the queue.
                    if _handling_combat(work) and "advancedTo" not in work:
                        ruling = True
                elif "advancedTo" in work:
                    raise PermissionError("本次交接已经推进，只能提交收尾回复")
                elif work.get("combatRound") and not _referee(work):
                    # Other administrative commands retain the full ruling guard.
                    if not (op == "game.next" and work["id"] == work_id
                            and _npc_authority(room, game, work)):
                        ruling = True
        # A host may adjudicate and roll saves without spending a player's turn.
        # Apply this to live commands, draft creation and approval alike.
        unit = _control_unit(room, game)
        actor = unit.get("controller") or unit.get("seat")
        # A manually woken host may have no combatHost marker. Absence of
        # explicit control does not release a PC identified solely by its card.
        playing = not game.get("ended") and (
            actor != seat["id"] if actor else unit.get("playerCard") or game.get("current") in room["seats"]
        )
        reaction = game.get("reaction") or {}
        pending = any(q and q[0].get("combatRound") for q in state.get("hosting", {}).values())
        if pending and op == "game.next" and any(
            work["seat"] == seat["id"] and _referee(work) for work in state["drafts"].values()
        ):
            raise PermissionError("玩家有新的补充，请打回旧推进草稿，等待主持处理补充")
        if op == "game.next" and reaction:
            raise PermissionError("请等待玩家完成临时响应")
        if ruling or pending or playing or (reaction and reaction.get("seat") != seat["id"]):
            if op == "game.end_turn" and not ruling and reaction.get("seat") == seat["id"]:
                return  # The KP's own reaction ends without closing the underlying turn.
            if op in ("game.end_turn", "game.next", "game.mode", "game.focus", "game.proxy", "room.archive"):
                if playing:
                    raise PermissionError("请等待玩家主动结束行动，主持裁定不能代为推进回合")
                if reaction:
                    raise PermissionError("请等待玩家完成临时响应")
                if pending:
                    raise PermissionError("还有后续消息或骰点排队，请先处理补充")
                raise PermissionError("当前主持任务只能裁定，不能代为推进回合")
            if op == "game.reaction" and game.get("reaction"):
                raise PermissionError("请等待玩家完成临时响应")
            if op in ("game.unit", "game.unit_batch", "game.unit_remove"):
                units = data.get("units", []) if op == "game.unit_batch" else [data]
                if isinstance(units, list) and any(
                    isinstance(u, dict) and u.get("id") and str(u["id"]) == game.get("current")
                    for u in units
                ):
                    raise PermissionError("主持裁定不能替换或移除当前行动单位")
    if not _out_of_turn(game, seat):
        return
    initiative = (
        op == "game.roll" and data.get("initiative") is True and game.get("collecting")
    )
    if (
        op in ("game.roll", "game.contest", "game.end_turn", "scene.move", "game.encounter_act")
        and not initiative
    ):
        raise PermissionError("请等主持人点名或轮到你行动")


def _turn(room):
    game = combat_state(room)
    if game.get("mode") != "combat":
        return None
    return [
        _state(room).get("turn", 0),
        game.get("round"),
        game.get("current"),
        game.get("ended", False),
        game.get("reaction"),
    ]


def _access(room, seat, channel, event):
    import room as rooms

    return (
        rooms.channel_access(room, seat, channel, True)
        and (channel != "ic" or not _campaign_closed(room))
        and (not event or not event.get("hidden") and rooms.visible(room, seat, event))
    )


def accepts_jobs(seat):
    return seat.get("status") not in ("offline", "handover", "waiting", "standby")


def _reset_thinking(room, seat_id):
    seat = room["seats"].get(seat_id)
    if seat and seat.get("status") == "thinking":
        state = _state(room)
        if not any(j["seat"] == seat_id for j in state.get("jobs", {}).values()):
            seat["status"] = "online"


def _valid(room, work, seat):
    if work.get("approval"):
        if not auto_host(room, seat, retain_offline=True):
            return False
        if not work.get("hasActions") and not _approval_pending(room, work):
            return False
    if work.get("finishOnly") and not _player_turn_input(room, work):
        return False
    if work.get("encounterRequest"):
        import encounter_reviews
        import encounters

        requester = room["seats"].get(work["event"]["seat"])
        if not encounters.manages(seat):
            return False
        if work.get("privateRevision"):
            if not work.get("encounterPrepared"):
                requests = room.get("game", {}).get("encounters", {}).get("requests", {})
                req = requests.get(work["encounterRequest"])
                if (not req or req.get("_job") != work["id"] or req["host"] != work["seat"]
                        or not encounter_reviews.revision_allowed(room, req)):
                    return False
        elif not (encounters.manages(requester) or encounter_reviews.owner(room, requester)):
            return False
    if (
        not seat
        or seat.get("kind") != "ai"
        or not _access(room, seat, work["channel"], work.get("event"))
    ):
        return False
    if group_id := work.get("beforeHost"):
        # A cancellation, transfer, or offline player cannot leave a late
        # reply (including an approvable draft) after the ruling.
        if not _player_allowed(room, seat["id"], work.get("wakeReason")):
            return False
        group = _first_group(room.get("scheduler", {}))
        if not group or group["id"] != group_id:
            return False
        if "expires" not in work and time.time() >= group["waitUntil"]:
            return False
    if "advancedTo" in work:
        if work["advancedTo"] != _combat_round(room):
            return False
    elif _referee(work) and (work.get("turn") != _turn(room) or not combat_state(room).get("ended")):
        return False
    if "hostBatch" in work:
        if not auto_host(room, seat, retain_offline=True):
            return False
        if work.get("combatRound") != _combat_round(room) and "advancedTo" not in work:
            if work.get("combatRound") or not (work.get("hasActions") or work.get("intents")):
                return False
    if _campaign_closed(room) and (
        "finishTurn" in work
        or any(_campaign_intent(item["op"]) for item in work.get("intents", []))
    ):
        return False
    if "finishTurn" in work and work["finishTurn"] != _turn(room):
        return False
    if work.get("finishArchive") and seat.get("role") != "kp":
        return False
    if work["channel"] != "ic" or seat.get("role") != "pl":
        return True
    turn = _turn(room)
    return not _out_of_turn(combat_state(room), seat) and work.get("turn", turn) == turn


def _host_busy(state, sid):
    queue = state.get("hosting", {}).get(sid)
    combat = queue and queue[0].get("combatRound")
    # A correction addressed to another KP waits behind the original handoff,
    # including a standalone draft. Never start two competing referees.
    return any(
        work["seat"] == sid or (combat and _referee(work) and "advancedTo" not in work)
        for lane in ("jobs", "drafts") for work in state[lane].values()
    )


def _first_group(state):
    """Only one batch can own the floor, even if several KPs are online."""
    return min(
        (queue[0] for queue in state.get("hosting", {}).values() if queue),
        key=lambda group: group["events"][0]["id"],
        default=None,
    )


def host_reference(event, ruling=None):
    """Only server event coordinates. Delivery rechecks version and audience."""
    ref = {k: event[k] for k in ("id", "channel", "seat", "version")}
    if ruling:
        ref["encounterRuling"] = ruling
    return ref


def _queue_host(room, state, sid, event, explicit, players, connecting, deliveries, deferred, *,
                ruling=None, public_roll=False):
    """Public inputs and typed ruling references share the same host ordering."""
    import encounters

    cleanup = encounters.cleanup_order(room, room["seats"][sid], event)
    now = time.time()
    combat = _combat_round(room)
    queues = state.setdefault("hosting", {})
    queue = queues.setdefault(sid, [])
    size = len(json.dumps(event, ensure_ascii=False).encode())
    # A different referee, a quiet pause, or the absolute merge deadline
    # closes this batch even while its players are still responding.
    if (cleanup or not queue or queue[-1].get("combatRound") != combat
            or now >= queue[-1]["due"] or queue[-1]["sealed"]
            or len(queue[-1]["events"]) >= HOST_BATCH_SIZE
            or queue[-1]["bytes"] + size > HOST_BATCH_BYTES
            or any(q and q[-1]["events"][-1]["id"] > queue[-1]["events"][-1]["id"]
                   for q in queues.values())):
        if len(queue) >= HOST_BACKLOG:
            for pid, reason in players.items():
                if reason == "mention":
                    deliveries[pid] = {"status": "not_sent", "reason": "limit"}
            return None
        queue.append(dict(id=uuid.uuid4().hex, start=now, events=[], bytes=0, mention=False,
                          combatRound=combat))
    group = queue[-1]
    ref = host_reference(event, ruling)
    if public_roll:
        # Only the game.roll emitter can tag a system event as a host input.
        ref["combatRoll"] = True
    group["events"].append(ref)
    group["bytes"] += size
    # A maintenance request cannot replace the preceding story trigger or
    # disappear into a later player's line during the host pause.
    if cleanup:
        group["templateCleanup"] = cleanup
    group["sealed"] = bool(cleanup or event.get("attachments"))
    group["mention"] |= explicit
    group["due"] = now if group["mention"] else min(now + HOST_PAUSE, group["start"] + HOST_MAX_WAIT)
    chain = _chain(state, "ic")
    group["epoch"] = chain["epoch"]
    # Combat retains its normal chain accounting. Outside combat, count
    # each admitted player against AI-only echoes, never the host.
    chain["count"] += 1 if combat else sum(pid not in connecting for pid in players)
    for pid, reason in players.items():
        if pid in connecting:
            # The transfer and its target stay in the runtime. This opaque
            # barrier only lasts as long as the existing transfer window.
            token = uuid.uuid4().hex
            group.setdefault("transfers", {})[token] = now + connecting[pid] / 1000
            deferred[pid] = dict(id=token, seat=pid, event=ref, channel="ic", hostGroup=group["id"])
            deliveries[pid] = {"status": "connecting"}
        else:
            group.setdefault("players", []).append([event["id"], pid, reason])
    if combat and combat_state(room).get("ended"):
        # Follow-ups that arrived during the end-of-turn handoff must be
        # addressed before advancing. The final queued group can do so.
        group["referee"] = True
    _release_hosts(room, state, now)
    for pid, reason in players.items():
        if reason == "mention" and pid not in connecting:
            dispatched = any(
                job["seat"] == pid and job["event"].get("id") == event["id"]
                for job in state["jobs"].values()
            )
            deliveries[pid] = {"status": "scheduled" if dispatched else "queued"}
    return "scheduled" if group["id"] in state["jobs"] else "queued"


def _player_allowed(room, sid, reason):
    seat = room["seats"].get(sid)
    return bool(seat and seat["kind"] == "ai" and seat["role"] == "pl"
                and accepts_jobs(seat) and seat.get("wake") != "manual"
                and (reason == "mention" or seat.get("wake") == "free"))


def _host_blocked(state, sid, group):
    return (
        _first_group(state) is not group
        or _host_busy(state, sid)
        or any("hostBatch" in work for lane in ("jobs", "drafts") for work in state[lane].values())
    )


def _start_players(room, state, group, now):
    refs = {ref["id"]: ref for ref in group["events"]}
    pending = []
    for event_id, pid, reason in group.get("players", ()):
        if event_id not in refs or not _player_allowed(room, pid, reason):
            continue
        if _host_busy(state, pid):
            pending.append([event_id, pid, reason])
            continue
        jid = uuid.uuid4().hex
        state["jobs"][jid] = {
            "id": jid, "seat": pid, "channel": "ic", "event": refs[event_id],
            "text": "", "epoch": group["epoch"], "turn": None, "beforeHost": group["id"],
            "wakeReason": reason, "wakeBy": "human", "expires": now + JOB_TTL,
            "process": _PROCESS, "deadline": time.monotonic() + JOB_TTL,
        }
    if pending:
        group["players"] = pending
    else:
        group.pop("players", None)


def _host_deadline(room, state, sid, queue):
    seat = room["seats"].get(sid)
    if not auto_host(room, seat, retain_offline=True) or queue[0].get("combatRound") != _combat_round(room):
        return 0
    group = queue[0]
    if not accepts_jobs(seat) or _host_blocked(state, sid, group):
        return float("inf")
    due = max(group["due"], max(group.get("transfers", {}).values(), default=0))
    if group.get("players"):
        if any(not _host_busy(state, pid) for _, pid, _ in group["players"]):
            return group["start"]  # A waiting player can now start.
        due = max(due, group.get("waitUntil", group["start"] + JOB_TTL))
    for lane in ("jobs", "drafts"):
        for work in state[lane].values():
            if work.get("beforeHost") == group["id"]:
                due = max(due, work.get("expires", group["waitUntil"]))
    return due


def _release_hosts(room, state, now):
    queues = state.get("hosting", {})
    for sid in list(queues):
        if (not auto_host(room, room["seats"].get(sid), retain_offline=True)
                or queues[sid][0].get("combatRound") != _combat_round(room)):
            del queues[sid]
    group = _first_group(state)
    if not group:
        return
    sid = next(s for s, q in queues.items() if q[0] is group)
    if _host_blocked(state, sid, group) or not accepts_jobs(room["seats"][sid]):
        return
    group.setdefault("waitUntil", now + JOB_TTL)
    if now < group["waitUntil"]:
        _start_players(room, state, group, now)
    else:
        group.pop("players", None)
    if _host_deadline(room, state, sid, queues[sid]) > now:
        return
    queues[sid].pop(0)
    if not queues[sid]:
        del queues[sid]
    *previous, trigger = group["events"]
    # Freeze the cutoff on delivery. Include unresolved earlier requests
    # for clarifications, never items submitted while the model is thinking.
    inherited = [rid for rid, eid in combat_state(room).get("encounterRulings", ())
                 if group.get("combatRound") and eid <= trigger["id"]]
    npc = _npc_window(room, combat_state(room)) if group.get("combatRound") and not group.get("referee") else None
    state["jobs"][group["id"]] = {
        **({"npcTurn": npc} if npc else {}),
        **({"rulingRequests": inherited} if inherited else {}),
        "id": group["id"], "seat": sid, "channel": "ic", "event": trigger,
        "text": "", "hostBatch": previous, "epoch": group["epoch"],
        **({"templateCleanup": group["templateCleanup"]} if "templateCleanup" in group else {}),
        "turn": _turn(room) if group.get("referee") else None,
        "combatRound": group.get("combatRound"), "referee": group.get("referee", False),
        "wakeReason": "manual" if group.get("manual") else "mention" if group["mention"] else "free",
        "wakeBy": "human", "expires": now + JOB_TTL, "process": _PROCESS,
        "deadline": time.monotonic() + JOB_TTL,
    }


def _release_handoffs(room, handoffs):
    if not handoffs:
        return
    active = getattr(_CLEANING, "rooms", None)
    if active is None:
        active = _CLEANING.rooms = set()
    room_key = id(room)
    if room_key not in active:
        active.add(room_key)
        try:
            for work in handoffs:
                _release_handoff(room, work)
        finally:
            active.discard(room_key)


def _mention_busy(state):
    # Polling and dispatch must agree about players reserved for the next batch.
    busy = {work["seat"] for lane in ("jobs", "drafts") for work in state.get(lane, {}).values()}
    group = _first_group(state)
    if group:
        busy.update(pid for _, pid, _ in group.get("players", ()))
    return busy


def _drop_encounter(room, job):
    if rid := job.get("encounterRequest"):
        requests = room.get("game", {}).get("encounters", {}).get("requests", {})
        if requests.get(rid, {}).get("_job") == job["id"]:
            del requests[rid]


def _approval_pending(room, work):
    """Check only the exact server-issued reference, including after reconnect."""
    ref = work["approval"]
    sid = work["event"].get("seat")
    requester = room["seats"].get(sid)
    if not requester or requester.get("owner") != work.get("requesterOwner"):
        return False
    if ref["kind"] == "card":
        return any(r["id"] == ref["id"] and r["seat"] == sid and r["status"] == "pending"
                   for r in room.get("game", {}).get("requests", []))
    import scenes

    scene = next((s for s in room.get("scenes", {}).get("items", [])
                  if s["id"] == ref["scene"]), None)
    return bool(scene and scenes._visible(scene, requester) and any(
        p["id"] == ref["id"] and p["seat"] == sid for p in scene.get("proposals", [])
    ))


def _approval_host(room, requester):
    # A persisted "online" seat may have missed its last heartbeat. Prefer a
    # live host even when the previous host has an older conversation queued.
    recent = getattr(room, "recently_seen", None)
    online, offline = [], []
    for s in room.get("seats", {}).values():
        if s["id"] == requester or not auto_host(room, s, retain_offline=True):
            continue
        present = accepts_jobs(s) and (recent is None or recent(s["id"]))
        (online if present else offline).append(s["id"])
    return combat_host(room, online) if online else None, next(iter(offline), None)


def queue_approval(room, requester, ref):
    """Private, one-use work. No pause window, public event, or change payload."""
    if requester.get("role") == "observer":
        return
    live, fallback = _approval_host(room, requester["id"])
    host = live or fallback
    if not host:
        return
    state = _state(room)
    jid = uuid.uuid4().hex
    text = ("请私下核对这份角色卡申请，仅处理指定编号。" if ref["kind"] == "card" else
            "请私下核对这份移动申请，仅处理指定编号。")
    event = dict(id=uuid.uuid4().hex, channel="ic", seat=requester["id"], text=text)
    # Reuse the serialized private-work queue. Never copy the application into
    # the scheduler, player context, public conversation or a host batch.
    job = dict(id=jid, seat=host, channel="ic", event=event, text=text, epoch=jid,
               approval=ref, requesterOwner=requester.get("owner"),
               wakeReason="approval", wakeBy=requester["kind"], expires=time.time() + 86400)
    state.setdefault("encounterQueue", {})[jid] = job
    _clean(room)


def check_approval_scope(work, op, data):
    ref = work.get("approval")
    if not ref or op == "bridge.reply":
        return
    if (work.get("hasActions") or work.get("intents") or not isinstance(data, dict)
            or data.get("id") != ref["id"]):
        raise PermissionError("本次只能处理指定的一项申请")
    if ref["kind"] == "card":
        if op == "game.review" and set(data) == {"id", "approve"} and type(data["approve"]) is bool:
            return
    elif (op == "scene.approve" and set(data) == {"id", "scene", "decision"}
          and data["scene"] == ref["scene"] and data["decision"] in ("accept", "accept_teleport", "reject")):
        return
    raise PermissionError("审批任务不允许执行其他操作")


def _private_recipient(room, state, job):
    sid = job["seat"]
    if job.get("approval"):
        sid, _ = _approval_host(room, job["event"]["seat"])
        if not sid or combat_state(room).get("encounterWaiting"):
            return None
    if _host_busy(state, sid) or state.get("hosting") or state.get("mentions", {}).get(sid):
        return None
    return sid


def _release_revisions(room, state, now):
    # Wait behind IC, mentions and the preceding proposal's final receipt.
    # A private preparation neither resets nor consumes the public reply budget.
    queue = state.get("encounterQueue", {})
    for key, job in list(queue.items()):
        if sid := _private_recipient(room, state, job):
            del queue[key]
            job["seat"] = sid
            job.update(expires=now + JOB_TTL, process=_PROCESS,
                       deadline=time.monotonic() + JOB_TTL)
            state["jobs"][key] = job
    if not queue:
        state.pop("encounterQueue", None)


def queue_revision(room, actor, request):
    """Schedule a one-use return to the original host, even if still responding."""
    state = _state(room)
    jid = request["_job"] = uuid.uuid4().hex
    event = {"id": uuid.uuid4().hex, "channel": "ic", "seat": actor["id"],
             "speakerId": actor["owner"], "text": "请按本次私下复查意见重做战斗模板，提交新草案等待核对。"}
    job = dict(id=jid, seat=request["host"], channel="ic", text=event["text"], event=event,
               encounterRequest=request["id"], privateRevision=True, epoch=jid,
               wakeReason="manual", wakeBy="human", expires=time.time() + JOB_TTL)
    state.setdefault("encounterQueue", {})[jid] = job
    _clean(room)
    if jid in state["jobs"]:
        return "requested"
    if jid in state.get("encounterQueue", {}):
        return "queued"
    raise ValueError("原 AI 主持暂时无法接收重做请求，未打回。")


def _clean(room):
    state = _state(room)
    now, monotonic = time.time(), time.monotonic()
    cleared_seats = set()
    handoffs = []
    for lane in ("jobs", "mentions", "encounterQueue"):
        jobs = state.get(lane, {})
        for key, job in list(jobs.items()):
            seat = room["seats"].get(job["seat"])
            if (
                job.get("expires", 0) <= now
                or (job.get("process") == _PROCESS and job.get("deadline", 0) <= monotonic)
                or not _valid(room, job, seat)
                or (
                    lane == "mentions"
                    and (
                        _closed(room, job["channel"])
                        or not accepts_jobs(seat)
                        or seat.get("wake") == "manual"
                    )
                )
            ):
                del jobs[key]
                if lane in ("jobs", "encounterQueue"):
                    _drop_encounter(room, job)
                    cleared_seats.add(job["seat"])
                    if job.get("handoff"):
                        handoffs.append(job)
    for seat_id in cleared_seats:
        _reset_thinking(room, seat_id)
    for draft_id, draft in list(state["drafts"].items()):
        seat = room["seats"].get(draft["seat"])
        if not _valid(room, draft, seat) or not _has_reviewer(room, seat, draft):
            del state["drafts"][draft_id]
            if draft.get("handoff"):
                handoffs.append(draft)
    _release_handoffs(room, handoffs)
    pending = state.get("mentions", {})
    if pending:
        busy = _mention_busy(state)
        for seat_id, job in list(pending.items()):
            if seat_id not in busy and _activate(room, state, job):
                del pending[seat_id]
    _release_hosts(room, state, now)
    _release_revisions(room, state, now)
    return state


def _can_activate(room, state, job):
    channel = job["channel"]
    limit = _limit(room, channel)
    if limit <= 0:
        return False
    scope = _scope(channel)
    chains = state.get("chains", {})
    if scope in chains:
        count = chains[scope].get("count", 0)
    else:
        count = sum(
            item.get("count", 0)
            for key, item in chains.items()
            if key not in ("public", "private") and _scope(key) == scope
        )
    if _player_input(room, job) or count < limit:
        return True
    return _human_ooc_mention(job) and not _campaign_closed(room)


def needs_clean(room):
    state = room.get("scheduler")
    if not isinstance(state, dict):
        return False
    now = time.time()
    monotonic = time.monotonic()
    if any(_host_deadline(room, state, sid, queue) <= now
           for sid, queue in state.get("hosting", {}).items()):
        return True
    jobs_map = state.get("jobs", {})
    mentions_map = state.get("mentions", {})
    drafts_map = state.get("drafts", {})
    for work in state.get("encounterQueue", {}).values():
        if (work["expires"] <= now or _private_recipient(room, state, work)
                or not _valid(room, work, room["seats"].get(work["seat"]))):
            return True
    for lane, mapping in (("jobs", jobs_map), ("mentions", mentions_map)):
        for job in mapping.values():
            seat = room["seats"].get(job["seat"])
            if (
                job.get("expires", 0) <= now
                or (
                    job.get("process") == _PROCESS
                    and job.get("deadline", 0) <= monotonic
                )
                or not _valid(room, job, seat)
                or (
                    lane == "mentions"
                    and (
                        _closed(room, job["channel"])
                        or not accepts_jobs(seat)
                        or seat.get("wake") == "manual"
                    )
                )
            ):
                return True
    for draft in drafts_map.values():
        seat = room["seats"].get(draft["seat"])
        if not _valid(room, draft, seat) or not _has_reviewer(room, seat, draft):
            return True
    if mentions_map:
        busy_seats = _mention_busy(state)
        for seat_id, job in mentions_map.items():
            if seat_id not in busy_seats and _can_activate(room, state, job):
                return True
    return False


def next_expiry(room):
    state = room.get("scheduler")
    if not isinstance(state, dict):
        return None
    now = time.time()
    monotonic = time.monotonic()
    earliest = min(
        (
            due
            for sid, queue in state.get("hosting", {}).items()
            if math.isfinite(due := _host_deadline(room, state, sid, queue))
        ),
        default=None,
    )
    for queued in state.get("encounterQueue", {}).values():
        exp = queued["expires"]
        earliest = exp if earliest is None else min(earliest, exp)
    for job in state.get("jobs", {}).values():
        exp = job.get("expires")
        if isinstance(exp, (int, float)):
            earliest = exp if earliest is None else min(earliest, exp)
        if job.get("process") == _PROCESS and isinstance(job.get("deadline"), (int, float)):
            est = now + max(0.0, job["deadline"] - monotonic)
            earliest = est if earliest is None else min(earliest, est)
    return earliest


def maintain(room):
    if not needs_clean(room):
        return False
    before = (
        json.dumps(room.get("scheduler"), sort_keys=True, ensure_ascii=False),
        json.dumps(room.get("seats"), sort_keys=True, ensure_ascii=False),
    )
    _clean(room)
    after = (
        json.dumps(room.get("scheduler"), sort_keys=True, ensure_ascii=False),
        json.dumps(room.get("seats"), sort_keys=True, ensure_ascii=False),
    )
    return after != before


def combat_changed(room):
    state = _state(room)
    state["turn"] = state.get("turn", 0) + 1
    state.pop("refereeSource", None)
    for work in state["jobs"].values():
        if work.pop("advancing", False):
            # Only this job may finish speaking after its own successful game.next.
            work["advancedTo"] = _combat_round(room)
    _clean(room)


def _retry_host_batch(room, state, work, event_id):
    # Discard the old response and any unapproved intents. Do not replay
    # effects already applied by the host, or the moderated input itself.
    if "hostBatch" not in work or work.get("hasActions") or work.get("handoff"):
        return
    sid = work["seat"]
    if not auto_host(room, room["seats"].get(sid), retain_offline=True):
        return
    refs = [ref for ref in [*work["hostBatch"], work["event"]] if ref["id"] != event_id]
    if not refs:
        return
    now = time.time()
    # Retain the original reservation and position ahead of later input.
    # A fresh ID invalidates late replies and any cached model response.
    state.setdefault("hosting", {}).setdefault(sid, []).insert(0, {
        "id": uuid.uuid4().hex, "events": refs, "epoch": work["epoch"],
        "combatRound": work.get("combatRound"), "referee": work.get("referee", False),
        "due": now, "start": now, "sealed": True, "bytes": 0,
        "mention": work.get("wakeReason") == "mention" and work["event"]["id"] != event_id,
    })


def timeline_changed(room, event):
    import room as rooms

    state = _state(room)
    event_id = event.get("id")
    is_hidden = bool(event.get("hidden"))
    story_changed = (
        event["channel"] in ("ic", "system") and event.get("audience") is None and not event.get("acl")
    )
    if story_changed:
        room["storyRevision"] = event.get("revision", room.get("revision", 0) + 1)
    lost_referee = False
    # A moderated trigger must not survive as a stale reference in a batch.
    for sid, queue in list(state.get("hosting", {}).items()):
        for group in queue:
            group["events"] = [ref for ref in group["events"] if ref["id"] != event_id]
        lost_referee |= any(not group["events"] and group.get("referee") for group in queue)
        queue[:] = [group for group in queue if group["events"]]
        if not queue:
            del state["hosting"][sid]
    cleared_seats = set()
    handoffs = []
    for lane in ("jobs", "drafts", "mentions"):
        works = state.get(lane, {})
        for work_id, work in list(works.items()):
            # A host can have recalled any earlier public line. Retire its
            # cached prompt on corrections, even when the trigger is unchanged.
            host = (story_changed and work["channel"] == "ic" and lane != "mentions"
                    and room["seats"].get(work["seat"], {}).get("role") == "kp")
            if (
                (host or work["channel"] == event["channel"])
                and (seat := room["seats"].get(work["seat"]))
                and rooms.visible(room, seat, event)
                and (
                    host or is_hidden
                    or event_id is None
                    or (work.get("event") or {}).get("id") == event_id
                    or any(r["id"] == event_id for r in work.get("hostBatch", []))
                )
            ):
                del works[work_id]
                lost_referee |= bool(_referee(work) and "advancedTo" not in work)
                if (host and not is_hidden and lane == "jobs" and "hostBatch" not in work
                        and (work.get("event") or {}).get("id") != event_id
                        and not work.get("hasActions") and not _pending_intent_count(work)):
                    work["id"] = uuid.uuid4().hex
                    works[work["id"]] = work
                    continue
                if work.get("handoff"):
                    handoffs.append(work)
                if event_id is not None:
                    _retry_host_batch(room, state, work, event_id)
                if lane == "jobs":
                    cleared_seats.add(work["seat"])
    for seat_id in cleared_seats:
        _reset_thinking(room, seat_id)
    _release_handoffs(room, handoffs)
    if lost_referee:
        _restore_referee(room, state)


def _restore_referee(room, state):
    source = state.get("refereeSource")
    if source and not any(
        _referee(work) for lane in ("jobs", "drafts") for work in state[lane].values()
    ):
        # Reuse any remaining queued input; otherwise restore only the end
        # signal, never the withdrawn text, dice or already executed actions.
        event = source["event"]
        actor = room["seats"].get(event["seat"])
        if actor:
            wake_referee(room, actor, source["seat"], dict(event, id=uuid.uuid4().hex))


def cancel(room, seat_id):
    state = _state(room)
    state.get("mentions", {}).pop(seat_id, None)
    if state.get("refereeSource", {}).get("seat") == seat_id:
        state.pop("refereeSource")
    state.get("hosting", {}).pop(seat_id, None)
    for queue in state.get("hosting", {}).values():
        for group in queue:
            if group.get("players"):
                group["players"] = [item for item in group["players"] if item[1] != seat_id]
    for lane in ("jobs", "drafts", "encounterQueue"):
        for work_id, work in list(state.get(lane, {}).items()):
            if work["seat"] == seat_id:
                _drop_encounter(room, work)
                del state[lane][work_id]
    _reset_thinking(room, seat_id)


def fail_job(room, seat_id, job_id):
    state = _clean(room)
    queued = state.get("encounterQueue", {}).get(job_id)
    if queued:
        if queued["seat"] != seat_id:
            raise PermissionError("无权取消其他席位的任务")
        del state["encounterQueue"][job_id]
        _drop_encounter(room, queued)
        return True
    job = state["jobs"].get(job_id)
    if job is not None:
        if job["seat"] != seat_id:
            raise PermissionError("无权取消其他席位的任务")
        job = state["jobs"].pop(job_id)
        _drop_encounter(room, job)
        chain = state["chains"].get(_scope(job["channel"]))
        if ("hostBatch" not in job and not job.get("beforeHost")
                and chain and chain.get("epoch") == job.get("epoch")
                and chain["count"] > 0):
            chain["count"] -= 1
        _reset_thinking(room, seat_id)
        _release_handoff(room, job)
        _clean(room)
        return True
    return False


def seat_activity(room, seat_id):
    state = _clean(room)
    if any(draft["seat"] == seat_id for draft in state["drafts"].values()):
        return "draft"
    if any(job["seat"] == seat_id for job in state["jobs"].values()):
        return "thinking"
    return None


def seat_activities(room):
    state = _clean(room)
    activities = {job["seat"]: "thinking" for job in state["jobs"].values()}
    activities.update({draft["seat"]: "draft" for draft in state["drafts"].values()})
    return activities


def busy(room, seat_id):
    return seat_activity(room, seat_id) is not None


def _scope(channel):
    return "private" if channel.startswith("dm/") else "public"


def _chain(state, channel, reset=False):
    scope = _scope(channel)
    chains = state["chains"]
    if reset or scope not in chains:
        # Rooms created before scope-wide limits stored separate counters per channel.
        legacy = [
            chains.pop(key)
            for key in list(chains)
            if key not in ("public", "private") and _scope(key) == scope
        ]
        chains[scope] = (
            legacy[0]
            if len(legacy) == 1 and not reset
            else {
                "count": 0 if reset else sum(item["count"] for item in legacy),
                "epoch": uuid.uuid4().hex,
            }
        )
    return chains[scope]


def _limit(room, channel):
    return room["settings"].get(
        "privateLimit" if _scope(channel) == "private" else "publicLimit", 0
    )


def _claim(room, chain, channel):
    if chain["count"] >= _limit(room, channel):
        raise PermissionError("AI 连续发言已达上限")
    chain["count"] += 1


def wake(room, seat_id, event, manual=False, *, reason=None):
    import room as rooms

    actor = room["seats"].get(event.get("seat"))
    seat = room["seats"].get(seat_id)
    if manual and (
        not actor
        or actor.get("kind") != "human"
        or not (
            rooms.can(actor, "chat")
            or rooms.can(actor, "combat")
            or seat
            and rooms.manages(actor, seat)
        )
        or not rooms.channel_access(room, actor, event.get("channel", ""), True)
    ):
        return None
    if manual and event.get("channel") == "ic" and auto_host(room, seat):
        pre_queue = _state(room).get("hosting", {}).get(seat_id)
        queued_id = pre_queue[0]["id"] if pre_queue else None
        state = _clean(room)
        if queued_id and queued_id in state["jobs"]:
            state["jobs"][queued_id]["wakeReason"] = "manual"
            return queued_id
        queue = state.get("hosting", {}).get(seat_id)
        if not queue and (state.get("hosting") or any(
            "hostBatch" in work for lane in ("jobs", "drafts") for work in state[lane].values()
        )):
            return None
        if queue and queue[0].get("combatRound") and _host_busy(state, seat_id):
            return None
        if queue and not _host_busy(state, seat_id):
            # Clicking wake during the quiet window should expedite the same
            # player input, not create a second reply to a synthetic trigger.
            group = queue[0]
            group["manual"] = True
            group["sealed"] = True
            group["due"] = time.time()
            _release_hosts(room, state, group["due"])
            # Expediting skips the quiet window, not the players' turns.
            return group["id"]
    return _wake(room, seat_id, event, manual, "manual" if manual else reason)


def wake_encounter(room, actor, seat_id, request):
    """Reserve an idle host for a private preparation, never commandeer an IC reply."""
    import room as rooms

    state = _clean(room)
    if (not rooms.channel_access(room, actor, "ic", True)
            or busy(room, seat_id) or state.get("hosting") or state.get("mentions", {}).get(seat_id)):
        raise ValueError("主持正在处理其他任务，请稍后再试")
    event = {"id": uuid.uuid4().hex, "channel": "ic", "seat": actor["id"],
             "speakerId": actor["owner"], "text": "请按本次私下申请整理战斗模板，提交草案，等待核对。"}
    job_id = _wake(room, seat_id, event, True, "manual")
    if not job_id:
        raise ValueError("目标 AI 目前不能接收建模请求")
    state["jobs"][job_id]["encounterRequest"] = request
    return job_id


def _active_ic(state):
    return any(
        work["channel"] == "ic"
        for lane in ("jobs", "drafts")
        for work in state.get(lane, {}).values()
    )


def _human_ooc_mention(job):
    return (
        job.get("channel") == "ooc"
        and job.get("wakeReason") == "mention"
        and job.get("wakeBy") == "human"
    )


def _player_input(room, job):
    # A human IC event offers each eligible player one response. The public
    # chain limit still guards AI-initiated follow-ups, OOC and combat.
    return (
        job.get("wakeBy") == "human" and job.get("wakeReason") in ("free", "mention")
        and job["channel"] == "ic" and room.get("kind") != "lounge"
        and room["seats"].get(job["seat"], {}).get("role") == "pl"
        and combat_state(room).get("mode") != "combat"
    )


def _activate(room, state, job, manual=False, *, transfer=False):
    channel = job["channel"]
    chain = _chain(state, channel, reset=manual)
    if not manual and chain["count"] >= _limit(room, channel):
        if not _limit(room, channel) or not (
            (not transfer and _player_input(room, job))
            or (_human_ooc_mention(job) and not _campaign_closed(room))
        ):
            return False
    chain["count"] += 1
    job["epoch"] = chain["epoch"]
    state["jobs"][job["id"]] = job
    return True


def _wake(room, seat_id, event, manual, reason, *, connecting=False):
    state = _clean(room)
    seat = room["seats"].get(seat_id)
    channel = event.get("channel", "")
    if _closed(room, channel) or (
        channel not in ("ic", "ooc") and not channel.startswith("dm/")
    ):
        return None
    work = {"seat": seat_id, "channel": channel, "event": event}
    if not _valid(room, work, seat) or (not connecting and not accepts_jobs(seat)):
        return None
    if not manual and (seat.get("wake") == "manual" or not _limit(room, channel)):
        return None
    actor = room["seats"].get(event.get("seat"), {})
    source = actor.get("kind")
    is_human_mention = reason == "mention" and source == "human"
    active = next((job for job in state["jobs"].values() if job["seat"] == seat_id), None)
    drafting = any(draft["seat"] == seat_id for draft in state["drafts"].values())
    active_reason = active.get("wakeReason") if active else None
    replace_background = (
        is_human_mention
        and active
        and not active.get("beforeHost") and "hostBatch" not in active
        and (channel == active["channel"] or active["channel"] != "ic")
        and (
            active_reason in ("free", "direct")
            or (active_reason == "mention" and active.get("wakeBy") == "ai")
        )
        and not (active["channel"] == "ic" and active.get("turn") is not None)
        and seat.get("status") != "thinking"
        and not active.get("hasActions")
        and not active.get("handoff")
        and not _pending_intent_count(active)
    )
    if (active or drafting) and not is_human_mention:
        return None
    job = {
        **work,
        "id": uuid.uuid4().hex,
        "text": event.get("text", ""),
        "event": copy.deepcopy(event),
        "expires": time.time() + JOB_TTL,
        "process": _PROCESS,
        "deadline": time.monotonic() + JOB_TTL,
        "turn": copy.deepcopy(_turn(room)),
    }
    if channel == "ic" and seat.get("role") == "kp":
        import encounters

        if cleanup := encounters.cleanup_order(room, seat, event):
            job["templateCleanup"] = cleanup
    if reason:
        job["wakeReason"] = reason
    if source in ("human", "ai"):
        job["wakeBy"] = source
    if (active and not replace_background) or drafting:
        # Keep one explicit request per seat without disturbing a reply in progress.
        state.setdefault("mentions", {})[seat_id] = job
        return None
    if not _activate(room, state, job, manual):
        return None
    state.get("mentions", {}).pop(seat_id, None)
    if replace_background:
        del state["jobs"][active["id"]]
    return job["id"]


def _wake_combat(room, actor, seat_id, event, kind, *, from_reaction=False):
    human = actor.get("kind") == "human"
    event = dict(event, speakerId=actor["owner"] if human else actor["id"])
    identifier = _wake(room, seat_id, event, manual=human, reason="turn")
    if identifier:
        if identifier in _state(room)["jobs"]:
            task = _state(room)["jobs"][identifier]
            task["combatKind"] = kind
            if kind == "referee" and (pending := combat_state(room).get("encounterRulings")):
                task["rulingRequests"] = [rid for rid, _ in pending]
        return identifier
    if _closed(room, "ic"):
        return None
    state = _state(room)
    for lane in ("jobs", "drafts"):
        for work in state[lane].values():
            if work["seat"] == seat_id:
                # The previous turn may finish while this seat is still replying.
                work["handoff"] = {
                    "kind": kind,
                    "turn": copy.deepcopy(_turn(room)),
                    "event": copy.deepcopy(event),
                    "fromReaction": bool(from_reaction),
                }
                return None
    return None


def _fallback_combat_actor(room, *, exclude_seat=None):
    import room as rooms

    seats = [
        s
        for s in room.get("seats", {}).values()
        if exclude_seat is None or s["id"] != exclude_seat
    ]
    for predicate in (
        lambda s: s.get("kind") == "human" and s.get("role") == "kp",
        lambda s: s.get("kind") == "human" and rooms.can(s, "combat"),
        lambda s: rooms.can(s, "combat"),
        lambda s: s.get("kind") == "human",
        lambda _s: True,
    ):
        found = next((s for s in seats if predicate(s)), None)
        if found is not None:
            return found
    return None


def on_seat_removed(room, sid):
    state = room.get("scheduler")
    if not isinstance(state, dict):
        return
    current_turn = _turn(room)
    for lane in ("jobs", "drafts"):
        for work in state.get(lane, {}).values():
            handoff = work.get("handoff")
            if not isinstance(handoff, dict):
                continue
            if handoff.get("turn") != current_turn:
                work.pop("handoff", None)
                continue
            event = handoff.get("event")
            if isinstance(event, dict) and event.get("seat") == sid:
                exclude = work["seat"] if handoff.get("kind") == "referee" else None
                fallback = _fallback_combat_actor(room, exclude_seat=exclude)
                if fallback is not None:
                    event["seat"] = fallback["id"]
                    event["speakerId"] = (
                        fallback["owner"]
                        if fallback.get("kind") == "human"
                        else fallback["id"]
                    )


def _release_handoff(room, work):
    handoff = work.get("handoff")
    if not handoff or handoff.get("turn") != _turn(room):
        return
    game = combat_state(room)
    if game.get("mode") != "combat":
        return
    if handoff.get("kind") == "referee":
        if not game.get("ended"):
            return
    else:
        if game.get("ended") or _turn_seat(game) != work["seat"]:
            return
    event = copy.deepcopy(handoff["event"])
    actor = room["seats"].get(event.get("seat"))
    if actor is None:
        exclude = work["seat"] if handoff.get("kind") == "referee" else None
        actor = _fallback_combat_actor(room, exclude_seat=exclude)
        if actor is None:
            return
        event["seat"] = actor["id"]
        event["speakerId"] = (
            actor["owner"] if actor.get("kind") == "human" else actor["id"]
        )
    if handoff["kind"] == "referee":
        wake_referee(room, actor, work["seat"], event)
    else:
        wake_turn(
            room,
            actor,
            work["seat"],
            event,
            from_reaction=bool(handoff.get("fromReaction")),
        )


def wake_turn(room, actor, seat_id, event, *, from_reaction=False):
    import room as rooms

    if (
        not (rooms.can(actor, "combat") or from_reaction)
        or _turn_seat(combat_state(room)) != seat_id
        or event.get("channel") != "ic"
        or event.get("seat") != actor["id"]
    ):
        return None
    return _wake_combat(
        room, actor, seat_id, event, "turn", from_reaction=from_reaction
    )


def wake_referee(room, actor, seat_id, event):
    import room as rooms

    game = combat_state(room)
    unit = game.get("currentUnit")
    referee = room["seats"].get(seat_id)
    if (
        game.get("mode") != "combat"
        or not game.get("ended")
        or not unit
        or not referee
        or not rooms.can(referee, "combat")
        or seat_id == actor["id"]
        or (
            actor["id"] not in (unit.get("controller"), unit.get("seat"))
            and not rooms.can(actor, "combat")
        )
        or event.get("channel") != "ic"
        or event.get("seat") != actor["id"]
    ):
        return None
    # Keep the actual End action separate from retractable player inputs.
    state = _state(room)
    state["refereeSource"] = {"seat": seat_id, "event": copy.deepcopy(event)}
    # If the player clicks End during the quiet window, the last pending
    # batch owns the handoff. Do not race it with a second referee task.
    queue = _state(room).get("hosting", {}).get(seat_id)
    if queue and queue[-1].get("combatRound") == _combat_round(room):
        final = queue[-1]
        final.update(referee=True, sealed=True, due=time.time())
        _release_hosts(room, _state(room), time.time())
        return final["id"]
    return _wake_combat(room, actor, seat_id, event, "referee")


def resume_after_ruling(room, waiting):
    """Resume open rulings or the existing end signal after the last manual die."""
    state = _state(room)
    game = combat_state(room)
    if game.get("encounterWaiting"):
        return
    if not game.get("ended"):
        sid = waiting["by"]
        live = {rid for rid, _ in game.get("encounterRulings", ())}
        remaining = live.intersection(waiting.get("remainingRulings", ()))
        active = room.get("game", {}).get("encounters", {}).get("active", {})
        refs = [copy.deepcopy(r["_rulingRef"]) for r in active.get("pending", ())
                if r["id"] in remaining]
        # Reuse the event cursor of the question/answer job, never its text.
        # Without it an older receipt would cut off the player's clarification.
        for ref in refs:
            through = waiting.get("rulingThrough")
            if type(through) is int and through > ref["id"]:
                ref["through"] = through
        if (not refs or not auto_host(room, room["seats"].get(sid))
                or any(state.get("hosting", {}).values())):
            return
        now = time.time()
        state.setdefault("hosting", {}).setdefault(sid, []).append(dict(
            id=uuid.uuid4().hex, events=refs[-HOST_BATCH_SIZE:], epoch=_chain(state, "ic")["epoch"],
            combatRound=_combat_round(room), due=now, start=now, sealed=True,
            bytes=0, mention=False))
        _release_hosts(room, state, now)
        return
    source = state.get("refereeSource")
    if not source:
        return
    if any(_referee(work) and not work.get("beforeEncounterWait")
           for lane in ("jobs", "drafts") for work in state[lane].values()):
        return
    event = source["event"]
    actor = room["seats"].get(event.get("seat"))
    if actor:
        # A still-in-flight job receives a handoff, never concurrent work.
        wake_referee(room, actor, source["seat"], dict(event, id=uuid.uuid4().hex))


def _mention_budget(room, state, channel):
    """Slots one human message may still spend without freeing in-flight work."""
    limit = _limit(room, channel)
    if limit <= 0:
        return 0
    chain = state["chains"].get(_scope(channel), {"count": 0})
    return max(1, limit - chain["count"])


def combat_host(room, candidates, *, mentions=()):
    """Keep one input stream. Explicit corrections precede a bare advance."""
    state = _state(room)
    candidates = list(candidates)
    pending = [work for lane in ("jobs", "drafts") for work in state[lane].values()
               if "advancedTo" not in work and _handling_combat(work)]
    for sid in candidates:
        if state.get("hosting", {}).get(sid) or any(
            work["seat"] == sid and work.get("combatRound") for work in pending
        ):
            return sid
    for sid in candidates:
        if sid in mentions or any(work["seat"] == sid for work in pending):
            return sid
    return next(iter(candidates), None)


def on_encounter_ruling(room, sid, event, request):
    """Wake one auto KP with a reference, never the contents of a private event."""
    acl = event.get("acl") or {}
    active = room.get("game", {}).get("encounters", {}).get("active", {})
    if (event.get("channel") != "system" or event.get("kind") != "human"
            or event.get("hidden") or acl.get("permission") != "combat"
            or event.get("seat") not in acl.get("direct", ())
            or sid not in (event.get("audience") or ())
            or not any(r["id"] == request for r in active.get("pending", []))
            or _combat_round(room) is None or not auto_host(room, room["seats"].get(sid))):
        return
    state = _clean(room)
    _chain(state, "ic", reset=True)
    _queue_host(room, state, sid, event, False, players={}, connecting=(), deliveries={},
                deferred={}, ruling=request)


def check_ruling_scope(work, op, data):
    """Automatic batches cannot complete a different player's later request."""
    if op != "game.encounter_rule" or not (work.get("combatRound") or _referee(work)):
        return
    allowed = set(work.get("rulingRequests", ()))
    allowed.update(r["encounterRuling"] for r in [work["event"], *work.get("hostBatch", ())]
                   if r.get("encounterRuling"))
    if not isinstance(data, dict) or not isinstance(data.get("request"), str) or data["request"] not in allowed:
        raise PermissionError("仅可处理本批收到的战棋裁定请求")


def retire_ruling(room, request, resolved_by):
    """An external cancellation must not discard the other inputs of a batch."""
    state = _state(room)
    lost_referee = False
    for sid, queue in list(state.get("hosting", {}).items()):
        for group in queue:
            group["events"] = [r for r in group["events"] if r.get("encounterRuling") != request]
        lost_referee |= any(not g["events"] and g.get("referee") for g in queue)
        queue[:] = [g for g in queue if g["events"]]
        if not queue:
            del state["hosting"][sid]
    for lane in ("jobs", "drafts"):
        for key, work in list(state[lane].items()):
            if work["seat"] == resolved_by or "hostBatch" not in work:
                continue
            ref = next((r for r in [work["event"], *work["hostBatch"]]
                        if r.get("encounterRuling") == request), None)
            if not ref:
                continue
            live = room.get("game", {}).get("encounters", {}).get("active", {}).get("pending", [])
            open_ids = {r["id"] for r in live}
            if work.get("hasActions") and any(
                not r.get("encounterRuling") or r["encounterRuling"] in open_ids
                for r in [work["event"], *work["hostBatch"]]
            ):
                # Keep the same job and its receipts. Replacing its ID would
                # either replay a committed die or lose the other inputs. The
                # canceled request is no longer in the live pending list.
                continue
            del state[lane][key]
            _retry_host_batch(room, state, work, ref["id"])
            lost_referee |= bool(_referee(work) and "advancedTo" not in work)
            if lane == "jobs":
                _reset_thinking(room, work["seat"])
    if lost_referee:
        _restore_referee(room, state)


def on_public_roll(room, sid, event):
    """Queue a human's public roll for the host in free play or combat."""
    if (event.get("channel") != "system" or event.get("kind") != "human"
            or event.get("audience") is not None or event.get("acl") or event.get("hidden")
            or not auto_host(room, room["seats"].get(sid))):
        return
    state = _clean(room)
    _chain(state, "ic", reset=True)
    _queue_host(room, state, sid, event, False, players={}, connecting=(), deliveries={}, deferred={},
                public_roll=True)


def on_event(room, event, targets, *, connecting=()):
    channel = event.get("channel", "")
    if channel not in ("ic", "ooc") and not channel.startswith("dm/"):
        return {}, {}
    source = room["seats"].get(event.get("seat"), {})
    from_human = source.get("kind") == "human"
    state = _clean(room)
    if from_human:
        if (
            channel != "ooc"
            or _campaign_closed(room)
            or (targets and not _active_ic(state))
        ):
            _chain(state, channel, reset=True)
    elif source.get("kind") == "ai":
        # Replies reserve their slot when scheduled; tool sends need a slot too.
        sending = state.get("sending")
        if sending and sending[:2] == (source["id"], channel):
            # The player replies and final ruling belong to the same human
            # turn. Publish them normally, without starting another AI round.
            if sending[2]:
                return {}, {}
        else:
            if _closed(room, channel):
                raise PermissionError("AI 自动响应已暂停")
            _claim(room, _chain(state, channel), channel)
            # Tool messages are visible, but cannot start an independent
            # adjudication (including an @KP) alongside a hosted turn.
            if channel == "ic" and (state.get("hosting") or any(
                "hostBatch" in work for lane in ("jobs", "drafts") for work in state[lane].values()
            )):
                return {}, {}
    choices = targets if isinstance(targets, dict) else dict.fromkeys(targets)
    if _closed(room, channel):
        return {
            sid: {"status": "not_sent", "reason": "unavailable"}
            for sid, reason in choices.items()
            if from_human and reason == "mention"
        }, {}
    # A human OOC mention may run alongside a reserved IC turn. Bound that
    # exception per message, counting only seats actually queued or woken.
    capped = from_human and channel == "ooc"
    allowance = _mention_budget(room, state, channel) if capped else None
    deliveries, deferred = {}, {}
    ordered = sorted(choices, key=lambda sid: choices[sid] != "mention")
    # Group players and their referee together. Only the oldest group runs.
    hosts = []
    if from_human and channel == "ic":
        hosts = [
            sid for sid in ordered
            if choices[sid] in ("mention", "host") and sid not in connecting
            and auto_host(room, room["seats"].get(sid))
        ]
    players = {}
    combat = _combat_round(room)
    if hosts and combat:
        chosen = combat_host(room, hosts, mentions={sid for sid in hosts if choices[sid] == "mention"})
    elif hosts:
        chosen = hosts[0]
        for pid in ordered:
            player = room["seats"].get(pid, {})
            if (player.get("role") == "pl" and player.get("kind") == "ai"
                    and player.get("wake") != "manual"
                    and (pid in connecting or _player_allowed(room, pid, choices[pid]))):
                players[pid] = choices[pid]
    for seat_id in ordered:
        reason = choices[seat_id]
        mention = from_human and reason == "mention"
        if seat_id in players:
            continue
        if seat_id in hosts:
            if mention and seat_id != chosen:
                deliveries[seat_id] = {"status": "not_sent", "reason": "limit"}
            continue
        if mention and capped and not allowance:
            deliveries[seat_id] = {"status": "not_sent", "reason": "limit"}
            continue
        pending = state.get("mentions", {}).get(seat_id)
        job = _wake(room, seat_id, event, False, reason, connecting=seat_id in connecting)
        if not mention:
            continue
        seat = room["seats"].get(seat_id, {})
        if job and seat_id in connecting:
            # Count this mention against the current message's budget, but wait
            # for the destination lease before making it runnable.
            deferred[seat_id] = state["jobs"].pop(job)
            deliveries[seat_id] = {"status": "connecting"}
        elif job:
            deliveries[seat_id] = {"status": "scheduled"}
        elif state.get("mentions", {}).get(seat_id) is not pending:
            deliveries[seat_id] = {"status": "queued"}
        else:
            reason = "limit"
            if seat.get("wake") == "manual":
                reason = "manual"
            elif not _valid(room, {"channel": channel, "event": event}, seat):
                reason = "unavailable"
            deliveries[seat_id] = {"status": "not_sent", "reason": reason}
            continue
        if capped:
            allowance -= 1
    if hosts:
        sid = chosen
        explicit = choices[sid] == "mention"
        status = _queue_host(room, state, sid, event, explicit, players, connecting, deliveries, deferred)
        if explicit:
            deliveries[sid] = {"status": status} if status else {"status": "not_sent", "reason": "limit"}
    if deferred:
        chain = _chain(state, channel)
        # A disconnected seat must not consume capacity in subsequent events.
        chain["count"] -= sum(job.get("epoch") == chain["epoch"] for job in deferred.values())
    return deliveries, deferred


def resume_move_mention(room, seat, job):
    channel = job["channel"]
    if job.get("hostGroup"):
        state = _state(room)
        now = time.time()
        for queue in state.get("hosting", {}).values():
            for group in queue:
                if group["id"] != job["hostGroup"]:
                    continue
                deadline = group.get("transfers", {}).pop(job["id"], 0)
                event_id = job["event"]["id"]
                if (deadline > now and _player_allowed(room, seat["id"], "mention")
                        and _valid(room, job, seat)
                        and any(ref["id"] == event_id for ref in group["events"])):
                    group.setdefault("players", []).append([event_id, seat["id"], "mention"])
                    _release_hosts(room, state, now)
                return
        return  # Never resurrect a transfer after a ruling, freeze or rollback.
    if (
        not _closed(room, channel)
        and _limit(room, channel) > 0
        and accepts_jobs(seat)
        and seat.get("wake") != "manual"
        and _valid(room, job, seat)
    ):
        state = _state(room)
        if _chain(state, channel)["epoch"] != job["epoch"]:
            # A later human message opened a new chain. The earlier message
            # already admitted this reply under its own budget.
            state["jobs"][job["id"]] = job
        else:
            # This epoch can have filled while the seat was connecting. An
            # exhausted move mention must never spend a later message's slot.
            _activate(room, state, job, transfer=True)


def _job(room, seat, job_id):
    state = _clean(room)
    job = state["jobs"].get(job_id)
    if (
        not job
        or _closed(room, job["channel"])
        or job["seat"] != seat["id"]
        or not accepts_jobs(seat)
    ):
        raise PermissionError("任务已结束或无权回复")
    return state, job


def jobs(room, seat_id):
    import room as rooms

    state = _clean(room)
    seat = room["seats"].get(seat_id)
    if not seat or _closed(room) or not accepts_jobs(seat):
        return []
    game = combat_state(room)
    current_unit = game.get("currentUnit") or {}
    combat_ready = (
        seat.get("status") in ("online", "idle", "thinking")
        and seat.get("wake") != "manual"
        and not _campaign_closed(room)
        and game.get("mode") == "combat"
    )
    public_player_turn = (
        combat_ready
        and seat.get("role") == "pl"
        and _turn_seat(game) == seat_id
        and not current_unit.get("hidden")
    )
    gm_combat = combat_ready and rooms.can(seat, "combat")

    def is_combat_decision(job):
        if job.get("wakeReason") != "turn" or job.get("channel") != "ic":
            return False
        if public_player_turn:
            return True
        if gm_combat:
            if job.get("combatKind") == "referee":
                return bool(game.get("ended") and current_unit)
            return _turn_seat(game) == seat_id or bool(
                game.get("ended") and current_unit
            )
        return False

    return [
        {
            **{key: job[key] for key in ("id", "seat", "channel", "text", "expires")},
            **{key: job[key] for key in ("wakeReason", "wakeBy") if key in job},
            **{k: job[k] for k in ("encounterRequest", "encounterPrepared", "rulingRequests", "finishOnly", "approval") if k in job},
            **({"decision": "combat"} if is_combat_decision(job) else {}),
            **({"hostBatch": job["hostBatch"]} if "hostBatch" in job else {}),
            **({"combatHost": "referee" if job.get("referee") else
                "npc" if _npc_authority(room, game, job) else "ruling"}
               if job.get("combatRound") else {}),
            **({"combatHost": "advance"} if job.get("combatKind") == "referee" else {}),
            "event": rooms.public_event(
                {**copy.deepcopy(job["event"]), "hidden": False}
            ),
        }
        for job in state["jobs"].values()
        if job["seat"] == seat_id
    ]


def _pending_intent_count(work):
    return (
        len(work.get("intents", []))
        + ("finishTurn" in work)
        + bool(work.get("finishArchive"))
    )


def _renew_job(room, jobs, key, job):
    """Keep the event, turn, queue position, expiry and handoff, not a stale dispatch key."""
    del jobs[key]
    job["id"] = uuid.uuid4().hex
    if rid := job.get("encounterRequest"):
        pending = room.get("game", {}).get("encounters", {}).get("requests", {}).get(rid)
        if not pending or pending.get("_job") != key:
            _reset_thinking(room, job["seat"])
            return
        pending["_job"] = job["id"]
    jobs[job["id"]] = job


def _player_turn_input(room, work):
    """Only the same AI player in the same live turn may finish a committed move."""
    return (
        work.get("combatKind") == "turn"
        and room["seats"].get(work["seat"], {}).get("role") == "pl"
        and work.get("turn") == _turn(room)
        and _turn_seat(combat_state(room)) == work["seat"]
    )


def _fresh_turn_cue(work, *, finish_only):
    # Never re-use draft prose or replay model instructions across an ACL change.
    text = (
        "本回合已有操作执行。请核对现有记录，不得重做。只能回复，或明确决定结束本人的行动时提交 game.end_turn。"
        if finish_only else "请按当前回合或临时响应重新决定自己的行动。"
    )
    work.update(text=text, wakeReason="turn", wakeBy="ai",
                event=dict(id=uuid.uuid4().hex, channel="ic", text=text, seat=work["seat"]))
    if finish_only:
        work["finishOnly"] = True


def refresh_access_jobs(room):
    """A cancelled model prompt cannot occupy its seat until the ten-minute timeout."""
    if not room.get("scheduler"):
        return
    # Apply ordinary live authorization and channel checks before any reissue.
    state = _clean(room)
    jobs = state["jobs"]
    handoffs = []
    lost_referee = False
    # A submitted host draft (including free exploration) also belongs to
    # the old authority. Keep only its input references and human review.
    for key, draft in list(state["drafts"].items()):
        if draft.get("approval"):
            del state["drafts"][key]
            draft.update(text=draft["event"].get("text", "请重新核对指定申请。"),
                         expires=time.time() + JOB_TTL, process=_PROCESS,
                         deadline=time.monotonic() + JOB_TTL, wakeReason="approval", wakeBy="human")
            jobs[key] = draft
            continue
        if "hostBatch" not in draft and not _handling_combat(draft) and draft.get("combatKind") != "turn":
            continue
        del state["drafts"][key]
        player = _player_turn_input(room, draft)
        if (room["seats"][draft["seat"]].get("draft") and
                (player or ("hostBatch" in draft and not draft.get("hasActions") and "advancedTo" not in draft))):
            draft.pop("name", None)
            draft.update(text="", expires=time.time() + JOB_TTL, process=_PROCESS,
                         deadline=time.monotonic() + JOB_TTL)
            if player:
                _fresh_turn_cue(draft, finish_only=bool(draft.get("hasActions")))
            else:
                draft["wakeBy"] = "human"
            jobs[key] = draft
        else:
            if draft.get("handoff"):
                handoffs.append(draft)
            lost_referee |= bool(_referee(draft) and "advancedTo" not in draft)
    for key, job in list(jobs.items()):
        finish = job.get("hasActions") and _player_turn_input(room, job)
        if not (job.get("encounterPrepared") or job.get("encounterPause")) and (finish or not job.get("hasActions")):
            if finish:
                _fresh_turn_cue(job, finish_only=True)
            # A staged command has not run. Drop its payload and reservations,
            # never the input that prompted the draft.
            for field in ("intents", "intentBytes", "settlements", "finishTurn", "finishArchive", "_puzzle"):
                job.pop(field, None)
            _renew_job(room, jobs, key, job)
            continue
        # A new key would also give writes new idempotency keys. Never replay
        # an executed effect or carry staged actions into different authority.
        del jobs[key]
        _drop_encounter(room, job)
        _reset_thinking(room, job["seat"])
        if job.get("handoff"):
            handoffs.append(job)
        lost_referee |= bool(_referee(job) and "advancedTo" not in job)
    _release_handoffs(room, handoffs)
    if lost_referee and not combat_state(room).get("encounterWaiting"):
        _restore_referee(room, state)
    _clean(room)


def refresh_library_jobs(room):
    """Retain the trigger and its reserved slot, but invalidate cached prompts."""
    import room as rooms

    jobs = _clean(room)["jobs"]
    for key, job in list(jobs.items()):
        if not rooms.can(room["seats"][job["seat"]], "modules"):
            continue
        if job.get("hasActions") or _pending_intent_count(job):
            # Replaying this job under a new ID could repeat a committed action.
            raise ValueError("AI 主持正在结算操作，请等它完成本轮回复后再修改资料")
        _renew_job(room, jobs, key, job)


def preserve_job(room, seat, job_id, op=None):
    _, job = _job(room, seat, job_id)
    job["hasActions"] = True
    if (_referee(job) or job.get("npcTurn")) and op == "game.next":
        job["advancing"] = True


def _check_advance_is_last(work, earlier):
    if (_referee(work) or work.get("npcTurn")) and any(i["op"] == "game.next" for i in earlier):
        raise PermissionError("交接草稿的回合推进必须是最后一个操作")


def _check_draft_end(work, intents):
    if work.get("finishOnly") and any(i["op"] != "game.end_turn" for i in intents):
        raise PermissionError("已有操作执行，当前仅可由本人结束行动或回复")
    # One end closes the current response OR the underlying turn, never both.
    # Also validate legacy drafts before executing their first intent.
    if sum(i["op"] == "game.end_turn" for i in intents) > 1:
        raise PermissionError("一份草稿只能结束一次行动或临时响应")


def stage(room, seat, job_id, op, data):
    state, job = _job(room, seat, job_id)
    if not seat.get("draft") or seat.get("role") == "observer":
        raise PermissionError("无权使用草稿操作")
    if not (
        op.startswith(("game.", "scene.")) or op in ("module.save", "thread.create")
    ):
        raise PermissionError("该操作不能加入草稿")
    check_intent(room, seat, op, data, work_id=job_id)
    size = len(
        json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    staged = sum(
        work.get("intentBytes", 0)
        for lane in ("jobs", "drafts")
        for work in state[lane].values()
    )
    intents = job.setdefault("intents", [])
    _check_advance_is_last(job, intents)
    _check_draft_end(job, [*intents, {"op": op}])
    if _pending_intent_count(job) >= MAX_INTENTS or staged + size > MAX_STAGED_BYTES:
        raise ValueError("草稿操作超过上限")
    intents.append({"op": op, "data": copy.deepcopy(data)})
    job["intentBytes"] = job.get("intentBytes", 0) + size
    return {"staged": True}


_CLOSE_OPS = frozenset({"game.end_turn", "game.next", "game.mode", "game.focus", "room.archive"})


def encounter_wait(room, waiting=None):
    """A new human die invalidates earlier AI requests to close or advance play."""
    state = room.get("scheduler", {})
    for lane in ("jobs", "drafts"):
        for work in state.get(lane, {}).values():
            if work.get("channel") != "ic":
                continue
            work["beforeEncounterWait"] = True
            if (waiting and waiting.get("ruling") and waiting["by"] == work["seat"]
                    and "hostBatch" in work and work.get("combatRound")):
                # Follow-up answers may carry only inherited IDs. Freeze the
                # delivered set, never the player's accompanying messages.
                waiting["rulingThrough"] = work["event"].get("through", work["event"]["id"])
                waiting["remainingRulings"] = [
                    rid for rid in work.get("rulingRequests", ()) if rid != waiting["ruling"]
                ]
            closing = "finishTurn" in work or work.get("finishArchive") or any(
                item.get("op") in _CLOSE_OPS for item in work.get("intents", [])
            )
            if closing:
                work.pop("finishTurn", None)
                work.pop("finishArchive", None)
                work.pop("intents", None)
                work.pop("intentBytes", None)
                work["encounterPause"] = "出现新的玩家掷骰请求，原有的回合或封存指令已取消。"
                if lane == "drafts":
                    work["text"] = work["encounterPause"]


def allow_after_wait(room, job, op):
    if op in _CLOSE_OPS and (job.get("beforeEncounterWait") or job.get("encounterPause")
                              or combat_state(room).get("encounterWaiting")):
        raise PermissionError("已有新的玩家掷骰请求，请核对最新回合后再操作")


def pause_encounter(room, op, receipt):
    """Stop a batch at a human decision, even when the action came from a draft."""
    if op == "game.encounter_act" and (receipt or {}).get("status") == "manual":
        return "本次战棋行动等待主持裁定，尚未结算。"
    if op in ("scene.move", "scene.approve", "game.encounter_act", "game.encounter_rule", "game.next", "game.focus"):
        if combat_state(room).get("encounterWaiting"):
            return "战棋行动正在等待玩家掷骰，尚未结算。"
    return None


def defer_end_turn(room, seat, job_id, data):
    """Hold a turn close until the active job's concluding prose is published."""
    import room as rooms

    _, job = _job(room, seat, job_id)
    check_intent(room, seat, "game.end_turn", data)
    game = combat_state(room)
    allow_after_wait(room, job, "game.end_turn")
    unit = game.get("currentUnit")
    reaction = game.get("reaction")
    if game.get("mode") != "combat":
        raise ValueError("当前没有可结束的行动")
    if reaction and reaction.get("seat") == seat["id"]:
        if seat.get("role") == "observer":
            raise PermissionError("无权结束此单位的行动")
    else:
        if not unit or game.get("ended"):
            raise ValueError("当前没有可结束的行动")
        if seat.get("role") == "observer" or (
            not rooms.can(seat, "combat")
            and seat["id"] not in (unit.get("seat"), unit.get("controller"))
        ):
            raise PermissionError("无权结束此单位的行动")
    if _pending_intent_count(job) >= MAX_INTENTS and "finishTurn" not in job:
        raise ValueError("草稿操作超过上限")
    job["finishTurn"] = copy.deepcopy(_turn(room))
    return {"staged": True}


def defer_archive(room, seat, job_id, data):
    """Bind campaign closure to this primary KP's concluding public IC reply."""
    _, job = _job(room, seat, job_id)
    if seat.get("role") != "kp" or job["channel"] != "ic":
        raise PermissionError("只有主主持的场内任务可以封存战役")
    allow_after_wait(room, job, "room.archive")
    _check_advance_is_last(job, job.get("intents", ()))
    check_intent(room, seat, "room.archive", data)
    if set(data) != {"archived"} or data["archived"] is not True:
        raise PermissionError("AI 只能主动封存战役")
    if _pending_intent_count(job) >= MAX_INTENTS and not job.get("finishArchive"):
        raise ValueError("草稿操作超过上限")
    job["finishArchive"] = True
    return {"staged": True}


def _send(room, state, seat, work, text, emit_chat, puzzle=None):
    if work.get("approval"):
        return {"reviewed": True}  # private receipt only
    channel = work["channel"]
    check_chat(room, seat, channel, text)
    # Scheduled jobs and drafts already reserved their reply slot when activated;
    # concurrent human messages advancing chain.epoch must not reject them with 403.
    coordinated = "hostBatch" in work or bool(work.get("beforeHost")) or _player_input(room, work)
    state["sending"] = (seat["id"], channel, coordinated)
    try:
        if puzzle is not None:
            if not puzzles.can_attach(room, seat, work):
                raise PermissionError("当前无法发出互动卡片，请核对主持身份和战役状态")
            return emit_chat(seat, channel, text, puzzle=puzzle)
        return emit_chat(seat, channel, text)
    finally:
        state.pop("sending", None)


def reply(room, seat, job_id, text, emit_chat, commit_intent=None, *, puzzle=None):
    state, job = _job(room, seat, job_id)
    if puzzle is not None and not puzzles.can_attach(room, seat, job):
        raise PermissionError("本次回复不支持互动卡片")
    if not isinstance(text, str) or not text.strip() or len(text) > 16000:
        raise ValueError("回复无效")
    text = job.get("encounterPause") or text.strip()
    intents = job.get("intents", [])
    finish_turn = "finishTurn" in job
    finish_archive = job.get("finishArchive", False)
    if ref := job.get("approval"):
        # Never forward model text (including private sheet data) to IC or to
        # unrelated draft reviewers, even when this task requires a draft.
        if not intents and not job.get("hasActions"):
            fail_job(room, seat["id"], job_id)
            return {"needsHuman": True}
        if intents:
            data = intents[0]["data"]
            approved = data.get("approve", data.get("decision") != "reject")
            kind = "角色卡" if ref["kind"] == "card" else "移动"
            text = "建议" + ("批准" if approved else "拒绝") + kind + "申请 " + ref["id"] + "，请核对后确认。"
    archive_intent = {"op": "room.archive", "data": {"archived": True}}
    if seat.get("draft") or intents:
        event = {
            key: job["event"][key]
            for key in ("id", "channel", "audience", "acl", "hidden")
            if key in job["event"]
        }
        if finish_turn and not any(
            intent["op"] == "game.end_turn" for intent in intents
        ):
            intents = [*intents, {"op": "game.end_turn", "data": {}}]
        if finish_archive:
            intents = [*intents, archive_intent]
        draft = {
            "id": job_id,
            "seat": seat["id"],
            "name": seat["name"],
            "channel": job["channel"],
            "text": text,
            "epoch": job["epoch"],
            "event": event,
            "turn": job.get("turn", _turn(room)),
            "intents": intents,
            "intentBytes": job.get("intentBytes", 0),
        }
        if puzzle is not None:
            draft["_puzzle"] = puzzle
        if job.get("approval"):
            draft.update(approval=job["approval"], requesterOwner=job["requesterOwner"])
            event["seat"] = job["event"]["seat"]
        if _player_input(room, job):
            draft.update(wakeBy=job["wakeBy"], wakeReason=job["wakeReason"])
        if job.get("beforeHost"):
            draft["beforeHost"] = job["beforeHost"]
        for key in ("combatKind", "advancedTo", "rulingRequests", "npcTurn",
                    "beforeEncounterWait", "encounterPause", "hasActions", "finishOnly"):
            if key in job:
                draft[key] = job[key]
        if "hostBatch" in job:
            draft["hostBatch"] = job["hostBatch"]
            draft["combatRound"] = job.get("combatRound")
            draft["referee"] = job.get("referee", False)
            draft["event"] = dict(job["event"])
            draft["wakeReason"] = job["wakeReason"]
        if finish_turn:
            draft["finishTurn"] = job["finishTurn"]
        if finish_archive:
            draft["finishArchive"] = True
        if "handoff" in job:
            draft["handoff"] = job["handoff"]
        del state["jobs"][job_id]
        _reset_thinking(room, seat["id"])
        if not _has_reviewer(room, seat, draft):
            _release_handoff(room, job)
            _clean(room)
            return {"discarded": True, "reason": "no_reviewer"}
        state["drafts"][job_id] = draft
        return
    if (finish_turn or finish_archive) and (job.get("beforeEncounterWait") or combat_state(room).get("encounterWaiting")):
        finish_turn = finish_archive = False
        text = "战棋行动正在等待玩家掷骰，尚未结束回合。"
    if finish_turn and commit_intent is None:
        raise ValueError("当前无法结束本回合")
    if finish_archive and commit_intent is None:
        raise ValueError("当前无法封存战役")
    result = _send(room, state, seat, job, text, emit_chat, puzzle)
    if finish_turn:
        commit_intent(seat, "game.end_turn", {})
    if finish_archive:
        commit_intent(seat, archive_intent["op"], archive_intent["data"])
    state["jobs"].pop(job_id, None)
    _reset_thinking(room, seat["id"])
    _release_handoff(room, job)
    _clean(room)
    return result


def _reviewer(room, actor, seat, draft):
    import room as rooms

    channel = draft["channel"]
    if ref := draft.get("approval"):
        if not rooms.can(actor, "cards" if ref["kind"] == "card" else "map"):
            return False
    return (
        actor.get("kind") == "human"
        and (actor.get("role") != "observer" or channel == "ooc")
        and (rooms.manages(actor, seat) or rooms.can(actor, "drafts"))
        and rooms.channel_access(room, actor, channel, write=True)
        and (not draft.get("event") or rooms.visible(room, actor, draft["event"]))
    )


def _has_reviewer(room, seat, draft):
    return any(_reviewer(room, actor, seat, draft) for actor in room["seats"].values())


def review(room, actor, draft_id, approve, text, emit_chat, commit_intent=None, *, include_puzzle=False):
    if type(approve) is not bool:
        raise ValueError("草稿审核标识无效")
    state = _clean(room)
    draft = state["drafts"].get(draft_id)
    if not draft:
        raise LookupError("草稿不存在")
    seat = room["seats"][draft["seat"]]
    if not _reviewer(room, actor, seat, draft):
        raise PermissionError("无权审核草稿")
    if not approve:
        del state["drafts"][draft_id]
        _release_handoff(room, draft)
        _clean(room)
        return
    if _closed(room, draft["channel"]):
        raise PermissionError("当前无法发送草稿")
    content = draft["text"] if text is None else text
    if not isinstance(content, str) or not content.strip() or len(content) > 16000:
        raise ValueError("草稿内容无效")
    intents = draft.get("intents", [])
    _check_draft_end(draft, intents)
    _check_advance_is_last(draft, intents[:-1])
    for intent in intents:
        check_approval_scope({**draft, "intents": []}, intent["op"], intent["data"])
        check_ruling_scope(draft, intent["op"], intent["data"])
    if intents and commit_intent is None:
        raise ValueError("当前无法应用草稿操作")
    for intent in intents:
        if intent["op"] == "game.proxy":
            commit_intent(seat, intent["op"], copy.deepcopy(intent["data"]))
    # Apply movement and confirmed actions before publishing their claimed outcome.
    # If a manual save appears, persist the prompt, discard the rest of the batch
    # (especially end_turn) and send a neutral acknowledgement instead.
    rest = [intent for intent in intents if intent["op"] != "game.proxy"]
    until = max((i+1 for i,item in enumerate(rest)
                 if item["op"] in ("game.encounter_act","game.encounter_rule","scene.move","scene.approve")),default=0)
    for intent in rest[:until]:
        receipt = commit_intent(seat, intent["op"], copy.deepcopy(intent["data"]))
        if paused := pause_encounter(room,intent["op"],receipt):
            content, rest = paused, []
            break
    puzzle = draft.get("_puzzle") if include_puzzle and not draft.get("encounterPause") else None
    result = _send(room, state, seat, draft, content.strip(), emit_chat, puzzle)
    for intent in rest[until:]:
        receipt = commit_intent(seat, intent["op"], copy.deepcopy(intent["data"]))
        if pause_encounter(room,intent["op"],receipt):
            break
    state["drafts"].pop(draft_id, None)
    _release_handoff(room, draft)
    _clean(room)
    return result


def freeze(room):
    state = _state(room)
    room.get("game", {}).get("encounters", {}).get("requests", {}).clear()
    state["jobs"].clear()
    state.pop("encounterQueue", None)
    state.pop("mentions", None)
    state.pop("hosting", None)
    state.pop("refereeSource", None)
    for draft in state["drafts"].values():
        draft.pop("handoff", None)
    state["chains"].clear()
    state.pop("sending", None)
    for seat in room["seats"].values():
        if seat.get("status") == "thinking":
            seat["status"] = "online"


def project(room, actor):
    if actor.get("kind") != "human":
        return []
    return [
        {
            **{key: draft[key] for key in ("id", "seat", "name", "channel", "text")},
            "intents": [item["op"] for item in draft.get("intents", [])],
            **({"puzzle": puzzles.public(draft["_puzzle"])} if "_puzzle" in draft else {}),
        }
        for draft in _clean(room)["drafts"].values()
        if _reviewer(room, actor, room["seats"][draft["seat"]], draft)
    ]
