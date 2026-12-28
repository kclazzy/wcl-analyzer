"""Пики отдельных механик и подтверждённые личные сейвы WoW Forever."""
from collections import Counter, defaultdict

from .compare import _fmt_t
from .forever_saves import BUFF_DURATIONS, BUFF_IDS, SAVES, can_assign, save_id

MECHANIC_WINDOW = 5.0
RAID_SHARE = 0.4
RAID_DAMAGE_SHARE = 0.35
TARGET_DAMAGE_SHARE = 0.5


def damage_spikes(last_hits, tanks, roster_size, cutoff, schools, nm, deaths):
    by_spell = defaultdict(list)
    for pid, hits in last_hits.items():
        if pid not in tanks:
            for t, spell, amount in hits:
                if spell > 1 and t < cutoff:
                    by_spell[spell].append((t, pid, amount))
    candidates = []
    for spell, events in by_spell.items():
        batches = []
        for hit in sorted(events):
            if not batches or hit[0] - batches[-1][0][0] >= MECHANIC_WINDOW:
                batches.append([])
            batches[-1].append(hit)
        for hits in batches:
            damage = Counter()
            for _, pid, amount in hits:
                damage[pid] += amount
            targets = sorted(damage)
            start, end = hits[0][0], hits[-1][0]
            danger = sum(1 for d in deaths if not d["wipe_tail"] and d["id"] in damage
                         and d["ability"] == nm(spell) and start <= d["t"] <= end + 0.05)
            candidates.append({"t": start, "peak_t": start, "damage": sum(damage.values()), "ability": nm(spell),
                               "ability_id": spell, "school": schools.get(spell), "targets": targets,
                               "deaths": danger, "hits": hits, "target_damage": max(damage.values()),
                               "targeted": len(targets) < RAID_SHARE * roster_size})
    raid_floor = max((s["damage"] for s in candidates if not s["targeted"]), default=0) * RAID_DAMAGE_SHARE
    target_floor = max((s["target_damage"] for s in candidates), default=0) * TARGET_DAMAGE_SHARE
    return sorted((s for s in candidates if s["deaths"]
                   or (s["target_damage"] >= target_floor if s["targeted"] else s["damage"] >= raid_floor)),
                  key=lambda s: s["t"])


def fetch_buffs(client, code, fid, start, end):
    from requests import RequestException

    from .api import WCLError
    ids = ", ".join(str(i) for i in sorted(BUFF_IDS))
    try:
        return client.events(code, fid, start, end, "Buffs", filter_expression=f"ability.id in ({ids})")
    except (WCLError, RequestException, TypeError):
        return None


def buff_spans(events, rel, dur):
    spans = defaultdict(list)
    active = {}
    for ev in sorted(events or [], key=lambda e: e["timestamp"]):
        sid = save_id(int(ev.get("abilityGameID") or 0))
        pid = ev.get("targetID")
        if sid not in BUFF_DURATIONS or pid is None:
            continue
        key = (int(pid), sid)
        t = rel(ev)
        typ = ev.get("type")
        if typ in ("applybuff", "refreshbuff", "removebuff") and key in active:
            start = active.pop(key)
            expires = start + BUFF_DURATIONS[sid]
            spans[key].append((start, min(t, expires), t <= expires))
        if typ in ("applybuff", "refreshbuff"):
            active[key] = t
    for (pid, sid), start in active.items():
        spans[pid, sid].append((start, min(dur, start + BUFF_DURATIONS[sid]), False))
    by_player = defaultdict(list)
    for (pid, sid), intervals in spans.items():
        by_player[pid].extend((sid, start, end, closed) for start, end, closed in intervals)
    return by_player


