"""Approval of AI-only tables. The reviewer never inherits GM visibility or actions."""

import copy
import re

import battle_catalog
import game
import rule_profiles
import tactical


def fallback(room):
    from encounters import manages

    seats = room["seats"].values()
    return any(s["kind"] == "ai" and s["role"] == "kp" for s in seats) and not any(
        s["kind"] == "human" and manages(s) for s in seats
    )


def owner(room, seat):
    return (
        seat
        and seat["kind"] == "human"
        and seat.get("owner") == room["owner"]
        and seat["role"] != "observer"
        and fallback(room)
    )


def voters(room, draft):
    """Seat and user must both match. One person can review several own cards."""
    result = {}
    for row in draft["units"]:
        card = room["game"]["cards"].get(row.get("card"))
        if not card or card.get("npc"):
            continue
        member = room["seats"].get(card.get("seat"))
        if member and member["kind"] == "human":
            result[member["id"]] = member["owner"]
    return result


def assign(room, draft):
    if fallback(room):
        for row in draft["units"]:
            card = room["game"]["cards"].get(row.get("card"))
            if card and game._hidden_card(room["game"], card):
                row["hidden"] = True
        draft["_review"] = {
            "owner": room["owner"],
            "players": voters(room, draft),
            "approved": [],
            "map": False,
        }


def _blocked(room, draft):
    from encounters import manages, matches_profile

    policy, state = draft["_review"], room["game"]
    author = room["seats"].get(draft["_by"])
    if room["settings"].get("frozen") or room.get("archived"):
        return "房间已暂停，暂不能确认。"
    if (
        policy.get("invalid")
        or not manages(author)
        or author.get("kind") != "ai"
        or not matches_profile(room, draft)
        or room["owner"] != policy["owner"]
        or voters(room, draft) != policy["players"]
        or any(
            room["seats"][sid].get("role") == "observer" for sid in policy["players"]
        )
        or not any(owner(room, s) for s in room["seats"].values())
        or any(
            not row["hidden"]
            and (card := state["cards"].get(row.get("card")))
            and game._hidden_card(state, card)
            for row in draft["units"]
        )
    ):
        return "席位、房主或规则已变化，请重新生成。"
    if any(
        cid not in state["cards"]
        or game.card_snapshot_digest(state["cards"][cid]) != stamp
        for cid, stamp in draft["_cards"].items()
    ):
        return "参战卡片已变化，请打回重做。"
    if any(
        row["score"] is None and not row.get("initiative") for row in draft["units"]
    ):
        return "有单位缺少先攻依据，请打回并提供数值。"
    if (
        state["mode"] == "combat"
        or state.get("collecting")
        or state["encounters"].get("active", {}).get("pending")
    ):
        return "需先完成当前战斗、先攻收集和待裁定事项。"


def _public_map(room, seat, draft):
    spec = draft["map"]
    board = {
        k: copy.deepcopy(spec[k])
        for k in ("version", "theme", "rows", "legend", "diagonal", "environment", "aligned") if k in spec
    }
    step = 1000 / max(len(board["rows"]), len(board["rows"][0]))
    scene = dict(
        id="review-" + draft["id"],
        kind="map",
        name=spec["name"],
        grid="square",
        grid_size=step,
        visibility="all",
        fog=spec["fog"],
        scale=spec["scale"],
        unit=spec["unit"],
        tactical=board,
        tokens=[],
        effects=[],
        reveals=[],
        covers=[],
    )
    own_cells = set()
    for row in draft["units"]:
        card = room["game"]["cards"].get(row.get("card"))
        mine = card and not card.get("npc") and card.get("seat") == seat["id"]
        if (
            row.get("hidden")
            or (spec["fog"] and not mine)
            or (card and game._hidden_card(room["game"], card))
        ):
            continue
        token = {k: row[k] for k in ("at", "name", "side", "size", "art")}
        pos = tactical.parse(token["at"])
        if mine:
            own_cells.update(tactical.squares(pos, token["size"]))
        token.update(id="p" + str(len(scene["tokens"])), **tactical.center(scene, pos))
        scene["tokens"].append(token)
    if spec["fog"]:
        scene["tactical"] = tactical.project(scene, lambda pos: pos in own_cells)
        if board["theme"].startswith("room:"):
            scene["tactical"]["theme"] = "hall"
    return scene


def revising(plans, draft_id):
    """The original stays in its slot, inaccessible until the request ends."""
    return any(
        request.get("_revision", {}).get("draft") == draft_id
        for request in plans.get("requests", {}).values()
    )


