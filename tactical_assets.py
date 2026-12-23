"""Private campaign artwork. Only metadata lives in the cold scene section.

Image bytes use map_assets, with a disjoint key space from content-addressed
ordinary maps. A reference has meaning only in its own room and category.
"""

import hashlib
import io
import re
import threading
import unicodedata

from PIL import Image, ImageDraw, ImageOps

import admin
import game
import media
import room as rooms
import scenes
import tactical
from storage import load_room, save, uid


MAX_BYTES = 4 * 1024 * 1024
MAX_ROOM_BYTES = 48 * 1024 * 1024
MAX_ITEMS = 32
MAX_PLAYER_ITEMS = 12
# Pillow work should neither block the SQLite writer nor saturate all HTTP workers.
_PROCESSING = threading.BoundedSemaphore(2)


def _room(app, con, session, rid, *, write=False):
    user = app.user(con, session)
    state = load_room(con, rid)
    seat = app.seat(con, state, user)
    rooms.allow(rooms.human(seat) and state.get("kind", "campaign") == "campaign")
    if write:
        admin.require_room_open(con, rid)
        rooms.allow(not state.get("archived") and seat["role"] in ("pl", "assistant", "kp"),
                    "仅未封存战役的玩家和主持可以管理战棋素材")
    return state, seat


def _assets(state):
    return state.get("scenes", {}).get("artwork", {})


def _manages(seat, item):
    return scenes._manager(seat) or (seat["role"] != "observer" and item["seat"] == seat["id"])


def _describe(item, seat):
    result = {k: item[k] for k in ("id", "kind", "name")}
    if rooms.human(seat):
        result["own"] = item["seat"] == seat["id"]
    return result


def catalog(state, seat):
    return [_describe(item, seat) for item in _assets(state).values() if _manages(seat, item)]


def _can_bind(seat, card):
    return rooms.human(seat) and seat["role"] != "observer" and (
        game.can_manage_cards(seat) or (not card["npc"] and game._own(seat, card))
    )


def bind_portrait(state, seat, data):
    rules = state.get("game", {})
    card = rules.get("cards", {}).get(str(data.get("card")))
    rooms.allow(card and _can_bind(seat, card), "无权设置该角色的战棋立绘")
    ref = data.get("art")
    if ref == "":
        rules.get("portraits", {}).pop(card["id"], None)
    else:
        item = _assets(state).get(ref) if isinstance(ref, str) else None
        if not item or item["kind"] != "token" or not _manages(seat, item):
            raise ValueError("请选择本团可管理的棋子素材")
        rules.setdefault("portraits", {})[card["id"]] = ref
    return {"ok": True}


def project_portraits(state, seat, maps, rules=None):
    """Only already visible pieces may grant read access beyond the card editors."""
    g = state.get("game", {})
    refs = g.get("portraits")
    if not refs or not rooms.human(seat):
        return
    if rules:
        for card in rules["cards"]:
            if card["id"] in refs and _can_bind(seat, card):
                card["portrait"] = refs[card["id"]]
    units = scenes._units(state)
    cards = g["cards"]
    for scene in maps["items"]:
        if "tactical" not in scene:
            continue
        for token in scene["tokens"]:
            unit = units.get(token.get("initiative"), {})
            cid = unit.get("card") or unit.get("id")
            card = cards.get(cid)
            owner = unit.get("seat") or token.get("seat")
            if not card and not unit.get("card") and owner:
                card = game.seat_card(g, owner)
                if card and card["npc"]:
                    continue
            if not card or card["id"] not in refs:
                continue
            if game._hidden_card(g, card) and not game.can_manage_cards(seat):
                continue
            token["portrait"] = refs[card["id"]]


def _label(name):
    name = unicodedata.normalize("NFC", name.strip()) if isinstance(name, str) else ""
    if not re.fullmatch(r"[\w .·（）()、，\-]{1,24}", name) or not any(c.isalnum() for c in name):
        raise ValueError("请使用 1 至 24 字的素材名，可用文字、数字、空格和常用标点")
    return name


