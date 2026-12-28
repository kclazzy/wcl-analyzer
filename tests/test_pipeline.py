"""Сквозной тест без сети: фейковый клиент отвечает событиями в формате WCL API.

Запуск: python tests/test_pipeline.py
"""
from __future__ import annotations

import json
import random
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wcl_analyzer.collect import collect_reference, load_my_log  # noqa: E402
from wcl_analyzer.compare import compare  # noqa: E402
from wcl_analyzer.demo import my_policy, simulate, top_policy  # noqa: E402
from wcl_analyzer.excel_report import write_compare_workbook  # noqa: E402
from wcl_analyzer.logs import parse_report_url  # noqa: E402
from wcl_analyzer.reference import build_reference  # noqa: E402


class FakeClient:
    """Минимальная замена WCLClient: те же методы, данные из демо-симуляции."""

    def __init__(self):
        self.reports, self.raws, self.ranks = {}, {}, []
        self.requests_made = self.cache_hits = 0
        rng = random.Random(7)
        for i in range(30):
            dur = rng.uniform(250, 360)
            code = f"TOPREPORT{i:03d}"
            rep, fight, actor, raw = simulate(top_policy(rng, dur), dur, rng.uniform(691, 699), 100 + i,
                                              f"Top{i}", code, 1_788_000_000_000, (1, 2))
            self.reports[code], self.raws[code] = rep, raw
            total = sum(e["total"] for e in raw["dmg_table"]["entries"])
            self.ranks.append({"name": f"Top{i}", "amount": total / dur, "duration": dur * 1000,
                               "report": {"code": code, "fightID": 1, "startTime": 0}})
        self.ranks.sort(key=lambda r: -r["amount"])
        rep, fight, actor, raw = simulate(my_policy(rng), 305.0, 690, 999, "Me", "MYREPORT0001",
                                          1_788_000_000_000, (1, 3), with_damage_events=True)
        self.reports["MYREPORT0001"], self.raws["MYREPORT0001"] = rep, raw

    def report(self, code):
        return self.reports[code]

    def player_details(self, code, fight_id):
        a = self.reports[code]["masterData"]["actors"][0]
        return {"dps": [{"name": a["name"], "id": a["id"], "type": "Mage", "specs": [{"spec": "Frost"}]}]}

    def events(self, code, fight_id, start, end, data_type, source_id=None, target_id=None,
               hostility=None, include_resources=False):
        raw = self.raws[code]
        key = {"Casts": "boss_casts" if hostility == "Enemies" else "casts", "Buffs": "buffs",
               "Debuffs": "debuffs", "DamageTaken": "dmg_taken", "Deaths": "deaths",
               "CombatantInfo": "combatant", "DamageDone": "dmg_done"}[data_type]
        return raw.get(key, [])

    def damage_table(self, code, fight_id, source_id):
        return self.raws[code]["dmg_table"]

    def rankings(self, encounter_id, class_name, spec_name, difficulty, page=1, force=False, max_age_s=None):
        import time
        if force or not getattr(self, "_ranks_at", None):
            self._ranks_at = time.time()
        return {"name": "Демо-босс", "_fetched_at": self._ranks_at,
                "characterRankings": {"rankings": self.ranks[(page - 1) * 100: page * 100], "hasMorePages": False}}


def test_refresh():
    """Эталон сохраняется в список и обновляется принудительно."""
    import os
    import time
    from wcl_analyzer import settings
    from wcl_analyzer.api import Cache
    from wcl_analyzer.collect import refresh_refs
    tmp = Path(tempfile.mkdtemp())
    old = os.getcwd()
    os.chdir(tmp)
    try:
        client = FakeClient()
        client.cache = Cache(tmp / "wcl_cache.sqlite")
        collect_reference(client, 9999, "Mage", "Frost", 5, top_n=10, duration=300, log=lambda *_: None)
        refs = settings.list_refs(tmp / "wcl_cache.sqlite")
        assert len(refs) == 1 and refs[0]["n_logs"] == 10 and not refs[0]["stale"]
        first = refs[0]["collected_at"]
        time.sleep(0.05)
        assert refresh_refs(client, log=lambda *_: None) == 1
        assert settings.list_refs(tmp / "wcl_cache.sqlite")[0]["collected_at"] > first
        settings.save_user_prefs(tmp / "wcl_cache.sqlite", "local", ref_max_age_days=1)
        assert settings.user_prefs(tmp / "wcl_cache.sqlite", "local")["ref_max_age_days"] == 1
        assert settings.list_refs(tmp / "wcl_cache.sqlite", "someone-else") == []
        assert settings.load()["token"]
        print("OK эталоны: сохранение и обновление")
    finally:
        os.chdir(old)


def main():
    assert parse_report_url("https://www.warcraftlogs.com/reports/AbCd1234EfGh#fight=12&source=5") == \
        ("AbCd1234EfGh", "12", 5)
    assert parse_report_url("https://www.warcraftlogs.com/reports/AbCd1234EfGh") == ("AbCd1234EfGh", None, None)
    assert parse_report_url("AbCd1234EfGh")[0] == "AbCd1234EfGh"

    client = FakeClient()
    me = load_my_log(client, "https://www.warcraftlogs.com/reports/MYREPORT0001#fight=last&source=7")
    assert me.name == "Me" and me.spec == "Frost" and me.cls == "Mage"
    assert me.casts and me.dmg_timeline and me.ilvl

    tops, label = collect_reference(client, me.encounter_id, me.cls, me.spec, me.difficulty,
                                    top_n=25, duration=me.duration, log=lambda *_: None)
    assert "±" in label, label
    assert all(abs(t.duration - me.duration) / me.duration <= 0.2 for t in tops)

    ref = build_reference(tops, label=label)
    r = compare(me, ref)
    sections = {f.section for f in r.findings}
    for expected in ("Простой", "Кулдауны", "Бурст", "Защита", "Проки", "Зелья"):
        assert expected in sections, (expected, sections)
    assert len(r.top5) == 5 and r.plan
    out = Path(tempfile.gettempdir()) / "wcl_test_compare.xlsx"
    write_compare_workbook(r, out)
    assert out.exists() and out.stat().st_size > 20_000
    print(f"OK: {len(tops)} эталонных логов ({label}), {len(r.findings)} отличий, "
          f"надёжность {r.reliability['overall']}, отчёт {out}")


def test_gear_and_trinkets():
    from wcl_analyzer.demo import demo_logs
    from wcl_analyzer.logs import gear_slots
    tops, me = demo_logs()
    ref = build_reference(tops)
    r = compare(me, ref)
    assert ref.spells[443124].category == "trinket", "тринкет не распознан по иконке аксессуара"
    kinds = {b["name"]: b["kind"] for b in r.tables["burst"]}
    assert kinds["Застывший осколок"] == "Тринкет" and kinds["Стылая кровь"] == "Способность"
    assert kinds.get("Berserking") == "Расовая"
    g = r.tables["gear"]
    assert g["missing_enchants"] == ["Кольцо 2"] and g["missing_temp"] == ["Правая рука"], g["missing_enchants"]
    neck = next(x for x in g["rows"] if x["slot"] == 1)
    assert neck["few_gems"] and not neck["enchantable"]
    assert any(f.key == "gear:enchant" for f in r.findings)
    # Слоты рубашки и накидки и пустые слоты пропускаются; номер слота берётся из поля slot, если оно есть
    sl = gear_slots([{"id": 5, "slot": 3}, {"id": 0}, {"id": 7, "slot": 15, "permanentEnchant": 1, "temporaryEnchant": 2,
                                                       "gems": [{"id": 1}], "bonusIDs": [10, "11"]}])
    assert sl == [{"slot": 15, "id": 7, "ilvl": None, "enchant": 1, "enchant_name": None, "temp": 2, "gems": 1,
                   "name": None, "icon": None, "bonus": [10, 11]}], sl
    with tempfile.TemporaryDirectory() as d:
        from openpyxl import load_workbook
        wb = load_workbook(write_compare_workbook(r, Path(d) / "x.xlsx"))
        assert "Экипировка" in wb.sheetnames
    print("OK экипировка: зачарования и камни против топа, тип действий в окне бурста (тринкет/способность)")


def test_plan_no_duplicate_ability():
    from wcl_analyzer.raid_top import make_plan
    X = {"roster_cds": [{"pid": 1, "player": "Торвин", "name": "Ободряющий клич", "id": 97462, "cd": 180, "cls": "Warrior"},
                        {"pid": 2, "player": "Брам", "name": "Ободряющий клич", "id": 97462, "cd": 180, "cls": "Warrior"},
                        {"pid": 3, "player": "Элария", "name": "Божественный гимн", "id": 64843, "cd": 180, "cls": "Priest"}],
         "spikes": [{"t": 60, "peak_t": 62, "ability": "Волна", "ability_id": 5, "k": 1, "damage": 100, "deaths": 2},
                    {"t": 120, "peak_t": 122, "ability": "Волна", "ability_id": 5, "k": 2, "damage": 30}]}
    plan = make_plan(X, {}, [], {})
    assert [p["cd"] for p in plan[0]["picks"] if not p.get("extra")] == ["Божественный гимн", "Ободряющий клич"], plan[0]["picks"]
    # второй клич — на следующий пик (от другого воина), а не вдогонку первому
    first_warrior = next(p["player"] for p in plan[0]["picks"] if p["cd"] == "Ободряющий клич")
    assert plan[1]["picks"][0]["cd"] == "Ободряющий клич" and plan[1]["picks"][0]["player"] != first_warrior
    print("OK план сейвов: одна способность на пик не дублируется (два воина — клич на разные пики)")


def test_plan_long_fight():
    """Бой длиннее, чем у топа: сильные пики в конце, которых у топа нет, тоже получают сейвы."""
    from collections import Counter
    from wcl_analyzer.raid_top import make_plan
    X = {"roster_cds": [{"pid": 1, "player": "Торвин", "name": "Ободряющий клич", "id": 97462, "cd": 180, "cls": "Warrior"},
                        {"pid": 3, "player": "Элария", "name": "Божественный гимн", "id": 64843, "cd": 180, "cls": "Priest"},
                        {"pid": 4, "player": "Таргун", "name": "Тотем целительного потока", "id": 108280, "cd": 180, "cls": "Shaman"}],
         "spikes": [{"t": t, "peak_t": t + 2, "ability": "Волна", "ability_id": 5, "k": i + 1, "damage": 100}
                    for i, t in enumerate((60, 120, 200))]
                   + [{"t": t, "peak_t": t + 2, "ability": "Ярость", "ability_id": 6, "k": i + 1, "damage": 300}
                      for i, t in enumerate((400, 410))]}
    ref = {(5, i): {"cds": Counter({c: 5}), "n_cds": [1]} for i, c in ((1, 64843), (2, 108280), (3, 97462))}
    plan = make_plan(X, ref, [], {})
    late = [r for r in plan if r["mechanic"].startswith("«Ярость»")]
    assert all(r["picks"] and r["beyond_top"] for r in late), late
    assert all(r["picks"] for r in plan), [r["mechanic"] for r in plan if not r["picks"]]
    print("OK план сейвов: сильные пики в конце длинного боя (у топа их нет) тоже закрыты")


def test_plan_healer_cds():
    """Кулдауны лекарей на себя (Апофеоз, Перерождение…) — не в сейвах, а отдельным проходом на самые тяжёлые
    пики, отдельной заметкой MRT, с перезарядкой."""
    from wcl_analyzer.raid_top import make_plan, mrt_heal_note, mrt_note
    roster = [{"pid": 1, "player": "Элария", "name": "Божественный гимн", "id": 64843, "cd": 180, "cls": "Priest"},
              {"pid": 1, "player": "Элария", "name": "Апофеоз", "id": 200183, "cd": 120, "cls": "Priest"},
              {"pid": 2, "player": "Таргун", "name": "Перерождение", "id": 114052, "cd": 180, "cls": "Shaman"}]
    X = {"roster_cds": roster, "spikes": [{"t": t, "peak_t": t + 2, "ability": "Волна", "ability_id": 5, "k": i + 1, "damage": d}
                                         for i, (t, d) in enumerate(((30, 100), (90, 300), (200, 250)))]}
    plan = make_plan(X, {}, [], {})
    raid_cds = {p["cd"] for r in plan for p in r["picks"]}
    heal = [(r["mechanic"], p["cd"], p["t"]) for r in plan for p in r.get("heal_picks", [])]
    assert raid_cds == {"Божественный гимн"}, raid_cds                      # в сейвах — только рейдовый кулдаун
    assert {c for _, c, _ in heal} == {"Апофеоз", "Перерождение"}, heal
    apo = sorted(t for _, c, t in heal if c == "Апофеоз")
    assert all(b - a >= 120 for a, b in zip(apo, apo[1:])), apo             # перезарядка соблюдена
    assert any(m == "«Волна» №2" for m, _, _ in heal)                         # самый тяжёлый пик — с кулдауном лекаря
    note = mrt_heal_note(plan, "Демо")
    assert note.startswith("Кулдауны лекарей: Демо") and "{spell:200183}" in note
    one = mrt_note(plan, "Демо").split("\n")
    assert one[0] == "Сейвы: Демо" and any("{spell:200183}" in l for l in one) and any("{spell:64843}" in l for l in one), one
    heads = [l.split(" - ")[0] for l in one[1:]]
    assert len(heads) == len(set(heads)), one     # сейв и кулдаун лекаря на один пик в одно время — одной строкой
    # пик в самом начале 2-й фазы: нажатие лекаря за секунду до смены фазы — в той же строке, что и сейв (p2)
    X2 = {"roster_cds": roster, "spikes": [{"t": 111, "peak_t": 112, "ability": "Волна", "ability_id": 5, "k": 1,
                                            "damage": 300, "phase": 2}]}
    ph = [{"n": 1, "t": 0, "name": "Фаза 1"}, {"n": 2, "t": 111, "name": "Фаза 2"}]
    one2 = mrt_note(make_plan(X2, {}, [], {}, ph), "Б").split("\n")
    assert len(one2) == 2 and one2[1].startswith("{time:0:00,p2}") and "{spell:200183}" in one2[1], one2
    print("OK план: кулдауны лекарей — отдельным проходом, в общей заметке MRT вместе с сейвами")


def test_plan_longer_phase():
    """Ваша фаза длиннее, чем у топа: пики сопоставляются по фазе и номеру в фазе, а повторения сверх топа
    получают сейвы по образцу этой же способности у топа (какие кулдауны и сколько)."""
    from wcl_analyzer.raid_top import _aggregate, make_plan
    HYMN, TIDE, SHOUT, AMZ, DARK = 64843, 108280, 97462, 51052, 196718

    def sp(t, ph, k, cov=()):
        return {"t": t, "peak_t": t + 2, "ability": "Волна", "ability_id": 5, "k": k, "phase": ph, "phase_t": 0,
                "damage": 100, "covered_ids": list(cov)}
    # топ: в 1-й фазе 2 волны (по 1 кулдауну), во 2-й — 2 волны, на каждую 2 кулдауна
    top = [{"spikes": [sp(30, 1, 1, [SHOUT]), sp(90, 1, 2, [AMZ]), sp(150, 2, 3, [HYMN, TIDE]), sp(210, 2, 4, [HYMN, TIDE])]}
           for _ in range(3)]
    ref, ref_ph = _aggregate(top), _aggregate(top, by_phase=True)
    roster = [{"pid": i, "player": n, "name": nm, "id": cid, "cd": 60, "cls": ""}
              for i, (n, nm, cid) in enumerate((("Торвин", "Клич", SHOUT), ("Элария", "Гимн", HYMN), ("Таргун", "Тотем", TIDE),
                                               ("Морг", "Зона", AMZ), ("Илин", "Тьма", DARK)))]
    # ваш бой: 1-я фаза длиннее — 3 волны, 2-я — тоже 3
    X = {"roster_cds": roster, "spikes": [sp(30, 1, 1), sp(100, 1, 2), sp(170, 1, 3), sp(260, 2, 4), sp(340, 2, 5), sp(420, 2, 6)]}
    phases = [{"n": 1, "t": 0, "name": "Фаза 1"}, {"n": 2, "t": 240, "name": "Фаза 2"}]
    plan = {r["mechanic"]: r for r in make_plan(X, ref, [], {}, phases, ref_ph)}
    w3, w4, w6 = plan["«Волна» №3"], plan["«Волна» №4"], plan["«Волна» №6"]
    # №3 у вас ещё в 1-й фазе: образец — волны 1-й фазы (1 кулдаун), а не топовая №3 из 2-й фазы (2 кулдауна)
    assert w3["by_template"] and w3["need"] == 1, w3
    # №4 у вас — первая волна 2-й фазы: как у топа №3 — два кулдауна, гимн и тотем
    assert not w4["beyond_top"] and w4["need"] == 2 and {p["cd"] for p in w4["picks"] if not p.get("extra")} == {"Гимн", "Тотем"}, w4
    # №6 у топа нет (их 2-я фаза короче): по образцу 2-й фазы — тоже два кулдауна
    assert w6["by_template"] and w6["beyond_top"] and w6["need"] == 2 and len([p for p in w6["picks"] if not p.get("extra")]) == 2, w6
    print("OK план сейвов: фаза длиннее, чем у топа — сопоставление по фазе и образцу способности")


def test_plan_own_timings():
    """Сравнение с топом не двигает таймеры MRT: в заметку — только пики вашего боя по их времени.
    Пики топа после конца вашего боя — в плане с пометкой «по топу», в заметку не входят и не отнимают
    кулдауны у ваших пиков; пик топа, время которого (по вашим фазам) ваш бой прошёл тихо, — не в плане."""
    from wcl_analyzer.raid_top import compare_with_top, mrt_note
    HYMN = 64843

    def sp(t, ab, k, ph=1, pt=None, cov=()):
        return {"t": t, "peak_t": t + 2, "ability": f"М{ab}", "ability_id": ab, "k": k, "phase": ph,
                "phase_t": pt if pt is not None else t, "damage": 100, "covered_ids": list(cov), "time": f"{t}"}
    # топ: волна на 40 с, а во 2-й фазе (с 100 с) — «Удар» через 30 с от её начала и «Буря» через 100 с
    kills = [{"guild": "G", "duration": 320, "code": "X", "fight": 1,
              "cds": [{"id": HYMN, "name": "Гимн"}],
              "spikes": [sp(40, 5, 1, cov=[HYMN]), sp(130, 7, 1, ph=2, pt=30), sp(200, 8, 1, ph=2, pt=100)]} for _ in range(3)]
    # ваш бой: волна на 47 с (не на 40, как у топа), 2-я фаза с 60 с, бой кончился на 150 с
    R = {"info": {"duration_s": 150, "phases": [{"n": 1, "t": 0, "name": "Фаза 1"}, {"n": 2, "t": 60, "name": "Фаза 2"}]},
         "extras": {"spikes": [sp(47, 5, 1)], "raid_cds": [],
                    "roster_cds": [{"pid": 1, "player": "Элария", "name": "Гимн", "id": HYMN, "cd": 180, "cls": "Priest"},
                                   {"pid": 1, "player": "Элария", "name": "Апофеоз", "id": 200183, "cd": 120, "cls": "Priest"}]}}
    V = compare_with_top(R, kills)
    plan = {r["mechanic"]: r for r in V["plan"]}
    assert "«М7» №1" not in plan, plan.keys()            # у вас 2-я фаза с 60 с: 60+30=90 — бой это прошёл тихо
    wave, storm = plan["«М5» №1"], plan["«М8» №1"]
    assert not wave.get("after_end") and 42 <= wave["t"] <= 46 and wave["picks"][0]["cd"] == "Гимн", wave
    assert storm["after_end"] and not storm["picks"], storm  # гимн ушёл на ваш пик, а не на выдуманный топом
    note = mrt_note(V["plan"], "Б")
    assert "{spell:8}" not in note and "М8" not in note and "{spell:5}" in note, note
    print("OK план с топом: таймеры MRT — по вашему бою, пики «по топу» в заметку не входят")


def test_cache_prune():
    """Кэш WCL не растёт бесконечно: ответы сжаты, старые (3 недели) и лишние (сверх лимита) удаляются,
    записи прежних версий (текстом) дожимаются; другие таблицы (эталоны, настройки) не трогаются."""
    import json
    import sqlite3
    import tempfile
    import time
    from pathlib import Path
    from wcl_analyzer.api import Cache
    with tempfile.TemporaryDirectory() as d:
        c = Cache(Path(d) / "c.sqlite")
        c.db.execute("CREATE TABLE user_refs (x TEXT)"); c.db.execute("INSERT INTO user_refs VALUES ('мой эталон')")
        big = {"events": [{"t": i, "a": "Ледяная волна", "v": i * 3} for i in range(3000)]}
        c.put("new", "q", {}, big)
        assert c.get("new") == big
        # запись прежней версии: текст JSON, полный запрос
        c.db.execute("INSERT INTO api_cache (key, query, variables, response, fetched_at) VALUES (?,?,?,?,?)", ("old_text", "query{...}", "{}", json.dumps(big), time.time()))
        c.db.execute("INSERT INTO api_cache (key, query, variables, response, fetched_at) VALUES (?,?,?,?,?)", ("stale", "q", "{}", json.dumps(big), time.time() - 40 * 86400))
        c.db.commit()
        r = c.prune()
        assert r["removed"] == 1 and c.get("stale") is None and c.get("old_text") == big, r
        typ = c.db.execute("SELECT typeof(response) FROM api_cache WHERE key='old_text'").fetchone()[0]
        assert typ == "blob"
        raw = len(json.dumps(big))
        stored = c.db.execute("SELECT length(response) FROM api_cache WHERE key='new'").fetchone()[0]
        assert stored * 4 < raw, (stored, raw)            # сжато в разы
        for i in range(30):
            c.db.execute("INSERT INTO api_cache (key, query, variables, response, fetched_at) VALUES (?,?,?,?,?)", (f"k{i}", "", "{}", Cache._pack({"i": i, **big}), time.time() - 100 + i))
        c.db.commit()
        c.prune(max_mb=stored * 10 / 1048576)              # лимит ≈ 10 записей: остаются самые свежие
        keys = {k for (k,) in c.db.execute("SELECT key FROM api_cache")}
        assert "k29" in keys and "k0" not in keys and len(keys) <= 10, keys
        assert c.db.execute("SELECT x FROM user_refs").fetchone()[0] == "мой эталон"
        # нужная запись не удаляется, даже если скачана давно: чистка — по последнему использованию
        c.db.execute("INSERT INTO api_cache (key, query, variables, response, fetched_at, accessed_at) VALUES (?,?,?,?,?,?)",
                     ("used", "", "{}", "{}", time.time() - 40 * 86400, time.time()))
        c.db.commit()
        c.prune()
        assert c.get("used") == {}
        c.clear()
        assert c.info()["rows"] == 0 and c.db.execute("SELECT COUNT(*) FROM user_refs").fetchone()[0] == 1
    print("OK кэш WCL: сжатие, удаление старого (3 недели) и лишнего (лимит), эталоны не трогаются")


def test_wowhead_uses_requests():
    """Описание с Wowhead скачивается через requests (сертификаты certifi), как запросы к Warcraft Logs:
    в Android-приложении у urllib нет корневых сертификатов, и описания на телефоне не подтягивались."""
    from unittest import mock
    from wcl_analyzer import wowhead

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"name": "Волна", "tooltip": "<table><tr><td>x</td></tr></table><table><tr><td>Наносит урон всем.</td></tr></table>"}
    with mock.patch("requests.get", return_value=R()) as g, \
            mock.patch("urllib.request.urlopen", side_effect=AssertionError("urllib без сертификатов")):
        assert wowhead.fetch(4321) == {"name": "Волна", "desc": "Наносит урон всем."}
        assert "spell/4321" in g.call_args[0][0]
    print("OK Wowhead: описания скачиваются через requests с сертификатами — работает и на телефоне")


def test_burst_analysis():
    """Нанесение урона: героизм, бурсты DPS, Придание сил и окно уязвимости на боссе; сравнение с лучшими киллами:
    вторая волна бурстов у топа, бурст мимо героизма, бурст не нажат в окно; лист Excel; бурсты — не сейвы."""
    import io
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, talent_data=[], save_talents=False)
    B = R["extras"]["burst"]
    assert B["lust"]["caster"] == "Таргун" and B["lust"]["time"] == "0:01"
    hints = " | ".join(B["hints"])
    assert "Без главного бурста под героизм: Лиана" in hints, hints
    assert "Уязвимое ядро" in hints and "Лучшие киллы делают ещё волны бурстов рейдом: 2:21" in hints, hints
    assert "нажаты реже" in hints and "у лучших киллов этот спек" in hints, hints
    kinds = {e["kind"] for e in B["timeline"]}
    assert kinds >= {"lust", "external", "window", "burst"}, kinds
    assert any(e["kind"] == "external" and "Кассия" in e["what"] for e in B["timeline"])
    w = B["windows"][0]
    assert w["amp"] and w["t0"] == 140.0 and not w["hit"], w
    torvin = next(r for r in B["bursts"] if r["player"] == "Торвин")
    assert torvin["cds"][0]["name"] == "Безрассудство" and torvin["with_lust"]
    assert not any(c["id"] in (10060, 1719) for c in R["extras"]["raid_cds"]), "бурсты и Придание сил — не сейвы"
    assert any("Нанесение урона" in line for line in R["brief"]), R["brief"]
    with tempfile.TemporaryDirectory() as d:
        wb = load_workbook(write_raid_workbook(R, Path(d) / "r.xlsx"))
        assert "Нанесение урона" in wb.sheetnames
    print("OK нанесение урона: героизм, бурсты, окна на боссе, сравнение с лучшими киллами, лист Excel")


