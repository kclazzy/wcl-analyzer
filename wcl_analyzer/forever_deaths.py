"""Личный журнал событий между началом последнего окна жизни и смертью."""
from collections import defaultdict

from requests import RequestException

from .api import WCLError
from .damage_schools import school_name
from .forever_damage import buff_spans
from .forever_saves import SAVES, POTIONS, RESIST_NAME, can_assign, resist_flask, save_id
from .wowhead import mechanic_url

KINDS = {"damage": "Урон", "heal": "Лечение", "cast": "Действие", "applybuff": "+ Баф",
         "refreshbuff": "Обновление", "removebuff": "− Баф"}


def fetch(client, raw, log):
    fight = raw["fight"]
    players = {p["id"] for role in ("dps", "healers", "tanks") for p in raw["details"].get(role) or []}
    targets = sorted({e.get("targetID") for e in raw["deaths"] if e.get("type") == "death"} & players)
    if not targets:
        return None
    expr = "target.id in (" + ", ".join(map(str, targets)) + ")"
    result = {}
    for kind in ("Healing", "Buffs"):
        try:
            result[kind] = client.events(raw["report"]["code"], int(fight["id"]), fight["startTime"],
                                         fight["endTime"], kind, filter_expression=expr)
        except (WCLError, RequestException) as exc:
            log(f"Разбор смертей без {kind} — {exc}")
            result[kind] = None
    return result


def _name(sid, nm):
    return SAVES[save_id(sid)][2] if save_id(sid) else POTIONS.get(sid) or nm(sid)


def _entry(e, end, nm, actors, schools):
    sid = int(e.get("abilityGameID") or 0)
    return dict(ms=round(e["timestamp"] - end), kind=KINDS[e["type"]], type=e["type"], name=_name(sid, nm),
                url=mechanic_url(sid, "forever"), source=actors.get(e.get("sourceID"), {}).get("name", "—"),
                amount=e.get("amount") or 0, absorbed=e.get("absorbed") or 0,
                school=school_name(schools.get(sid)) if e["type"] == "damage" else None)


def _initial(raw, nm):
    initial = defaultdict(dict)
    for player in raw.get("combatant") or []:
        for aura in player.get("auras") or []:
            value = aura.get("ability", aura.get("abilityGameID"))
            if not str(value).isdecimal():
                continue
            sid = int(value)
            name = aura.get("name") or _name(sid, nm)
            initial[player["sourceID"]][sid] = RESIST_NAME if resist_flask(aura, name) else name
    return initial


def _active(events, end, nm, initial, protected):
    active = dict(initial)
    for e in events:
        if e["timestamp"] >= end:
            break
        sid = e.get("abilityGameID")
        if e["type"] == "removebuff":
            active.pop(sid, None)
        elif sid and e["type"] in ("applybuff", "refreshbuff"):
            active[sid] = _name(sid, nm)
    return sorted({name for sid, name in active.items() if not save_id(sid)} | set(protected))


def _groups(raw, data, hits):
    groups = defaultdict(list)
    for key in ("Healing", "Buffs"):
        for e in data[key] or []:
            if e.get("type") in KINDS:
                groups[e.get("targetID")].append(e)
    for e in raw.get("casts") or []:
        if e.get("type") == "cast":
            groups[e.get("sourceID")].append(e)
    for pid, damage in hits.items():
        groups[pid].extend(damage)
    for events in groups.values():
        events.sort(key=lambda e: e["timestamp"])
    return groups


def timelines(raw, deaths, hits, nm, actors, schools, rel, dur):
    data = raw["death_events"]
    groups = _groups(raw, data, hits)
    initial = _initial(raw, nm)
    personal = raw.get("personal_buffs")
    spans = buff_spans(personal if personal is not None else data["Buffs"], rel, dur)
    previous = {}
    for d in deaths:
        pid = d["id"]
        end = raw["fight"]["startTime"] + round(d["t"] * 1000)
        last = previous.get(pid, -1)
        events = groups[pid]
        life = [e for e in events if last < e["timestamp"] <= end]
        rows = [_entry(e, end, nm, actors, schools) for e in life if e["timestamp"] >= end - 10000]
        damage = [row for row in rows if row["kind"] == KINDS["damage"]]
        heals = sum(row["amount"] for row in rows if row["kind"] == KINDS["heal"])
        protected = [SAVES[sid][2] for sid, start, stop, closed in spans[pid]
                     if raw["fight"]["startTime"] + round(start * 1000) > last and start <= d["t"] <= stop
                     and (d["t"] < stop or not closed)]
        active = None
        if data["Buffs"] is not None:
            active = _active(life, end, nm, initial[pid] if last < 0 else {}, protected)
        d["review"] = dict(events=rows, damage=sum(row["amount"] for row in damage),
                           absorbed=sum(row["absorbed"] for row in damage),
                           healing=heals if data["Healing"] is not None else None,
                           active=active, protected=protected if personal is not None or active is not None else None,
                           school=schools.get(d["ability_id"]))
        previous[pid] = end


def cooldowns(raid):
    extras = raid["extras"]
    for d in raid["deaths"]:
        review = d["review"]
        ready, cooldown = [], []
        for cd in extras.get("roster_cds", []):
            if cd["pid"] != d["id"] or not can_assign(cd["id"], d["id"], review):
                continue
            used = [c["t"] for c in extras["raid_cds"] if c["pid"] == d["id"] and
                    c["id"] == cd["id"] and c["t"] <= d["t"]]
            remaining = max(used) + cd["cd"] - d["t"] if used else 0
            name = SAVES[cd["id"]][2]
            if remaining > 0:
                cooldown.append(f"{name} ({remaining:.1f} с)")
            elif name not in (review["protected"] or []):
                ready.append(name)
        review.update(ready=ready, cooldown=cooldown)