def active_saves(hits, schools, spans, players, casts_by_save, peak=None):
    """Аура должна перекрывать фактический удар по той же цели."""
    out = {}
    for t, pid, spell in hits:
        event = {"school": schools.get(spell)}
        for sid, start, end, closed in spans.get(pid, []):
            # Щит может исчезнуть в момент поглощения удара, с той же отметкой времени.
            if t < start or t > end or (t == end and not (closed and sid == 13033)) or not can_assign(sid, pid, event):
                continue
            cast = next((c for c in reversed(casts_by_save.get((pid, sid), [])) if 0 <= start - c["t"] <= 2), None)
            if peak and cast and not cast.get("on_peak"):
                cast["on_peak"] = peak
            p = players[pid]
            out[pid, sid] = {"id": sid, "pid": pid, "t": cast["t"] if cast else start,
                             "name": cast["name"] if cast else SAVES[sid][2], "player": p["name"],
                             "role": p["role_ru"], "source": "аура", "scope": "personal"}
    return sorted(out.values(), key=lambda c: c["t"])


def spike_coverage(spikes, schools, spans, players, casts_by_save, known):
    occurrences = Counter()
    for spike in spikes:
        ab = spike["ability_id"]
        occurrences[ab] += 1
        spike.update(time=_fmt_t(spike["t"]), damage=round(spike["damage"]), k=occurrences[ab], coverage_known=known)
        hits = [(t, pid, ab) for t, pid, _ in spike.pop("hits")]
        spike.pop("target_damage")
        covered = active_saves(hits, schools, spans, players, casts_by_save, spike["time"])
        spike["covered_by"] = spike["covered_self"] = [f"{c['name']} ({c['player']})" for c in covered]
        # active_saves уже убрал повторы ударов для каждой пары (игрок, сейв).
        spike["covered_players"] = sorted({c["pid"] for c in covered})
        spike["covered_ids"] = sorted(c["id"] for c in covered)


def _bubble_evidence(event, pid):
    if event.get("targetID") == pid:
        if str(event.get("missType") or event.get("hitType")).upper() == "IMMUNE":
            return 0, "Иммунитет"
        if event["type"] == "damage":
            return 1, "Удар по игроку"
        return 2, "Каст в игрока"
    return (3, "Каст босса") if event["type"] == "cast" else (4, "Удар по рейду")


def bubble_mechanics(raw, casts, spans, deaths, rel, nm):
    """Связь по времени не доказывает, что игрок намеревался закрыть именно этот удар."""
    from .logs import boss_actor_ids

    bubbles = [c for c in casts if c["id"] == 1020]
    if not bubbles:
        return
    bosses = set(boss_actor_ids(raw["report"], raw["fight"]))
    events = [(rel(e), e) for stream in ("taken", "boss_casts") for e in raw.get(stream, [])
              if e.get("sourceID") in bosses and e.get("type") in ("cast", "damage", "miss")
              and int(e.get("abilityGameID") or 0) > 1]
    for cast in bubbles:
        pid, start = cast["pid"], cast["t"]
        end = next((b for sid, a, b, _ in spans.get(pid, []) if sid == 1020 and 0 <= a - start <= 2),
                   start + BUFF_DURATIONS[1020])
        end = min([end] + [d["t"] for d in deaths if d["id"] == pid and d["t"] >= start])
        matches = [(_bubble_evidence(e, pid), t, int(e["abilityGameID"])) for t, e in events if start < t < end]
        cast["next_mechanic"] = None
        if matches:
            (_, evidence), t, sid = min(matches)
            cast["next_mechanic"] = dict(ability=nm(sid), id=sid, time=_fmt_t(t),
                                          delay=round(t - start, 3), evidence=evidence)


def incident_rows(last_hits, schools, spans, players, casts, known):
    """Компактная запись для фильтра на телефоне. None означает отсутствие выгрузки аур."""
    for pid, hits in last_hits.items():
        for t, sid, damage in hits:
            names = None
            if known:
                saves = active_saves([(t, pid, sid)], schools, spans, players, casts)
                names = [s["name"] for s in saves]
            yield [round(t, 3), pid, sid, round(damage), names]
