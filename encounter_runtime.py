"""Resumable, transaction-local encounter rolls, area effects and turn triggers."""

import copy

import battle_effects as effects
import battle_rules as rules
import game
import rule_profiles
import scenes
import scheduler
import tactical
from storage import uid


def player(seat):
    return seat and seat.get("kind") == "human" and seat.get("role") == "pl"


def _manual(room):
    prefs = room["game"]["encounters"].get("manual", {})
    return [
        sid
        for sid, member in room["seats"].items()
        if player(member) and member["owner"] == prefs.get(sid)
    ]


def _waiting(plans):
    return plans.get("starting") or plans.get("active", {}).get("rolling")


def guard(room, op):
    """A competing action must not move dice onto a different card, square or turn."""
    if not op.startswith(("game.", "scene.")):
        return
    if op == "game.initiative_auto":
        active = room.get("game", {}).get("encounters", {}).get("active")
        if active and active["scene"] == scenes._state(room).get("active"):
            raise ValueError("当前战棋已按模板确定先攻，请在先攻表核对后逐项处理")
    if op in (
        "game.encounter_roll",
        "game.encounter_auto",
        "game.encounter_abort",
        "game.roll",
        "game.macro",
        "game.encounter_cancel",
    ):
        return
    plans = room.get("game", {}).get("encounters", {})
    if op == "game.encounter_discard" and plans.get("starting"):
        # Old rooms may have filled the catalog before the final initiative click.
        # The command still refuses draft and active-template deletion.
        return
    if _waiting(plans):
        raise ValueError("正在等待玩家掷骰，请完成后继续，或由主持取消本次等待")


def profile_changed(room):
    """Invalidate open action commands without refunding actions already taken."""
    from encounters import rotate

    guard(room, "game.mode")
    plans = room.get("game", {}).get("encounters", {})
    active = plans.get("active")
    if active and (active.get("effects") or active.get("zones")):
        raise ValueError("战场仍有持续效果，请先结束战斗或移除效果再切换规则")
    # Older pending requests had no family marker. Stamp them before the
    # switch, so a different legacy family cannot accept a delayed AI reply.
    for request in plans.get("requests", {}).values():
        request.setdefault("_ruleProfile", rule_profiles.profile_id(room))
    rotate(room, reset=False)


def _requests(group):
    return group.get("pending", {}) if "draft" in group else group["work"]["pending"]


def private_view(room, seat, plans, result, gm):
    waiting = _waiting(plans)
    if player(seat):
        result["autoRoll"] = seat["id"] not in _manual(room)
        if waiting:
            result["rollRequests"] = [
                {k: v for k, v in req.items() if k != "seat"}
                for req in _requests(waiting).values()
                if req["seat"] == seat["id"]
                and waiting["owners"].get(seat["id"]) == seat["owner"]
            ]
    if plans.get("starting") and (gm or seat.get("role") == "pl"):
        result["starting"] = dict(
            id=waiting["draft"], turn=waiting["turn"], waiting=True
        )


def battlefield_view(active, out, board):
    visible = {t["id"] for t in board["tokens"]}
    by_card = {
        ref["card"]: tid for tid, ref in active["bindings"].items() if tid in visible
    }
    out["waiting"] = bool(active.get("rolling"))
    out["effects"], out["zones"] = [], []
    for group in ("effects", "zones"):
        for item in active.get(group, []):
            row = {
                k: item[k]
                for k in (
                    "id",
                    "type",
                    "rounds",
                    "until",
                    "value",
                    "concentration",
                    "breakOnDamage",
                    "dice",
                )
                if k in item
            }
            row["name"] = (
                item["name"]
                if item["source"] in by_card
                else "区域效果"
                if group == "zones"
                else "状态"
            )
            if group == "effects":
                if item["target"] not in by_card:
                    continue
                row["target"] = by_card[item["target"]]
            else:
                rows = board["tactical"]["rows"]
                row["cells"] = [
                    cell
                    for cell in item["cells"]
                    for x, y in [tactical.parse(cell)]
                    if y < len(rows) and x < len(rows[y]) and rows[y][x] != "?"
                ]
                if not row["cells"]:
                    continue
            out[group].append(row)


