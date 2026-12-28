"""Анализ всего рейда в одном бою: игроки, механики, смерти, пуллы.

Данные берутся запросами по всему бою (без фильтра по игроку), поэтому разбор рейда
стоит около 10 запросов к API плюс по одному запросу смертей на каждый пулл.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from statistics import median

from . import stats as _st

from .collect import _pick_fight
from .compare import _fmt_t, _n
from .config import DIFFICULTY_NAMES, SITE_URL
from .damage_schools import school_name

from .logs import boss_actor_ids, merge_intervals, parse_report_url
from .forever_saves import ELIXIRS, POTIONS, RESIST_FLASK, RESIST_NAME, other_flask, resist_flask
from .metrics import HEALTHSTONE_RE, LUST_IDS, LUST_RE, POTION_RE

FLASK_RE = re.compile(r"flask|phial|фиал|настой|флакон|alchemical chaos", re.I)
FOOD_RE = re.compile(r"well fed|сытост|сытн|hearty|пищ|food|feast|пир", re.I)
RUNE_RE = re.compile(r"augment|руна усиления|кристаллиз", re.I)
CD_MERGE_S = 15             # такты канала и повторные события одного кулдауна в пределах 15 с — одно нажатие
TREND_MIN_PULLS = 4          # тренд смертей «в последних пуллах» — от 4 пуллов
SPIKE_GAP_S = 8              # пики урона ближе 8 с считаются одним
HEAL_CD_LEAD = (8.0, 3.0)    # кулдаун лекаря засчитан, если нажат за 8 с до пика … 3 с после
ADDS_LOW = 0.4               # доля кастов по аддам ниже 40% от медианы DPS

# Рейдовые кулдауны (лечение и снижение урона по рейду), актуальные для Midnight/The War Within.
# Рейдовые кулдауны — из единой таблицы игровых данных (wcl_analyzer/data/game_data.json)
from . import game_data as _gd  # noqa: E402

# Не рейдовые кулдауны, которые лекари жмут редко и которые иначе попали бы в «нажатые рейдовые кулдауны»:
# защита на себя, перемещение и контроль, сейвы на одну цель. Названия — английские и русские (логи бывают
# на обоих языках), id — основные заклинания.
NOT_RAID_CD_IDS = {
    108271, 79206, 192077, 192063, 58875, 108287, 51490, 198103,          # шаман
    642, 498, 633, 6940, 1022, 1044, 190784, 204018,                      # паладин
    33206, 47788, 19236, 586, 73325, 32375, 10060, 47585, 8122, 121536,   # жрец
    102342, 22812, 29166, 106898, 77764, 108238, 102793, 1850, 102401,    # друид
    116849, 115203, 122783, 122278, 116844, 109132, 115008, 116841, 119381, 101643, 119996,  # монах
    357170, 363916, 374348, 358267, 370665, 374968,                       # пробудитель
}
NOT_RAID_CD_RE = re.compile(
    r"^(Astral Shift|Spiritwalker's Grace|Wind Rush Totem|Gust of Wind|Spirit Walk|Totemic Projection|Thunderstorm|"
    r"Earth Elemental|Divine Shield|Divine Protection|Lay on Hands|Blessing of (Sacrifice|Protection|Freedom|Spellwarding)|"
    r"Divine Steed|Pain Suppression|Guardian Spirit|Desperate Prayer|Fade|Leap of Faith|Mass Dispel|Power Infusion|"
    r"Dispersion|Psychic Scream|Angelic Feather|Ironbark|Barkskin|Innervate|Stampeding Roar|Renewal|Ursol's Vortex|"
    r"Dash|Wild Charge|Life Cocoon|Fortifying Brew|Diffuse Magic|Dampen Harm|Ring of Peace|Roll|Chi Torpedo|"
    r"Tiger's Lust|Leg Sweep|Transcendence.*|Time Dilation|Obsidian Scales|Renewing Blaze|Hover|Rescue|Time Spiral|"
    r"Астральный сдвиг|Благосклонность духов|Тотем ветряного порыва|Порыв ветра|Поступь духа|Гроза|"
    r"Божественный щит|Божественная защита|Возложение рук|Благословение (жертвенности|защиты|свободы|защиты от заклинаний)|"
    r"Жертвенное благословение|Божественный скакун|Подавление боли|Оберегающий дух|Отчаянная молитва|Уход в тень|"
    r"Духовное рвение|Массовое рассеивание|Придание сил|Слияние с Тьмой|Ментальный крик|Ангельское перо|Железная кора|"
    r"Дубовая кожа|Озарение|Тревожный рев|Тревожный рёв|Обновление|Тайфун|Порыв|Исцеляющий кокон|Укрепляющий отвар|"
    r"Распыление магии|Смягчение удара|Кольцо мира|Кувырок|Торпеда ци|Тигриное рвение|Круговой удар ногой|"
    r"Трансцендентность.*|Растяжение времени|Обсидиановая чешуя|Возрождающееся пламя|Парение|Спасение|Временная спираль)$",
    re.I)


SW_DEATH_IDS = frozenset({32379, 32409, 32996, 48157, 48158, 1309636})
SW_DEATH_NAMES = frozenset({"shadow word: death", "слово тьмы: смерть"})


def _without_shadow_word_death(raw: dict, names: dict) -> dict:
    # Урон отдачи может прийти без корректного sourceID. Причину смерти из Deaths сохраняем.
    excluded = SW_DEATH_IDS | {sid for sid, name in names.items()
                               if name.strip().casefold() in SW_DEATH_NAMES}
    return {**raw, "taken": [event for event in raw.get("taken") or []
                             if int(event.get("abilityGameID") or 0) not in excluded]}

ROLE_RU = {"tank": "Танк", "healer": "Лекарь", "dps": "DPS"}
ROLE_ORDER = {"tank": 0, "healer": 1, "dps": 2}
CAT_TANK, CAT_RAID, CAT_SELECT = "По танкам", "По всему рейду", "Выборочно"

# Пороги — стартовые, вынесены сюда, чтобы их было легко подстроить
ACTIVE_LOW = 0.85            # активное время ниже этого — в «Что проверить»
SELECT_RATIO = 2.0           # урон от выборочных механик ≥ 2× среднего по рейду
RAIDWIDE_RATIO = 1.35        # урон от общей механики ≥ 1,35× медианы рейда
PARSE_LOW = 25               # parse ниже 25% для DPS
WIPE_TAIL_S = 15             # смерти в последние 15 с вайпа помечаются отдельно
MAX_PULL_DEATHS = 40         # смерти — по последним 40 пуллам на боссе (тренд «от чего умирает рейд»)


# ------------------------------------------------------------- загрузка
def fetch_raid_raw(client, url: str, fight=None, log=print, pull_deaths: bool = True) -> dict:
    """Все данные боя для разбора. pull_deaths=False — без смертей других пуллов (топ прогресса: чужой отчёт,
    часто 100+ пуллов, тренд по пуллам не нужен)."""
    code, url_fight, _ = parse_report_url(url)
    report = client.report(code)
    f = _pick_fight(report, fight if fight is not None else url_fight)
    fid, s, e = int(f["id"]), float(f["startTime"]), float(f["endTime"])
    log(f"Бой: {f['name']}, {'килл' if f.get('kill') else 'вайп'}, {_fmt_t((e - s) / 1000)}")
    raw = {"report": report, "fight": f, "site": getattr(client, "site", "www")}
    if f.get("phaseTransitions"):   # названия фаз — уже в отчёте; старый кэш отчёта без них — отдельным запросом
        raw["phase_meta"] = report.get("phases") if "phases" in report else (
            client.report_phases(code) if hasattr(client, "report_phases") else None)
    pulls = sorted([x for x in report["fights"]
                    if x.get("encounterID") == f.get("encounterID") and x.get("difficulty") == f.get("difficulty")],
                   key=lambda x: float(x["startTime"]))
    other = [x for x in pulls if int(x["id"]) != fid][-MAX_PULL_DEATHS:] if pull_deaths else []
    batched = None
    from . import game_data as _gdb
    burst_ids = ", ".join(str(c["id"]) for c in _gdb.dps_cds() if c.get("kind") == "burst")
    tank_buff_ids = ", ".join(sorted({str(c["buff"]) for c in _gdb.tank_cds() if c.get("buff")}))
    if hasattr(client, "events_multi") and not getattr(client, "_no_batch", False):
        from .api import WCLError
        log("Состав, урон, лечение, касты, смерти — одним запросом…")
        # Большой запрос не зависит от таблиц программы (game_data.json) и от числа пуллов: правка таблицы
        # или новый пулл в живом отчёте не заставляют перекачивать бой. Остальное — маленькими запросами
        # смерти, касты босса, таланты и дебаффы на боссе — тем же запросом, что у разбора ротации
        # (logs.fetch_shared): «Разобрать бой» качает их один раз на обе части
        from .logs import fetch_shared
        try:
            shared = fetch_shared(client, report, f)
        except WCLError:
            shared = None
        specs = {"taken": {"data_type": "DamageTaken", "filter_expression": 'type = "damage"'},
                 "casts": {"data_type": "Casts", "filter_expression": 'type = "cast"'},
                 "interrupts": {"data_type": "Interrupts"}, "dispels": {"data_type": "Dispels"}}
        if shared is None:
            specs.update({"deaths": {"data_type": "Deaths"}, "boss_casts": {"data_type": "Casts", "hostility": "Enemies"},
                          "combatant": {"data_type": "CombatantInfo", "end": s + 1000}})
        bosses = boss_actor_ids(report, f)[:2]
        for i, bid in enumerate(bosses):
            if shared is None:
                specs[f"boss_debuffs_{i}"] = {"data_type": "Debuffs", "target_id": bid, "hostility": "Enemies"}
            specs[f"boss_buffs_{i}"] = {"data_type": "Buffs", "target_id": bid, "hostility": "Enemies"}
        small = {}
        if burst_ids:   # бурсты, которые включаются сами (бафф без каста)
            small["burst_buffs"] = {"data_type": "Buffs", "filter_expression": f"ability.id in ({burst_ids})"}
        if tank_buff_ids:   # защитные кулдауны и внешние сейвы на танках
            small["tank_buffs"] = {"data_type": "Buffs", "filter_expression": f"ability.id in ({tank_buff_ids})"}
        try:
            batched = client.events_multi(code, fid, s, e, specs, {"dmg_table": {"data_type": "DamageDone"},
                                                                    "heal_table": {"data_type": "Healing"}},
                                          fields={"details": "playerDetails(fightIDs: $fid)"})
            # лекари: касты с маной (по каждому лекарю — фильтр «source.id in (…)» Warcraft Logs не понимает)
            # и график лечения по времени — тем же маленьким запросом
            det0 = client.unwrap_details(batched.get("details")) if hasattr(client, "unwrap_details") else batched.get("details")
            for p in (det0 or {}).get("healers") or []:
                if p.get("id") is not None:
                    small[f"heal_res_{int(p['id'])}"] = {"data_type": "Casts", "source_id": int(p["id"]),
                                                          "include_resources": True, "filter_expression": 'type = "cast"'}
            small_fields = {"heal_graph": f"graph(fightIDs: $fid, dataType: Healing, startTime: {s}, endTime: {e})"}
            if small:
                try:
                    batched.update(client.events_multi(code, fid, s, e, small, fields=small_fields))
                except WCLError:   # график лечения есть не у всех версий сайта — без него
                    batched.update(client.events_multi(code, fid, s, e, small))
            if other:
                log(f"Смерти в других пуллах ({len(other)})…")
                pspecs = {f"pull_{x['id']}": {"data_type": "Deaths", "fight_id": int(x["id"]),
                                              "start": float(x["startTime"]), "end": float(x["endTime"])} for x in other}
                try:
                    batched.update(client.events_multi(code, fid, s, e, pspecs))
                except WCLError:   # не выключать пакетные запросы для всего разбора из-за одной выборки
                    for k, p in pspecs.items():
                        batched[k] = client.events(code, p["fight_id"], p["start"], p["end"], "Deaths")
        except WCLError:
            client._no_batch = True
            batched = None
        if batched is not None and shared is not None:
            batched.update({k: shared[k] for k in ("deaths", "boss_casts", "combatant")})
            for i in range(len(bosses)):
                batched[f"boss_debuffs_{i}"] = [ev for ev in shared["boss_debuffs"]
                                                if int(ev.get("targetID", -1)) == bosses[i]]
    if batched is not None:
        for k in ("taken", "deaths", "casts", "boss_casts", "interrupts", "dispels", "combatant",
                  "dmg_table", "heal_table"):
            raw[k] = batched[k]
        raw["details"] = client.unwrap_details(batched.get("details")) if hasattr(client, "unwrap_details") \
            else batched.get("details")
        raw["boss_debuffs"] = [ev for i in range(len(bosses)) for ev in batched[f"boss_debuffs_{i}"]]
        raw["boss_buffs"] = [ev for i in range(len(bosses)) for ev in batched.get(f"boss_buffs_{i}") or []]
        raw["burst_buffs"] = batched.get("burst_buffs") or []
        raw["tank_buffs"] = batched.get("tank_buffs") or []
        raw["heal_res"] = {int(k[len("heal_res_"):]): v for k, v in batched.items() if k.startswith("heal_res_")}
        raw["heal_graph"] = batched.get("heal_graph")
    else:
        log("Состав рейда, урон и лечение…")
        raw["details"] = client.player_details(code, fid)
        raw["dmg_table"] = client.raid_table(code, fid, "DamageDone")
        raw["heal_table"] = client.raid_table(code, fid, "Healing")
        log("Полученный урон и смерти…")
        raw["taken"] = client.events(code, fid, s, e, "DamageTaken")
        raw["deaths"] = client.events(code, fid, s, e, "Deaths")
        log("Касты, прерывания, диспелы…")
        raw["casts"] = client.events(code, fid, s, e, "Casts")
        raw["boss_casts"] = client.events(code, fid, s, e, "Casts", hostility="Enemies")
        raw["interrupts"] = client.events(code, fid, s, e, "Interrupts")
        raw["dispels"] = client.events(code, fid, s, e, "Dispels")
        log("Расходники и дебаффы на боссе…")
        try:
            raw["combatant"] = client.events(code, fid, s, s + 1000, "CombatantInfo")
        except Exception:  # noqa: BLE001
            raw["combatant"] = []
        raw["boss_debuffs"], raw["boss_buffs"], raw["burst_buffs"], raw["tank_buffs"] = [], [], [], []
        for bid in boss_actor_ids(report, f)[:2]:
            try:
                raw["boss_debuffs"] += client.events(code, fid, s, e, "Debuffs", target_id=bid, hostility="Enemies")
                raw["boss_buffs"] += client.events(code, fid, s, e, "Buffs", target_id=bid, hostility="Enemies")
            except Exception:  # noqa: BLE001
                pass
        for key, ids in (("burst_buffs", burst_ids), ("tank_buffs", tank_buff_ids)):
            if ids:
                try:
                    raw[key] = client.events(code, fid, s, e, "Buffs", filter_expression=f"ability.id in ({ids})")
                except Exception:  # noqa: BLE001 — баффы необязательны
                    pass
    if raw["site"] == "forever":
        from .forever_damage import fetch_buffs
        raw["personal_buffs"] = fetch_buffs(client, code, fid, s, e)
    try:
        raw["rankings"] = client.report_rankings(code, fid) if f.get("kill") else None
    except Exception as ex:  # noqa: BLE001 — parse не обязателен
        raw["rankings"] = None
        log(f"Парсы игроков недоступны: {ex}")
    log(f"Пуллы на этом боссе: {len(pulls)}…")
    raw["pulls"] = []
    keep = {int(x["id"]) for x in other} | {fid}
    for x in pulls:
        if int(x["id"]) not in keep:   # давние пуллы (больше MAX_PULL_DEATHS) и топ прогресса — смерти не качаются
            raw["pulls"].append({"fight": x, "deaths": None})
            continue
        if int(x["id"]) == fid:
            d = raw["deaths"]
        elif batched is not None:
            d = batched[f"pull_{x['id']}"]
        else:
            d = client.events(code, int(x["id"]), float(x["startTime"]), float(x["endTime"]), "Deaths")
        raw["pulls"].append({"fight": x, "deaths": d})
    return raw


# --------------------------------------------------------------- helpers
def _entries(t) -> list[dict]:
    if not isinstance(t, dict):
        return []
    t = t.get("data", t)
    return t.get("entries") or [] if isinstance(t, dict) else []


def _ilvl(p: dict) -> float | None:
    lo, hi = p.get("minItemLevel"), p.get("maxItemLevel")
    if lo and hi:
        return round((float(lo) + float(hi)) / 2, 1)
    return None


def _rotation(casts, duration, name):
    """События cast самого игрока. Частота за полную длительность боя."""
    counts = Counter(sid for _, sid in casts)
    return {"count": len(casts), "cpm": round(60 * len(casts) / duration, 2),
            "opener": [{"t": round(t, 2), "id": sid} for t, sid in sorted(casts, key=lambda x: x[0])[:12]],
            "spells": [{"id": sid, "name": name(sid), "count": n} for sid, n in counts.most_common()]}


def _occurrences(times: list[float], gap: float = 3.0) -> list[float]:
    occ: list[float] = []
    for t in sorted(times):
        if not occ or t - occ[-1] > gap:
            occ.append(t)
    return occ


def _x(v: float) -> str:
    """1.84 -> «1,8» для текста по-русски."""
    return f"{v:.1f}".replace(".", ",")


def _r(x, nd=1):
    return None if x is None else round(float(x), nd)


# --------------------------------------------------------------- анализ
def fight_phases(f: dict, meta: list | None, dur: float) -> list[dict]:
    """Фазы боя: [{n, id, t, end, name, intermission}] — n — порядковый номер фазы в бою (как в MRT: p2, p3…).
    Нет переходов — пустой список (одна фаза на весь бой)."""
    f0 = float(f["startTime"])
    tr = sorted(((float(p["startTime"]) - f0) / 1000.0, int(p.get("id", 0)))
                for p in f.get("phaseTransitions") or [] if p.get("startTime") is not None)
    if not tr:
        return []
    names = {}
    for enc in meta or []:
        if not enc.get("encounterID") or int(enc["encounterID"]) == int(f.get("encounterID") or 0):
            for ph in enc.get("phases") or []:
                names[int(ph["id"])] = (ph.get("name") or "", bool(ph.get("isIntermission")))
    out = []
    for i, (t, pid) in enumerate(tr):
        name, inter = names.get(pid, ("", False))
        inter = inter or bool(re.search(r"intermission|интерм|переход", name, re.I))
        out.append({"n": i + 1, "id": pid, "t": round(max(0.0, t), 1),
                    "end": round(tr[i + 1][0] if i + 1 < len(tr) else dur, 1),
                    "name": name or (f"Интермиссия" if inter else f"Фаза {pid}"), "intermission": inter})
    return out


def _trinket_check(raw: dict):
    """(игрок, способность) → это применение надетого тринкета? Та же иконка или то же имя, что у предмета
    в слотах 13–14 (как в разборе игрока, logs.mark_trinket_spells)."""
    from .logs import gear_slots
    abil = {int(a["gameID"]): a for a in ((raw.get("report") or {}).get("masterData") or {}).get("abilities") or []}
    trink: dict = {}
    for role in ("dps", "healers", "tanks"):
        for p in (raw.get("details") or {}).get(role) or []:
            ci = p.get("combatantInfo") or {}
            ci = (ci[0] if ci else {}) if isinstance(ci, list) else ci
            if not isinstance(ci, dict):
                continue
            ts = [g for g in gear_slots(ci.get("gear") or []) if g.get("slot") in (12, 13)]
            trink[int(p.get("id", -1))] = ({g["icon"] for g in ts if g.get("icon")},
                                          {g["name"].lower() for g in ts if g.get("name")})
    # Экипировка есть и в событиях CombatantInfo (составу боя без includeCombatantInfo её не отдают)
    for ev in raw.get("combatant") or []:
        ts = [g for g in gear_slots(ev.get("gear") or []) if g.get("slot") in (12, 13)]
        if ts:
            icons, names = trink.setdefault(int(ev.get("sourceID", -1)), (set(), set()))
            icons.update(g["icon"] for g in ts if g.get("icon"))
            names.update(g["name"].lower() for g in ts if g.get("name"))

    def check(pid, ab) -> bool:
        icons, names = trink.get(int(pid), (set(), set()))
        a = abil.get(int(ab)) or {}
        return bool((a.get("icon") and a["icon"] in icons) or (a.get("name") and a["name"].lower() in names))
    return check


def merge_cd_ticks(raid_cds: list[dict]) -> list[dict]:
    """Канальные кулдауны (Спокойствие, Божественный гимн…) пишутся в лог каждым тактом — это одно нажатие:
    тот же кулдаун того же игрока в пределах CD_MERGE_S от первого нажатия не считаем новым."""
    first: dict = {}
    out = []
    for c in sorted(raid_cds, key=lambda c: c["t"]):
        k = (c["pid"], c["name"])
        if k in first and c["t"] - first[k] < CD_MERGE_S:
            continue
        first[k] = c["t"]
        out.append(c)
    return out


def _uniq_cds(cds: list[dict]) -> list[dict]:
    """Кулдауны в окне момента без повторов: один и тот же кулдаун одного игрока (два события, два нажатия
    подряд) — одна запись, по первому нажатию."""
    seen, out = set(), []
    for c in cds:
        k = (c.get("pid"), c.get("name"))
        if k not in seen:
            seen.add(k)
            out.append(c)
    return out


def _cd_kind(c: dict) -> str:
    """raid — рейдовый кулдаун из списка (гимн, тотем, барьер, клич…); heal — кулдаун лекаря на себя или
    найденный по логу (Апофеоз, Древо Жизни, Кокон, Растяжение времени…)."""
    from .game_data import scope
    if c.get("scope") == "personal":
        return "personal"
    return "raid" if c.get("source") == "список" and (c.get("scope") or scope(c["id"])) == "raid" else "heal"


def heaviest_mrt(heaviest: list[dict], phases: list[dict]) -> list[dict]:
    """Заметка MRT по самым тяжёлым моментам: один список по времени (со 2-й фазы — от начала фазы).
    На момент — строка рейдовых кулдаунов (время их первого нажатия) и отдельная строка кулдаунов лекарей
    со своим временем.
    Для разбора топа — готовая расстановка лучших гильдий."""
    from .raid_top import mrt_line
    # Окна соседних моментов перекрываются (8 с до момента + 5 + 3 после): одно нажатие — только в одну
    # строку, к ближайшему моменту, иначе MRT напомнит про один и тот же кулдаун дважды
    owner: dict = {}
    for hi_, h in enumerate(heaviest or []):
        for p in h.get("cd_list") or []:
            k = (p["player"], p.get("id") or p["cd"], p["t"])
            d = abs(h["t"] - p["t"])
            if k not in owner or d < owner[k][0]:
                owner[k] = (d, hi_)
    out = []
    for hi_, h in enumerate(heaviest or []):
        mine = [p for p in h.get("cd_list") or [] if owner[(p["player"], p.get("id") or p["cd"], p["t"])][1] == hi_]
        for kind in ("raid", "heal", "personal"):  # у рейдовых и у лекарей — своё время: первое нажатие своей группы
            picks = sorted([p for p in mine if p.get("kind", "raid") == kind], key=lambda p: p["t"])
            if not picks:
                continue
            t0 = min(p["t"] for p in picks)
            ph = phase_at(phases, t0)
            n = ph["n"] if ph and (ph.get("n") or 0) > 1 else None
            line = mrt_line(t0, "«" + (h["abilities"][0] if h.get("abilities") else "Пик") + "»", picks, n,
                            round(t0 - ph["t"], 1) if n else None, mech_id=h.get("ability_id"))
            if line:
                out.append({"t": t0, "time": _fmt_t(t0), "mrt": line, "kind": kind})
    return sorted(out, key=lambda x: (x["t"], x["kind"] != "raid"))


def phase_at(phases: list[dict], t: float) -> dict | None:
    cur = None
    for ph in phases or []:
        if ph["t"] <= t + 1e-6:
            cur = ph
    return cur


def guide_info_for(quoted: set, names: dict, f: dict, online: bool = True, site: str = "www") -> dict:
    """{название из текста: {url, src: "mt"|"wowhead", video, name_ru, desc, type, todo}}.
    Сначала гайд Mythic Trap (хранится в программе), иначе — страница способности на русском Wowhead
    и её описание оттуда (online=False — без запросов, только ссылка)."""
    from .guides import find as guide_find
    by_name: dict = defaultdict(list)
    for sid, n in names.items():
        if n in quoted and sid:
            by_name[n].append(sid)
    out, missing = {}, {}
    for n in quoted:
        if site != "www":
            if by_name.get(n):
                missing[n] = by_name[n][0]
            continue
        g = next((x for x in (guide_find(sid, None, f.get("difficulty"), f.get("name")) for sid in by_name.get(n, [])) if x), None) \
            or guide_find(None, n, f.get("difficulty"), f.get("name"))
        if g:
            out[n] = {k: v for k, v in g.items() if v not in (None, "")}
        elif by_name.get(n):
            missing[n] = by_name[n][0]
    if missing:
        from . import wowhead
        options = {"site": site} if site != "www" else {}
        wh = wowhead.lookup(missing.values(), **options) if online else {}
        for n, sid in missing.items():
            w = wh.get(int(sid)) or {}
            out[n] = {k: v for k, v in {"url": w.get("url") or wowhead.page_url(sid, site), "src": "wowhead", "id": sid, "site": options.get("site"),
                                        "name_ru": w.get("name"), "desc": w.get("desc")}.items() if v}
    return out


ELIXIR_RE = re.compile(r"эликсир|elixir", re.I)


def _drink_name(spell, name, forever):
    if forever:
        if spell == RESIST_FLASK:
            return RESIST_NAME
        if spell in ELIXIRS:
            return ELIXIRS[spell]
        flask = other_flask({"ability": spell}, name)
        if flask:
            return flask[0]
    return name if ELIXIR_RE.search(name) or FLASK_RE.search(name) else None


def _use_names(uses, missing=0):
    labels = [f"{name} ×{n}" for name, n in uses.items()]
    if missing:
        labels.append(f"название неизвестно ×{missing}")
    return ", ".join(labels)


def _avoidable(ab, nm, rules):
    return str(ab) in rules or nm(ab).lower() in rules


def analyze_raid(raw: dict, avoidable: set | None = None) -> dict:
    """avoidable — id или названия механик, урон от которых считается ошибкой (spell_meta.json: _avoidable)."""
    avoidable = {str(x).lower() for x in (avoidable or set())}
    report, f = raw["report"], raw["fight"]
    code, fid = report["code"], int(f["id"])
    f0 = float(f["startTime"])
    dur = (float(f["endTime"]) - f0) / 1000
    kill = bool(f.get("kill"))
    rel = lambda ev: (float(ev["timestamp"]) - f0) / 1000  # noqa: E731
    names = {int(a["gameID"]): a["name"] for a in report["masterData"]["abilities"]}
    # «Unknown Ability» в отчёте — с номером, чтобы способность можно было найти на Wowhead
    names = {k: (f"Unknown Ability #{k}" if v == "Unknown Ability" and k > 1 else v) for k, v in names.items()}
    nm = lambda ab: names.get(int(ab), f"Spell {ab}") if ab is not None else "—"  # noqa: E731
    raw = _without_shadow_word_death(raw, names)
    from .raid_tank import _school
    schools = _school(raw)
    actors = {int(a["id"]): a for a in report["masterData"]["actors"]}

    # ------------------------------------------------------------ состав
    players: dict[int, dict] = {}
    det = raw.get("details") or {}
    for key, role in (("tanks", "tank"), ("healers", "healer"), ("dps", "dps")):
        for p in det.get(key, []) or []:
            specs = p.get("specs") or []
            spec = specs[0].get("spec") if specs and isinstance(specs[0], dict) else (specs[0] if specs else "")
            pid = int(p["id"])
            players[pid] = {"id": pid, "name": p["name"], "cls": p.get("type", ""), "spec": spec or "",
                            "role": role, "role_ru": ROLE_RU[role], "ilvl": _ilvl(p),
                            "potions": p.get("potionUse"), "healthstones": p.get("healthstoneUse")}
    if not players:
        raise LookupError("Не удалось получить состав рейда в этом бою")
    owner = lambda src: src if src in players else actors.get(src, {}).get("petOwner")  # noqa: E731

    dmg = {int(e["id"]): e for e in _entries(raw.get("dmg_table")) if "id" in e}
    heal = {int(e["id"]): e for e in _entries(raw.get("heal_table")) if "id" in e}
    from .collect import player_percentiles
    ranks = player_percentiles(raw.get("rankings")) if kill else {}
    roster_names = Counter(p["name"] for p in players.values())
    personal_casts = defaultdict(list)

    # ------------------------------------------------------- касты игроков
    casts_by: dict[int, list[tuple[float, int]]] = defaultdict(list)
    cast_tgt: dict[int, Counter] = defaultdict(Counter)
    boss_actor = {aid for aid, a in actors.items() if a.get("subType") == "Boss"}
    npc_actor = {aid for aid, a in actors.items() if a.get("type") == "NPC"}
    lust = None
    forever = raw.get("site") == "forever"
    review_actions = []
    potion_uses = defaultdict(Counter)
    other_uses = defaultdict(Counter)
    hs_cast = Counter()
    for ev in raw.get("casts", []):
        if ev.get("type") != "cast":
            continue
        src = owner(int(ev.get("sourceID", -1)))
        ab = int(ev.get("abilityGameID", 0))
        t = rel(ev)
        name = nm(ab)
        if (ab in LUST_IDS or LUST_RE.search(name)) and lust is None:
            lust = {"t": _r(t), "caster": players[src]["name"] if src in players else "—"}
        if src not in players:
            continue
        casts_by[src].append((t, ab))
        tg = int(ev.get("targetID", -1))
        if tg in npc_actor:
            cast_tgt[src]["boss" if tg in boss_actor else "add"] += 1
        if src != int(ev["sourceID"]):
            continue
        if ab > 1 and 0 <= t <= dur:
            personal_casts[src].append((t, ab))
        potion = POTIONS.get(ab) if forever else None
        if potion or POTION_RE.search(name):
            drug = potion or name
            potion_uses[src][drug] += 1
        elif drink := _drink_name(ab, name, forever):
            drug = drink
            other_uses[src][drug] += 1
        elif HEALTHSTONE_RE.search(name):
            drug = name
            hs_cast[src] += 1
        else:
            continue
        if forever:
            review_actions.append(dict(t=round(t, 3), kind="drink", pid=src, id=ab, name=drug))
    # playerDetails бывает с нулём зелий у всех (новые зелья Warcraft Logs не считает) — тогда берём касты;
    # у игрока — большее из двух (пре-пот виден только в playerDetails)
    pot_from_details = any((p["potions"] or 0) > 0 for p in players.values())

    kicks, disp = Counter(), Counter()
    for ev in raw.get("interrupts", []):
        if ev.get("type") == "interrupt" and owner(int(ev.get("sourceID", -1))) in players:
            caster = owner(int(ev["sourceID"]))
            kicks[caster] += 1
            if forever and ev.get("extraAbilityGameID"):
                sid = int(ev["extraAbilityGameID"])
                review_actions.append(dict(t=round(rel(ev), 3), kind="kick", pid=caster, id=sid, name=nm(sid)))
    for ev in raw.get("dispels", []):
        if ev.get("type") == "dispel" and owner(int(ev.get("sourceID", -1))) in players:
            disp[owner(int(ev["sourceID"]))] += 1

    # ------------------------------------------------------ полученный урон
    taken: dict[int, dict[int, list]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0]))
    hits_by_ab: dict[int, list[float]] = defaultdict(list)
    hit_players: dict[int, list[tuple[float, int]]] = defaultdict(list)
    received = Counter()
    death_hits = defaultdict(list)
    last_hits: dict[int, list[tuple[float, int, float]]] = defaultdict(list)
    for ev in raw.get("taken", []):
        if ev.get("type") != "damage":
            continue
        tgt = int(ev.get("targetID", -1))
        if tgt not in players or owner(int(ev.get("sourceID", -1))) in players:
            continue  # только по игрокам и не от своих
        a = float(ev.get("amount", 0) or 0) + float(ev.get("absorbed", 0) or 0)
        if a <= 0:
            continue
        ab, t = int(ev.get("abilityGameID", 0)), rel(ev)
        received[tgt] += float(ev.get("amount") or 0)
        taken[tgt][ab][0] += a
        taken[tgt][ab][1] += 1
        hits_by_ab[ab].append(t)
        hit_players[ab].append((t, tgt))
        last_hits[tgt].append((t, ab, a))
        if raw.get("death_events"):
            death_hits[tgt].append(ev)
    total_taken = sum(d for per in taken.values() for d, _ in per.values()) or 1.0

    tanks = {pid for pid, p in players.items() if p["role"] == "tank"}
    non_tanks = [pid for pid in players if pid not in tanks]
    boss_cast_times: dict[int, list[float]] = defaultdict(list)
    for ev in raw.get("boss_casts", []):
        if ev.get("type") == "cast":
            boss_cast_times[int(ev.get("abilityGameID", 0))].append(rel(ev))

    from .wowhead import mechanic_url
    site = raw.get("site", "www")
    abilities = []
    for ab in hits_by_ab:
        per = {pid: taken[pid][ab] for pid in players if ab in taken[pid]}
        tot = sum(d for d, _ in per.values())
        if tot <= 0:
            continue
        tank_share = sum(per[pid][0] for pid in per if pid in tanks) / tot
        share_hit = len(per) / len(players)
        # Охват за одно применение: сколько разных игроков задето в каждой «волне» ударов
        groups: list[set] = []
        last_t = None
        for t, pid in sorted(hit_players[ab]):
            if last_t is None or t - last_t > 3.0:
                groups.append(set())
            groups[-1].add(pid)
            last_t = t
        coverage = (sum(len(g) for g in groups) / len(groups) / len(players)) if groups else 0.0
        cat = CAT_TANK if tank_share >= 0.7 else CAT_RAID if coverage >= 0.6 else CAT_SELECT
        nt_vals = [per.get(pid, (0.0, 0))[0] for pid in non_tanks]
        mean_nt = sum(nt_vals) / len(nt_vals) if nt_vals else 0.0
        hit_nt = [v for v in nt_vals if v > 0]
        med_nt = median(hit_nt) if hit_nt else 0.0
        occ = _occurrences(hits_by_ab[ab]) or sorted(boss_cast_times.get(ab, []))
        top = sorted(((pid, d, h) for pid, (d, h) in per.items() if pid not in tanks), key=lambda x: -x[1])[:3]
        abilities.append({
            "id": ab, "name": nm(ab), "category": cat, "avoidable": _avoidable(ab, nm, avoidable), "damage_type": school_name(schools.get(ab)),
            "url": mechanic_url(ab, site),
            "total": round(tot), "share_total": tot / total_taken,
            "hits": sum(h for _, h in per.values()), "players_hit": len(per), "share_hit": share_hit,
            "coverage": coverage,
            "tank_share": tank_share, "mean_nt": mean_nt, "median_nt": med_nt, "occurrences": [_r(t) for t in occ],
            "top": [{"name": players[pid]["name"], "damage": round(d), "hits": h,
                     "ratio": (d / mean_nt) if mean_nt else None} for pid, d, h in top],
        })
    abilities.sort(key=lambda a: -a["total"])
    selective_ids = {a["id"] for a in abilities if a["category"] == CAT_SELECT}

    # ------------------------------------------------------------ смерти
    deaths = []
    first_death: dict[int, float] = {}
    for ev in sorted(raw.get("deaths", []), key=lambda e: e["timestamp"]):
        pid = int(ev.get("targetID", -1))
        if ev.get("type") != "death" or pid not in players:
            continue
        t = rel(ev)
        window = [(tt, ab, a) for tt, ab, a in last_hits[pid] if t - 5 <= tt <= t + 0.05]
        kab = ev.get("killingAbilityGameID") or (window[-1][1] if window else None)
        if kab is None:   # в событии смерти нет способности и 5 с до неё без ударов — последний удар за 15 с
            near = [h for h in last_hits[pid] if t - 15 <= h[0] <= t + 0.05]
            kab = near[-1][1] if near else None
        src = Counter()
        for _, ab, a in window:
            src[ab] += a
        before = [nm(ab) for tt, ab in casts_by[pid] if t - 10 <= tt <= t][-5:]
        first_death.setdefault(pid, t)
        deaths.append({"ability_id": kab, "t": t, "time": _fmt_t(t), "player": players[pid]["name"], "id": pid,
                       "role": players[pid]["role_ru"], "spec": players[pid]["spec"], "cls": players[pid]["cls"],
                       "ability": nm(kab) if kab is not None else "неизвестно (удара перед смертью в логе нет)",
                       "sources": [{"name": nm(ab), "damage": round(v)} for ab, v in src.most_common(3)],
                       "last_casts": before, "wipe_tail": (not kill) and t >= dur - WIPE_TAIL_S})
    if raw.get("death_events"):
        from .forever_deaths import timelines
        timelines(raw, deaths, death_hits, nm, actors, schools, rel, dur)
    for i, d in enumerate(deaths):
        d["n"] = i + 1
        d["first"] = i == 0

    # ------------------------------------------------------------ игроки
    rows = []
    for pid, p in players.items():
        alive = min(dur, first_death.get(pid, dur)) or dur
        de, he = dmg.get(pid, {}), heal.get(pid, {})
        if p["ilvl"] is None and de.get("itemLevel"):
            p["ilvl"] = _r(de["itemLevel"])
        src_entry = he if p["role"] == "healer" else de
        active = (float(src_entry.get("activeTime", 0)) / 1000 / alive) if src_entry.get("activeTime") else None
        per = taken.get(pid, {})
        sel = sum(d for ab, (d, _) in per.items() if ab in selective_ids)
        top_sel = max(((ab, d, h) for ab, (d, h) in per.items() if ab in selective_ids), key=lambda x: x[1], default=None)
        rank = ranks.get(p["name"], {}) if roster_names[p["name"]] == 1 else {}
        uses = potion_uses[pid]
        seen = sum(uses.values())
        count = max(p["potions"] or 0, seen)
        rows.append({
            **p, "server": actors.get(pid, {}).get("server"),
            "early_deaths": sum(d["id"] == pid and not d.get("wipe_tail") for d in deaths),
            "damage": round(float(de.get("total", 0))), "dps": float(de.get("total", 0)) / dur,
            "healing": round(float(he.get("total", 0))), "hps": float(he.get("total", 0)) / dur,
            "active": min(1.0, active) if active is not None else None,
            "parse": rank.get("rank"), "bracket": rank.get("ilvl"),
            "rotation": _rotation(personal_casts[pid], dur, nm),
            "deaths": sum(1 for d in deaths if d["id"] == pid),
            "first_death": _r(first_death.get(pid)),
            "potions": count, "potion_names": _use_names(uses, count - seen) or "Не зафиксированы",
            "other_uses": _use_names(other_uses[pid]),
            "healthstones": max(p["healthstones"] or 0, hs_cast.get(pid, 0)),
            "interrupts": kicks.get(pid, 0), "dispels": disp.get(pid, 0),
            "taken": round(sum(d for d, _ in per.values())), "selective": round(sel),
            "top_selective": {"name": nm(top_sel[0]), "damage": round(top_sel[1]), "hits": top_sel[2]} if top_sel else None,
        })
    nt_sel = [x["selective"] for x in rows if x["role"] != "tank"]
    mean_sel = (sum(nt_sel) / len(nt_sel)) if nt_sel else 0
    for x in rows:
        x["selective_ratio"] = (x["selective"] / mean_sel) if mean_sel and x["role"] != "tank" else None
    rows.sort(key=lambda x: (x["role"] == "healer", -(x["hps"] if x["role"] == "healer" else x["dps"])))

    # ------------------------------------------- тепловая карта и выбросы
    heat_abs = [a for a in abilities if a["category"] == CAT_SELECT and a["share_total"] >= 0.01][:8]
    heat_rows = sorted([x for x in rows if x["role"] != "tank"], key=lambda x: -x["selective"])
    heatmap = {
        "abilities": [a["name"] for a in heat_abs],
        "players": [x["name"] for x in heat_rows],
        "ratio": [[(taken[x["id"]][a["id"]][0] / a["mean_nt"]) if a["mean_nt"] and a["id"] in taken[x["id"]] else 0.0
                   for a in heat_abs] for x in heat_rows],
        "damage": [[round(taken[x["id"]][a["id"]][0]) if a["id"] in taken[x["id"]] else 0 for a in heat_abs]
                   for x in heat_rows],
        "hits": [[taken[x["id"]][a["id"]][1] if a["id"] in taken[x["id"]] else 0 for a in heat_abs]
                 for x in heat_rows],
    }
    raidwide = []
    for a in abilities:
        if a["category"] != CAT_RAID or a["share_total"] < 0.03 or not a["median_nt"]:
            continue
        for pid in non_tanks:
            d = taken[pid][a["id"]][0] if a["id"] in taken[pid] else 0
            if d >= RAIDWIDE_RATIO * a["median_nt"]:
                raidwide.append({"ability": a["name"], "player": players[pid]["name"], "damage": round(d),
                                 "median": round(a["median_nt"]), "ratio": d / a["median_nt"]})
    raidwide.sort(key=lambda x: -x["ratio"])

    # ------------------------------------------------------------ пуллы
    pulls = []
    death_abs: dict[int, list] = {}
    for i, pp in enumerate(raw.get("pulls", [])):
        x = pp["fight"]
        xs = float(x["startTime"])
        xd = (float(x["endTime"]) - xs) / 1000
        pct = x.get("fightPercentage")
        if pct is not None and float(pct) > 100:
            pct = float(pct) / 100  # старый формат 0–10000
        ds = []
        for ev in sorted(pp["deaths"] or [], key=lambda e: e["timestamp"]):
            tgt = int(ev.get("targetID", -1))
            a = actors.get(tgt, {})
            if ev.get("type") != "death" or a.get("type") in ("NPC", "Pet") or not a:
                continue
            ds.append(((float(ev["timestamp"]) - xs) / 1000, a.get("name", "?"),
                       nm(ev.get("killingAbilityGameID") or ev.get("abilityGameID"))))
            death_abs.setdefault(i, []).append(ds[-1])
        early = [d for d in ds if x.get("kill") or d[0] < xd - WIPE_TAIL_S]
        pulls.append({"n": i + 1, "fight_id": int(x["id"]), "kill": bool(x.get("kill")), "duration": _r(xd),
                      "time": _fmt_t(xd), "boss_pct": 0.0 if x.get("kill") else _r(pct),
                      "deaths": len(ds), "deaths_before_tail": len(early),
                      "first_death": ({"t": _r(ds[0][0]), "time": _fmt_t(ds[0][0]), "player": ds[0][1],
                                       "ability": ds[0][2]} if ds else None),
                      "selected": int(x["id"]) == fid, "deaths_known": pp["deaths"] is not None})
        if forever and pp["deaths"] is not None:
            pulls[-1]["death_events"] = [{"t": round(t, 3), "player": name, "ability": ability,
                                           "tail": t >= xd - WIPE_TAIL_S and not x.get("kill")}
                                          for t, name, ability in ds]
        if pp["deaths"] is None:
            pulls[-1].update({"deaths": None, "deaths_before_tail": None})

    known = [i for i, p in enumerate(pulls) if p["deaths_known"]]   # тренд — только по пуллам со смертями
    pull_trend = _pull_trend([pulls[i] for i in known], {j: death_abs.get(i, []) for j, i in enumerate(known)})

    # ------------------------------------------------------------ таймлайн
    timeline = [{"lane": "Смерти", "t": d["t"], "label": f"{d['player']} — {d['ability']}"} for d in deaths]
    if lust:
        timeline.append({"lane": "Героизм", "t": lust["t"], "label": f"Героизм ({lust['caster']})"})
    for a in [a for a in abilities if a["category"] != CAT_TANK][:4]:
        for k, t in enumerate(a["occurrences"][:40]):
            timeline.append({"lane": a["name"], "t": t, "label": f"{a['name']} №{k + 1}"})
    lanes = ["Смерти", "Героизм"] + [a["name"] for a in abilities if a["category"] != CAT_TANK][:4]

    extras = _raid_extras(raw, players, rows, deaths, casts_by, cast_tgt, last_hits, taken, tanks, dur, kill,
                          rel, nm, owner, avoidable, schools, potion_uses, other_uses)

    if forever:
        review_actions.extend(dict(t=round(t, 3), kind="enemy", id=sid, name=nm(sid))
                              for sid, times in boss_cast_times.items() if sid > 1 for t in times)
        extras["review_actions"] = review_actions

    # -------------------------------------------------------- что проверить
    act_vals = [x["active"] for x in rows if x["active"] is not None and x["role"] != "tank"]
    med_active = median(act_vals) if act_vals else None
    rw_by_player = defaultdict(list)
    for o in raidwide:
        rw_by_player[o["player"]].append(o)
    issues = []
    for x in rows:
        def add(sev, kind, text):
            issues.append({"player": x["name"], "id": x["id"], "role": x["role_ru"], "spec": x["spec"], "cls": x["cls"],
                           "severity": sev, "kind": kind, "text": text})
        for d in [d for d in deaths if d["id"] == x["id"]]:
            if d["wipe_tail"]:
                add(1, "Смерть", f"Смерть в {d['time']} от «{d['ability']}» в конце вайпа")
            else:
                add(5 if d["first"] else 4, "Смерть",
                    f"Смерть в {d['time']} от «{d['ability']}»" + (" — первая в бою" if d["first"] else ""))
        if x["selective_ratio"] and x["selective_ratio"] >= SELECT_RATIO and x["top_selective"]:
            ts = x["top_selective"]
            add(4, "Механики", f"Урона от выборочных механик в {_x(x['selective_ratio'])} раза больше среднего по рейду; "
                               f"больше всего — «{ts['name']}» ({_n(ts['hits'], 'попадание', 'попадания', 'попаданий')})")
        for o in rw_by_player.get(x["name"], []):
            add(3, "Механики", f"От общей механики «{o['ability']}» урона в {_x(o['ratio'])} раза больше, чем у медианы рейда")
        if (x["active"] is not None and x["role"] != "tank" and med_active is not None
                and x["active"] < min(ACTIVE_LOW, med_active - 0.05)):
            add(3, "Активность", f"Активное время {x['active']:.0%} (медиана рейда {med_active:.0%})")
        if x["role"] == "dps" and x["parse"] is not None and x["parse"] < PARSE_LOW:
            add(1, "Парс", f"Парс {x['parse']:.0f}% среди игроков своего спека")
        for kind, sev, text in extras["issues"].get(x["id"], []):
            add(sev, kind, text)
    issues.sort(key=lambda i: (-i["severity"], i["player"]))
    # Гайды Mythic Trap: способности из «Кому что поправить», у которых есть разбор, — кликабельные,
    # с роликом и кратким описанием. Нет на Mythic Trap — ссылка и описание с Wowhead (на русском).
    try:   # бои лучших киллов (raw["light"]) — только для сравнения: описания механик им не нужны
        guide_info = {} if raw.get("light") else guide_info_for(
            {m for i in issues for m in re.findall(r"«([^»]+)»", i["text"])}, names, f, online=not code.startswith("DEMO"), site=raw.get("site", "www"))
    except Exception:  # noqa: BLE001 — ссылки на гайды необязательны
        guide_info = {}
    guide_links = {n: g["url"] for n, g in guide_info.items()}
    guide_videos = {n: g["video"] for n, g in guide_info.items() if g.get("video")}
    # Боевое зелье — в блок «Расходники на пулле», а не в «Что проверить»
    no_potion = sorted(x["name"] for x in rows if x["potions"] == 0)
    if extras.get("consumables") is None:
        extras["consumables"] = {"checked": None, "no_flask": None, "no_food": None, "no_rune": None}
    if raw.get("site") == "forever":
        extras["consumables"].setdefault("resist_flask", None)
    extras["consumables"]["no_potion"] = no_potion
    extras["consumables"]["potion_source"] = "playerDetails" if pot_from_details else "касты"

    # ------------------------------------------------------------ сводка
    comp = Counter(x["role"] for x in rows)
    selected_n = next((p["n"] for p in pulls if p["selected"]), None)
    real_deaths = [d for d in deaths if not d["wipe_tail"]]
    damage = sum(received.values())
    incoming = sum(p["taken"] for p in rows)
    summary = {
        "incoming": {"total": incoming, "damage": round(damage), "absorbed": incoming - round(damage),
                     "tanks": round(sum(received[pid] for pid in tanks)), "dtps": round(damage / dur, 2),
                     "per_player": round(damage / dur / len(rows), 2)},
        "raid_dps": sum(x["dps"] for x in rows), "raid_hps": sum(x["hps"] for x in rows),
        "median_active": med_active, "deaths": len(deaths), "deaths_before_tail": len(real_deaths),
        "first_death": real_deaths[0] if real_deaths else (deaths[0] if deaths else None),
        "lust": lust, "selective_total": sum(a["total"] for a in abilities if a["category"] == CAT_SELECT),
        "selective_share": sum(a["share_total"] for a in abilities if a["category"] == CAT_SELECT),
        "potions": sum(x["potions"] or 0 for x in rows), "potion_source": "playerDetails" if pot_from_details else "касты",
        "healthstones": sum(x["healthstones"] or 0 for x in rows), "interrupts": sum(kicks.values()),
        "dispels": sum(disp.values()), "pulls": len(pulls), "pull_n": selected_n,
        "kills": sum(1 for p in pulls if p["kill"]),
        "best_pct": min((p["boss_pct"] for p in pulls if p["boss_pct"] is not None), default=None),
    }
    phases = fight_phases(f, raw.get("phase_meta"), dur)
    extras["heaviest_mrt"] = heaviest_mrt(extras.get("heaviest"), phases)
    try:  # нанесение урона: героизм, бурсты DPS, окна на боссе
        from .raid_burst import burst_analysis
        extras["burst"] = burst_analysis(raw, players, owner, rel, nm, dur, phases)
    except Exception as e:  # noqa: BLE001 — дополнительная вкладка не должна ронять разбор
        extras["burst"] = {"error": str(e)}
    try:  # танки: танкбастеры и чем танк был прикрыт
        from .raid_tank import tank_analysis
        extras["tank"] = tank_analysis(raw, players, owner, rel, nm, dur, phases, deaths)
    except Exception as e:  # noqa: BLE001
        extras["tank"] = {"error": str(e)}
    try:  # прерывания: кто и что прерывал, очередь на следующий пулл
        from .raid_kicks import kick_analysis
        _ln = [a.get("name") or "" for a in report["masterData"]["abilities"]]
        extras["kicks"] = kick_analysis(raw, players, owner, rel, nm, dur, raw.get("site", "www"),
                                        latin=sum(1 for n in _ln if n.isascii()) > len(_ln) / 2)
    except Exception as e:  # noqa: BLE001
        extras["kicks"] = {"error": str(e)}
    try:  # лекари: оверхил, мана, лечение в пики, внешние сейвы
        from .raid_heal import heal_analysis
        _ln = [a.get("name") or "" for a in report["masterData"]["abilities"]]
        extras["heal"] = heal_analysis(raw, players, owner, rel, nm, dur, extras.get("spikes") or [], deaths, kill,
                                       latin=sum(1 for n in _ln if n.isascii()) > len(_ln) / 2)
    except Exception as e:  # noqa: BLE001
        extras["heal"] = {"error": str(e)}
    for sp in extras.get("spikes", []):  # фаза пика и время от её начала: следующая фаза может прийти раньше или позже
        ph = phase_at(phases, sp["t"])
        sp["phase"] = ph["n"] if ph else None
        sp["phase_t"] = round(sp["t"] - ph["t"], 1) if ph else None
    info = {"encounter": f.get("encounterID"), "started": report.get("startTime"),
            "code": code, "title": report.get("title", ""), "boss": f.get("name", ""), "phases": phases,
            "difficulty": (f"{f['size']}, " if raw.get("site", "www") != "www" and f.get("size") else "")
                          + DIFFICULTY_NAMES.get(int(f.get("difficulty") or 0), str(f.get("difficulty"))),
            "site": raw.get("site", "www"),
            "kill": kill, "duration_s": _r(dur), "duration": _fmt_t(dur), "fight_id": fid,
            "boss_pct": None if kill else next((p["boss_pct"] for p in pulls if p["selected"]), None),
            "url": f"{report.get('_site_url') or SITE_URL}/reports/{code}#fight={fid}", "size": len(rows),
            "tanks": comp.get("tank", 0), "healers": comp.get("healer", 0), "dps": comp.get("dps", 0),
            "demo": code.startswith("DEMO"), "has_parse": bool(ranks)}
    for x in rows:
        x["dps"], x["hps"] = round(x["dps"]), round(x["hps"])
        x["active"] = _r(x["active"], 4)
        x["selective_ratio"] = _r(x["selective_ratio"], 2)
    for a in abilities:
        for k in ("share_total", "share_hit", "tank_share", "coverage"):
            a[k] = round(a[k], 4)
        a["mean_nt"], a["median_nt"] = round(a["mean_nt"]), round(a["median_nt"])
        for t in a["top"]:
            t["ratio"] = _r(t["ratio"], 2)
    heatmap["ratio"] = [[round(v, 2) for v in row] for row in heatmap["ratio"]]
    for o in raidwide:
        o["ratio"] = round(o["ratio"], 2)
    summary["raid_dps"], summary["raid_hps"] = round(summary["raid_dps"]), round(summary["raid_hps"])
    summary["median_active"] = _r(summary["median_active"], 4)
    summary["selective_share"] = round(summary["selective_share"], 4)
    return {"mode": "raid", "info": info, "summary": summary, "players": rows, "abilities": abilities,
            "heatmap": heatmap, "raidwide": raidwide, "deaths": deaths, "pulls": pulls,
            "timeline": sorted(timeline, key=lambda e: (e["lane"], e["t"])), "lanes": lanes,
            "issues": issues, "guide_links": guide_links, "guide_videos": guide_videos, "guide_info": guide_info, "extras": {**{k: v for k, v in extras.items() if k != "issues"}, "pull_trend": pull_trend},
            "brief": _raid_brief(info, summary, issues, extras, deaths, kill),
            "thresholds": {"active": ACTIVE_LOW, "select": SELECT_RATIO, "raidwide": RAIDWIDE_RATIO,
                           "parse": PARSE_LOW, "wipe_tail": WIPE_TAIL_S}}


BRIEF_MAX = 7
_BRIEF_LOW = ("Расходники —", "Почти не били аддов", "Больше всего избегаемого урона", "Пропущенные прерывания",
              "Рейдовых кулдаунов нажато")


def _brief_insert(brief: list[str], line: str, pos: int, force: bool = False) -> None:
    """Добавить строку в «Главное по бою»: есть место — вставить; нет — заменить наименее важную строку
    (расходники, адды, избегаемый урон, прерывания — они есть в своих вкладках). force — иначе заменить
    последнюю строку; без force и без места строка остаётся только в своей вкладке."""
    if len(brief) < BRIEF_MAX:
        brief.insert(min(pos, len(brief)), line)
        return
    for low in _BRIEF_LOW:
        i = next((i for i, x in enumerate(brief) if x.startswith(low)), None)
        if i is not None:
            del brief[i]
            brief.insert(min(pos, len(brief)), line)
            return
    if force:   # сравнение с лучшими киллами важнее последней строки
        brief.pop()
        brief.insert(min(pos, len(brief)), line)


def _pull_trend(pulls: list[dict], death_abs: dict[int, list]) -> dict:
    """Какие механики убивают рейд от пулла к пуллу (без смертей в конце вайпа)."""
    per_pull = []
    for i, p in enumerate(pulls):
        dur = p["duration"] or 0
        ds = [d for d in death_abs.get(i, []) if p["kill"] or d[0] < dur - WIPE_TAIL_S]
        per_pull.append(Counter(d[2] for d in ds))
    total = Counter()
    for c in per_pull:
        total.update(c)
    rows = []
    for name, n in total.most_common(4):
        counts = [c.get(name, 0) for c in per_pull]
        rows.append({"name": name, "counts": counts, "total": n, "pulls_with": sum(1 for x in counts if x)})
    line = None
    if rows and len(pulls) >= 2:
        r0 = rows[0]
        half = len(pulls) // 2
        first, last = sum(r0["counts"][:half]), sum(r0["counts"][half:])
        # «в последних пуллах чаще/реже» — только от 4 пуллов: по двум-трём это случайность
        trend = "" if len(pulls) < TREND_MIN_PULLS else (
            ", в последних пуллах реже" if last < first else ", в последних пуллах не реже" if last == first
            else ", в последних пуллах чаще")
        line = (f"Чаще всего рейд умирает от «{r0['name']}»: {_n(r0['total'], 'смерть', 'смерти', 'смертей')} "
                f"в {r0['pulls_with']} из {len(pulls)} пуллов{trend}")
    return {"pulls": [p["n"] for p in pulls], "rows": rows, "line": line}


def run_raid(client, url: str, fight=None, log=print, avoidable: set | None = None,
             compare_top: bool = True, progress=lambda x: None, talent_data=None,
             save_talents: bool = True, mythic: bool = True, death_review: bool = True) -> dict:
    raw = fetch_raid_raw(client, url, fight, log, pull_deaths=compare_top)
    if death_review and raw.get("site") == "forever":
        from .forever_deaths import fetch
        raw["death_events"] = fetch(client, raw, log)
    R = analyze_raid(raw, avoidable)
    try:  # кулдауны состава — для плана сейвов на следующий пулл
        from .raid_cds import roster_cds
        from .talents import load_tree_data
        if talent_data is None and raw.get("site") != "forever":
            talent_data = load_tree_data(log, save=save_talents)
        R["extras"]["roster_cds"] = roster_cds(raw, R, talent_data)
    except Exception as e:  # noqa: BLE001
        log(f"Кулдауны состава не определены: {e}")
    if raw.get("site") == "forever":
        from .forever_review import survival
        R["extras"]["survival"] = survival(R["extras"])
        if raw.get("death_events"):
            from .forever_deaths import cooldowns
            cooldowns(R)
    try:  # окна на боссе: описание способности — усиливает ли урон по боссу
        from .raid_burst import enrich_windows
        if "error" not in (R["extras"].get("burst") or {"error": 1}):
            enrich_windows(R["extras"]["burst"], R["info"]["duration_s"], online=not R["info"]["demo"])
    except Exception as e:  # noqa: BLE001
        log(f"Описания окон на боссе не загружены: {e}")
    if compare_top and hasattr(client, "fight_rankings"):
        from .raid_top import TOP_KILLS, brief_lines, compare_with_top, fetch_top_kills
        f = raw["fight"]
        log(f"Сравниваю с лучшими киллами этого босса (топ-{TOP_KILLS} гильдий по скорости)…")
        kills: list = []
        try:
            kills = fetch_top_kills(client, int(f["encounterID"]), int(f.get("difficulty") or 0), log=log,
                                    size=f.get("size") if getattr(client, "site", "www") != "www" else None,
                                    progress=lambda x: progress(0.5 + 0.25 * x))
            vs = compare_with_top(R, kills)
            if vs:
                from .config import DIFFICULTY_NAMES
                vs["difficulty"] = DIFFICULTY_NAMES.get(int(f.get("difficulty") or 0), "")
        except Exception as e:  # noqa: BLE001 — сравнение с топом не обязательно для разбора
            log(f"Сравнение с топ-гильдиями недоступно: {e}")
            vs = None
        R["extras"]["vs_top"] = vs
        # Вкладка «Полученный урон и сейвы»: переключатель на лучшие эпохальные киллы
        if mythic and int(f.get("difficulty") or 0) not in (0, 5) and getattr(client, "site", "www") == "www":
            log("Лучшие киллы на эпохальной сложности — для вкладки «Полученный урон и сейвы»…")
            try:
                kills_m = fetch_top_kills(client, int(f["encounterID"]), 5, log=log,
                                          progress=lambda x: progress(0.75 + 0.2 * x))
                vs_m = compare_with_top(R, kills_m)
                if vs_m:
                    vs_m["difficulty"] = "эпохальный"
                R["extras"]["vs_top_alt"] = vs_m
            except Exception as e:  # noqa: BLE001
                log(f"Эпохальные киллы недоступны: {e}")
        extra = brief_lines(vs)
        try:  # нанесение урона: когда героизм и бурсты у лучших киллов, как часто их спеки жмут бурсты
            from .raid_burst import refresh, top_summary
            B = R["extras"].get("burst") or {}
            if "error" not in B and B.get("bursts") is not None:
                B["top"] = top_summary(kills)
                refresh(B)
        except Exception as e:  # noqa: BLE001
            log(f"Бурсты лучших киллов не сопоставлены: {e}")
        try:  # танки: как прикрывают танкбастеры лучшие киллы; план — с их кулдаунами
            from .raid_tank import plan_tank, refresh as tank_refresh, top_summary as tank_top
            TK = R["extras"].get("tank") or {}
            if "error" not in TK and TK.get("events") is not None:
                TK["top"] = tank_top(kills)
                plan_tank(TK, {x["id"]: x for x in R["players"]}, R["info"].get("phases"))
                tank_refresh(TK)
        except Exception as e:  # noqa: BLE001
            log(f"Танки лучших киллов не сопоставлены: {e}")
        if extra:  # строка «Пики урона по рейду…» дублирует сравнение с топом
            R["brief"] = [x for x in R["brief"] if not x.startswith("Пики урона по рейду")]
            # Сразу после строки про самый тяжёлый момент
            pos = next((i + 1 for i, line in enumerate(R["brief"]) if line.startswith("Больше всего урона")), 1)
            for j, line in enumerate(extra):
                _brief_insert(R["brief"], line, pos + j, force=True)
    from .raid_top import _roster_lines, brief_lines as _bl, make_plan
    X = R["extras"]
    vs = X.get("vs_top")
    X["plan"] = vs["plan"] if vs else make_plan(X, {}, [], {}, R["info"].get("phases"))
    X["saves_brief"] = _bl(vs) + _roster_lines(X.get("roster_cds") or [], X["plan"], X["site"])
    if X.get("vs_top_alt"):
        X["saves_brief_alt"] = _bl(X["vs_top_alt"]) + _roster_lines(X.get("roster_cds") or [], X["vs_top_alt"]["plan"])
    B = R["extras"].get("burst") or {}
    key = B.get("key")
    if key:   # главное по нанесению урона — после строк про урон и сейвы, подробно во вкладке
        _brief_insert(R["brief"], key + " (подробно — во вкладке «Нанесение урона»)", 5)
    key = (R["extras"].get("tank") or {}).get("key")
    if key:
        _brief_insert(R["brief"], key + " (подробно — во вкладке «Танки»)", 4)
    key = (R["extras"].get("heal") or {}).get("key")
    if key:   # лекари: мана кончилась или смерть в пик со свободным внешним сейвом
        _brief_insert(R["brief"], key, 5)
    trend = R["extras"].get("pull_trend") or {}
    if trend.get("line") and len(R["brief"]) < 7:
        R["brief"].append(trend["line"])
    TK = R["extras"].get("tank") or {}
    for k in ("_eff", "_owned", "light"):   # служебное (план и сравнение с топом) — странице не нужно
        TK.pop(k, None)
    try:  # короткая сводка для Discord
        from .discord import ability_links, boss_text, pull_embed
        # ссылки на способности для Discord: гайд Mythic Trap, если есть, иначе Wowhead по номеру из лога
        R["extras"]["ability_links"] = ability_links(R, (raw.get("report") or {}).get("masterData") or {})
        R["extras"]["discord"] = boss_text(R)
        # карточки для вебхука (живой лог): с «Кому что поправить» и только итог
        R["extras"]["discord_embed"] = {"full": pull_embed(R, True), "short": pull_embed(R, False)}
    except Exception:  # noqa: BLE001
        pass
    if hasattr(client, "points_left"):
        left = client.points_left()
        if left is not None:
            log(f"Очков API осталось в этом часе: {left:,.0f}".replace(",", " "))
    return R


# ------------------------------------------------------- дополнительно
def _forever_casts(players, casts_by, nm):
    from .forever_saves import SAVES, save_id

    out = []
    for pid, p in players.items():
        for t, ab in casts_by[pid]:
            sid = save_id(ab)
            if sid is None or SAVES[sid][0] != p["cls"]:
                continue
            name = nm(ab)
            if name == f"Spell {ab}" or name.startswith("Unknown Ability #"):
                name = SAVES[sid][2]
            out.append({"t": t, "name": name, "player": p["name"], "role": p["role_ru"], "id": sid,
                        "pid": pid, "source": "список", "scope": "personal"})
    return out


def _raid_casts(raw, players, casts_by, nm):
    """Только кулдауны из каталога, с исходным охватом и каноническим ID."""
    result = []
    is_trinket = _trinket_check(raw)
    for pid, p in players.items():
        for t, ab in casts_by[pid]:
            name = nm(ab)
            cd = _gd.cast_cooldown(ab, name, p.get("cls", ""), p.get("spec", ""))
            if cd is None:
                continue
            sid = int(cd["id"])
            if sid != ab and (ab in NOT_RAID_CD_IDS or NOT_RAID_CD_RE.search(name) or is_trinket(pid, ab)):
                continue
            result.append({"t": t, "name": name, "player": p["name"], "role": p["role_ru"], "id": sid,
                           "pid": pid, "source": "список", "scope": cd.get("scope") or "raid"})
    return result


def _raid_extras(raw, players, rows, deaths, casts_by, cast_tgt, last_hits, taken, tanks, dur, kill,
                 rel, nm, owner, avoidable, schools, potion_uses, other_uses) -> dict:
    issues: dict[int, list] = defaultdict(list)
    site = raw.get("site", "www")
    forever = site == "forever"
    out: dict = {"site": site}

    # 1. Расходники на пулле (ауры из CombatantInfo)
    from .forever_saves import RESIST_FLASK_ITEM
    from .wowhead import forever_item_url, mechanic_url
    from .forever_review import protection

    cons = {}
    other_flasks = defaultdict(set)
    for ev in raw.get("combatant") or []:
        pid = int(ev.get("sourceID", -1))
        if pid not in players:
            continue
        if not isinstance(ev.get("auras"), list):
            continue
        auras = ev.get("auras") or []
        names = [a.get("name") or nm(a.get("ability", a.get("abilityGameID"))) for a in auras]
        resist = False
        has_flask = False
        chemistry = []
        for aura, name in zip(auras, names):
            if forever and resist_flask(aura, name):
                resist = True
                chemistry.append(RESIST_NAME)
                continue
            other = other_flask(aura, name) if forever else None
            if other or FLASK_RE.search(name):
                has_flask = True
                chemistry.append(other[0] if other else name)
                if forever:
                    other_flasks[other or (name, None)].add(players[pid]["name"])
                continue
            aid = aura.get("ability", aura.get("abilityGameID"))
            sid = int(aid) if str(aid).isdecimal() else None
            effect = (ELIXIRS.get(sid) or POTIONS.get(sid)) if forever else None
            if effect or POTION_RE.search(name) or ELIXIR_RE.search(name):
                chemistry.append(effect or name)
        cons[pid] = {"flask": resist or has_flask, "chemistry": list(dict.fromkeys(chemistry)),
                     "resist_flask": resist,
                     "food": any(FOOD_RE.search(n or "") for n in names),
                     "rune": any(RUNE_RE.search(n or "") for n in names)}
    for row in rows:
        status = cons.get(row["id"])
        if forever:
            names = set(status["chemistry"] if status else [])
            names.update(potion_uses[row["id"]])
            names.update(other_uses[row["id"]])
            row["protection"] = protection(names, taken[row["id"]], schools)
        row["pull_chemistry"] = (", ".join(status["chemistry"]) or "Не обнаружена") if status else "Нет данных"
    if cons:
        no_flask = [players[p]["name"] for p, c in cons.items() if not c["flask"]]
        no_food = [players[p]["name"] for p, c in cons.items() if not c["food"]]
        out["consumables"] = {"checked": len(cons), "no_flask": no_flask, "no_food": no_food,
                              "no_rune": [players[p]["name"] for p, c in cons.items() if not c["rune"]]}
        if forever:
            out["consumables"]["resist_flask"] = sorted(players[p]["name"] for p, c in cons.items() if c["resist_flask"])
        for pid, c in cons.items():
            miss = [w for w, k in (("настоя", "flask"), ("еды", "food")) if not c[k]]
            if miss:
                issues[pid].append(("Расходники", 2, "На пулле не было " + " и ".join(miss)))
    else:
        out["consumables"] = None

    if forever:
        if out["consumables"] is None:
            out["consumables"] = dict.fromkeys(("checked", "no_flask", "no_food", "no_rune", "resist_flask"))
        out["consumables"]["resist_flask_url"] = forever_item_url(RESIST_FLASK_ITEM)
        out["consumables"]["other_flasks"] = [
            {"name": name, "players": sorted(who), "url": forever_item_url(item) if item else None}
            for (name, item), who in sorted(other_flasks.items(), key=lambda entry: entry[0][0])
        ]
        out["consumables"]["unknown_auras"] = sorted(p["name"] for pid, p in players.items() if pid not in cons)

    # 2. Пики урона по рейду и рейдовые кулдауны лекарей
    per_s = defaultdict(float)
    who_s = defaultdict(set)
    for pid, hits in last_hits.items():
        if pid in tanks:
            continue
        for t, ab, a in hits:
            per_s[int(t)] += a
            who_s[int(t)].add(pid)
    n_nt = max(1, sum(1 for p in players if p not in tanks))
    # Последние секунды вайпа (берсерк, рейд умирает) — не «пик урона», а конец попытки
    win_end = int(dur) + 1 if kill else max(5, int(dur - WIPE_TAIL_S))
    win = [sum(per_s.get(i + k, 0.0) for k in range(5)) for i in range(win_end)]
    spikes = []
    if not forever and win and max(win) > 0:
        # 2,5 медианы — только пока это ниже 60% максимума: на боях с ровным плотным уроном медиана высокая,
        # и такой порог оказывался выше самого сильного пика — пиков (и плана сейвов) не было вовсе
        top = max(win)
        thr = max(float(_st.percentile(win, 95)), 0.35 * top,
                  min(2.5 * float(_st.median([w for w in win if w > 0] or [0])), 0.6 * top))
        sec_ab: dict = defaultdict(Counter)   # секунда → урон по способностям (не по танкам): один проход, а не на каждый пик
        for pid, hits in last_hits.items():
            if pid not in tanks:
                for t, ab, a in hits:
                    sec_ab[math.floor(t)][ab] += a
        for i, w in enumerate(win):
            hit_n = len(set().union(*[who_s.get(i + k, set()) for k in range(5)]))
            if w >= thr and w > 0 and hit_n >= 0.4 * n_nt and (not spikes or i - spikes[-1]["t"] > SPIKE_GAP_S):
                main = Counter()
                for k in range(5):
                    main.update(sec_ab.get(i + k) or {})
                top_ab = main.most_common(1)[0][0] if main else None
                spikes.append({"t": float(i), "damage": w, "ability": nm(top_ab) if main else "—", "ability_id": top_ab})
            elif spikes and i - spikes[-1]["t"] <= SPIKE_GAP_S and w > spikes[-1]["damage"]:
                spikes[-1]["damage"] = w
    # Смерти в пик (от начала окна до 6 с после него) — признак опасного пика для плана сейвов
    for sp in spikes:
        sp["deaths"] = sum(1 for d in deaths if not d.get("wipe_tail") and sp["t"] <= d["t"] <= sp["t"] + 5 + 6)
    raid_cds = merge_cd_ticks(_forever_casts(players, casts_by, nm) if forever
                             else _raid_casts(raw, players, casts_by, nm))
    lo, hi = HEAL_CD_LEAD
    if forever:
        from .forever_damage import active_saves, bubble_mechanics, buff_spans, damage_spikes, spike_coverage
        cutoff = dur + 0.001 if kill else max(5, dur - WIPE_TAIL_S)
        spikes = damage_spikes(last_hits, tanks, n_nt, cutoff, schools, nm, deaths)
        buff_events = raw.get("personal_buffs")
        spans = buff_spans(buff_events, rel, dur)
        bubble_mechanics(raw, raid_cds, spans, deaths, rel, nm)
        casts_by_save = defaultdict(list)
        for c in raid_cds:
            casts_by_save[c["pid"], c["id"]].append(c)
        from .forever_damage import incident_rows
        out["incidents"] = list(incident_rows(last_hits, schools, spans, players, casts_by_save,
                                              buff_events is not None))
        spike_coverage(spikes, schools, spans, players, casts_by_save, buff_events is not None)
    else:
        order = sorted(spikes, key=lambda x: x["t"])
        nxt = {id(a): (b["t"] if b else None) for a, b in zip(order, order[1:] + [None])}
        # Одно нажатие — одному пику: если окна соседних пиков перекрываются, нажатие достаётся ближайшему
        near = {id(sp): [c for c in raid_cds if sp["t"] - lo <= c["t"] <= sp["t"] + 5 + hi] for sp in spikes}
        press_owner: dict = {}
        for sp in spikes:
            for c in near[id(sp)]:
                if id(c) not in press_owner or abs(c["t"] - sp["t"]) < abs(c["t"] - press_owner[id(c)]["t"]):
                    press_owner[id(c)] = sp
        for sp in spikes:
            # Секунда самого сильного удара внутри пика — от неё считается время нажатия в плане;
            # не дальше начала следующего пика, иначе пик «съезжает» на соседа
            end = int(sp["t"]) + 5 + SPIKE_GAP_S
            if nxt[id(sp)] is not None:
                end = max(int(sp["t"]) + 1, min(end, int(nxt[id(sp)])))
            sp["peak_t"] = float(max(range(int(sp["t"]), end), key=lambda x: per_s.get(x, 0.0)))
            cov = _uniq_cds([c for c in near[id(sp)] if press_owner.get(id(c)) is sp])
            sp["covered_by"] = [f"{c['name']} ({c['player']})" for c in cov]
            sp["covered_ids"] = sorted({c["id"] for c in cov})
            sp["covered_self"] = [f"{c['name']} ({c['player']})" for c in cov if (c.get("scope") or _gd.scope(c["id"])) in ("personal", "self")]
            sp["k"] = 1 + sum(1 for o in spikes if o is not sp and o["t"] < sp["t"] and o.get("ability_id") == sp.get("ability_id"))
            sp["time"] = _fmt_t(sp["t"])
            sp["damage"] = round(sp["damage"])
    # Для каждого кулдауна: на какой пик он пришёлся и сколько урона рейд получил за 10 с после нажатия
    for c in raid_cds:
        if forever:
            c.setdefault("on_peak", None)
        else:
            hit = next((sp for sp in spikes if sp["t"] - lo <= c["t"] <= sp["t"] + 5 + hi), None)
            c["on_peak"] = hit["time"] if hit else None
        c["taken_10s"] = round(sum(per_s.get(int(c["t"]) + k, 0.0) for k in range(10)))
        c["time"] = _fmt_t(c["t"])
    out["spikes"] = spikes
    out["raid_cds"] = raid_cds
    out["heal_cds"] = [c for c in raid_cds if c["role"] == "Лекарь"]

    # Урон по рейду по 5-секундным отрезкам (без танков) и самые тяжёлые моменты
    by_ab_5 = defaultdict(Counter)
    for pid, hits in last_hits.items():
        if pid in tanks:
            continue
        for t, ab, a in hits:
            by_ab_5[int(t // 5)][ab] += a
    n5 = int(dur // 5) + 1
    timeline = []
    for b in range(n5):
        tot = sum(per_s.get(b * 5 + k, 0.0) for k in range(5))
        top = by_ab_5[b].most_common(1)
        timeline.append({"t": b * 5.0, "damage": round(tot), "ability": nm(top[0][0]) if top else None})
    out["damage_timeline"] = timeline
    total_nt = sum(x["damage"] for x in timeline) or 1
    heavy, used = [], set()
    for i in sorted(range(len(win)), key=lambda i: -win[i]):
        if len(heavy) == 5 or win[i] <= 0 or win[i] < 0.25 * max(win):
            break
        if any(abs(i - j) < 10 for j in used):
            continue
        used.add(i)
        main = Counter()
        for pid, hits in last_hits.items():
            if pid in tanks:
                continue
            for t, ab, a in hits:
                if i <= t < i + 5:
                    main[ab] += a
        if forever:
            hits = ((t, pid, ab) for pid, seq in last_hits.items() if pid not in tanks
                    for t, ab, _ in seq if i <= t < i + 5)
            cds = active_saves(hits, schools, spans, players, casts_by_save)
        else:
            cds = _uniq_cds([c for c in raid_cds if i - lo <= c["t"] <= i + 5 + hi])
        main_ids = [ab for ab, _ in main.most_common(2)]
        heavy.append({"t": float(i), "time": _fmt_t(i), "damage": round(win[i]), "share": round(win[i] / total_nt, 4),
                      "abilities": [nm(ab) for ab in main_ids],
                      "ability_urls": [mechanic_url(ab, site) for ab in main_ids],
                      "ability_id": main_ids[0] if main_ids else None,
                      **({"school": schools.get(main_ids[0])} if forever and main_ids else {}),
                      "cds": [f"{c['name']} ({c['player']})" for c in cds],
                      # для заметки MRT: кто, что и когда нажал (класс — для цвета имени)
                      "cd_list": [{"cd": c["name"], "player": c["player"], "id": c["id"], "t": round(c["t"], 1),
                                   "cls": (players.get(c["pid"]) or {}).get("cls", ""), "kind": _cd_kind(c)} for c in cds]})
    out["heaviest"] = sorted(heavy, key=lambda x: -x["damage"])

    # 3. Переключение на аддов
    shares = {pid: c["add"] / (c["add"] + c["boss"]) for pid, c in cast_tgt.items()
              if pid in players and players[pid]["role"] == "dps" and (c["add"] + c["boss"]) >= 20}
    med_add = median(shares.values()) if shares else 0.0
    out["adds"] = {"median": med_add, "low": []}
    if med_add >= 0.04:
        for pid, sh in shares.items():
            if sh < ADDS_LOW * med_add:
                out["adds"]["low"].append({"name": players[pid]["name"], "share": round(sh, 3)})
                issues[pid].append(("Адды", 3, f"По аддам {sh:.0%} кастов (медиана DPS рейда — {med_add:.0%})"))

    # 4. Пропущенные прерывания: каст врага прошёл, хотя эту способность в бою прерывали
    kickable = {int(ev.get("extraAbilityGameID")) for ev in raw.get("interrupts", [])
                if ev.get("type") == "interrupt" and ev.get("extraAbilityGameID")}
    missed = Counter()
    missed_t = defaultdict(list)
    for ev in raw.get("boss_casts", []):
        ab = int(ev.get("abilityGameID", 0))
        if ev.get("type") == "cast" and ab in kickable:
            missed[ab] += 1
            missed_t[ab].append(round(rel(ev), 3))
    out["missed_kicks"] = [{"name": nm(ab), "count": c, "times": [_fmt_t(t) for t in missed_t[ab][:6]],
                            "id": ab, "seconds": missed_t[ab]} for ab, c in missed.most_common()]

    # 5. Цепочка вайпа: первые смерти и что последовало
    chain = None
    real = [d for d in deaths if not d["wipe_tail"]]
    if real:
        t0 = real[0]["t"]
        after = [d for d in deaths if t0 < d["t"] <= t0 + 30]
        chain = {"steps": [f"{d['time']} {d['player']} — «{d['ability']}»" for d in real[:3]],
                 "followed_30s": len(after), "kill": kill}
    out["chain"] = chain

    # 6. Избегаемый урон по списку
    avoid = []
    if avoidable:
        for pid, per in taken.items():
            for ab, (d, h) in per.items():
                if _avoidable(ab, nm, avoidable):
                    avoid.append({"name": players[pid]["name"], "id": pid, "ability": nm(ab),
                                  "damage": round(d), "hits": h})
        avoid.sort(key=lambda x: -x["damage"])
        for a in avoid:
            if a["hits"] >= 3:
                issues[a["id"]].append(("Избегаемый урон", 4, f"«{a['ability']}»: {_n(a['hits'], 'попадание', 'попадания', 'попаданий')}, "
                                                              f"{a['damage'] / 1e6:.1f} млн урона".replace(".", ",")))
    out["avoidable"] = avoid[:15]

    # 7. Дебаффы на боссе
    bevs, src = [], defaultdict(set)
    f0_open: dict = {}
    for ev in sorted(raw.get("boss_debuffs") or [], key=lambda e: e["timestamp"]):
        ab, typ = int(ev.get("abilityGameID", 0)), ev.get("type")
        if typ == "applydebuff":
            f0_open.setdefault(ab, rel(ev))
            s_ = owner(int(ev.get("sourceID", -1)))
            if s_ in players:
                src[ab].add(players[s_]["name"])
        elif typ == "removedebuff" and ab in f0_open:
            bevs.append((ab, f0_open.pop(ab), rel(ev)))
    for ab, t in f0_open.items():
        bevs.append((ab, t, dur))
    up = defaultdict(list)
    for ab, a, b in bevs:
        up[ab].append((a, b))
    out["boss_debuffs"] = sorted(
        [{"name": nm(ab), "uptime": round(sum(b - a for a, b in merge_intervals(iv)) / dur, 4),
          "by": sorted(src.get(ab, set()))} for ab, iv in up.items() if src.get(ab)],
        key=lambda x: -x["uptime"])[:10]
    out["issues"] = issues
    return out


def _raid_brief(info, summary, issues, extras, deaths, kill) -> list[str]:
    """3–6 строк главного по рейду; подробности — в таблицах ниже."""
    out = []
    ch = extras.get("chain")
    if ch and not kill:
        out.append("Вайп начался с: " + " → ".join(ch["steps"])
                   + (f"; за 30 с после первой смерти погибло ещё {ch['followed_30s']}" if ch["followed_30s"] else ""))
    elif ch:
        out.append(f"Первая смерть: {ch['steps'][0]}")
    forever = extras.get("site") == "forever"
    hv = extras.get("heaviest") or []
    if hv:
        h = hv[0]
        mln = f"{h['damage'] / 1e6:.1f}".replace(".", ",")
        out.append(f"Больше всего урона рейд получил в {h['time']}: «{'», «'.join(h['abilities'])}» — "
                   f"{mln} млн за 5 с"
                   + (f"; кулдауны: {', '.join(h['cds'])}" if h["cds"] else "" if forever else "; рейдовых кулдаунов не было"))
    spikes = extras.get("spikes") or []
    unc = [s for s in spikes if not (set(s["covered_by"]) - set(s.get("covered_self") or []))]
    if forever and spikes:
        covered = sum(bool(s["covered_by"]) for s in spikes)
        detail = f"с активным личным сейвом — {covered}" if spikes[0]["coverage_known"] else "нет данных об аурах сейвов"
        out.append(f"Опасных эпизодов: {len(spikes)}, {detail}")
    elif spikes:
        out.append(f"Пики урона по рейду: {len(spikes)}, без рейдовых кулдаунов — {len(unc)}"
                   + (": " + ", ".join(f"{s['time']} «{s['ability']}»" for s in unc[:3]) if unc else ""))
    cds = extras.get("raid_cds") or []
    if cds and forever:
        out.append(f"Личных сейвов нажато: {len(cds)}")
    elif raid_cds := [c for c in cds if _cd_kind(c) == "raid"]:
        off = [c for c in raid_cds if not c["on_peak"]]
        out.append(f"Рейдовых кулдаунов нажато: {len(raid_cds)}"
                   + (f", вне пиков урона — {len(off)}: " + ", ".join(f"{c['name']} ({c['player']}, {c['time']})" for c in off[:3])
                      if off else ", все — на пики урона"))
    mk = extras.get("missed_kicks") or []
    kk = (extras.get("kicks") or {}).get("key")
    if kk:
        out.append(kk)
    elif mk:
        out.append("Пропущенные прерывания: " + ", ".join(f"«{m['name']}» ×{m['count']}" for m in mk[:3]))
    av = Counter()
    for a in extras.get("avoidable") or []:
        if a["hits"] >= 3:
            av[a["name"]] += a["hits"]
    if av:
        out.append("Больше всего избегаемого урона: " + ", ".join(f"{n} ({h})" for n, h in av.most_common(3)))
    c = extras.get("consumables")
    if c and (c.get("no_flask") or c.get("no_food") or c.get("no_potion")):
        parts = []
        if c.get("no_flask"):
            parts.append(f"без настоя: {len(c['no_flask'])}")
        if c.get("no_food"):
            parts.append(f"без еды: {len(c['no_food'])}")
        if c.get("no_potion"):
            parts.append(f"без боевого зелья: {len(c['no_potion'])}")
        who = sorted(set((c.get("no_flask") or []) + (c.get("no_food") or []) + (c.get("no_potion") or [])))
        out.append("Расходники — " + ", ".join(parts) + " — " + ", ".join(who[:5]) + ("…" if len(who) > 5 else ""))
    ad = extras.get("adds") or {}
    if ad.get("low"):
        out.append("Почти не били аддов: " + ", ".join(x["name"] for x in ad["low"][:4]))
    seen: set = set()
    top = [i for i in issues if i["severity"] >= 4 and not (i["player"] in seen or seen.add(i["player"]))][:3]
    if len(out) < 4 and top:
        out += [f"{i['player']}: {i['text']}" for i in top[:4 - len(out)]]
    return out[:6]
