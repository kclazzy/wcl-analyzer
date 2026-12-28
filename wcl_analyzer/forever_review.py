"""Личная защита от опасных механик WoW Forever."""
from collections import Counter, defaultdict

from .damage_schools import SCHOOLS
from .forever_saves import POTIONS, RESIST_NAME, can_assign

PROTECTION = {17540: 1, 17543: 4, 17544: 16, 17545: 2, 17546: 8, 17548: 32, 17549: 64}


def protection(names, taken, schools):
    damage = Counter()
    for spell, (amount, _) in taken.items():
        damage[schools.get(spell)] += amount
    total = damage.total()
    unknown = sum(amount for school, amount in damage.items() if school not in SCHOOLS)
    effects = [(POTIONS[sid], SCHOOLS[school], damage[school]) for sid, school in PROTECTION.items()]
    effects.append((RESIST_NAME, "Магия без Света", sum(damage[k] for k in (4, 8, 16, 32, 64))))
    lines = []
    for name, label, amount in effects:
        if name not in names:
            continue
        share = f"{amount / total:.0%}" if total else "нет урона"
        if unknown:
            share += f" (смешано или неизвестно {unknown / total:.0%})"
        lines.append(f"{name} · {label} {share}")
    return ", ".join(lines)


def _ready(cd, spike, casts):
    pid, sid = cd["pid"], cd["id"]
    return can_assign(sid, pid, spike) and not any(
        0 < spike["t"] - t < cd["cd"] for t in casts[pid, sid])


def survival(extras):
    """Один шанс на игрока и пик. Подтверждённая аура важнее расчётного отката."""
    roster, casts = defaultdict(list), defaultdict(list)
    for cd in extras.get("roster_cds", []):
        roster[cd["pid"]].append(cd)
    for cast in extras["raid_cds"]:
        casts[cast["pid"], cast["id"]].append(cast["t"])
    scores = {}
    for peak in extras["spikes"]:
        if not peak["coverage_known"]:
            continue
        for pid in peak["targets"]:
            covered = pid in peak["covered_players"]
            if not covered and not any(_ready(cd, peak, casts) for cd in roster[pid]):
                continue
            score = scores.setdefault(str(pid), dict(eligible=0, covered=0, missed=[]))
            score["eligible"] += 1
            if covered:
                score["covered"] += 1
            else:
                score["missed"].append(peak["ability"])
    return scores
