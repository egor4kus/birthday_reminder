"""Stream a consistent backup to stdout, or restore from stdin while stopped."""

import argparse
import os
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO


def backup(path: Path, output: BinaryIO):
    with TemporaryDirectory(dir=path.parent) as directory:
        copy = Path(directory) / "snapshot.sqlite3"
        with (
            closing(
                sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            ) as source,
            closing(sqlite3.connect(copy)) as destination,
        ):
            source.backup(destination)
        with copy.open("rb") as file:
            shutil.copyfileobj(file, output)


def restore(path: Path, source: BinaryIO):
    with TemporaryDirectory(dir=path.parent) as directory:
        copy = Path(directory) / "restore.sqlite3"
        with copy.open("wb") as file:
            shutil.copyfileobj(source, file)
        with closing(sqlite3.connect(copy)) as db:
            if (
                db.execute("PRAGMA user_version").fetchone() != (1,)
                or db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or db.execute("PRAGMA foreign_key_check").fetchone()
            ):
                raise ValueError("Invalid snapshot")
            # The group permissions and delivery history in an old backup can be stale.
            db.execute(
                "UPDATE settings SET enabled=0, last_sync=NULL, trust_after=?",
                (time.time(),),
            )
            db.execute(
                "UPDATE groups SET status='unverified' WHERE status='authorized'"
            )
            db.commit()
            with closing(sqlite3.connect(path)) as destination:
                db.backup(destination)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["save", "restore"])
    args = parser.parse_args()
    os.umask(0o077)
    path = Path(os.getenv("DATA_DIR", "data")) / "birthdays.sqlite3"
    try:
        if args.action == "save":
            if sys.stdout.isatty():
                parser.error("Перенаправьте вывод в файл.")
            backup(path, sys.stdout.buffer)
        else:
            restore(path, sys.stdin.buffer)
    except (ValueError, sqlite3.Error, OSError) as exc:
        raise SystemExit(f"Ошибка резервной копии ({type(exc).__name__}).") from None


if __name__ == "__main__":
    main()
