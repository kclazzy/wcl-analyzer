"""Проверка сейвов WoW Forever на событиях в формате Warcraft Logs."""
import re
import sys
import tempfile
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openpyxl import load_workbook
from requests import Response

from wcl_analyzer.api import ForeverOptInError, WCLClient, WCLError

from wcl_analyzer.excel_raid import write_raid_workbook
from wcl_analyzer.raid import run_raid
from wcl_analyzer.raid_demo import BOSS, DEMO_URL, PID, ROSTER, SHARDS, WAVE, FakeRaidClient
from wcl_analyzer.raid_saves import run_raid_saves
from wcl_analyzer.raid_top import light_raid, make_plan, mrt_note
from wcl_analyzer.roster_plan import roster_cooldowns


class ForeverClient(FakeRaidClient):
    site = "forever"

    def events(self, *args, **kwargs):
        if args[4] == "Buffs" and kwargs.get("filter_expression"):
            events = self._gen(args[1], args[0]).get("personal_buffs", [])
        else:
            events = super().events(*args, **kwargs)
        expr = kwargs.get("filter_expression") or ""
        ids = re.search(r"ability.id in \((.*)\)", expr)
        if ids:
            allowed = {int(i) for i in ids[1].split(",")}
            return [e for e in events if e.get("abilityGameID") in allowed]
        return events


def test_forever_saves():
    client = ForeverClient()
    fight = client.fights[-1]
    fid = fight["id"]
    for pull in client.fights:
        pull["difficulty"] = 3
    events = client._gen(fid)
    events["casts"].append({"type": "cast", "sourceID": PID["Игрок"],
                            "timestamp": fight["startTime"] + 29000, "abilityGameID": 11958})
    ev = next(e for e in events["combatant"] if e["sourceID"] == PID["Игрок"])
    ev["auras"] = [{"ability": 17629}]
    ev = next(e for e in events["combatant"] if e["sourceID"] == PID["Брам"])
    ev["auras"] = [{"name": "Всецветное сопротивление"}]
    result = run_raid(client, DEMO_URL, log=lambda *_: None, talent_data=[], compare_top=False)
    extras = result["extras"]
    assert {c["id"] for c in extras["raid_cds"]} == {871, 12975, 11958}, extras["raid_cds"]
    assert extras["consumables"]["resist_flask"] == ["Брам", "Игрок"]
    assert extras["consumables"]["resist_flask_url"] == "https://www.wowhead.com/forever/ru/item=13513"
    assert "Игрок" not in extras["consumables"]["no_flask"]
    assert "{spell:11958}" in mrt_note(extras["plan"])
    code = result["info"]["code"]
    with tempfile.TemporaryDirectory() as directory:
        path = write_raid_workbook(result, Path(directory) / "forever.xlsx")
        with path.open("rb") as file:
            sheet = load_workbook(file)["Против топа"]
            assert "Химия по школам" in [v for r in sheet.parent["Игроки"].values for v in r]
            values = [cell for row in sheet.values for cell in row if isinstance(cell, str)]
            targets = [cell.hyperlink.target for row in sheet.iter_rows() for cell in row if cell.hyperlink]
        assert any(url.startswith("https://www.wowhead.com/forever/ru/spell=") for url in targets)
        assert "Настой сопротивления на пулле" in values and "Брам, Игрок" in values
        assert any("{spell:11958}" in cell for cell in values)
        assert any("Школа урона:" in cell for cell in values)

    saves = run_raid_saves(client, DEMO_URL, log=lambda *_: None, talent_data=[])
    assert saves["bosses"][0]["fight_id"] == fid
    assert {c["id"] for c in light_raid(client, code, fid)["extras"]["raid_cds"]} == {871, 12975, 11958}


def test_identical_personal_saves():
    roster = [{"name": name, "cls": "Mage", "spec": "Frost", "role": "DPS"} for name in ("А", "Б")]
    cds = roster_cooldowns(roster, 60, {11958: 1}, 1, site="forever")
    for c in cds:
        c["conditional"] = False
    peak = {"t": 30, "damage": 1000, "ability": "Удар", "deaths": 1}
    plan = make_plan({"site": "forever", "roster_cds": cds, "spikes": [peak]}, {}, [], {})
    assert {(p["player"], p["id"]) for p in plan[0]["picks"]} == {("А", 11958), ("Б", 11958)}


def test_plan_matches_damage_and_targets():
    roster = [{"name": "Разбойник", "cls": "Rogue", "spec": "Combat", "role": "DPS"},
              {"name": "Паладин", "cls": "Paladin", "spec": "Holy", "role": "Лекарь"}]
    cds = roster_cooldowns(roster, 60, site="forever")
    peak = {"t": 30, "damage": 1000, "ability": "Огненная волна", "school": 4, "targets": [1]}
    plan = make_plan({"site": "forever", "roster_cds": cds, "spikes": [peak]}, {}, [], {})
    assert not plan[0]["picks"] and not plan[0]["spare"], plan
    peak.update(school=1)
    plan = make_plan({"site": "forever", "roster_cds": cds, "spikes": [peak]}, {}, [], {})
    assert [p["id"] for p in plan[0]["picks"]] == [5277] and not plan[0]["spare"], plan