def _check_room_capacity(items, seat, size):
    if len(items) >= MAX_ITEMS or sum(x["size"] for x in items) + size > MAX_ROOM_BYTES:
        raise ValueError("本团战棋素材最多 32 件、总计 48 MB，请先移除闲置素材")
    if not scenes._manager(seat) and sum(x["seat"] == seat["id"] for x in items) >= MAX_PLAYER_ITEMS:
        raise ValueError("每位玩家在本团最多上传 12 件战棋素材")


def upload(app, session, rid, kind, name, raw):
    if kind not in tactical.BUILTINS:
        raise ValueError("素材类别应为背景、棋子或地形")
    name = _label(name)
    with app.db.transaction() as con:
        state, seat = _room(app, con, session, rid, write=True)
        original = seat["id"]
    if not _PROCESSING.acquire(blocking=False):
        raise ValueError("正在处理其他图片，请稍后重试")
    try:
        image = media.validate_image(raw, max_bytes=MAX_BYTES, static_only=True,
                                     max_dim=1920 if kind == "background" else 768)
    finally:
        _PROCESSING.release()
    with app.db.transaction(True) as con:
        state, seat = _room(app, con, session, rid, write=True)
        rooms.allow(seat["id"] == original)
        catalog_items = scenes._state(state).setdefault("artwork", {})
        for item in catalog_items.values():
            if (item["seat"] == original and item["kind"] == kind and item["name"] == name
                    and item["digest"] == image["sha256"]):
                return _describe(item, seat)
        _check_room_capacity(catalog_items.values(), seat, image["size"])
        ref = "room:" + uid()
        item = dict(id=ref, name=name, kind=kind, seat=original, size=image["size"],
                    mime=image["mime"], digest=image["sha256"])
        con.execute("INSERT INTO map_assets(room,key,body) VALUES(?,?,?)", (rid, ref, image["body"]))
        catalog_items[ref] = item
        save(con, state)
        return _describe(item, seat)


def _used(scene, ref):
    board = scene.get("tactical")
    return bool(board and (
        board["theme"] == ref
        or any(entry.get("art") == ref and any(symbol in row for row in board["rows"])
               for symbol, entry in board["legend"].items())
        or any(piece.get("art") == ref for piece in scene["tokens"])
    ))


def delete(app, session, rid, ref):
    with app.db.transaction(True) as con:
        state, seat = _room(app, con, session, rid, write=True)
        assets = _assets(state)
        item = assets.get(ref)
        if not item or not _manages(seat, item):
            raise LookupError("素材不可用")
        if ref in state.get("game", {}).get("portraits", {}).values():
            raise ValueError("素材仍用作角色立绘，请先在角色卡中更换或恢复默认")
        if any(_used(scene, ref) for scene in state["scenes"]["items"]):
            raise ValueError("素材仍在地图中使用，请先替换或移除引用")
        # A map can keep unused legend entries for future changes. Deleting a
        # graphic should remove only its unused bindings, not any other symbol.
        for scene in state["scenes"]["items"]:
            board = scene.get("tactical")
            if board:
                board["legend"] = {key: entry for key, entry in board["legend"].items()
                                   if entry.get("art") != ref}
        con.execute("DELETE FROM map_assets WHERE room=? AND key=?", (rid, ref))
        del assets[ref]
        save(con, state)
        return {"ok": True}


def _body(con, rid, ref):
    row = con.execute("SELECT body FROM map_assets WHERE room=? AND key=?", (rid, ref)).fetchone()
    if row is None:
        raise LookupError("素材不可用")
    return row["body"]