def available_draft(plans, draft_id):
    if not revising(plans, draft_id):
        return plans["drafts"].get(draft_id)


def project(room, seat):
    result = []
    if seat["kind"] != "human" or seat["role"] == "observer" or not fallback(room):
        return result
    plans = room.get("game", {}).get("encounters", {})
    for draft in plans.get("drafts", {}).values():
        review = draft.get("_review")
        if not review or revising(plans, draft["id"]):
            continue
        mine = (
            seat["id"] in review["players"]
            and review["players"][seat["id"]] == seat["owner"]
        )
        map_owner = room["owner"] == seat["owner"] == review["owner"]
        if not mine and not map_owner:
            continue
        row = dict(
            id=draft["id"],
            revision=draft["revision"],
            title=draft["map"]["name"],
            unit=draft["map"]["unit"],
            cards=[],
            playersTotal=len(review["players"]),
            playersApproved=len(review["approved"]),
            mapApproved=review["map"],
            cardsApproved=seat["id"] in review["approved"],
        )
        if review.get("restored"):
            row["restored"] = True
        if blocked := _blocked(room, draft):
            row["blocked"] = blocked
        if mine:
            for unit in draft["units"]:
                card = room["game"]["cards"].get(unit.get("card"))
                if card and not card.get("npc") and card.get("seat") == seat["id"]:
                    row["cards"].append(
                        copy.deepcopy(
                            {
                                k: unit[k]
                                for k in (
                                    "card",
                                    "name",
                                    "score",
                                    "initiative",
                                    "initiativeRoll",
                                    "actions",
                                    "supplement",
                                )
                                if k in unit
                            }
                        )
                    )
                    missing = battle_catalog.card_actions(card, unit["actions"])
                    if missing:
                        row["cards"][-1]["cardActions"] = missing
        if map_owner:
            row["map"] = _public_map(room, seat, draft)
        result.append(row)
    return result


# An explicit private instruction is a request for a fresh proposal, not
# permission to confirm or start a battle. A bare rejection stays a rejection.
_REDO = re.compile(
    r"重新(?:生成|制作|建模|做|整理|拟定)|再(?:生成|做|建模)一(?:次|份|版|下)|重做|重生成|\bregenerate\b",
    re.I,
)
_DECLINE = re.compile(
    r"不要|不用|无需|不必|不需要|不想|不再|不要求|禁止|(?<!分)别|暂缓|停止|取消|勿|不应|不能|不准|"
    r"没(?:有)?(?:让|要求)|不\s*$|(?:don't|do not|no need|not to)\b",
    re.I,
)


def wants_revision(reason):
    for sentence in re.split(r"[。，,！!；;\n]", reason):
        match = _REDO.search(sentence)
        if not match or re.search(r"是否|怎么|如何|[?？]|吗\s*$", sentence):
            continue
        if _DECLINE.search(sentence[: match.start()]):
            continue
        # “重新生成时别漏掉敌人” constrains the result, whereas
        # “重新生成就不必了” declines the new request.
        tail = sentence[match.end() :].strip()
        if re.match(
            r"(?:的话|这件事)?(?:就|也|先|暂时)?(?:不用|不必|不要了|算了|取消|暂停)",
            tail,
        ):
            continue
        return True
    return False


def revision_allowed(room, request):
    """Only a server-issued, one-draft return can be initiated by a participant."""
    from encounters import manages, matches_profile

    guard = request.get("_revision")
    if not guard:
        return False
    draft = room["game"]["encounters"]["drafts"].get(guard.get("draft"))
    if not draft or draft["_by"] != request["host"] or draft["_review"].get("invalid"):
        return False
    actor = room["seats"].get(request["owner"])
    host = room["seats"].get(request["host"])
    if not (
        actor
        and actor["kind"] == "human"
        and actor["role"] != "observer"
        and actor["owner"] == guard["reviewer"]
        and host
        and host["kind"] == "ai"
        and manages(host)
        and host["owner"] == guard["hostOwner"]
        and host.get("agentId") == guard["agent"]
        and room["owner"] == guard["owner"]
        and fallback(room)
        and draft["_ruleset"] == guard["ruleset"]
        and matches_profile(room, draft)
        and room.get("accessRevision", 0) == guard["access"]
        and not room["settings"].get("frozen")
        and not room.get("archived")
    ):
        return False
    if guard["part"] == "map":
        return owner(room, actor)
    return any(
        card and not card.get("npc") and card.get("seat") == actor["id"]
        for card in (room["game"]["cards"].get(cid) for cid in request["cards"])
    )


