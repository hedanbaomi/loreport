"""Declarative tactical maps. Coordinates are zero-based internally, A1 on the wire."""

from functools import lru_cache
import heapq
import json
from pathlib import Path
import re

KINDS = {".": "floor", "#": "wall", "+": "cover", "~": "difficult", "!": "hazard", "-": "void"}
SOLID = {"wall", "cover", "void"}
_MEDIA = Path(__file__).resolve().parent / "web/v3/media"
CATALOG = json.loads((_MEDIA / "tactical-art.json").read_text("utf-8"))
THEMES = tuple(CATALOG["background"])
ART = tuple(CATALOG["token"])
PROPS = tuple(CATALOG["terrain"])
BUILTINS = {"background": THEMES, "token": ART, "terrain": PROPS}
_MONSTERS = json.loads((_MEDIA / "monsters.json").read_text("utf-8"))["monsters"]
MONSTER_IDS = frozenset(row["id"] for row in _MONSTERS)
_MONSTER_NAMES = {
    name.casefold(): row["id"]
    for row in _MONSTERS for name in (row["name"], row["en"], *row["aliases"])
}


def default_art(name):
    """Use an exact catalog alias, optionally followed by a troop number or letter."""
    label = name.casefold().strip()
    if label in _MONSTER_NAMES:
        return _MONSTER_NAMES[label]
    plain = re.sub(r"[\s#·_-]*[（(]?(?:[0-9]{1,3}|[a-z甲乙丙丁戊己庚辛壬癸])[)）]?$", "", label)
    return _MONSTER_NAMES.get(plain.strip(), "pin")


MAX_SIDE = 36
COLUMNS = tuple("ABCDEFGHIJKLMNOPQRSTUVWXYZ") + tuple("A" + s for s in "ABCDEFGHIJ")
COLUMN_INDEX = {name: x for x, name in enumerate(COLUMNS)}
MAX_TOKENS = 64
MAX_LEGEND = 8
MAP_FIELDS = {
    "version", "name", "visibility", "activate", "fog", "scale", "unit", "theme",
    "rows", "legend", "tokens", "diagonal", "environment", "aligned",
}
TOKEN_FIELDS = {
    "name", "at", "size", "art", "side", "initiative", "seat", "visibility",
    "sight", "hp", "max_hp", "status", "stride",
}


def fields(value, allowed, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} 应为对象")
    if extra := value.keys() - allowed:
        raise ValueError(f"{label} 含未知字段 {next(iter(extra))!s:.60}")


def artwork(value, category, assets):
    """Only the current room's catalog can authorize an uploaded reference."""
    if isinstance(value, str):
        if value in BUILTINS[category] or (category == "token" and value in MONSTER_IDS):
            return value
        if re.fullmatch(r"room:[0-9a-f]{24}", value) and (assets or {}).get(value, {}).get("kind") == category:
            return value
    raise ValueError("请选用内置或本团同类型的战棋素材")


def terrain(entry, assets):
    fields(entry, {"name", "kind", "art"}, "地形")
    name = entry.get("name")
    if (not isinstance(name, str) or not name.strip() or len(name) > 32
            or entry.get("kind") not in KINDS.values()):
        raise ValueError("地形需要 1 至 32 字的 name 和有效 kind")
    if "art" in entry:
        artwork(entry["art"], "terrain", assets)
    return dict(entry)