def initiative(room, seat, draft, plans, emit):
    """Collect missing D&D initiative before publishing any map, NPC or card supplements."""
    waiting = plans.get("starting")
    if waiting:
        if waiting["draft"] != draft["id"] or waiting["pending"]:
            raise ValueError("请先完成待投的先攻")
        return plans.pop("starting")["scores"]
    pending, manual = {}, _manual(room)
    for row in draft["units"]:
        spec = row.get("initiative")
        if not spec or spec["mode"] == "value" or not row.get("card"):
            continue
        card = room["game"]["cards"][row["card"]]
        if card["npc"] or card.get("seat") not in manual:
            continue
        pending[row["card"]] = rules.initiative_request(card, row)
    if not pending:
        return {}
    players = {
        room["game"]["cards"][row["card"]].get("seat")
        for row in draft["units"]
        if row.get("card")
    }
    scheduler.encounter_wait(room)
    plans["starting"] = dict(
        draft=draft["id"],
        revision=draft["revision"],
        turn=uid(),
        by=seat["id"],
        owners={
            sid: room["seats"][sid]["owner"] for sid in players if sid in room["seats"]
        },
        pending=pending,
        scores={},
    )
    emit("战棋复查通过，等待参战玩家掷先攻。")
    return None


def _initiative_click(room, seat, plans, waiting, key, req, emit, ruleset):
    import encounter_reviews as reviews
    from encounters import _check_cards, _deploy, manages, matches_profile

    draft = plans["drafts"].get(waiting["draft"])
    gm = room["seats"].get(waiting["by"])
    if (
        not draft
        or draft["revision"] != waiting["revision"]
        or not matches_profile(room, draft)
        or not manages(gm)
        or (
            gm["kind"] != "human"
            and (
                not reviews.fallback(room)
                or not draft.get("_review")
                or reviews._blocked(room, draft)
            )
        )
    ):
        raise ValueError("复查依据或主持席位已变化，请主持取消并重试")
    _check_cards(room, draft["_cards"])
    card = room["game"]["cards"][key]
    if card["seat"] != seat["id"] or card["npc"]:
        raise PermissionError("只能投自己的先攻")
    score = rules.roll_initiative(room, seat, card, req, emit)
    waiting["scores"][key] = score
    waiting["pending"].pop(key)
    if waiting["pending"]:
        return {"status": "waiting"}
    return _deploy(room, gm, draft, plans, ruleset, emit)


def _cancel(plans, waiting):
    active = plans.get("active", {})
    if "draft" in waiting:
        draft = plans["drafts"].get(waiting["draft"])
        if draft and draft.get("_review"):
            draft["_review"].update(approved=[], map=False)
        plans.pop("starting")
    else:
        if waiting.get("slot") and not waiting["work"]["rolls"]:
            active["used"][waiting["actor"]].remove(waiting["slot"])
        active.pop("rolling")
        active["turn"] = uid()


def authority_changed(room, sid, emit, *, leaving=False):
    """Do not carry a prior vote or a pending roll over a seat change."""
    plans = room.get("game", {}).get("encounters", {})
    if not plans:
        return
    if leaving:
        plans.get("manual", {}).pop(sid, None)
        plans.get("feedback", {}).pop(sid, None)
    invalid = set()
    for draft in plans["drafts"].values():
        policy = draft.get("_review")
        if policy and (
            sid == draft["_by"]
            or sid in policy["players"]
            or (
                room["seats"].get(sid, {}).get("kind") == "human"
                and room["seats"][sid].get("owner") == policy["owner"]
            )
        ):
            policy.update(invalid=True, approved=[], map=False)
            invalid.add(draft["id"])
    waiting = _waiting(plans)
    if not waiting:
        return
    members = {waiting["by"], *waiting["owners"]}
    for cid in waiting.get("stamps", {}):
        members.add(room["game"]["cards"].get(cid, {}).get("seat"))
    if waiting.get("draft") in invalid or sid in members:
        _cancel(plans, waiting)
        emit("掷骰相关席位已变化，本次等待已取消，已投的骰点保留。")


