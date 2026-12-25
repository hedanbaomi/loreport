"""Public AI-host puzzles. Only the server holds the solution of a live card."""

import json
import unicodedata

from storage import combat_state, encode


KINDS = {"riddle", "sequence", "dials", "switches"}
# Bound the small private answer index in the hot room. Closed cards live
# only in the ordinary event stream, with no solutions or player attempts.
MAX_OPEN = 32


def available(room):
    return (
        room.get("kind", "campaign") == "campaign"
        and not room.get("archived")
        and not room["settings"].get("frozen")
        and combat_state(room).get("mode") != "combat"
    )


def can_attach(room, seat, job):
    event = job.get("event", {})
    return (
        seat.get("kind") == "ai" and seat.get("role") == "kp"
        and job.get("channel") == "ic" and event.get("channel") == "ic"
        and not event.get("hidden") and event.get("audience") is None
        and event.get("knowers") is None and not event.get("acl")
        and not any(job.get(k) for k in (
            "approval", "encounterRequest", "encounterPause", "combatHost",
            "combatRound", "rulingRequests", "finishOnly", "finishArchive",
        ))
        and len(room.get("_puzzleAnswers", {})) < MAX_OPEN
        and available(room)
    )


def _check(condition, message="互动卡片格式无效"):
    if not condition:
        raise ValueError(message)


def _label(value, limit, *, multiline=False):
    _check(isinstance(value, str) and 0 < len(value) <= limit, "请核对卡片文字长度")
    value = value.strip()
    _check(value and all(
        (multiline and ch == "\n") or unicodedata.category(ch) not in {"Cc", "Cs"}
        for ch in value
    ), "卡片文字不能为空或包含控制字符")
    return value


def _normal(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _positions(kind, value, count, size):
    _check(isinstance(value, list) and len(value) == size, "请核对机关位置数量")
    if kind == "switches":
        _check(all(type(x) is bool for x in value), "拨杆位置须为开或关")
    else:
        _check(all(type(x) is int and 0 <= x < count for x in value), "选项编号超出范围")
        if kind == "sequence":
            _check(len(set(value)) == count, "每个选项只能使用一次")
    return list(value)


def _reachable(start, answer):
    # Adjacent switches toggle together, without wrapping. Pressing a lever
    # twice cancels, so at most 2**7 different combinations need checking.
    states = {tuple(start)}
    for i in range(len(start)):
        states |= {
            tuple(not bit if abs(j - i) <= 1 else bit for j, bit in enumerate(state))
            for state in states
        }
    return tuple(answer) in states


def validate(raw):
    """Reconstruct a bounded data object. No HTML, expressions or callbacks."""
    _check(isinstance(raw, dict) and isinstance(raw.get("kind"), str) and raw["kind"] in KINDS)
    kind = raw["kind"]
    spec = {
        "kind": kind, "title": _label(raw.get("title"), 40),
        "prompt": _label(raw.get("prompt"), 300, multiline=True),
    }
    # The title is repeated in the human's public completion message.
    _check(not any(ch in spec["title"] for ch in "@＠"), "机关标题不能包含点名符号")
    if "hint" in raw:
        spec["hint"] = _label(raw["hint"], 160, multiline=True)
    answer = raw.get("answer")
    if kind == "riddle":
        _check(isinstance(answer, list) and 1 <= len(answer) <= 6, "谜题须设置 1 至 6 个可接受答案")
        spec["answer"] = [_normal(_label(a, 48)) for a in answer]
    else:
        items = raw.get("items")
        dial = kind == "dials"
        _check(isinstance(items, list) and 3 <= len(items) <= (8 if dial else 7), "请核对机关选项数量")
        spec["items"] = [_label(x, 6 if dial else 12) for x in items]
        count = len(items)
        _check(len({_normal(x) for x in spec["items"]}) == count, "机关选项不能重复")
        size = count
        if kind != "sequence":
            start = raw.get("start")
            if dial:
                _check(isinstance(start, list) and 2 <= len(start) <= 5, "转盘数量须为 2 至 5")
                size = len(start)
            spec["start"] = _positions(kind, start, count, size)
            _check(start != answer, "机关不能从解开状态开始")
        spec["answer"] = _positions(kind, answer, count, size)
        if kind == "switches":
            linked = raw.get("linked", False)
            _check(type(linked) is bool)
            spec["linked"] = linked
            _check(not linked or _reachable(spec["start"], spec["answer"]), "联动机关无法到达目标位置")
    _check(not raw.keys() - spec.keys(), "卡片存在不支持的字段")
    return spec


def public(spec):
    # Keep a positive allowlist here, including for the editable draft preview.
    return {key: spec[key] for key in ("kind", "title", "prompt", "hint", "items", "start", "linked") if key in spec}


def forget(room, event_id):
    if answers := room.get("_puzzleAnswers"):
        answers.pop(str(event_id), None)
        if not answers:
            room.pop("_puzzleAnswers")


def act(cmd, op, data):
    import room as rooms

    room, seat = cmd.room, cmd.seat
    rooms.allow(rooms.human(seat) and rooms.channel_access(room, seat, "ic", write=True))
    closing = op == "puzzle.close"
    if closing:
        rooms.allow(rooms.can(seat, "chat") or seat["owner"] == room["owner"])
    else:
        rooms.allow(available(room), "当前无法验证机关，请在自由探索时再试")
    eid, version = data.get("event"), data.get("version")
    _check(type(eid) is int and 0 < eid < 2**63 and type(version) is int and version > 0)
    row = cmd.con.execute(
        "SELECT body FROM events WHERE room=? AND id=?", (room["id"], eid)
    ).fetchone()
    event = json.loads(row["body"]) if row else None
    if not (event and not event["hidden"] and event["channel"] == "ic"
            and rooms.visible(room, seat, {**event, "id": eid}) and event.get("puzzle")):
        raise LookupError("找不到当前可见的机关")
    puzzle = event["puzzle"]
    solution = room.get("_puzzleAnswers", {}).get(str(eid))
    _check(event["version"] == version and puzzle["status"] == "open" and solution is not None,
           "机关已改变或已结束，请查看最新消息")
    if not closing:
        attempt = data.get("answer")
        if puzzle["kind"] == "riddle":
            solved = _normal(_label(attempt, 48)) in solution
        else:
            solved = _positions(puzzle["kind"], attempt, len(puzzle["items"]), len(solution)) == solution
        if not solved:
            return {"solved": False}
        puzzle["solver"] = seat["name"]
    puzzle["status"] = "closed" if closing else "solved"
    forget(room, eid)
    # Status is an incremental change, not a rewrite of the narrator's text.
    # Keep the narrative version stable for already-dispatched AI jobs.
    event["revision"] = room["revision"] + 1
    cmd.con.execute(
        "UPDATE events SET revision=?, body=? WHERE room=? AND id=?",
        (event["revision"], encode(event), room["id"], eid),
    )
    if closing:
        return {"closed": True}
    # One public completion follows the same IC scheduling rules as speech.
    # No submitted answer or hint is sent to the other seats.
    message = cmd.chat(seat, "ic", f"解开了「{puzzle['title']}」。")
    return {"solved": True, "eventId": message["id"]}