def build(data, assets=None):
    fields(data, MAP_FIELDS, "战棋地图")
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("战棋地图需要 version: 1")
    for key in ("activate", "fog", "diagonal", "aligned"):
        if key in data and not isinstance(data[key], bool):
            raise ValueError(f"{key} 应为布尔值")
    theme = artwork(data.get("theme", "harbor"), "background", assets)
    legend = data.get("legend", {})
    if not isinstance(legend, dict) or len(legend) > MAX_LEGEND:
        raise ValueError(f"legend 最多自定义 {MAX_LEGEND} 种地形")
    for symbol, entry in legend.items():
        if not isinstance(symbol, str) or not re.fullmatch("[A-Z]", symbol):
            raise ValueError("自定义地形请用 A 到 Z 单个字母")
        terrain(entry, assets)
    rows = data.get("rows")
    if not isinstance(rows, list) or not 2 <= len(rows) <= MAX_SIDE:
        raise ValueError(f"rows 应有 2 至 {MAX_SIDE} 行")
    for y, row in enumerate(rows):
        if not isinstance(row, str) or not 2 <= len(row) <= MAX_SIDE or len(row) != len(rows[0]):
            raise ValueError(f"第 {y + 1} 行宽度无效，请使用等宽的 2 至 {MAX_SIDE} 列")
        for x, symbol in enumerate(row):
            if symbol not in KINDS and symbol not in legend:
                raise ValueError(f"{label((x, y))} 有未定义的地形符号")
    tokens = data.get("tokens", [])
    if not isinstance(tokens, list) or len(tokens) > MAX_TOKENS:
        raise ValueError(f"战棋地图最多放置 {MAX_TOKENS} 枚棋子")
    for index, item in enumerate(tokens):
        fields(item, TOKEN_FIELDS, f"棋子 {index + 1}")
        if "at" not in item:
            raise ValueError(f"棋子 {index + 1} 缺少 at 格号")
    board = {
        "version": 1, "theme": theme, "rows": rows.copy(),
        "diagonal": data.get("diagonal", True),
        "legend": {key: dict(value) for key, value in legend.items()},
    }
    if data.get("aligned"):
        if not theme.startswith("room:"):
            raise ValueError("校准底图需要本团背景素材")
        board["aligned"] = True
    if "environment" in data:
        board["environment"] = environment(board, data["environment"])
    return board


def label(point):
    x, y = point
    if not (0 <= x < MAX_SIDE and 0 <= y < MAX_SIDE):
        raise ValueError("格号越界")
    return f"{COLUMNS[x]}{y + 1}"


def parse(name):
    match = isinstance(name, str) and re.fullmatch(r"([A-Za-z]{1,2})([1-9][0-9]?)", name)
    if match:
        x, y = COLUMN_INDEX.get(match[1].upper()), int(match[2]) - 1
        if x is not None and y < MAX_SIDE:
            return x, y
    raise ValueError("格号无效，请使用 A1 这样的坐标")


def point(scene, item):
    step = scene["grid_size"]
    # Match Math.floor(value / step) for nonnegative legacy coordinates.
    # Python float // rounds 1000 // (1000 / 36) down to 35.
    return int(item["x"] / step), int(item["y"] / step)


def center(scene, pos):
    x, y = pos
    step = scene["grid_size"]
    return {"x": (x + 0.5) * step, "y": (y + 0.5) * step}


def base_kind(board, pos):
    x, y = pos
    rows = board["rows"]
    if not (0 <= y < len(rows) and 0 <= x < len(rows[0])):
        return "void"
    symbol = rows[y][x]
    if symbol == "?":
        return "void"
    return KINDS.get(symbol) or board["legend"][symbol]["kind"]


