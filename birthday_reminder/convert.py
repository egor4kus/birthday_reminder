"""Standalone conversion, without Telegram credentials or access to the live DB."""

import argparse
import csv
import os
from pathlib import Path

from .imports import MAX_SIZE, InvalidBook, parse


def main():
    parser = argparse.ArgumentParser(
        description="Преобразовать Excel в CSV с новыми UUID."
    )
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        with args.source.open("rb") as source:
            people = parse(source.read(MAX_SIZE + 1))
        with args.destination.open("x", encoding="utf-8", newline="") as output:
            rows = csv.writer(output)
            rows.writerow(("id", "name", "month", "day"))
            rows.writerows((p.id, p.name, p.month, p.day) for p in people)
    except InvalidBook as error:
        parser.error(str(error))
    except OSError:
        parser.error(
            "Проверьте входной файл, права доступа и укажите новый путь для CSV."
        )
    print(f"Записей сохранено — {len(people)}.")


if __name__ == "__main__":
    main()
