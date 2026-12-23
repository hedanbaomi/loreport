"""Room scenes: permission-checked maps and investigation boards.

Map coordinates are in a 0..1000 scene space. Views and rendered images are
constructed per seat and never include the stored source image.
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import io
import json
import math
import re
import uuid

import tactical

try:
    from PIL import Image, ImageDraw
except ImportError:  # The rest of the application can start without Pillow.
    Image = ImageDraw = None

MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_ITEMS = 500
BOARD_LIMIT = 1_000_000_000


def _id():
    return uuid.uuid4().hex


def _text(value, limit=300, required=False):
    if (
        not isinstance(value, str)
        or len(value) > limit
        or (required and not value.strip())
    ):
        raise ValueError("无效的文本")
    return value.strip()


def _number(value, low=0, high=1000):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not low <= value <= high
        or not math.isfinite(value)
    ):
        raise ValueError("数值超出范围")
    return value


def _enum(value, values):
    if value not in values:
        raise ValueError("无效的选项")
    return value


def _manager(seat):
    return seat.get("role") == "kp" or (
        seat.get("role") == "assistant" and "map" in seat.get("permissions", [])
    )


def _require_manager(seat):
    if not _manager(seat):
        raise PermissionError("需要场景管理权限")


def _seat_id(seat):
    return seat.get("id")


def _visibility(room, value):
    if value == "all":
        return "all"
    if (
        not isinstance(value, list)
        or len(value) > len(room.get("seats", {}))
        or any(not isinstance(x, str) or x not in room.get("seats", {}) for x in value)
    ):
        raise ValueError("无效的可见席位")
    return list(dict.fromkeys(value))


def _existing_visibility(room, value):
    if value == "all":
        return "all"
    if isinstance(value, list):
        seats = room.get("seats", {})
        return list(
            dict.fromkeys(x for x in value if isinstance(x, str) and x in seats)
        )
    return "all"


def _visible(item, seat):
    visibility = item.get("visibility", "all")
    return _manager(seat) or visibility == "all" or _seat_id(seat) in visibility


def _state(room):
    return room.setdefault("scenes", {"active": None, "items": []})


def _scene(room, sid):
    for scene in _state(room)["items"]:
        if scene["id"] == sid:
            return scene
    raise ValueError("场景不存在")


def _item(items, iid):
    for item in items:
        if item["id"] == iid:
            return item
    raise ValueError("对象不存在")


def _cap(items):
    if len(items) >= MAX_ITEMS:
        raise ValueError("场景对象数量已达上限")


def _own(token, seat):
    return token.get("seat") is not None and token["seat"] == _seat_id(seat)


def _unit_visible(unit, seat):
    return (
        not unit.get("hidden")
        or seat.get("role") == "kp"
        or (
            seat.get("role") == "assistant"
            and any(p in seat.get("permissions", []) for p in ("combat", "*"))
        )
    )


def _token_visible(token, seat, units):
    unit_id = token.get("initiative")
    return _visible(token, seat) and (
        not unit_id or (_unit_visible(units.get(unit_id, {"hidden": True}), seat))
    )


def _units(room):
    return {unit["id"]: unit for unit in room.get("game", {}).get("initiative", [])}


def _path(points, minimum=1):
    if not isinstance(points, list) or not minimum <= len(points) <= 100:
        raise ValueError("路径无效")
    if any(not isinstance(p, dict) for p in points):
        raise ValueError("路径无效")
    return [{"x": _number(p.get("x")), "y": _number(p.get("y"))} for p in points]


def _revealed(scene, seat, x, y, tokens=None):
    if _manager(seat) or not scene.get("fog", True):
        return True
    for r in scene.get("covers", []):
        if r["x"] <= x <= r["x"] + r["w"] and r["y"] <= y <= r["y"] + r["h"]:
            return False
    for r in scene.get("reveals", []):
        if r["x"] <= x <= r["x"] + r["w"] and r["y"] <= y <= r["y"] + r["h"]:
            return True
    for c in scene.get("explored", {}).get(_seat_id(seat), []):
        if math.hypot(x - c["x"], y - c["y"]) <= c["r"]:
            return True
    # Auto-reveal is restricted to this seat's own units.
    for token in scene.get("tokens", []) if tokens is None else tokens:
        if (
            _own(token, seat)
            and token.get("sight", 0)
            and math.hypot(x - token["x"], y - token["y"]) <= token["sight"]
        ):
            return True
    return False


def _compact_explored(circles, limit=MAX_ITEMS):
    """Deduplicate and compact explored vision circles so movement never locks at MAX_ITEMS."""
    if not circles:
        return circles
    # Pass 1: drop circles strictly subsumed by another circle (prefer keeping larger/newer).
    kept = []
    for circle in circles:
        x, y, r = circle["x"], circle["y"], circle["r"]
        if any(
            math.hypot(x - other["x"], y - other["y"]) + r <= other["r"] + 0.5
            for other in kept
        ):
            continue
        # Remove older circles subsumed by this newer circle.
        kept = [
            other
            for other in kept
            if not (math.hypot(other["x"] - x, other["y"] - y) + other["r"] <= r + 0.5)
        ]
        kept.append(circle)
    # Pass 2: only when still over the hard limit, progressively collapse closely overlapping circles.
    if len(kept) > limit:
        for overlap in (0.15, 0.35, 0.6, 0.85):
            if len(kept) <= limit:
                break
            compacted = []
            for circle in reversed(kept):
                x, y, r = circle["x"], circle["y"], circle["r"]
                if any(
                    math.hypot(x - other["x"], y - other["y"])
                    <= max(other["r"], r) * overlap
                    and r <= other["r"] + 0.5
                    for other in compacted
                ):
                    continue
                compacted.append(circle)
            compacted.reverse()
            kept = compacted
    # Pass 3: guaranteed upper bound keeping the most recent explored circles.
    if len(kept) > limit:
        kept = kept[-limit:]
    return kept


def _can_explore(room, scene, token, units):
    # Record only what the beneficiary could see now, even on a GM move.
    owner = room.get("seats", {}).get(token.get("seat"))
    return (
        owner and token.get("sight", 0) > 0
        and _visible(scene, owner) and _token_visible(token, owner, units)
    )


def _dynamic(scene):
    return bool(scene.get("tactical", {}).get("environment", {}).get("vision"))


def _remember(scene, sid, tokens):
    # Store only the last seen terrain category, never object names or artwork.
    cells = tactical.field_of_view(scene, tokens)
    memory = scene.setdefault("_memory", {}).setdefault(sid, {})
    symbols = {v: k for k, v in tactical.KINDS.items()}
    for pos in cells:
        memory[tactical.label(pos)] = symbols[tactical.kind(scene["tactical"], pos)]


def _remember_all(room, scene):
    if not _dynamic(scene) or not scene["fog"]:
        return
    units = _units(room)
    for sid, owner in room.get("seats", {}).items():
        if not _visible(scene, owner) or _manager(owner):
            continue
        owned = [t for t in scene["tokens"] if _own(t, owner) and _token_visible(t, owner, units)]
        if owned or scene["reveals"]:
            _remember(scene, sid, owned)


def _explore(room, scene, token, units):
    if _dynamic(scene):
        if scene["fog"] and _can_explore(room, scene, token, units):
            _remember(scene, token["seat"], [token])
        return True
    if _can_explore(room, scene, token, units):
        explored = scene.setdefault("explored", {})
        circles = explored.setdefault(token["seat"], [])
        circle = {"x": token["x"], "y": token["y"], "r": token["sight"]}
        if any(
            math.hypot(circle["x"] - c["x"], circle["y"] - c["y"]) + circle["r"]
            <= c["r"] + 0.5
            for c in circles
        ):
            return False
        circles.append(circle)
        if len(circles) > MAX_ITEMS:
            explored[token["seat"]] = _compact_explored(circles, MAX_ITEMS)
        return True
    return False


def _explore_path(room, scene, token, path, units):
    if _dynamic(scene):
        return _explore(room, scene, {**token, **path[-1]}, units)
    if not _can_explore(room, scene, token, units):
        return False
    radius = token["sight"]
    points = []
    previous = {"x": token["x"], "y": token["y"]}
    for point in path:
        distance = math.hypot(point["x"] - previous["x"], point["y"] - previous["y"])
        count = max(1, math.ceil(distance / max(10, radius)))
        if len(points) + count > MAX_ITEMS:
            step = max(1, math.ceil(count / max(1, MAX_ITEMS - len(points))))
            indices = list(range(step, count, step))
            if not indices or indices[-1] != count:
                indices.append(count)
        else:
            indices = range(1, count + 1)
        points.extend(
            {
                "x": previous["x"] + (point["x"] - previous["x"]) * i / count,
                "y": previous["y"] + (point["y"] - previous["y"]) * i / count,
                "r": radius,
            }
            for i in indices
        )
        previous = point
    if len(points) > MAX_ITEMS:
        stride = len(points) / MAX_ITEMS
        points = [points[min(len(points) - 1, int(i * stride))] for i in range(MAX_ITEMS)]
    explored = scene.setdefault("explored", {})
    circles = explored.setdefault(token["seat"], [])
    before = list(circles)
    circles.extend(points)
    compacted = _compact_explored(circles, MAX_ITEMS)
    explored[token["seat"]] = compacted
    return compacted != before


def _subtract(rectangles, x, y, w, h):
    result = []
    for r in rectangles:
        x1, y1, x2, y2 = r["x"], r["y"], r["x"] + r["w"], r["y"] + r["h"]
        ax, ay, bx, by = max(x1, x), max(y1, y), min(x2, x + w), min(y2, y + h)
        if ax >= bx or ay >= by:
            result.append(r)
            continue
        for px, py, pw, ph in (
            (x1, y1, x2 - x1, ay - y1),
            (x1, by, x2 - x1, y2 - by),
            (x1, ay, ax - x1, by - ay),
            (bx, ay, x2 - bx, by - ay),
        ):
            if pw > 0 and ph > 0:
                result.append({"x": px, "y": py, "w": pw, "h": ph})
    if len(result) > MAX_ITEMS:
        raise ValueError("迷雾区域过多")
    return result


def _image_data(value):
    if not isinstance(value, str) or len(value) > MAX_IMAGE_BYTES * 2:
        raise ValueError("图片过大或格式无效")
    if "," in value:
        header, value = value.split(",", 1)
        if header not in (
            "data:image/png;base64",
            "data:image/jpeg;base64",
            "data:image/webp;base64",
        ):
            raise ValueError("仅支持 PNG、JPEG、WebP 图片")
    try:
        raw = base64.b64decode(value, validate=True)
        if len(raw) > MAX_IMAGE_BYTES or not raw or Image is None:
            raise ValueError("图片过大或服务端缺少 Pillow")
        with Image.open(io.BytesIO(raw)) as im:
            if (
                im.format not in ("PNG", "JPEG", "WEBP")
                or im.width * im.height > 16_000_000
            ):
                raise ValueError("图片格式或尺寸无效")
            im.verify()
    except (
        binascii.Error,
        OSError,
        Image.DecompressionBombError if Image else OSError,
    ) as exc:
        raise ValueError("图片无效") from exc
    return base64.b64encode(raw).decode("ascii")


def apply(room, seat, op, data, emit):
    """Apply a single scene command or raise ValueError / PermissionError."""
    if (
        not isinstance(data, dict)
        or not isinstance(op, str)
        or not op.startswith("scene.")
    ):
        raise ValueError("无效的场景命令")
    action = op[6:]
    state = _state(room)
    if action in ("create", "tactical"):
        _require_manager(seat)
        _cap(state["items"])
        if action == "create" and ("rows" in data or "tactical" in data):
            raise ValueError("战棋地图请使用 scene.tactical")
        board = tactical.build(data, state.get("artwork")) if action == "tactical" else None
        kind = "map" if board else _enum(data.get("kind"), ("map", "board"))
        scene = {
            "id": _id(),
            "name": _text(data.get("name", ""), 100, True),
            "kind": kind,
            "visibility": _visibility(room, data.get("visibility", "all")),
        }
        if kind == "map":
            scene.update(
                {
                    "grid": "square",
                    "grid_size": 50,
                    "scale": 1,
                    "unit": "m",
                    "fog": True,
                    "reveals": [],
                    "covers": [],
                    "explored": {},
                    "tokens": [],
                    "marks": [],
                    "proposals": [],
                    "image": None,
                    "revision": 0,
                }
            )
        else:
            scene.update({"nodes": [], "edges": []})
        if board:
            # Validate into a detached scene. A bad last token must leave no partial map.
            scene.update(
                tactical=board,
                grid_size=1000 / max(len(board["rows"]), len(board["rows"][0])),
                unit=_text(data.get("unit", "m"), 12, True),
                scale=_number(data.get("scale", 1), 0.001, 100000),
                fog=data.get("fog", True),
            )
            units = _units(room)
            for spec in data.get("tokens", []):
                values = dict(spec)
                uid = spec.get("initiative")
                if uid is not None:
                    unit = units.get(uid) if isinstance(uid, str) else None
                    if not unit or not _unit_visible(unit, seat):
                        raise ValueError("先攻单位无效，请使用本房间可见的 initiative ID")
                    values.setdefault("name", unit["name"][:80])
                    if not unit.get("hidden"):
                        values.setdefault("seat", unit.get("seat"))
                _map_apply(room, seat, scene, "token", values, emit, creating=True)
        state["items"].append(scene)
        activate = data.get("activate", state["active"] is None) if board else state["active"] is None
        if activate:
            state["active"] = scene["id"]
        if scene["visibility"] == "all":
            emit("创建了场景", audience=None)
        return {"id": scene["id"]}
    scene = _scene(room, data.get("scene"))
    if not _visible(scene, seat):
        raise PermissionError("场景不可见")
    if action == "deactivate":
        _require_manager(seat)
        if "tactical" not in scene or scene["id"] != state.get("active"):
            raise ValueError("请重新选择当前战棋地图")
        if not between_battles(room):
            raise ValueError("请先结束战斗、先攻收集和待裁定操作，再撤下战棋地图")
        state["active"] = None
        if scene["visibility"] == "all":
            emit("当前战棋地图已撤下，可重新启用")
    elif action == "activate":
        _require_manager(seat)
        state["active"] = scene["id"]
        if scene["visibility"] == "all":
            emit("切换了场景", audience=None)
    elif action == "settings":
        _require_manager(seat)
        updates = {}
        if "name" in data:
            updates["name"] = _text(data["name"], 100, True)
        if "visibility" in data:
            updates["visibility"] = _visibility(room, data["visibility"])
            if updates["visibility"] != "all":
                protected = _protected_pieces(room, seat, scene, _units(room))
                for holders in protected.values():
                    if any(sid not in updates["visibility"] and sid in room["seats"]
                           and _visible(scene, room["seats"][sid]) for sid in holders):
                        raise PermissionError("主持裁定不能隐藏行动或响应中的地图")
        if "link" in data:
            link = data["link"]
            if link is not None and (
                not _visible(_scene(room, link), seat) or link == scene["id"]
            ):
                raise ValueError("关联场景无效")
            updates["link"] = link
        if scene["kind"] == "map":
            if "grid" in data:
                updates["grid"] = _enum(data["grid"], ("square", "hex", "none"))
            if "grid_size" in data:
                updates["grid_size"] = _number(data["grid_size"], 5, 500)
            if "scale" in data:
                updates["scale"] = _number(data["scale"], 0.001, 100000)
            if "unit" in data:
                updates["unit"] = _text(data["unit"], 12, True)
            if "freeTeleport" in data:
                if "tactical" not in scene or type(data["freeTeleport"]) is not bool:
                    raise ValueError("请在战棋地图上指定是否允许自主传送")
                if data.get("mapRevision") != scene.get("revision", 0):
                    raise ValueError("地图已变化，请重新核对传送设置")
                updates["freeTeleport"] = data["freeTeleport"]
            if "fog" in data:
                if not isinstance(data["fog"], bool):
                    raise ValueError("迷雾选项无效")
                updates["fog"] = data["fog"]
                if data["fog"] and not scene["fog"]:
                    _guard_proxy_fog(room, seat, scene, {"fog": True})
            if "image" in data:
                if "tactical" in scene and data["image"]:
                    raise ValueError("战棋地图使用地形底图，不能替换为图片")
                updates["image"] = _image_data(data["image"]) if data["image"] else None
            if "tactical" in scene and (
                updates.get("grid", "square") != "square"
                or updates.get("grid_size", scene["grid_size"]) != scene["grid_size"]
            ):
                raise ValueError("战棋地图的方格尺寸由 rows 决定")
        if any(key in data for key in ("tiles", "theme", "terrain", "environment", "door", "light")):
            if "mapRevision" in data and data["mapRevision"] != scene.get("revision", 0):
                raise ValueError("地图已变化，请按最新地图重新选择")
            if "tactical" not in scene:
                raise ValueError("仅战棋地图可以更新战棋背景或地形")
            if "tiles" in data and "terrain" in data:
                raise ValueError("请分开修改地形和格号")
            assets = state.get("artwork")
            board = scene["tactical"]
            if "tiles" in data:
                board = tactical.change_tiles(scene, data["tiles"])
            if "terrain" in data:
                board = tactical.set_terrain(scene, data["terrain"], assets)
            if "theme" in data:
                board = {**board, "theme": tactical.artwork(data["theme"], "background", assets)}
                if board["theme"] != scene["tactical"]["theme"]:
                    board.pop("aligned", None)
            changes = [k for k in ("environment", "door", "light") if k in data]
            if len(changes) > 1:
                raise ValueError("请分开提交环境、门或灯的修改")
            if changes:
                key = changes[0]
                spec = data[key]
                if key != "environment":
                    flag = "open" if key == "door" else "on"
                    tactical.fields(spec, {"at", flag}, key)
                    at = tactical.label(tactical.parse(spec.get("at")))
                    env = copy.deepcopy(board.get("environment", {}))
                    match = next((v for v in env.get(key + "s", []) if v["at"] == at), None)
                    if not match or type(spec.get(flag)) is not bool:
                        raise ValueError("请选择地图上已有的门或光源并指定开关状态")
                    match[flag] = spec[flag]
                    spec = env
                board = tactical.change_environment(scene, board, spec)
            updates["tactical"] = board
            _guard_proxy_fog(room, seat, scene, updates)
        scene.update(updates)
        if scene["kind"] == "map" and any(k in updates for k in ("image", "fog", "tactical", "freeTeleport")):
            _remember_all(room, scene)
            scene["revision"] = scene.get("revision", 0) + 1
    elif action == "delete":
        _require_manager(seat)
        encounter = room.get("game", {}).get("encounters", {}).get("active") or {}
        if encounter.get("scene") == scene["id"] and encounter.get("pending"):
            raise ValueError("请先处理此战棋地图的待裁定动作")
        if _protected_pieces(room, seat, scene, _units(room)):
            raise PermissionError("主持裁定不能删除包含行动或响应棋子的地图")
        if "tactical" in scene:
            if not between_battles(room):
                raise ValueError("请先结束战斗、先攻收集和待裁定操作，再删除战棋地图")
            if data.get("deleteRevision") != deletion_revision(room, scene):
                raise ValueError("战棋地图已变化或缺少删除版本，请刷新后重新确认")
            if encounter.get("scene") == scene["id"]:
                # Retain saved templates and cards, not a runtime bound to a deleted board.
                room["game"]["encounters"].pop("active")
        state["items"].remove(scene)
        if state["active"] == scene["id"]:
            state["active"] = None
        for other in state["items"]:
            if other.get("link") == scene["id"]:
                other["link"] = None
            for node in other.get("nodes", []):
                if node.get("link") == scene["id"]:
                    node["link"] = None
    elif scene["kind"] == "map":
        return _map_apply(room, seat, scene, action, data, emit) or {"ok": True}
    elif scene["kind"] == "board":
        _board_apply(room, seat, scene, action, data, emit)
    else:
        raise ValueError("未知场景类型")
    return {"ok": True}


def _cell_visibility(scene, seat, eligible):
    if _manager(seat) or not scene.get("fog", True):
        return lambda pos: True
    owned = [t for t in eligible if _own(t, seat)]
    if _dynamic(scene):
        return tactical.field_of_view(scene, owned).__contains__
    return lambda pos: _revealed(scene, seat, **tactical.center(scene, pos), tokens=owned)


def _turn_token(scene, unit):
    """Resolve once against the real board. A hidden binding must not promote a substitute."""
    if not unit or not unit.get("active", True):
        return None
    for token in scene["tokens"]:
        if token.get("initiative") == unit["id"]:
            return token["id"]
    if not unit.get("seat") or unit["id"] in scene.get("_detached", ()):
        return None
    candidates = [
        t["id"] for t in scene["tokens"]
        if not t.get("initiative") and t.get("seat") == unit["seat"]
    ]
    return candidates[0] if len(candidates) == 1 else None


def _protected_pieces(room, seat, scene, units):
    """Preserve both the underlying turn and an interrupt, including on dormant boards."""
    game = room.get("game", {})
    if "tactical" not in scene or seat.get("kind") != "ai" or game.get("mode") != "combat":
        return {}
    protected = {}
    current = units.get(game.get("current"))
    if current and not game.get("ended"):
        controller = current.get("controller") or current.get("seat")
        if controller and controller != seat["id"] and (actor := _turn_token(scene, current)):
            protected[actor] = {controller}
    responder = (game.get("reaction") or {}).get("seat")
    player = room.get("seats", {}).get(responder)
    if player and player["role"] == "pl" and responder != seat["id"] and _visible(scene, player):
        for piece in scene["tokens"]:
            if _own(piece, player) and _token_visible(piece, player, units):
                protected.setdefault(piece["id"], set()).add(responder)
    return protected


def _guard_proxy_fog(room, seat, scene, change):
    """Reject a visibility regression without granting the proxy the owner's sight."""
    if seat.get("kind") != "ai" or "tactical" not in scene:
        return
    units = _units(room)
    current = units.get(room.get("game", {}).get("current")) or {}
    proxy = room.get("seats", {}).get(current.get("controller"))
    if not proxy or proxy["id"] == seat["id"] or not _visible(scene, proxy):
        return
    tid = _turn_token(scene, current)
    if tid not in _protected_pieces(room, seat, scene, units):
        return
    eligible = [t for t in scene["tokens"] if _token_visible(t, proxy, units)]
    token = next((t for t in eligible if t["id"] == tid), None)
    if token and not _own(token, proxy):
        pos = tactical.point(scene, token)
        if _cell_visibility(scene, proxy, eligible)(pos) and not _cell_visibility(
                {**scene, **change}, proxy, eligible)(pos):
            raise PermissionError("本次迷雾调整会遮住代理玩家正在操作的棋子")


