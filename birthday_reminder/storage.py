import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import aiosqlite

from .imports import Person

log = logging.getLogger(__name__)
DAY = 86400


class StaleList(Exception):
    pass


async def one(db, sql, args=()):
    rows = await db.execute_fetchall(sql, args)
    return rows[0] if rows else None


class Store:
    def __init__(self, db):
        self.db = db
        self.lock = asyncio.Lock()

    @asynccontextmanager
    async def transaction(self):
        async with self.lock:
            await self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
                await self.db.commit()
            except BaseException:
                await self.db.rollback()
                raise

    async def initialize(self, owner: int, bot: int, now: float):
        db = self.db
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA foreign_keys=ON")
        await db.execute("PRAGMA busy_timeout=5000")
        version = (await one(db, "PRAGMA user_version"))[0]
        if version == 0:
            await db.executescript(Path(__file__).with_name("001.sql").read_text())
        elif version != 1:
            raise RuntimeError("Unsupported schema")
        async with self.transaction():
            await db.execute(
                "UPDATE deliveries SET state='unknown', error='restart' WHERE state='sending'"
            )
            s = await one(db, "SELECT * FROM settings")
            if s["bot"] is not None and (owner != s["owner"] or bot != s["bot"]):
                await db.execute(
                    "UPDATE groups SET status='unverified' WHERE status='authorized'"
                )
                await db.execute("DELETE FROM membership_updates")
                await db.execute(
                    "UPDATE settings SET trust_after=?, last_sync=NULL", (now,)
                )
            elif s["last_sync"] is None:
                # An interrupted first drain may have committed a join but no checkpoint.
                await db.execute(
                    "UPDATE groups SET status='unverified' WHERE status='authorized'"
                )
            await db.execute("UPDATE settings SET owner=?, bot=?", (owner, bot))

    async def check_continuity(self, now: float):
        """Called before accepting events, even on the first poll after a network outage."""
        async with self.transaction() as db:
            last = (await one(db, "SELECT last_sync FROM settings"))[0]
            if last is not None and not 0 <= now - last < DAY:
                await db.execute(
                    "UPDATE settings SET trust_after=?, last_sync=NULL", (now,)
                )
                cursor = await db.execute(
                    "UPDATE groups SET status='unverified' WHERE status='authorized'"
                )
                return cursor.rowcount > 0
            return False

    async def synced(self, now: float):
        async with self.transaction() as db:
            await db.execute("UPDATE settings SET last_sync=?", (now,))
            await db.execute(
                "DELETE FROM membership_updates WHERE received < ?", (now - 2 * DAY,)
            )

    async def membership(self, uid, chat, title, action, actor, when, now):
        async with self.transaction() as db:
            result = await db.execute(
                "INSERT OR IGNORE INTO membership_updates VALUES (?,?)", (uid, now)
            )
            if not result.rowcount:
                return
            s = await one(db, "SELECT owner,trust_after FROM settings")
            if action == "join" and actor == s["owner"] and when >= s["trust_after"]:
                await db.execute(
                    """INSERT INTO groups(chat_id,title,status,added_by,added_at)
                       VALUES (?,?,'authorized',?,?)
                       ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title,
                         status='authorized', added_by=excluded.added_by, added_at=excluded.added_at""",
                    (chat, title, actor, when),
                )
                log.info("Группа подключена владельцем")
            elif action in ("join", "leave"):
                await db.execute(
                    "UPDATE groups SET status='inactive' WHERE chat_id=?", (chat,)
                )
                log.info("Доступ группы отключён")

    async def migrate(self, uid, old_id, new_id, now):
        """Only Telegram service fields can link the two chat IDs. Require a fresh join."""
        async with self.transaction() as db:
            result = await db.execute(
                "INSERT OR IGNORE INTO membership_updates VALUES (?,?)", (uid, now)
            )
            if not result.rowcount:
                return
            if not await one(db, "SELECT 1 FROM groups WHERE chat_id=?", (old_id,)):
                return
            await db.execute(
                "UPDATE groups SET status='unverified' WHERE chat_id IN (?,?)",
                (old_id, new_id),
            )
            # Cascading foreign keys preserve the snapshots and deliveries.
            await db.execute(
                """UPDATE groups SET chat_id=? WHERE chat_id=?
                   AND NOT EXISTS (SELECT 1 FROM groups WHERE chat_id=?)""",
                (new_id, old_id, new_id),
            )

    async def set_enabled(self, enabled):
        async with self.transaction() as db:
            await db.execute("UPDATE settings SET enabled=?", (enabled,))

    async def active_list(self):
        async with self.lock:
            version = (await one(self.db, "SELECT version FROM settings"))[0]
            rows = await self.db.execute_fetchall(
                "SELECT id,name,month,day FROM birthdays WHERE active=1 ORDER BY rowid"
            )
            return version, [Person(**dict(row)) for row in rows]

    async def replace(self, people: list[Person], version: int, now: float):
        if not people or len({p.id for p in people}) != len(people):
            raise ValueError("Invalid list")
        async with self.transaction() as db:
            result = await db.execute(
                "UPDATE settings SET version=version+1, imported=? WHERE version=?",
                (now, version),
            )
            if not result.rowcount:
                raise StaleList
            await db.execute("UPDATE birthdays SET active=0 WHERE active=1")
            await db.executemany(
                """INSERT INTO birthdays VALUES (?,?,?,?,1)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name, month=excluded.month,
                     day=excluded.day, active=1""",
                [(p.id, p.name, p.month, p.day) for p in people],
            )
        log.info("Записей загружено: %d", len(people))

    async def status(self, today):
        async with self.lock:
            s = await one(
                self.db,
                """SELECT *, (SELECT count(*) FROM birthdays WHERE active=1)
                            AS total FROM settings""",
            )
            groups = await self.db.execute_fetchall(
                "SELECT * FROM groups WHERE status!='inactive' ORDER BY title"
            )
            issues = await self.db.execute_fetchall(
                """SELECT d.*,g.title FROM deliveries d JOIN groups g USING(chat_id)
                   WHERE d.local_date=? AND (state IN ('unknown','failed')
                      OR (state='pending' AND error IS NOT NULL)) ORDER BY d.id""",
                (today,),
            )
            return s, groups, issues

    async def manual_targets(self, today):
        """Only the live list and current group permissions matter for a manual send."""
        async with self.lock:
            loaded = (await one(self.db, "SELECT version FROM settings"))[0]
            names = await self.db.execute_fetchall(
                "SELECT name FROM birthdays WHERE active=1 AND month=? AND day=?",
                (today.month, today.day),
            )
            chats = await self.db.execute_fetchall(
                "SELECT chat_id FROM groups WHERE status='authorized'"
            )
        return loaded, [row[0] for row in names], [row[0] for row in chats]

    async def prepare(self, local: datetime):
        today, now = local.date().isoformat(), local.timestamp()
        async with self.transaction() as db:
            groups = await db.execute_fetchall(
                """SELECT g.chat_id,s.version FROM groups g CROSS JOIN settings s
                   WHERE g.status='authorized' AND s.enabled=1 AND s.version>0
                   AND NOT EXISTS (SELECT 1 FROM daily_runs r
                                   WHERE r.chat_id=g.chat_id AND r.local_date=?)""",
                (today,),
            )
            for group in groups:
                key = group["chat_id"], today
                await db.execute(
                    "INSERT INTO daily_runs VALUES (?,?,?,NULL)",
                    (*key, group["version"]),
                )
                await db.execute(
                    """INSERT INTO deliveries(chat_id,local_date,birthday_id,name)
                       SELECT ?,?,id,name FROM birthdays WHERE active=1 AND month=? AND day=?""",
                    (*key, local.month, local.day),
                )
                await self._complete(db, *key, now)
                log.info("Подготовлена дневная рассылка")

    @staticmethod
    async def _complete(db, chat, today, now):
        await db.execute(
            """UPDATE daily_runs SET completed=? WHERE chat_id=? AND local_date=?
               AND NOT EXISTS (SELECT 1 FROM deliveries WHERE chat_id=? AND local_date=?
                               AND state!='sent')""",
            (now, chat, today, chat, today),
        )

    async def claim(self, local: datetime):
        """Reserve just one message. No SQLite transaction spans a Telegram request."""
        today, now = local.date().isoformat(), local.timestamp()
        async with self.transaction() as db:
            row = await one(
                db,
                """
                SELECT d.*,max(g.next_send,d.retry_at) AS due
                FROM deliveries d JOIN groups g USING(chat_id) CROSS JOIN settings s
                WHERE d.local_date=? AND d.state='pending' AND g.status='authorized'
                    AND s.enabled=1
                ORDER BY due,d.id LIMIT 1""",
                (today,),
            )
            if not row or row["due"] > now:
                return None, row["due"] - now if row else 20
            await db.execute(
                "UPDATE deliveries SET state='sending',attempts=attempts+1,last_try=? WHERE id=?",
                (now, row["id"]),
            )
            await db.execute(
                "UPDATE groups SET next_send=? WHERE chat_id=?",
                (now + 3.1, row["chat_id"]),
            )
            return row, 0

    async def finish(
        self, item, now, state, *, error=None, message_id=None, retry=0, blocked=False
    ):
        async with self.transaction() as db:
            if blocked:
                await db.execute(
                    "UPDATE groups SET status='blocked' WHERE chat_id=?",
                    (item["chat_id"],),
                )
            if retry:
                await db.execute(
                    "UPDATE groups SET next_send=max(next_send,?) WHERE chat_id=?",
                    (now + retry, item["chat_id"]),
                )
            await db.execute(
                """UPDATE deliveries SET state=?,message_id=?,error=?,retry_at=?
                   WHERE id=? AND state='sending'""",
                (state, message_id, error, now + retry, item["id"]),
            )
            if state == "sent":
                await self._complete(db, item["chat_id"], item["local_date"], now)
        log.info("Результат отправки: %s (%s)", state, error or "ok")

    async def resolve(self, delivery_id, attempt, local: datetime, repeat: bool):
        async with self.transaction() as db:
            row = await one(
                db,
                """SELECT * FROM deliveries WHERE id=? AND attempts=?
                       AND state IN ('unknown','failed') AND local_date=?""",
                (delivery_id, attempt, local.date().isoformat()),
            )
            if not row:
                return False
            await db.execute(
                "UPDATE deliveries SET state=?,error=NULL,retry_at=0 WHERE id=?",
                ("pending" if repeat else "sent", delivery_id),
            )
            if not repeat:
                await self._complete(
                    db, row["chat_id"], row["local_date"], local.timestamp()
                )
            return True


@asynccontextmanager
async def database(path: Path, owner: int, bot: int, now: float):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    async with aiosqlite.connect(path / "birthdays.sqlite3") as connection:
        store = Store(connection)
        await store.initialize(owner, bot, now)
        yield store
