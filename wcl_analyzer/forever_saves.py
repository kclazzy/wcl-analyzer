"""Личные сейвы WoW Forever на основе заклинаний Classic.

Ключ — ID каста в Warcraft Logs. Основные заклинания можно предложить по
составу, таланты — когда их применение видно в логе или в киллах топа.
"""

from .damage_schools import school_name
from .game_data import eligible_raid_cooldown


# id: (класс, английское название, русское название, откат, базовая способность)
SAVES = {
    871: ("Warrior", "Shield Wall", "Глухая оборона", 900, True),
    12975: ("Warrior", "Last Stand", "Ни шагу назад", 180, False),
    1020: ("Paladin", "Divine Shield", "Божественный щит", 300, True),
    19263: ("Hunter", "Deterrence", "Сдерживание", 300, False),
    5277: ("Rogue", "Evasion", "Ускользание", 300, True),
    11958: ("Mage", "Ice Block", "Ледяная глыба", 300, False),
    13033: ("Mage", "Ice Barrier", "Ледяная преграда", 30, False),
    22812: ("Druid", "Barkskin", "Дубовая кожа", 60, True),
}

# Спеки, в дереве которых есть талант. Для расовых способностей нужен фактический каст.
TALENT_SPECS = {12975: "protection", 19263: "survival", 11958: "frost", 13033: "frost"}
PHYSICAL_SAVES = frozenset({19263, 5277, 22812})


def can_assign(spell_id: int, player_id: int, event: dict) -> bool:
    targets = event.get("targets")
    if targets is not None and player_id not in targets:
        return False
    return spell_id not in PHYSICAL_SAVES or event.get("school") == 1


# Ранги и альтернативные ID обозначают одну способность.
CAST_ALIASES = {
    642: 1020,
    11426: 13033, 13031: 13033, 13032: 13033,
}
CAST_IDS = frozenset(spell for spell in SAVES.keys() | CAST_ALIASES.keys()
                     if eligible_raid_cooldown(SAVES[CAST_ALIASES.get(spell, spell)][3]))

# Верхняя граница действия ауры. Снятие или расход щита может завершить её раньше.
BUFF_DURATIONS = {871: 12, 12975: 20, 1020: 12, 19263: 10, 5277: 15,
                  11958: 10, 13033: 60, 22812: 15}
BUFF_IDS = frozenset(spell for spell in CAST_IDS if CAST_ALIASES.get(spell, spell) in BUFF_DURATIONS)

RESIST_FLASK = 17629  # аура Flask of Chromatic Resistance
RESIST_FLASK_ITEM = 13513
RESIST_NAME = "Настой всецветного сопротивления"


# ID эффекта в журнале → название предмета в каталоге Wowhead Forever.
POTIONS = {
    17528: "Мощное зелье ярости",
    17530: "Высшее зелье маны",
    17531: "Сильнейшее зелье маны",
    17534: "Сильнейшее лечебное зелье",
    17540: "Сильное зелье каменного щита",
    17543: "Сильное зелье защиты от огня",
    17544: "Сильное зелье защиты от магии льда",
    17545: "Сильное зелье священной защиты",
    17546: "Сильное зелье защиты от сил природы",
    17548: "Сильное зелье защиты от темной магии",
    17549: "Сильное зелье защиты от тайной магии",
    17550: "Зелье очищения",
    11359: "Приводящее в сознание зелье",
    6615: "Зелье свободы действий",
}
ELIXIRS = {
    17535: "Эликсир мудрецов", 17537: "Эликсир грубой силы",
    17538: "Эликсир мангуста", 17539: "Сильный чародейский эликсир",
    11348: "Сильный эликсир защиты", 24382: "Дух Занзы",
    24383: "Скорость Занзы", 24417: "Блеск Занзы",
}


def resist_flask_hint(school: int | None) -> dict:
    """Подсказка по школе из лога. Возможность сопротивления зависит от самой механики."""
    from .wowhead import forever_item_url

    label = school_name(school)
    if label is None:
        return {"school": "Школа неизвестна", "text": "Применимость настоя по логу неизвестна", "url": None}
    if school == 1:
        return {"school": label, "text": "Настой сопротивления не защищает от физического урона", "url": None}
    conditional = school == 2 or school.bit_count() > 1
    text = ("Эффект настоя сопротивления зависит от механики" if conditional else "Настой сопротивления может помочь")
    return {"school": label, "text": text, "url": forever_item_url(RESIST_FLASK_ITEM)}


_FLASK_NAMES = {"chromatic resistance", "flask of chromatic resistance",
                "всецветное сопротивление", "настой всецветного сопротивления"}

# ID ауры, ID предмета, названия ауры (поддержка локализованных CombatantInfo).
_OTHER_FLASKS = {
    17624: (13506, "Настой окаменения", "Petrification", "Flask of Petrification", "Окаменение"),
    17626: (13510, "Настой титанов", "Flask of the Titans", "Склянка Титанов"),
    17627: (13511, "Настой концентрированной мудрости", "Distilled Wisdom", "Flask of Distilled Wisdom", "Очищенная мудрость"),
    17628: (13512, "Настой великой силы", "Supreme Power", "Flask of Supreme Power", "Превосходная мощь"),
}
_OTHER_BY_NAME = {name.casefold(): row for row in _OTHER_FLASKS.values()
                  for name in row[1:]}


def resist_flask(aura: dict, name: str) -> bool:
    aid = aura.get("ability", aura.get("abilityGameID"))
    return str(aid) == str(RESIST_FLASK) or name.strip().casefold() in _FLASK_NAMES


def other_flask(aura: dict, name: str) -> tuple[str, int | None] | None:
    aid = aura.get("ability", aura.get("abilityGameID"))
    if isinstance(aid, str) and aid.isdecimal():
        aid = int(aid)
    row = _OTHER_FLASKS.get(aid) or _OTHER_BY_NAME.get(name.strip().casefold())
    if row:
        return row[1], row[0]
    return None


def save_id(spell_id: int) -> int | None:
    return CAST_ALIASES.get(spell_id, spell_id) if spell_id in CAST_IDS else None
