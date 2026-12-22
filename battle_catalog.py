"""Conservative card-text shortcuts. These are declarations, never automatic rules."""

import re
import unicodedata


# Only read action-bearing fields, never biography, inventory prose, notes or
# another player's sheet. A heading resets the section, including unknown ones.
_SPELL = re.compile(r"法术|咒语|戏法|法表|\b(?:spells?|cantrips?)\b", re.I)
_FEATURE = re.compile(
    r"能力|特性|专长|动作|反应|技能|武器|攻击|招式|技艺|战技|features?|abilities|actions?|weapons?",
    re.I,
)
_UNAVAILABLE = re.compile(
    r"长休|短休|换入|未准备|未装配|备选|候选|仪式|法术书|被动|备用|休息|储备|可选|未习得|ritual|unprepared|spellbook|passive|reserve",
    re.I,
)
_READY = re.compile(
    r"戏法|准备|常备|已知|已学|已选|法术列表|可用法术|cantrips?|prepared|known spells",
    re.I,
)
_TITLE = re.compile(r"^(?:【([^】]+)】|\[([^\]]+)\]|#{1,5}\s+(.+)$)")
_LEVEL = re.compile(
    r"^(?:[零一二三四五六七八九0-9]\s*(?:环|级)|戏法|cantrips?|level\s*[0-9])$", re.I
)
_REACTION = re.compile(r"反应|响应动作|\breactions?\b", re.I)
_BONUS = re.compile(r"附赠动作|奖励动作|迅捷动作|bonus action", re.I)
_LIST = re.compile(r"[、，,；;]")
_COUNTED = re.compile(
    r"^(.{1,36}?)(?:[（(][^（）()]{1,46}[）)])?\s*(?:每日|每轮|每回合|每场|每次休息|每次长休|每次短休)?\s*[0-9一二三四五六七八九十]+\s*次"
)
_EXPLICIT = re.compile(
    r"^(?:使用|消耗|以|作为|用)?(?:一个|一次)?(?:反应|动作|附赠动作|奖励动作|bonus action|reaction|action)",
    re.I,
)
_MAX = 80


def _key(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())


def _name(text):
    text = text.strip(" \t*◆◇●·•-。.")
    text = re.sub(r"[（(][^（）()]*[）)]$", "", text).strip(" \t*◆")
    if not 1 <= len(text) <= 60 or len(text.split()) > 7:
        return ""
    if re.search(
        r"[【】<>/{}|｜：:，、。；;！？?!\n\r]|https?|\d+\s*次|请|下列|需要|无法|施放|说明|详见|未准备|不使用|共享|共用",
        text,
        re.I,
    ):
        return ""
    return text if any(c.isalpha() for c in text) else ""


def _slot(text):
    match = re.search(
        r"附赠动作|奖励动作|迅捷动作|响应动作|反应|动作|bonus action|\breactions?\b|\baction\b",
        text,
        re.I,
    )
    if not match:
        return "action"
    if _BONUS.fullmatch(match[0]):
        return "bonus"
    return "reaction" if _REACTION.fullmatch(match[0]) else "action"


def _split(text):
    return [part.strip() for part in re.split(r"[|｜：:]", text, maxsplit=1)]


def _lists(archive):
    """Yield (name, origin, short source, detail, timing) for unambiguous lists."""
    for field, body in archive.items():
        if (
            not isinstance(body, str)
            or not _SPELL.search(field)
            or _UNAVAILABLE.search(field)
        ):
            continue
        section = field
        ready = bool(_READY.search(field)) or field.strip().casefold() in (
            "法术",
            "咒语",
            "spells",
        )
        unavailable = False
        for raw in body.splitlines():
            line = raw.strip(" \t-*•")
            if not line:
                continue
            title = _TITLE.match(line)
            if title:
                section = next(g for g in title.groups() if g)
                if _UNAVAILABLE.search(section):
                    unavailable = True
                elif _READY.search(section) and not _LEVEL.fullmatch(section):
                    unavailable = False
                ready = not unavailable and bool(
                    _READY.search(section) or _LEVEL.fullmatch(section)
                )
                line = line[title.end() :].strip()
            parts = _split(line)
            label, items = (
                (parts[0].strip(), parts[1]) if len(parts) == 2 else ("", line)
            )
            if label and _REACTION.fullmatch(label):
                # This line can qualify a known spell, never prepare a new one.
                continue
            if label and _UNAVAILABLE.search(label):
                unavailable = True
                ready = False
                continue
            if (
                label
                and _READY.search(label)
                and not (_LEVEL.fullmatch(label) and unavailable)
            ):
                unavailable = False
                ready = True
                section = label
            if not ready or not items:
                continue
            # Spell-list labels can be a level or a class name. Stop at the
            # first sentence, so strategy and equipment prose are never actions.
            entries = items.split("。", 1)[0]
            if not label and re.search(
                r"消耗|法术位|例如|注意|策略|攻击加值|专注时|需要|休息|触发|获得|每(?:次|天|轮)",
                entries,
            ):
                continue
            if label and not (
                _LEVEL.fullmatch(label)
                or _READY.search(label)
                or (re.search("戏法|cantrip", section, re.I) and len(label) <= 16)
            ):
                if _name(label) and (
                    re.match(
                        r"^(?:[零一二三四五六七八九0-9]环|射程|动作|反应|附赠动作)",
                        items,
                    )
                ):
                    yield label, "spell", section, items, _slot(items[:18])
                continue
            if (
                not label
                and not _LIST.search(entries)
                and not title
                and not raw.strip().startswith(("-", "•", "*"))
                and (len(entries) > 30 or "。" in line or len(entries.split()) > 5)
            ):
                continue
            for word in _LIST.split(entries):
                detail = "专注" if "◆" in word else ""
                yield (
                    word,
                    "spell",
                    " · ".join(dict.fromkeys(x for x in (section, label) if x)),
                    detail,
                    _slot(word + " " + section),
                )