def environment(board, spec):
    """Normalize overlays once, before publishing any part of a map edit."""
    fields(spec, {"doors", "windows", "lights", "vision", "dark"}, "动态场景")
    result = {}
    for key in ("vision", "dark"):
        flag = spec.get(key, False)
        if type(flag) is not bool:
            raise ValueError(f"{key} 应为布尔值")
        result[key] = flag
    barriers, lamps = set(), set()
    for key, limit in (("doors", 64), ("windows", 128), ("lights", 32)):
        entries = spec.get(key, [])
        if not isinstance(entries, list) or len(entries) > limit:
            raise ValueError(f"{key} 应为至多 {limit} 个元素的数组")
        result[key] = []
        for obj in entries:
            light = key == "lights"
            if key != "windows":
                fields(obj, {"at", "on", "radius"} if light else {"at", "open"}, key)
            pos = parse(obj if key == "windows" else obj.get("at"))
            at = label(pos)
            taken = lamps if light else barriers
            if at in taken or base_kind(board, pos) in SOLID:
                raise ValueError(f"{at} 的门窗或光源重复、越界或被地形阻挡")
            taken.add(at)
            if key == "windows":
                result[key].append(at)
                continue
            flag = "on" if light else "open"
            value = obj.get(flag, light)
            if type(value) is not bool:
                raise ValueError(f"{flag} 应为布尔值")
            item = {"at": at, flag: value}
            if light:
                radius = obj.get("radius", 3)
                if type(radius) is not int or not 1 <= radius <= MAX_SIDE:
                    raise ValueError(f"光源半径应为 1 至 {MAX_SIDE} 格的整数")
                item["radius"] = radius
            result[key].append(item)
    if lamps & barriers:
        raise ValueError("请把灯放在门窗旁的空格")
    return result


def kind(board, pos):
    tile = base_kind(board, pos)
    if tile not in SOLID and (env := board.get("environment")):
        at = label(pos)
        if at in env["windows"]:
            return "cover"
        if any(not d["open"] and d["at"] == at for d in env["doors"]):
            return "wall"
    return tile


def change_environment(scene, board, spec):
    updated = {**board, "environment": environment(board, spec)}
    if any(kind(updated, cell) in SOLID for cell in _occupied(scene, None)):
        raise ValueError("门窗不能挡住棋子")
    return updated


@lru_cache(maxsize=4096)
def _ray(dx, dy):
    """Supercover grid traversal. Both side cells must be clear at a corner."""
    x = y = 0
    sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
    cells = []
    while (x, y) != (dx, dy):
        cross = (2 * abs(x) + 1) * abs(dy) - (2 * abs(y) + 1) * abs(dx)
        if cross == 0:
            cells.extend(((x + sx, y), (x, y + sy)))
        if cross <= 0:
            x += sx
        if cross >= 0:
            y += sy
        if (x, y) != (dx, dy):
            cells.append((x, y))
    return cells


def _obstacles(board):
    walls = {parse(d["at"]) for d in board["environment"]["doors"] if not d["open"]}
    walls.update((x, y) for y, row in enumerate(board["rows"]) for x in range(len(row))
                 if base_kind(board, (x, y)) in ("wall", "void"))
    return frozenset(walls)


@lru_cache(maxsize=512)
def _field(width, height, walls, origin, radius):
    ox, oy = origin
    return frozenset(
        (x, y) for y in range(height) for x in range(width)
        if (x - ox) ** 2 + (y - oy) ** 2 <= radius ** 2 + 1e-9
        and not any((ox + i, oy + j) in walls for i, j in _ray(x - ox, y - oy))
    )


def illumination(board, walls=None):
    env = board["environment"]
    dims = len(board["rows"][0]), len(board["rows"])
    walls = _obstacles(board) if walls is None else walls
    lit = set()
    for lamp in env["lights"]:
        if lamp["on"]:
            lit.update(_field(*dims, walls, parse(lamp["at"]), lamp["radius"]))
    return lit


def field_of_view(scene, owned):
    board, step = scene["tactical"], scene["grid_size"]
    dims = len(board["rows"][0]), len(board["rows"])
    walls = _obstacles(board)
    dark = board["environment"]["dark"]
    lit = illumination(board, walls) if dark else set()
    visible = set()
    for token in owned:
        origin = point(scene, token)
        sight = token.get("sight", 0) / step
        area = _field(*dims, walls, origin, sight)
        if dark:
            area = area.intersection(lit) | _field(*dims, walls, origin, min(sight, 1.5))
        visible.update(area)
        visible.update(squares(origin, token["size"]))

    def manual(areas):
        for rect in areas:
            for x in range(dims[0]):
                if not rect["x"] <= (x + .5) * step <= rect["x"] + rect["w"]:
                    continue
                for y in range(dims[1]):
                    if rect["y"] <= (y + .5) * step <= rect["y"] + rect["h"]:
                        yield (x, y)

    visible.update(manual(scene.get("reveals", ())))
    visible.difference_update(manual(scene.get("covers", ())))
    return visible