def test_roster_talents():
    roster = [{"name": spec, "cls": "Mage", "spec": spec, "role": "DPS"} for spec in ("Fire", "Frost")]
    cds = roster_cooldowns(roster, 60, {11958: 2}, 2, site="forever")
    assert [(c["player"], c["id"], c["conditional"]) for c in cds] == [("Frost", 11958, True)], cds
    peak = {"t": 30, "damage": 1000, "ability": "Удар"}
    plan = make_plan({"site": "forever", "roster_cds": cds, "spikes": [peak]}, {}, [], {})
    assert not plan[0]["picks"] and not plan[0]["spare"], plan


def test_reset_and_missing_auras():
    client = ForeverClient()
    fight = client.fights[-1]
    events = client._gen(fight["id"])
    pid = PID["Игрок"]
    for t, spell in ((20, 11958), (45, 12472), (50, 11958)):
        events["casts"].append({"type": "cast", "sourceID": pid, "abilityGameID": spell,
                                "timestamp": fight["startTime"] + t * 1000})
    next(e for e in events["combatant"] if e["sourceID"] == pid).pop("auras")
    extras = run_raid(client, DEMO_URL, log=lambda *_: None, talent_data=[], compare_top=False)["extras"]
    ice_block = next(c for c in extras["roster_cds"] if c["pid"] == pid and c["id"] == 11958)
    assert (ice_block["cd"], ice_block["used"]) == (300, 2), ice_block
    cons = extras["consumables"]
    assert "Игрок" not in cons["no_flask"] and "Игрок" in cons["unknown_auras"], cons


def test_dns_recovery():
    from requests.exceptions import ConnectionError
    client = WCLClient("test", "test", None).for_site("forever")
    failure = ConnectionError("Max retries exceeded (Caused by NameResolutionError: Failed to resolve 'forever.warcraftlogs.com')")
    reply = Response()
    reply.status_code = 200
    reply._content = b'{"data":{"ok":true}}'
    with patch.object(client, "token", return_value="token"), patch("wcl_analyzer.api.time.sleep"), \
         patch.object(client.session, "post", side_effect=[failure, reply]) as send:
        assert client.query("query { ok }", use_cache=False)["ok"]
        assert [c.args[0] for c in send.call_args_list] == ["https://forever.warcraftlogs.com/api/v2/client"] * 2
    with patch.object(client, "token", return_value="token"), patch("wcl_analyzer.api.time.sleep"), \
         patch.object(client.session, "post", side_effect=failure) as send:
        try:
            client.query("query { ok }", use_cache=False)
        except WCLError as e:
            assert "DNS" in str(e) and "forever.warcraftlogs.com" in str(e) and "Max retries" not in str(e)
        else:
            raise AssertionError("Сбой DNS не должен считаться успехом")
        assert send.call_count == 3


def test_api_opt_in():
    client = WCLClient("test", "test", None).for_site("forever")
    reply = Response()
    reply.status_code = 401
    reply._content = (b'{"status":401,"error":"To use the WoW Forever API, the API key must be opted '
                      b'into the new API rate limits. See https://forever.warcraftlogs.com/profile for opt-in."}')
    with patch.object(client, "_post", return_value=reply):
        try:
            client.query("query { worldData { zones { id } } }", use_cache=False)
        except ForeverOptInError as error:
            assert "Включите новые лимиты API" in str(error), error
            assert "https://forever.warcraftlogs.com/profile" in str(error), error
        else:
            raise AssertionError("Отказ API должен объяснять, как подключить WoW Forever")
        reply._content = b'{"error":"Unauthorized"}'
        try:
            client.query("query { worldData { zones { id } } }", use_cache=False)
        except WCLError as error:
            assert not isinstance(error, ForeverOptInError), error
            assert "401" in str(error), error
        else:
            raise AssertionError("Обычный HTTP 401 должен остаться ошибкой API")


def test_forever_wowhead_links():
    from wcl_analyzer import wowhead
    from wcl_analyzer.discord import ability_links
    from wcl_analyzer.raid import guide_info_for

    shadow = "https://www.wowhead.com/forever/ru/spell=1305053/shadow-barrage"
    assert wowhead.mechanic_url(1305053, "forever") == shadow
    assert wowhead.mechanic_url(1305053, "www") == "https://www.wowhead.com/ru/spell=1305053"
    with patch.dict(wowhead._MEM, {"forever:1305053": {"url": "https://www.wowhead.com/ru/spell=1305053"}}, clear=True):
        assert wowhead.lookup([1305053], save=False, site="forever")[1305053]["url"] == shadow
    names = {1305959: "Venomous Surge"}
    mech = "https://www.wowhead.com/forever/ru/spell=1305959"
    save = "https://www.wowhead.com/forever/ru/spell=11958"
    with patch("wcl_analyzer.guides.find", side_effect=AssertionError("WoW Forever должен использовать Wowhead")):
        guide = guide_info_for(set(names.values()), names, {}, online=False, site="forever")
    assert guide["Venomous Surge"]["url"] == mech
    report = {"extras": {"site": "forever"}, "brief": ["«Venomous Surge»"]}
    assert ability_links(report, {"abilities": [{"name": "Venomous Surge", "gameID": 1305959}]}) == {"Venomous Surge": mech}

    peak = {"t": 30, "damage": 1000, "ability": "Venomous Surge", "ability_id": 1305959}
    cd = {"pid": 2, "player": "Маг", "id": 11958, "name": "Ледяная глыба", "cd": 300}
    row = make_plan({"site": "forever", "roster_cds": [cd], "spikes": [peak]}, {}, [], {})[0]
    assert row["mechanic_url"] == mech and row["picks"][0]["url"] == save
    assert "{spell:11958}" in row["mrt"]

    with patch.object(wowhead, "_get_json", return_value={"name": "Ледяная глыба"}) as get_json:
        assert wowhead.fetch(11958, site="forever")["name"] == "Ледяная глыба"
        assert "/forever/tooltip/spell/11958?locale=7" in get_json.call_args.args[0]
    with patch.dict(wowhead._MEM, {"11958": {"name": "Retail", "desc": "Retail"}}, clear=True), \
         patch.dict(wowhead._MISS, clear=True), \
         patch.object(wowhead, "fetch", return_value={"name": "Forever", "desc": "Forever"}):
        assert wowhead.lookup([11958], save=False, site="forever")[11958]["name"] == "Forever"
        assert wowhead.lookup([11958], save=False)[11958]["name"] == "Retail"