def roll_command(room, seat, op, data, plans, emit, ruleset):
    from encounters import _id, _require, matches_profile

    if op == "game.encounter_auto":
        tactical.fields(data, {"enabled"}, "自动掷骰")
        _require(player(seat), "只有真人玩家可以设置自己的战棋掷骰方式")
        if type(data.get("enabled")) is not bool:
            raise ValueError("自动掷骰开关应为布尔值")
        manual = plans.setdefault("manual", {})
        if data["enabled"]:
            manual.pop(seat["id"], None)
        else:
            manual[seat["id"]] = seat["owner"]
        return {"autoRoll": data["enabled"]}
    active = plans.get("active", {})
    if op == "game.encounter_remove_effect":
        tactical.fields(data, {"id", "effect"}, "移除效果")
        if active.get("id") != _id(data):
            raise ValueError("战斗模板已变化")
        effects.remove(room, _id(data, "effect"))
        emit("主持移除了战棋状态。", game._audience(room, permission="combat"))
        return {"status": "removed"}
    waiting = _waiting(plans)
    if not waiting:
        raise ValueError("这次掷骰已完成或取消")
    if op == "game.encounter_abort":
        tactical.fields(data, {"id", "turn"}, "取消掷骰")
        if (
            _id(data) != waiting.get("draft", active.get("id"))
            or _id(data, "turn") != waiting["turn"]
        ):
            raise ValueError("该次等待已失效")
        _cancel(plans, waiting)
        emit("主持已取消本次等待，已掷出的骰点保留，未扣除资源或生命。")
        return {"status": "cancelled"}
    tactical.fields(data, {"id"}, "掷骰")
    _require(player(seat), "只能由收到提示的真人玩家点击掷骰")
    rid = _id(data)
    item = next(
        ((key, r) for key, r in _requests(waiting).items() if r["id"] == rid), None
    )
    if not item:
        raise ValueError("待投骰子已失效")
    key, req = item
    _require(
        req["seat"] == seat["id"]
        and waiting["owners"].get(seat["id"]) == seat["owner"],
        "只能点击本人收到的骰子",
    )
    if "draft" in waiting:
        return _initiative_click(room, seat, plans, waiting, key, req, emit, ruleset)
    if not matches_profile(room, plans["templates"][active["id"]]):
        raise ValueError("规则已修改，请主持取消本次等待")
    outcome = _advance(room, active, waiting, emit, clicked=rid)
    if waiting.get("ruling") and outcome["status"] in ("resolved", "miss"):
        scheduler.resume_after_ruling(room, waiting)
    # A player finishing another unit's spell must never get the caster's private dice.
    if waiting["by"] != seat["id"]:
        return {"status": outcome["status"]}
    return outcome


def _preserve_rolls(active, ctx, record):
    """Keep each completed save with its token when only the damage needs a ruling."""
    results = ctx.get("work", {}).get("results", {})
    if not results:
        return
    action = ctx["action"]
    if action["check"] == "save":
        saves = record["saves"] = []
        for token in ctx["targets"]:
            roll = results.get("check:" + active["bindings"][token]["card"])
            if roll:
                saves.append(dict(target=token, total=roll["total"], success=roll["success"]))
        if "_fixed" in action:
            record["reason"] += f"（原固定伤害 {action['_fixed']}）"
    prior = [
        dict(id=row["id"], total=row["total"],
             attribute="伤害" if key == "amount" else action.get("attribute", "检定"))
        for key, row in results.items()
        if key == "amount" or action["check"] != "save"
    ]
    if prior:
        record["priorRolls"] = prior


def _manual_ruling(room, active, ctx, seat, reason, emit):
    if len(active["pending"]) >= 64:
        raise ValueError("请先处理积压的待裁定动作")
    action = ctx["action"]
    record = dict(
        id=uid(),
        actor=ctx["actor"],
        name=action["name"],
        reason=reason,
        notes=action.get("notes", ""),
        _slot=ctx.get("slot"),
        _turn=active.get("sequence", active["turn"]),
    )
    # Keep the printed rule with the private pending request, even if the
    # acting unit changes before the KP reviews it. These values are context
    # only, never a second set of inputs to the numeric rules engine.
    record["rule"] = {
        key: copy.deepcopy(action[key])
        for key in ("kind", "origin", "slot", "check", "attribute", "range", "area",
                    "formula", "dc", "dcKey", "onSave", "resource", "cost", "manual",
                    "advantage", "adjustment", "threat", "bonus")
        if key in action
    }
    if ctx.get("to") and ("area" in action or not ctx["targets"]):
        record["to"] = ctx["to"]
    elif ctx["targets"]:
        record["target"] = ctx["targets"][0]
    _preserve_rolls(active, ctx, record)
    active["pending"].append(record)
    emit(
        "战棋行动已交主持裁定，尚未扣除资源或生命。",
        game._audience(room, seat["id"], permission="combat"),
    )
    return {"status": "manual", "request": record["id"]}


def legacy_save(room, job, data):
    """Keep an older host's card-linked NPC save available after a clarification."""
    if (not job or data.get("system") != "dnd" or not data.get("card")
            or not isinstance(data.get("attribute"), str)
            or not any(w in data["attribute"].casefold() for w in ("豁免", "save", "saving throw"))):
        return None
    work = room.get("scheduler", {}).get("jobs", {}).get(job, {})
    if not work.get("rulingRequests"):
        return None
    active = room.get("game", {}).get("encounters", {}).get("active", {})
    links = active.get("bindings", {})
    candidates = []
    for item in active.get("pending", []):
        binding = links.get(item.get("target"))
        if (item["id"] in work["rulingRequests"] and binding and binding["npc"]
                and binding["card"] == data["card"]):
            candidates.append(item)
    if not candidates:
        return None
    if len(candidates) != 1:
        raise ValueError("目标有多项待裁定动作，请按编号分别处理豁免")
    from encounters import matches_profile
    plans = room["game"]["encounters"]
    if not matches_profile(room, plans["templates"][active["id"]]):
        raise ValueError("待裁定动作与当前规则版本不符，请主持核对")
    item = candidates[0]
    if item.get("priorRolls") or item.get("saves"):
        raise ValueError("该项已有豁免结果，请使用原骰点")
    return item