def squares(pos, size):
    x, y = pos
    return {(x + i, y + j) for i in range(size) for j in range(size)}


def _occupied(scene, exclude):
    return {
        cell for other in scene["tokens"] if other is not exclude
        for cell in squares(point(scene, other), other["size"])
    }


def place(scene, data, token, values, assets=None):
    prev = token or {}
    if token is None and len(scene["tokens"]) >= MAX_TOKENS:
        raise ValueError(f"战棋地图最多放置 {MAX_TOKENS} 枚棋子")
    if "at" in data and ("x" in data or "y" in data):
        raise ValueError("请只提供 at 或 x/y 坐标")
    pos = parse(data["at"]) if "at" in data else point(scene, values)
    size = data.get("size", prev.get("size", 1))
    side = data.get("side", prev.get("side", "neutral"))
    default = prev.get("art", "pin")
    if token is None and not values.get("seat") and side != "party" and "art" not in data:
        default = default_art(values.get("name", ""))
    art = artwork(data.get("art", default), "token", assets)
    if type(size) is not int or not 1 <= size <= 4:
        raise ValueError("size 应为 1 至 4 的整数")
    if side not in ("party", "hostile", "neutral"):
        raise ValueError("无效的战棋阵营或立绘")
    cells = squares(pos, size)
    if (any(kind(scene["tactical"], cell) in SOLID for cell in cells)
            or cells & _occupied(scene, token)):
        raise ValueError(f"{label(pos)} 无法放下 {size}×{size} 棋子，请检查边界、障碍和占格")
    if values["initiative"] and any(
        t is not token and t["initiative"] == values["initiative"] for t in scene["tokens"]
    ):
        raise ValueError("同一先攻单位在一张战棋地图上只能绑定一次")
    stride = data.get("stride", prev.get("stride"))
    if stride is not None and (type(stride) is not int or not 1 <= stride <= 100):
        raise ValueError("stride 应为 1 至 100 格的整数")
    if stride is not None or "stride" in prev:
        values["stride"] = stride
    values.update(center(scene, pos), at=label(pos), size=size, side=side, art=art)


def change_tiles(scene, tiles):
    board = scene["tactical"]
    rows = [list(row) for row in board["rows"]]
    if not isinstance(tiles, dict) or not 1 <= len(tiles) <= MAX_SIDE ** 2:
        raise ValueError("tiles 应为格号到地形符号的非空对象")
    occupied = _occupied(scene, None)
    for name, symbol in tiles.items():
        x, y = parse(name)
        if (y >= len(rows) or x >= len(rows[0]) or not isinstance(symbol, str)
                or symbol not in KINDS and symbol not in board["legend"]):
            raise ValueError(f"{name} 越界或地形符号无效")
        rows[y][x] = symbol
    updated = {**board, "rows": ["".join(row) for row in rows]}
    if "environment" in board:
        environment(updated, board["environment"])
    if any(kind(updated, cell) in SOLID for cell in occupied):
        raise ValueError("不能在棋子占格内放置障碍")
    return updated


def set_terrain(scene, spec, assets):
    """Paint one square without altering other cells that share its legend."""
    fields(spec, {"at", "name", "kind", "art"}, "地形替换")
    name = spec.get("at")
    x, y = parse(name)
    board = scene["tactical"]
    rows = board["rows"]
    if y >= len(rows) or x >= len(rows[0]):
        raise ValueError("格号越界")
    entry = terrain({k: v for k, v in spec.items() if k != "at"}, assets)
    legend = dict(board["legend"])
    old = rows[y][x]
    if old in legend and sum(row.count(old) for row in rows) == 1:
        del legend[old]
    symbol = next((k for k, v in legend.items() if v == entry), None)
    if symbol is None:
        if len(legend) >= MAX_LEGEND:
            unused = next((k for k in legend if not any(k in row for row in rows)), None)
            if unused is None:
                raise ValueError(f"每张战棋地图最多自定义 {MAX_LEGEND} 种地形")
            del legend[unused]
        symbol = next(k for k in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if k not in legend)
        legend[symbol] = entry
    return change_tiles({**scene, "tactical": {**board, "legend": legend}}, {name: symbol})