def test_wowhead_uses_the_report_version():
    from wcl_analyzer import wowhead
    from wcl_analyzer.raid import guide_info_for
    from wcl_analyzer.raid_burst import enrich_windows

    versions = {"www": "", "classic": "/mop-classic", "fresh": "/tbc",
                "sod": "/classic", "vanilla": "/classic", "forever": "/forever"}
    spell = 1330887
    name = "Аура возмездия"
    with patch.dict(wowhead._MEM, {"_disk": True}, clear=True), \
         patch.dict(wowhead._MISS, clear=True), \
         patch.dict(wowhead.SAVE, {"enabled": False}), \
         patch.object(wowhead, "_get_json") as get_json:
        for site, path in versions.items():
            tooltip = f"https://nether.wowhead.com{path}/tooltip/spell/{spell}"
            query = "locale=7" if path else "dataEnv=1&locale=7"
            url = f"https://www.wowhead.com{path}/ru/spell={spell}"
            get_json.return_value = {"name": name, "tooltip": f"<table></table><table>{site}</table>"}
            assert wowhead.mechanic_url(spell, site) == url
            guide = guide_info_for({name}, {spell: name}, {}, site=site)[name]
            assert guide["url"] == url and guide["desc"] == site
            assert get_json.call_args.args[0] == f"{tooltip}?{query}"
            if site != "www":
                assert guide["site"] == site
        burst = {"site": "forever", "windows": [{"id": spell, "amp": None}]}
        with patch("wcl_analyzer.guides.spell_ru", return_value={"desc": "Retail"}), \
             patch("wcl_analyzer.raid_burst.refresh"):
            enrich_windows(burst, 80)
        assert burst["windows"][0]["desc"] == "forever"


def test_rime_slam_tooltip():
    from wcl_analyzer import wowhead

    tooltip = ('<table width="100%"><tr><td><a class="whtt-name" '
               'href="/forever/ru/spell=1302623/rime-slam">[Rime Slam]</a></td></tr></table>'
               'Радиус действия: 100 м<br />Применение: 1 сек')
    with patch.object(wowhead, "_get_json", return_value={"name": "[Rime Slam]", "tooltip": tooltip}):
        result = wowhead.fetch(1302623, site="forever")
    assert result["desc"] == "Радиус действия: 100 м Применение: 1 сек"
    assert result["url"] == "https://www.wowhead.com/forever/ru/spell=1302623/rime-slam"


def test_personal_timing_and_buffs():
    client = ForeverClient()
    client._no_batch = True
    fight = client.fights[-1]
    pid = PID["Игрок"]
    paladin = PID["Брам"]
    players = [PID[name] for name, _, _, role in ROSTER if role != "tank"]
    events = client._gen(fight["id"])

    def event(t, typ, spell, source, target, **fields):
        return {"timestamp": fight["startTime"] + 1000 * t, "type": typ, "abilityGameID": spell,
                "sourceID": source, "targetID": target, **fields}

    events["taken"] = [event(100, "damage", WAVE, BOSS, p, amount=1000) for p in players]
    events["taken"].append(event(106, "damage", SHARDS, BOSS, paladin, amount=21000))
    events["deaths"] = []
    events["casts"] = [event(98, "cast", 11958, pid, pid), event(104, "cast", 1020, paladin, paladin)]
    events["personal_buffs"] = [
        event(98, "applybuff", 11958, pid, pid), event(99, "removebuff", 11958, pid, pid),
        event(104, "applybuff", 1020, paladin, paladin), event(107, "removebuff", 1020, paladin, paladin),
    ]

    result = run_raid(client, DEMO_URL, log=lambda *_: None, talent_data=[], compare_top=False)["extras"]
    score = result["survival"][str(paladin)]
    assert (score["covered"], score["eligible"], score["missed"]) == (1, 2, ["Ледяная волна"])
    by_spell = {s["ability_id"]: s for s in result["spikes"]}
    assert by_spell[WAVE]["peak_t"] == 100
    assert by_spell[WAVE]["covered_ids"] == []
    assert by_spell[SHARDS]["peak_t"] == 106 and by_spell[SHARDS]["targets"] == [paladin]
    assert by_spell[SHARDS]["covered_ids"] == [1020]
    bubble = next(c for c in result["raid_cds"] if c["id"] == 1020)
    assert bubble["next_mechanic"]["ability"] == "Осколки льда"
    assert bubble["next_mechanic"]["delay"] == 2
    for row in result["plan"]:
        impact = 100 if "Ледяная волна" in row["mechanic"] else 106
        assert row["t"] < impact

    # Оставляем только опасный удар по одному игроку.
    events["taken"] = events["taken"][-1:]
    result = run_raid(client, DEMO_URL, log=lambda *_: None, talent_data=[], compare_top=False)["extras"]
    assert result["spikes"][0]["targets"] == [paladin] and result["plan"][0]["picks"]


    # Без событий баффов каст сохранится в истории, а покрытие не подтверждается.
    events["personal_buffs"] = []
    result = run_raid(client, DEMO_URL, log=lambda *_: None, talent_data=[], compare_top=False)["extras"]
    assert result["spikes"][0]["covered_ids"] == []
    assert any(c["id"] == 1020 and c["on_peak"] is None for c in result["raid_cds"])


