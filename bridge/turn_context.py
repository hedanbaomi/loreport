"""Bounded external turn views. The local wake transport keeps its own projection."""

from . import wake_transports as wake

DEFAULT_HISTORY = 12
MAX_HISTORY = 64
SEAT_FIELDS = ("id", "name", "role", "kind", "status", "permissions", "draft")
EVENT_FIELDS = (
    "id",
    "channel",
    "kind",
    "seat",
    "name",
    "speakerId",
    "identity",
    "portrayal",
    "text",
    "knowers",
    "at",
    "time",
)


def options(args):
    history = args.get("history", DEFAULT_HISTORY)
    if type(history) is not int or not 0 <= history <= MAX_HISTORY:
        raise ValueError(f"history must be an integer from 0 to {MAX_HISTORY}")
    detail = args.get("detail", False)
    if type(detail) is not bool:
        raise ValueError("detail must be a boolean")
    return history, detail


def _scope(job, snapshot):
    channel = job.get("channel", "")
    event = job.get("event") or {}
    if not isinstance(channel, str) or not isinstance(event, dict):
        raise ValueError("invalid turn source")
    if event.get("channel", channel) != channel:
        raise ValueError("turn channel mismatch")
    audience = None
    if channel.startswith("dm/"):
        try:
            audience = wake._thread_audience(channel, snapshot, event)
        except (wake.WakeTransportError, TypeError, KeyError, AttributeError):
            raise ValueError("private turn audience changed") from None
        if job.get("seat") and job["seat"] not in audience:
            raise ValueError("private turn seat is not a recipient")
    if channel in ("ic", "ooc") or audience is not None:
        if not wake._safe_event(dict(event, channel=channel), channel, audience):
            raise ValueError("turn source is not visible to the channel")
    return channel, audience


def validate_memory(job, context, memory):
    """Check before MCP queueing and again on the refreshed view at commit."""
    if not memory or not job.get("channel"):
        return
    snapshot = context.get("snapshot", {})
    channel, audience = _scope(job, snapshot)
    trigger = {"channel": channel, **(job.get("event") or {})}
    allowed = {
        str(e["id"])
        for e in [*snapshot.get("events", []), trigger]
        if wake._safe_event(e, channel, audience) and e.get("id") is not None
    }
    if not isinstance(memory, dict):
        raise ValueError("invalid memory proposal")
    for entries in memory.values():
        if not isinstance(entries, list) or any(
            not isinstance(entry, dict) or str(entry.get("event")) not in allowed
            for entry in entries
        ):
            raise ValueError("memory source outside turn audience")


def _notebook(book, field, snapshot, visible, trigger, detail):
    """Keep authored notes and only sourced facts with a compatible audience."""
    result = {}
    if isinstance(book.get("notes"), str):
        limit = 8192 if detail else 600
        notes = book["notes"]
        result["notes"] = notes[:limit]
        if len(notes) > limit:
            result["notesTruncated"] = True
    if field not in book:
        return result
    selected = []
    remaining = 16000 if detail else 2000
    for entry in reversed(book[field] if isinstance(book[field], list) else []):
        if not isinstance(entry, dict) or not isinstance(entry.get("text"), str):
            continue
        source = entry.get("source")
        if not isinstance(source, dict) or source.get("event") is None:
            continue
        if source.get("room", snapshot.get("id")) != snapshot.get("id"):
            # The shared notebook stores the verified public event, never model prose.
            if (
                field != "public_memories"
                or not source.get("room")
                or entry.get("knowers") != "public"
                or source.get("channel") not in ("ic", "ooc")
            ):
                continue
        else:
            known = visible.get(str(source["event"]))
            if (
                not known
                or known is trigger
                or source.get("channel", known["channel"]) != known["channel"]
            ):
                continue
            if entry.get("knowers", "public") != known.get("knowers", "public"):
                continue
            if field == "public_memories":
                if (
                    known["channel"] not in ("ic", "ooc")
                    or not isinstance(known.get("text"), str)
                    or entry["text"] != known["text"][:500]
                ):
                    continue
        item = {
            "text": entry["text"],
            "source": wake._fields(source, ("room", "event", "channel")),
        }
        size = len(wake._encode(item))
        if size <= remaining:
            selected.append(item)
            remaining -= size
        if len(selected) == (20 if detail else 4):
            break
    result[field] = list(reversed(selected))
    return result


def _roll_visible(roll, audience):
    recipients = roll.get("audience")
    return ("audience" in roll and recipients is None) or (
        audience is not None
        and isinstance(recipients, list)
        and audience.issubset(recipients)
    )


def _receipts(receipts, game, audience, detail):
    """Retain each disposition; disclose roll values only to a proven audience."""
    rolls = {
        r["id"]
        for r in game.get("rolls", [])
        if "id" in r and _roll_visible(r, audience)
    }
    selected = []
    budget = 65536 if detail else 16384
    for receipt in receipts:
        row = wake._fields(receipt, ("index", "op", "ok", "error"))
        answer = receipt.get("result")
        if isinstance(answer, dict) and answer.get("staged") is True:
            row["result"] = {"staged": True}
        elif row.get("op") == "game.roll" and isinstance(answer, dict):
            if answer.get("id") not in rolls:
                if limited := wake._fields(answer, ("accepted", "omitted")):
                    row["result"] = limited
            else:
                row["result"] = wake._fields(
                    answer, ("id", "total", "result", "expression")
                )
        elif answer is not None:
            size = len(wake._encode(answer))
            if size <= budget:
                row["result"] = answer
                budget -= size
            else:
                row["result"] = {"omitted": "turn size limit"}
        selected.append(row)
    return selected