def test_burst_rules():
    """Правила вкладки «Нанесение урона»: лежавший игрок не «без бурста под героизм» и не «держал бурст»;
    «нажато / можно» — за время жизни; бурст без нажатия (бафф без каста) — «сам»; заряды; два героизма;
    окна на боссе — с обновлениями, висевшее до пулла, баффы босса, один дебафф на двух боссах — одно окно;
    «возможно» — только «получает больше урона», не оглушение и не «снижает урон»; механика из таблицы — наверняка;
    волны топа — по разным киллам и только до конца вашего боя; героизм — сравнение и по времени."""
    from wcl_analyzer import game_data, raid_burst as rb
    names = {1719: "Recklessness", 31884: "Avenging Wrath", 137639: "Storm, Earth, and Fire", 2825: "Bloodlust",
             7001: "Exposed Core", 7002: "Stunned", 7003: "Hardened Shell", 7004: "Weak Spot", 7005: "Glass Armor"}
    nm = lambda ab: names.get(ab, f"Spell {ab}")
    players = {1: {"name": "War", "role": "dps", "cls": "Warrior", "spec": "Fury"},
               2: {"name": "Pal", "role": "dps", "cls": "Paladin", "spec": "Retribution"},
               3: {"name": "Monk", "role": "dps", "cls": "Monk", "spec": "Windwalker"},
               4: {"name": "Sham", "role": "healer", "cls": "Shaman", "spec": "Restoration"},
               5: {"name": "Arms", "role": "dps", "cls": "Warrior", "spec": "Arms"}}
    ms = lambda t: int(t * 1000)
    cast = lambda t, src, ab, tgt=-1: {"timestamp": ms(t), "type": "cast", "sourceID": src, "targetID": tgt, "abilityGameID": ab}
    deb = lambda t, typ, ab, tgt=100, src=100: {"timestamp": ms(t), "type": typ, "sourceID": src, "targetID": tgt, "abilityGameID": ab}
    raw = {"fight": {"name": "Test Boss"},
           "casts": [cast(10, 4, 2825), cast(12, 4, 2825), cast(620, 4, 2825),     # героизм 0:10 и через 10 мин
                     cast(8, 1, 1719), cast(99, 1, 1719),                            # Fury: Recklessness
                     cast(5, 3, 137639), cast(6, 3, 137639),                         # SEF: 2 заряда подряд
                     cast(10, 5, 1719),                                              # Arms с бурстом Fury — не его
                     cast(400, 1, 6)],                                               # War встал (боевое воскрешение)
           "deaths": [{"timestamp": ms(200), "type": "death", "targetID": 1}, {"timestamp": ms(5), "type": "death", "targetID": 5}],
           "burst_buffs": [{"timestamp": ms(30), "type": "applybuff", "sourceID": 2, "targetID": 2, "abilityGameID": 31884},
                           {"timestamp": ms(80), "type": "applybuff", "sourceID": 2, "targetID": 2, "abilityGameID": 31884}],
           "boss_debuffs": [deb(300, "refreshdebuff", 7001), deb(310, "removedebuff", 7001),      # висело до пулла? нет: 0..310 — длинное
                            deb(100, "applydebuff", 7004), deb(100, "applydebuff", 7004, tgt=101),
                            deb(110, "removedebuff", 7004), deb(112, "removedebuff", 7004, tgt=101),
                            deb(150, "applydebuff", 7002), deb(160, "removedebuff", 7002),
                            deb(170, "applydebuff", 7004, src=1), deb(180, "removedebuff", 7004, src=1)],   # от игрока — не окно
           "boss_buffs": [deb(250, "applybuff", 7003), deb(262, "removebuff", 7003),
                          deb(500, "applybuff", 7005), deb(508, "removebuff", 7005)]}
    names[7004] = "Vulnerable Spot"
    phases = []
    import json as _json
    orig, orig_data = game_data.amp_windows, game_data._DATA
    game_data.amp_windows = lambda: [{"name": "Hardened Shell", "note": "снять щит"}]
    game_data._DATA = _json.loads(game_data.BUNDLED.read_text(encoding="utf-8"))   # таблица из сборки (в репозитории может быть старее)
    try:
        B = rb.burst_analysis(raw, players, lambda x: x, lambda ev: ev["timestamp"] / 1000, nm, 700.0, phases)
    finally:
        game_data.amp_windows, game_data._DATA = orig, orig_data
    rows = {r["player"]: r for r in B["bursts"]}
    assert [L["time"] for L in B["lusts"]] == ["0:10", "10:20"], B["lusts"]
    assert rows["War"]["with_lust"] is True and rows["Arms"]["with_lust"] is None, rows["Arms"]
    assert not rows["Arms"]["cds"], "бурст чужого спека не засчитан"
    war = rows["War"]["cds"][0]
    assert war["max_uses"] == 1 + int((700 - 200) // 90), war     # лежал 200–400 с
    monk = rows["Monk"]["cds"][0]
    assert monk["charges"] == 2 and monk["max_uses"] == 2 + int(700 // 90), monk
    pal = rows["Pal"]["cds"][0]
    assert pal["proc"] and pal["used"] == 2 and pal["max_uses"] is None and not pal["lazy"], pal
    W = {w["name"]: w for w in B["windows"]}
    assert "Exposed Core" in W and W["Exposed Core"]["t0"] == 0.0, W.keys()           # обновление без наложения — с пулла
    assert W["Vulnerable Spot"]["t1"] == 112.0 and sum(1 for w in B["windows"] if w["name"] == "Vulnerable Spot") == 1
    assert W["Vulnerable Spot"]["amp"] == "maybe" and W["Stunned"]["amp"] is None
    assert W["Hardened Shell"]["amp"] == "sure" and W["Hardened Shell"]["note"] == "снять щит"
    assert W["Glass Armor"]["amp"] is None
    assert "War" not in W["Hardened Shell"]["missed_ready"], "лежал — не «держал бурст»"
    assert rb.amp_text("Damage taken increased by 50%") and rb.amp_text("Урон, получаемый целью, увеличен на 20%")
    assert not rb.amp_text("Damage taken reduced by 90%") and not rb.amp_text("Оглушает цель") and not rb.amp_text("Shatter")
    tl_windows = [e for e in B["timeline"] if e["kind"] == "window"]
    assert {e["what"].split("»")[0] for e in tl_windows} == {"«Vulnerable Spot", "«Hardened Shell"}, tl_windows
    # волны лучших киллов: одна гильдия с тремя волнами рядом — не «большинство»; после конца боя — не считаем
    top = {"waves": [{"kill": 0, "t": [100, 110, 120]}, {"kill": 1, "t": [300]}, {"kill": 2, "t": [302, 800]},
                     {"kill": 3, "t": [800]}]}
    assert rb.compare_waves([], top, 700) == ("Лучшие киллы делают ещё волны бурстов рейдом: 5:01 — у вас в это время "
                                              "бурсты почти никто не жал"), rb.compare_waves([], top, 700)
    tl = {"lust": {"phase": 1, "n": 4, "of": 5, "time": "1:30", "phase_t": 90.0, "label": ""}}
    assert rb.compare_lust({"t": 10, "phase": 1, "phase_t": 10}, tl)[1]
    assert not rb.compare_lust({"t": 100, "phase": 1, "phase_t": 100}, tl)[1]
    from wcl_analyzer.raid import _brief_insert
    br = [f"line {i}" for i in range(6)] + ["Расходники — без еды: 1"]
    _brief_insert(br, "NEW", 5)
    assert len(br) == 7 and "NEW" in br and not any(x.startswith("Расходники") for x in br)
    br = [f"line {i}" for i in range(7)]
    _brief_insert(br, "NEW", 5)
    assert "NEW" not in br and br[-1] == "line 6", "важные строки не теряются молча"
    print("OK правила бурстов: смерти, заряды, «сам», два героизма, окна на боссе, волны и героизм топа, «Главное»")


def test_tank_analysis():
    """Танки: танкбастер найден (не ближний бой), прикрыт ли кулдауном танка или внешним сейвом, удар без кулдауна
    при откатанном кулдауне, сравнение с лучшими киллами, план и заметка MRT, лист Excel, строка в «Главном»;
    смерть танка от удара, бафф без каста, внешний сейв по баффу, ближний бой — не танкбастер."""
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    from wcl_analyzer import raid_tank as rt
    import json as _json
    from wcl_analyzer import game_data
    orig_data = game_data._DATA   # таблица из сборки: копия в репозитории может обновиться позже
    game_data._DATA = _json.loads(game_data.BUNDLED.read_text(encoding="utf-8"))
    try:
        _tank_checks(rt, run_raid, FakeRaidClient, DEMO_URL, tempfile, Path, load_workbook, write_raid_workbook)
    finally:
        game_data._DATA = orig_data


def _tank_checks(rt, run_raid, FakeRaidClient, DEMO_URL, tempfile, Path, load_workbook, write_raid_workbook):
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, talent_data=[], save_talents=False)
    T = R["extras"]["tank"]
    assert [b["name"] for b in T["busters"]] == ["Сокрушение"], T["busters"]
    b = T["busters"][0]
    assert (b["n"], b["covered"]) == (8, 5), b
    bare = [e for e in T["events"] if not e["covered"]]
    assert [(e["time"], e["tank"]) for e in bare] == [("1:45", "Гронвальд"), ("3:45", "Сайрена"), ("4:25", "Гронвальд")], bare
    assert bare[0]["ready"] == ["Ни шагу назад"] and bare[0]["held"] == ["Ни шагу назад"] and not bare[0]["bare"], bare[0]
    assert [e["time"] for e in T["events"] if e["bare"]] == ["3:45", "4:25"]   # 1:45 — держал под следующий удар
    gs = next(e for e in T["events"] if e["time"] == "5:05")
    assert gs["covered"] and gs["ext"][0]["from"] == "Элария", gs
    assert T["top"]["abilities"]["900001"]["share"] == 1.0
    hints = " | ".join(T["hints"])
    assert "у лучших киллов — 100%" in hints and "4:25 «Сокрушение», Гронвальд — Глухая оборона" in hints, hints
    assert "Антимагический панцирь" not in hints, "против физического удара магическая защита не предлагается"
    assert any("вкладке «Танки»" in x for x in R["brief"]), R["brief"]
    assert all(r["pick"] for r in T["plan"]) and "{spell:871}" in T["mrt"] and "→" in T["mrt"], T["mrt"]
    assert not any(c["id"] in (871, 55233, 47788) for c in R["extras"]["raid_cds"]), "кулдауны танков — не рейдовые сейвы"
    with tempfile.TemporaryDirectory() as d:
        wb = load_workbook(write_raid_workbook(R, Path(d) / "r.xlsx"))
        assert "Танки" in wb.sheetnames

    # Смерть танка от удара; кулдаун по баффу без каста; внешний сейв по баффу; ближний бой — не танкбастер
    ms = lambda t: int(t * 1000)
    players = {1: {"name": "Tank", "role": "tank", "cls": "Warrior", "spec": "Protection"},
               2: {"name": "Tank2", "role": "tank", "cls": "Paladin", "spec": "Protection"},
               3: {"name": "Disc", "role": "healer", "cls": "Priest", "spec": "Discipline"},
               4: {"name": "Dps", "role": "dps", "cls": "Mage", "spec": "Fire"}}
    hit = lambda t, tgt, ab, a: {"timestamp": ms(t), "type": "damage", "sourceID": 100, "targetID": tgt, "abilityGameID": ab, "amount": a}
    taken = [hit(t, 1, 1, 100_000) for t in range(0, 300, 2)]
    taken += [hit(30, 1, 5000, 900_000), hit(90, 2, 5000, 900_000), hit(150, 1, 5000, 900_000)]
    raw = {"fight": {"name": "X"}, "taken": taken,
           "casts": [{"timestamp": ms(149), "type": "cast", "sourceID": 2, "targetID": 2, "abilityGameID": 31850}],
           "tank_buffs": [{"timestamp": ms(29), "type": "applybuff", "sourceID": 1, "targetID": 1, "abilityGameID": 871},
                          {"timestamp": ms(37), "type": "removebuff", "sourceID": 1, "targetID": 1, "abilityGameID": 871},
                          {"timestamp": ms(89), "type": "applybuff", "sourceID": 3, "targetID": 2, "abilityGameID": 33206},
                          {"timestamp": ms(97), "type": "removebuff", "sourceID": 3, "targetID": 2, "abilityGameID": 33206}],
           "deaths": [{"timestamp": ms(151), "type": "death", "targetID": 1}]}
    deaths = [{"id": 1, "t": 151.0}]
    names = {1: "Melee", 5000: "Big Smash", 871: "Shield Wall", 33206: "Pain Suppression"}
    T = rt.tank_analysis(raw, players, lambda x: x, lambda ev: ev["timestamp"] / 1000, lambda ab: names.get(ab, f"Spell {ab}"),
                         300.0, [], deaths)
    assert [b["id"] for b in T["busters"]] == [5000], T["busters"]
    ev = {e["time"]: e for e in T["events"]}
    assert ev["0:30"]["covered"] and ev["0:30"]["own"][0]["id"] == 871
    assert ev["1:30"]["ext"] and ev["1:30"]["ext"][0]["from"] == "Disc"
    assert ev["2:30"]["died"] and not ev["2:30"]["covered"] and "Ни шагу назад" in ev["2:30"]["ready"], ev["2:30"]
    assert T["key"] and T["key"].startswith("Танк Tank умер от «Big Smash»"), T["key"]

    # Тики каждые 2,5 с не склеиваются в один огромный удар; снятие баффа без наложения — не «с начала боя»;
    # удар по двум танкам — две строки; два номера GoAK — один откат; заряды — по нажатиям; адды — не бастеры;
    # на Classic — без «был готов» и плана; план: крупные удары первыми, комбо — одним кулдауном
    def run(taken, casts=(), buffs=(), extra=None, site="www"):
        r = {"fight": {"name": "X"}, "taken": taken, "casts": list(casts), "tank_buffs": list(buffs), "deaths": [],
             "site": site, "report": {"masterData": {"actors": [{"id": 100, "subType": "Boss"}, {"id": 200, "subType": "NPC"}],
                                                     "abilities": [{"gameID": 5000, "type": "1"}, {"gameID": 6000, "type": "32"}]}},
             **(extra or {})}
        return rt.tank_analysis(r, players, lambda x: x, lambda ev: ev["timestamp"] / 1000,
                                lambda ab: names.get(ab, f"Spell {ab}"), 300.0, [], [])
    melee = [hit(t, 1, 1, 100_000) for t in range(0, 300, 2)]
    ticks = [hit(10 + 2.5 * i, 1, 7000, 150_000) for i in range(40)]
    assert not run(melee + ticks)["busters"], "тики не склеиваются в танкбастер"
    T = run(melee + [hit(50, 1, 5000, 900_000)],
            buffs=[{"timestamp": ms(200), "type": "removebuff", "sourceID": 1, "targetID": 1, "abilityGameID": 871}])
    assert not T["events"][0]["covered"], "снятие без наложения не растягивает бафф на весь бой"
    T = run(melee + [hit(50, 1, 5000, 900_000), hit(51, 2, 5000, 900_000)])
    assert sorted(e["tank"] for e in T["events"]) == ["Tank", "Tank2"]
    add = [{**hit(40 + 30 * i, 1, 8000, 900_000), "sourceID": 200} for i in range(5)]
    assert not run(melee + add)["busters"], "удары аддов — не танкбастеры"
    T = run(melee + [hit(50, 2, 5000, 900_000), hit(150, 2, 5000, 900_000)],
            casts=[{"timestamp": ms(49), "type": "cast", "sourceID": 2, "abilityGameID": 212641}])
    second = next(e for e in T["events"] if e["time"] == "2:30")
    assert "Защитник древних королей" not in second["ready"], "два номера GoAK — один откат"
    T = run(melee + [hit(50, 1, 6000, 900_000)])
    assert "Отражение заклинаний" not in T["events"][0]["ready"]   # 25 с — не «крупный» кулдаун
    T = run(melee + [hit(40, 1, 5000, 900_000), hit(70, 1, 5000, 900_000)],
            casts=[{"timestamp": ms(39), "type": "cast", "sourceID": 1, "abilityGameID": 871},
                   {"timestamp": ms(69), "type": "cast", "sourceID": 1, "abilityGameID": 871}])
    assert T["_eff"]["1:871"][1] == 2, "два нажатия Глухой обороны за 30 с — два заряда"
    T = run(melee + [hit(50, 1, 5000, 900_000)], site="classic")
    assert T["events"] and not T["events"][0]["ready"] and not T["plan"] and not T["mrt"]
    assert any("по основной игре" in h for h in T["hints"])
    T = run(melee + [hit(60, 1, 5000, 400_000), hit(120, 1, 5000, 1_500_000), hit(121.5, 1, 6000, 1_200_000)])
    first = {r["time"]: r for r in T["plan"]}
    assert first["2:00"]["pick"]["name"] == "Shield Wall" and first["2:02"]["why"] == "тот же кулдаун", T["plan"]
    assert first["1:00"]["pick"]["name"] == "Last Stand", "крупный удар — первым; меньшему — другой кулдаун"
    print("OK танки: танкбастеры, прикрыт ли удар, смерть от удара, лучшие киллы, план и заметка MRT, лист Excel; "
          "тики, адды, два танка, общий откат, заряды, школа урона, Classic")


def test_save_dir_full_path():
    """«Куда сохранять файлы» на компьютере: «Загрузки» — полным путём, выбранная папка — полным путём."""
    from pathlib import Path
    from wcl_analyzer import platform_support as ps
    d = ps.downloads_dir()
    assert isinstance(d, Path) and d.is_absolute() and d.name == "Downloads", d
    html = (Path(__file__).resolve().parents[1] / "wcl_analyzer" / "web" / "index.html").read_text(encoding="utf-8")
    assert "/api/pickdir" in html and "STATUS.downloads" in html and "Путь к папке (полностью)" in html
    print("OK папка сохранения: полный путь («Загрузки» по умолчанию, выбор — системным окном)")


def test_plan_press_times():
    """В строке MRT нет кулдауна, который к её времени не откатился: у нажатий с разным временем — разные строки;
    нажатие не раньше начала фазы пика, запас на смещение фазы — по фазе пика; совпадение кулдауна по названию —
    целиком и у своего класса/спека; кулдауны лекарей на себя не завышают число сейвов."""
    from wcl_analyzer import game_data
    from wcl_analyzer.raid_top import _aggregate, make_plan, mrt_note
    def sp(t, k, d=100, ph=None):
        return {"t": t, "peak_t": t + 2, "ability": "Волна", "ability_id": 5, "k": k, "damage": d, "phase": ph}
    roster = [{"pid": 1, "player": "Aa", "name": "Тотем духовной связи", "id": 98008, "cd": 180, "cls": "Shaman"},
              {"pid": 2, "player": "Bb", "name": "Ободряющий клич", "id": 97462, "cd": 180, "cls": "Warrior"}]
    # первый пик 0:10 — оба кулдауна; второй 3:12 — тотем откатится только к 3:08+, клич — к 3:07+
    plan = make_plan({"roster_cds": roster, "spikes": [sp(10, 1, 300), sp(192, 2, 300)]}, {}, [], {})
    for r in plan:
        for ln in (r.get("mrt_lines") or []):
            t_line = ln[0]
            for p in r["picks"]:
                if f"{{spell:{p['id']}}}" in ln[1]:
                    prev = [q for rr in plan if rr["t"] < r["t"] for q in rr["picks"] if q["id"] == p["id"]]
                    for q in prev:   # к времени строки кулдаун откатан
                        mm, ss = map(int, q["ready"].split(":")[:2]) if q["ready"].count(":") == 1 else (0, 0)
                        assert t_line >= mm * 60 + ss - 1 or t_line < r["t"] - 1, (ln, q)
    # фаза: пик в 2-й фазе через 1 с после её начала — нажатие не раньше начала фазы, строка p2
    ph = [{"n": 1, "t": 0, "name": "Ф1"}, {"n": 2, "t": 200, "name": "Ф2"}]
    pl = make_plan({"roster_cds": roster[1:], "spikes": [sp(18, 1, 300, 1), sp(201, 2, 300, 2)]}, {}, [], {}, ph)
    second = [r for r in pl if r["phase"] == 2][0]
    assert not second["picks"] or second["picks"][0]["at"] >= "3:20", second   # 180 + 10 запаса на смену фазы
    note = mrt_note(pl, "Б")
    assert "{time:0:00,p2}" not in note or not second["picks"], note
    # название кулдауна: целиком и у своего спека
    assert not game_data.name_known("Сумрак", "DemonHunter") and game_data.name_known("Мрак", "DemonHunter", "Havoc")
    assert not game_data.name_known("Перерождение", "Shaman", "Elemental")
    # кулдауны лекарей на себя не считаются в «сколько сейвов жмёт топ»
    top = [{"spikes": [{**sp(30, 1), "covered_ids": [64843, 200183, 33891]}]} for _ in range(3)]
    assert _aggregate(top)[(5, 1)]["n_cds"] == [1, 1, 1]
    print("OK план: у нажатий свои времена, фаза пика и запас на её смену, кулдауны по полному названию")


def test_roster_plan():
    """План по составу: экспорт WoWUtils Group Export (или список «Имя Класс Спек») + минуты боя → киллы топа
    ближе всего по длительности, план сейвов и одна заметка MRT; кулдауны-таланты — если их жмёт топ."""
    import io
    import json
    from openpyxl import load_workbook
    from wcl_analyzer import web
    from wcl_analyzer.raid_demo import ENCOUNTER, FakeRaidClient
    from wcl_analyzer.roster_plan import parse_roster, roster_cooldowns
    ex = {"version": "1.0", "metadata": {"exportedFrom": "Гильдия"}, "members": [
        {"displayName": n, "mainRole": r, "characters": [{"name": n, "realm": "X", "playerClass": c, "playerSpec": sp, "order": "a0"}]}
        for n, r, c, sp in (("Элария", "healer", "Priest", "Holy"), ("Таргун", "healer", "Shaman", "Restoration"),
                            ("Вейла", "healer", "Druid", "Restoration"), ("Торвин", "tank", "Warrior", "Protection"),
                            ("Морг", "melee", "Death Knight", "Unholy"), ("Хант", "ranged", "Hunter", "Beast Mastery"))]}
    pl, meta = parse_roster(json.dumps(ex, ensure_ascii=False))
    assert meta == {"source": "wowutils", "guild": "Гильдия"} and len(pl) == 6
    assert pl[4] == {"name": "Морг", "realm": "X", "cls": "DeathKnight", "spec": "Unholy", "role": "DPS"} and pl[0]["role"] == "Лекарь"
    # русские спеки, «Имя Спек Класс», тёзки с разных серверов
    ru, _ = parse_roster("Анна Жрец Послушание\nБорис Исцеление Шаман\nВера Друид Восстановление")
    assert [(p["spec"], p["role"]) for p in ru] == [("Discipline", "Лекарь"), ("Restoration", "Лекарь"), ("Restoration", "Лекарь")], ru
    twins = {"members": [{"displayName": "Foo", "characters": [{"name": "Foo", "realm": r, "playerClass": c, "playerSpec": sp}]}
                         for r, c, sp in (("Ravencrest", "Priest", "Holy"), ("Silvermoon", "Shaman", "Restoration"))]}
    tw, _ = parse_roster(json.dumps(twins))
    assert [p["name"] for p in tw] == ["Foo-Ravencrest", "Foo-Silvermoon"], tw
    assert {c["player"] for c in roster_cooldowns(tw, 300)} == {"Foo-Ravencrest", "Foo-Silvermoon"}
    pl2, _ = parse_roster("Элария Priest Holy\nМорг Рыцарь смерти Unholy\nмусор")
    assert [p["cls"] for p in pl2] == ["Priest", "DeathKnight"]
    # таланты: Апофеоз — только если его жмут лучшие гильдии
    assert "Апофеоз" not in {c["name"] for c in roster_cooldowns(pl2, 300)}
    assert "Апофеоз" in {c["name"] for c in roster_cooldowns(pl2, 300, {200183: 2}, 3)}
    try:
        parse_roster("{не json")
        raise AssertionError("ожидалась ошибка")
    except LookupError as e:
        assert "целиком" in str(e)

    orig = web.CLIENT_FACTORY
    web.CLIENT_FACTORY = lambda creds: FakeRaidClient()
    try:
        job = {"id": "rp1", "log": [], "progress": 0.0, "state": "running"}
        web._run_roster_plan(job, {"mode": "rosterplan", "encounter": str(ENCOUNTER), "difficulty": "5", "minutes": "5,2",
                                   "roster": json.dumps(ex, ensure_ascii=False)}, None, job["log"].append)
    finally:
        web.CLIENT_FACTORY = orig
    R = job["result"]
    assert R["mode"] == "rosterplan" and R["info"]["target"] == "5:12" and R["info"]["base"]["duration"] == "5:10", R["info"]
    assert R["plan"] and R["mrt"].startswith("Сейвы: ") and "{spell:" in R["mrt"]
    used = {p["player"] for r in R["plan"] for p in r["picks"] + r["heal_picks"]}
    assert used <= {p["name"] for p in pl}, used          # в плане — только игроки из состава
    assert "Сейвы" in R["mrt"] and len(R["kills"]) == 3
    names = load_workbook(io.BytesIO(job["xlsx"])).sheetnames
    assert names == ["План по составу"], names
    print("OK план по составу: экспорт WoWUtils + минуты → киллы топа по длительности, план и заметка MRT")


def test_fight_mode():
    """«Разобрать бой» — одна кнопка: рейд, затем ротация; первая часть доступна до конца разбора,
    нехватка лимита на ротации не теряет готовый рейд; Excel один на всё. Все боссы — сейвы + ротация по боссам."""
    import io
    from openpyxl import load_workbook
    from wcl_analyzer import web
    job = {"id": "fight1", "log": [], "progress": 0.0, "state": "running"}
    seen = {}
    orig_rot = web._run_raid_rotation

    def rot_spy(sj, params, creds, log):
        seen["partial"] = job.get("partial")      # во время ротации рейд уже отдан браузеру
        return orig_rot(sj, params, creds, log)
    web._run_raid_rotation = rot_spy
    try:
        web._run_fight(job, {"mode": "fight", "demo": True, "ref": "top10"}, None, job["log"].append)
    finally:
        web._run_raid_rotation = orig_rot
    R = job["result"]
    assert R["order"] == ["raid", "rot"] and set(R["parts"]) == {"raid", "rot"} and not R["errors"], R["order"]
    assert seen["partial"]["parts"].keys() == {"raid"} and seen["partial"]["pending"] == "rot"
    assert "partial" not in job and R["parts"]["rot"]["excel"] == R["excel"] == "/api/report/fight1"
    names = load_workbook(io.BytesIO(job["xlsx"])).sheetnames
    assert "Выжимка" in names and "Ротация рейда" in names, names   # один файл: листы рейда и ротации

    # кончился лимит на ротации — рейд остаётся, у ротации понятная причина
    def no_limit(sj, params, creds, log):
        from wcl_analyzer.api import WCLError
        raise WCLError("Закончился часовой лимит запросов Warcraft Logs для вашего ключа — разбор остановлен.")
    web._run_raid_rotation = no_limit
    try:
        job2 = {"id": "fight2", "log": [], "progress": 0.0, "state": "running"}
        web._run_fight(job2, {"mode": "fight", "demo": True, "ref": "top1"}, None, job2["log"].append)
    finally:
        web._run_raid_rotation = orig_rot
    assert set(job2["result"]["parts"]) == {"raid"} and "лимит" in job2["result"]["errors"]["rot"]
    assert job2.get("xlsx")
    # без ротации — только рейд
    job3 = {"id": "fight3", "log": [], "progress": 0.0, "state": "running"}
    web._run_fight(job3, {"mode": "fight", "demo": True, "ref": "none"}, None, job3["log"].append)
    assert job3["result"]["order"] == ["raid"] and "partial_v" not in job3

    # все боссы: сводка сейвов + полный разбор боя на каждого босса (как одиночный лог), затем ротация по боссам
    calls = []
    o_all = web._run_player_all

    def fake_all(sj, params, creds, log):
        calls.append(("pall", params.get("actor")))
        seen["partial4"] = job4.get("partial")
        sj["result"] = {"mode": "playerall", "info": {}, "bosses": [], "pending": [], "excel": "x"}
    web._run_player_all = fake_all
    try:
        job4 = {"id": "fight4", "log": [], "progress": 0.0, "state": "running"}
        # В старом APK есть экспорт босса, но нет экспорта сводной таблицы.
        from unittest.mock import patch
        from types import SimpleNamespace
        from wcl_analyzer.excel_raid import write_raid_workbook
        legacy = SimpleNamespace(write_raid_workbook=write_raid_workbook)
        with patch.dict(sys.modules, {"wcl_analyzer.excel_raid": legacy}):
            web._run_fight(job4, {"mode": "fight", "fight": "all", "demo": True, "actor": "all", "ref": "top1"}, None, job4["log"].append)
    finally:
        web._run_player_all = o_all
    R4 = job4["result"]
    assert calls == [("pall", "all")] and R4["order"] == ["b0", "pall"], (calls, R4["order"])
    b0 = R4["parts"]["b0"]
    assert R4["kinds"] == {"b0": "raid"} and R4["titles"]["b0"] == b0["info"]["boss"] and R4["info"]["code"]
    assert b0["brief"] and b0["extras"]["plan"], "у босса — тот же полный разбор, что у одиночного лога"
    assert seen["partial4"]["parts"].keys() == {"b0"} and seen["partial4"]["pending"] == "pall"
    assert "xlsx" in job4, job4["log"][-3:]
    workbook = load_workbook(io.BytesIO(job4["xlsx"]))
    names = workbook.sheetnames
    comparison = workbook["Игроки × боссы"]
    assert comparison.max_row >= len(b0["players"]) + 1
    assert "Зелья за бой" in [cell.value for row in comparison for cell in row]
    assert {"Процентиль WCL", "По экипировке", "Касты в минуту"} <= {c.value for row in comparison for c in row}
    assert "Урон рейда" in names
    assert b0["summary"]["incoming"]["total"] == sum(p["taken"] for p in b0["players"])
    assert any(n.startswith("1." + b0["info"]["boss"][:10]) and " — " in n for n in names), names
    print("OK «Разобрать бой»: рейд сразу, ротация следом, лимит не теряет готовое, один Excel, все боссы")


def test_top_progress():
    """«Топ прогресса»: первый килл в мире по рейтингу прогресса WCL, разбор без сравнения;
    закрытый лог первой гильдии — берётся следующая."""
    from wcl_analyzer import web
    from wcl_analyzer.raid_demo import CODE, DEMO_URL, FakeRaidClient

    class C(FakeRaidClient):
        def fight_rankings(self, enc, diff, metric="speed", **k):
            self.metric = metric
            fid = int([f for f in FakeRaidClient.report(self, CODE)["fights"] if f.get("encounterID")][-1]["id"])
            return [{"report": {"code": "PRIVATE00001", "fightID": 1}, "guild": {"name": "Закрытые"}},
                    {"report": {"code": CODE, "fightID": fid}, "guild": {"name": "Echo"},
                     "server": {"name": "Tarren Mill", "region": "EU"}}]
    cl = C()
    orig = web.CLIENT_FACTORY
    web.CLIENT_FACTORY = lambda creds: cl
    try:
        job = {"id": "tp", "log": [], "progress": 0.0, "state": "running"}
        web._run_top_progress(job, {"mode": "progress", "url": DEMO_URL}, None, job["log"].append)
    finally:
        web.CLIENT_FACTORY = orig
    R = job["result"]
    assert cl.metric == "progress", cl.metric
    assert R["info"]["top_progress"]["guild"] == "Echo" and R["info"]["top_progress"]["rank"] == 2, R["info"]["top_progress"]
    assert R["info"]["top_progress"]["skipped"] == [{"rank": 1, "guild": "Закрытые", "reason": "лог закрыт или удалён"}], \
        R["info"]["top_progress"]["skipped"]
    # закрыты все — понятная ошибка: какие места и почему, совет про эпохальную гонку
    class Closed(C):
        def fight_rankings(self, enc, diff, metric="speed", **k):
            return [{"report": {"code": f"PRIVATE0000{i}", "fightID": 1}, "guild": {"name": f"Г{i}"}} for i in range(1, 9)]
    clc = Closed()
    web.CLIENT_FACTORY = lambda creds: clc
    try:
        jobc = {"id": "tpc", "log": [], "progress": 0.0, "state": "running"}
        web._run_top_progress(jobc, {"mode": "progress", "url": DEMO_URL}, None, jobc["log"].append)
        raise AssertionError("ожидалась ошибка")
    except LookupError as e:
        msg = str(e)
    finally:
        web.CLIENT_FACTORY = orig
    assert "проверено мест: 6" in msg and "1-е место — Г1: лог закрыт или удалён" in msg, msg
    assert R["extras"].get("vs_top") is None and job.get("xlsx")       # без сравнения, Excel есть
    # такты канала — одно нажатие; второе нажатие через полторы минуты — отдельное
    from wcl_analyzer.raid import heaviest_mrt, merge_cd_ticks
    ticks = [{"t": 43.0 + i, "name": "Tranquility", "pid": 7, "id": 740} for i in range(8)] + \
            [{"t": 140.0, "name": "Tranquility", "pid": 7, "id": 740}, {"t": 44.0, "name": "Divine Hymn", "pid": 8, "id": 64843}]
    assert [(c["name"], c["t"]) for c in merge_cd_ticks(ticks)] == [("Tranquility", 43.0), ("Divine Hymn", 44.0), ("Tranquility", 140.0)]
    # в «нажатые рейдовые кулдауны» не попадают тринкеты и защита на себя / перемещение / сейвы на одну цель
    from wcl_analyzer.raid import NOT_RAID_CD_RE, _trinket_check
    assert all(NOT_RAID_CD_RE.search(n) for n in ("Astral Shift", "Spiritwalker's Grace", "Wind Rush Totem", "Lay on Hands", "Возложение рук"))
    assert not any(NOT_RAID_CD_RE.search(n) for n in ("Tranquility", "Divine Hymn", "Revival", "Rewind", "Божественный гимн"))
    raw = {"report": {"masterData": {"abilities": [{"gameID": 1, "name": "Soulcoiler Ritual Vessel", "icon": "inv_vessel"},
                                                   {"gameID": 2, "name": "Tranquility", "icon": "spell_tranq"}]}},
           "details": {"healers": [{"id": 7, "combatantInfo": {"gear": [{"slot": 12, "id": 99, "icon": "inv_vessel", "name": "Soulcoiler Ritual Vessel"}]}}]}}
    chk = _trinket_check(raw)
    assert chk(7, 1) and not chk(7, 2) and not chk(8, 1)
    # заметка: одна, строки по времени; в строке сначала рейдовые кулдауны, затем лекарей
    hv = [{"t": 90, "abilities": ["Волна"], "ability_id": 5, "cd_list": [
              {"cd": "Апофеоз", "player": "Б", "id": 200183, "t": 88, "cls": "Priest", "kind": "heal"},
              {"cd": "Тотем", "player": "В", "id": 108280, "t": 89, "cls": "Shaman", "kind": "raid"}]},
          {"t": 30, "abilities": ["Удар"], "ability_id": 6, "cd_list": [
              {"cd": "Тотем", "player": "А", "id": 108280, "t": 28, "cls": "Shaman", "kind": "raid"}]}]
    note = [x["mrt"] for x in heaviest_mrt(hv, [])]
    # один список по времени; у кулдауна лекаря своё время (1:28), у рейдового — своё (1:29)
    assert len(note) == 3 and note[0].startswith("{time:0:28}") and note[1].startswith("{time:1:28}"), note
    assert "{spell:200183}" in note[1] and note[2].startswith("{time:1:29}") and "{spell:108280}" in note[2], note
    # окна соседних моментов перекрываются — одно нажатие только в одной строке, у ближайшего момента
    press = {"cd": "Гимн", "player": "Б", "id": 64843, "t": 100, "cls": "Priest", "kind": "raid"}
    note = [x["mrt"] for x in heaviest_mrt([
        {"t": 104, "abilities": ["Волна"], "ability_id": 5, "cd_list": [press]},
        {"t": 92, "abilities": ["Удар"], "ability_id": 6, "cd_list": [press, {"cd": "Тотем", "player": "А", "id": 108280, "t": 91, "cls": "Shaman", "kind": "raid"}]}], [])]
    assert sum(x.count("{spell:64843}") for x in note) == 1 and note[1].startswith("{time:1:40}"), note
    # заметка MRT по самым тяжёлым моментам: их нажатия, без повторов способности в строке
    assert R["extras"]["heaviest_mrt"] and all(x["mrt"].startswith("{time:") for x in R["extras"]["heaviest_mrt"])
    for h in R["extras"]["heaviest"]:
        assert len(h["cds"]) == len(set(h["cds"])), h["cds"]

    # все боссы отчёта: вкладка на босса, второй босс упёрся в лимит — первый остаётся, у второго «Продолжить»
    import copy
    rep = copy.deepcopy(cl.report(CODE))
    boss_f = [f for f in rep["fights"] if f.get("encounterID")]
    extra = {**copy.deepcopy(boss_f[-1]), "id": 999, "encounterID": int(boss_f[-1]["encounterID"]) + 1, "name": "Второй босс",
             "startTime": float(boss_f[-1].get("startTime") or 0) + 1}
    rep["fights"].append(extra)

    class C2(C):
        def report(self, code):
            return rep if code == CODE else super().report(code)

        def fight_rankings(self, enc, diff, metric="speed", **k):
            if enc == extra["encounterID"]:
                from wcl_analyzer.api import WCLError
                raise WCLError("Закончился часовой лимит запросов Warcraft Logs для вашего ключа — разбор остановлен.")
            return super().fight_rankings(enc, diff, metric, **k)
    cl2 = C2()
    web.CLIENT_FACTORY = lambda creds: cl2
    try:
        job = {"id": "tpa", "log": [], "progress": 0.0, "state": "running"}
        web._run_top_progress(job, {"mode": "progress", "url": DEMO_URL, "fight": "all"}, None, job["log"].append)
    finally:
        web.CLIENT_FACTORY = orig
    R2 = job["result"]
    assert R2["variant"] == "progress_all" and R2["order"] == ["b0", "b1"] and list(R2["parts"]) == ["b0"], R2["order"]
    assert "лимит" in R2["errors"]["b1"] and R2["params"]["mode"] == "progress" and job.get("xlsx")
    assert R2["parts"]["b0"]["info"]["top_progress"]["guild"] == "Echo"
    # героик и обычный: рейтинга прогресса нет — самый ранний по дате килл среди страниц рейтинга киллов
    class Heroic:
        calls = []

        def fight_rankings(self, enc, diff, metric="speed", page=1, **k):
            self.calls.append((metric, page))
            if page > 1:
                return []
            return [{"report": {"code": "FAST0000001", "fightID": 3}, "guild": {"name": "Быстрые"}, "startTime": 1_700_000_900_000},
                    {"report": {"code": "FIRST000001", "fightID": 7}, "guild": {"name": "Первые"}, "startTime": 1_700_000_000_000}]
    hc = Heroic()
    cands = web._progress_cands(hc, 3001, 4)
    assert cands[0]["guild"] == "Первые" and cands[0]["basis"] == "first_kill" and cands[0]["rank"] == 1, cands
    assert all(m == "speed" for m, _ in hc.calls), hc.calls       # рейтинг прогресса для героика не спрашиваем
    # без лога: рейд, сложность и босс выбраны в списке (рейды текущего дополнения из Warcraft Logs)
    from wcl_analyzer.api import WCLClient
    zones_raw = {"worldData": {"zones": [
        {"id": 50, "name": "Старый рейд", "frozen": True, "expansion": {"id": 10}, "difficulties": [{"id": 5}], "encounters": [{"id": 1, "name": "A"}]},
        {"id": 60, "name": "М+ сезон", "frozen": False, "expansion": {"id": 11}, "difficulties": [{"id": 10}], "encounters": [{"id": 2, "name": "D"}]},
        {"id": 61, "name": "The Venomous Abyss", "frozen": False, "expansion": {"id": 11},
         "difficulties": [{"id": 1}, {"id": 3}, {"id": 4}, {"id": 5}], "encounters": [{"id": 3001, "name": "Sszorak"}, {"id": 3002, "name": "Ula'tek"}]},
        {"id": 59, "name": "Прошлый сезон", "frozen": True, "expansion": {"id": 11}, "difficulties": [{"id": 4}, {"id": 5}], "encounters": [{"id": 9, "name": "X"}]}]}}
    fake = type("Q", (), {"query": lambda self, q, v=None, **k: zones_raw})()
    zs = WCLClient.raid_zones(fake)
    assert [z["name"] for z in zs] == ["The Venomous Abyss", "Прошлый сезон"], zs     # М+ и прошлое дополнение — нет
    assert [d["id"] for d in zs[0]["difficulties"]] == [3, 4, 5] and len(zs[0]["encounters"]) == 2

    zs_all = WCLClient.raid_zones(fake, all_expansions=True)
    assert [z["name"] for z in zs_all] == ["The Venomous Abyss", "Прошлый сезон", "Старый рейд"], zs_all   # все дополнения

    class C3(C):
        def raid_zones(self, **k):
            return zs
    cl3 = C3()
    web.CLIENT_FACTORY = lambda creds: cl3
    try:
        job = {"id": "tpz1", "log": [], "progress": 0.0, "state": "running"}
        web._run_top_progress(job, {"mode": "progress", "zone": 61, "difficulty": "5", "encounter": "3001"}, None, job["log"].append)
        one = job["result"]
        job = {"id": "tpz2", "log": [], "progress": 0.0, "state": "running"}
        web._run_top_progress(job, {"mode": "progress", "zone": 61, "difficulty": "5", "encounter": "all"}, None, job["log"].append)
        allz = job["result"]
    finally:
        web.CLIENT_FACTORY = orig
    assert one["info"]["top_progress"]["guild"] == "Echo" and one["mode"] == "raid"
    assert allz["variant"] == "progress_all" and allz["order"] == ["b0", "b1"] and allz["info"]["boss"] == "The Venomous Abyss"
    assert allz["titles"] == {"b0": "Sszorak", "b1": "Ula'tek"} and allz["params"]["zone"] == 61
    print("OK топ прогресса: первый килл по рейтингу прогресса, закрытый лог — следующая гильдия, без сравнения; "
          "все боссы — вкладка на босса; заметка MRT по тяжёлым моментам")


def test_game_versions():
    """Любая версия игры: Classic, Classic Anniversary, SoD, Classic Era — свой сайт и API Warcraft Logs, ключ общий;
    версия — по ссылке на отчёт или из списка; кэш у версий свой; ссылки на бои — на сайт версии;
    список рейдов — свежий с Warcraft Logs (без кэша) и со всеми дополнениями."""
    from wcl_analyzer import web
    from wcl_analyzer.api import Cache, WCLClient
    from wcl_analyzer.config import site_of_url
    assert site_of_url("https://classic.warcraftlogs.com/reports/AbCdEfGh1234") == "classic"
    assert site_of_url("https://ru.classic.warcraftlogs.com/reports/AbCdEfGh1234") == "classic"
    assert site_of_url("https://sod.warcraftlogs.com/reports/x") == "sod" and site_of_url("https://ru.warcraftlogs.com/reports/x") == "www"
    assert web.job_site({"site": "vanilla"}) == "vanilla" and web.job_site({"url": "https://fresh.warcraftlogs.com/reports/X"}) == "fresh"
    assert web.job_site({"site": "evil.example"}) == "www"
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        cl = WCLClient("id", "secret", Cache(Path(d) / "c.sqlite"), verbose=False)
        sod = cl.for_site("sod")
        assert sod.api_url == "https://sod.warcraftlogs.com/api/v2/client" and cl.api_url == "https://www.warcraftlogs.com/api/v2/client"
        assert sod._key("q", {"a": 1}) != cl._key("q", {"a": 1}), "у версий игры — свой кэш"
        assert cl.for_site("www") is cl and sod._tokens is cl._tokens
        posted = []

        class R:
            status_code = 200
            headers = {}
            def json(self):
                return {"access_token": "T", "expires_in": 3600, "data": {"reportData": {"report": {"code": "X", "fights": []}}}}
        sod.session = type("S", (), {"post": lambda self, url, **k: posted.append(url) or R()})()
        rep = sod.report("X")
        assert rep["_site_url"] == "https://sod.warcraftlogs.com", rep
        assert posted == ["https://sod.warcraftlogs.com/oauth/token", "https://sod.warcraftlogs.com/api/v2/client"], posted
        # «Топ прогресса» на Classic: ссылки на бои — на сайт версии
        calls = []

        class Q:
            site_url = "https://classic.warcraftlogs.com"
            def fight_rankings(self, enc, diff, metric="speed", page=1, max_age_s=None):
                calls.append(max_age_s)
                return [{"report": {"code": "CLASSIC00001", "fightID": 2}, "guild": {"name": "G"}}]
        c = web._progress_cands(Q(), 1, 4)
        assert c[0]["url"].startswith("https://classic.warcraftlogs.com/reports/") and all(a == 600 for a in calls), (c, calls)
    # ссылка важнее выбора в списке; сложность с размером рейда; размер — в рейтинг; эталоны версий не путаются
    assert web.job_site({"site": "www", "url": "https://classic.warcraftlogs.com/reports/X"}) == "classic"
    assert web.diff_size("4:25") == (4, 25) and web.diff_size("5") == (5, None) and web.diff_size("x:99") == (5, None)
    got = {}

    class Q2(Q):
        def fight_rankings(self, enc, diff, metric="speed", page=1, max_age_s=None, size=None):
            got["size"] = size
            return []
    web._progress_cands(Q2(), 1, 4, 25)
    assert got["size"] == 25
    from wcl_analyzer import settings
    assert settings.ref_key(1, "Mage", "Fire", 3, 10) == "1:Mage:Fire:3:10"
    assert settings.ref_key(1, "Mage", "Fire", 3, 10, "sod") == "1:Mage:Fire:3:10:sod"
    from wcl_analyzer.api import pick_raid_zones
    zs = pick_raid_zones([{"id": 1, "name": "Raid (Beta)", "expansion": {"id": 12}, "difficulties": [{"id": 5}], "encounters": [{"id": 1, "name": "A"}]},
                          {"id": 2, "name": "Real Raid", "expansion": {"id": 11}, "difficulties": [{"id": 3, "sizes": [10, 25]}], "encounters": [{"id": 2, "name": "B"}]}])
    assert [z["name"] for z in zs] == ["Real Raid"] and zs[0]["difficulties"][0]["sizes"] == [10, 25], zs
    html = (Path(__file__).resolve().parents[1] / "wcl_analyzer" / "web" / "index.html").read_text(encoding="utf-8")
    src = (Path(__file__).resolve().parents[1] / "wcl_analyzer" / "web.py").read_text(encoding="utf-8")
    assert '"site": job.get("site")' in src, "«Продолжить» в топе прогресса помнит версию игры"
    assert 'id="tpSite"' in html and 'id="rpSite"' in html and 'api("/api/zones", {site})' in html
    print("OK версии игры: Classic, SoD и др. — свой сайт и API, ключ общий, свежий список рейдов")


def test_player_all_bosses():
    """Игрок на всех боссах: эталон топ-1; не хватило лимита — оставшиеся боссы в «pending», потом «Продолжить»."""
    import copy
    from wcl_analyzer import web
    client = FakeClient()
    rep = client.reports["MYREPORT0001"]
    f1 = rep["fights"][0]
    f2 = {**copy.deepcopy(f1), "id": 2, "encounterID": int(f1.get("encounterID") or 1) + 1, "name": "Второй босс"}
    f3 = {**copy.deepcopy(f1), "id": 3, "encounterID": int(f1.get("encounterID") or 1) + 2, "name": "Третий босс"}
    rep["fights"] = [f1, f2, f3]
    points = iter([1000])   # перед первым разбором — 1000, после него и дальше — 30: второму не хватит
    client.points_left = lambda: next(points, 30)
    client.rate_limit = lambda: {"pointsResetIn": 1500}
    web.CLIENT_FACTORY = lambda creds: client
    # в тестовом клиенте логи топа есть только для первого босса — для остальных берём тот же эталон
    orig_ref, cache = web._player_ref, {}

    def ref_any_boss(client_, me, difficulty, params_, log, meta):
        assert params_["ref"] == "top1" and params_["mythic"] is False
        if "r" not in cache:
            cache["r"] = orig_ref(client_, me, difficulty, params_, log, meta)
        return cache["r"]
    web._player_ref = ref_any_boss
    job = {"id": "t" * 32, "progress": 0.0}
    params = {"url": "https://www.warcraftlogs.com/reports/MYREPORT0001", "mode": "allbosses", "actor": "7"}
    web._run_player_all(job, params, None, lambda *_: None)
    R = job["result"]
    assert R["mode"] == "playerall" and len(R["bosses"]) == 1 and R["bosses"][0]["detail"]["info"]["ref_n"] == 1, R["bosses"]
    assert [(p["fight_id"], p["actor"]) for p in R["pending"]] == [(2, 7), (3, 7)] and R["reset_in"] == 1500, R["pending"]
    assert job["xlsx"][:2] == b"PK"
    # «Продолжить»: только оставшиеся боссы, краткие строки уже разобранных — для общего Excel
    client.points_left = lambda: 1000
    job2 = {"id": "u" * 32, "progress": 0.0}
    prev = [{k: R["bosses"][0][k] for k in ("boss", "difficulty", "kill", "dps", "ref_dps", "actions")}]
    web._run_player_all(job2, {**params, "units": [[p["fight_id"], p["actor"]] for p in R["pending"]], "prev": prev},
                        None, lambda *_: None)
    R2 = job2["result"]
    assert [b["fight_id"] for b in R2["bosses"]] == [2, 3] and not R2["pending"], (R2["bosses"], R2["pending"])
    # «Все игроки»: DPS каждого боя на каждом боссе
    client.report_rankings = lambda code, fid: {"data": [{"roles": {"dps": {"characters": [
        {"name": "Me", "rankPercent": 40 + fid, "bracketPercent": 50 + fid}]}}}]}
    job3 = {"id": "v" * 32, "progress": 0.0}
    web._run_player_all(job3, {**params, "actor": "all"}, None, lambda *_: None)
    R3 = job3["result"]
    assert R3["everyone"] and len(R3["bosses"]) == 3 and {b["player"] for b in R3["bosses"]} == {"Me"}, R3["bosses"]
    assert sorted(b["ilvl_pct"] for b in R3["bosses"]) == [51, 52, 53], [b.get("ilvl_pct") for b in R3["bosses"]]
    web._player_ref = orig_ref
    print("OK игрок на всех боссах: топ-1, остановка по лимиту WCL и продолжение с оставшихся")


def test_shared_fight_data():
    """Много игроков одного боя: общие данные боя (смерти, касты босса, экипировка, дебаффы на боссе)
    качаются один раз, а не для каждого игрока; без событий урона — меньше запросов."""
    from collections import Counter
    from wcl_analyzer.collect import shared_cache
    client = FakeClient()
    calls = Counter()
    orig = client.events

    def counting(code, fight_id, start, end, data_type, **kw):
        calls[(data_type, kw.get("hostility"))] += 1
        return orig(code, fight_id, start, end, data_type, **kw)
    client.events = counting
    url = "https://www.warcraftlogs.com/reports/MYREPORT0001"
    shared = shared_cache(client)
    a = load_my_log(client, url, None, actor_id=7, shared=shared, damage_events=False)
    b = load_my_log(client, url, None, actor_id=7, shared=shared, damage_events=False)
    assert calls[("Deaths", None)] == 1 and calls[("CombatantInfo", None)] == 1 and calls[("Casts", "Enemies")] == 1, calls
    assert calls[("DamageDone", None)] == 0 and calls[("Casts", None)] == 2, calls
    assert a.gear and a.boss_positions and a.casts and b.casts and not a.dmg_timeline
    print("OK общие данные боя — один раз на всех игроков, без событий урона в облегчённом режиме")


def test_cache_reuse_between_modes():
    """«Разобрать всех боссов» (без событий урона) → «Разбор ротации рейда» / «Разобрать игрока»:
    основной запрос игрока и общие данные боя одинаковы — повторно скачиваются только события урона."""
    import json as _json
    from wcl_analyzer.collect import shared_cache
    client = FakeClient()
    seen, new = set(), []

    def em(code, fid, s, e, specs, tables=None):
        key = _json.dumps([fid, specs, tables or {}], sort_keys=True)
        if key not in seen:
            seen.add(key)
            new.append(sorted(specs))
        raw = client.raws[code]
        m = {"Casts": "casts", "Buffs": "buffs", "Debuffs": "debuffs", "Resources": "resources",
             "DamageTaken": "dmg_taken", "Deaths": "deaths", "CombatantInfo": "combatant", "DamageDone": "dmg_done"}
        out = {k: raw.get("boss_casts" if v.get("hostility") == "Enemies" and v["data_type"] == "Casts"
                          else m[v["data_type"]], []) for k, v in specs.items()}
        out.update({k: raw["dmg_table"] for k in (tables or {})})
        return out
    client.events_multi = em
    url = "https://www.warcraftlogs.com/reports/MYREPORT0001"
    load_my_log(client, url, None, actor_id=7, shared=shared_cache(client), damage_events=False)   # все боссы
    first = len(new)
    load_my_log(client, url, None, actor_id=7, shared=shared_cache(client))                        # ротация рейда
    assert new[first:] == [["dmg_done"]], new[first:]
    load_my_log(client, url, None, actor_id=7)                                                     # разобрать игрока
    assert len(new) == first + 1, new[first:]
    print("OK кэш между режимами: после «всех боссов» ротация и разбор игрока докачивают только события урона")


def test_guides():
    """Гайды Mythic Trap лежат в программе: способность → страница босса своей сложности; без совпадения — None."""
    from wcl_analyzer import guides
    assert "/nekzali-the-soulcoiler/mythic" in guides.link(1284034, None, 5)
    assert "/nekzali-the-soulcoiler/heroic" in guides.link(None, "Uncoiled Rage", 4)
    assert "/mythic" in guides.link(1293212, None, 4)      # только на эпохальной — ведём туда
    assert guides.link(None, "Ледяная волна", 5) is None and guides.link(42, "Fireball", 5) is None
    assert sum(1 for r, _ in guides.bosses() if r["slug"] == "venomous-abyss") >= 10
    g = guides.find(None, "Venomous Surge", 4, "Sszorak")
    assert g and g["url"] and (g["video"] is None or g["video"].endswith(".mp4")), g
    # краткое описание: русское название и описание (Wowhead), тип и совет Mythic Trap — по-русски
    g = guides.find(None, "Ядовитый поток", 4, "Ссзорак")   # лог с русской локалью — по русскому названию
    assert g and g["name_en"] == "Venomous Surge" and g["desc"] and g["todo"] == "Правильно ставить кисты", g
    from wcl_analyzer import wowhead
    tip = {"name": "Ядовитый поток", "tooltip": '<table><tr><td><b>Ядовитый поток</b><br />Направляемое</td></tr></table>'
           '<table><tr><td><div class="q">Наносит 100009 ед. урона раз в 1 сек. Создаёт эффект " Вязкая киста " '
           '([514.5% of Spell Power]) .</div></td></tr></table>'}
    assert wowhead.parse_tooltip(tip) == {"name": "Ядовитый поток",
                                          "desc": "Наносит 100009 ед. урона раз в 1 сек. Создаёт эффект «Вязкая киста»."}
    assert wowhead.shorten("Наносит 5 ед. урона всем игрокам рядом. " + "Слово " * 60, 80) == "Наносит 5 ед. урона всем игрокам рядом."
    # способности нет на Mythic Trap — ссылка на русский Wowhead и описание оттуда
    from wcl_analyzer.raid import guide_info_for
    orig = wowhead.lookup
    wowhead.lookup = lambda ids, **k: {int(i): {"name": "Ледяная волна", "desc": "Урон всем."} for i in ids}
    try:
        gi = guide_info_for({"Ледяная волна", "Venomous Surge"}, {900002: "Ледяная волна", 1305959: "Venomous Surge"},
                            {"difficulty": 4, "name": "Sszorak"})
    finally:
        wowhead.lookup = orig
    assert gi["Ледяная волна"] == {"url": "https://www.wowhead.com/ru/spell=900002", "src": "wowhead", "id": 900002,
                                   "name_ru": "Ледяная волна", "desc": "Урон всем."}, gi
    assert gi["Venomous Surge"]["src"] == "mt" and gi["Venomous Surge"]["video"].endswith(".mp4")
    # разбор карточки способности на сайте: Share link, id и название
    import importlib.util
    spec = importlib.util.spec_from_file_location("ug", Path(__file__).resolve().parent.parent / "tools" / "update_guides.py")
    ug = importlib.util.module_from_spec(spec); spec.loader.exec_module(ug)
    card = ('<div class="SpellPanel_panel__6lfTs undefined" id="a"><input class="SpellPanel_shareHiddenInput__u" type="text" '
            'readonly="" value="https://www.mythictrap.com/venomous-abyss/sszorak/heroic?ability=sszzrakUlaPre"/>'
            '<a href="https://en.wowhead.com/spell=1285961" target="_blank"><img alt=""/></a>'
            '<div class="SpellPanel_headerTitle__dsD6L">Ula&#x27;tek&#x27;s Presence</div></div>')
    got = ug.parse_abilities(card + card.replace('id="a"', 'id="b"'))   # повтор (мобильная раскладка) — одна запись
    assert got == [{"name": "Ula'tek's Presence", "id": 1285961,
                    "share": "https://www.mythictrap.com/venomous-abyss/sszorak/heroic?ability=sszzrakUlaPre"}], got
    assert "/nekzali-the-soulcoiler/heroic" in guides.link(None, "Uncoiled Rage", 4, "Nek'zali the Soulcoiler")
    assert guides.link(None, "Uncoiled Rage", 4, "Другой босс") is not None   # босс не найден — ищем везде
    print("OK гайды Mythic Trap: 9 боссов, ссылка по id или английскому названию, без совпадения — текст")


def test_saves_all_bosses():
    from wcl_analyzer.excel_raid import write_saves_workbook
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    from wcl_analyzer.raid_saves import pick_fights, run_raid_saves
    f = lambda i, enc, diff, kill, pct, t: {"id": i, "encounterID": enc, "difficulty": diff, "kill": kill,  # noqa: E731
                                          "fightPercentage": pct, "startTime": t, "endTime": t + 300_000}
    rep = {"fights": [f(1, 10, 4, False, 40.0, 0), f(2, 10, 4, True, 0, 1e6), f(3, 10, 4, True, 0, 2e6),  # килл ×2
                      f(4, 11, 5, False, 30.0, 3e6), f(5, 11, 5, False, 12.5, 4e6),                    # лучший вайп
                      f(6, 12, 3, True, 0, 5e6), f(7, 13, 1, True, 0, 6e6), f(8, 0, 0, False, None, 7e6)]}
    got = [(c["fight"]["id"], c["pulls"], c["kills"]) for c in pick_fights(rep)]
    assert got == [(3, 3, 2), (5, 2, 0)], got   # обычная сложность, ЛФР и треш пропущены
    R = run_raid_saves(FakeRaidClient(), DEMO_URL, log=lambda *_: None, talent_data=[])
    b = R["bosses"][0]
    assert R["mode"] == "saves" and b["plan"] and b["mrt"].startswith("Сейвы: Демо-босс") and len(b["phases"]) == 3
    with tempfile.TemporaryDirectory() as d:
        from openpyxl import load_workbook
        wb = load_workbook(write_saves_workbook(R, Path(d) / "s.xlsx"))
        assert wb.sheetnames[0] == "Все боссы" and len(wb.sheetnames) == 2
    print("OK сейвы на всех боссов: героическая и эпохальная, килл или лучший пулл, заметка MRT на каждого")


def test_spikes_dense_damage():
    """Бой с ровным плотным уроном: медиана высокая, но пики (и план сейвов) всё равно находятся;
    сейвы «по логу» у лекаря известного спека не угадываются (тринкеты, бафы, «Стазис (выпуск)»)."""
    from wcl_analyzer import game_data
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    f0, f1 = float(raw["fight"]["startTime"]), float(raw["fight"]["endTime"])
    det = raw["details"]
    ids = [int(p["id"]) for r in ("healers", "dps") for p in det.get(r) or []]
    boss = next(int(e["sourceID"]) for e in raw["taken"] if e.get("type") == "damage" and int(e.get("sourceID", -1)) not in ids)
    base = max(float(e.get("amount", 0) or 0) for e in raw["taken"] if e.get("type") == "damage")
    t = f0
    while t < f1:  # фон: каждую секунду по всем — столько же, сколько самый сильный удар
        raw["taken"] += [{"type": "damage", "timestamp": t, "sourceID": boss, "targetID": pid, "abilityGameID": 999001,
                          "amount": base * 0.4} for pid in ids]
        t += 1000
    R = analyze_raid(raw)
    assert R["extras"]["spikes"], "пиков нет при плотном уроне"
    assert game_data.spec_covered("Priest", "Holy") and not game_data.spec_covered("Nonexistent", "")
    healer = next(p for p in det["healers"])
    raw2 = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    raw2["report"]["masterData"]["abilities"].append({"gameID": 999002, "name": "Some Raid Trinket", "icon": "x.jpg"})
    raw2["casts"] = list(raw2["casts"]) + [{"type": "cast", "timestamp": f0 + 30_000, "sourceID": int(healer["id"]),
                                            "abilityGameID": 999002}]
    R2 = analyze_raid(raw2)
    assert not any(c["id"] == 999002 for c in R2["extras"]["raid_cds"]), "тринкет лекаря попал в сейвы"
    print("OK пики при плотном уроне; сейвы лекаря известного спека — только из таблицы")


def test_guide_buster_weak_hits():
    """Механика танков из гайда бьёт в 1–2 удара ближнего боя (как на эпохальном) — это танкбастер;
    та же механика тиками каждые 2 с — нет."""
    from wcl_analyzer import raid_tank as rt
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient, MELEE
    from wcl_analyzer.stats import median
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    tanks = [int(p["id"]) for p in raw["details"]["tanks"]]
    mel = [e for e in raw["taken"] if e.get("type") == "damage" and int(e.get("abilityGameID", 0)) == MELEE
           and int(e.get("targetID", -1)) in tanks]
    assert mel, "в демо нет ближнего боя по танкам"
    base, boss = median([float(e["amount"]) for e in mel]), int(mel[0]["sourceID"])
    f0, f1 = float(raw["fight"]["startTime"]), float(raw["fight"]["endTime"])
    raw["report"]["masterData"]["abilities"] += [{"gameID": 900061, "name": "Weak Slam", "type": 1},
                                                 {"gameID": 900062, "name": "Rotting Bite", "type": 1}]
    t, k = f0 + 20_000, 0
    while t < f1 - 5_000:
        raw["taken"].append({"type": "damage", "timestamp": t, "sourceID": boss, "targetID": tanks[k % 2],
                             "abilityGameID": 900061, "amount": base * 1.2})
        t, k = t + 30_000, k + 1
    t = f0 + 5_000
    while t < f1 - 5_000:
        raw["taken"].append({"type": "damage", "timestamp": t, "sourceID": boss, "targetID": tanks[0],
                             "abilityGameID": 900062, "amount": base * 1.2})
        t += 2_000
    raw["taken"].sort(key=lambda e: e["timestamp"])
    orig = rt._guide_busters
    rt._guide_busters = lambda boss: [{"id": None, "name": rt._key("Weak Slam")}, {"id": None, "name": rt._key("Rotting Bite")}]
    try:
        names = {b["name"] for b in analyze_raid(raw)["extras"]["tank"]["busters"]}
    finally:
        rt._guide_busters = orig
    assert "Weak Slam" in names, names
    assert "Rotting Bite" not in names, names
    print("OK танкбастер из гайда: слабый, но редкий удар — да; частые тики — нет")


def test_potions_zero_details():
    """Warcraft Logs отдаёт ноль зелий у всех (новые зелья не считает) — зелья берутся из кастов."""
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    for r in ("tanks", "healers", "dps"):
        for p in raw["details"].get(r) or []:
            p["potionUse"] = 0
    pid = int(raw["details"]["dps"][0]["id"])
    raw["report"]["masterData"]["abilities"].append({"gameID": 999101, "name": "Potion of Recklessness"})
    raw["casts"] = list(raw["casts"]) + [{"type": "cast", "timestamp": float(raw["fight"]["startTime"]) + 5000,
                                          "sourceID": pid, "abilityGameID": 999101}]
    c = analyze_raid(raw)["extras"]["consumables"]
    name = raw["details"]["dps"][0]["name"]
    assert name not in c["no_potion"] and c["potion_source"] == "касты", c
    print("OK зелья: ноль в playerDetails — считаем по кастам")


def test_kicks():
    """Прерывания: прервано/прошло, очередь успевает по откатам (каст каждые 5 с — нужно 3 человека с откатом 15 с),
    заметка MRT, лист Excel, строка в «Главном»."""
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    from wcl_analyzer.raid_kicks import kick_analysis
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    R = analyze_raid(raw)
    K = R["extras"]["kicks"]
    assert "error" not in K, K
    g = K["groups"][0]
    assert g["casts"] == g["kicked"] + g["missed"] and g["missed"] >= 1 and g["rotation"], g
    assert K["mrt"].startswith("Прерывания:") and f"{{spell:{g['id']}}}" in K["mrt"], K["mrt"]
    assert any("очередь на следующий пулл" in h for h in K["hints"]), K["hints"]
    with tempfile.TemporaryDirectory() as d:
        wb = load_workbook(write_raid_workbook(R, Path(d) / "r.xlsx"))
        assert "Прерывания" in wb.sheetnames
    # синтетика: враг кастует каждые 5 с, прерывания с откатом 15 с — в очереди трое, по кругу
    f0 = 1_000_000.0
    players = {i: {"name": f"P{i}", "cls": "Rogue", "spec": "Outlaw", "role": "dps"} for i in range(1, 6)}
    raw2 = {"report": {"masterData": {"actors": [{"id": 50, "gameID": 777, "name": "Caster", "type": "NPC"}],
                                       "abilities": []}},
            "fight": {"name": "Test"},
            "boss_casts": [{"type": "begincast", "timestamp": f0 + t * 1000, "sourceID": 50, "abilityGameID": 4242}
                           for t in range(10, 100, 5)],
            "interrupts": [{"type": "interrupt", "timestamp": f0 + t * 1000 + 500, "sourceID": 1, "targetID": 50,
                            "abilityGameID": 1766, "extraAbilityGameID": 4242} for t in range(10, 100, 15)],
            "casts": [{"type": "cast", "timestamp": f0 + t * 1000 + 500, "sourceID": 1, "abilityGameID": 1766}
                      for t in range(10, 100, 15)]}
    for t in range(15, 100, 5):
        if (t - 10) % 15:
            raw2["boss_casts"].append({"type": "cast", "timestamp": f0 + t * 1000 + 2000, "sourceID": 50, "abilityGameID": 4242})
    K2 = kick_analysis(raw2, players, lambda x: x, lambda ev: (float(ev["timestamp"]) - f0) / 1000,
                       lambda ab: "Shadow Bolt" if int(ab) == 4242 else f"Spell {ab}", 120.0)
    g2 = K2["groups"][0]
    assert g2["casts"] == 18 and g2["kicked"] == 6 and g2["missed"] == 12, g2
    assert len(g2["rotation"]) == 3 and g2["rotation"][0]["player"] == "P1" and g2["uncovered"] == 0, g2["rotation"]
    assert "P1" in K2["mrt"] and " > " in K2["mrt"], K2["mrt"]
    # два адда кастуют одновременно каждые 3 с, каждого прерывает свой — не «не успевают», а список прерывавших
    raw3 = {"report": {"masterData": {"actors": [{"id": 60, "gameID": 888, "name": "Add", "type": "NPC"},
                                                  {"id": 61, "gameID": 888, "name": "Add", "type": "NPC"}], "abilities": []}},
            "fight": {"name": "Test"}, "boss_casts": [], "interrupts": [], "casts": []}
    for src, kicker in ((60, 1), (61, 2)):
        for t in range(10, 40, 16):
            raw3["boss_casts"].append({"type": "begincast", "timestamp": f0 + t * 1000, "sourceID": src, "abilityGameID": 4343})
            raw3["interrupts"].append({"type": "interrupt", "timestamp": f0 + t * 1000 + 300, "sourceID": kicker,
                                       "targetID": src, "abilityGameID": 1766, "extraAbilityGameID": 4343})
    K3 = kick_analysis(raw3, players, lambda x: x, lambda ev: (float(ev["timestamp"]) - f0) / 1000,
                       lambda ab: f"Spell {ab}", 60.0)
    g3 = K3["groups"][0]
    assert g3["multi"] and g3["enemies"] == 2 and not g3["uncovered"] and {p["player"] for p in g3["rotation"]} == {"P1", "P2"}, g3
    assert not any("не успевают" in h for h in K3["hints"]), K3["hints"]
    print("OK прерывания: прервано/прошло, очередь по откатам, несколько аддов сразу, заметка MRT, лист Excel")


def test_healers():
    """Лекари: мана кончилась (Вейла), оверхил выше остальных (Таргун), в пики лечит меньше обычного (Осирон),
    внешний сейв на игрока, смерть в пик со свободным сейвом — только в пик (не от лужи), лист Excel."""
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, talent_data=[], save_talents=False)
    H = R["extras"]["heal"]
    assert "error" not in H, H
    by = {r["player"]: r for r in H["healers"]}
    assert by["Вейла"]["oom"] and by["Вейла"]["mana_end"] == 0 and by["Элария"]["mana_end"] > 0.3, by
    assert by["Таргун"]["overheal"] > by["Элария"]["overheal"] * 1.5, by
    assert by["Осирон"]["peak"] < 1 < by["Элария"]["peak"], by
    hs = " ".join(H["hints"])
    assert "Вейла: закончилась мана" in hs and "Таргун: оверхил" in hs and "Осирон" in hs, H["hints"]
    assert any(u["target"] == "Сайрена" and not u["died"] for u in H["externals"]), H["externals"]
    assert [m["player"] for m in H["missed"]] == ["Лиана"], H["missed"]
    assert any("закончилась мана" in l for l in R["brief"]), R["brief"]
    with tempfile.TemporaryDirectory() as d:
        assert "Лекари" in load_workbook(write_raid_workbook(R, Path(d) / "r.xlsx")).sheetnames
    # мана кончилась, но вернулась (зелье) — «без маны N с», а не «до конца боя»; Spellwarding — не от физического урона
    from wcl_analyzer.raid_heal import heal_analysis
    pl = {1: {"name": "Хил", "cls": "Paladin", "spec": "Holy", "role": "healer"},
          2: {"name": "Танк", "cls": "Warrior", "spec": "Protection", "role": "dps"}}
    seq = [(10, 0.5), (60, 0.03), (80, 0.02), (90, 0.4), (200, 0.2)]
    raw = {"fight": {"startTime": 0}, "heal_table": {"data": {"entries": [{"id": 1, "total": 1000, "overheal": 100}]}},
           "heal_res": {1: [{"timestamp": t * 1000, "classResources": [{"type": 0, "amount": v * 100, "max": 100}]} for t, v in seq]},
           "report": {"masterData": {"abilities": [{"gameID": 5, "name": "Smash", "type": 1}]}}, "casts": []}
    H2 = heal_analysis(raw, pl, lambda x: x, lambda ev: float(ev["timestamp"]) / 1000, lambda ab: f"Spell {ab}", 240.0,
                       [{"t": 100.0}], [{"id": 2, "t": 103.0, "time": "1:43", "player": "Танк", "ability": "Smash"}])
    r = H2["healers"][0]
    assert r["oom"] == "1:00" and r["oom_s"] == 30 and not r["oom_to_end"], r
    assert any("без маны 30 с" in h for h in H2["hints"]), H2["hints"]
    assert H2["missed"] and not any("Spellwarding" in f for f in H2["missed"][0]["free"]), H2["missed"]
    print("OK лекари: мана, оверхил, лечение в пики, внешние сейвы, смерть в пик со свободным сейвом, Excel")