def test_regular_flask_ids():
    client = ForeverClient()
    events = client._gen(client.fights[-1]["id"])
    by_player = {e["sourceID"]: e for e in events["combatant"]}
    by_player[PID["Игрок"]]["auras"] = [{"ability": 17628}]
    by_player[PID["Брам"]]["auras"] = [{"name": "Очищенная мудрость"}]
    result = run_raid(client, DEMO_URL, log=lambda *_: None, talent_data=[], compare_top=False)["extras"]["consumables"]
    assert "Игрок" not in result["no_flask"] and "Брам" not in result["no_flask"], result
    assert not result["resist_flask"], result
    assert any("Игрок" in row["players"] and row["url"].endswith("item=13512") for row in result["other_flasks"])
    assert any("Брам" in row["players"] and row["url"].endswith("item=13511") for row in result["other_flasks"])


def test_save_before_phase_transition():
    phases = [{"n": 1, "t": 0.0, "name": "Первая"}, {"n": 2, "t": 30.0, "name": "Вторая"}]
    peak = {"t": 30.0, "phase": 2, "damage": 1000, "ability": "Удар в начале фазы"}
    cd = {"pid": 2, "id": 11958, "player": "Маг", "name": "Ледяная глыба", "cd": 300}
    plan = make_plan({"site": "forever", "roster_cds": [cd], "spikes": [peak]}, {}, [], {}, phases)
    assert plan[0]["t"] < 30 and "{time:0:25}" in plan[0]["mrt"], plan


def test_verified_cooldown_classification():
    from wcl_analyzer import game_data
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw

    assert game_data.scope(370960) == "self"
    assert 421453 not in game_data.cd_ids()
    raw = fetch_raid_raw(FakeRaidClient(), DEMO_URL, log=lambda *_: None)
    raw["site"] = "classic"  # в этой версии редкий каст раньше считался сейвом по эвристике
    healer = PID["Элария"]
    warrior = PID["Торвин"]
    raw["details"]["healers"][0]["specs"] = []
    raw["report"]["masterData"]["abilities"] += [
        {"gameID": 987654, "name": "Mass Resurrection"},
        {"gameID": 987655, "name": "Apotheosis"},
    ]
    t = raw["fight"]["startTime"] + 30_000
    raw["casts"] = [{"type": "cast", "sourceID": pid, "abilityGameID": sid, "timestamp": t}
                    for pid, sid in ((healer, 987654), (healer, 987655), (warrior, 64843))]
    result = analyze_raid(raw)["extras"]["raid_cds"]
    assert [(c["id"], c["pid"], c.get("scope")) for c in result] == [(200183, healer, "self")], result


def test_forever_barkskin_and_instant_heal():
    from wcl_analyzer.forever_saves import can_assign, save_id

    assert not can_assign(22812, 1, {"school": 4})
    assert can_assign(22812, 1, {"school": 1})
    assert save_id(19243) is None and save_id(13908) is None


def test_self_healing_does_not_count_as_raid_coverage():
    from wcl_analyzer.raid_top import compare_with_top

    press = {"id": 200183, "name": "Апофеоз"}
    peak = {"t": 30, "time": "0:30", "damage": 1000, "ability": "Удар", "ability_id": 7,
            "covered_ids": [200183], "covered_by": ["Апофеоз"], "covered_self": ["Апофеоз"]}
    result = {"info": {}, "extras": {"site": "www", "spikes": [peak]}}
    top = [{"spikes": [peak], "cds": [press], "guild": "Топ", "duration": 60, "code": "TEST", "fight": 1}]
    compare = compare_with_top(result, top)
    assert (compare["my_cover"], compare["top_cover"]) == (0, 0), compare
    assert compare["rows"][0]["my_self"] == ["Апофеоз"]


def test_flask_hint_by_damage_school():
    schools = {1: "Физический", 2: "Свет", 4: "Огонь", 5: "Физический / Огонь",
               20: "Огонь / Лёд", 8: "Природа", 16: "Лёд", 32: "Тьма", 64: "Тайная магия",
               0: "Школа неизвестна", 128: "Школа неизвестна", None: "Школа неизвестна"}
    peaks = [{"t": 30 * i, "ability": str(school), "school": school, "damage": 500}
             for i, school in enumerate(schools, start=1)]
    plan = make_plan({"site": "forever", "roster_cds": [], "spikes": peaks}, {}, [], {})
    hints = [row["resist_flask_hint"] for row in plan]
    assert [h["school"] for h in hints] == list(schools.values())
    for school, hint in zip(schools, hints):
        if school in (4, 8, 16, 32, 64):
            assert "может помочь" in hint["text"] and hint["url"].endswith("item=13513"), hint
        elif school in (2, 5, 20):
            assert "зависит от механики" in hint["text"] and hint["url"].endswith("item=13513"), hint
        elif school == 1:
            assert "не защищает" in hint["text"] and not hint["url"], hint
        else:
            assert "по логу неизвестна" in hint["text"] and not hint["url"], hint
    retail = make_plan({"site": "www", "spikes": peaks}, {}, [], {})
    assert all("resist_flask_hint" not in row for row in retail)


