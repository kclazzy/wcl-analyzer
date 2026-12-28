"""Оценка исполнения по эталону. Входные данные не включают DPS и рейтинги WCL."""
from .config import site_of_url

MIN_ALIVE = 30
MIN_SHARE = 0.6


def _identity(log):
    return site_of_url(log.url), log.encounter_id, log.difficulty, log.cls, log.spec


def _targets(result):
    mm, ref = result.mm, result.ref
    groups = {"rotation": [], "offensive": []}
    cooldowns = {row["id"]: row for row in result.tables["cooldowns"]}
    for sid, stats in ref.agg["abilities"].items():
        spell = ref.spells[sid]
        if stats["share"] < MIN_SHARE or spell.category not in groups:
            continue
        if spell.category == "rotation":
            target = (stats["cpm_active"]["median"] or 0) * mm["active_min"]
            actual = mm["casts"].get(sid, 0)
        elif sid in cooldowns:
            target = cooldowns[sid]["expected"]
            actual = cooldowns[sid]["used"]
        else:
            continue
        if target >= 1:
            groups[spell.category].append((spell.name, actual, target))
    return groups["rotation"], groups["offensive"]


def _part(label, weight, targets):
    # Избыток кастов одного заклинания не компенсирует нехватку другого.
    expected = sum(target for _, _, target in targets)
    credited = sum(min(actual, target) for _, actual, target in targets)
    return {"label": label, "weight": weight, "points": round(weight * credited / expected),
            "items": [{"name": name, "actual": round(actual, 2), "target": round(target, 2)}
                      for name, actual, target in targets]}


def rotation_score(result):
    me, ref, mm = result.me, result.ref, result.mm
    if not me.spec or not me.casts or mm["alive"] < MIN_ALIVE or not ref.logs:
        return None
    if any(_identity(top) != _identity(me) for top in ref.logs):
        return None
    core, cds = _targets(result)
    idle = ref.agg["gcd"]["idle_share"]["median"]
    if not core or idle is None or idle >= 1:
        return None
    activity = [("Время без простоя, %", max(0, 1 - mm["gcd"]["idle_share"]) * 100, (1 - idle) * 100)]
    parts = [_part("Активность", 30 if cds else 40, activity),
             _part("Основные способности", 45 if cds else 60, core)]
    if cds:
        parts.append(_part("Атакующие кулдауны", 25, cds))
    return {"total": sum(p["points"] for p in parts), "parts": parts, "n": ref.n}