def _visible_art(state, seat, ref):
    g = state.get("game", {})
    if any(value == ref and cid in g["cards"] and _can_bind(seat, g["cards"][cid])
           for cid, value in g.get("portraits", {}).items()):
        return True
    maps = scenes.project(state, seat)
    project_portraits(state, seat, maps)
    return any(_used(scene, ref) or any(t.get("portrait") == ref for t in scene.get("tokens", ()))
               for scene in maps["items"])


def read(app, session, rid, ref):
    with app.db.transaction() as con:
        state, seat = _room(app, con, session, rid)
        item = _assets(state).get(ref)
        # A projected token/legend authorizes only that exact graphic. A fogged
        # background projects as "masked", never as the original reference.
        if not item or not (_manages(seat, item) or _visible_art(state, seat, ref)):
            raise LookupError("素材不可用")
        return _body(con, rid, ref), item["mime"]


def _masked_background(raw, board):
    """The diamond geometry matches gridFor() and the plane's exact CSS bounds."""
    rows = board["rows"]
    total = len(rows) + len(rows[0])
    width, height = total * 64 + 52, total * 32 + 196
    scale = min(1, 1664 / width)
    size = round(width * scale), round(height * scale)
    with Image.open(io.BytesIO(raw)) as src:
        rgb = Image.new("RGB", src.size, "#0d171e")
        rgba = src.convert("RGBA")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
        # Mask aligned art at source resolution before any resampling, so a
        # filter cannot mix undisclosed pixels into a neighbouring visible cell.
        if board.get("aligned"):
            size = rgb.size
            image = rgb
        else:
            image = ImageOps.fit(rgb, size, method=Image.Resampling.LANCZOS)
    aligned = board.get("aligned", False)
    mask = Image.new("L", size, 255 if aligned else 0)
    draw = ImageDraw.Draw(mask)
    for y, row in enumerate(rows):
        for x, symbol in enumerate(row):
            hidden_cell = symbol == "?" or tactical.kind(board, (x, y)) == "void"
            if aligned:
                # A pixel shared with any hidden cell stays masked. Inclusive
                # integer bounds also work when cells are smaller than a pixel.
                if hidden_cell:
                    w, h = size
                    draw.rectangle((x*w // len(row), y*h // len(rows),
                                    ((x+1)*w-1) // len(row), ((y+1)*h-1) // len(rows)), fill=0)
                continue
            if hidden_cell:
                continue
            cx, cy = (len(rows) + x - y) * 64 + 26, (x + y) * 32 + 148
            draw.polygon([(round((cx + dx) * scale), round((cy + dy) * scale))
                          for dx, dy in ((0, -32), (64, 0), (0, 32), (-64, 0))], fill=255)
    hidden = Image.new("RGB", size, "#0d171e")
    hidden.paste(image, mask=mask)
    out = io.BytesIO()
    hidden.save(out, "PNG", compress_level=2)
    return out.getvalue(), "image/png"


def background(app, session, rid, scene_id):
    with app.db.transaction() as con:
        state, seat = _room(app, con, session, rid)
        scene = scenes._scene(state, scene_id)
        if not scenes._visible(scene, seat):
            raise LookupError("背景不可用")
        ref = scene.get("tactical", {}).get("theme")
        item = _assets(state).get(ref)
        if not item or item["kind"] != "background":
            raise LookupError("背景不可用")
        raw = _body(con, rid, ref)
        if scenes._manager(seat) or not scene["fog"]:
            return raw, item["mime"]
        units = scenes._units(state)
        eligible = [t for t in scene["tokens"] if scenes._token_visible(t, seat, units)]
        visible = scenes._cell_visibility(scene, seat, eligible)
        board = tactical.project(scene, visible)
    with _PROCESSING:
        return _masked_background(raw, board)


def headers(rid, body):
    result = media.image_headers(hashlib.sha256(rid.encode() + body).hexdigest())
    result.update({"Cache-Control": "private, no-store", "Cross-Origin-Resource-Policy": "same-origin"})
    return result