def adjudicate_save(room, seat, active, request, data, emit):
    """The GM selects a check. Dice, cards and all effects stay server-side."""
    rule = request.get("rule", {})
    if (not (rule.get("manual") or rule.get("check") == "manual")
            or request.get("_turn") != active.get("sequence", active["turn"])
            or request.get("saves") or request.get("priorRolls")):
        raise ValueError("此项已有骰点、已过期或不支持主持发起豁免，请核对原记录")
    targets = data.get("targets")
    if request.get("target"):
        if targets is not None and targets != [request["target"]]:
            raise ValueError("单体豁免须对应原目标")
        targets = [request["target"]]
    if (not isinstance(targets, list) or not 1 <= len(targets) <= 32
            or not all(isinstance(t, str) and t for t in targets)
            or len(set(targets)) != len(targets)):
        raise ValueError("请逐一列出受影响的 NPC 棋子 ID，不要重复")
    key, dc = data.get("attribute"), data.get("dc")
    if (not isinstance(key, str) or not key.strip() or len(key) > 80
            or type(dc) is not int or not 1 <= dc <= 1000000):
        raise ValueError("请核对目标豁免总加值键和整数 DC")
    if not any(w in key.casefold() for w in ("豁免", "save", "saving throw")) and key != rule.get("attribute"):
        raise ValueError("请使用 NPC 卡上的明确豁免总加值键")
    if rule.get("dc") is not None and rule["dc"] != dc:
        raise ValueError("请使用已确认的 DC")
    if rule.get("check") == "save" and rule.get("attribute") not in (key, None):
        raise ValueError("豁免属性与确认过的规则不符")
    if rule.get("onSave") and rule["onSave"] != data.get("onSave"):
        raise ValueError("成功后的效果与确认过的规则不符")
    action = dict(name=request["name"], kind="ruling", check="save",
                  attribute=key, dc=dc, range=rule.get("range", 0))
    if rule.get("check") == "save":
        for key in ("advantage", "adjustment"):
            if key in rule:
                action[key] = rule[key]
    if request.get("to") and not request.get("target"):
        # Only the referee can select the affected NPCs at a manual point.
        # No client-provided area or unverified secondary targets enter play.
        action["_gmArea"] = True
    if rule.get("kind") == "damage":
        if data.get("onSave") not in ("half", "negate"):
            raise ValueError("请指定成功时伤害减半或免除")
        action.update(kind="damage", onSave=data["onSave"])
        if rule.get("formula"):
            if "damage" in data:
                raise ValueError("使用模板伤害骰时不能另填固定伤害")
            action["formula"] = rule["formula"]
        else:
            amount = data.get("damage")
            if type(amount) is not int or not 0 <= amount <= 1000000:
                raise ValueError("缺少确切的伤害规则，请核对后再裁定")
            action["_fixed"] = amount
        for k in ("resource", "cost"):
            if k in rule:
                action[k] = rule[k]
    elif {"damage", "onSave"} & data.keys():
        raise ValueError("非伤害动作只投豁免，后续效果由主持裁定")
    ctx = dict(actor=request["actor"], by=seat["id"], targets=targets, action=action,
               ruling=request["id"], turn=active["turn"], work={})
    return _advance(room, active, ctx, emit)


