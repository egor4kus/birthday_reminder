"""Owner-only Telegram controls. A pending workbook never touches persistent storage."""

import asyncio
import logging
from contextlib import suppress
from datetime import datetime
from time import monotonic

from aiogram import Bot
from aiogram.exceptions import AiogramError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update

from .config import Settings
from .imports import MAX_SIZE, Draft, InvalidBook, Upload, parse
from .storage import StaleList, Store

log = logging.getLogger(__name__)
PAGE = 5
HINT = (
    "Пришлите сюда .xlsx как документ (до 5 МБ).\n"
    "Лист «моло » с пробелом в конце. С 5-й строки в B укажите имя, в C — дату Excel. "
    "Год не учитывается. Я покажу сводку перед заменой списка."
)


def keyboard(rows):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=label, callback_data=data)
                for label, data in row
            ]
            for row in rows
        ]
    )


def preview(draft: Draft, page=0):
    prefix = f"i:{draft.token}:{draft.step}:"
    cancel = ("Отменить", prefix + "cancel")
    if not draft.current:
        return draft.summary(), [[("Применить", prefix + "apply"), cancel]]
    person = draft.current
    choices = draft.choices()
    start = page * PAGE
    text = (
        f"Строка {person.row} — {person.label}.\n"
        "Это кто-то из прежнего списка? Выберите запись, чтобы сохранить историю, "
        "или укажите, что это новый человек. В конце я покажу сводку."
    )
    rows = [
        [(f"{p.label[:44]} · {p.id[:6]}", prefix + str(i))]
        for i, p in enumerate(choices[start : start + PAGE], start)
    ]
    nav = []
    if page:
        nav.append(("← Назад", prefix + f"p{page - 1}"))
    if start + PAGE < len(choices):
        nav.append(("Ещё →", prefix + f"p{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([("Новый человек", prefix + "new"), cancel])
    return text, rows


class Admin:
    def __init__(self, bot: Bot, settings: Settings, store: Store, clock):
        self.bot = bot
        self.owner = settings.owner
        self.config = settings
        self.store = store
        self.clock = clock
        self.draft: Draft | None = None
        self.upload: asyncio.Task | None = None
        self.manual_requests = 0

    async def show(self, text, rows=None, edit=None):
        markup = keyboard(rows) if rows else None
        if edit:
            await self.bot.edit_message_text(
                text=text, chat_id=self.owner, message_id=edit, reply_markup=markup
            )
        else:
            await self.bot.send_message(self.owner, text, reply_markup=markup)

    async def status(self, notice="", page=0, edit=None):
        s, groups, issues = await self.store.status(self.clock().date().isoformat())
        enabled = s["enabled"]
        lines = [
            "🔔 Напоминания включены" if enabled else "⏸ Напоминания на паузе",
            f"Ежедневно в {self.config.at:%H:%M} · {self.config.zone}",
        ]
        if s["version"]:
            updated = datetime.fromtimestamp(s["imported"], self.config.zone)
            lines.append(
                f"Записей — {s['total']}. Обновлено {updated:%d.%m.%Y в %H:%M}."
            )
        else:
            lines.append(
                "Список пока пуст. Нажмите «Обновить список» и пришлите Excel."
            )
        if not groups:
            lines.append(
                "Нет подключённых групп. Добавьте меня в группу со своего аккаунта."
            )
        else:
            lines.append("\nГруппы")
            labels = {
                "authorized": "подключена",
                "blocked": "нет доступа",
                "unverified": "нужна проверка",
            }
            for g in groups[page * 10 : page * 10 + 10]:
                lines.append(f"• {g['title'][:100]} — {labels[g['status']]}")
            if any(g["status"] != "authorized" for g in groups):
                lines.append(
                    "Для восстановления доступа проверьте права, удалите бота и добавьте заново."
                )
        buttons = []
        if len(groups) > 10:
            buttons.append(
                [
                    (
                        "Другие группы →",
                        f"groups:{(page + 1) % ((len(groups) + 9) // 10)}",
                    )
                ]
            )
        if issues:
            manual = [i for i in issues if i["state"] in ("unknown", "failed")]
            lines.append(f"\nСегодня требуют внимания — {len(issues)}.")
            if len(issues) > len(manual):
                lines.append(
                    "Есть отложенные отправки. Проверьте доступ и ограничения Telegram."
                )
            if manual:
                item = manual[0]
                key = f"{item['id']}:{item['attempts']}"
                lines.append(f"«{item['title'][:100]}» · {item['name']}")
                if item["state"] == "unknown":
                    lines.append(
                        "Неясно, дошло ли сообщение. Проверьте группу. Повтор может создать дубль."
                    )
                else:
                    lines.append("Отправка не удалась. Проверьте права бота в группе.")
                buttons.append(
                    [("Уже доставлено", "sent:" + key), ("Повторить", "retry:" + key)]
                )
        if notice:
            lines.insert(0, notice + "\n")
        pause = ("Приостановить", "pause") if enabled else ("Возобновить", "resume")
        buttons.extend(
            [
                [("Статус", "status"), pause],
                [("Отправить за сегодня", "today")],
                [("Обновить список", "upload")],
            ]
        )
        await self.show("\n".join(lines), buttons, edit=edit)

    async def discard(self):
        if self.upload:
            self.upload.cancel()
            with suppress(asyncio.CancelledError):
                await self.upload
            self.upload = None
        self.draft = None

    def expire(self):
        if self.draft and self.draft.expires <= monotonic():
            self.draft = None

    async def handle(self, update: Update):
        callback = update.callback_query
        message = callback.message if callback else update.message
        if (
            not isinstance(message, Message)
            or message.chat.type != "private"
            or message.chat.id != self.owner
        ):
            return
        actor = callback.from_user if callback else message.from_user
        if not actor or actor.id != self.owner:
            return
        if callback:
            with suppress(AiogramError, OSError):
                await self.bot.answer_callback_query(callback.id, request_timeout=3)
            await self.action(callback.data or "", message.message_id)
        elif message.document:
            await self.discard()
            doc = message.document
            if not (doc.file_name or "").lower().endswith(".xlsx"):
                await self.show(HINT)
            elif not doc.file_size or doc.file_size > MAX_SIZE:
                await self.show("Нужен непустой .xlsx размером до 5 МБ.")
            else:
                self.upload = asyncio.create_task(self.read_document(doc))
        elif message.text == "/cancel":
            await self.discard()
            await self.status("Загрузка отменена.")
        elif message.text in ("/start", "/status", "/help"):
            await self.status()

    async def read_document(self, doc):
        try:
            try:
                with Upload() as stream:
                    await self.bot.download(doc, destination=stream)
                    people = await asyncio.to_thread(parse, stream.getvalue())
                version, previous = await self.store.active_list()
                self.draft = Draft(people, previous, version)
                await self.show(*preview(self.draft))
            except InvalidBook as exc:
                await self.show(str(exc))
        except Exception as exc:  # noqa: BLE001 - do not expose file contents from background task errors
            self.draft = None
            log.warning("Ошибка загрузки: %s", type(exc).__name__)
            with suppress(AiogramError, OSError):
                await self.show(
                    "Не удалось загрузить файл. Список не изменён. Пришлите .xlsx заново."
                )

    async def action(self, data, message_id):
        if data == "status":
            await self.status()
        elif data == "today":
            # Wait for polling to finish processing any queued group removals.
            self.manual_requests += 1
        elif data == "upload":
            await self.show(HINT)
        elif data in ("pause", "resume"):
            enabled = data == "resume"
            await self.store.set_enabled(enabled)
            await self.status(
                "Проверю сегодняшний день."
                if enabled
                else "Рассылка остановлена. Уже начатая отправка могла завершиться."
            )
        elif data.startswith("i:"):
            await self.import_action(data, message_id)
        elif data.startswith("groups:") and data[7:].isdecimal() and len(data) < 15:
            await self.status(page=int(data[7:]))
        else:
            match data.split(":"):
                case [("sent" | "retry") as action, item, attempt] if (
                    item.isdecimal()
                    and attempt.isdecimal()
                    and len(item) <= 18
                    and len(attempt) <= 8
                ):
                    ok = await self.store.resolve(
                        int(item), int(attempt), self.clock(), action == "retry"
                    )
                    await self.status(
                        "Решение сохранено." if ok else "Эта кнопка уже неактуальна."
                    )

    async def import_action(self, data, message_id):
        self.expire()
        draft = self.draft
        if not draft or not data.startswith(f"i:{draft.token}:{draft.step}:"):
            await self.show(
                "Эта кнопка устарела. Используйте последнюю сводку или пришлите файл заново."
            )
            return
        action = data.split(":", 3)[3]
        if action == "cancel":
            await self.discard()
            await self.show("Загрузка отменена. Список не изменён.", edit=message_id)
        elif action == "apply" and not draft.current:
            self.draft = None
            try:
                await self.store.replace(
                    draft.people, draft.version, self.clock().timestamp()
                )
            except StaleList:
                await self.show(
                    "Список уже изменился. Пришлите файл заново.", edit=message_id
                )
                return
            await self.status(
                f"✅ Применено записей — {len(draft.people)}.", edit=message_id
            )
        elif draft.current:
            page = 0
            if action == "new":
                draft.choose(None)
            elif action.isdecimal() and int(action) < len(draft.unmatched):
                draft.choose(draft.choices()[int(action)].id)
            elif (
                action.startswith("p")
                and action[1:].isdecimal()
                and int(action[1:]) * PAGE < len(draft.unmatched)
            ):
                page = int(action[1:])
            else:
                return
            await self.show(*preview(draft, page), edit=message_id)