def check_unit_visibility(room, seat, changes):
    """An AI ruling cannot hide a responder's piece through its initiative link."""
    if seat.get("kind") != "ai" or not room.get("game", {}).get("reaction") or not isinstance(changes, list):
        return
    hiding = {str(u["id"]) for u in changes if isinstance(u, dict) and u.get("id") and u.get("hidden")}
    if not hiding:
        return
    units = _units(room)
    for scene in room.get("scenes", {}).get("items", ()):
        protected = _protected_pieces(room, seat, scene, units)
        if protected and any(t["id"] in protected and t.get("initiative") in hiding for t in scene["tokens"]):
            raise PermissionError("主持裁定不能隐藏响应中的棋子")


def _acting(room, seat, scene, token, units):
    """Player actions on a visible tactical token. Delegation grants no extra sight."""
    if seat.get("role") != "pl":
        return False
    game = room.get("game", {})
    if game.get("mode") != "combat":
        return _own(token, seat)
    if scene["id"] != _state(room)["active"]:
        return False
    if reaction := game.get("reaction"):
        return reaction["seat"] == _seat_id(seat) and _own(token, seat)
    current = units.get(game.get("current"))
    if (not current or game.get("ended") or not _unit_visible(current, seat)
            or (current.get("controller") or current.get("seat")) != _seat_id(seat)):
        return False
    # The unit's designated controller can operate its owner's piece during
    # this turn, never a piece explicitly assigned to an unrelated seat.
    return (
        token.get("seat") in (current.get("seat"), _seat_id(seat))
        and _turn_token(scene, current) == token["id"]
    )


