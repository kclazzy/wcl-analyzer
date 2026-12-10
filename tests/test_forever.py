"""Проверка сейвов WoW Forever на событиях в формате Warcraft Logs."""
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openpyxl import load_workbook

from wcl_analyzer.excel_raid import write_raid_workbook
from wcl_analyzer.raid import run_raid
from wcl_analyzer.raid_demo import DEMO_URL, PID, FakeRaidClient
from wcl_analyzer.raid_saves import run_raid_saves
from wcl_analyzer.raid_top import light_raid, make_plan, mrt_note
from wcl_analyzer.roster_plan import roster_cooldowns


class ForeverClient(FakeRaidClient):
    site = "forever"

    def events(self, *args, **kwargs):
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
                            "timestamp": fight["startTime"] + 29000, "abilityGameID": 45438})
    ev = next(e for e in events["combatant"] if e["sourceID"] == PID["Игрок"])
    ev["auras"] = [{"ability": 17629}]
    ev = next(e for e in events["combatant"] if e["sourceID"] == PID["Брам"])
    ev["auras"] = [{"name": "Всецветное сопротивление"}]
    result = run_raid(client, DEMO_URL, log=lambda *_: None, talent_data=[], compare_top=False)
    extras = result["extras"]
    assert {c["id"] for c in extras["raid_cds"]} == {871, 12975, 11958}, extras["raid_cds"]
    assert extras["consumables"]["resist_flask"] == ["Брам", "Игрок"]
    assert "Игрок" not in extras["consumables"]["no_flask"]
    assert "{spell:11958}" in mrt_note(extras["plan"])
    code = result["info"]["code"]
    with tempfile.TemporaryDirectory() as directory:
        path = write_raid_workbook(result, Path(directory) / "forever.xlsx")
        with path.open("rb") as file:
            sheet = load_workbook(file, read_only=True)["Против топа"]
            values = [cell for row in sheet.values for cell in row if isinstance(cell, str)]
        assert "Настой сопротивления на пулле" in values and "Брам, Игрок" in values
        assert any("{spell:11958}" in cell for cell in values)

    saves = run_raid_saves(client, DEMO_URL, log=lambda *_: None, talent_data=[])
    assert saves["bosses"][0]["fight_id"] == fid
    assert {c["id"] for c in light_raid(client, code, fid)["extras"]["raid_cds"]} == {871, 12975, 11958}


def test_identical_personal_saves():
    roster = [{"name": name, "cls": "Mage", "spec": "Frost", "role": "DPS"} for name in ("А", "Б")]
    cds = roster_cooldowns(roster, 60, {11958: 1}, 1, site="forever")
    peak = {"t": 30, "damage": 1000, "ability": "Удар", "deaths": 1}
    plan = make_plan({"site": "forever", "roster_cds": cds, "spikes": [peak]}, {}, [], {})
    assert {(p["player"], p["id"]) for p in plan[0]["picks"]} == {("А", 11958), ("Б", 11958)}


if __name__ == "__main__":
    test_forever_saves()
    test_identical_personal_saves()
    print("OK WoW Forever: личные сейвы, настой на пулле, MRT, Excel и несколько игроков одного класса")