def _game(game, seat, detail, audience):
    result = wake._fields(
        game, ("mode", "round", "current", "ended", "collecting", "reaction", "proxy")
    )
    result["initiative"] = [
        wake._fields(
            unit, ("id", "seat", "controller", "name", "score", "active", "hidden")
        )
        for unit in game.get("initiative", [])
        if not unit.get("hidden")
    ]
    if any(
        u.get("hidden") and u.get("id") == game.get("current")
        for u in game.get("initiative", [])
    ):
        result.pop("current", None)
        result.pop("proxy", None)
    result["cards"] = []
    remaining = 48000 if detail else 8000
    # Keep battle status and resource shortcuts ahead of large archives.
    for card in sorted(game.get("cards", []), key=lambda c: c.get("seat") != seat):
        row = wake._fields(card, ("id", "seat", "name", "npc", "hp", "hpMax"))
        fields = ["statuses"]
        if detail or card.get("seat") == seat:
            fields.extend(("resources", "core", "resourceKeys", "appearance"))
        if detail:
            fields.append("archive")
        for field in fields:
            if field not in card:
                continue
            size = len(wake._encode(card[field]))
            if size <= remaining:
                row[field] = card[field]
                remaining -= size
            else:
                row.setdefault("omitted", []).append(field)
        result["cards"].append(row)
    if detail:
        for name in ("macros", "requests"):
            if name in game and len(wake._encode(game[name])) <= 16000:
                result[name] = game[name]
    result["rolls"] = [
        wake._fields(roll, ("id", "seat", "label", "expression", "total", "result"))
        for roll in game.get("rolls", [])
        if _roll_visible(roll, audience)
    ][-(12 if detail else 3) :]
    return result


def project(turn, args):
    """Return a fresh view; never mutate the authority used by next_wake or reply."""
    history, detail = options(args)
    if "job" not in turn:
        return turn
    job = wake._fields(
        turn["job"],
        (
            "id",
            "seat",
            "channel",
            "text",
            "event",
            "step",
            "action_receipts",
            "expires",
            "wakeReason",
            "wakeBy",
            "decision",
        ),
    )
    context = turn.get("context", {})
    snapshot = context.get("snapshot", {})
    channel, audience = _scope(job, snapshot)
    event = job.get("event") or {}
    if "event" in job:
        job["event"] = wake._fields(event, EVENT_FIELDS)
        if "text" in job and event.get("text") == job["text"]:
            job["event"].pop("text", None)
    view = wake._fields(
        snapshot,
        ("id", "name", "kind", "archived", "ruleset", "revision", "accessRevision"),
    )
    if "me" in snapshot:
        view["me"] = wake._fields(snapshot["me"], SEAT_FIELDS)
    if "seats" in snapshot:
        view["seats"] = [wake._fields(seat, SEAT_FIELDS) for seat in snapshot["seats"]]
    if "settings" in snapshot:
        view["settings"] = wake._fields(
            snapshot["settings"], ("rule", "ruleset", "listen", "approval")
        )
    if audience is not None:
        view["threads"] = [
            wake._fields(thread, ("id", "name", "members"))
            for thread in snapshot["threads"]
            if thread.get("id") == channel[3:]
        ]
    if "game" in snapshot:
        view["game"] = _game(snapshot["game"], job.get("seat"), detail, audience)
    if "action_receipts" in job:
        job["action_receipts"] = _receipts(
            job["action_receipts"], snapshot.get("game", {}), audience, detail
        )
    scenes = snapshot.get("scenes", {})
    for scene in scenes.get("items", []):
        if scene.get("id") == scenes.get("active") and scene.get("visibility") == "all":
            view["scene"] = wake._fields(
                scene, ("id", "name", "kind", "grid", "grid_size", "scale", "unit")
            )
            break

    visible = {}
    trigger = None
    recent = []
    remaining = 96000 if history > DEFAULT_HISTORY else 24000
    for item in reversed(snapshot.get("events", [])):
        if not wake._safe_event(item, channel, audience):
            continue
        if item.get("id") is not None:
            visible[str(item["id"])] = item
        if wake._is_trigger_copy(item, channel, event.get("id"), job.get("text")):
            trigger = item
            continue
        if len(recent) >= history:
            continue
        reduced = wake._fields(item, EVENT_FIELDS)
        size = len(wake._encode(reduced))
        if size <= remaining:
            recent.append(reduced)
            remaining -= size
    if "events" in snapshot:
        view["events"] = list(reversed(recent))
    compact = {"snapshot": view} if "snapshot" in context else {}
    for name, field in (
        ("persona", "growth"),
        ("campaign", "facts"),
        ("shared_persona", "public_memories"),
    ):
        if (history or detail) and isinstance(context.get(name), dict):
            compact[name] = _notebook(
                context[name], field, snapshot, visible, trigger, detail
            )
    result = wake._fields(turn, ("key", "target"))
    result.update(job=job, context=compact)
    return wake._game_material(result)