def prepare_effect(room, seat, spec, combat_admin):
    """Validate the optional visual cue before rolling, without resolving any rules."""
    tactical.fields(spec, {"scene", "actor", "to", "mode", "radius", "target", "shape", "visual"}, "战棋演出")
    scene = _scene(room, spec.get("scene"))
    if scene["id"] != _state(room)["active"] or "tactical" not in scene or not _visible(scene, seat):
        raise PermissionError("当前战棋地图不可用")
    units = _units(room)
    eligible = [t for t in scene["tokens"] if _token_visible(t, seat, units)]
    visible = _cell_visibility(scene, seat, eligible)
    tokens = [t for t in eligible if _own(t, seat) or visible(tactical.point(scene, t))]
    actor = _item(tokens, spec.get("actor"))
    if not combat_admin and not _acting(room, seat, scene, actor, units):
        raise PermissionError("当前不能操作该棋子")
    mode = _enum(spec.get("mode"), ("melee", "ranged", "area", "heal", "buff"))
    pos = tactical.parse(spec.get("to"))
    if not visible(pos) or tactical.kind(scene["tactical"], pos) == "void":
        raise ValueError("目标格不可用")
    effect = {"actor": actor["id"], "from": actor["at"], "mode": mode, "to": tactical.label(pos)}
    if "visual" in spec:
        # Opaque local artwork ID only. Never a URL, ability name or rule.
        visual = spec["visual"]
        if not isinstance(visual, str) or not re.fullmatch("[a-z][a-z0-9-]{0,23}", visual):
            raise ValueError("演出编号无效")
        effect["visual"] = visual
    if mode == "area":
        radius = spec.get("radius", 1)
        if type(radius) is not int or not 1 <= radius <= 4 or "target" in spec:
            raise ValueError("范围演出需要 1 至 4 格半径，不指定单个目标")
        effect["radius"] = radius
        if "shape" in spec:
            effect["shape"] = _enum(spec["shape"], ("square", "circle", "line", "cone"))
            if effect["shape"] in ("line", "cone") and pos == tactical.point(scene, actor):
                raise ValueError("请选择朝向")
    else:
        if "shape" in spec:
            raise ValueError("单体演出不能指定范围")
        target = _item(tokens, spec.get("target"))
        if "radius" in spec or pos not in tactical.squares(tactical.point(scene, target), target["size"]):
            raise ValueError("请重新确认棋子所在格")
        effect["target"] = target["id"]
    return scene, effect


