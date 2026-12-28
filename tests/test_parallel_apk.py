"""Проверка отдельной установки Android на реальных файлах сборки."""
import sys
from pathlib import Path
from subprocess import check_output


def package(aapt, apk):
    line = check_output([aapt, "dump", "badging", apk], text=True).splitlines()[0]
    return line.split("name='", 1)[1].split("'", 1)[0]


if __name__ == "__main__":
    tools, standard, parallel = map(Path, sys.argv[1:])
    if not parallel.is_file():
        raise SystemExit("Отсутствует отдельный APK для установки рядом")
    for apk in (standard, parallel):
        check_output([tools / "apksigner", "verify", apk])
    if package(tools / "aapt", standard) == package(tools / "aapt", parallel):
        raise SystemExit("Конфликт имён пакетов Android")
    print("Оба APK подписаны и имеют разные имена пакетов")
