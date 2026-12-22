"""Read-only site references, sourced exclusively from built-in content and rule validators."""

import battle_rules
import encounters
import game
import room
import tactical
from bridge import site_guide as guide


def requested(headers):
    return headers.get(guide.HEADER) == str(guide.VERSION)


def reference(ops):
    """No room or uploaded data belongs in this payload. Local clients own prompt wording."""
    commands = {}
    if guide.MAP in ops:
        commands[guide.MAP] = {
            "fields": sorted(tactical.MAP_FIELDS),
            "tokens": sorted(tactical.TOKEN_FIELDS),
            "maxTokens": tactical.MAX_TOKENS,
            "maxLegend": tactical.MAX_LEGEND,
        }
    if guide.DRAFT in ops:
        commands[guide.DRAFT] = {
            "fields": sorted(encounters.DRAFT_FIELDS),
            "map": sorted(encounters.MAP_FIELDS),
            "units": sorted(encounters.UNIT_FIELDS),
            "actions": battle_rules.action_reference(),
            "maxUnits": encounters.MAX_ROSTER,
            "maxLegend": tactical.MAX_LEGEND,
        }
    if guide.BATCH in ops:
        commands[guide.BATCH] = {"maxUnits": game.MAX_UNIT_BATCH}
    if guide.SETTLE in ops:
        commands[guide.SETTLE] = {"directions": list(game.SETTLE_DIRECTIONS)}
    data = {"commands": commands}
    if guide.MAP in commands or guide.DRAFT in commands:
        data["art"] = tactical.CATALOG
    return guide.pack(data)


def attach(result, state, seat, *, helper=False):
    if (state.get("kind", "campaign") != "campaign" or state.get("archived")
            or state["settings"].get("frozen") or seat["role"] not in ("kp", "assistant")):
        return
    can_draft = all(room.can(seat, permission) for permission in ("map", "combat", "cards"))
    if helper:
        # helpers.read already intersects live scopes, assignment and the owner's cards.
        if can_draft and "encounter" in result["actions"]:
            for view in result["views"]:
                if (view["source"]["id"] == seat["id"] and view["source"]["kind"] == "human"
                        and view.get("game", {}).get("encounters", {}).get("requests")):
                    if wire := reference({guide.DRAFT}):
                        view["siteGuide"] = wire
        return

    if seat["kind"] != "ai":
        return
    for job in result["jobs"]:
        if (job.get("channel") != "ic" or job.get("seat") != seat["id"]
                or job.get("combatHost") == "advance" or job.get("encounterPrepared")
                or job.get("templateCleanup")):
            continue
        ops = {guide.DRAFT} if can_draft else set()
        if not job.get("encounterRequest"):
            if room.can(seat, "map"):
                ops.add(guide.MAP)
            if room.can(seat, "combat") and not job.get("combatHost"):
                ops.add(guide.BATCH)
            if room.can(seat, "cards"):
                ops.add(guide.SETTLE)
        if ops and (wire := reference(ops)):
            result.setdefault("siteGuides", {})[job["id"]] = wire