def test_minimum_cooldown_and_damage_school():
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw

    raw = fetch_raid_raw(ForeverClient(), DEMO_URL, log=lambda *_: None)
    pid = PID["Игрок"]
    t = raw["fight"]["startTime"] + 30_000
    raw["report"]["masterData"]["abilities"] += [
        {"gameID": 32409, "name": "Shadow Word: Death", "type": 32},
        {"gameID": 999111, "name": "Слово Тьмы: Смерть", "type": 32},
        {"gameID": 999112, "name": "Волна стихий", "type": 20},
    ]
    raw["taken"] = [{"type": "damage", "timestamp": t, "sourceID": BOSS, "targetID": pid,
                     "abilityGameID": sid, "amount": 1000000} for sid in (32409, 1309636, 999111, 999112)]
    raw["casts"] = [{"type": "cast", "timestamp": t - 1000, "sourceID": pid,
                     "abilityGameID": sid} for sid in (13033, 11958)]
    result = analyze_raid(raw)
    assert [(a["id"], a["damage_type"]) for a in result["abilities"]] == [(999112, "Огонь / Лёд")]
    assert result["abilities"][0]["url"] == "https://www.wowhead.com/forever/ru/spell=999112"
    assert [s["ability_id"] for s in result["extras"]["spikes"]] == [999112]
    assert [c["id"] for c in result["extras"]["raid_cds"]] == [11958]
    roster = [{"name": "Маг", "cls": "Mage", "spec": "Frost", "role": "DPS"}]
    assert [c["id"] for c in roster_cooldowns(roster, 60, {13033: 1, 11958: 1}, 1, site="forever")] == [11958]

    from wcl_analyzer import game_data
    custom = {"raid_cds": [{"id": 41, "name": "Щит", "class": "Mage", "cd": 30},
                           {"id": 42, "name": "Барьер", "class": "Mage", "cd": 31}]}
    with patch.object(game_data, "data", return_value=custom):
        assert game_data.cd_ids() == {42}
        assert game_data.cast_cooldown(41, "Щит", "Mage", "Frost") is None
        assert game_data.cast_cooldown(42, "Барьер", "Mage", "Frost")["cd"] == 31

    with tempfile.TemporaryDirectory() as directory:
        path = write_raid_workbook(result, Path(directory) / "schools.xlsx")
        sheet = load_workbook(path)["Механики"]
        assert any(row[0] == "Волна стихий" and row[-1] == "Огонь / Лёд" for row in sheet.values)
        assert any(cell.hyperlink and cell.hyperlink.target == result["abilities"][0]["url"]
                   for row in sheet.iter_rows() for cell in row if cell.value == "Волна стихий")


def test_raid_scope_is_group_healing_or_mitigation():
    from wcl_analyzer import game_data

    assert game_data.scope(108280) == "raid"  # Healing Tide Totem
    assert game_data.scope(15286) == "raid"  # Пользователь включает Vampiric Embrace в рейдовые сейвы.
    assert game_data.scope(108281) == "raid"  # Как и Ancestral Guidance.
    assert 207399 not in game_data.cd_ids()  # Ancestral Protection Totem grants health and a resurrection


def test_damage_tab_spell_links():
    from wcl_analyzer.raid_top import compare_with_top

    for site, path in (("www", "/ru/"), ("forever", "/forever/ru/")):
        client = FakeRaidClient()
        client.site = site
        result = run_raid(client, DEMO_URL, log=lambda *_: None, talent_data=[], compare_top=False)
        extras = result["extras"]
        assert extras["heaviest"]
        for h in extras["heaviest"]:
            assert len(h["ability_urls"]) == len(h["abilities"])
            assert h["ability_urls"][0] == f"https://www.wowhead.com{path}spell={h['ability_id']}"
        assert extras["plan"] and all(row.get("mechanic_url", "").startswith(f"https://www.wowhead.com{path}spell=")
                                      for row in extras["plan"])
        top = [{"spikes": extras["spikes"], "cds": extras["raid_cds"],
                "guild": "Топ", "duration": 60, "code": "TEST", "fight": 1}]
        comparison = compare_with_top(result, top)
        assert comparison["rows"] and all(row.get("mechanic_url", "").startswith(f"https://www.wowhead.com{path}spell=")
                                          for row in comparison["rows"])


def test_verified_wowhead_corrections():
    from wcl_analyzer import game_data
    from wcl_analyzer.forever_saves import save_id
    from wcl_analyzer.raid_cds import roster_cds

    raid = {c["id"]: c for c in game_data.raid_cds()}
    assert 472433 in raid and raid[472433]["scope"] == "raid"
    assert not {246287, 200652, 197721} & raid.keys()
    assert raid[216331]["cd"] == 60
    assert all(raid[sid]["observed_only"] for sid in (108281, 265202, 47536))
    kicks = {c["id"]: c["cd"] for c in game_data.interrupts()}
    assert [kicks[sid] for sid in (2139, 351338, 15487)] == [25, 20, 30]
    rune_weapon = next(c for c in game_data.dps_cds() if c["id"] == 47568)
    assert (rune_weapon["cd"], rune_weapon["charges"]) == (30, 2)
    assert save_id(45438) is None and save_id(11958) == 11958

    raw = {"site": "www", "details": {"tanks": [{"id": 1, "name": "Рыцарь", "type": "DeathKnight",
                                                 "specs": [{"spec": "Blood"}]}]}}
    result = {"info": {"duration_s": 450}, "extras": {"raid_cds": [
        {"pid": 1, "id": 51052, "t": 10}, {"pid": 1, "id": 51052, "t": 130}]}}
    for talents, expected in ((None, 240), ({1: ({374383}, set())}, 180)):
        with patch("wcl_analyzer.raid_cds._taken_spells", return_value=talents):
            amz = next(c for c in roster_cds(raw, result) if c["id"] == 51052)
            assert amz["cd"] == expected, amz
    focus = [{"name": "Шаман", "cls": "Shaman", "spec": "Elemental", "role": "DPS"}]
    assert 108281 not in {c["id"] for c in roster_cooldowns(focus, 450, {108281: 3}, 3)}