def project(scene, visible):
    board = scene["tactical"]
    rows = [
        "".join(c if visible((x, y)) else "?" for x, c in enumerate(row))
        for y, row in enumerate(board["rows"])
    ]
    projected = {**board, "rows": rows}
    if env := board.get("environment"):
        projected["environment"] = {
            "vision": env["vision"], "dark": env["dark"],
            "doors": [d.copy() for d in env["doors"] if visible(parse(d["at"]))],
            "lights": [lamp.copy() for lamp in env["lights"] if visible(parse(lamp["at"]))],
            "windows": [w for w in env["windows"] if visible(parse(w))],
        }
        # Legacy clients see blocked cells even if they ignore the overlays.
        for item in projected["environment"]["doors"]:
            if not item["open"]:
                x, y = parse(item["at"])
                rows[y] = rows[y][:x] + "#" + rows[y][x+1:]
        for window in projected["environment"]["windows"]:
            x, y = parse(window)
            rows[y] = rows[y][:x] + "+" + rows[y][x+1:]
        lit = illumination(board)
        projected["lit"] = ["".join("1" if (x, y) in lit and s != "?" else "0"
                                    for x, s in enumerate(row)) for y, row in enumerate(rows)]
    seen = set("".join(rows))
    projected["legend"] = {key: dict(value) for key, value in board["legend"].items() if key in seen}
    return projected


def visible_effects(scene, tokens, visible, visible_rolls):
    """Match a visible roll to the original, still visible combatants and impact cell."""
    rolls = {r["id"] for r in visible_rolls}
    by_id = {t["id"]: t for t in tokens}
    result = []
    for cue in scene.get("effects", ()):
        actor = by_id.get(cue["actor"])
        if cue["roll"] not in rolls or not actor or actor["at"] != cue["from"]:
            continue
        pos = parse(cue["to"])
        if not visible(pos):
            continue
        if "target" in cue:
            target = by_id.get(cue["target"])
            if not target or pos not in squares(point(scene, target), target["size"]):
                continue
        result.append(dict(cue))
    return result


def teleport_path(scene, token, dest, visible, blockers, *, committing):
    """Only the landing footprint matters. The GM adjudicates range and resources."""
    origin = point(scene, token)
    size = token["size"]
    cells = squares(dest, size)
    if (origin == dest or any(kind(scene["tactical"], p) in SOLID for p in cells)
            or not all(visible(p) for p in cells | squares(origin, size))
            or cells & blockers or (committing and cells & _occupied(scene, token))):
        raise ValueError("无法传送，请核对起点、可见空地和占格")
    return [center(scene, dest)], 0