def test_discord():
    """Сводка для Discord: без отсылок к вкладкам, ссылка без превью, разметка в именах экранирована,
    длинный вечер — на несколько сообщений, каждое до 2000 символов."""
    from wcl_analyzer.discord import boss_text, evening_messages
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, talent_data=[], save_talents=False)
    t = R["extras"]["discord"]
    assert t.startswith("**Демо-босс**") and "во вкладке" not in t and "<https://" in t and len(t) <= 1900, t
    assert boss_text({"info": {"boss": "Snake_Boss*"}, "brief": ["x_y"]}).startswith("**Snake\\_Boss\\***")
    S = {"info": {"title": "Вечер", "url": "https://www.warcraftlogs.com/reports/X"},
         "bosses": [{"boss": f"Босс {i}", "kill": i % 2 == 0, "boss_pct": 12.3, "duration": "5:00", "pulls": 3,
                     "brief": ["Первая смерть: " + "а" * 150, "Пики урона: " + "б" * 150]} for i in range(12)]}
    msgs = evening_messages(S)
    assert len(msgs) >= 2 and all(len(m) <= 1900 for m in msgs), [len(m) for m in msgs]
    assert msgs[0].startswith("**Вечер**") and msgs[-1].endswith("<https://www.warcraftlogs.com/reports/X>"), msgs[-1][-80:]
    assert sum(m.count("**Босс ") for m in msgs) == 12
    # вебхук: карточка пулла — заголовок со ссылкой, цвет по исходу, «Кому что поправить», без упоминаний
    from wcl_analyzer import discord as dc
    E = R["extras"]["discord_embed"]
    full, short = E["full"]["embeds"][0], E["short"]["embeds"][0]
    assert full["title"].startswith("Демо-босс") and full["url"].startswith("https://") and full["color"] == dc.COLOR_KILL, full
    assert full["fields"] and full["fields"][0]["name"] == "Кому что поправить" and "**" in full["fields"][0]["value"], full["fields"]
    assert not short["fields"] and short["description"] == full["description"]
    assert E["full"]["allowed_mentions"] == {"parse": []}
    size = len(full["title"]) + len(full["description"]) + sum(len(f["value"]) + len(f["name"]) for f in full["fields"])
    assert size < 6000 and all(len(f["value"]) <= 1024 for f in full["fields"]) and len(full["description"]) <= 4096
    many = {"info": {"boss": "B", "kill": False, "boss_pct": 12.5, "url": "https://x"}, "brief": ["x" * 900] * 9,
            "issues": [{"player": f"P{i}", "severity": 5, "text": "@everyone " + "y" * 600, "cls": "Monk", "spec": "Windwalker", "role": "DPS"}
                       for i in range(9)]}
    m = dc.pull_embed(many)["embeds"][0]
    assert len(m["fields"]) >= 2 and all(len(f["value"]) <= 1024 for f in m["fields"]) and m["color"] == dc.COLOR_WIPE
    assert "Танцующий с ветром (монах)" in m["fields"][0]["value"] and "(монах) (монах)" not in m["fields"][0]["value"], \
        m["fields"][0]["value"][:200]
    # способности — ссылками: в карточке и в тексте (там — без превью, в угловых скобках)
    L = R["extras"]["ability_links"]
    assert L.get("Ледяная волна", "").startswith("https://"), L
    assert "«[Ледяная волна](https://" in full["description"] and "«[Ледяная волна](<https://" in t, (full["description"][:300], t[:300])
    assert any("«[" in f["value"] for f in full["fields"]), full["fields"]
    lk = dc._linked("Танки: «Сокрушение» прикрыт (подробно — во вкладке «Танки»)", {"Сокрушение": "https://x/1"})
    assert lk == "Танки: «[Сокрушение](https://x/1)» прикрыт", lk
    assert dc._linked("от «A_b» — первая", {}) == "от «A\\_b» — первая"
    ml = dc.ability_links({"brief": ["Смерть от «Melee»"], "issues": [], "guide_links": {"Melee": "https://www.wowhead.com/ru/spell=1"}}, {})
    assert ml == {}, ml
    for bad in ("https://evil.com/api/webhooks/123456/abcdefghijklmnopqrstuvwxyz", "http://discord.com/api/webhooks/123456/abcdefghijklmnopqrstuvwxyz", ""):
        try:
            dc.check_webhook(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    hook = "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz_-0123"
    import requests as _rq
    sent = {}

    class _Resp:
        def __init__(self, code):
            self.status_code, self.text = code, ""
    orig = _rq.post
    try:
        _rq.post = lambda url, json=None, timeout=None, params=None: (sent.update(url=url, json=json), _Resp(204))[1]
        dc.send_webhook(hook, {"embeds": [{"title": "t"}], "allowed_mentions": {"parse": ["everyone"]}})
        assert sent["url"] == hook and sent["json"]["allowed_mentions"] == {"parse": []}, sent
        _rq.post = lambda *a, **k: _Resp(404)
        try:
            dc.send_webhook(hook, {"embeds": []})
            raise AssertionError("404 не замечен")
        except RuntimeError as e:
            assert "вебхук" in str(e)
    finally:
        _rq.post = orig
    print("OK Discord: сводка боя и вечера, деление на сообщения, карточка пулла для вебхука без упоминаний")


def test_events_multi_no_unused_var():
    """Выборки по другим пуллам (fightIDs: [n]) — без объявленной, но неиспользуемой переменной $fid:
    иначе GraphQL отклоняет запрос и программа до конца разбора качала всё по одному."""
    from wcl_analyzer.api import MemoryCache, WCLClient
    cl = WCLClient("id", "secret", MemoryCache(5))
    seen = []

    def fake_query(q, v=None, **kw):
        seen.append((q, v))
        return {"reportData": {"report": {"e0": {"data": [{"type": "death"}], "nextPageTimestamp": None}}}}
    cl.query = fake_query
    out = cl.events_multi("CODE", 5, 0, 1000, {"pull_4": {"data_type": "Deaths", "fight_id": 4, "start": 0, "end": 10}})
    q, v = seen[0]
    assert "$fid" not in q and "fid" not in v and out["pull_4"] == [{"type": "death"}], (q, v)
    cl.events_multi("CODE", 5, 0, 1000, {"casts": {"data_type": "Casts"}})
    q, v = seen[1]
    assert "$fid: [Int]" in q and v["fid"] == [5], (q, v)
    print("OK пакетный запрос: без неиспользуемой переменной $fid")


def test_wowhead_lookup_cache():
    """Описание с Wowhead спрашивается один раз: повтор — из памяти, «не нашлось» — не раньше чем через 10 минут,
    за раз — не больше limit запросов; save=False — на диск ничего."""
    from wcl_analyzer import wowhead
    calls = []
    orig, mem, miss = wowhead.fetch, dict(wowhead._MEM), dict(wowhead._MISS)
    wowhead.fetch = lambda i, timeout=8: calls.append(i) or ({"name": f"S{i}", "desc": "d"} if i != 13 else None)
    wowhead._MEM.clear(); wowhead._MISS.clear()
    try:
        out = wowhead.lookup([11, 12, 13, 11, 0, "14", 3_000_000], save=False, limit=3)
        assert out == {11: {"name": "S11", "desc": "d"}, 12: {"name": "S12", "desc": "d"}}, out
        assert sorted(calls) == [11, 12, 13], calls
        calls.clear()
        out = wowhead.lookup([11, 13, 14], save=False)
        assert calls == [14] and set(out) == {11, 14}, (calls, out)
    finally:
        wowhead.fetch = orig
        wowhead._MEM.clear(); wowhead._MEM.update(mem); wowhead._MISS.clear(); wowhead._MISS.update(miss)
    print("OK Wowhead: кэш, повтор «не нашлось», предел запросов")


def test_wow_forever():
    """WoW Forever (Classic+, с 4 ноября 2026): ссылка forever.warcraftlogs.com — своя версия игры со своим API;
    список версий на странице — тот же, что в программе (один источник); пока Warcraft Logs не открыл API
    версии (404) — понятная ошибка вместо HTML-страницы."""
    from wcl_analyzer import web
    from wcl_analyzer.api import MemoryCache, WCLClient, WCLError
    from wcl_analyzer.config import SITES, site_of_url
    assert site_of_url("https://forever.warcraftlogs.com/reports/AbCdEfGh1234#fight=3") == "forever"
    assert site_of_url("https://ru.forever.warcraftlogs.com/reports/AbCdEfGh1234") == "forever"
    assert site_of_url("www.forever.warcraftlogs.com/reports/AbCdEfGh1234") == "forever", "www. перед версией — не основная игра"
    assert web.job_site({"site": "forever"}) == "forever"
    page = web._page().decode("utf-8")
    assert "const SITES = " + json.dumps([[k, v] for k, v in SITES.items()], ensure_ascii=False) + ";" in page
    cl = WCLClient("id", "secret", MemoryCache(5)).for_site("forever")

    class R:
        def __init__(self, url):
            tok = "oauth" in url
            self.status_code, self.headers = (200 if tok else 404), {}
            self.text = '{"access_token": "t", "expires_in": 3600}' if tok else "<!DOCTYPE html><title>Not Found</title>"

        def json(self):
            return json.loads(self.text)
    cl.session.post = lambda url, *a, **k: R(url)
    try:
        cl.query("{a}", {})
        raise AssertionError("ожидалась ошибка")
    except WCLError as e:
        assert "WoW Forever" in str(e) and "DOCTYPE" not in str(e), str(e)
    print("OK WoW Forever: ссылка, список версий из одного места, понятная ошибка до открытия API")


if __name__ == "__main__":
    test_wow_forever()
    test_wowhead_lookup_cache()
    test_plan_no_duplicate_ability()
    test_shared_fight_data()
    test_guides()
    test_cache_reuse_between_modes()
    test_player_all_bosses()
    test_plan_long_fight()
    test_fight_mode()
    test_top_progress()
    test_plan_longer_phase()
    test_plan_own_timings()
    test_plan_press_times()
    test_roster_plan()
    test_save_dir_full_path()
    test_burst_analysis()
    test_burst_rules()
    test_tank_analysis()
    test_game_versions()
    test_spikes_dense_damage()
    test_guide_buster_weak_hits()
    test_potions_zero_details()
    test_kicks()
    test_healers()
    test_discord()
    test_events_multi_no_unused_var()
    test_wowhead_uses_requests()
    test_cache_prune()
    test_plan_healer_cds()
    test_saves_all_bosses()
    test_gear_and_trinkets()
    main()


def test_raid():
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import CODE, DEMO_URL, FakeRaidClient

    R = run_raid(FakeRaidClient(), DEMO_URL, log=lambda *_: None, talent_data=[])
    Xs = R["extras"]
    assert Xs["plan"] and all(r["picks"] for r in Xs["plan"]), "во вкладке «Полученный урон и сейвы» нет плана"
    assert Xs["roster_cds"] and Xs["saves_brief"], "нет кулдаунов состава или выжимки сейвов"
    # пик со смертью — опасный: несколько сейвов разных игроков; у каждого пика — запасные, уже откатанные
    danger = [r for r in Xs["plan"] if r["deaths"]]
    assert danger and all(len(r["picks"]) >= 2 and len({p["player"] for p in r["picks"]}) == len(r["picks"]) for r in danger)
    assert all(r["spare"] or any(p.get("extra") for p in r["picks"]) for r in Xs["plan"]), "нет запасных вариантов"
    used = {(p["player"], p["cd"]) for r in Xs["plan"] for p in r["picks"] + (r.get("heal_picks") or [])}
    idle = [(c["player"], c["name"]) for c in Xs["roster_cds"] if (c["player"], c["name"]) not in used]
    assert len(idle) <= 2, f"сейвы, которые простояли весь бой и не попали в заметку MRT: {idle}"
    for r in Xs["plan"]:  # одна и та же способность на пик не повторяется — ни в назначенных, ни в запасных
        cds_on_peak = [p["cd"] for p in r["picks"]] + [x["cd"] for x in r["spare"]]
        assert len(cds_on_peak) == len(set(cds_on_peak)), r
    # Заметка для MRT: таймер от пулла, имя в цвете класса, иконка способности
    from wcl_analyzer.raid_top import mrt_note
    note = mrt_note(Xs["plan"], "Демо")
    lines = note.split("\n")
    assert lines[0] == "Сейвы: Демо" and len(lines) == 1 + len(Xs["plan"]), note
    assert all(ln.startswith("{time:") and "{spell:" in ln and "|cff" in ln and "|r" in ln for ln in lines[1:]), note
    assert "«" not in note and "Ледяная волна" not in note and "{spell:900002}" in note  # механика — иконкой
    cdmap = {(c["player"], c["name"]): c["cd"] for c in Xs["roster_cds"]}
    uses = {}
    for r in Xs["plan"]:
        for p in r["picks"]:
            uses.setdefault((p["player"], p["cd"]), []).append(r["t"])
    for k, ts in uses.items():
        assert all(b - a >= cdmap[k] - 0.01 for a, b in zip(sorted(ts), sorted(ts)[1:])), (k, ts)
    assert R["info"]["size"] == 20 and R["info"]["kill"]
    cats = {a["name"]: a["category"] for a in R["abilities"]}
    assert cats["Ледяная волна"] == "По всему рейду" and cats["Лужа холода"] == "Выборочно"
    assert cats["Сокрушение"] == "По танкам" and cats["Осколки льда"] == "Выборочно"
    texts = {(i["player"], i["kind"]) for i in R["issues"]}
    for expected in (("Лиана", "Смерть"), ("Мирель", "Смерть"), ("Торвин", "Механики"), ("Мирель", "Механики"),
                     ("Брам", "Активность"), ("Квелл", "Механики")):
        assert expected in texts, expected
    assert R["extras"]["consumables"]["no_potion"] == ["Ровен"], R["extras"]["consumables"]  # зелье — в «Расходниках»
    assert R["deaths"][0]["player"] == "Лиана" and R["deaths"][0]["first"]
    assert len(R["pulls"]) == 6 and R["pulls"][-1]["kill"] and R["pulls"][0]["boss_pct"] == 78.4
    out = Path(tempfile.gettempdir()) / "wcl_test_raid.xlsx"
    write_raid_workbook(R, out)
    assert out.exists()
    print(f"OK рейд: {len(R['players'])} игроков, {len(R['issues'])} замечаний, {len(R['pulls'])} пуллов")


def test_spikes_dense_damage():
    """Бой с ровным плотным уроном: медиана высокая, но пики (и план сейвов) всё равно находятся;
    сейвы «по логу» у лекаря известного спека не угадываются (тринкеты, бафы, «Стазис (выпуск)»)."""
    from wcl_analyzer import game_data
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    f0, f1 = float(raw["fight"]["startTime"]), float(raw["fight"]["endTime"])
    det = raw["details"]
    ids = [int(p["id"]) for r in ("healers", "dps") for p in det.get(r) or []]
    boss = next(int(e["sourceID"]) for e in raw["taken"] if e.get("type") == "damage" and int(e.get("sourceID", -1)) not in ids)
    base = max(float(e.get("amount", 0) or 0) for e in raw["taken"] if e.get("type") == "damage")
    t = f0
    while t < f1:  # фон: каждую секунду по всем — столько же, сколько самый сильный удар
        raw["taken"] += [{"type": "damage", "timestamp": t, "sourceID": boss, "targetID": pid, "abilityGameID": 999001,
                          "amount": base * 0.4} for pid in ids]
        t += 1000
    R = analyze_raid(raw)
    assert R["extras"]["spikes"], "пиков нет при плотном уроне"
    assert game_data.spec_covered("Priest", "Holy") and not game_data.spec_covered("Nonexistent", "")
    healer = next(p for p in det["healers"])
    raw2 = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    raw2["report"]["masterData"]["abilities"].append({"gameID": 999002, "name": "Some Raid Trinket", "icon": "x.jpg"})
    raw2["casts"] = list(raw2["casts"]) + [{"type": "cast", "timestamp": f0 + 30_000, "sourceID": int(healer["id"]),
                                            "abilityGameID": 999002}]
    R2 = analyze_raid(raw2)
    assert not any(c["id"] == 999002 for c in R2["extras"]["raid_cds"]), "тринкет лекаря попал в сейвы"
    print("OK пики при плотном уроне; сейвы лекаря известного спека — только из таблицы")


def test_guide_buster_weak_hits():
    """Механика танков из гайда бьёт в 1–2 удара ближнего боя (как на эпохальном) — это танкбастер;
    та же механика тиками каждые 2 с — нет."""
    from wcl_analyzer import raid_tank as rt
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient, MELEE
    from wcl_analyzer.stats import median
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    tanks = [int(p["id"]) for p in raw["details"]["tanks"]]
    mel = [e for e in raw["taken"] if e.get("type") == "damage" and int(e.get("abilityGameID", 0)) == MELEE
           and int(e.get("targetID", -1)) in tanks]
    assert mel, "в демо нет ближнего боя по танкам"
    base, boss = median([float(e["amount"]) for e in mel]), int(mel[0]["sourceID"])
    f0, f1 = float(raw["fight"]["startTime"]), float(raw["fight"]["endTime"])
    raw["report"]["masterData"]["abilities"] += [{"gameID": 900061, "name": "Weak Slam", "type": 1},
                                                 {"gameID": 900062, "name": "Rotting Bite", "type": 1}]
    t, k = f0 + 20_000, 0
    while t < f1 - 5_000:
        raw["taken"].append({"type": "damage", "timestamp": t, "sourceID": boss, "targetID": tanks[k % 2],
                             "abilityGameID": 900061, "amount": base * 1.2})
        t, k = t + 30_000, k + 1
    t = f0 + 5_000
    while t < f1 - 5_000:
        raw["taken"].append({"type": "damage", "timestamp": t, "sourceID": boss, "targetID": tanks[0],
                             "abilityGameID": 900062, "amount": base * 1.2})
        t += 2_000
    raw["taken"].sort(key=lambda e: e["timestamp"])
    orig = rt._guide_busters
    rt._guide_busters = lambda boss: [{"id": None, "name": rt._key("Weak Slam")}, {"id": None, "name": rt._key("Rotting Bite")}]
    try:
        names = {b["name"] for b in analyze_raid(raw)["extras"]["tank"]["busters"]}
    finally:
        rt._guide_busters = orig
    assert "Weak Slam" in names, names
    assert "Rotting Bite" not in names, names
    print("OK танкбастер из гайда: слабый, но редкий удар — да; частые тики — нет")


def test_potions_zero_details():
    """Warcraft Logs отдаёт ноль зелий у всех (новые зелья не считает) — зелья берутся из кастов."""
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    for r in ("tanks", "healers", "dps"):
        for p in raw["details"].get(r) or []:
            p["potionUse"] = 0
    pid = int(raw["details"]["dps"][0]["id"])
    raw["report"]["masterData"]["abilities"].append({"gameID": 999101, "name": "Potion of Recklessness"})
    raw["casts"] = list(raw["casts"]) + [{"type": "cast", "timestamp": float(raw["fight"]["startTime"]) + 5000,
                                          "sourceID": pid, "abilityGameID": 999101}]
    c = analyze_raid(raw)["extras"]["consumables"]
    name = raw["details"]["dps"][0]["name"]
    assert name not in c["no_potion"] and c["potion_source"] == "касты", c
    print("OK зелья: ноль в playerDetails — считаем по кастам")


def test_kicks():
    """Прерывания: прервано/прошло, очередь успевает по откатам (каст каждые 5 с — нужно 3 человека с откатом 15 с),
    заметка MRT, лист Excel, строка в «Главном»."""
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    from wcl_analyzer.raid_kicks import kick_analysis
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    R = analyze_raid(raw)
    K = R["extras"]["kicks"]
    assert "error" not in K, K
    g = K["groups"][0]
    assert g["casts"] == g["kicked"] + g["missed"] and g["missed"] >= 1 and g["rotation"], g
    assert K["mrt"].startswith("Прерывания:") and f"{{spell:{g['id']}}}" in K["mrt"], K["mrt"]
    assert any("очередь на следующий пулл" in h for h in K["hints"]), K["hints"]
    with tempfile.TemporaryDirectory() as d:
        wb = load_workbook(write_raid_workbook(R, Path(d) / "r.xlsx"))
        assert "Прерывания" in wb.sheetnames
    # синтетика: враг кастует каждые 5 с, прерывания с откатом 15 с — в очереди трое, по кругу
    f0 = 1_000_000.0
    players = {i: {"name": f"P{i}", "cls": "Rogue", "spec": "Outlaw", "role": "dps"} for i in range(1, 6)}
    raw2 = {"report": {"masterData": {"actors": [{"id": 50, "gameID": 777, "name": "Caster", "type": "NPC"}],
                                       "abilities": []}},
            "fight": {"name": "Test"},
            "boss_casts": [{"type": "begincast", "timestamp": f0 + t * 1000, "sourceID": 50, "abilityGameID": 4242}
                           for t in range(10, 100, 5)],
            "interrupts": [{"type": "interrupt", "timestamp": f0 + t * 1000 + 500, "sourceID": 1, "targetID": 50,
                            "abilityGameID": 1766, "extraAbilityGameID": 4242} for t in range(10, 100, 15)],
            "casts": [{"type": "cast", "timestamp": f0 + t * 1000 + 500, "sourceID": 1, "abilityGameID": 1766}
                      for t in range(10, 100, 15)]}
    for t in range(15, 100, 5):
        if (t - 10) % 15:
            raw2["boss_casts"].append({"type": "cast", "timestamp": f0 + t * 1000 + 2000, "sourceID": 50, "abilityGameID": 4242})
    K2 = kick_analysis(raw2, players, lambda x: x, lambda ev: (float(ev["timestamp"]) - f0) / 1000,
                       lambda ab: "Shadow Bolt" if int(ab) == 4242 else f"Spell {ab}", 120.0)
    g2 = K2["groups"][0]
    assert g2["casts"] == 18 and g2["kicked"] == 6 and g2["missed"] == 12, g2
    assert len(g2["rotation"]) == 3 and g2["rotation"][0]["player"] == "P1" and g2["uncovered"] == 0, g2["rotation"]
    assert "P1" in K2["mrt"] and " > " in K2["mrt"], K2["mrt"]
    # два адда кастуют одновременно каждые 3 с, каждого прерывает свой — не «не успевают», а список прерывавших
    raw3 = {"report": {"masterData": {"actors": [{"id": 60, "gameID": 888, "name": "Add", "type": "NPC"},
                                                  {"id": 61, "gameID": 888, "name": "Add", "type": "NPC"}], "abilities": []}},
            "fight": {"name": "Test"}, "boss_casts": [], "interrupts": [], "casts": []}
    for src, kicker in ((60, 1), (61, 2)):
        for t in range(10, 40, 16):
            raw3["boss_casts"].append({"type": "begincast", "timestamp": f0 + t * 1000, "sourceID": src, "abilityGameID": 4343})
            raw3["interrupts"].append({"type": "interrupt", "timestamp": f0 + t * 1000 + 300, "sourceID": kicker,
                                       "targetID": src, "abilityGameID": 1766, "extraAbilityGameID": 4343})
    K3 = kick_analysis(raw3, players, lambda x: x, lambda ev: (float(ev["timestamp"]) - f0) / 1000,
                       lambda ab: f"Spell {ab}", 60.0)
    g3 = K3["groups"][0]
    assert g3["multi"] and g3["enemies"] == 2 and not g3["uncovered"] and {p["player"] for p in g3["rotation"]} == {"P1", "P2"}, g3
    assert not any("не успевают" in h for h in K3["hints"]), K3["hints"]
    print("OK прерывания: прервано/прошло, очередь по откатам, несколько аддов сразу, заметка MRT, лист Excel")


def test_healers():
    """Лекари: мана кончилась (Вейла), оверхил выше остальных (Таргун), в пики лечит меньше обычного (Осирон),
    внешний сейв на игрока, смерть в пик со свободным сейвом — только в пик (не от лужи), лист Excel."""
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, talent_data=[], save_talents=False)
    H = R["extras"]["heal"]
    assert "error" not in H, H
    by = {r["player"]: r for r in H["healers"]}
    assert by["Вейла"]["oom"] and by["Вейла"]["mana_end"] == 0 and by["Элария"]["mana_end"] > 0.3, by
    assert by["Таргун"]["overheal"] > by["Элария"]["overheal"] * 1.5, by
    assert by["Осирон"]["peak"] < 1 < by["Элария"]["peak"], by
    hs = " ".join(H["hints"])
    assert "Вейла: закончилась мана" in hs and "Таргун: оверхил" in hs and "Осирон" in hs, H["hints"]
    assert any(u["target"] == "Сайрена" and not u["died"] for u in H["externals"]), H["externals"]
    assert [m["player"] for m in H["missed"]] == ["Лиана"], H["missed"]
    assert any("закончилась мана" in l for l in R["brief"]), R["brief"]
    with tempfile.TemporaryDirectory() as d:
        assert "Лекари" in load_workbook(write_raid_workbook(R, Path(d) / "r.xlsx")).sheetnames
    # мана кончилась, но вернулась (зелье) — «без маны N с», а не «до конца боя»; Spellwarding — не от физического урона
    from wcl_analyzer.raid_heal import heal_analysis
    pl = {1: {"name": "Хил", "cls": "Paladin", "spec": "Holy", "role": "healer"},
          2: {"name": "Танк", "cls": "Warrior", "spec": "Protection", "role": "dps"}}
    seq = [(10, 0.5), (60, 0.03), (80, 0.02), (90, 0.4), (200, 0.2)]
    raw = {"fight": {"startTime": 0}, "heal_table": {"data": {"entries": [{"id": 1, "total": 1000, "overheal": 100}]}},
           "heal_res": {1: [{"timestamp": t * 1000, "classResources": [{"type": 0, "amount": v * 100, "max": 100}]} for t, v in seq]},
           "report": {"masterData": {"abilities": [{"gameID": 5, "name": "Smash", "type": 1}]}}, "casts": []}
    H2 = heal_analysis(raw, pl, lambda x: x, lambda ev: float(ev["timestamp"]) / 1000, lambda ab: f"Spell {ab}", 240.0,
                       [{"t": 100.0}], [{"id": 2, "t": 103.0, "time": "1:43", "player": "Танк", "ability": "Smash"}])
    r = H2["healers"][0]
    assert r["oom"] == "1:00" and r["oom_s"] == 30 and not r["oom_to_end"], r
    assert any("без маны 30 с" in h for h in H2["hints"]), H2["hints"]
    assert H2["missed"] and not any("Spellwarding" in f for f in H2["missed"][0]["free"]), H2["missed"]
    print("OK лекари: мана, оверхил, лечение в пики, внешние сейвы, смерть в пик со свободным сейвом, Excel")


