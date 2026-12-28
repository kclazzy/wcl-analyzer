"""Сводка нескольких боёв. Не зависит от версии экспорта босса внутри APK."""
from openpyxl.utils import get_column_letter

from .excel_report import Sheet
from .names_ru import cls_ru

REVIEW_HEADERS = ["Пиков под защитой", "Пиков с доступным сейвом", "Смерти без конца вайпа", "Без защиты", "Химия по школам"]


def review_values(raid, player):
    score = raid["extras"]["survival"].get(str(player["id"]), {})
    return [score.get("covered"), score.get("eligible"), player["early_deaths"],
            ", ".join(score.get("missed", [])), player["protection"]]


def write_player_comparison(wb, raids):
    """Одна строка на участника боя. ID игрока общий для боссов одного отчёта."""
    review = REVIEW_HEADERS if "survival" in raids[0].get("extras", {}) else []
    s = Sheet(wb, "Игроки × боссы", raids[0]["info"]["demo"],
              {"A": 22, "B": 10, "C": 15, "D": 13, "E": 28, "F": 18, "G": 12, "H": 12,
               "I": 15, "J": 12, "K": 12, "L": 48, "M": 48, "N": 48, "O": 20, "P": 26, "Q": 24, "R": 48, "S": 55,
               "T": 20, "U": 20, "V": 20})
    s.title("Игроки × боссы", "Показаны разобранные бои. Эффекты на пулле и применения зелий учитываются отдельно.")
    rows = []
    for raid in raids:
        info = raid["info"]
        for p in raid["players"]:
            rows.append([p["name"], p["id"], cls_ru(p["cls"]), p["role_ru"], info["boss"],
                         info["difficulty"], round(p["dps"]), round(p["hps"]), p["taken"], p["deaths"],
                         p["potions"], p.get("pull_chemistry"), p.get("potion_names"), p.get("other_uses")])
            if review:
                rows[-1].extend(review_values(raid, p))
            rotation = p.get("rotation") or {}
            rows[-1].extend([p.get("parse"), p.get("bracket"), rotation["cpm"] if rotation.get("count") else None])
    headers = ["Игрок", "ID WCL", "Класс", "Роль", "Босс", "Сложность", "DPS", "HPS",
               "Получено урона", "Смерти", "Зелий", "Химия на пулле", "Зелья за бой", "Другие применения", *review,
               "Процентиль WCL", "По экипировке", "Касты в минуту"]
    first, last = s.table(headers, rows)
    s.ws.auto_filter.ref = f"A{first - 1}:{get_column_letter(len(headers))}{last}"
    s.ws.freeze_panes = f"B{first}"
    if not any(r["summary"].get("incoming") for r in raids):
        return
    totals = Sheet(wb, "Урон рейда", raids[0]["info"]["demo"],
                   {"A": 30, "B": 20, **{c: 18 for c in "CDEFGHIJK"}})
    totals.title("Полученный урон всего рейда", "Урон и темп без поглощения. В последнем столбце учтено поглощение.")
    data = []
    for raid in raids:
        info, a = raid["info"], raid["summary"].get("incoming") or {}
        data.append([info["boss"], info["difficulty"], "Килл" if info["kill"] else "Вайп", info["duration"],
                     info["size"], a.get("damage"), a.get("dtps"), a.get("per_player"), a.get("tanks"), a.get("absorbed"), a.get("total")])
    totals.table(["Босс", "Сложность", "Итог", "Время", "Игроков", "Урон", "Урон/с", "На игрока/с",
                  "Из них танкам", "Поглощено", "С поглощением"], data)
