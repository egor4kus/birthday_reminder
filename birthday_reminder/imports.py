"""Read the owner's workbook and reconcile it with the active list."""

import secrets
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import date
from io import BytesIO
from time import monotonic
from uuid import uuid4
from zipfile import ZipFile

from openpyxl import load_workbook

SHEET = "моло "
MAX_SIZE = 5 * 1024 * 1024
MAX_ROWS = 10_000
MAX_SHEETS = 32
MAX_UNPACKED = 40 * 1024 * 1024
TTL = 15 * 60


class InvalidBook(ValueError):
    pass


class Upload(BytesIO):
    def write(self, data):
        if self.tell() + len(data) > MAX_SIZE:
            raise InvalidBook("Размер файла превышает 5 МБ.")
        return super().write(data)


@dataclass(frozen=True)
class Person:
    name: str
    month: int
    day: int
    id: str = field(default_factory=lambda: str(uuid4()))
    row: int = 0

    @property
    def key(self):
        return self.name.casefold(), self.month, self.day

    @property
    def label(self):
        return f"{self.name} · {self.day:02}.{self.month:02}"


def parse(data: bytes) -> list[Person]:
    if len(data) > MAX_SIZE:
        raise InvalidBook("Размер файла превышает 5 МБ.")
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 512 or sum(e.file_size for e in entries) > MAX_UNPACKED:
                raise InvalidBook("Слишком большая книга после распаковки (до 40 МБ).")
            if any(e.flag_bits & 1 for e in entries):
                raise InvalidBook("Снимите пароль с книги.")
        with closing(
            load_workbook(BytesIO(data), read_only=True, keep_links=False)
        ) as book:
            if len(book.sheetnames) > MAX_SHEETS:
                raise InvalidBook(f"Слишком много листов. Допустимо до {MAX_SHEETS}.")
            if SHEET not in book.sheetnames:
                raise InvalidBook("Не найден лист «моло » с пробелом в конце названия.")
            return _read_rows(book[SHEET])
    except InvalidBook:
        raise
    except Exception:  # noqa: BLE001 - malformed ZIP/XML errors may include user data
        raise InvalidBook(
            "Не удалось прочитать .xlsx. Проверьте файл и снимите пароль."
        ) from None


def _read_rows(sheet):
    # Do not trust the dimensions cached by the spreadsheet editor.
    sheet.reset_dimensions()
    rows = sheet.iter_rows(min_row=5, min_col=2, max_col=3)
    people, errors = [], []
    for n, (b, c) in enumerate(rows, 5):
        if n > MAX_ROWS + 4:
            raise InvalidBook(
                f"Слишком много строк. Допустимо до {MAX_ROWS} после заголовка."
            )
        if b.value is None and c.value is None:
            continue
        name = " ".join(b.value.split()) if isinstance(b.value, str) else ""
        if "f" in (b.data_type, c.data_type):
            errors.append(f"Строка {n} — замените формулу значением.")
        elif not name or len(name) > 120 or b.data_type == "e":
            errors.append(f"B{n} — нужно имя от 1 до 120 символов.")
        elif not isinstance(c.value, date):
            errors.append(f"C{n} — укажите дату Excel, не текст.")
        else:
            people.append(Person(name, c.value.month, c.value.day, row=n))
    if errors:
        details = "\n".join(errors[:12])
        raise InvalidBook(
            f"Ошибок в таблице — {len(errors)}. Исправьте и пришлите заново.\n{details}"
        )
    if not people:
        raise InvalidBook("Список пуст. Проверьте столбцы B и C, начиная со строки 5.")
    return people


class Draft:
    """One in-memory preview. Only unambiguous full matches preserve IDs silently."""

    def __init__(self, people: list[Person], previous: list[Person], version: int):
        self.version = version
        self.token = secrets.token_hex(6)
        self.expires = monotonic() + TTL
        self.people = people.copy()
        self.previous = {p.id: p for p in previous}
        self.unmatched = self.previous.copy()
        old_counts = Counter(p.key for p in previous)
        new_counts = Counter(p.key for p in people)
        self.duplicates = sum(n - 1 for n in new_counts.values() if n > 1)
        unique = {p.key: p for p in previous if old_counts[p.key] == 1}
        self.todo = []
        for i, p in enumerate(people):
            if p.key in unique and new_counts[p.key] == 1:
                old = unique[p.key]
                self.people[i] = replace(p, id=old.id)
                del self.unmatched[old.id]
            else:
                self.todo.append(i)
        self.step = 0

    @property
    def current(self) -> Person | None:
        if self.unmatched and self.step < len(self.todo):
            return self.people[self.todo[self.step]]
        return None

    def choices(self):
        p = self.current

        def rank(old):
            return (
                old.key != p.key,
                old.key[0] != p.key[0],
                old.key[1:] != p.key[1:],
                old.key,
            )

        return sorted(self.unmatched.values(), key=rank)

    def choose(self, old_id: str | None):
        person = self.current
        if not person:
            raise ValueError("Нет строки для сопоставления")
        if old_id:
            old = self.unmatched.pop(old_id)
            self.people[self.todo[self.step]] = replace(person, id=old.id)
        self.step += 1

    def summary(self):
        if self.current:
            raise ValueError("Сначала завершите сопоставление.")
        added = sum(p.id not in self.previous for p in self.people)
        changed = sum(
            (p.name, p.month, p.day) != (old.name, old.month, old.day)
            for p in self.people
            if (old := self.previous.get(p.id))
        )
        result = [
            f"В файле {len(self.people)} записей.",
            f"Новых — {added}, изменено — {changed}, удаляется — {len(self.unmatched)}.",
        ]
        if self.duplicates:
            result.append(
                f"Совпадений имени и даты — {self.duplicates}. Каждая строка останется отдельно."
            )
        if self.unmatched:
            result.append("Будут удалены из активного списка:")
            result.extend("− " + p.label for p in list(self.unmatched.values())[:8])
            if len(self.unmatched) > 8:
                result.append(f"И ещё {len(self.unmatched) - 8}.")
        result.append("Первые строки нового списка:")
        result.extend(p.label for p in self.people[:4])
        result.append(
            "Заменить список для всех групп? Уже начатая рассылка за сегодня не изменится."
        )
        return "\n".join(result)
