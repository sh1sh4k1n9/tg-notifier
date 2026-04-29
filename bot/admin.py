"""Админские команды бота.

Подключается через register_admin_handlers(dp, ctx). ctx — объект, через
который admin-обработчики получают доступ к bot, rules, storage, и так далее.
Это нужно потому, что bot пересоздаётся при смене прокси, и хендлеры должны
видеть актуальный объект.
"""

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Callable

from aiogram import Dispatcher, F
from aiogram.filters import Command, BaseFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
)
from aiogram.exceptions import TelegramBadRequest

from config import Rule, Config
from storage import Storage

log = logging.getLogger("bot.admin")


# ID-валидатор: латиница, цифры, подчёркивание, дефис; 1-40 символов.
ID_RE = re.compile(r"^[a-zA-Z0-9_\-]{1,40}$")


@dataclass
class AdminContext:
    """Контейнер с зависимостями, нужными админ-хендлерам.
    Поля могут читаться/обновляться извне (например, при hot-reload bot)."""
    cfg: Config
    storage: Storage
    get_bot: Callable      # () -> Bot, всегда возвращает актуальный
    replace_panel: Callable  # async (chat_id, text, reply_markup=None) -> Message
    toast: Callable        # async (chat_id, text, ttl=4) -> None


# ========== FSM-состояния ==========

class AddSub(StatesGroup):
    waiting_id = State()
    waiting_name = State()
    waiting_words = State()


class RenameSub(StatesGroup):
    waiting_name = State()


class AddWord(StatesGroup):
    waiting_word = State()


# ========== Фильтр админа ==========

class AdminFilter(BaseFilter):
    def __init__(self, ctx: AdminContext):
        self.ctx = ctx

    async def __call__(self, event) -> bool:
        user_id = (event.from_user.id if event.from_user else None)
        return user_id == self.ctx.cfg.admin_id and self.ctx.cfg.admin_id != 0


# ========== Клавиатуры ==========

def admin_main_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Все подписки", callback_data="adm:list_subs")],
        [InlineKeyboardButton(text="➕ Добавить подписку", callback_data="adm:add_sub")],
        [InlineKeyboardButton(text="👥 Пользователи", callback_data="adm:users")],
        [InlineKeyboardButton(text="🔔 Heartbeat", callback_data="adm:hb")],
    ])


def sub_actions_kb(rule_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Переименовать", callback_data=f"adm:rename:{rule_id}")],
        [InlineKeyboardButton(text="➕ Добавить слово", callback_data=f"adm:addword:{rule_id}")],
        [InlineKeyboardButton(text="🔻 Удалить слово", callback_data=f"adm:delwords:{rule_id}")],
        [InlineKeyboardButton(text="🗑 Удалить подписку", callback_data=f"adm:delsub:{rule_id}")],
        [InlineKeyboardButton(text="« Назад", callback_data="adm:list_subs")],
    ])