def test_old_remote_spell_catalog_is_ignored():
    from wcl_analyzer import game_data

    current = game_data.data()
    older = dict(current, version=current["version"] - 1)
    with patch("requests.get") as get, patch.object(game_data, "_local_path", return_value=None):
        get.return_value.json.side_effect = [older, current]
        assert game_data._fetch_remote() == current


def test_combined_report_site():
    from wcl_analyzer import web

    for site in ("forever", "classic", "www"):
        params = {"url": f"https://{site}.warcraftlogs.com/reports/DEMO", "fight": 1, "ref": "none"}
        job = {"site": web.job_site(params), "id": "test", "log": [], "progress": 0}
        client = WCLClient("test", "test", None)
        with patch.object(web, "CLIENT_FACTORY", return_value=client), patch.object(web, "_excel_bytes"), \
             patch("wcl_analyzer.raid.run_raid", return_value={"info": {"boss": "Босс"}, "summary": {"pull_n": 1}}) as raid:
            web._run_fight(job, params, None, lambda *_: None)
        assert raid.call_args.args[0].site == site
        assert client.site == "www"


def test_personal_count_in_top_plan():
    from wcl_analyzer.forever_damage import spike_coverage
    from wcl_analyzer.raid_top import compare_with_top

    players = {i: {"name": str(i), "role_ru": "DPS"} for i in range(1, 4)}
    spikes = [{"ability_id": WAVE, "ability": "Волна", "damage": 600, "t": 30, "school": 1,
               "target_damage": 200, "hits": [(t, i, 100) for i in players for t in (30, 31)]}]
    spans = {i: [(22812, 25, 40, True)] for i in players}
    spike_coverage(spikes, {WAVE: 1}, spans, players, {}, True)
    top = [{"spikes": spikes, "cds": [], "guild": "Топ", "duration": 60, "code": "TEST", "fight": 1}]
    result = {"info": {"duration_s": 60}, "extras": {"site": "forever", "spikes": spikes}}
    comparison = compare_with_top(result, top)
    assert comparison["plan"][0]["top_n"] == 3


def test_missing_buff_end():
    from wcl_analyzer.forever_damage import active_saves, buff_spans

    players = {1: {"name": "Друид", "role_ru": "DPS"}}
    for typ in ("applybuff", "refreshbuff", "removebuff"):
        events = [{"type": kind, "abilityGameID": 22812, "targetID": 1, "timestamp": t}
                  for kind, t in (("applybuff", 1), (typ, 70))]
        spans = buff_spans(events, lambda e: e["timestamp"], 100)
        assert active_saves([(15, 1, WAVE)], {WAVE: 1}, spans, players, {})
        assert not active_saves([(16, 1, WAVE), (40, 1, WAVE)], {WAVE: 1}, spans, players, {})


def test_lethal_hit_precision():
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw

    raw = fetch_raid_raw(ForeverClient(), DEMO_URL, log=lambda *_: None)
    for offset in (10040, 10060):
        start = raw["fight"]["startTime"]
        hit = {"timestamp": start + offset, "type": "damage", "sourceID": BOSS, "targetID": PID["Игрок"],
               "abilityGameID": WAVE, "amount": 10}
        raw["taken"] = [hit, dict(hit, timestamp=start + 50000, abilityGameID=SHARDS, amount=1000)]
        raw["deaths"] = [dict(hit, type="death", killingAbilityGameID=WAVE)]
        spikes = analyze_raid(raw)["extras"]["spikes"]
        assert any(s["ability_id"] == WAVE and s["deaths"] == 1 for s in spikes)