def test_discord():
    """Сводка для Discord: без отсылок к вкладкам, ссылка без превью, разметка в именах экранирована,
    длинный вечер — на несколько сообщений, каждое до 2000 символов."""
    from wcl_analyzer.discord import boss_text, evening_messages
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, talent_data=[], save_talents=False)
    t = R["extras"]["discord"]
    assert t.startswith("**Демо-босс**") and "во вкладке" not in t and "<https://" in t and len(t) <= 1900, t
    assert boss_text({"info": {"boss": "Snake_Boss*"}, "brief": ["x_y"]}).startswith("**Snake\\_Boss\\***")
    S = {"info": {"title": "Вечер", "url": "https://www.warcraftlogs.com/reports/X"},
         "bosses": [{"boss": f"Босс {i}", "kill": i % 2 == 0, "boss_pct": 12.3, "duration": "5:00", "pulls": 3,
                     "brief": ["Первая смерть: " + "а" * 150, "Пики урона: " + "б" * 150]} for i in range(12)]}
    msgs = evening_messages(S)
    assert len(msgs) >= 2 and all(len(m) <= 1900 for m in msgs), [len(m) for m in msgs]
    assert msgs[0].startswith("**Вечер**") and msgs[-1].endswith("<https://www.warcraftlogs.com/reports/X>"), msgs[-1][-80:]
    assert sum(m.count("**Босс ") for m in msgs) == 12
    # вебхук: карточка пулла — заголовок со ссылкой, цвет по исходу, «Кому что поправить», без упоминаний
    from wcl_analyzer import discord as dc
    E = R["extras"]["discord_embed"]
    full, short = E["full"]["embeds"][0], E["short"]["embeds"][0]
    assert full["title"].startswith("Демо-босс") and full["url"].startswith("https://") and full["color"] == dc.COLOR_KILL, full
    assert full["fields"] and full["fields"][0]["name"] == "Кому что поправить" and "**" in full["fields"][0]["value"], full["fields"]
    assert not short["fields"] and short["description"] == full["description"]
    assert E["full"]["allowed_mentions"] == {"parse": []}
    size = len(full["title"]) + len(full["description"]) + sum(len(f["value"]) + len(f["name"]) for f in full["fields"])
    assert size < 6000 and all(len(f["value"]) <= 1024 for f in full["fields"]) and len(full["description"]) <= 4096
    many = {"info": {"boss": "B", "kill": False, "boss_pct": 12.5, "url": "https://x"}, "brief": ["x" * 900] * 9,
            "issues": [{"player": f"P{i}", "severity": 5, "text": "@everyone " + "y" * 600, "cls": "Monk", "spec": "Windwalker", "role": "DPS"}
                       for i in range(9)]}
    m = dc.pull_embed(many)["embeds"][0]
    assert len(m["fields"]) >= 2 and all(len(f["value"]) <= 1024 for f in m["fields"]) and m["color"] == dc.COLOR_WIPE
    assert "Танцующий с ветром (монах)" in m["fields"][0]["value"] and "(монах) (монах)" not in m["fields"][0]["value"], \
        m["fields"][0]["value"][:200]
    # способности — ссылками: в карточке и в тексте (там — без превью, в угловых скобках)
    L = R["extras"]["ability_links"]
    assert L.get("Ледяная волна", "").startswith("https://"), L
    assert "«[Ледяная волна](https://" in full["description"] and "«[Ледяная волна](<https://" in t, (full["description"][:300], t[:300])
    assert any("«[" in f["value"] for f in full["fields"]), full["fields"]
    lk = dc._linked("Танки: «Сокрушение» прикрыт (подробно — во вкладке «Танки»)", {"Сокрушение": "https://x/1"})
    assert lk == "Танки: «[Сокрушение](https://x/1)» прикрыт", lk
    assert dc._linked("от «A_b» — первая", {}) == "от «A\\_b» — первая"
    ml = dc.ability_links({"brief": ["Смерть от «Melee»"], "issues": [], "guide_links": {"Melee": "https://www.wowhead.com/ru/spell=1"}}, {})
    assert ml == {}, ml
    for bad in ("https://evil.com/api/webhooks/123456/abcdefghijklmnopqrstuvwxyz", "http://discord.com/api/webhooks/123456/abcdefghijklmnopqrstuvwxyz", ""):
        try:
            dc.check_webhook(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    hook = "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz_-0123"
    import requests as _rq
    sent = {}

    class _Resp:
        def __init__(self, code):
            self.status_code, self.text = code, ""
    orig = _rq.post
    try:
        _rq.post = lambda url, json=None, timeout=None, params=None: (sent.update(url=url, json=json), _Resp(204))[1]
        dc.send_webhook(hook, {"embeds": [{"title": "t"}], "allowed_mentions": {"parse": ["everyone"]}})
        assert sent["url"] == hook and sent["json"]["allowed_mentions"] == {"parse": []}, sent
        _rq.post = lambda *a, **k: _Resp(404)
        try:
            dc.send_webhook(hook, {"embeds": []})
            raise AssertionError("404 не замечен")
        except RuntimeError as e:
            assert "вебхук" in str(e)
    finally:
        _rq.post = orig
    print("OK Discord: сводка боя и вечера, деление на сообщения, карточка пулла для вебхука без упоминаний")


def test_events_multi_no_unused_var():
    """Выборки по другим пуллам (fightIDs: [n]) — без объявленной, но неиспользуемой переменной $fid:
    иначе GraphQL отклоняет запрос и программа до конца разбора качала всё по одному."""
    from wcl_analyzer.api import MemoryCache, WCLClient
    cl = WCLClient("id", "secret", MemoryCache(5))
    seen = []

    def fake_query(q, v=None, **kw):
        seen.append((q, v))
        return {"reportData": {"report": {"e0": {"data": [{"type": "death"}], "nextPageTimestamp": None}}}}
    cl.query = fake_query
    out = cl.events_multi("CODE", 5, 0, 1000, {"pull_4": {"data_type": "Deaths", "fight_id": 4, "start": 0, "end": 10}})
    q, v = seen[0]
    assert "$fid" not in q and "fid" not in v and out["pull_4"] == [{"type": "death"}], (q, v)
    cl.events_multi("CODE", 5, 0, 1000, {"casts": {"data_type": "Casts"}})
    q, v = seen[1]
    assert "$fid: [Int]" in q and v["fid"] == [5], (q, v)
    print("OK пакетный запрос: без неиспользуемой переменной $fid")


if __name__ == "__main__":
    test_raid()
    test_refresh()


def test_analysis_quality():
    """Смерть не порождает ложных находок; топ против остальных почти без находок;
    дебаффы на боссе и выжимка на месте."""
    import copy
    from wcl_analyzer.compare import compare
    from wcl_analyzer.demo import demo_logs
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_AVOIDABLE, DEMO_URL, FakeRaidClient
    from wcl_analyzer.reference import build_reference

    tops, me = demo_logs()
    # 1. Топ, умерший на середине боя
    v = copy.deepcopy(tops[0])
    td = v.duration / 2
    v.casts = [c for c in v.casts if c.t <= td]
    v.deaths = [td]
    v.dmg_taken = [h for h in v.dmg_taken if h[0] <= td]
    v.buff_events = [e for e in v.buff_events if e[0] <= td]
    v.buffs = {k: [(a, min(b, td)) for a, b in iv if a <= td] for k, iv in v.buffs.items()}
    v.debuffs = {k: [(a, min(b, td)) for a, b in iv if a <= td] for k, iv in v.debuffs.items()}
    v.dps /= 2
    r = compare(v, build_reference(tops[1:]))
    high = [f for f in r.findings if f.impact_level == "HIGH" and not f.noise]
    assert [f.section for f in high] == ["Смерти"], [f.title for f in high]

    # 2. Шумовой порог: топ против остальных — суммарно меньше 2% «потерь»
    for i in (0, 7, 14):
        rr = compare(tops[i], build_reference([t for j, t in enumerate(tops) if j != i]))
        tot = sum(f.impact or 0 for f in rr.findings if not f.noise and not f.context)
        assert tot < 0.02, (i, tot)

    # 3. Мой лог: дебаффы на боссе, внешние баффы, выжимка
    ref = build_reference(tops, me=me)
    r = compare(me, ref)
    keys = {f.key for f in r.findings}
    assert "raiddebuff:1490" in keys and "ext:10060" in keys, keys
    assert any(k.startswith("vuln:") for k in keys), keys
    assert any(k.startswith("prio:") for k in keys) and "res:waste" in keys, keys
    assert 1 <= len(r.brief["actions"]) <= 3 and r.brief["context"], r.brief
    assert all(not f.context for f in r.top5)
    assert ref.build_note, "фильтр по билду не сработал"

    # 4. Рейд: выжимка и дополнительные проверки
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, avoidable={str(x) for x in DEMO_AVOIDABLE})
    X = R["extras"]
    assert 2 <= len(R["brief"]) <= 7, R["brief"]
    assert X["missed_kicks"] and X["consumables"]["no_flask"] == ["Брам"], X["consumables"]
    assert isinstance(X["consumables"]["no_potion"], list), X["consumables"]
    assert not any("зелье" in i["text"].lower() for i in R["issues"]), "боевое зелье — в «Расходниках», не в «Что проверить»"
    assert [a["name"] for a in X["adds"]["low"]] == ["Норра"], X["adds"]
    assert any(not s["covered_by"] for s in X["spikes"]) and X["avoidable"]
    assert X["heaviest"][0]["abilities"][0] == "Ледяная волна", X["heaviest"][0]
    names = {c["name"]: c for c in X["raid_cds"]}
    assert {"Божественный гимн", "Тотем целительного потока", "Ободряющий клич"} <= set(names), names
    assert names["Ободряющий клич"]["on_peak"] is None and names["Божественный гимн"]["on_peak"]
    assert len(X["damage_timeline"]) >= 60
    V = X["vs_top"]
    assert V and V["n"] == 5 and V["top_cover"] == 1.0 and abs(V["my_cover"] - 2 / 3) < 0.01, V and V["my_cover"]
    first = V["rows"][0]  # на рейд и на себя (бафф лекаря) — раздельно
    assert first["my_self"] == ["Апофеоз (Элария)"] and first["my_raid"] == ["Божественный гимн (Элария)"], first
    second = V["rows"][1]
    assert second["top_self"] == ["Перерождение"] and "Перерождение" not in second["top_raid"], second
    third = [r for r in V["plan"] if r["mechanic"].endswith("№3")][0]
    # Гимн нажат на волну №1 (фаза 1); волна №3 — уже в фазе 2, ровно через 180 с отката. Если фаза 2 в
    # следующем пулле начнётся раньше, гимн не успеет откатиться: план берёт другой кулдаун (запас на смещение фазы)
    assert third["picks"] and third["cd"] != "Божественный гимн" and third["top"].startswith("Божественный гимн"), third
    assert third["phase"] == 3 and third["phase_name"] == "Фаза 2" and third["phase_time"] == "0:45", third
    second = [r for r in V["plan"] if r["mechanic"].endswith("№2")][0]
    assert second["intermission"] and second["phase_name"] == "Ледяной шторм", second
    assert "{time:0:45,p3}" in third["mrt"] and "{time:1:05}" in V["plan"][0]["mrt"], (third["mrt"], V["plan"][0]["mrt"])
    assert [p["n"] for p in R["info"]["phases"]] == [1, 2, 3]
    assert X["pull_trend"]["rows"][0]["name"] == "Ледяная волна", X["pull_trend"]
    # Вайп: план покрывает и пики, до которых рейд не дошёл
    Rw = run_raid(FakeRaidClient(), DEMO_URL, 1, log=lambda m: None)
    assert any(r["my"] is None for r in Rw["extras"]["vs_top"]["rows"]), Rw["extras"]["vs_top"]["rows"]
    print("OK анализ: смерть нормирована, шум топа отсечён, дебаффы босса и выжимка на месте")