def route(scene, token, dest, visible, blockers, *, difficult=frozenset(), steps=None):
    """Check a chosen route or find a deterministic lowest-cost route. Never route around a secret on a player's behalf."""
    board = scene["tactical"]
    origin, size = point(scene, token), token["size"]
    if dest == origin:
        raise ValueError("棋子已在目标格")
    start = squares(origin, size)
    cache = {}

    def cost(pos):
        if pos not in cache:
            cells = squares(pos, size)
            kinds = {kind(board, cell) for cell in cells}
            if kinds & SOLID or cells & blockers or not all(visible(p) for p in cells - start):
                cache[pos] = 0
            else:
                cache[pos] = 2 if "difficult" in kinds or cells & difficult else 1
        return cache[pos]

    directions = [(1, 0), (0, 1), (-1, 0), (0, -1)]
    if board["diagonal"]:
        directions.extend([(1, 1), (-1, 1), (-1, -1), (1, -1)])
    def step_cost(a, b):
        if (b[0] - a[0], b[1] - a[1]) not in directions:
            return 0
        if a[0] != b[0] and a[1] != b[1] and (
            not cost((a[0], b[1])) or not cost((b[0], a[1]))
        ):
            return 0
        return cost(b)

    if steps is not None:
        cells = steps
        total = 0
        for a, b in zip([origin, *cells], cells):
            step = step_cost(a, b)
            if not step:
                raise ValueError("无法到达目标格，请检查可见区域、地形和占格")
            total += step
    else:
        # Equal-cost diagonal zigzags should not displace a direct route.
        distances, parent = {origin: (0, 0)}, {}
        queue = [((0, 0), origin)]
        while queue:
            rank, pos = heapq.heappop(queue)
            if pos == dest:
                break
            if rank != distances[pos]:
                continue
            x, y = pos
            for dx, dy in directions:
                nxt = (x + dx, y + dy)
                step = step_cost(pos, nxt)
                candidate = (rank[0] + step, rank[1] + int(bool(dx and dy)))
                if not step or (nxt in distances and candidate >= distances[nxt]):
                    continue
                parent[nxt] = pos
                distances[nxt] = candidate
                heapq.heappush(queue, (candidate, nxt))
        if dest is None:
            # Preview stops before checking real occupants: only projected
            # blockers may affect the cost grid returned to the caller.
            distances.pop(origin)
            return {pos: rank[0] for pos, rank in distances.items()}
        if dest not in parent:
            raise ValueError("无法到达目标格，请检查可见区域、地形和占格")
        cells = []
        at = dest
        while at != origin:
            cells.append(at)
            at = parent[at]
        cells.reverse()
        total = distances[dest][0]
    # A hidden blocker may invalidate the route. Do not return its location or an alternate route.
    occupied = _occupied(scene, token)
    for a, b in zip([origin, *cells], cells):
        if any(squares(p, size) & occupied for p in (b, (a[0], b[1]), (b[0], a[1]))):
            raise ValueError("无法到达目标格，请检查可见区域、地形和占格")
    if len(cells) > 100:
        raise ValueError("请把超过 100 步的移动分段提交")
    return [center(scene, p) for p in cells], total


def movement_preview(scene, token, zones):
    """Use the same search on an already-filtered scene. Never inspect hidden pieces."""
    rows = scene["tactical"]["rows"]
    difficult = {parse(cell) for zone in zones for cell in zone["cells"]}
    costs = route(scene, token, None, lambda p: rows[p[1]][p[0]] != "?",
                  _occupied(scene, token), difficult=difficult)
    limit = token.get("remaining", 10000)
    # Compact row masks keep a 36x36 preview within the bridge context budget.
    return {"actor": token["id"], "rows": [
        "".join("+" if costs.get((x, y), 10001) <= limit else "." for x in range(len(row)))
        for y, row in enumerate(rows)
    ]}


def paint(draw, scene, visible):
    """Native top-down rendering for the scene panel, downloads and local agent crops."""
    colors = {"floor": "#465958", "wall": "#222931", "cover": "#98714a",
              "difficult": "#306e87", "hazard": "#b24d2f", "void": "#12151c"}
    board, step = scene["tactical"], scene["grid_size"]
    draw.rectangle((0, 0, 999, 999), fill=colors["void"])
    for y, row in enumerate(board["rows"]):
        for x, symbol in enumerate(row):
            if not visible((x, y)):
                continue
            tile = kind(board, (x, y))
            if tile == "void":
                continue
            left, top = round(x * step), round(y * step)
            draw.rectangle(
                (left, top, round((x + 1) * step) - 1, round((y + 1) * step) - 1),
                fill=colors[tile], outline="#87938f",
            )
            if symbol != ".":
                draw.text((left + 6, top + 4), symbol, fill="white")