def test_named_consumables():
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw

    raw = fetch_raid_raw(ForeverClient(), DEMO_URL, log=lambda *_: None)
    pid = PID["Игрок"]
    player = next(p for p in raw["details"]["dps"] if p["id"] == pid)
    player["potionUse"] = 3
    raw["combatant"] = [{"sourceID": pid, "auras": [{"ability": 17629}, {"ability": 17538},
                                                      {"ability": 17543}]}]
    raw["casts"] = [{"type": "cast", "sourceID": pid, "timestamp": raw["fight"]["startTime"] + t,
                     "abilityGameID": 17543} for t in (1000, 130000)]
    raw["casts"].append(dict(raw["casts"][0], abilityGameID=17539))
    raw["report"]["masterData"]["abilities"].extend([{"gameID": WAVE, "type": 4, "name": "Fire"},
                                                    {"gameID": SHARDS, "type": 16, "name": "Ice"}])
    raw["taken"] = [dict(raw["casts"][0], type="damage", sourceID=BOSS, targetID=pid,
                         abilityGameID=spell, amount=amount) for spell, amount in [(WAVE, 300), (SHARDS, 100)]]
    result = analyze_raid(raw)
    players = {p["id"]: p for p in result["players"]}
    totals = result["summary"]["incoming"]
    assert totals["damage"] == 400 and totals["tanks"] == 0
    assert totals["per_player"] == round(400 / result["info"]["duration_s"] / len(players), 2)
    assert "Сильное зелье защиты от огня · Огонь 75%" in players[pid]["protection"]
    assert "Настой всецветного сопротивления · Магия без Света 100%" in players[pid]["protection"]
    row = players[pid]
    assert "Настой всецветного сопротивления" in row["pull_chemistry"]
    assert "Эликсир мангуста" in row["pull_chemistry"]
    assert "Сильное зелье защиты от огня" in row["pull_chemistry"]
    assert row["potion_names"] == "Сильное зелье защиты от огня ×2, название неизвестно ×1"
    assert row["other_uses"] == "Сильный чародейский эликсир ×1"
    assert players[PID["Брам"]]["pull_chemistry"] == "Нет данных"
    player["potionUse"] = 0
    assert next(p for p in analyze_raid(raw)["players"] if p["id"] == pid)["potions"] == 2


def test_available_saves():
    from wcl_analyzer.forever_review import survival
    peak = dict(coverage_known=True, targets=[1, 2], covered_players=[], ability="Волна", school=4)
    data = dict(roster_cds=[dict(pid=1, id=1020, cd=300), dict(pid=2, id=5277, cd=300)],
                raid_cds=[dict(pid=1, id=1020, t=10)],
                spikes=[dict(peak, t=20), dict(peak, t=310), dict(peak, t=320, coverage_known=False)])
    assert survival(data) == {"1": dict(eligible=1, covered=0, missed=["Волна"])}


def test_death_review():
    from wcl_analyzer.api import WCLError
    class Client(ForeverClient):
        unavailable = False

        def events(self, *args, **kwargs):
            if args[4] in ("Healing", "Buffs") and "target.id" in (kwargs.get("filter_expression") or ""):
                if self.unavailable:
                    raise WCLError("Недоступно")
                return healing if args[4] == "Healing" else buffs
            return super().events(*args, **kwargs)

    c = Client()
    c._no_batch = True
    f = c.fights[-1]
    pid = PID["Брам"]
    g = c._gen(f["id"])

    def event(t, typ, sid, src=BOSS, **kw):
        return dict(timestamp=f["startTime"]+t, type=typ, abilityGameID=sid, targetID=pid, sourceID=src, **kw)

    g["combatant"] = [{"timestamp": f["startTime"], "type": "combatantinfo", "sourceID": pid, "auras": [{"ability": 17629}, {"ability": 17543}]}]
    g["deaths"] = [event(t, "death", WAVE, killingAbilityGameID=WAVE) for t in (20000, 26000)]
    g["taken"] = [event(t, "damage", WAVE, amount=100, absorbed=25) for t in (9999, 10000, 20000, 20001)]
    g["taken"].append(event(17000, "damage", 1309636, amount=300))
    g["casts"] = [event(11000, "cast", 1020, pid)]
    healing = [event(12000, "heal", SHARDS, PID["Игрок"], amount=80, overheal=40),
               dict(event(13000, "heal", SHARDS, amount=10), targetID=PID["Игрок"])]
    buffs = [event(5000, "applybuff", 17543, pid), event(19000, "removebuff", 17543, pid),
             event(11000, "applybuff", 1020, pid)]
    g["personal_buffs"] = buffs

    def reviews():
        raid = run_raid(c, DEMO_URL, log=lambda *_: None, talent_data=[], compare_top=False)
        incoming = raid["summary"]["incoming"]
        assert (incoming["damage"], incoming["absorbed"], incoming["total"]) == (400, 100, 500)
        return [d["review"] for d in raid["deaths"]]

    first, second = reviews()
    assert (first["damage"], first["absorbed"], first["healing"]) == (200, 50, 80)
    assert [e["ms"] for e in first["events"]] == [-10000, -9000, -9000, -8000, -1000, 0]
    assert first["events"][3]["source"] == "Игрок"
    assert "/forever/ru/spell=" in first["events"][0]["url"]
    assert "Божественный щит" in first["active"] and "Божественный щит" in first["protected"]
    assert "Настой всецветного сопротивления" in first["active"]
    assert not any("огня" in name for name in first["active"])
    assert second["damage"] == 100 and second["healing"] == 0
    assert not second["active"] and second["cooldown"] and not second["ready"]
    c.unavailable = True
    partial = reviews()[0]
    assert partial["healing"] is None and partial["active"] is None and partial["damage"] == 200
    assert partial["protected"]
    g["casts"] = []
    g["personal_buffs"] = []
    assert reviews()[0]["ready"]