def test_spikes_dense_damage():
    """Бой с ровным плотным уроном: медиана высокая, но пики (и план сейвов) всё равно находятся;
    сейвы «по логу» у лекаря известного спека не угадываются (тринкеты, бафы, «Стазис (выпуск)»)."""
    from wcl_analyzer import game_data
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    f0, f1 = float(raw["fight"]["startTime"]), float(raw["fight"]["endTime"])
    det = raw["details"]
    ids = [int(p["id"]) for r in ("healers", "dps") for p in det.get(r) or []]
    boss = next(int(e["sourceID"]) for e in raw["taken"] if e.get("type") == "damage" and int(e.get("sourceID", -1)) not in ids)
    base = max(float(e.get("amount", 0) or 0) for e in raw["taken"] if e.get("type") == "damage")
    t = f0
    while t < f1:  # фон: каждую секунду по всем — столько же, сколько самый сильный удар
        raw["taken"] += [{"type": "damage", "timestamp": t, "sourceID": boss, "targetID": pid, "abilityGameID": 999001,
                          "amount": base * 0.4} for pid in ids]
        t += 1000
    R = analyze_raid(raw)
    assert R["extras"]["spikes"], "пиков нет при плотном уроне"
    assert game_data.spec_covered("Priest", "Holy") and not game_data.spec_covered("Nonexistent", "")
    healer = next(p for p in det["healers"])
    raw2 = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    raw2["report"]["masterData"]["abilities"].append({"gameID": 999002, "name": "Some Raid Trinket", "icon": "x.jpg"})
    raw2["casts"] = list(raw2["casts"]) + [{"type": "cast", "timestamp": f0 + 30_000, "sourceID": int(healer["id"]),
                                            "abilityGameID": 999002}]
    R2 = analyze_raid(raw2)
    assert not any(c["id"] == 999002 for c in R2["extras"]["raid_cds"]), "тринкет лекаря попал в сейвы"
    print("OK пики при плотном уроне; сейвы лекаря известного спека — только из таблицы")