def _return_to_author(con, room, reviewer, draft, plans, part, reason):
    import encounters
    import room as rooms
    import scheduler
    from storage import uid

    author = room["seats"].get(draft["_by"])
    policy = draft["_review"]
    if (
        not author
        or policy.get("invalid")
        or voters(room, draft) != policy["players"]
        or not rooms._ai_online(con, room["id"], author)
    ):
        raise ValueError("原 AI 主持未在线或参战席位已变化，未打回。请重连或仅打回。")
    if len(plans["requests"]) >= encounters.MAX_PLANS:
        raise ValueError("生成请求已满，未打回。请先取消闲置请求。")
    # The reviewer supplies only the reason. Neither the recipient, the card
    # scope nor the original private brief comes from the review command.
    cards = list(draft["_cards"])
    req = dict(
        id=uid(),
        owner=reviewer["id"],
        host=author["id"],
        cards=cards,
        brief=draft.get("_brief", ""),
        _feedback=reason,
        _ruleset=draft["_ruleset"],
        _ruleProfile=draft.get("_ruleProfile", rule_profiles.DEFAULT[draft["_ruleset"]]),
        _cards={
            cid: encounters._stamp(encounters._card(room["game"], cid)) for cid in cards
        },
        _revision=dict(
            draft=draft["id"],
            part=part,
            reviewer=reviewer["owner"],
            owner=policy["owner"],
            hostOwner=author["owner"],
            agent=author.get("agentId"),
            ruleset=draft["_ruleset"],
            access=room.get("accessRevision", 0),
        ),
    )
    if draft.get("_scene"):
        req["scene"] = draft["_scene"]
        encounters._layout(room, req)
    if not revision_allowed(room, req):
        raise ValueError("原复查范围已变化，未打回。请仅打回后重新选择参战卡。")
    plans["requests"][req["id"]] = req
    status = scheduler.queue_revision(room, reviewer, req)
    # Invalidate stale confirmations even when a cancellation, timeout or
    # failed generation makes this proposal reviewable again.
    policy.update(approved=[], map=False, restored=True)
    draft["revision"] = uid()
    return status


def decide(room, seat, data, plans, ruleset, emit, *, con=None):
    from encounters import _deploy, _id, _require, _text

    _require(
        seat["kind"] == "human" and seat["role"] != "observer" and fallback(room),
        "有真人主持时由真人主持核对，AI 不能代人确认",
    )
    tactical.fields(
        data, {"id", "revision", "part", "decision", "reason", "regenerate"}, "复查"
    )
    if "regenerate" in data and (
        type(data["regenerate"]) is not bool or data.get("decision") != "reject"
    ):
        raise ValueError("只有打回时可以选择是否重做")
    draft = available_draft(plans, _id(data))
    if (
        not draft
        or draft["revision"] != _id(data, "revision")
        or not draft.get("_review")
    ):
        raise ValueError("草案已更新或已处理")
    policy = draft["_review"]
    part = data.get("part")
    if part == "map":
        _require(
            seat["owner"] == policy["owner"] == room["owner"],
            "仅当前房主可复查公开地图",
        )
    elif part == "cards":
        _require(
            policy["players"].get(seat["id"]) == seat["owner"], "只能复查本人的参战卡"
        )
    else:
        raise ValueError("复查项目无效")
    if data.get("decision") == "reject":
        reason = _text(data.get("reason", ""), 400, optional=True)
        if data.get("regenerate", wants_revision(reason)):
            status = _return_to_author(con, room, seat, draft, plans, part, reason)
            emit(
                "战斗模板已打回，等待 AI 主持重新提交复查。", [seat["id"], draft["_by"]]
            )
            return {"status": "rejected", "regeneration": status}
        if reason:
            plans.setdefault("feedback", {})[draft["_by"]] = dict(
                cards=list(draft["_cards"]), part=part, reason=reason
            )
        del plans["drafts"][draft["id"]]
        emit("战斗模板已打回，需重新生成和复查。", [seat["id"], draft["_by"]])
        return {"status": "rejected"}
    if data.get("decision") != "accept":
        raise ValueError("请选择确认或打回")
    if blocked := _blocked(room, draft):
        raise ValueError(blocked)
    if part == "map":
        if policy["map"]:
            raise ValueError("已确认本次公开地图")
        policy["map"] = True
    else:
        if seat["id"] in policy["approved"]:
            raise ValueError("已确认本人参战卡")
        policy["approved"].append(seat["id"])
    if policy["map"] and set(policy["approved"]) == set(policy["players"]):
        return _deploy(room, room["seats"][draft["_by"]], draft, plans, ruleset, emit)
    return {"status": "waiting"}