def _features(archive, core):
    for field, body in archive.items():
        if (
            not isinstance(body, str)
            or not _FEATURE.search(field)
            or field == "战棋动作"
            or _UNAVAILABLE.search(field)
        ):
            continue
        section = field
        for raw in body.splitlines():
            line = raw.strip(" \t-*•")
            title = _TITLE.match(line)
            if title:
                section = next(g for g in title.groups() if g)
                line = line[title.end() :].strip()
                if _EXPLICIT.match(line) and not _UNAVAILABLE.search(section):
                    yield section, "class", field, line, _slot(line[:20])
            if not line or _UNAVAILABLE.search(section):
                continue
            counted = _COUNTED.match(line)
            if counted:
                name = counted[1]
                if re.search(
                    r"休[息整]?结束|休后|休期间|休时|完成[长短]休", line
                ) and not re.search("用动作|用反应|附赠动作", line):
                    continue
                if _name(name) and (
                    name in core or re.search("动作|反应|攻击|豁免|使用|施展", line)
                ):
                    yield name, "class", section, line, _slot(line[:42])
                continue
            parts = _split(line)
            is_weapon = bool(re.search(r"武器|攻击|weapons?", section, re.I))
            explicit = bool(
                re.search(r"反应|动作|招式|战技|actions?|reaction", section, re.I)
            )
            if len(parts) == 2 and (
                is_weapon or explicit or _EXPLICIT.match(parts[1]) or parts[0] in core
            ):
                yield (
                    parts[0],
                    "weapon" if is_weapon else "class",
                    section,
                    parts[1],
                    _slot(parts[1][:18] + " " + section)
                    if _EXPLICIT.match(parts[1])
                    else _slot(section),
                )
            elif explicit and not re.search(r"。.+|需要|不能|触发|获得", line):
                for word in _LIST.split(line):
                    yield word, "class", section, "", _slot(section)
            else:
                for match in re.finditer(
                    r"(?:^|。)([^。，、]{2,22})，(?:最多维持|可使用动作|可用动作)", line
                ):
                    yield (
                        match[1],
                        "class",
                        section,
                        line[match.start(1) :],
                        _slot(section),
                    )


def _timing(archive):
    slots = {}
    for field, body in archive.items():
        if not isinstance(body, str) or not (
            _SPELL.search(field) or _FEATURE.search(field)
        ):
            continue
        for raw in body.splitlines():
            # A reaction list qualifies names that occur in an available
            # section. It cannot by itself make an unprepared spell available.
            parts = _split(raw)
            if len(parts) == 2 and _REACTION.fullmatch(parts[0].strip(" -*•")):
                for word in _LIST.split(parts[1]):
                    if name := _name(word):
                        slots[_key(name)] = "reaction"
            match = re.match(
                r"^(.{1,260}?)(?:争用|共用|共享|都[要需])(?:同一[个次]?|一[个次])?反应",
                raw.strip(),
            )
            if match:
                for word in re.split(r"[、，,]|以及|和|及", match[1]):
                    if name := _name(word):
                        slots[_key(name)] = "reaction"
    return slots


def card_actions(card, known):
    """Unmodeled card options are GM-only rulings. Never invent dice or costs."""
    archive = card.get("archive") or {}
    slots = _timing(archive)
    confirmed = {_key(_name(row["name"]) or row["name"]) for row in known}
    result = {}
    for source in (_lists(archive), _features(archive, card.get("core", {}))):
        for raw, origin, section, detail, slot in source:
            name = _name(raw)
            key = _key(name)
            if not name or key in confirmed:
                continue
            slot = slots.get(key, slot)
            if key in result:
                # A separate timing line can qualify a spell listed earlier.
                # Never turn an explicit reaction into a normal-turn action.
                if slot == "reaction" or (
                    slot == "bonus" and result[key]["slot"] == "action"
                ):
                    result[key]["slot"] = slot
                continue
            if len(result) >= _MAX:
                continue
            result[key] = dict(
                name=name,
                origin=origin,
                kind="special",
                check="manual",
                manual=True,
                slot=slot,
                notes=" · ".join(x for x in (section[:68], detail[:360]) if x),
            )
    return list(result.values())