def test_guide_buster_weak_hits():
    """Механика танков из гайда бьёт в 1–2 удара ближнего боя (как на эпохальном) — это танкбастер;
    та же механика тиками каждые 2 с — нет."""
    from wcl_analyzer import raid_tank as rt
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient, MELEE
    from wcl_analyzer.stats import median
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    tanks = [int(p["id"]) for p in raw["details"]["tanks"]]
    mel = [e for e in raw["taken"] if e.get("type") == "damage" and int(e.get("abilityGameID", 0)) == MELEE
           and int(e.get("targetID", -1)) in tanks]
    assert mel, "в демо нет ближнего боя по танкам"
    base, boss = median([float(e["amount"]) for e in mel]), int(mel[0]["sourceID"])
    f0, f1 = float(raw["fight"]["startTime"]), float(raw["fight"]["endTime"])
    raw["report"]["masterData"]["abilities"] += [{"gameID": 900061, "name": "Weak Slam", "type": 1},
                                                 {"gameID": 900062, "name": "Rotting Bite", "type": 1}]
    t, k = f0 + 20_000, 0
    while t < f1 - 5_000:
        raw["taken"].append({"type": "damage", "timestamp": t, "sourceID": boss, "targetID": tanks[k % 2],
                             "abilityGameID": 900061, "amount": base * 1.2})
        t, k = t + 30_000, k + 1
    t = f0 + 5_000
    while t < f1 - 5_000:
        raw["taken"].append({"type": "damage", "timestamp": t, "sourceID": boss, "targetID": tanks[0],
                             "abilityGameID": 900062, "amount": base * 1.2})
        t += 2_000
    raw["taken"].sort(key=lambda e: e["timestamp"])
    orig = rt._guide_busters
    rt._guide_busters = lambda boss: [{"id": None, "name": rt._key("Weak Slam")}, {"id": None, "name": rt._key("Rotting Bite")}]
    try:
        names = {b["name"] for b in analyze_raid(raw)["extras"]["tank"]["busters"]}
    finally:
        rt._guide_busters = orig
    assert "Weak Slam" in names, names
    assert "Rotting Bite" not in names, names
    print("OK танкбастер из гайда: слабый, но редкий удар — да; частые тики — нет")


def test_potions_zero_details():
    """Warcraft Logs отдаёт ноль зелий у всех (новые зелья не считает) — зелья берутся из кастов."""
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    for r in ("tanks", "healers", "dps"):
        for p in raw["details"].get(r) or []:
            p["potionUse"] = 0
    pid = int(raw["details"]["dps"][0]["id"])
    raw["report"]["masterData"]["abilities"].append({"gameID": 999101, "name": "Potion of Recklessness"})
    raw["casts"] = list(raw["casts"]) + [{"type": "cast", "timestamp": float(raw["fight"]["startTime"]) + 5000,
                                          "sourceID": pid, "abilityGameID": 999101}]
    c = analyze_raid(raw)["extras"]["consumables"]
    name = raw["details"]["dps"][0]["name"]
    assert name not in c["no_potion"] and c["potion_source"] == "касты", c
    print("OK зелья: ноль в playerDetails — считаем по кастам")


def test_kicks():
    """Прерывания: прервано/прошло, очередь успевает по откатам (каст каждые 5 с — нужно 3 человека с откатом 15 с),
    заметка MRT, лист Excel, строка в «Главном»."""
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    from wcl_analyzer.raid_kicks import kick_analysis
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    R = analyze_raid(raw)
    K = R["extras"]["kicks"]
    assert "error" not in K, K
    g = K["groups"][0]
    assert g["casts"] == g["kicked"] + g["missed"] and g["missed"] >= 1 and g["rotation"], g
    assert K["mrt"].startswith("Прерывания:") and f"{{spell:{g['id']}}}" in K["mrt"], K["mrt"]
    assert any("очередь на следующий пулл" in h for h in K["hints"]), K["hints"]
    with tempfile.TemporaryDirectory() as d:
        wb = load_workbook(write_raid_workbook(R, Path(d) / "r.xlsx"))
        assert "Прерывания" in wb.sheetnames
    # синтетика: враг кастует каждые 5 с, прерывания с откатом 15 с — в очереди трое, по кругу
    f0 = 1_000_000.0
    players = {i: {"name": f"P{i}", "cls": "Rogue", "spec": "Outlaw", "role": "dps"} for i in range(1, 6)}
    raw2 = {"report": {"masterData": {"actors": [{"id": 50, "gameID": 777, "name": "Caster", "type": "NPC"}],
                                       "abilities": []}},
            "fight": {"name": "Test"},
            "boss_casts": [{"type": "begincast", "timestamp": f0 + t * 1000, "sourceID": 50, "abilityGameID": 4242}
                           for t in range(10, 100, 5)],
            "interrupts": [{"type": "interrupt", "timestamp": f0 + t * 1000 + 500, "sourceID": 1, "targetID": 50,
                            "abilityGameID": 1766, "extraAbilityGameID": 4242} for t in range(10, 100, 15)],
            "casts": [{"type": "cast", "timestamp": f0 + t * 1000 + 500, "sourceID": 1, "abilityGameID": 1766}
                      for t in range(10, 100, 15)]}
    for t in range(15, 100, 5):
        if (t - 10) % 15:
            raw2["boss_casts"].append({"type": "cast", "timestamp": f0 + t * 1000 + 2000, "sourceID": 50, "abilityGameID": 4242})
    K2 = kick_analysis(raw2, players, lambda x: x, lambda ev: (float(ev["timestamp"]) - f0) / 1000,
                       lambda ab: "Shadow Bolt" if int(ab) == 4242 else f"Spell {ab}", 120.0)
    g2 = K2["groups"][0]
    assert g2["casts"] == 18 and g2["kicked"] == 6 and g2["missed"] == 12, g2
    assert len(g2["rotation"]) == 3 and g2["rotation"][0]["player"] == "P1" and g2["uncovered"] == 0, g2["rotation"]
    assert "P1" in K2["mrt"] and " > " in K2["mrt"], K2["mrt"]
    # два адда кастуют одновременно каждые 3 с, каждого прерывает свой — не «не успевают», а список прерывавших
    raw3 = {"report": {"masterData": {"actors": [{"id": 60, "gameID": 888, "name": "Add", "type": "NPC"},
                                                  {"id": 61, "gameID": 888, "name": "Add", "type": "NPC"}], "abilities": []}},
            "fight": {"name": "Test"}, "boss_casts": [], "interrupts": [], "casts": []}
    for src, kicker in ((60, 1), (61, 2)):
        for t in range(10, 40, 16):
            raw3["boss_casts"].append({"type": "begincast", "timestamp": f0 + t * 1000, "sourceID": src, "abilityGameID": 4343})
            raw3["interrupts"].append({"type": "interrupt", "timestamp": f0 + t * 1000 + 300, "sourceID": kicker,
                                       "targetID": src, "abilityGameID": 1766, "extraAbilityGameID": 4343})
    K3 = kick_analysis(raw3, players, lambda x: x, lambda ev: (float(ev["timestamp"]) - f0) / 1000,
                       lambda ab: f"Spell {ab}", 60.0)
    g3 = K3["groups"][0]
    assert g3["multi"] and g3["enemies"] == 2 and not g3["uncovered"] and {p["player"] for p in g3["rotation"]} == {"P1", "P2"}, g3
    assert not any("не успевают" in h for h in K3["hints"]), K3["hints"]
    print("OK прерывания: прервано/прошло, очередь по откатам, несколько аддов сразу, заметка MRT, лист Excel")


def test_healers():
    """Лекари: мана кончилась (Вейла), оверхил выше остальных (Таргун), в пики лечит меньше обычного (Осирон),
    внешний сейв на игрока, смерть в пик со свободным сейвом — только в пик (не от лужи), лист Excel."""
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, talent_data=[], save_talents=False)
    H = R["extras"]["heal"]
    assert "error" not in H, H
    by = {r["player"]: r for r in H["healers"]}
    assert by["Вейла"]["oom"] and by["Вейла"]["mana_end"] == 0 and by["Элария"]["mana_end"] > 0.3, by
    assert by["Таргун"]["overheal"] > by["Элария"]["overheal"] * 1.5, by
    assert by["Осирон"]["peak"] < 1 < by["Элария"]["peak"], by
    hs = " ".join(H["hints"])
    assert "Вейла: закончилась мана" in hs and "Таргун: оверхил" in hs and "Осирон" in hs, H["hints"]
    assert any(u["target"] == "Сайрена" and not u["died"] for u in H["externals"]), H["externals"]
    assert [m["player"] for m in H["missed"]] == ["Лиана"], H["missed"]
    assert any("закончилась мана" in l for l in R["brief"]), R["brief"]
    with tempfile.TemporaryDirectory() as d:
        assert "Лекари" in load_workbook(write_raid_workbook(R, Path(d) / "r.xlsx")).sheetnames
    # мана кончилась, но вернулась (зелье) — «без маны N с», а не «до конца боя»; Spellwarding — не от физического урона
    from wcl_analyzer.raid_heal import heal_analysis
    pl = {1: {"name": "Хил", "cls": "Paladin", "spec": "Holy", "role": "healer"},
          2: {"name": "Танк", "cls": "Warrior", "spec": "Protection", "role": "dps"}}
    seq = [(10, 0.5), (60, 0.03), (80, 0.02), (90, 0.4), (200, 0.2)]
    raw = {"fight": {"startTime": 0}, "heal_table": {"data": {"entries": [{"id": 1, "total": 1000, "overheal": 100}]}},
           "heal_res": {1: [{"timestamp": t * 1000, "classResources": [{"type": 0, "amount": v * 100, "max": 100}]} for t, v in seq]},
           "report": {"masterData": {"abilities": [{"gameID": 5, "name": "Smash", "type": 1}]}}, "casts": []}
    H2 = heal_analysis(raw, pl, lambda x: x, lambda ev: float(ev["timestamp"]) / 1000, lambda ab: f"Spell {ab}", 240.0,
                       [{"t": 100.0}], [{"id": 2, "t": 103.0, "time": "1:43", "player": "Танк", "ability": "Smash"}])
    r = H2["healers"][0]
    assert r["oom"] == "1:00" and r["oom_s"] == 30 and not r["oom_to_end"], r
    assert any("без маны 30 с" in h for h in H2["hints"]), H2["hints"]
    assert H2["missed"] and not any("Spellwarding" in f for f in H2["missed"][0]["free"]), H2["missed"]
    print("OK лекари: мана, оверхил, лечение в пики, внешние сейвы, смерть в пик со свободным сейвом, Excel")


def test_discord():
    """Сводка для Discord: без отсылок к вкладкам, ссылка без превью, разметка в именах экранирована,
    длинный вечер — на несколько сообщений, каждое до 2000 символов."""
    from wcl_analyzer.discord import boss_text, evening_messages
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, talent_data=[], save_talents=False)
    t = R["extras"]["discord"]
    assert t.startswith("**Демо-босс**") and "во вкладке" not in t and "<https://" in t and len(t) <= 1900, t
    assert boss_text({"info": {"boss": "Snake_Boss*"}, "brief": ["x_y"]}).startswith("**Snake\\_Boss\\***")
    S = {"info": {"title": "Вечер", "url": "https://www.warcraftlogs.com/reports/X"},
         "bosses": [{"boss": f"Босс {i}", "kill": i % 2 == 0, "boss_pct": 12.3, "duration": "5:00", "pulls": 3,
                     "brief": ["Первая смерть: " + "а" * 150, "Пики урона: " + "б" * 150]} for i in range(12)]}
    msgs = evening_messages(S)
    assert len(msgs) >= 2 and all(len(m) <= 1900 for m in msgs), [len(m) for m in msgs]
    assert msgs[0].startswith("**Вечер**") and msgs[-1].endswith("<https://www.warcraftlogs.com/reports/X>"), msgs[-1][-80:]
    assert sum(m.count("**Босс ") for m in msgs) == 12
    # вебхук: карточка пулла — заголовок со ссылкой, цвет по исходу, «Кому что поправить», без упоминаний
    from wcl_analyzer import discord as dc
    E = R["extras"]["discord_embed"]
    full, short = E["full"]["embeds"][0], E["short"]["embeds"][0]
    assert full["title"].startswith("Демо-босс") and full["url"].startswith("https://") and full["color"] == dc.COLOR_KILL, full
    assert full["fields"] and full["fields"][0]["name"] == "Кому что поправить" and "**" in full["fields"][0]["value"], full["fields"]
    assert not short["fields"] and short["description"] == full["description"]
    assert E["full"]["allowed_mentions"] == {"parse": []}
    size = len(full["title"]) + len(full["description"]) + sum(len(f["value"]) + len(f["name"]) for f in full["fields"])
    assert size < 6000 and all(len(f["value"]) <= 1024 for f in full["fields"]) and len(full["description"]) <= 4096
    many = {"info": {"boss": "B", "kill": False, "boss_pct": 12.5, "url": "https://x"}, "brief": ["x" * 900] * 9,
            "issues": [{"player": f"P{i}", "severity": 5, "text": "@everyone " + "y" * 600, "cls": "Monk", "spec": "Windwalker", "role": "DPS"}
                       for i in range(9)]}
    m = dc.pull_embed(many)["embeds"][0]
    assert len(m["fields"]) >= 2 and all(len(f["value"]) <= 1024 for f in m["fields"]) and m["color"] == dc.COLOR_WIPE
    assert "Танцующий с ветром (монах)" in m["fields"][0]["value"] and "(монах) (монах)" not in m["fields"][0]["value"], \
        m["fields"][0]["value"][:200]
    # способности — ссылками: в карточке и в тексте (там — без превью, в угловых скобках)
    L = R["extras"]["ability_links"]
    assert L.get("Ледяная волна", "").startswith("https://"), L
    assert "«[Ледяная волна](https://" in full["description"] and "«[Ледяная волна](<https://" in t, (full["description"][:300], t[:300])
    assert any("«[" in f["value"] for f in full["fields"]), full["fields"]
    lk = dc._linked("Танки: «Сокрушение» прикрыт (подробно — во вкладке «Танки»)", {"Сокрушение": "https://x/1"})
    assert lk == "Танки: «[Сокрушение](https://x/1)» прикрыт", lk
    assert dc._linked("от «A_b» — первая", {}) == "от «A\\_b» — первая"
    ml = dc.ability_links({"brief": ["Смерть от «Melee»"], "issues": [], "guide_links": {"Melee": "https://www.wowhead.com/ru/spell=1"}}, {})
    assert ml == {}, ml
    for bad in ("https://evil.com/api/webhooks/123456/abcdefghijklmnopqrstuvwxyz", "http://discord.com/api/webhooks/123456/abcdefghijklmnopqrstuvwxyz", ""):
        try:
            dc.check_webhook(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    hook = "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz_-0123"
    import requests as _rq
    sent = {}

    class _Resp:
        def __init__(self, code):
            self.status_code, self.text = code, ""
    orig = _rq.post
    try:
        _rq.post = lambda url, json=None, timeout=None, params=None: (sent.update(url=url, json=json), _Resp(204))[1]
        dc.send_webhook(hook, {"embeds": [{"title": "t"}], "allowed_mentions": {"parse": ["everyone"]}})
        assert sent["url"] == hook and sent["json"]["allowed_mentions"] == {"parse": []}, sent
        _rq.post = lambda *a, **k: _Resp(404)
        try:
            dc.send_webhook(hook, {"embeds": []})
            raise AssertionError("404 не замечен")
        except RuntimeError as e:
            assert "вебхук" in str(e)
    finally:
        _rq.post = orig
    print("OK Discord: сводка боя и вечера, деление на сообщения, карточка пулла для вебхука без упоминаний")


def test_events_multi_no_unused_var():
    """Выборки по другим пуллам (fightIDs: [n]) — без объявленной, но неиспользуемой переменной $fid:
    иначе GraphQL отклоняет запрос и программа до конца разбора качала всё по одному."""
    from wcl_analyzer.api import MemoryCache, WCLClient
    cl = WCLClient("id", "secret", MemoryCache(5))
    seen = []

    def fake_query(q, v=None, **kw):
        seen.append((q, v))
        return {"reportData": {"report": {"e0": {"data": [{"type": "death"}], "nextPageTimestamp": None}}}}
    cl.query = fake_query
    out = cl.events_multi("CODE", 5, 0, 1000, {"pull_4": {"data_type": "Deaths", "fight_id": 4, "start": 0, "end": 10}})
    q, v = seen[0]
    assert "$fid" not in q and "fid" not in v and out["pull_4"] == [{"type": "death"}], (q, v)
    cl.events_multi("CODE", 5, 0, 1000, {"casts": {"data_type": "Casts"}})
    q, v = seen[1]
    assert "$fid: [Int]" in q and v["fid"] == [5], (q, v)
    print("OK пакетный запрос: без неиспользуемой переменной $fid")


if __name__ == "__main__":
    test_analysis_quality()


def test_rotation_score():
    from wcl_analyzer.demo import demo_logs
    tops, me = demo_logs(5)
    ref = build_reference(tops, me=me)

    def score():
        return compare(me, ref, calibrate=False).brief["rotation_score"]

    original = score()
    assert 0 < original["total"] < 100
    assert [x["weight"] for x in original["parts"]] == [30, 45, 25]
    assert sum(x["points"] for x in original["parts"]) == original["total"]
    assert original["n"] == 5
    me.dps *= 2
    assert score() == original
    me.casts = [c for c in me.casts if ref.spells.get(c.id) is None or
                ref.spells[c.id].category != "offensive"]
    without_cd = score()
    assert without_cd["parts"][2]["points"] == 0 and without_cd["total"] < original["total"]
    uses = ref.agg["cd_uses"]
    ref.agg["cd_uses"] = {}
    assert [x["weight"] for x in score()["parts"]] == [40, 60]
    ref.agg["cd_uses"] = uses
    me.site_url = "https://forever.warcraftlogs.com"
    assert score() is None
    me.site_url = None
    me.spec = "Fire"
    assert score() is None
    me.spec = "Frost"
    me.casts = []
    assert score() is None


def test_raid_rotation():
    """Ротация всего рейда: все DPS разобраны, общие проблемы найдены, Excel собирается."""
    import json
    import tempfile
    from wcl_analyzer import web
    from wcl_analyzer.raid_rotation import run_demo
    R = run_demo(log=lambda m: None)
    ok = [r for r in R["rows"] if "error" not in r]
    assert len(ok) == 5, R["rows"]
    worst = min(ok, key=lambda r: r["gap"])
    assert worst["name"] == "Ильвен" and worst["actions"][0]["title"].startswith("Смерть"), worst["actions"]
    best = max(ok, key=lambda r: r["gap"])
    assert best["name"] == "Кассия", best["name"]
    assert any("у 3 из 5" in line for line in R["brief"]), R["brief"]
    job = {"id": "t", "progress": 0.0, "log": []}
    web._run_raid_rotation(job, {"mode": "raidrot", "demo": True}, None, lambda m: None)
    assert len(json.dumps(job["result"])) < 2_000_000 and job["xlsx"]
    from openpyxl import load_workbook
    with tempfile.NamedTemporaryFile(suffix=".xlsx") as f:
        f.write(job["xlsx"]); f.flush()
        wb = load_workbook(f.name)
        assert wb.sheetnames[:2] == ["Ротация рейда", "Что исправить"] and "Ильвен" in wb.sheetnames, wb.sheetnames
        scores = {p["name"]:p["detail"]["brief"]["rotation_score"]["total"] for p in job["result"]["players"]}
        assert {row[0]:row[14] for row in wb["Ротация рейда"].values if row[0] in scores} == scores
    print("OK ротация рейда: 5 DPS, общие проблемы, переход к игроку, Excel")


def test_spikes_dense_damage():
    """Бой с ровным плотным уроном: медиана высокая, но пики (и план сейвов) всё равно находятся;
    сейвы «по логу» у лекаря известного спека не угадываются (тринкеты, бафы, «Стазис (выпуск)»)."""
    from wcl_analyzer import game_data
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    f0, f1 = float(raw["fight"]["startTime"]), float(raw["fight"]["endTime"])
    det = raw["details"]
    ids = [int(p["id"]) for r in ("healers", "dps") for p in det.get(r) or []]
    boss = next(int(e["sourceID"]) for e in raw["taken"] if e.get("type") == "damage" and int(e.get("sourceID", -1)) not in ids)
    base = max(float(e.get("amount", 0) or 0) for e in raw["taken"] if e.get("type") == "damage")
    t = f0
    while t < f1:  # фон: каждую секунду по всем — столько же, сколько самый сильный удар
        raw["taken"] += [{"type": "damage", "timestamp": t, "sourceID": boss, "targetID": pid, "abilityGameID": 999001,
                          "amount": base * 0.4} for pid in ids]
        t += 1000
    R = analyze_raid(raw)
    assert R["extras"]["spikes"], "пиков нет при плотном уроне"
    assert game_data.spec_covered("Priest", "Holy") and not game_data.spec_covered("Nonexistent", "")
    healer = next(p for p in det["healers"])
    raw2 = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    raw2["report"]["masterData"]["abilities"].append({"gameID": 999002, "name": "Some Raid Trinket", "icon": "x.jpg"})
    raw2["casts"] = list(raw2["casts"]) + [{"type": "cast", "timestamp": f0 + 30_000, "sourceID": int(healer["id"]),
                                            "abilityGameID": 999002}]
    R2 = analyze_raid(raw2)
    assert not any(c["id"] == 999002 for c in R2["extras"]["raid_cds"]), "тринкет лекаря попал в сейвы"
    print("OK пики при плотном уроне; сейвы лекаря известного спека — только из таблицы")


def test_guide_buster_weak_hits():
    """Механика танков из гайда бьёт в 1–2 удара ближнего боя (как на эпохальном) — это танкбастер;
    та же механика тиками каждые 2 с — нет."""
    from wcl_analyzer import raid_tank as rt
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient, MELEE
    from wcl_analyzer.stats import median
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    tanks = [int(p["id"]) for p in raw["details"]["tanks"]]
    mel = [e for e in raw["taken"] if e.get("type") == "damage" and int(e.get("abilityGameID", 0)) == MELEE
           and int(e.get("targetID", -1)) in tanks]
    assert mel, "в демо нет ближнего боя по танкам"
    base, boss = median([float(e["amount"]) for e in mel]), int(mel[0]["sourceID"])
    f0, f1 = float(raw["fight"]["startTime"]), float(raw["fight"]["endTime"])
    raw["report"]["masterData"]["abilities"] += [{"gameID": 900061, "name": "Weak Slam", "type": 1},
                                                 {"gameID": 900062, "name": "Rotting Bite", "type": 1}]
    t, k = f0 + 20_000, 0
    while t < f1 - 5_000:
        raw["taken"].append({"type": "damage", "timestamp": t, "sourceID": boss, "targetID": tanks[k % 2],
                             "abilityGameID": 900061, "amount": base * 1.2})
        t, k = t + 30_000, k + 1
    t = f0 + 5_000
    while t < f1 - 5_000:
        raw["taken"].append({"type": "damage", "timestamp": t, "sourceID": boss, "targetID": tanks[0],
                             "abilityGameID": 900062, "amount": base * 1.2})
        t += 2_000
    raw["taken"].sort(key=lambda e: e["timestamp"])
    orig = rt._guide_busters
    rt._guide_busters = lambda boss: [{"id": None, "name": rt._key("Weak Slam")}, {"id": None, "name": rt._key("Rotting Bite")}]
    try:
        names = {b["name"] for b in analyze_raid(raw)["extras"]["tank"]["busters"]}
    finally:
        rt._guide_busters = orig
    assert "Weak Slam" in names, names
    assert "Rotting Bite" not in names, names
    print("OK танкбастер из гайда: слабый, но редкий удар — да; частые тики — нет")


def test_potions_zero_details():
    """Warcraft Logs отдаёт ноль зелий у всех (новые зелья не считает) — зелья берутся из кастов."""
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    for r in ("tanks", "healers", "dps"):
        for p in raw["details"].get(r) or []:
            p["potionUse"] = 0
    pid = int(raw["details"]["dps"][0]["id"])
    raw["report"]["masterData"]["abilities"].append({"gameID": 999101, "name": "Potion of Recklessness"})
    raw["casts"] = list(raw["casts"]) + [{"type": "cast", "timestamp": float(raw["fight"]["startTime"]) + 5000,
                                          "sourceID": pid, "abilityGameID": 999101}]
    c = analyze_raid(raw)["extras"]["consumables"]
    name = raw["details"]["dps"][0]["name"]
    assert name not in c["no_potion"] and c["potion_source"] == "касты", c
    print("OK зелья: ноль в playerDetails — считаем по кастам")


def test_kicks():
    """Прерывания: прервано/прошло, очередь успевает по откатам (каст каждые 5 с — нужно 3 человека с откатом 15 с),
    заметка MRT, лист Excel, строка в «Главном»."""
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    from wcl_analyzer.raid_kicks import kick_analysis
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    R = analyze_raid(raw)
    K = R["extras"]["kicks"]
    assert "error" not in K, K
    g = K["groups"][0]
    assert g["casts"] == g["kicked"] + g["missed"] and g["missed"] >= 1 and g["rotation"], g
    assert K["mrt"].startswith("Прерывания:") and f"{{spell:{g['id']}}}" in K["mrt"], K["mrt"]
    assert any("очередь на следующий пулл" in h for h in K["hints"]), K["hints"]
    with tempfile.TemporaryDirectory() as d:
        wb = load_workbook(write_raid_workbook(R, Path(d) / "r.xlsx"))
        assert "Прерывания" in wb.sheetnames
    # синтетика: враг кастует каждые 5 с, прерывания с откатом 15 с — в очереди трое, по кругу
    f0 = 1_000_000.0
    players = {i: {"name": f"P{i}", "cls": "Rogue", "spec": "Outlaw", "role": "dps"} for i in range(1, 6)}
    raw2 = {"report": {"masterData": {"actors": [{"id": 50, "gameID": 777, "name": "Caster", "type": "NPC"}],
                                       "abilities": []}},
            "fight": {"name": "Test"},
            "boss_casts": [{"type": "begincast", "timestamp": f0 + t * 1000, "sourceID": 50, "abilityGameID": 4242}
                           for t in range(10, 100, 5)],
            "interrupts": [{"type": "interrupt", "timestamp": f0 + t * 1000 + 500, "sourceID": 1, "targetID": 50,
                            "abilityGameID": 1766, "extraAbilityGameID": 4242} for t in range(10, 100, 15)],
            "casts": [{"type": "cast", "timestamp": f0 + t * 1000 + 500, "sourceID": 1, "abilityGameID": 1766}
                      for t in range(10, 100, 15)]}
    for t in range(15, 100, 5):
        if (t - 10) % 15:
            raw2["boss_casts"].append({"type": "cast", "timestamp": f0 + t * 1000 + 2000, "sourceID": 50, "abilityGameID": 4242})
    K2 = kick_analysis(raw2, players, lambda x: x, lambda ev: (float(ev["timestamp"]) - f0) / 1000,
                       lambda ab: "Shadow Bolt" if int(ab) == 4242 else f"Spell {ab}", 120.0)
    g2 = K2["groups"][0]
    assert g2["casts"] == 18 and g2["kicked"] == 6 and g2["missed"] == 12, g2
    assert len(g2["rotation"]) == 3 and g2["rotation"][0]["player"] == "P1" and g2["uncovered"] == 0, g2["rotation"]
    assert "P1" in K2["mrt"] and " > " in K2["mrt"], K2["mrt"]
    # два адда кастуют одновременно каждые 3 с, каждого прерывает свой — не «не успевают», а список прерывавших
    raw3 = {"report": {"masterData": {"actors": [{"id": 60, "gameID": 888, "name": "Add", "type": "NPC"},
                                                  {"id": 61, "gameID": 888, "name": "Add", "type": "NPC"}], "abilities": []}},
            "fight": {"name": "Test"}, "boss_casts": [], "interrupts": [], "casts": []}
    for src, kicker in ((60, 1), (61, 2)):
        for t in range(10, 40, 16):
            raw3["boss_casts"].append({"type": "begincast", "timestamp": f0 + t * 1000, "sourceID": src, "abilityGameID": 4343})
            raw3["interrupts"].append({"type": "interrupt", "timestamp": f0 + t * 1000 + 300, "sourceID": kicker,
                                       "targetID": src, "abilityGameID": 1766, "extraAbilityGameID": 4343})
    K3 = kick_analysis(raw3, players, lambda x: x, lambda ev: (float(ev["timestamp"]) - f0) / 1000,
                       lambda ab: f"Spell {ab}", 60.0)
    g3 = K3["groups"][0]
    assert g3["multi"] and g3["enemies"] == 2 and not g3["uncovered"] and {p["player"] for p in g3["rotation"]} == {"P1", "P2"}, g3
    assert not any("не успевают" in h for h in K3["hints"]), K3["hints"]
    print("OK прерывания: прервано/прошло, очередь по откатам, несколько аддов сразу, заметка MRT, лист Excel")


def test_healers():
    """Лекари: мана кончилась (Вейла), оверхил выше остальных (Таргун), в пики лечит меньше обычного (Осирон),
    внешний сейв на игрока, смерть в пик со свободным сейвом — только в пик (не от лужи), лист Excel."""
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, talent_data=[], save_talents=False)
    H = R["extras"]["heal"]
    assert "error" not in H, H
    by = {r["player"]: r for r in H["healers"]}
    assert by["Вейла"]["oom"] and by["Вейла"]["mana_end"] == 0 and by["Элария"]["mana_end"] > 0.3, by
    assert by["Таргун"]["overheal"] > by["Элария"]["overheal"] * 1.5, by
    assert by["Осирон"]["peak"] < 1 < by["Элария"]["peak"], by
    hs = " ".join(H["hints"])
    assert "Вейла: закончилась мана" in hs and "Таргун: оверхил" in hs and "Осирон" in hs, H["hints"]
    assert any(u["target"] == "Сайрена" and not u["died"] for u in H["externals"]), H["externals"]
    assert [m["player"] for m in H["missed"]] == ["Лиана"], H["missed"]
    assert any("закончилась мана" in l for l in R["brief"]), R["brief"]
    with tempfile.TemporaryDirectory() as d:
        assert "Лекари" in load_workbook(write_raid_workbook(R, Path(d) / "r.xlsx")).sheetnames
    # мана кончилась, но вернулась (зелье) — «без маны N с», а не «до конца боя»; Spellwarding — не от физического урона
    from wcl_analyzer.raid_heal import heal_analysis
    pl = {1: {"name": "Хил", "cls": "Paladin", "spec": "Holy", "role": "healer"},
          2: {"name": "Танк", "cls": "Warrior", "spec": "Protection", "role": "dps"}}
    seq = [(10, 0.5), (60, 0.03), (80, 0.02), (90, 0.4), (200, 0.2)]
    raw = {"fight": {"startTime": 0}, "heal_table": {"data": {"entries": [{"id": 1, "total": 1000, "overheal": 100}]}},
           "heal_res": {1: [{"timestamp": t * 1000, "classResources": [{"type": 0, "amount": v * 100, "max": 100}]} for t, v in seq]},
           "report": {"masterData": {"abilities": [{"gameID": 5, "name": "Smash", "type": 1}]}}, "casts": []}
    H2 = heal_analysis(raw, pl, lambda x: x, lambda ev: float(ev["timestamp"]) / 1000, lambda ab: f"Spell {ab}", 240.0,
                       [{"t": 100.0}], [{"id": 2, "t": 103.0, "time": "1:43", "player": "Танк", "ability": "Smash"}])
    r = H2["healers"][0]
    assert r["oom"] == "1:00" and r["oom_s"] == 30 and not r["oom_to_end"], r
    assert any("без маны 30 с" in h for h in H2["hints"]), H2["hints"]
    assert H2["missed"] and not any("Spellwarding" in f for f in H2["missed"][0]["free"]), H2["missed"]
    print("OK лекари: мана, оверхил, лечение в пики, внешние сейвы, смерть в пик со свободным сейвом, Excel")