def words_delete_kb(rule_id: str, words: list[str]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"🔻 {w}", callback_data=f"adm:dw:{rule_id}:{i}")]
        for i, w in enumerate(words)
    ]
    rows.append([InlineKeyboardButton(text="« Назад", callback_data=f"adm:sub:{rule_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def heartbeat_kb(current: int | None) -> InlineKeyboardMarkup:
    options = [(0, "Выкл"), (1, "1ч"), (4, "4ч"), (12, "12ч"), (24, "24ч")]
    rows = []
    line = []
    for hours, label in options:
        marker = "•" if (current or 0) == hours else " "
        line.append(InlineKeyboardButton(text=f"{marker}{label}", callback_data=f"adm:hb_set:{hours}"))
        if len(line) == 3:
            rows.append(line); line = []
    if line:
        rows.append(line)
    rows.append([InlineKeyboardButton(text="« Назад", callback_data="adm:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ========== Регистрация ==========

def register_admin_handlers(dp: Dispatcher, ctx: AdminContext):
    is_admin = AdminFilter(ctx)

    # ---- /admin ----
    @dp.message(Command("admin"), is_admin)
    async def cmd_admin(message: Message):
        await message.delete() if False else None
        try:
            await message.delete()
        except Exception:
            pass
        await ctx.replace_panel(
            message.chat.id,
            "<b>🛠 Админ-панель</b>\n\nЧто делаем?",
            reply_markup=admin_main_kb(),
        )

    # ---- /admin: главное меню «Назад» ----
    @dp.callback_query(F.data == "adm:back", is_admin)
    async def cb_back(query: CallbackQuery):
        await query.message.edit_text(
            "<b>🛠 Админ-панель</b>\n\nЧто делаем?",
            parse_mode="HTML",
            reply_markup=admin_main_kb(),
        )
        await query.answer()

    # ---- Все подписки ----
    @dp.callback_query(F.data == "adm:list_subs", is_admin)
    async def cb_list_subs(query: CallbackQuery):
        if not ctx.cfg.rules:
            await query.message.edit_text(
                "Подписок пока нет.",
                reply_markup=admin_main_kb(),
            )
            await query.answer()
            return

        rows = []
        for rule in ctx.cfg.rules.values():
            rows.append([InlineKeyboardButton(
                text=f"{rule.name} ({len(rule.words)} слов)",
                callback_data=f"adm:sub:{rule.id}",
            )])
        rows.append([InlineKeyboardButton(text="« Назад", callback_data="adm:back")])
        await query.message.edit_text(
            "<b>📋 Все подписки</b>\n\nВыбери подписку для редактирования:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
        await query.answer()

    # ---- Просмотр конкретной подписки ----
    @dp.callback_query(F.data.startswith("adm:sub:"), is_admin)
    async def cb_sub_view(query: CallbackQuery):
        rule_id = query.data.split(":", 2)[2]
        rule = ctx.cfg.rules.get(rule_id)
        if rule is None:
            await query.answer("Подписка не найдена", show_alert=True)
            return
        text = (
            f"<b>{rule.name}</b>\n"
            f"<code>id: {rule.id}</code>\n\n"
            f"<b>Слова-фильтры:</b>\n"
            + (", ".join(rule.words) if rule.words else "(пусто)")
        )
        await query.message.edit_text(text, parse_mode="HTML",
                                      reply_markup=sub_actions_kb(rule.id))
        await query.answer()

    # ---- Удаление подписки ----
    @dp.callback_query(F.data.startswith("adm:delsub:"), is_admin)
    async def cb_delsub_confirm(query: CallbackQuery):
        rule_id = query.data.split(":", 2)[2]
        rule = ctx.cfg.rules.get(rule_id)
        if rule is None:
            await query.answer("Уже нет", show_alert=True)
            return
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"⚠️ Удалить «{rule.name}»",
                                  callback_data=f"adm:delsub_yes:{rule_id}")],
            [InlineKeyboardButton(text="« Отмена", callback_data=f"adm:sub:{rule_id}")],
        ])
        await query.message.edit_text(
            f"Точно удалить подписку <b>{rule.name}</b>?\n"
            f"У всех подписчиков она исчезнет из их списков.",
            parse_mode="HTML",
            reply_markup=kb,
        )
        await query.answer()

    @dp.callback_query(F.data.startswith("adm:delsub_yes:"), is_admin)
    async def cb_delsub_yes(query: CallbackQuery):
        rule_id = query.data.split(":", 2)[2]
        rule = ctx.cfg.rules.pop(rule_id, None)
        if rule is None:
            await query.answer("Уже нет", show_alert=True)
            return
        affected = ctx.storage.remove_key_from_all(rule_id)
        ctx.cfg.save()
        log.info(f"Удалена подписка {rule_id} ({rule.name}); затронуто пользователей: {affected}")
        await query.answer(f"Удалена. Затронуто пользователей: {affected}")
        await cb_list_subs(query)

    # ---- Переименование (FSM) ----
    @dp.callback_query(F.data.startswith("adm:rename:"), is_admin)
    async def cb_rename_start(query: CallbackQuery, state: FSMContext):
        rule_id = query.data.split(":", 2)[2]
        rule = ctx.cfg.rules.get(rule_id)
        if rule is None:
            await query.answer("Нет такой", show_alert=True)
            return
        await state.set_state(RenameSub.waiting_name)
        await state.update_data(rule_id=rule_id)
        await query.message.edit_text(
            f"Текущее название: <b>{rule.name}</b>\n\n"
            f"Пришли новое название одним сообщением.\n"
            f"Или /cancel — отменить.",
            parse_mode="HTML",
        )
        await query.answer()

    @dp.message(RenameSub.waiting_name, is_admin)
    async def msg_rename_name(message: Message, state: FSMContext):
        if message.text == "/cancel":
            await state.clear()
            await ctx.toast(message.chat.id, "Отменено")
            return
        new_name = message.text.strip()
        if not new_name:
            await ctx.toast(message.chat.id, "Название пустое, пришли ещё раз")
            return
        data = await state.get_data()
        rule_id = data["rule_id"]
        rule = ctx.cfg.rules.get(rule_id)
        if rule:
            rule.name = new_name
            ctx.cfg.save()
            log.info(f"Переименована {rule_id} → {new_name!r}")
        await state.clear()
        try:
            await message.delete()
        except Exception:
            pass
        await ctx.toast(message.chat.id, f"✅ Переименовано: <b>{new_name}</b>")

    # ---- Добавление подписки (FSM) ----
    @dp.callback_query(F.data == "adm:add_sub", is_admin)
    async def cb_add_sub_start(query: CallbackQuery, state: FSMContext):
        await state.set_state(AddSub.waiting_id)
        await query.message.edit_text(
            "<b>➕ Новая подписка</b>\n\n"
            "Шаг 1/3. Пришли <b>id</b> подписки (латиница/цифры/_/-, например: <code>devops</code>).\n\n"
            "/cancel — отмена.",
            parse_mode="HTML",
        )
        await query.answer()

    @dp.message(AddSub.waiting_id, is_admin)
    async def msg_add_id(message: Message, state: FSMContext):
        if message.text == "/cancel":
            await state.clear()
            await ctx.toast(message.chat.id, "Отменено")
            return
        rid = message.text.strip()
        if not ID_RE.match(rid):
            await ctx.toast(message.chat.id,
                            "❌ id может содержать только латиницу/цифры/_/-, 1-40 символов")
            return
        if rid in ctx.cfg.rules:
            await ctx.toast(message.chat.id, f"❌ id <b>{rid}</b> уже занят")
            return
        await state.update_data(rid=rid)
        await state.set_state(AddSub.waiting_name)
        try:
            await message.delete()
        except Exception:
            pass
        await message.answer(
            f"id: <code>{rid}</code>\n\n"
            f"Шаг 2/3. Пришли <b>отображаемое название</b>.",
            parse_mode="HTML",
        )

    @dp.message(AddSub.waiting_name, is_admin)
    async def msg_add_name(message: Message, state: FSMContext):
        if message.text == "/cancel":
            await state.clear()
            await ctx.toast(message.chat.id, "Отменено")
            return
        name = message.text.strip()
        if not name:
            await ctx.toast(message.chat.id, "Название пустое")
            return
        await state.update_data(name=name)
        await state.set_state(AddSub.waiting_words)
        try:
            await message.delete()
        except Exception:
            pass
        await message.answer(
            f"Название: <b>{name}</b>\n\n"
            f"Шаг 3/3. Пришли <b>слова-фильтры</b> через запятую "
            f"(например: <code>python, django, fastapi</code>).",
            parse_mode="HTML",
        )

    @dp.message(AddSub.waiting_words, is_admin)
    async def msg_add_words(message: Message, state: FSMContext):
        if message.text == "/cancel":
            await state.clear()
            await ctx.toast(message.chat.id, "Отменено")
            return
        words = [w.strip().casefold() for w in message.text.split(",") if w.strip()]
        if not words:
            await ctx.toast(message.chat.id, "Слов нет, пришли ещё раз")
            return
        data = await state.get_data()
        rid, name = data["rid"], data["name"]
        ctx.cfg.rules[rid] = Rule(id=rid, name=name, words=words)
        ctx.cfg.save()
        log.info(f"Добавлена подписка {rid} ({name}) со словами: {words}")
        await state.clear()
        try:
            await message.delete()
        except Exception:
            pass
        await ctx.toast(message.chat.id,
                        f"✅ Подписка <b>{name}</b> создана со словами: {', '.join(words)}")

    # ---- Добавить слово (FSM) ----
    @dp.callback_query(F.data.startswith("adm:addword:"), is_admin)
    async def cb_addword_start(query: CallbackQuery, state: FSMContext):
        rule_id = query.data.split(":", 2)[2]
        rule = ctx.cfg.rules.get(rule_id)
        if rule is None:
            await query.answer("Нет такой", show_alert=True)
            return
        await state.set_state(AddWord.waiting_word)
        await state.update_data(rule_id=rule_id)
        await query.message.edit_text(
            f"<b>{rule.name}</b>\n\nПришли слово, которое добавить. /cancel — отмена.",
            parse_mode="HTML",
        )
        await query.answer()

    @dp.message(AddWord.waiting_word, is_admin)
    async def msg_addword(message: Message, state: FSMContext):
        if message.text == "/cancel":
            await state.clear()
            await ctx.toast(message.chat.id, "Отменено")
            return
        word = message.text.strip().casefold()
        if not word:
            await ctx.toast(message.chat.id, "Пусто, попробуй ещё")
            return
        data = await state.get_data()
        rule = ctx.cfg.rules.get(data["rule_id"])
        if rule is None:
            await state.clear()
            await ctx.toast(message.chat.id, "Подписка исчезла")
            return
        if word in rule.words:
            await ctx.toast(message.chat.id, f"<b>{word}</b> уже есть")
            await state.clear()
            try:
                await message.delete()
            except Exception:
                pass
            return
        rule.words.append(word)
        ctx.cfg.save()
        log.info(f"К {rule.id} добавлено слово {word!r}")
        await state.clear()
        try:
            await message.delete()
        except Exception:
            pass
        await ctx.toast(message.chat.id,
                        f"✅ В <b>{rule.name}</b> добавлено: <code>{word}</code>")

    # ---- Удалить слово ----
    @dp.callback_query(F.data.startswith("adm:delwords:"), is_admin)
    async def cb_delwords_list(query: CallbackQuery):
        rule_id = query.data.split(":", 2)[2]
        rule = ctx.cfg.rules.get(rule_id)
        if rule is None or not rule.words:
            await query.answer("Слов нет", show_alert=True)
            return
        await query.message.edit_text(
            f"<b>{rule.name}</b>\n\nВыбери слово для удаления:",
            parse_mode="HTML",
            reply_markup=words_delete_kb(rule.id, rule.words),
        )
        await query.answer()

    @dp.callback_query(F.data.startswith("adm:dw:"), is_admin)
    async def cb_delword(query: CallbackQuery):
        _, _, rule_id, idx_s = query.data.split(":", 3)
        rule = ctx.cfg.rules.get(rule_id)
        if rule is None:
            await query.answer("Нет подписки", show_alert=True)
            return
        try:
            idx = int(idx_s)
            word = rule.words[idx]
        except (ValueError, IndexError):
            await query.answer("Слова нет", show_alert=True)
            return
        rule.words.pop(idx)
        ctx.cfg.save()
        log.info(f"Из {rule.id} удалено слово {word!r}")
        await query.answer(f"Удалено: {word}")
        if rule.words:
            await query.message.edit_text(
                f"<b>{rule.name}</b>\n\nВыбери слово для удаления:",
                parse_mode="HTML",
                reply_markup=words_delete_kb(rule.id, rule.words),
            )
        else:
            await cb_sub_view(query)

    # ---- Пользователи ----
    @dp.callback_query(F.data == "adm:users", is_admin)
    async def cb_users(query: CallbackQuery):
        users = ctx.storage.all_users()
        if not users:
            await query.message.edit_text(
                "Пользователей пока нет.",
                reply_markup=admin_main_kb(),
            )
            await query.answer()
            return
        lines = ["<b>👥 Пользователи:</b>\n"]
        for chat_id, info in users:
            name = info.get("name", "?")
            keys = info.get("keys", [])
            hb = info.get("heartbeat_hours")
            sub_names = []
            for k in keys:
                r = ctx.cfg.rules.get(k)
                sub_names.append(r.name if r else f"{k}(?)")
            lines.append(
                f"• <b>{name}</b> (<code>{chat_id}</code>)\n"
                f"   подписки: {', '.join(sub_names) if sub_names else '—'}"
                + (f"\n   🔔 пинг: {hb}ч" if hb else "")
            )
        await query.message.edit_text(
            "\n".join(lines),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="« Назад", callback_data="adm:back")]
            ]),
        )
        await query.answer()

    # ---- Heartbeat ----
    @dp.callback_query(F.data == "adm:hb", is_admin)
    async def cb_hb(query: CallbackQuery):
        current = ctx.storage.get_heartbeat(query.from_user.id)
        text = (
            "<b>🔔 Heartbeat</b>\n\n"
            "Бот будет периодически писать тебе «я живой». Если сообщение не пришло "
            "вовремя — что-то сломалось.\n\n"
            f"Текущая настройка: <b>{current}ч</b>" if current else
            "<b>🔔 Heartbeat</b>\n\nПинг сейчас выключен.\n\nВыбери интервал:"
        )
        await query.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=heartbeat_kb(current),
        )
        await query.answer()

    @dp.callback_query(F.data.startswith("adm:hb_set:"), is_admin)
    async def cb_hb_set(query: CallbackQuery):
        hours = int(query.data.split(":", 2)[2])
        ctx.storage.ensure_user(query.from_user.id, query.from_user.full_name)
        ctx.storage.set_heartbeat(query.from_user.id, hours if hours else None)
        if hours:
            await query.answer(f"Включено: каждые {hours}ч")
        else:
            await query.answer("Выключено")
        # Перерисуем
        await cb_hb(query)
