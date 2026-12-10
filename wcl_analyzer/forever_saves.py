"""Личные сейвы WoW Forever на основе заклинаний Classic.

Ключ — ID каста в Warcraft Logs. Основные заклинания можно предложить по
составу, таланты — когда их применение видно в логе или в киллах топа.
"""

# id: (класс, английское название, русское название, откат, базовая способность)
SAVES = {
    871: ("Warrior", "Shield Wall", "Глухая оборона", 900, True),
    12975: ("Warrior", "Last Stand", "Ни шагу назад", 180, False),
    1020: ("Paladin", "Divine Shield", "Божественный щит", 300, True),
    19263: ("Hunter", "Deterrence", "Сдерживание", 300, False),
    5277: ("Rogue", "Evasion", "Ускользание", 300, True),
    19243: ("Priest", "Desperate Prayer", "Молитва отчаяния", 600, False),
    11958: ("Mage", "Ice Block", "Ледяная глыба", 300, False),
    13033: ("Mage", "Ice Barrier", "Ледяная преграда", 30, False),
    22812: ("Druid", "Barkskin", "Дубовая кожа", 60, True),
}

# Спеки, в дереве которых есть талант. Для расовых способностей нужен фактический каст.
TALENT_SPECS = {12975: "protection", 19263: "survival", 11958: "frost", 13033: "frost"}
PHYSICAL_SAVES = frozenset({19263, 5277})


def can_assign(spell_id: int, player_id: int, event: dict) -> bool:
    targets = event.get("targets")
    if targets is not None and player_id not in targets:
        return False
    return spell_id not in PHYSICAL_SAVES or event.get("school") == 1


# Ранги и альтернативные ID обозначают одну способность.
CAST_ALIASES = {
    642: 1020,
    13908: 19243, 19236: 19243, 19238: 19243, 19240: 19243, 19241: 19243, 19242: 19243,
    45438: 11958,
    11426: 13033, 13031: 13033, 13032: 13033,
}
CAST_IDS = frozenset(SAVES.keys() | CAST_ALIASES.keys())

# Верхняя граница действия ауры. Снятие или расход щита может завершить её раньше.
BUFF_DURATIONS = {871: 12, 12975: 20, 1020: 12, 19263: 10, 5277: 15,
                  11958: 10, 13033: 60, 22812: 15}
BUFF_IDS = frozenset(BUFF_DURATIONS.keys() | {i for i, sid in CAST_ALIASES.items() if sid in BUFF_DURATIONS})

RESIST_FLASK = 17629  # аура Flask of Chromatic Resistance
RESIST_FLASK_ITEM = 13513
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