def test_discord():
    """Сводка для Discord: без отсылок к вкладкам, ссылка без превью, разметка в именах экранирована,
    длинный вечер — на несколько сообщений, каждое до 2000 символов."""
    from wcl_analyzer.discord import boss_text, evening_messages
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, talent_data=[], save_talents=False)
    t = R["extras"]["discord"]
    assert t.startswith("**Демо-босс**") and "во вкладке" not in t and "<https://" in t and len(t) <= 1900, t
    assert boss_text({"info": {"boss": "Snake_Boss*"}, "brief": ["x_y"]}).startswith("**Snake\\_Boss\\***")
    S = {"info": {"title": "Вечер", "url": "https://www.warcraftlogs.com/reports/X"},
         "bosses": [{"boss": f"Босс {i}", "kill": i % 2 == 0, "boss_pct": 12.3, "duration": "5:00", "pulls": 3,
                     "brief": ["Первая смерть: " + "а" * 150, "Пики урона: " + "б" * 150]} for i in range(12)]}
    msgs = evening_messages(S)
    assert len(msgs) >= 2 and all(len(m) <= 1900 for m in msgs), [len(m) for m in msgs]
    assert msgs[0].startswith("**Вечер**") and msgs[-1].endswith("<https://www.warcraftlogs.com/reports/X>"), msgs[-1][-80:]
    assert sum(m.count("**Босс ") for m in msgs) == 12
    # вебхук: карточка пулла — заголовок со ссылкой, цвет по исходу, «Кому что поправить», без упоминаний
    from wcl_analyzer import discord as dc
    E = R["extras"]["discord_embed"]
    full, short = E["full"]["embeds"][0], E["short"]["embeds"][0]
    assert full["title"].startswith("Демо-босс") and full["url"].startswith("https://") and full["color"] == dc.COLOR_KILL, full
    assert full["fields"] and full["fields"][0]["name"] == "Кому что поправить" and "**" in full["fields"][0]["value"], full["fields"]
    assert not short["fields"] and short["description"] == full["description"]
    assert E["full"]["allowed_mentions"] == {"parse": []}
    size = len(full["title"]) + len(full["description"]) + sum(len(f["value"]) + len(f["name"]) for f in full["fields"])
    assert size < 6000 and all(len(f["value"]) <= 1024 for f in full["fields"]) and len(full["description"]) <= 4096
    many = {"info": {"boss": "B", "kill": False, "boss_pct": 12.5, "url": "https://x"}, "brief": ["x" * 900] * 9,
            "issues": [{"player": f"P{i}", "severity": 5, "text": "@everyone " + "y" * 600, "cls": "Monk", "spec": "Windwalker", "role": "DPS"}
                       for i in range(9)]}
    m = dc.pull_embed(many)["embeds"][0]
    assert len(m["fields"]) >= 2 and all(len(f["value"]) <= 1024 for f in m["fields"]) and m["color"] == dc.COLOR_WIPE
    assert "Танцующий с ветром (монах)" in m["fields"][0]["value"] and "(монах) (монах)" not in m["fields"][0]["value"], \
        m["fields"][0]["value"][:200]
    # способности — ссылками: в карточке и в тексте (там — без превью, в угловых скобках)
    L = R["extras"]["ability_links"]
    assert L.get("Ледяная волна", "").startswith("https://"), L
    assert "«[Ледяная волна](https://" in full["description"] and "«[Ледяная волна](<https://" in t, (full["description"][:300], t[:300])
    assert any("«[" in f["value"] for f in full["fields"]), full["fields"]
    lk = dc._linked("Танки: «Сокрушение» прикрыт (подробно — во вкладке «Танки»)", {"Сокрушение": "https://x/1"})
    assert lk == "Танки: «[Сокрушение](https://x/1)» прикрыт", lk
    assert dc._linked("от «A_b» — первая", {}) == "от «A\\_b» — первая"
    ml = dc.ability_links({"brief": ["Смерть от «Melee»"], "issues": [], "guide_links": {"Melee": "https://www.wowhead.com/ru/spell=1"}}, {})
    assert ml == {}, ml
    for bad in ("https://evil.com/api/webhooks/123456/abcdefghijklmnopqrstuvwxyz", "http://discord.com/api/webhooks/123456/abcdefghijklmnopqrstuvwxyz", ""):
        try:
            dc.check_webhook(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    hook = "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz_-0123"
    import requests as _rq
    sent = {}

    class _Resp:
        def __init__(self, code):
            self.status_code, self.text = code, ""
    orig = _rq.post
    try:
        _rq.post = lambda url, json=None, timeout=None, params=None: (sent.update(url=url, json=json), _Resp(204))[1]
        dc.send_webhook(hook, {"embeds": [{"title": "t"}], "allowed_mentions": {"parse": ["everyone"]}})
        assert sent["url"] == hook and sent["json"]["allowed_mentions"] == {"parse": []}, sent
        _rq.post = lambda *a, **k: _Resp(404)
        try:
            dc.send_webhook(hook, {"embeds": []})
            raise AssertionError("404 не замечен")
        except RuntimeError as e:
            assert "вебхук" in str(e)
    finally:
        _rq.post = orig
    print("OK Discord: сводка боя и вечера, деление на сообщения, карточка пулла для вебхука без упоминаний")


def test_events_multi_no_unused_var():
    """Выборки по другим пуллам (fightIDs: [n]) — без объявленной, но неиспользуемой переменной $fid:
    иначе GraphQL отклоняет запрос и программа до конца разбора качала всё по одному."""
    from wcl_analyzer.api import MemoryCache, WCLClient
    cl = WCLClient("id", "secret", MemoryCache(5))
    seen = []

    def fake_query(q, v=None, **kw):
        seen.append((q, v))
        return {"reportData": {"report": {"e0": {"data": [{"type": "death"}], "nextPageTimestamp": None}}}}
    cl.query = fake_query
    out = cl.events_multi("CODE", 5, 0, 1000, {"pull_4": {"data_type": "Deaths", "fight_id": 4, "start": 0, "end": 10}})
    q, v = seen[0]
    assert "$fid" not in q and "fid" not in v and out["pull_4"] == [{"type": "death"}], (q, v)
    cl.events_multi("CODE", 5, 0, 1000, {"casts": {"data_type": "Casts"}})
    q, v = seen[1]
    assert "$fid: [Int]" in q and v["fid"] == [5], (q, v)
    print("OK пакетный запрос: без неиспользуемой переменной $fid")


if __name__ == "__main__":
    test_rotation_score()
    test_raid_rotation()


def test_batched_fetch():
    """Пакетный запрос (все выборки игрока одним GraphQL) даёт те же данные, что и десять отдельных."""
    import re
    from wcl_analyzer.api import Cache, WCLClient
    from wcl_analyzer.logs import _fetch_raw_batched, fetch_raw

    fake = FakeClient()
    code = "TOPREPORT001"
    report = fake.report(code)
    fight = report["fights"][0]
    actor = report["masterData"]["actors"][0]

    class Batched(WCLClient):
        calls = 0

        def query(self, q, variables=None, use_cache=True, max_age_s=None):
            Batched.calls += 1
            rep = {}
            for alias, args in re.findall(r"(e\d+): events\(([^)]*)\)", q):
                kv = dict(re.findall(r"(\w+): ([^,]+)", args))
                data = fake.events(code, 1, float(kv["startTime"]), float(kv["endTime"]), kv["dataType"],
                                   source_id=int(kv["sourceID"]) if "sourceID" in kv else None,
                                   target_id=int(kv["targetID"]) if "targetID" in kv else None,
                                   hostility=kv.get("hostilityType"))
                rep[alias] = {"data": data, "nextPageTimestamp": None}
            for alias in re.findall(r"(t\d+): table\(", q):
                rep[alias] = {"data": fake.damage_table(code, 1, actor["id"])}
            return {"reportData": {"report": rep}}

    class FakeRes(FakeClient):
        def events(self, *a, **k):
            return [] if a[4] == "Resources" else super().events(*a, **k)

    fake = FakeRes()
    from wcl_analyzer.api import MemoryCache
    b = Batched("id", "secret", MemoryCache(), verbose=False)
    got = _fetch_raw_batched(b, report, fight, actor["id"], False)
    want = fetch_raw(fake, report, fight, actor["id"])
    for k in ("casts", "buffs", "debuffs", "dmg_taken", "deaths", "boss_casts", "combatant", "boss_debuffs"):
        assert len(got[k]) == len(want[k]), (k, len(got[k]), len(want[k]))
    assert got["dmg_table"] == want["dmg_table"] and Batched.calls == 1, Batched.calls
    print("OK пакетный запрос: те же данные одним запросом вместо", 10)


def test_limit_no_hang():
    """Исчерпан часовой лимит: поиск боя сразу объясняет, а не висит; запрос лимита не зацикливается."""
    import time as _t

    from wcl_analyzer.api import MemoryCache, WCLClient, WCLError

    class Resp:
        status_code = 429
        text = "Too many requests"

        def json(self):
            return {}

    class Sess:
        posts = 0

        def post(self, url, **k):
            Sess.posts += 1
            if "token" in url:
                r = Resp(); r.status_code = 200; r.json = lambda: {"access_token": "t", "expires_in": 3600}
                return r
            return Resp()

    c = WCLClient("id", "secret", MemoryCache(), verbose=False)
    c.session = Sess()
    c.max_wait_s = 0
    t0 = _t.time()
    try:
        c.query("query { x }")
        raise AssertionError("должна быть ошибка")
    except WCLError as e:
        assert "лимит" in str(e) and "мин" in str(e), e
    assert _t.time() - t0 < 2 and Sess.posts < 6, Sess.posts
    print("OK лимит: поиск боя сразу сообщает о лимите, без зависания")


def test_pick_by_percentile():
    """Отбор игроков для ротации рейда по процентилю и ilvl% из рейтингов WCL."""
    from wcl_analyzer.collect import inspect_report
    from wcl_analyzer.raid_demo import CODE, DEMO_URL, FakeRaidClient
    from wcl_analyzer.raid_rotation import parse_pick, pick_players
    c = FakeRaidClient()
    kill = next(f for f in c.report(CODE)["fights"] if f.get("kill"))
    wipe = next(f for f in c.report(CODE)["fights"] if not f.get("kill"))
    insp = inspect_report(c, DEMO_URL, kill["id"])
    dps = [p for p in insp["players"] if p["role"] == "DPS"]
    assert all(p["rank"] is not None and p["ilvl"] is not None for p in insp["players"])
    assert parse_pick("rank:50") == ("rank", 50.0) and parse_pick("x:50") is None and parse_pick("rank:100") is None
    keep, out = pick_players(dps, "rank:50", log=lambda m: None)
    assert keep and all(p["rank"] <= 50 for p in keep) and all(p["rank"] > 50 for p in out)
    assert len(keep) + len(out) == len(dps)
    k2, _ = pick_players(dps, "ilvl:75", log=lambda m: None)
    assert all(p["ilvl"] <= 75 for p in k2)
    all_, none_ = pick_players(dps, None)
    assert all_ == dps and not none_
    # у вайпа рейтингов нет — разбираются все
    wd = [p for p in inspect_report(c, DEMO_URL, wipe["id"])["players"] if p["role"] == "DPS"]
    msgs = []
    k3, _ = pick_players(wd, "rank:25", log=msgs.append)
    assert k3 == wd and "нет рейтингов" in msgs[0]
    try:
        pick_players([{**p, "rank": 80.0} for p in dps], "rank:50", log=lambda m: None)
        raise AssertionError("должна быть ошибка: никто не прошёл отбор")
    except LookupError as e:
        assert "порог выше" in str(e)
    # вкладка «Рейдовые кулдауны в пики урона» в разборе игрока
    from wcl_analyzer import web
    job = {"id": "t", "progress": 0.0, "log": []}
    web._run_player(job, {"demo": True}, None, lambda m: None)
    import json
    assert "raid_peaks" not in job["result"], "полученный урон и сейвы — вкладка разбора рейда, не разбора игрока"
    # сравнение талантов с топом
    T = job["result"]["talents"]
    kinds = {r["kind"] for r in T["rows"]}
    assert {"missing", "choice"} <= kinds, kinds
    branches = {r["branch"] for r in T["rows"]}
    assert {"Класс", "Специализация", "Героическая: Вестник льда"} <= branches, branches
    assert T["hero"]["my"] == "Вестник льда" and T["hero_same_n"] >= 3
    # таланты, у которых в событии нет номера узла, находятся по справочнику
    from wcl_analyzer.talents import _picks, demo_tree_data, spec_tree
    nodes = spec_tree(demo_tree_data(), "Mage", "Frost")["nodes"]
    by_entry = {e: nid for nid, nd in nodes.items() for e in nd["entries"]}
    class _L:
        talent_tree = [(0, 1003, 1), (5004, 1004, 1)]
    assert _picks(_L(), by_entry) == {5003: (1003, 1), 5004: (1004, 1)}
    assert T["has_names"] and all(not r["name"].startswith("узел") for r in T["rows"])
    json.dumps(T)
    import openpyxl, io
    wb = openpyxl.load_workbook(io.BytesIO(job["xlsx"]))
    if wb is not None:
        assert "Таланты" in wb.sheetnames
    print(f"OK отбор по процентилю: ≤50% — {len(keep)} из {len(dps)} DPS, вайп — все")


def test_real_talent_data():
    """Если есть интернет (на GitHub — есть): настоящий справочник Raidbots читается правильно."""
    from wcl_analyzer import talents
    talents._MEM.clear()
    data = talents.load_tree_data(log=lambda m: None, save=False)
    talents._MEM.clear()
    if not data:
        print("ПРОПУЩЕН справочник талантов: нет доступа к Raidbots")
        print("::notice title=Справочник талантов::пропущен — нет доступа к Raidbots")
        return
    # каждый спек справочника разбирается без ошибок, а у лекарей находятся их рейдовые кулдауны
    from wcl_analyzer.raid_cds import candidates
    n_specs, found_cd = 0, 0
    for spec_data in data:
        cls, spec = spec_data.get("className"), spec_data.get("specName")
        t = talents.spec_tree(data, cls, spec)
        assert t and len(t["nodes"]) > 30, (cls, spec)
        n_specs += 1
        spells = {e[1] for n in t["nodes"].values() for e in n["entries"].values() if e[1]}
        for sid, name, _cd, core, _en in candidates(cls, spec):
            if sid in spells:
                found_cd += 1
    for cls, spec in (("Mage", "Frost"), ("Priest", "Holy"), ("Evoker", "Preservation")):
        t = talents.spec_tree(data, cls, spec)
        assert any(n["choice"] for n in t["nodes"].values()), "нет узлов выбора"
        assert any(n["part"] == "hero" and n["sub"] for n in t["nodes"].values()), "нет героических узлов"
        assert t["subs"], "нет названий героических веток"
    print(f"::notice title=Рейдовые кулдауны::в справочнике талантов найдено {found_cd} кулдаунов из таблицы сейвов, спеков {n_specs}")
    print(f"OK справочник талантов Raidbots: {len(data)} спеков, героические ветки, узлы выбора")
    print(f"::notice title=Справочник талантов::прочитан, {len(data)} спеков")


def test_same_difficulty():
    """Эталон собирается только из боёв той же сложности: бой другой сложности в рейтинге пропускается."""
    import copy
    from wcl_analyzer.collect import collect_reference
    c = FakeClient()
    my = c.reports["MYREPORT0001"]["fights"][0]
    diff = int(my.get("difficulty") or 5)
    # лучший лог рейтинга подменяем на бой другой сложности
    best = c.ranks[0]["report"]["code"]
    c.reports[best] = copy.deepcopy(c.reports[best])
    for f in c.reports[best]["fights"]:
        f["difficulty"] = 4 if diff != 4 else 5
    msgs = []
    logs, _ = collect_reference(c, int(my["encounterID"]), "Mage", "Frost", diff, top_n=5, log=msgs.append, save=False)
    assert all(lg.report_code != best for lg in logs), "бой другой сложности попал в эталон"
    assert any("другая сложность" in m for m in msgs), msgs
    assert len(logs) == 5 and all(lg.difficulty == diff for lg in logs)
    try:
        collect_reference(c, int(my["encounterID"]), "Mage", "Frost", 0, top_n=5, log=lambda m: None, save=False)
        raise AssertionError("без сложности эталон собираться не должен")
    except LookupError as e:
        assert "сложность" in str(e)
    print("OK сложность: эталон только из боёв той же сложности, бой другой сложности пропущен")


def test_two_references():
    """Героический бой: эталон 1 — героический топ, эталон 2 — эпохальный; у каждого свой Excel."""
    import copy
    from wcl_analyzer import web

    class TwoDiff(FakeClient):
        def __init__(self):
            super().__init__()
            self.heroic = []
            for rk in self.ranks:
                code = rk["report"]["code"]
                hcode = "H" + code[1:]
                rep = copy.deepcopy(self.reports[code])
                rep["code"] = hcode
                for f in rep["fights"]:
                    f["difficulty"] = 4
                self.reports[hcode], self.raws[hcode] = rep, self.raws[code]
                self.heroic.append({**rk, "report": {**rk["report"], "code": hcode}})
            for f in self.reports["MYREPORT0001"]["fights"]:
                f["difficulty"] = 4

        def rankings(self, encounter_id, class_name, spec_name, difficulty, page=1, force=False, max_age_s=None):
            out = super().rankings(encounter_id, class_name, spec_name, difficulty, page, force, max_age_s)
            if difficulty == 4:
                out = {**out, "characterRankings": {"rankings": self.heroic, "hasMorePages": False}}
            return out

    c = TwoDiff()
    old = web.CLIENT_FACTORY
    web.CLIENT_FACTORY = lambda creds: c
    try:
        job = {"id": "two", "progress": 0.0, "log": []}
        web._run_player(job, {"url": "https://www.warcraftlogs.com/reports/MYREPORT0001#fight=1&source=7",
                              "fight": "1", "actor": "7", "ref": "top10"}, ("a", "b"), lambda m: None)
    finally:
        web.CLIENT_FACTORY = old
    R = job["result"]
    assert R["info"]["ref_difficulty"] == "героический" and R["info"]["ref_same_diff"] == R["info"]["ref_n"]
    A = R.get("alt")
    assert A and A["info"]["ref_difficulty"] == "эпохальный" and A["info"]["ref_same_diff"] == 0, "нет эпохального эталона"
    assert A["excel"].endswith("/alt") and job.get("xlsx") and job.get("xlsx_alt")
    crit = {x["criterion"]: x for x in A["reliability"]["criteria"]}
    assert crit["Босс, сложность, спек"]["level"] == "MEDIUM", crit["Босс, сложность, спек"]
    # без галочки — только героический
    web.CLIENT_FACTORY = lambda creds: c
    try:
        job2 = {"id": "one", "progress": 0.0, "log": []}
        web._run_player(job2, {"url": "https://www.warcraftlogs.com/reports/MYREPORT0001#fight=1&source=7",
                               "fight": "1", "actor": "7", "ref": "top10", "mythic": False}, ("a", "b"), lambda m: None)
    finally:
        web.CLIENT_FACTORY = old
    assert "alt" not in job2["result"]
    print("OK два эталона: героический топ и эпохальный топ, у каждого свой Excel")


def test_talent_data_without_ids():
    """Справочник талантов, где у части узлов и талантов нет номера (как в реальном Raidbots), — без ошибки 'id'."""
    from wcl_analyzer import talents
    from wcl_analyzer.raid_cds import roster_cds
    data = [{"className": "Priest", "specName": "Holy",
             "classNodes": [{"name": "без номера", "entries": [{"name": "x"}]}],
             "specNodes": [{"id": 1, "name": "Божественный гимн", "type": "single",
                            "entries": [{"id": 11, "name": "Божественный гимн", "spellId": 64843}, {"name": "без номера"}]},
                           {"id": 2, "name": "Апофеоз", "type": "single", "entries": [{"id": 21, "spellId": 200183}]}],
             "heroNodes": [{"id": 3, "subTreeId": 7, "entries": [{"id": 31, "name": "Герой"}]}],
             "subTreeNodes": [{"id": 4, "entries": [{"traitSubTreeId": 7, "name": "Ветка"}, {"name": "без номера"}]}, {}]},
            "мусор"]
    t = talents.spec_tree(data, "Priest", "Holy")
    assert set(t["nodes"]) == {1, 2, 3} and t["subs"] == {7: "Ветка"}
    raw = {"details": {"healers": [{"id": 5, "name": "Элария", "type": "Priest", "specs": [{"spec": "Holy"}]}, {"name": "без id"}]},
           "combatant": [{"sourceID": 5, "talentTree": [{"id": 11, "nodeID": 1, "rank": 1}, {"nodeID": 99}]}],
           "report": {"masterData": {"abilities": [{"gameID": 64843, "name": "Божественный гимн"}, {"name": "без номера"}]}}}
    R = {"info": {"duration_s": 300}, "extras": {"raid_cds": []}}
    roster = roster_cds(raw, R, data)
    names = {c["name"] for c in roster}
    assert "Божественный гимн" in names and "Апофеоз" not in names, names  # гимн взят, апофеоз — нет
    # способность не из дерева талантов (базовая) с данными о талантах не выкидывается
    raw["details"]["dps"] = [{"id": 6, "name": "Торвин", "type": "Warrior", "specs": [{"spec": "Fury"}]}]
    raw["combatant"].append({"sourceID": 6, "talentTree": [{"id": 11, "nodeID": 1}]})
    data.append({"className": "Warrior", "specName": "Fury", "classNodes": [], "heroNodes": [], "subTreeNodes": [],
                 "specNodes": [{"id": 1, "entries": [{"id": 11, "spellId": 1}]}]})
    assert any(c["name"] == "Ободряющий клич" for c in roster_cds(raw, R, data)), "базовый кулдаун пропал"
    print("OK справочник талантов без номеров у части узлов: без ошибки 'id', таланты состава учтены")


def test_single_sources():
    """Одна таблица игровых данных и один словарь названий — без копий в разных местах."""
    import json as _json
    from wcl_analyzer import game_data, web
    from wcl_analyzer.names_ru import CLASSES
    d = _json.loads(game_data.BUNDLED.read_text(encoding="utf-8"))
    assert game_data._valid(d)
    seen = set()
    for c in d["raid_cds"]:
        assert c["class"] in CLASSES and c["cd"] > 0 and 1 <= c["power"] <= 3 and c["name"] and c["en"], c
        key = (c["class"], c.get("spec"), c["id"])
        assert key not in seen, key
        seen.add(key)
        if c.get("choice_with"):
            assert any(x["id"] == c["choice_with"] for x in d["raid_cds"]), c
    assert 64843 in game_data.cd_ids() and game_data.cooldown(64843) == 180 and 2825 in game_data.lust_ids()
    assert game_data.cd_name_re().search("Healing Tide Totem") and not game_data.cd_name_re().search("Shadow Word: Pain")
    page = web._page().decode("utf-8")
    assert "/*CLASS_RU*/" not in page and "рыцарь смерти" in page and '"Mage|Frost": "Лёд"' in page
    print("OK один источник: таблица игровых данных и словарь названий")


def test_code_update():
    """Обновление без переустановки: скачанный код подключается при запуске; сломанный — откат на встроенный."""
    import hashlib, io, json as _json, subprocess, tempfile, zipfile
    from pathlib import Path as _P
    from wcl_analyzer import update
    root = _P(__file__).resolve().parents[1]
    tmp = _P(tempfile.mkdtemp())
    shell = "testshell01"
    # архив кода «сборки 77» — как его собирает GitHub
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for f in (root / "wcl_analyzer").rglob("*"):
            if f.is_file() and "__pycache__" not in f.parts:
                rel = f.relative_to(root).as_posix()
                data = f.read_bytes()
                if rel == "wcl_analyzer/_build.py":
                    data = f'BUILD = "77"\nSHELL_ID = "{shell}"\n'.encode()
                z.writestr(rel, data)
    code = buf.getvalue()
    info = {"build": 77, "shell": shell, "sha256": hashlib.sha256(code).hexdigest()}
    old = (update._get, update.shell_id, update.code_root)
    update._get = lambda url, timeout=30: _json.dumps(info).encode() if url.endswith("update.json") else code
    update.shell_id = lambda: shell
    update.code_root = lambda: tmp / "code"
    try:
        res = update.apply_code()
        assert res["ok"] and res["build"] == 77 and (tmp / "code" / "current.json").exists()
        # испорченный архив не принимается
        update._get = lambda url, timeout=30: (_json.dumps({**info, "sha256": "0" * 64}).encode()
                                               if url.endswith("update.json") else code)
        try:
            update.apply_code()
            raise AssertionError("испорченный архив принят")
        except ValueError as e:
            assert "контрольная сумма" in str(e)
        # GitHub недоступен — номер сборки и код берутся через jsDelivr (по файлам)
        import requests as _rq
        files = {"/" + f.relative_to(root).as_posix(): f.read_bytes() for f in (root / "wcl_analyzer").rglob("*")
                 if f.is_file() and "__pycache__" not in f.parts}
        shell_j = update.shell_fingerprint([(root / f).read_bytes() for f in update.SHELL_FILES])

        def fake_get(url, timeout=30):
            if "github.com" in url:
                raise _rq.ConnectionError("blocked")
            if url.endswith("/resolved?specifier=latest"):
                return b'{"version": "1.1.78"}'
            if "structure=flat" in url:
                return _json.dumps({"files": [{"name": n} for n in files]}).encode()
            path = url.split("@1.1.78", 1)[1]
            return files[path] if path in files else (root / path.lstrip("/")).read_bytes()
        update._get, update.shell_id = fake_get, (lambda: shell_j)
        chk = update.check()
        assert chk["source"] == "jsdelivr" and chk["latest"] == 78 and chk["kind"] == "code", chk
        res = update.apply_code()
        assert res["build"] == 78
        built = (tmp / "code" / "build-78" / "wcl_analyzer" / "_build.py").read_text()
        assert 'BUILD = "78"' in built and shell_j in built
        # всё недоступно — понятная причина, а не «нет связи с Warcraft Logs»
        update._get = lambda url, timeout=30: (_ for _ in ()).throw(_rq.ConnectionError("down"))
        try:
            update.check()
            raise AssertionError("ошибка не выдана")
        except update.UpdateError as e:
            assert "github.com — нет соединения" in str(e) and "jsdelivr.net" in str(e), e
        # вернуть «сборку 77» для проверок загрузчика ниже
        update._get = lambda url, timeout=30: _json.dumps(info).encode() if url.endswith("update.json") else code
        update.shell_id = lambda: shell
        update.apply_code()
    finally:
        update._get, update.shell_id, update.code_root = old
    probe = (f"import sys; sys.path.insert(0, {str(root)!r}); import wcl_boot; wcl_boot.SHELL_ID = {shell!r}; "
             "b = wcl_boot.activate(log=lambda m: print('LOG', m)); import wcl_analyzer, wcl_analyzer._build as v; "
             "print(b, v.BUILD, 'code' in wcl_analyzer.__file__)")
    env = {**__import__("os").environ, "WCL_DATA_DIR": str(tmp)}
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, env=env, cwd=str(tmp)).stdout.split()
    assert out[-3:] == ["77", "77", "True"], out
    # другая оболочка — скачанный код не берётся
    out = subprocess.run([sys.executable, "-c", probe.replace(repr(shell), "'other'", 1)], capture_output=True, text=True,
                         env=env, cwd=str(tmp)).stdout.split()
    assert out[-3:] == ["None", "dev", "False"], out
    # сломанный код — откат на встроенный, обновление помечено сломанным
    cur = _json.loads((tmp / "code" / "current.json").read_text())
    (_P(cur["path"]) / "wcl_analyzer" / "web.py").write_text("def broken(:\n")
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, env=env, cwd=str(tmp)).stdout
    assert out.split()[-3:] == ["None", "dev", "False"] and "не запустилось" in out, out
    assert (tmp / "code" / "failed.json").exists()
    print("OK обновление кода: подключается при запуске, чужая оболочка и сломанный код — встроенная версия")


