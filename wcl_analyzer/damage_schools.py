"""Названия школ урона для битовой маски Warcraft Logs."""

SCHOOLS = {1: "Физический", 2: "Свет", 4: "Огонь", 8: "Природа",
           16: "Лёд", 32: "Тьма", 64: "Тайная магия"}
SCHOOL_MASK = sum(SCHOOLS)


def school_name(school: int | None) -> str | None:
    if not school or school & ~SCHOOL_MASK:
        return None
    return " / ".join(name for bit, name in SCHOOLS.items() if school & bit)