def _ruling_result(room, active, ctx, seat, outcome, emit):
    request = scenes._item(active["pending"], ctx["ruling"])
    saves = request["saves"]
    if ctx["action"]["kind"] == "ruling":
        return dict(status="saved", request=request["id"], saves=saves, rolls=outcome["rolls"])
    active["pending"].remove(request)
    scheduler.retire_ruling(room, request["id"], seat["id"])
    amount = outcome.get("amount", 0)
    for item in saves:
        item["damage"] = (amount if not item["success"] else
                          amount // 2 if ctx["action"]["onSave"] == "half" else 0)
    emit("主持已按豁免结果结算战棋伤害。",
         game._audience(room, seat["id"], permission="combat"))
    return dict(status=outcome["status"], request=request["id"], saves=saves,
                rolls=outcome["rolls"], amount=amount)


def _advance(room, active, ctx, emit, *, clicked=None):
    """Resume without trusting new client targets, formulas, roles or modifiers."""
    from encounters import _binding, _check_cards, _may_act, _selected, manages

    state = room["game"]
    scene = scenes._scene(room, active["scene"])
    units = scenes._units(room)
    seat = room["seats"].get(ctx["by"])
    if (
        not seat
        or active["scene"] != scenes._state(room).get("active")
        or active["turn"] != ctx["turn"]
        or state["mode"] != "combat"
    ):
        raise ValueError("战场或行动者已变化，请主持取消本次等待")
    tokens = [
        scenes._item(scene["tokens"], tid) for tid in (ctx["actor"], *ctx["targets"])
    ]
    bindings = [_binding(state, scene, active, token, units) for token in tokens]
    if not all(bindings):
        raise ValueError("参战棋子或绑定已变化，请主持核实")
    actor = tokens[0]
    action = ctx["action"]
    if ctx.get("ruling"):
        if not manages(seat) or not scenes._visible(scene, seat):
            raise PermissionError("当前主持权限已变化")
        request = scenes._item(active["pending"], ctx["ruling"])
        key = request["rule"].get("dcKey")
        if key and bindings[0][1]["core"].get(key) != action["dc"]:
            raise ValueError("请核对来源卡上已确认的豁免 DC")
        if any(not scenes._token_visible(t, seat, units) for t in tokens):
            raise PermissionError("无法裁定不可见的棋子")
        if (any(not b[1]["npc"] for b in bindings[1:])
                or len({b[1]["id"] for b in bindings[1:]}) != len(tokens)-1):
            raise ValueError("仅限不同的 NPC 目标，真人豁免请交给本人")
    elif ctx.get("slot"):
        if actor["id"] != _selected(active, state, units) or not _may_act(
            room, seat, scene, actor, units, bindings[0]
        ):
            raise PermissionError("当前行动授权已失效，请主持取消本次等待")
    elif ctx["targets"] != [_selected(active, state, units)] or not any(
        z["id"] == action.get("_zone") for z in active.get("zones", [])
    ):
        raise ValueError("区域或触发目标已变化，请主持核实")
    source, *targets = [binding[1] for binding in bindings]
    if clicked:
        _check_cards(room, ctx["stamps"])
        if any(
            not player(member := room["seats"].get(sid)) or member["owner"] != user
            for sid, user in ctx["owners"].items()
        ):
            raise ValueError("掷骰归属已变化，请主持取消本次等待")
    else:
        if any(
            ref["archive"] != game.archive_hash(card["archive"])
            for ref, card in bindings
        ):
            if ctx.get("ruling"):
                raise ValueError("档案已变化，不能继续自动结算")
            return _manual_ruling(
                room, active, ctx, seat, "档案已变化，请主持重新核实", emit
            )
        manual = set(_manual(room))
        ctx["owners"] = {
            c["seat"]: room["seats"][c["seat"]]["owner"]
            for c in (source, *targets)
            if not c.get("npc") and c.get("seat") in manual
        }
    outcome = rules.advance(
        room,
        seat,
        action,
        source,
        targets,
        emit,
        ctx["work"],
        manual=ctx["owners"],
        clicked=clicked,
    )
    if ctx.get("ruling"):
        request = scenes._item(active["pending"], ctx["ruling"])
        if outcome["status"] == "manual":
            if not outcome["rolls"]:
                raise ValueError(outcome["reason"])
            # The GM initiated a valid save. Keep all dice if a later damage
            # rule still requires adjudication, including a player's last click.
            active.pop("rolling", None)
            request["reason"] = outcome["reason"]
            _preserve_rolls(active, ctx, request)
            emit(outcome["reason"], game._audience(room, permission="combat"))
            return dict(status="manual", request=request["id"])
        saves = request["saves"] = []
        for token, card in zip(tokens[1:], targets):
            roll = ctx["work"]["results"]["check:" + card["id"]]
            saves.append(dict(target=token["id"], total=roll["total"], success=roll["success"]))
        if outcome["status"] != "waiting":
            active.pop("rolling", None)
            return _ruling_result(room, active, ctx, seat, outcome, emit)
    if outcome["status"] == "waiting":
        if not clicked:
            scheduler.encounter_wait(room, ctx)
            # A late abort for an earlier action must not cancel the next one.
            active.setdefault("sequence", active["turn"])
            ctx["turn"] = active["turn"] = uid()
            ctx["stamps"] = {
                c["id"]: game.card_snapshot_digest(state["cards"][c["id"]])
                for c in (source, *targets)
            }
        active["rolling"] = ctx
        if ctx.get("ruling"):
            return {"status": "waiting", "request": ctx["ruling"], "saves": saves}
        return {"status": "waiting"}
    active.pop("rolling", None)
    if outcome["status"] == "manual":
        return _manual_ruling(room, active, ctx, seat, outcome["reason"], emit)
    if outcome.get("affected") or action.get("effect", {}).get("concentration"):
        effects.apply_effect(room, action, source["id"], outcome.get("affected", []))
    if ctx.get("cue") and outcome["rolls"]:
        cue = dict(ctx["cue"], roll=outcome["rolls"][-1])
        if outcome["status"] == "miss" and "target" in cue and action["check"] != "save":
            cue["missed"] = True
        scene["effects"] = [*scene.get("effects", [])[-7:], cue]
    if action["kind"] == "check":
        text = "检定已掷，请查看骰点"
    elif outcome["status"] == "miss":
        text = "豁免成功" if action["check"] == "save" else "未命中"
    elif "amount" in outcome:
        text = ("治疗骰" if action["kind"] == "heal" else "伤害骰") + str(
            outcome["amount"]
        )
    else:
        text = "效果已生效"
    emit(
        f"战棋结算 · {action['name']} · {text}",
        game._audience(room, seat["id"], permission="combat"),
    )
    # Raw card IDs and other players' private saves are not part of an action receipt.
    visible = {r["id"] for r in state["rolls"] if game._visible_roll(r, seat)}
    return dict(
        status=outcome["status"],
        rolls=[rid for rid in outcome["rolls"] if rid in visible],
        **({"amount": outcome["amount"]} if "amount" in outcome else {}),
    )


def _area(scene, pos, area):
    x, y = pos
    size = area["size"]
    if area["shape"] == "radius":
        x, y, size = x - size, y - size, size * 2 + 1
    return {
        cell
        for cell in tactical.squares((x, y), size)
        if tactical.kind(scene["tactical"], cell) not in tactical.SOLID
    }


def _cast_zone(room, seat, active, ctx, card, cells, emit):
    action = ctx["action"]
    reason = rules.preflight(action, card, [])
    if reason:
        return _manual_ruling(room, active, ctx, seat, reason, emit)
    if len(active.get("zones", [])) >= 32:
        raise ValueError("当前区域过多，请先移除已失效的区域")
    if "resource" in action:
        rules.adjust(room, seat, card, action["resource"], -action["cost"], emit)
    labels = [tactical.label(p) for p in sorted(cells, key=lambda p: (p[1], p[0]))]
    effects.apply_effect(room, action, card["id"], [], cells=labels)
    emit(
        "持续区域已放置，进入或回合开始时判定。",
        game._audience(room, seat["id"], permission="combat"),
    )
    return {"status": "resolved", "rolls": []}


def act(room, seat, data, active, scene, units, actor, card, action, slot, emit):
    from encounters import _aim, _binding, _id, _require, manages

    state = room["game"]
    if effects.modifiers(room, card["id"])["stasis"]:
        raise ValueError("该棋子处于失能状态，不能使用动作")
    _require(
        scenes._visible(scene, seat) and scenes._token_visible(actor, seat, units),
        "棋子不可用",
    )
    area = action.get("area")
    cells, reason, cue = None, None, None
    if not area and "target" not in data and (action.get("manual") or action["check"] == "manual"):
        # A declared effect may target an empty square (e.g. a portal or
        # unmodeled area spell). Never infer an area, affect an occupant or
        # perform a second roll for a GM-only declaration.
        pos = tactical.parse(data.get("to"))
        if tactical.kind(scene["tactical"], pos) in tactical.SOLID:
            raise ValueError("请选择有效的作用格")
        distance, _, to = _aim(
            scene, actor, dict(size=1, **tactical.center(scene, pos)), seat, units
        )
        if action.get("range") == 0 or distance > action.get("range", float("inf")) + 1e-8:
            raise ValueError("目标超出已确认的作用距离")
        active["used"].setdefault(actor["id"], []).append(slot)
        return _manual_ruling(
            room, active, dict(actor=actor["id"], targets=[], to=to, action=action, slot=slot),
            seat, "指定落点，请主持核对影响范围和豁免", emit,
        )
    if area:
        if "target" in data:
            raise ValueError("区域动作请只选落点，不要指定单个棋子")
        pos = tactical.parse(data.get("to"))
        if tactical.kind(scene["tactical"], pos) in tactical.SOLID:
            raise ValueError("请选择有效的区域落点")
        distance, cover, to = _aim(
            scene, actor, dict(size=1, **tactical.center(scene, pos)), seat, units
        )
        cells = _area(scene, pos, area)
        targets = (
            []
            if action["kind"] == "zone"
            else [
                t
                for t in scene["tokens"]
                if cells & tactical.squares(tactical.point(scene, t), t["size"])
            ]
        )
        if action["kind"] != "zone" and not targets:
            reason = "区域内没有可自动结算的对象，请确认落点"
        eligible = [t for t in scene["tokens"] if scenes._token_visible(t, seat, units)]
        visible = scenes._cell_visibility(scene, seat, eligible)
        if action["kind"] == "zone":
            origin = dict(size=1, **tactical.center(scene, pos))
            for cell in cells:
                try:
                    _aim(
                        scene,
                        origin,
                        dict(size=1, **tactical.center(scene, cell)),
                        seat,
                        units,
                    )
                except ValueError:
                    reason = "持续区域穿过阻隔，请主持核对范围"
                    break
        if any(not visible(p) for p in cells):
            reason = "区域涉及未揭示的格子，请主持核对影响范围"
        for target in targets:
            if (
                target not in eligible
                or not _binding(state, scene, active, target, units)
                or not visible(tactical.point(scene, target))
            ):
                reason = "需要主持核对区域影响范围"
                break
            try:
                _, path_cover, _ = _aim(
                    scene,
                    dict(size=1, **tactical.center(scene, pos)),
                    target,
                    seat,
                    units,
                )
            except ValueError:
                reason = "区域被地形阻隔，请主持核对影响范围"
                break
            cover |= path_cover
        if area["shape"] == "radius" and area["size"] <= 4:
            _, cue = scenes.prepare_effect(
                room,
                seat,
                dict(
                    actor=actor["id"],
                    scene=scene["id"],
                    to=to,
                    mode="area",
                    radius=area["size"],
                ),
                bool(manages(seat)),
            )
    else:
        target = scenes._item(scene["tokens"], _id(data, "target"))
        _require(
            _binding(state, scene, active, target, units), "目标不在此战斗或绑定已变更"
        )
        _require(scenes._token_visible(target, seat, units), "目标不可用")
        distance, cover, to = _aim(scene, actor, target, seat, units)
        if "to" in data and tactical.parse(data["to"]) not in tactical.squares(
            tactical.point(scene, target), target["size"]
        ):
            raise ValueError("目标已经移动，请重新选中当前棋子")
        mode = (
            ("melee" if distance <= scene["scale"] else "ranged")
            if action["kind"] == "damage"
            else ("heal" if action["kind"] == "heal" else "buff")
        )
        _, cue = scenes.prepare_effect(
            room,
            seat,
            dict(
                actor=actor["id"],
                target=target["id"],
                scene=scene["id"],
                to=to,
                mode=mode,
            ),
            bool(manages(seat)),
        )
        targets = [target]
    if "range" in action and (
        distance > action["range"] + 1e-8
        or (not area and action["range"] == 0 and actor is not target)
    ):
        raise ValueError("目标超出已确认的作用距离")
    if any(t["size"] > action.get("effect", {}).get("maxSize", 4) for t in targets):
        raise ValueError("目标体型超过动作允许的上限")
    if edition := rules.edition_reason(rule_profiles.profile_id(room), action):
        reason = edition
    elif state.get("reaction"):
        reason = "反应需要主持裁定"
    elif (
        cover
        and (
            action["kind"] == "damage"
            or action["check"] == "dnd"
            or rules.dex_save(action)
        )
        and (
            area
            or not effects.modifiers(
                room, active["bindings"][targets[0]["id"]]["card"]
            )["dexSave"]
        )
    ):
        reason = "途经掩体，请主持核对修正"
    elif card["core"].get(game._hp_keys(card)[0], 1) <= 0:
        reason = "行动者已倒地，请主持核实是否能行动"
    elif active["bindings"][actor["id"]]["archive"] != game.archive_hash(
        card["archive"]
    ):
        reason = "档案已变化，请主持重新核实"
    active["used"].setdefault(actor["id"], []).append(slot)
    ctx = dict(
        by=seat["id"],
        actor=actor["id"],
        targets=[t["id"] for t in targets],
        turn=active["turn"],
        action=copy.deepcopy(action),
        work={},
        slot=slot,
        cue=cue,
        to=to,
    )
    if reason:
        return _manual_ruling(room, active, ctx, seat, reason, emit)
    if action["kind"] == "zone":
        return _cast_zone(room, seat, active, ctx, card, cells, emit)
    return _advance(room, active, ctx, emit)


def _board(room, scene):
    from encounters import matches_profile

    state = room.get("game", {})
    plans = state.get("encounters", {})
    active = plans.get("active")
    if (not active or state.get("mode") != "combat"
            or not active["scene"] == scene["id"] == scenes._state(room).get("active")):
        return None
    # Some boards carry movement bindings, effects and zones without a saved
    # template. Those existing movement constraints still apply.
    template = plans.get("templates", {}).get(active.get("id"))
    if template is None or matches_profile(room, template):
        return active


def _occupied(scene, token, point=None):
    return {
        tactical.label(p)
        for p in tactical.squares(point or tactical.point(scene, token), token["size"])
    }


def route(room, scene, token, dest, visible, blockers, *, steps=None, teleport=False, committing=True):
    active = _board(room, scene)
    binding = active and active["bindings"].get(token["id"])
    if binding and effects.modifiers(room, binding["card"])["immobile"]:
        raise ValueError("该棋子当前无法移动，请先处理控制效果")
    if teleport:
        return tactical.teleport_path(scene, token, dest, visible, blockers, committing=committing)
    if not active:
        return tactical.route(scene, token, dest, visible, blockers, steps=steps)
    zones = [set(z["cells"]) for z in active.get("zones", [])]
    difficult = {tactical.parse(cell) for cells in zones for cell in cells}
    path, cost = tactical.route(
        scene, token, dest, visible, blockers, difficult=difficult, steps=steps
    )
    if binding and zones and _is_turn(room, binding):
        previous = _occupied(scene, token)
        for point in path[:-1]:
            pos = tactical.point(scene, point)
            covered = _occupied(scene, token, pos)
            if any(covered & z and not previous & z for z in zones):
                raise ValueError(
                    f"路径经过持续区域，请先移动至 {tactical.label(pos)} 判定豁免"
                )
            previous = covered
    return path, cost


def _is_turn(room, binding):
    state = room["game"]
    return (
        state.get("current") == binding["unit"]
        and not state.get("ended")
        and not state.get("reaction")
    )


def entered(room, scene, token, emit, *, previous=None):
    """Only the moving unit's own turn (or its turn start) triggers a web save."""
    from encounters import _binding

    active = _board(room, scene)
    ref = active and active["bindings"].get(token["id"])
    if not ref or not active.get("zones"):
        return
    current = _occupied(scene, token)
    prior = _occupied(scene, token, tactical.parse(previous)) if previous else set()
    inside = [z for z in active["zones"] if current.intersection(z["cells"])]
    active["effects"] = [
        e
        for e in active.get("effects", [])
        if not e.get("zone")
        or e["target"] != ref["card"]
        or any(z["id"] == e["zone"] for z in inside)
    ]
    if not _is_turn(room, ref):
        return
    triggers = [
        z
        for z in inside
        if token["size"] <= z["action"]["effect"].get("maxSize", 4)
        and not prior.intersection(z["cells"])
        and not any(
            e.get("zone") == z["id"] and e["target"] == ref["card"]
            for e in active["effects"]
        )
    ]
    if not triggers:
        return
    z = triggers[0]
    units = scenes._units(room)
    caster = next(
        (
            t
            for t in scene["tokens"]
            if active["bindings"].get(t["id"], {}).get("card") == z["source"]
        ),
        None,
    )
    if (
        not caster
        or not _binding(room["game"], scene, active, caster, units)
        or not _binding(room["game"], scene, active, token, units)
    ):
        emit(
            "区域触发时棋子已变化，请主持裁定。",
            game._audience(room, permission="combat"),
        )
        return
    caster_seat = active["bindings"][caster["id"]]["owner"]
    seat = room["seats"].get(caster_seat) or next(
        (s for s in room["seats"].values() if s["role"] == "kp"), None
    )
    if not seat:
        emit("区域已触发，请主持核对。", game._audience(room, permission="combat"))
        return
    action = {
        k: v for k, v in z["action"].items() if k not in ("resource", "cost", "area")
    }
    action.update(
        kind="control",
        effect=dict(type="restrained", rounds=z["rounds"]),
        _zone=z["id"],
    )
    ctx = dict(
        by=seat["id"],
        actor=caster["id"],
        targets=[token["id"]],
        turn=active["turn"],
        action=action,
        work={},
    )
    if len(triggers) > 1:
        return _manual_ruling(
            room, active, ctx, seat, "多个区域重叠，请核对豁免及效果", emit
        )
    return _advance(room, active, ctx, emit)


def transition(room, before, after, emit):
    """Tick a turn once even if end_turn and next are separate commands."""
    from encounters import rotate

    active = room["game"]["encounters"].get("active")
    if not active:
        return
    changed = before[:3] != after[:3]
    if before[0] == "combat" and not before[3] and before[2] and (changed or after[3]):
        ended = next(
            (
                ref["card"]
                for ref in active["bindings"].values()
                if ref["unit"] == before[2]
            ),
            None,
        )
        if ended:
            effects.tick(room, ended_card=ended)
    if after[0] == before[0] == "combat" and after[1] > before[1]:
        effects.tick(room, round_changed=True)
    if after[0] != "combat":
        active.update(zones=[], effects=[])
    rotate(room, reset=changed)
    if (
        changed
        and after[0] == "combat"
        and after[2]
        and not after[3]
        and active.get("zones")
        and active["scene"] == scenes._state(room).get("active")
    ):
        scene = scenes._scene(room, active["scene"])
        token = next(
            (t for t in scene["tokens"] if t.get("initiative") == after[2]), None
        )
        if token:
            entered(room, scene, token, emit)


def retire(room, unit_id):
    """The initiative binding survives a map-only removal, even after the token is gone."""
    active = room.get("game", {}).get("encounters", {}).get("active")
    if not active:
        return
    for tid, binding in list(active["bindings"].items()):
        if binding["unit"] == unit_id:
            effects.clear_actor(room, binding["card"])
            del active["bindings"][tid]