def test_android_java_threads():
    """Android: классы приложения из потока сервера не находятся — загружаем их заранее в главном потоке."""
    import threading
    import types
    calls = []

    class _Cls:
        def __init__(self, name):
            self.name = name
            self.mActivity = self
            self.SDK_INT = 33
            self.ACTION_VIEW, self.FLAG_ACTIVITY_NEW_TASK = "view", 1

        def __call__(self, *a):
            return self

        def parse(self, u):
            return u

        def addFlags(self, f):
            pass

        def startActivity(self, intent):
            calls.append("open")

    def autoclass(name):
        if name.startswith("org.kivy") and threading.current_thread() is not threading.main_thread():
            raise Exception("JVM exception occurred: java.lang.ClassNotFoundException")
        return _Cls(name)

    sys.modules["jnius"] = types.SimpleNamespace(autoclass=autoclass)
    try:
        from wcl_analyzer import platform_support as ps
        ps._J.clear()
        errs = []
        # без загрузки заранее — в потоке ошибка (как была у пользователя)
        def no_preload():
            try:
                ps.android_open_url("https://x")
            except Exception as e:  # noqa: BLE001
                errs.append(str(e))
        t = threading.Thread(target=no_preload); t.start(); t.join()
        assert errs and "PythonActivity" in errs[0], errs
        ps._J.clear()
        ps.android_preload()  # главный поток — как в serve()
        t = threading.Thread(target=lambda: ps.android_open_url("https://x")); t.start(); t.join()
        assert calls == ["open"], calls
    finally:
        del sys.modules["jnius"]
        ps._J.clear()
    print("OK Android: классы Java загружаются в главном потоке — сохранение файлов и ссылки работают из потоков")


def test_talents_fallback():
    """Если в событиях боя талантов нет — они берутся из playerDetails(includeCombatantInfo)."""
    from wcl_analyzer.collect import ensure_talents
    from wcl_analyzer.logs import talents_from_details

    class _PL:
        talent_tree, report_code, fight_id, actor_id = [], "R", 1, 7

    class _C:
        def player_details(self, code, fid, combatant=False):
            assert combatant
            return {"dps": [{"id": 7, "name": "Me", "combatantInfo": {"talentTree": [
                {"id": 1003, "nodeID": 5003, "rank": 1}, {"id": 1004, "nodeID": 5004, "rank": 2}]}}]}
    pl = ensure_talents(_C(), _PL())
    assert pl.talent_tree == [(5003, 1003, 1), (5004, 1004, 2)], pl.talent_tree
    assert talents_from_details({"dps": [{"id": 8}]}, 7) == []
    print("OK таланты: запасной источник — сведения об игроках боя")


def test_spikes_dense_damage():
    """Бой с ровным плотным уроном: медиана высокая, но пики (и план сейвов) всё равно находятся;
    сейвы «по логу» у лекаря известного спека не угадываются (тринкеты, бафы, «Стазис (выпуск)»)."""
    from wcl_analyzer import game_data
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    f0, f1 = float(raw["fight"]["startTime"]), float(raw["fight"]["endTime"])
    det = raw["details"]
    ids = [int(p["id"]) for r in ("healers", "dps") for p in det.get(r) or []]
    boss = next(int(e["sourceID"]) for e in raw["taken"] if e.get("type") == "damage" and int(e.get("sourceID", -1)) not in ids)
    base = max(float(e.get("amount", 0) or 0) for e in raw["taken"] if e.get("type") == "damage")
    t = f0
    while t < f1:  # фон: каждую секунду по всем — столько же, сколько самый сильный удар
        raw["taken"] += [{"type": "damage", "timestamp": t, "sourceID": boss, "targetID": pid, "abilityGameID": 999001,
                          "amount": base * 0.4} for pid in ids]
        t += 1000
    R = analyze_raid(raw)
    assert R["extras"]["spikes"], "пиков нет при плотном уроне"
    assert game_data.spec_covered("Priest", "Holy") and not game_data.spec_covered("Nonexistent", "")
    healer = next(p for p in det["healers"])
    raw2 = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    raw2["report"]["masterData"]["abilities"].append({"gameID": 999002, "name": "Some Raid Trinket", "icon": "x.jpg"})
    raw2["casts"] = list(raw2["casts"]) + [{"type": "cast", "timestamp": f0 + 30_000, "sourceID": int(healer["id"]),
                                            "abilityGameID": 999002}]
    R2 = analyze_raid(raw2)
    assert not any(c["id"] == 999002 for c in R2["extras"]["raid_cds"]), "тринкет лекаря попал в сейвы"
    print("OK пики при плотном уроне; сейвы лекаря известного спека — только из таблицы")


def test_guide_buster_weak_hits():
    """Механика танков из гайда бьёт в 1–2 удара ближнего боя (как на эпохальном) — это танкбастер;
    та же механика тиками каждые 2 с — нет."""
    from wcl_analyzer import raid_tank as rt
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient, MELEE
    from wcl_analyzer.stats import median
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    tanks = [int(p["id"]) for p in raw["details"]["tanks"]]
    mel = [e for e in raw["taken"] if e.get("type") == "damage" and int(e.get("abilityGameID", 0)) == MELEE
           and int(e.get("targetID", -1)) in tanks]
    assert mel, "в демо нет ближнего боя по танкам"
    base, boss = median([float(e["amount"]) for e in mel]), int(mel[0]["sourceID"])
    f0, f1 = float(raw["fight"]["startTime"]), float(raw["fight"]["endTime"])
    raw["report"]["masterData"]["abilities"] += [{"gameID": 900061, "name": "Weak Slam", "type": 1},
                                                 {"gameID": 900062, "name": "Rotting Bite", "type": 1}]
    t, k = f0 + 20_000, 0
    while t < f1 - 5_000:
        raw["taken"].append({"type": "damage", "timestamp": t, "sourceID": boss, "targetID": tanks[k % 2],
                             "abilityGameID": 900061, "amount": base * 1.2})
        t, k = t + 30_000, k + 1
    t = f0 + 5_000
    while t < f1 - 5_000:
        raw["taken"].append({"type": "damage", "timestamp": t, "sourceID": boss, "targetID": tanks[0],
                             "abilityGameID": 900062, "amount": base * 1.2})
        t += 2_000
    raw["taken"].sort(key=lambda e: e["timestamp"])
    orig = rt._guide_busters
    rt._guide_busters = lambda boss: [{"id": None, "name": rt._key("Weak Slam")}, {"id": None, "name": rt._key("Rotting Bite")}]
    try:
        names = {b["name"] for b in analyze_raid(raw)["extras"]["tank"]["busters"]}
    finally:
        rt._guide_busters = orig
    assert "Weak Slam" in names, names
    assert "Rotting Bite" not in names, names
    print("OK танкбастер из гайда: слабый, но редкий удар — да; частые тики — нет")


def test_potions_zero_details():
    """Warcraft Logs отдаёт ноль зелий у всех (новые зелья не считает) — зелья берутся из кастов."""
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    for r in ("tanks", "healers", "dps"):
        for p in raw["details"].get(r) or []:
            p["potionUse"] = 0
    pid = int(raw["details"]["dps"][0]["id"])
    raw["report"]["masterData"]["abilities"].append({"gameID": 999101, "name": "Potion of Recklessness"})
    raw["casts"] = list(raw["casts"]) + [{"type": "cast", "timestamp": float(raw["fight"]["startTime"]) + 5000,
                                          "sourceID": pid, "abilityGameID": 999101}]
    c = analyze_raid(raw)["extras"]["consumables"]
    name = raw["details"]["dps"][0]["name"]
    assert name not in c["no_potion"] and c["potion_source"] == "касты", c
    print("OK зелья: ноль в playerDetails — считаем по кастам")


def test_kicks():
    """Прерывания: прервано/прошло, очередь успевает по откатам (каст каждые 5 с — нужно 3 человека с откатом 15 с),
    заметка MRT, лист Excel, строка в «Главном»."""
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    from wcl_analyzer.raid_kicks import kick_analysis
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, None, log=lambda m: None)
    R = analyze_raid(raw)
    K = R["extras"]["kicks"]
    assert "error" not in K, K
    g = K["groups"][0]
    assert g["casts"] == g["kicked"] + g["missed"] and g["missed"] >= 1 and g["rotation"], g
    assert K["mrt"].startswith("Прерывания:") and f"{{spell:{g['id']}}}" in K["mrt"], K["mrt"]
    assert any("очередь на следующий пулл" in h for h in K["hints"]), K["hints"]
    with tempfile.TemporaryDirectory() as d:
        wb = load_workbook(write_raid_workbook(R, Path(d) / "r.xlsx"))
        assert "Прерывания" in wb.sheetnames
    # синтетика: враг кастует каждые 5 с, прерывания с откатом 15 с — в очереди трое, по кругу
    f0 = 1_000_000.0
    players = {i: {"name": f"P{i}", "cls": "Rogue", "spec": "Outlaw", "role": "dps"} for i in range(1, 6)}
    raw2 = {"report": {"masterData": {"actors": [{"id": 50, "gameID": 777, "name": "Caster", "type": "NPC"}],
                                       "abilities": []}},
            "fight": {"name": "Test"},
            "boss_casts": [{"type": "begincast", "timestamp": f0 + t * 1000, "sourceID": 50, "abilityGameID": 4242}
                           for t in range(10, 100, 5)],
            "interrupts": [{"type": "interrupt", "timestamp": f0 + t * 1000 + 500, "sourceID": 1, "targetID": 50,
                            "abilityGameID": 1766, "extraAbilityGameID": 4242} for t in range(10, 100, 15)],
            "casts": [{"type": "cast", "timestamp": f0 + t * 1000 + 500, "sourceID": 1, "abilityGameID": 1766}
                      for t in range(10, 100, 15)]}
    for t in range(15, 100, 5):
        if (t - 10) % 15:
            raw2["boss_casts"].append({"type": "cast", "timestamp": f0 + t * 1000 + 2000, "sourceID": 50, "abilityGameID": 4242})
    K2 = kick_analysis(raw2, players, lambda x: x, lambda ev: (float(ev["timestamp"]) - f0) / 1000,
                       lambda ab: "Shadow Bolt" if int(ab) == 4242 else f"Spell {ab}", 120.0)
    g2 = K2["groups"][0]
    assert g2["casts"] == 18 and g2["kicked"] == 6 and g2["missed"] == 12, g2
    assert len(g2["rotation"]) == 3 and g2["rotation"][0]["player"] == "P1" and g2["uncovered"] == 0, g2["rotation"]
    assert "P1" in K2["mrt"] and " > " in K2["mrt"], K2["mrt"]
    # два адда кастуют одновременно каждые 3 с, каждого прерывает свой — не «не успевают», а список прерывавших
    raw3 = {"report": {"masterData": {"actors": [{"id": 60, "gameID": 888, "name": "Add", "type": "NPC"},
                                                  {"id": 61, "gameID": 888, "name": "Add", "type": "NPC"}], "abilities": []}},
            "fight": {"name": "Test"}, "boss_casts": [], "interrupts": [], "casts": []}
    for src, kicker in ((60, 1), (61, 2)):
        for t in range(10, 40, 16):
            raw3["boss_casts"].append({"type": "begincast", "timestamp": f0 + t * 1000, "sourceID": src, "abilityGameID": 4343})
            raw3["interrupts"].append({"type": "interrupt", "timestamp": f0 + t * 1000 + 300, "sourceID": kicker,
                                       "targetID": src, "abilityGameID": 1766, "extraAbilityGameID": 4343})
    K3 = kick_analysis(raw3, players, lambda x: x, lambda ev: (float(ev["timestamp"]) - f0) / 1000,
                       lambda ab: f"Spell {ab}", 60.0)
    g3 = K3["groups"][0]
    assert g3["multi"] and g3["enemies"] == 2 and not g3["uncovered"] and {p["player"] for p in g3["rotation"]} == {"P1", "P2"}, g3
    assert not any("не успевают" in h for h in K3["hints"]), K3["hints"]
    print("OK прерывания: прервано/прошло, очередь по откатам, несколько аддов сразу, заметка MRT, лист Excel")


def test_healers():
    """Лекари: мана кончилась (Вейла), оверхил выше остальных (Таргун), в пики лечит меньше обычного (Осирон),
    внешний сейв на игрока, смерть в пик со свободным сейвом — только в пик (не от лужи), лист Excel."""
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from wcl_analyzer.excel_raid import write_raid_workbook
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, talent_data=[], save_talents=False)
    H = R["extras"]["heal"]
    assert "error" not in H, H
    by = {r["player"]: r for r in H["healers"]}
    assert by["Вейла"]["oom"] and by["Вейла"]["mana_end"] == 0 and by["Элария"]["mana_end"] > 0.3, by
    assert by["Таргун"]["overheal"] > by["Элария"]["overheal"] * 1.5, by
    assert by["Осирон"]["peak"] < 1 < by["Элария"]["peak"], by
    hs = " ".join(H["hints"])
    assert "Вейла: закончилась мана" in hs and "Таргун: оверхил" in hs and "Осирон" in hs, H["hints"]
    assert any(u["target"] == "Сайрена" and not u["died"] for u in H["externals"]), H["externals"]
    assert [m["player"] for m in H["missed"]] == ["Лиана"], H["missed"]
    assert any("закончилась мана" in l for l in R["brief"]), R["brief"]
    with tempfile.TemporaryDirectory() as d:
        assert "Лекари" in load_workbook(write_raid_workbook(R, Path(d) / "r.xlsx")).sheetnames
    # мана кончилась, но вернулась (зелье) — «без маны N с», а не «до конца боя»; Spellwarding — не от физического урона
    from wcl_analyzer.raid_heal import heal_analysis
    pl = {1: {"name": "Хил", "cls": "Paladin", "spec": "Holy", "role": "healer"},
          2: {"name": "Танк", "cls": "Warrior", "spec": "Protection", "role": "dps"}}
    seq = [(10, 0.5), (60, 0.03), (80, 0.02), (90, 0.4), (200, 0.2)]
    raw = {"fight": {"startTime": 0}, "heal_table": {"data": {"entries": [{"id": 1, "total": 1000, "overheal": 100}]}},
           "heal_res": {1: [{"timestamp": t * 1000, "classResources": [{"type": 0, "amount": v * 100, "max": 100}]} for t, v in seq]},
           "report": {"masterData": {"abilities": [{"gameID": 5, "name": "Smash", "type": 1}]}}, "casts": []}
    H2 = heal_analysis(raw, pl, lambda x: x, lambda ev: float(ev["timestamp"]) / 1000, lambda ab: f"Spell {ab}", 240.0,
                       [{"t": 100.0}], [{"id": 2, "t": 103.0, "time": "1:43", "player": "Танк", "ability": "Smash"}])
    r = H2["healers"][0]
    assert r["oom"] == "1:00" and r["oom_s"] == 30 and not r["oom_to_end"], r
    assert any("без маны 30 с" in h for h in H2["hints"]), H2["hints"]
    assert H2["missed"] and not any("Spellwarding" in f for f in H2["missed"][0]["free"]), H2["missed"]
    print("OK лекари: мана, оверхил, лечение в пики, внешние сейвы, смерть в пик со свободным сейвом, Excel")


def test_discord():
    """Сводка для Discord: без отсылок к вкладкам, ссылка без превью, разметка в именах экранирована,
    длинный вечер — на несколько сообщений, каждое до 2000 символов."""
    from wcl_analyzer.discord import boss_text, evening_messages
    from wcl_analyzer.raid import run_raid
    from wcl_analyzer.raid_demo import DEMO_URL, FakeRaidClient
    R = run_raid(FakeRaidClient(), DEMO_URL, None, log=lambda m: None, talent_data=[], save_talents=False)
    t = R["extras"]["discord"]
    assert t.startswith("**Демо-босс**") and "во вкладке" not in t and "<https://" in t and len(t) <= 1900, t
    assert boss_text({"info": {"boss": "Snake_Boss*"}, "brief": ["x_y"]}).startswith("**Snake\\_Boss\\***")
    S = {"info": {"title": "Вечер", "url": "https://www.warcraftlogs.com/reports/X"},
         "bosses": [{"boss": f"Босс {i}", "kill": i % 2 == 0, "boss_pct": 12.3, "duration": "5:00", "pulls": 3,
                     "brief": ["Первая смерть: " + "а" * 150, "Пики урона: " + "б" * 150]} for i in range(12)]}
    msgs = evening_messages(S)
    assert len(msgs) >= 2 and all(len(m) <= 1900 for m in msgs), [len(m) for m in msgs]
    assert msgs[0].startswith("**Вечер**") and msgs[-1].endswith("<https://www.warcraftlogs.com/reports/X>"), msgs[-1][-80:]
    assert sum(m.count("**Босс ") for m in msgs) == 12
    # вебхук: карточка пулла — заголовок со ссылкой, цвет по исходу, «Кому что поправить», без упоминаний
    from wcl_analyzer import discord as dc
    E = R["extras"]["discord_embed"]
    full, short = E["full"]["embeds"][0], E["short"]["embeds"][0]
    assert full["title"].startswith("Демо-босс") and full["url"].startswith("https://") and full["color"] == dc.COLOR_KILL, full
    assert full["fields"] and full["fields"][0]["name"] == "Кому что поправить" and "**" in full["fields"][0]["value"], full["fields"]
    assert not short["fields"] and short["description"] == full["description"]
    assert E["full"]["allowed_mentions"] == {"parse": []}
    size = len(full["title"]) + len(full["description"]) + sum(len(f["value"]) + len(f["name"]) for f in full["fields"])
    assert size < 6000 and all(len(f["value"]) <= 1024 for f in full["fields"]) and len(full["description"]) <= 4096
    many = {"info": {"boss": "B", "kill": False, "boss_pct": 12.5, "url": "https://x"}, "brief": ["x" * 900] * 9,
            "issues": [{"player": f"P{i}", "severity": 5, "text": "@everyone " + "y" * 600, "cls": "Monk", "spec": "Windwalker", "role": "DPS"}
                       for i in range(9)]}
    m = dc.pull_embed(many)["embeds"][0]
    assert len(m["fields"]) >= 2 and all(len(f["value"]) <= 1024 for f in m["fields"]) and m["color"] == dc.COLOR_WIPE
    assert "Танцующий с ветром (монах)" in m["fields"][0]["value"] and "(монах) (монах)" not in m["fields"][0]["value"], \
        m["fields"][0]["value"][:200]
    # способности — ссылками: в карточке и в тексте (там — без превью, в угловых скобках)
    L = R["extras"]["ability_links"]
    assert L.get("Ледяная волна", "").startswith("https://"), L
    assert "«[Ледяная волна](https://" in full["description"] and "«[Ледяная волна](<https://" in t, (full["description"][:300], t[:300])
    assert any("«[" in f["value"] for f in full["fields"]), full["fields"]
    lk = dc._linked("Танки: «Сокрушение» прикрыт (подробно — во вкладке «Танки»)", {"Сокрушение": "https://x/1"})
    assert lk == "Танки: «[Сокрушение](https://x/1)» прикрыт", lk
    assert dc._linked("от «A_b» — первая", {}) == "от «A\\_b» — первая"
    ml = dc.ability_links({"brief": ["Смерть от «Melee»"], "issues": [], "guide_links": {"Melee": "https://www.wowhead.com/ru/spell=1"}}, {})
    assert ml == {}, ml
    for bad in ("https://evil.com/api/webhooks/123456/abcdefghijklmnopqrstuvwxyz", "http://discord.com/api/webhooks/123456/abcdefghijklmnopqrstuvwxyz", ""):
        try:
            dc.check_webhook(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    hook = "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz_-0123"
    import requests as _rq
    sent = {}

    class _Resp:
        def __init__(self, code):
            self.status_code, self.text = code, ""
    orig = _rq.post
    try:
        _rq.post = lambda url, json=None, timeout=None, params=None: (sent.update(url=url, json=json), _Resp(204))[1]
        dc.send_webhook(hook, {"embeds": [{"title": "t"}], "allowed_mentions": {"parse": ["everyone"]}})
        assert sent["url"] == hook and sent["json"]["allowed_mentions"] == {"parse": []}, sent
        _rq.post = lambda *a, **k: _Resp(404)
        try:
            dc.send_webhook(hook, {"embeds": []})
            raise AssertionError("404 не замечен")
        except RuntimeError as e:
            assert "вебхук" in str(e)
    finally:
        _rq.post = orig
    print("OK Discord: сводка боя и вечера, деление на сообщения, карточка пулла для вебхука без упоминаний")


def test_events_multi_no_unused_var():
    """Выборки по другим пуллам (fightIDs: [n]) — без объявленной, но неиспользуемой переменной $fid:
    иначе GraphQL отклоняет запрос и программа до конца разбора качала всё по одному."""
    from wcl_analyzer.api import MemoryCache, WCLClient
    cl = WCLClient("id", "secret", MemoryCache(5))
    seen = []

    def fake_query(q, v=None, **kw):
        seen.append((q, v))
        return {"reportData": {"report": {"e0": {"data": [{"type": "death"}], "nextPageTimestamp": None}}}}
    cl.query = fake_query
    out = cl.events_multi("CODE", 5, 0, 1000, {"pull_4": {"data_type": "Deaths", "fight_id": 4, "start": 0, "end": 10}})
    q, v = seen[0]
    assert "$fid" not in q and "fid" not in v and out["pull_4"] == [{"type": "death"}], (q, v)
    cl.events_multi("CODE", 5, 0, 1000, {"casts": {"data_type": "Casts"}})
    q, v = seen[1]
    assert "$fid: [Int]" in q and v["fid"] == [5], (q, v)
    print("OK пакетный запрос: без неиспользуемой переменной $fid")


if __name__ == "__main__":
    test_batched_fetch()
    test_talents_fallback()
    test_android_java_threads()
    test_code_update()
    test_single_sources()
    test_talent_data_without_ids()
    test_two_references()
    test_same_difficulty()
    test_real_talent_data()
    test_pick_by_percentile()
    test_limit_no_hang()