def test_bubble():
    client = ForeverClient()
    client._no_batch = True
    f = client.fights[-1]
    pid = PID["Брам"]
    g = client._gen(f["id"])

    def event(t, typ, sid, src=BOSS, target=pid, **kw):
        return dict(timestamp=f["startTime"] + t * 1000, type=typ, abilityGameID=sid,
                    sourceID=src, targetID=target, **kw)

    def mechanic():
        result = run_raid(client, DEMO_URL, log=lambda *_: None, talent_data=[], compare_top=False)
        return result["extras"]["raid_cds"][0]["next_mechanic"]

    g["casts"] = [event(10, "cast", 642, pid)]
    g["personal_buffs"] = [event(10, "applybuff", 642, pid), event(15, "removebuff", 642, pid)]
    g["boss_casts"] = [event(11, "cast", WAVE, target=-1)]
    g["taken"] = [event(9, "damage", WAVE, amount=50), event(10.5, "damage", 1, amount=1),
                  event(13, "damage", SHARDS, amount=0, missType="IMMUNE")]
    assert mechanic()["evidence"] == "Иммунитет" and mechanic()["delay"] == 3
    g["taken"] = [event(16, "damage", SHARDS, amount=30)]
    assert mechanic()["ability"] == "Ледяная волна" and mechanic()["evidence"] == "Каст босса"
    g["boss_casts"] = []
    assert mechanic() is None


def test_roster_rotations():
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    from wcl_analyzer.raid_demo import PET
    raw = fetch_raid_raw(ForeverClient(), DEMO_URL, log=lambda *_: None)
    pid = PID["Игрок"]
    raw["casts"] = [{"type": "cast", "sourceID": src, "timestamp": raw["fight"]["startTime"] + t,
                     "abilityGameID": sid} for t, src, sid in [
                         (3000, pid, 1305053), (2000, pid, 116), (4000, pid, 116), (5000, PET, 116),
                         (6000, pid, 1), (3000, PID["Элария"], 2061), (1000, PID["Гронвальд"], 871)]]
    result = analyze_raid(raw)
    players = {p["name"]: p for p in result["players"]}
    assert len(players) == len(ROSTER)
    for name in ("Игрок", "Элария", "Гронвальд"):
        assert players[name]["rotation"]["count"] and players[name]["parse"] is not None
        assert players[name]["bracket"] is not None
    rotation = players["Игрок"]["rotation"]
    assert rotation["count"] == 3 and rotation["cpm"] == round(180/result["info"]["duration_s"], 2)
    assert [a["id"] for a in rotation["opener"]] == [116, 1305053, 116]
    assert rotation["spells"][0]["count"] == 2
    assert players["Брам"]["rotation"]["count"] == 0
    raw["rankings"] = None
    assert all(p["parse"] is None and p["bracket"] is None for p in analyze_raid(raw)["players"])


def test_incident_data():
    from wcl_analyzer.raid import analyze_raid, fetch_raid_raw
    raw = fetch_raid_raw(ForeverClient(), DEMO_URL, log=lambda *_: None)
    pid = PID["Игрок"]
    t = raw["fight"]["startTime"] + 30000
    event = dict(timestamp=t, sourceID=BOSS, targetID=pid, abilityGameID=1305053)
    hit = dict(event, type="damage", amount=90, absorbed=10)
    raw.update(casts=[dict(event, type="cast", sourceID=pid, abilityGameID=17534)],
               taken=[hit, dict(hit, sourceID=pid), dict(hit, abilityGameID=1309636)],
               personal_buffs=[dict(event, type="applybuff", timestamp=t-500, sourceID=pid, abilityGameID=642)],
               interrupts=[dict(event, type="interrupt", sourceID=pid, extraAbilityGameID=444)],
               boss_casts=[dict(event, type="cast", abilityGameID=444)])
    raw["pulls"] = [dict(fight=raw["fight"], deaths=[dict(event, type="death")])]
    r = analyze_raid(raw, {1305053})
    actions = r["extras"]["review_actions"]
    assert [(a["kind"], a["id"]) for a in actions] == [("drink", 17534), ("kick", 444), ("enemy", 444)]
    assert actions[0]["name"] == "Сильнейшее лечебное зелье" and actions[0]["pid"] == pid
    assert r["extras"]["incidents"] == [[30, pid, 1305053, 100, ["Божественный щит"]]]
    assert r["abilities"][0]["avoidable"]
    assert r["extras"]["missed_kicks"][0]["seconds"] == [30]
    assert r["pulls"][0]["death_events"][0]["player"] == "Игрок"
    raw["personal_buffs"] = None
    r = analyze_raid(raw)
    assert not r["abilities"][0]["avoidable"]
    assert r["extras"]["incidents"][0][-1] is None
    raw["site"] = "www"
    assert "incidents" not in analyze_raid(raw)["extras"]


if __name__ == "__main__":
    test_incident_data()
    test_roster_rotations()
    test_bubble()
    test_death_review()
    test_available_saves()
    test_named_consumables()
    test_combined_report_site()
    test_personal_count_in_top_plan()
    test_missing_buff_end()
    test_lethal_hit_precision()
    test_forever_saves()
    test_identical_personal_saves()
    test_plan_matches_damage_and_targets()
    test_roster_talents()
    test_reset_and_missing_auras()
    test_dns_recovery()
    test_api_opt_in()
    test_forever_wowhead_links()
    test_wowhead_uses_the_report_version()
    test_rime_slam_tooltip()
    test_personal_timing_and_buffs()
    test_regular_flask_ids()
    test_save_before_phase_transition()
    test_verified_cooldown_classification()
    test_forever_barkskin_and_instant_heal()
    test_self_healing_does_not_count_as_raid_coverage()
    test_flask_hint_by_damage_school()
    test_minimum_cooldown_and_damage_school()
    test_raid_scope_is_group_healing_or_mitigation()
    test_damage_tab_spell_links()
    test_verified_wowhead_corrections()
    test_old_remote_spell_catalog_is_ignored()
    print("OK WoW Forever: личные сейвы, настой на пулле, MRT, Excel и несколько игроков одного класса")