def _battle_path(room, seat, scene, token, units, dest, *, steps=None, origin=None,
                 teleport=False, committing=True):
    if teleport and scene["id"] != _state(room).get("active"):
        raise ValueError("请在当前战棋地图上确认传送")
    if not _manager(seat) and not _acting(room, seat, scene, token, units):
        raise PermissionError("请在当前战棋地图上移动本回合的棋子")
    eligible = [t for t in scene["tokens"] if _token_visible(t, seat, units)]
    visible = _cell_visibility(scene, seat, eligible)
    if not _own(token, seat) and not visible(tactical.point(scene, token)):
        raise PermissionError("不能移动该棋子")
    if origin is not None and origin != tactical.point(scene, token):
        raise ValueError("棋子位置已变化，请重新选择路径")
    blockers = set()
    for other in eligible:
        pos = tactical.point(scene, other)
        if other is not token and (_own(other, seat) or visible(pos)):
            blockers.update(tactical.squares(pos, other["size"]))
    import encounter_runtime

    return encounter_runtime.route(
        room, scene, token, dest, visible, blockers, steps=steps, teleport=teleport, committing=committing
    )


def _visible_motion(motion, size, visible):
    return all(
        visible(cell)
        for label in (motion["from"], *motion["route"])
        for cell in tactical.squares(tactical.parse(label), size)
    )


def _record_motion(room, scene, token, path, units, *, appearance=None):
    # Freeze the audience before this movement can reveal terrain or change sight.
    motion = {
        "id": _id(), "from": token["at"],
        "route": [tactical.label(tactical.point(scene, step)) for step in path],
    }
    if appearance:
        motion.update(travel="teleport", appearance=appearance)
    audience = {}
    for seat in room.get("seats", {}).values():
        if (seat.get("kind") != "human" or not _visible(scene, seat)
                or not _token_visible(token, seat, units)):
            continue
        eligible = [t for t in scene["tokens"] if _token_visible(t, seat, units)]
        if _visible_motion(motion, token["size"], _cell_visibility(scene, seat, eligible)):
            audience[seat["id"]] = seat.get("owner")
    scene.setdefault("_motions", {})[token["id"]] = {"motion": motion, "audience": audience}
    # A painted route can leave a zone and re-enter it on the final step.
    return motion["route"][-2] if len(path) > 1 else motion["from"]


def _commit_move(room, scene, token, path, units, emit, *, cost, appearance):
    dest = path[-1]
    moved = (token["x"], token["y"]) != (dest["x"], dest["y"])
    if "tactical" in scene:
        previous = _record_motion(room, scene, token, path, units, appearance=appearance)
        _record_travel(room, scene, token, cost)
    # Legacy fog interpolates a trail between waypoints. Never reveal an
    # intermediate point of a teleport, including in saved exploration.
    explored = (_explore(room, scene, {**token, **dest}, units) if appearance
                else _explore_path(room, scene, token, path, units))
    token.update(dest)
    if "tactical" in scene:
        import encounter_runtime

        token["at"] = tactical.label(tactical.point(scene, dest))
        encounter_runtime.entered(room, scene, token, emit, previous=previous)
    if explored or (moved and token.get("sight", 0) > 0):
        scene["revision"] = scene.get("revision", 0) + 1


def _stride_turn(room):
    game = room.get("game", {})
    if game.get("mode") == "combat":
        return [game.get("_movementTurn"), game.get("round"), game.get("current")]
    return None


def _spent(room, scene, token):
    record = scene.get("_travel", {}).get(token["id"], {})
    turn = _stride_turn(room)
    return record["cost"] if turn and record.get("turn") == turn else 0


def _record_travel(room, scene, token, cost):
    if token.get("stride") and (turn := _stride_turn(room)):
        spent = _spent(room, scene, token)
        scene.setdefault("_travel", {})[token["id"]] = {"turn": turn, "cost": spent + cost}


def _turn_stamp(room, scene, token):
    g = room.get("game", {})
    stamp = [room.get("scheduler", {}).get("turn"), g.get("mode"), g.get("round"),
            g.get("current"), token["initiative"], token["size"], token.get("seat"),
            g.get("controlRevision", 0)]
    if record := scene.get("_motions", {}).get(token["id"]):
        stamp.append(record["motion"]["id"])
    return stamp


def between_battles(room):
    game = room.get("game", {})
    plans = game.get("encounters", {})
    active = plans.get("active", {})
    return (
        game.get("mode", "free") == "free"
        and not any(game.get(key) for key in ("current", "reaction", "proxy", "collecting"))
        and not (plans.get("starting") or active.get("rolling") or active.get("pending"))
    )


def initiative_links(room, ids):
    """Only real bindings count, never a matching name, seat or token ID."""
    return [
        (scene, token) for scene in room.get("scenes", {}).get("items", ())
        for token in scene.get("tokens", ()) if token.get("initiative") in ids
    ]


