import sqlite3
from datetime import date
from io import BytesIO
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook

from birthday_reminder.imports import MAX_SIZE, SHEET, Draft, InvalidBook, Person, parse
from birthday_reminder.storage import StaleList


def workbook(rows, sheet=SHEET):
    output = BytesIO()
    book = Workbook()
    book.active.title = "Другой лист"
    book.active["B5"] = "Лишнее"
    ws = book.create_sheet(sheet)
    ws["B4"] = "Имя"
    for i, (name, dob) in enumerate(rows, 5):
        ws[f"B{i}"] = name
        ws[f"C{i}"] = dob
        ws[f"D{i}"] = "=1+1"
    book.save(output)
    return output.getvalue()


def test_excel_layout_and_dates():
    people = parse(
        workbook(
            [
                ("  Майя  А. ", date(2000, 2, 29)),
                (None, None),
                ("Майя А.", date(2024, 2, 29)),
            ]
        )
    )
    assert [p.key for p in people] == [("майя а.", 2, 29)] * 2
    assert people[1].row == 7
    assert UUID(people[1].id) != UUID(people[0].id)


@pytest.mark.parametrize(
    "rows,match",
    [
        ([], "пуст"),
        ([(None, date(2022, 1, 1))], "B5"),
        ([("Тест", None)], "C5"),
        ([("Тест", "31.02")], "C5"),
        ([("=10", date(2020, 1, 1))], "формул"),
        ([("Тест", "=TODAY()")], "формул"),
        ([("  ", date(2020, 1, 1))], "B5"),
    ],
)
def test_bad_rows(rows, match):
    with pytest.raises(InvalidBook, match=match):
        parse(workbook(rows))


def test_rejects_wrong_sheet_or_bad_archives():
    with pytest.raises(InvalidBook, match="пробел"):
        parse(workbook([], "моло"))
    with pytest.raises(InvalidBook, match="прочитать"):
        parse(b"broken")
    with pytest.raises(InvalidBook, match="5 МБ"):
        parse(b"." * (MAX_SIZE + 1))
    data = BytesIO()
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as zipped:
        for i in range(41):
            zipped.writestr(str(i), b"0" * 1024**2)
    with pytest.raises(InvalidBook, match="распаковки"):
        parse(data.getvalue())


def test_renames_duplicates_and_deliberate_replacement():
    old = [
        Person("Лео", 1, 1),
        Person("Лео", 1, 1),
        Person("Мая", 2, 2),
        Person("Сэм", 3, 3),
    ]
    new = [
        Person("Лео", 1, 1),
        Person("Лео", 1, 1),
        Person("Майя", 2, 2),
        Person("сэм", 3, 3),
    ]
    draft = Draft(new, old, 1)
    assert draft.people[3].id == old[3].id
    assert draft.current == new[0] and draft.duplicates == 1
    with pytest.raises(ValueError):
        draft.summary()
    draft.choose(old[1].id)
    draft.choose(None)
    assert draft.choices()[0] == old[2]
    draft.choose(old[2].id)
    assert "Новых — 1, изменено — 2, удаляется — 1" in draft.summary()
    assert [p.id for p in draft.people] == [old[1].id, new[1].id, old[2].id, old[3].id]


async def test_stale_version_and_failed_write_keep_the_active_list(store, now):
    initial = [Person("Пример", 2, 29)]
    await store.replace(initial, 0, now.timestamp())
    with pytest.raises(StaleList):
        await store.replace([Person("Новый", 1, 1)], 0, now.timestamp())
    await store.db.execute("""CREATE TRIGGER fail_write BEFORE INSERT ON birthdays
                              BEGIN SELECT RAISE(ABORT, 'test'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        await store.replace([Person("Новый", 1, 1)], 1, now.timestamp())
    assert await store.active_list() == (1, initial)