def _revision(stamp):
    data = json.dumps(stamp, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()[:32]


def _incoming_links(items):
    """Index the exact references scene.delete would reset, once per projection."""
    links = {}
    for other in items:
        if target := other.get("link"):
            links.setdefault(target, []).append([other["id"]])
        for node in other.get("nodes", ()):
            if target := node.get("link"):
                links.setdefault(target, []).append([other["id"], node["id"]])
    return links


def deletion_revision(room, scene, incoming=None):
    """The image revision omits e.g. zero-sight pieces, titles, marks and proposals."""
    if incoming is None:
        incoming = _incoming_links(room["scenes"]["items"])
    return _revision([
        room.get("id"), room.get("game", {}).get("_rosterRevision"),
        room["scenes"].get("active") == scene["id"], scene, incoming.get(scene["id"], []),
    ])


def cleanup_revision(room):
    """Pin the whole roster and its cross-map bindings, not unrelated chat."""
    game = room.get("game", {})
    if not game.get("initiative") or not between_battles(room):
        return None
    active = game.get("encounters", {}).get("active", {})
    stamp = [
        room.get("id"), room.get("accessRevision", 0), game.get("_rosterRevision"),
        game["initiative"], room.get("scenes", {}).get("active"),
        active.get("id"), active.get("turn"),
        [[s["id"], s["name"], s.get("revision"), t] for s, t in initiative_links(room, _units(room))],
    ]
    return _revision(stamp)


def check_cleanup(room, revision):
    if not isinstance(revision, str) or revision != cleanup_revision(room):
        raise ValueError("仅可在战斗、先攻收集和待裁定操作结束后清理，请刷新并核对先攻表和地图绑定")


def prepare_retirement(room, seat, data):
    """Never leave an invisible blocker when the corresponding initiative ID disappears."""
    uid = data.get("id")
    if not isinstance(uid, str) or not uid:
        raise ValueError("先攻单位不存在")
    state = room.get("scenes", {})
    linked = [
        (scene, token) for scene in state.get("items", ()) if "tactical" in scene
        for token in scene["tokens"] if token.get("initiative") == uid
    ]
    if not linked and not any(key in data for key in ("scene", "token", "also")):
        return []
    _require_manager(seat)
    if "cleanupRevision" in data:
        check_cleanup(room, data["cleanupRevision"])
    elif not data.get("scene") or data["scene"] != state.get("active"):
        raise ValueError("旧地图上的棋子需要在战斗结束后核对绑定，或切换到对应战棋再确认退场")
    also = data.get("also", [])
    if not isinstance(also, list) or len(also) + 1 != len(linked):
        raise ValueError("战棋绑定有变化或涉及多张地图，请核对全部关联棋子")
    expected = {(scene["id"], token["id"]) for scene, token in linked}
    for pair in [data, *also]:
        if (not isinstance(pair, dict) or not isinstance(pair.get("scene"), str)
                or not isinstance(pair.get("token"), str)
                or (pair["scene"], pair["token"]) not in expected):
            raise ValueError("先攻绑定已变化，请重新选择棋子")
        expected.remove((pair["scene"], pair["token"]))
    if seat.get("kind") == "ai":
        units = _units(room)
        for scene, token in linked:
            if token["id"] in _protected_pieces(room, seat, scene, units):
                raise PermissionError("主持裁定不能让行动或响应中的棋子退场")
    return linked


def _detach(scene, token, units):
    """Map-only removal must not hand the same turn to a pet or other loose piece."""
    uid = token.get("initiative")
    if "tactical" in scene and uid in units:
        prior = [key for key in scene.get("_detached", ()) if key in units and key != uid]
        scene["_detached"] = [*prior, uid]


def remove_token(scene, token):
    tid = token["id"]
    scene["proposals"] = [p for p in scene["proposals"] if p["token"] != tid]
    if "effects" in scene:
        scene["effects"] = [
            e for e in scene["effects"] if tid not in (e["actor"], e.get("target"))
        ]
    scene.get("_motions", {}).pop(tid, None)
    scene.get("_travel", {}).pop(token["id"], None)
    scene["tokens"].remove(token)
    if token.get("sight", 0) > 0 or "tactical" in scene:
        scene["revision"] = scene.get("revision", 0) + 1


def _map_apply(room, seat, scene, action, data, emit, *, creating=False):
    units = _units(room)
    if action == "fog":
        _require_manager(seat)
        x, y = _number(data.get("x")), _number(data.get("y"))
        w, h = _number(data.get("w"), 1, 1000 - x), _number(data.get("h"), 1, 1000 - y)
        mode = _enum(data.get("mode"), ("reveal", "cover"))
        if mode == "reveal":
            _cap(scene["reveals"])
            covers = _subtract(scene.get("covers", []), x, y, w, h)
            scene["reveals"].append({"x": x, "y": y, "w": w, "h": h})
            scene["covers"] = covers
        else:
            covers = scene.get("covers", [])
            _cap(covers)
            result = _subtract(scene["reveals"], x, y, w, h)
            next_covers = [*covers, {"x": x, "y": y, "w": w, "h": h}]
            _guard_proxy_fog(room, seat, scene, {"reveals": result, "covers": next_covers})
            scene["reveals"] = result
            scene["covers"] = next_covers
        _remember_all(room, scene)
        scene["revision"] = scene.get("revision", 0) + 1
    elif action == "fog_reset":
        _require_manager(seat)
        target_seat = data.get("seat")
        if target_seat is not None:
            if not isinstance(target_seat, str) or target_seat not in room.get("seats", {}):
                raise ValueError("席位不存在")
            updates = {"explored": {k: v for k, v in scene.get("explored", {}).items() if k != target_seat}}
        else:
            updates = {"explored": {}}
            if not data.get("exploredOnly"):
                updates.update(reveals=[], covers=[])
        if "_memory" in scene:
            updates["_memory"] = {k: v for k, v in scene["_memory"].items() if target_seat and k != target_seat}
        _guard_proxy_fog(room, seat, scene, updates)
        scene.update(updates)
        scene["revision"] = scene.get("revision", 0) + 1
        audience = (
            None
            if scene.get("visibility") == "all"
            else list(
                dict.fromkeys(
                    [s["id"] for s in room.get("seats", {}).values() if _manager(s)]
                    or [_seat_id(seat)]
                )
            )
        )
        emit("场景迷雾已重置", audience=audience)
    elif action == "token":
        _require_manager(seat)
        token = _item(scene["tokens"], data["id"]) if data.get("id") else None
        if token and not _token_visible(token, seat, units):
            raise PermissionError("棋子不可见")
        values = {
            "name": _text(
                data.get("name", token.get("name") if token else ""), 80, True
            ),
            "x": _number(data.get("x", token.get("x") if token else 500)),
            "y": _number(data.get("y", token.get("y") if token else 500)),
            "sight": _number(data.get("sight", token.get("sight") if token else 0)),
            "hp": _number(
                data.get("hp", token.get("hp") if token else 0), -100000, 100000
            ),
            "max_hp": _number(
                data.get("max_hp", token.get("max_hp") if token else 0), 0, 100000
            ),
            "status": _text(
                data.get("status", token.get("status") if token else ""), 100
            ),
            "visibility": (
                _visibility(room, data["visibility"])
                if "visibility" in data
                else _existing_visibility(
                    room, token.get("visibility") if token else "all"
                )
            ),
        }
        if "seat" in data:
            owner = data["seat"]
            if owner is not None and (not isinstance(owner, str) or owner not in room.get("seats", {})):
                raise ValueError("席位不存在")
        else:
            owner = token.get("seat") if token else None
            if owner is not None and owner not in room.get("seats", {}):
                owner = None
        values["seat"] = owner
        initiative = data.get("initiative", token.get("initiative") if token else None)
        if initiative is not None and (
            not isinstance(initiative, str) or initiative not in units or not _unit_visible(units[initiative], seat)
        ):
            raise ValueError("先攻单位无效")
        values["initiative"] = initiative
        # A private unit cannot reveal its identity or position through a player's fog.
        if (
            owner
            and initiative
            and not _unit_visible(units[initiative], room["seats"][owner])
        ):
            raise ValueError("先攻单位必须对其控制席位可见")
        if owner and not _visible(values, room["seats"][owner]):
            raise ValueError("棋子必须对其控制席位可见")
        if "tactical" in scene:
            tactical.place(scene, data, token, values, _state(room).get("artwork"))
            protected = {} if creating else _protected_pieces(room, seat, scene, units)
            if protected:
                if token and token["id"] in protected:
                    if any(token.get(k) != values[k] for k in ("seat", "initiative", "visibility")):
                        raise PermissionError("主持裁定不能改变当前或临时响应棋子的控制或可见性")
                else:
                    # Extra loose pieces can displace the only eligible fallback actor.
                    current = units.get(room["game"].get("current"))
                    actor = _turn_token(scene, current)
                    if actor in protected:
                        candidate = {**(token or {"id": None}), **values}
                        pieces = [t for t in scene["tokens"] if t is not token] + [candidate]
                        if _turn_token({**scene, "tokens": pieces}, current) != actor:
                            raise PermissionError("主持裁定不能替换当前玩家棋子")
        if token:
            sight_changed = any(
                token.get(k) != values.get(k)
                for k in ("x", "y", "sight", "seat", "visibility", "initiative")
            ) and (token.get("sight", 0) > 0 or values.get("sight", 0) > 0)
            if token.get("initiative") != initiative:
                _detach(scene, token, units)
            if "tactical" in scene and any(
                token.get(k) != values[k] for k in ("seat", "initiative", "visibility", "at", "size")
            ):
                scene.get("_motions", {}).pop(token["id"], None)
                scene["proposals"] = [p for p in scene["proposals"] if p["token"] != token["id"]]
            next_token = {**token, **values}
            explored_changed = _explore(room, scene, next_token, units)
            token.update(values)
            if sight_changed or explored_changed:
                scene["revision"] = scene.get("revision", 0) + 1
        else:
            _cap(scene["tokens"])
            token = {"id": _id(), **values}
            explored_changed = _explore(room, scene, token, units)
            scene["tokens"].append(token)
            if explored_changed or token.get("sight", 0) > 0:
                scene["revision"] = scene.get("revision", 0) + 1
    elif action == "move":
        token = _item(scene["tokens"], data.get("id"))
        battle = "tactical" in scene
        teleport = "teleportTo" in data
        if teleport:
            tactical.fields(data, {"scene", "id", "from", "teleportTo", "appearance", "source"}, "传送")
            # Appearance never grants a movement ability. The reason is private
            # to the requester and the GMs and disappears with the proposal.
            appearance = _enum(data.get("appearance", "blink"), ("blink", "mist", "shadow", "star"))
            source = _text(data.get("source", ""), 80)
            if not battle or "from" not in data:
                raise ValueError("传送需要当前战棋地图和起点")
        pending = not _manager(seat) and (
            room.get("settings", {}).get("map_move_approval", False)
            or (teleport and not scene.get("freeTeleport"))
        )
        if not _token_visible(token, seat, units) or (
            not battle and not _manager(seat) and (seat.get("role") != "pl" or not _own(token, seat))
        ):
            raise PermissionError("不能移动该棋子")
        if battle:
            steps = None
            origin = tactical.parse(data["from"]) if "from" in data else None
            if teleport:
                dest = tactical.parse(data["teleportTo"])
            elif "route" in data:
                if origin is None or any(k in data for k in ("to", "x", "y", "path")):
                    raise ValueError("指定 route 时必须提供 from，并省略 to、x、y 和 path")
                route = data["route"]
                if not isinstance(route, list) or not 1 <= len(route) <= 100:
                    raise ValueError("路线应包含 1 至 100 步")
                steps = [tactical.parse(cell) for cell in route]
                dest = steps[-1]
            elif "to" in data:
                if any(key in data for key in ("x", "y", "path")):
                    raise ValueError("使用 to 指定格号时请省略 x、y 和 path")
                dest = tactical.parse(data["to"])
            else:
                # The scene panel sends continuous coordinates. Recompute every step.
                dest = tactical.point(scene, {k: _number(data.get(k)) for k in ("x", "y")})
            path, cost = _battle_path(
                room, seat, scene, token, units, dest, steps=steps, origin=origin,
                teleport=teleport, committing=not pending,
            )
        else:
            x, y = _number(data.get("x")), _number(data.get("y"))
            path = _path(data.get("path", [{"x": x, "y": y}]))
            if path[-1] != {"x": x, "y": y}:
                raise ValueError("路径终点不一致")
        if pending:
            _cap(scene["proposals"])
            scene["proposals"].append(
                {
                    "id": _id(),
                    "seat": _seat_id(seat),
                    "token": token["id"],
                    "path": path,
                    "origin": {"x": token["x"], "y": token["y"]},
                    **({"_turn": _turn_stamp(room, scene, token) + ([seat.get("owner")] if teleport else []),
                        "cost": cost, "to": tactical.label(dest)} if battle else {}),
                    **({"travel": "teleport", "appearance": appearance, "source": source} if teleport else {}),
                }
            )
            managers = [
                s["id"] for s in room.get("seats", {}).values() if _manager(s)
            ]
            recipients = list(dict.fromkeys([_seat_id(seat), *managers]))
            emit("收到传送申请" if teleport else "收到移动申请", audience=recipients)
            import scheduler

            scheduler.queue_approval(room, seat, {
                "kind": "move", "id": scene["proposals"][-1]["id"], "scene": scene["id"]
            })
        else:
            _commit_move(room, scene, token, path, units, emit, cost=cost if battle else 0,
                         appearance=appearance if teleport else None)
        if battle:
            return {"ok": True, "to": tactical.label(dest), "cost": cost, "pending": pending}
    elif action == "approve":
        if data.get("decision") == "withdraw":
            own = [p for p in scene["proposals"] if p["seat"] == _seat_id(seat)]
            proposal = _item(own, data.get("id"))
            scene["proposals"].remove(proposal)
            emit("移动申请已撤回", audience=[_seat_id(seat)])
            return {"ok": True}
        _require_manager(seat)
        proposal = _item(scene["proposals"], data.get("id"))
        # A client that only understands ordinary walks cannot approve a blink.
        teleport = proposal.get("travel") == "teleport"
        decision = _enum(data.get("decision"), ("accept_teleport" if teleport else "accept", "reject"))
        if decision != "reject":
            token = _item(scene["tokens"], proposal["token"])
            if not _token_visible(token, seat, units):
                raise PermissionError("棋子不可见")
            # A stale request must not be applied to a different owner.
            requester = room.get("seats", {}).get(proposal["seat"])
            if (
                not requester
                or requester.get("role") != "pl"
                or not _visible(scene, requester)
                or ("tactical" not in scene and token.get("seat") != proposal["seat"])
                or not _token_visible(token, requester, units)
                or (
                    "origin" in proposal
                    and proposal["origin"] != {"x": token["x"], "y": token["y"]}
                )
            ):
                raise ValueError("移动申请已失效")
            dest = proposal["path"][-1]
            if "tactical" in scene:
                stamp = _turn_stamp(room, scene, token) + ([requester.get("owner")] if teleport else [])
                if proposal.get("_turn") != stamp:
                    raise ValueError("回合或棋子已变化，移动申请已失效")
                pos = tactical.point(scene, dest)
                steps = [tactical.point(scene, point) for point in proposal["path"]]
                path, cost = _battle_path(room, requester, scene, token, units, pos,
                                          steps=steps, teleport=teleport)
                if path != proposal["path"] or cost != proposal["cost"]:
                    raise ValueError("路径已变化，移动申请已失效")
            _commit_move(room, scene, token, proposal["path"], units, emit,
                         cost=proposal.get("cost", 0), appearance=proposal.get("appearance") if teleport else None)
        scene["proposals"].remove(proposal)
        emit("移动申请已处理", audience=[proposal["seat"]])
    elif action == "draw":
        _require_manager(seat)
        path = _path(data.get("path"), 2)
        strokes = scene.setdefault("strokes", [])
        _cap(strokes)
        strokes.append(path)
        scene["revision"] = scene.get("revision", 0) + 1
    elif action == "undo_draw":
        _require_manager(seat)
        if scene.get("strokes"):
            scene["strokes"].pop()
            scene["revision"] = scene.get("revision", 0) + 1
    elif action in ("mark", "ping"):
        if not _manager(seat) and seat.get("role") != "pl":
            raise PermissionError("不能标记地图")
        _cap(scene["marks"])
        vis = (
            _visibility(room, data.get("visibility", "all"))
            if _manager(seat)
            else "all"
        )
        mark = {
            "id": _id(),
            "x": _number(data.get("x")),
            "y": _number(data.get("y")),
            "text": _text(data.get("text", ""), 200),
            "kind": "ping"
            if action == "ping"
            else _enum(data.get("kind", "mark"), ("mark", "terrain", "secret")),
            "visibility": vis,
            "author": _seat_id(seat),
        }
        if mark["kind"] == "secret" and not _manager(seat):
            raise PermissionError("不能创建秘密标记")
        scene["marks"].append(mark)
    elif action == "remove":
        collection = _enum(data.get("collection"), ("tokens", "marks"))
        item = _item(scene[collection], data.get("id"))
        if not _manager(seat) and not (
            collection == "marks" and item.get("author") == _seat_id(seat)
        ):
            raise PermissionError("不能删除该对象")
        if collection == "tokens":
            if not _token_visible(item, seat, units):
                raise PermissionError("棋子不可见")
            if item["id"] in _protected_pieces(room, seat, scene, units):
                raise PermissionError("主持裁定不能移除当前玩家棋子")
            _detach(scene, item, units)
            remove_token(scene, item)
        else:
            scene[collection].remove(item)
    else:
        raise ValueError("未知地图命令")


def _board_apply(room, seat, scene, action, data, emit):
    manager = _manager(seat)
    if action == "node":
        node = _item(scene["nodes"], data["id"]) if data.get("id") else None
        if node and not _visible(node, seat):
            raise PermissionError("卡片不可见")
        if not manager and (
            seat.get("role") != "pl"
            or (
                node
                and (node.get("author") != _seat_id(seat) or node["kind"] != "note")
            )
        ):
            raise PermissionError("只能编辑自己的便利贴")
        kind = _enum(
            data.get("kind", node["kind"] if node else "note"),
            ("location", "person", "clue", "group", "note"),
        )
        if not manager and kind != "note":
            raise PermissionError("玩家只能添加便利贴")
        link = data.get("link", node.get("link") if node else None)
        if not manager and "link" in data and link is not None:
            raise PermissionError("关联场景由主持人设置")
        if link is not None and "link" in data:
            linked = _scene(room, link)
            if linked is scene or not _visible(linked, seat):
                raise ValueError("关联场景无效")
        values = {
            "kind": kind,
            "title": _text(data.get("title", node["title"] if node else ""), 100, True),
            "text": _text(data.get("text", node["text"] if node else ""), 2000),
            "x": _number(
                data.get("x", node["x"] if node else 500), -BOARD_LIMIT, BOARD_LIMIT
            ),
            "y": _number(
                data.get("y", node["y"] if node else 500), -BOARD_LIMIT, BOARD_LIMIT
            ),
            "link": link,
        }
        values["visibility"] = (
            (
                _visibility(room, data["visibility"])
                if "visibility" in data
                else _existing_visibility(room, node["visibility"] if node else "all")
            )
            if manager
            else (
                _existing_visibility(room, node["visibility"])
                if node
                else [_seat_id(seat)]
            )
        )
        if node:
            node.update(values)
        else:
            _cap(scene["nodes"])
            scene["nodes"].append({"id": _id(), "author": _seat_id(seat), **values})
    elif action == "edge":
        edge = _item(scene["edges"], data["id"]) if data.get("id") else None
        if edge and not _visible(edge, seat):
            raise PermissionError("连线不可见")
        if not manager and (
            seat.get("role") != "pl"
            or (edge and (edge.get("author") != _seat_id(seat) or not edge["proposed"]))
        ):
            raise PermissionError("只能编辑自己的待确认连线")
        a = _item(scene["nodes"], data.get("from", edge["from"] if edge else None))
        b = _item(scene["nodes"], data.get("to", edge["to"] if edge else None))
        if a is b or not _visible(a, seat) or not _visible(b, seat):
            raise ValueError("连线端点无效")
        values = {
            "from": a["id"],
            "to": b["id"],
            "text": _text(data.get("text", edge["text"] if edge else ""), 200),
            "visibility": (
                _visibility(room, data["visibility"])
                if "visibility" in data
                else _existing_visibility(room, edge["visibility"] if edge else "all")
            )
            if manager
            else [_seat_id(seat)],
            "proposed": not manager,
        }
        if edge:
            edge.update(values)
        else:
            _cap(scene["edges"])
            scene["edges"].append({"id": _id(), "author": _seat_id(seat), **values})
    elif action == "remove":
        collection = _enum(data.get("collection"), ("nodes", "edges"))
        item = _item(scene[collection], data.get("id"))
        if not _visible(item, seat) or (
            not manager
            and (
                seat.get("role") != "pl"
                or item.get("author") != _seat_id(seat)
                or (collection == "nodes" and item["kind"] != "note")
                or (collection == "edges" and not item["proposed"])
            )
        ):
            raise PermissionError("不能删除该对象")
        scene[collection].remove(item)
        if collection == "nodes":
            scene["edges"] = [
                e for e in scene["edges"] if item["id"] not in (e["from"], e["to"])
            ]
    else:
        raise ValueError("未知白板命令")


def project(room, seat, *, visible_rolls=(), include_motion=True):
    state = _state(room)
    game = room.get("game", {})
    units = _units(room)
    output = {"active": state["active"], "items": []}
    incoming = _incoming_links(state["items"]) if _manager(seat) else None
    visible_ids = {s["id"] for s in state["items"] if _visible(s, seat)}
    if output["active"] not in visible_ids:
        output["active"] = None
    for scene in state["items"]:
        if scene["id"] not in visible_ids:
            continue
        base = {
            k: copy.deepcopy(scene[k]) for k in ("id", "name", "kind", "visibility")
        }
        base["link"] = scene.get("link") if scene.get("link") in visible_ids else None
        if scene["kind"] == "map":
            base.update(
                {
                    k: copy.deepcopy(scene[k])
                    for k in ("grid", "grid_size", "scale", "unit", "fog")
                }
            )
            base["has_image"] = bool(scene["image"])
            if _manager(seat):
                base["can_undo_draw"] = bool(scene.get("strokes"))
            base["revision"] = scene.get("revision", 0)
            base["reveals"] = copy.deepcopy(scene["reveals"])
            eligible = [t for t in scene["tokens"] if _token_visible(t, seat, units)]
            visible = _cell_visibility(scene, seat, eligible)

            def seen(item):
                if _dynamic(scene):
                    return visible(tactical.point(scene, item))
                return _revealed(scene, seat, item["x"], item["y"], eligible)

            tokens = [t for t in eligible if _own(t, seat) or seen(t)]
            base["tokens"] = copy.deepcopy(tokens)
            if "tactical" in scene:
                if scene.get("freeTeleport"):
                    base["freeTeleport"] = True
                base["tactical"] = tactical.project(scene, visible)
                if _manager(seat) and seat.get("kind") == "human":
                    # The legacy #/+ representation hides the terrain beneath
                    # a closed door or window. Carry it only to the map editor.
                    board = scene["tactical"]
                    underlay = {
                        tactical.label((x, y)): symbol
                        for y, row in enumerate(board["rows"])
                        for x, symbol in enumerate(row)
                        if symbol != base["tactical"]["rows"][y][x]
                    }
                    if underlay:
                        base["editTiles"] = underlay
                        for symbol in set(underlay.values()) & board["legend"].keys():
                            base["tactical"]["legend"][symbol] = dict(board["legend"][symbol])
                if _dynamic(scene) and scene["fog"] and not _manager(seat):
                    memory = scene.get("_memory", {}).get(_seat_id(seat), {})

                    def recalled(x, y):
                        p = tactical.center(scene, (x, y))
                        if any(r["x"] <= p["x"] <= r["x"] + r["w"] and
                               r["y"] <= p["y"] <= r["y"] + r["h"] for r in scene.get("covers", ())):
                            return "?"
                        return memory.get(tactical.label((x, y)), "?")

                    base["tactical"]["memory"] = [
                        "".join(recalled(x, y) if s == "?" else "?" for x, s in enumerate(row))
                        for y, row in enumerate(base["tactical"]["rows"])
                    ]
                if _manager(seat):
                    base["deleteRevision"] = deletion_revision(room, scene, incoming)
                if (not _manager(seat) and scene.get("fog", True)
                        and base["tactical"]["theme"].startswith("room:")):
                    # Only the seat-specific background route may expose those pixels.
                    base["tactical"]["theme"] = "masked"
                base["effects"] = []
                if scene.get("effects") and output["active"] == scene["id"]:
                    base["effects"] = tactical.visible_effects(scene, tokens, visible, visible_rolls)
            base["marks"] = [
                copy.deepcopy(m)
                for m in scene["marks"]
                if (m["kind"] != "secret" or _manager(seat))
                and _visible(m, seat)
                and seen(m)
            ]
            eligible_ids = {t["id"] for t in (tokens if _dynamic(scene) else eligible)}
            base["proposals"] = [
                copy.deepcopy({k: v for k, v in p.items() if k != "_turn"})
                for p in scene["proposals"]
                if p["token"] in eligible_ids
                and (_manager(seat) or p["seat"] == _seat_id(seat))
                and (not _dynamic(scene) or all(seen(step) for step in p["path"]))
            ]
            current = game.get("current") if game.get("mode") == "combat" else None
            unit = units.get(current)
            matched = None
            if "tactical" in scene:
                acting_id = _turn_token(scene, unit) if unit and _unit_visible(unit, seat) else None
                matched = next((t for t in tokens if t["id"] == acting_id), None)
                for projected in base["tokens"]:
                    if projected.get("stride"):
                        projected["remaining"] = max(0, projected["stride"] - _spent(room, scene, projected))
                    projected["canAct"] = _acting(room, seat, scene, projected, units)
                    record = scene.get("_motions", {}).get(projected["id"])
                    if (include_motion and record and seat.get("kind") == "human"
                            and seat["id"] in record["audience"]
                            and record["audience"][seat["id"]] == seat.get("owner")
                            and record["motion"]["route"][-1] == projected["at"]
                            and _visible_motion(record["motion"], projected["size"], visible)):
                        projected["motion"] = copy.deepcopy(record["motion"])
            elif unit and _unit_visible(unit, seat):
                matched = next(
                    (
                        t
                        for t in tokens
                        if t.get("initiative") == current or t["id"] == current
                    ),
                    None,
                )
                if not matched and unit.get("seat"):
                    matched = next(
                        (
                            t
                            for t in tokens
                            if not t.get("initiative") and t.get("seat") == unit["seat"]
                        ),
                        None,
                    )
            base["current"] = matched["id"] if matched else None
            own = next((t for t in tokens if _own(t, seat)), None)
            if own:
                base["origin"] = {k: own[k] for k in ("id", "x", "y")}
                base["relative"] = [
                    {
                        "id": t["id"],
                        "dx": round(t["x"] - own["x"], 2),
                        "dy": round(t["y"] - own["y"], 2),
                        "distance": round(
                            math.hypot(t["x"] - own["x"], t["y"] - own["y"])
                            / scene["grid_size"]
                            * scene["scale"],
                            2,
                        ),
                    }
                    for t in tokens
                    if t is not own
                ]
        else:
            nodes = [copy.deepcopy(n) for n in scene["nodes"] if _visible(n, seat)]
            for node in nodes:
                if node.get("link") not in visible_ids:
                    node["link"] = None
            ids = {n["id"] for n in nodes}
            base["nodes"] = nodes
            base["edges"] = [
                copy.deepcopy(e)
                for e in scene["edges"]
                if _visible(e, seat) and e["from"] in ids and e["to"] in ids
            ]
        output["items"].append(base)
    return output


def image_etag(room, seat, scene_id):
    """Compute a deterministic strong ETag for a seat's map view without decoding the image."""
    scene = _scene(room, scene_id)
    if scene["kind"] != "map" or not _visible(scene, seat):
        raise PermissionError("地图不可见")
    image_ref = scene.get("image") or None
    if isinstance(image_ref, str) and not image_ref.startswith("map:"):
        try:
            pixels = base64.b64decode(image_ref, validate=True)
            image_ref = "map:" + hashlib.sha256(pixels).hexdigest()
        except (ValueError, binascii.Error):
            image_ref = "inline:" + hashlib.sha256(image_ref.encode("utf-8")).hexdigest()[:16]
    is_manager = _manager(seat)
    payload = {
        "scene": scene["id"],
        "revision": scene.get("revision", 0),
        "image": image_ref,
        "fog": bool(scene.get("fog", True)),
        "strokes": scene.get("strokes", []),
        "manager": is_manager,
    }
    if not is_manager:
        units = _units(room)
        owned = [
            (t["id"], t["x"], t["y"], t.get("sight", 0))
            for t in scene.get("tokens", [])
            if _own(t, seat) and _token_visible(t, seat, units)
        ]
        payload.update(
            {
                "seat": _seat_id(seat),
                "kind": seat.get("kind"),
                "reveals": scene.get("reveals", []),
                "covers": scene.get("covers", []),
                "explored": scene.get("explored", {}).get(_seat_id(seat), []),
                "owned": owned,
            }
        )
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f'"{digest[:32]}"'


def image(room, seat, scene_id):
    """Return a seat-specific PNG with the unrevealed pixels actually blacked out."""
    if Image is None:
        raise ValueError("服务端缺少 Pillow")
    scene = _scene(room, scene_id)
    if scene["kind"] != "map" or not _visible(scene, seat):
        raise PermissionError("地图不可见")
    units = _units(room)
    owned = [
        t for t in scene["tokens"] if _own(t, seat) and _token_visible(t, seat, units)
    ]
    if scene.get("image"):
        with Image.open(io.BytesIO(base64.b64decode(scene["image"]))) as source:
            source.load()
            im = source.convert("RGB")
    else:
        im = Image.new("RGB", (1000, 1000), "#eee9dc")
    im.thumbnail((1200, 1200))
    w, h = im.size
    draw = ImageDraw.Draw(im)
    if "tactical" in scene:
        tactical.paint(draw, scene, _cell_visibility(scene, seat, owned))
    for stroke in scene.get("strokes", []):
        draw.line(
            [(p["x"] / 1000 * w, p["y"] / 1000 * h) for p in stroke],
            fill="#bd4940",
            width=max(1, round(min(w, h) / 300)),
            joint="curve",
        )
    if not _manager(seat) and scene.get("fog", True):
        mask = Image.new("L", (w, h), 0)
        draw = ImageDraw.Draw(mask)
        if _dynamic(scene):
            visible = _cell_visibility(scene, seat, owned)
            step = scene["grid_size"]
            for y, row in enumerate(scene["tactical"]["rows"]):
                for x in range(len(row)):
                    if visible((x, y)):
                        draw.rectangle((round(x*step), round(y*step),
                                        round((x+1)*step)-1, round((y+1)*step)-1), fill=255)
        for r in [] if _dynamic(scene) else scene["reveals"]:
            draw.rectangle(
                (
                    int(r["x"] / 1000 * w),
                    int(r["y"] / 1000 * h),
                    int((r["x"] + r["w"]) / 1000 * w),
                    int((r["y"] + r["h"]) / 1000 * h),
                ),
                fill=255,
            )
        for c in [] if _dynamic(scene) else scene.get("explored", {}).get(_seat_id(seat), []):
            x, y, r = c["x"], c["y"], c["r"]
            draw.ellipse(
                (
                    int((x - r) / 1000 * w),
                    int((y - r) / 1000 * h),
                    int((x + r) / 1000 * w),
                    int((y + r) / 1000 * h),
                ),
                fill=255,
            )
        for t in [] if _dynamic(scene) else owned:
            if t.get("sight", 0):
                x, y, r = t["x"], t["y"], t["sight"]
                draw.ellipse(
                    (
                        int((x - r) / 1000 * w),
                        int((y - r) / 1000 * h),
                        int((x + r) / 1000 * w),
                        int((y + r) / 1000 * h),
                    ),
                    fill=255,
                )
        for r in scene.get("covers", []):
            draw.rectangle(
                (
                    int(r["x"] / 1000 * w),
                    int(r["y"] / 1000 * h),
                    int((r["x"] + r["w"]) / 1000 * w),
                    int((r["y"] + r["h"]) / 1000 * h),
                ),
                fill=0,
            )
        im = Image.composite(im, Image.new("RGB", (w, h), "#12151c"), mask)
    left, top = 0, 0
    if seat.get("kind") == "ai" and not _manager(seat) and owned:
        own = owned[0]
        radius = max(120, own.get("sight", 0))
        left, top = (
            max(0, int((own["x"] - radius) / 1000 * w)),
            max(0, int((own["y"] - radius) / 1000 * h)),
        )
        right = min(w, max(left + 1, math.ceil((own["x"] + radius) / 1000 * w)))
        bottom = min(h, max(top + 1, math.ceil((own["y"] + radius) / 1000 * h)))
        im = im.crop((left, top, right, bottom))
    # Place labels after cropping so both axes remain usable in the local image.
    draw = ImageDraw.Draw(im)
    if im.width >= 48 and im.height >= 32:
        style = dict(fill="white", stroke_width=1, stroke_fill="black")
        draw.text(
            (2, 2), f"({round(left / w * 1000)},{round(top / h * 1000)})", **style
        )
        for n in range(100, 1000, 100):
            x, y = int(n / 1000 * w) - left, int(n / 1000 * h) - top
            if 50 <= x <= im.width - 24:
                draw.text((x, 2), str(n), **style)
            if 15 <= y <= im.height - 12:
                draw.text((2, y), str(n), **style)
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()
