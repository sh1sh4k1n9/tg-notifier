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
from aiogram.exceptions import (
    TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter,
)

from config import Rule, Config
from storage import Storage

log = logging.getLogger("bot.admin")


# ID-валидатор: латиница, цифры, подчёркивание, дефис; 1-40 символов.
ID_RE = re.compile(r"^[a-zA-Z0-9_\-]{1,40}$")

# Сколько элементов на одну страницу в админских списках (подписки/пользователи).
ADMIN_PAGE_SIZE = 8

# Алиас для обратной совместимости с тестами/импортами — оставляем привычное имя.
ADMIN_USERS_PAGE_SIZE = ADMIN_PAGE_SIZE

# Пауза между сообщениями при broadcast-рассылке. ~20 msg/sec — безопасно
# ниже Telegram-лимита 30 msg/sec, копий по 1 на получателя.
BROADCAST_DELAY = 0.05

# Каждые сколько успешных отправок обновлять прогресс на админ-панели.
BROADCAST_PROGRESS_EVERY = 50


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


class Broadcast(StatesGroup):
    waiting_message = State()
    confirming = State()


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
        [InlineKeyboardButton(text="📣 Объявление", callback_data="adm:broadcast")],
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


def _parse_words_input(raw_text: str) -> tuple[list[str], list[str]]:
    """Парсит ввод вида 'a, =b, c' в (подстроки, точные слова).
    Префикс `=` означает «искать как целое слово». Дубликаты внутри одного
    ввода (по типу+слову) схлопываются молча."""
    substring: list[str] = []
    exact: list[str] = []
    seen: set[tuple[str, str]] = set()
    for raw in raw_text.split(","):
        raw = raw.strip()
        if not raw:
            continue
        if raw.startswith("="):
            word = raw[1:].strip().casefold()
            if not word:
                continue
            key = ("e", word)
            if key in seen:
                continue
            seen.add(key)
            exact.append(word)
        else:
            word = raw.casefold()
            if not word:
                continue
            key = ("s", word)
            if key in seen:
                continue
            seen.add(key)
            substring.append(word)
    return substring, exact


def words_delete_kb(
    rule_id: str,
    substring_words: list[str],
    exact_words: list[str],
) -> InlineKeyboardMarkup:
    """Кнопки на удаление, разделённые по типу совпадения. Сначала точные,
    потом подстроки, в каждой группе — алфавитно. callback_data хранит
    оригинальный индекс в соответствующем списке (мода 'e' или 's')."""
    rows = []
    for orig_idx, w in sorted(enumerate(exact_words), key=lambda it: it[1]):
        rows.append([InlineKeyboardButton(
            text=f"🎯 {w}",
            callback_data=f"adm:dw:e:{rule_id}:{orig_idx}",
        )])
    for orig_idx, w in sorted(enumerate(substring_words), key=lambda it: it[1]):
        rows.append([InlineKeyboardButton(
            text=f"🔎 {w}",
            callback_data=f"adm:dw:s:{rule_id}:{orig_idx}",
        )])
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


def subs_list_view(
    rules: dict,
    page: int = 0,
) -> tuple[str, InlineKeyboardMarkup]:
    """Pure helper: текст и клавиатура для admin-экрана «📋 Все подписки»
    с пагинацией (8 на страницу). Каждая кнопка ведёт на экран редактирования
    конкретной подписки. Сортировка: по имени правила, регистронезависимая."""
    rule_list = sorted(rules.values(), key=lambda r: r.name.casefold())
    if not rule_list:
        return "Подписок пока нет.", admin_main_kb()

    total = len(rule_list)
    total_pages = max(1, (total + ADMIN_PAGE_SIZE - 1) // ADMIN_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))

    start = page * ADMIN_PAGE_SIZE
    chunk = rule_list[start:start + ADMIN_PAGE_SIZE]

    rows = []
    for rule in chunk:
        rows.append([InlineKeyboardButton(
            text=f"{rule.name} ({rule.total_word_count} слов)",
            callback_data=f"adm:sub:{rule.id}",
        )])

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="◀️", callback_data=f"adm:list_subs:p:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="adm:noop"))
        if page < total_pages - 1:
            nav.append(InlineKeyboardButton(text="▶️", callback_data=f"adm:list_subs:p:{page + 1}"))
        rows.append(nav)

    rows.append([InlineKeyboardButton(text="« Назад", callback_data="adm:back")])

    text = (
        f"<b>📋 Все подписки</b> ({total})\n\n"
        f"Выбери подписку для редактирования:"
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def users_list_view(
    users: list[tuple[int, dict]],
    page: int = 0,
) -> tuple[str, InlineKeyboardMarkup]:
    """Pure helper: текст и клавиатура для экрана «👥 Пользователи» с пагинацией.
    Каждая кнопка — пользователь; тап ведёт на детальный экран. callback_data
    кнопки имени включает текущую страницу для возврата по «« К списку»."""
    if not users:
        return "Пользователей пока нет.", admin_main_kb()

    total = len(users)
    total_pages = max(1, (total + ADMIN_USERS_PAGE_SIZE - 1) // ADMIN_USERS_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))

    start = page * ADMIN_USERS_PAGE_SIZE
    chunk = users[start:start + ADMIN_USERS_PAGE_SIZE]

    rows = []
    for chat_id, info in chunk:
        name = info.get("name", "?")
        n_subs = len(info.get("keys", []))
        blocked_mark = " 🚫" if info.get("blocked") else ""
        rows.append([InlineKeyboardButton(
            text=f"{name} ({n_subs}){blocked_mark}",
            callback_data=f"adm:user:{chat_id}:{page}",
        )])

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="◀️", callback_data=f"adm:users:p:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="adm:noop"))
        if page < total_pages - 1:
            nav.append(InlineKeyboardButton(text="▶️", callback_data=f"adm:users:p:{page + 1}"))
        rows.append(nav)

    rows.append([InlineKeyboardButton(text="« Назад", callback_data="adm:back")])

    text = f"<b>👥 Пользователи</b> ({total})"
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def user_detail_view(
    chat_id: int,
    info: dict,
    rules: dict,
    from_page: int,
) -> tuple[str, InlineKeyboardMarkup]:
    """Pure helper: детальный экран одного пользователя. Имя, id, подписки
    (с пометкой если правило удалено), флаг blocked. Heartbeat не показываем —
    он доступен только админу через /admin → 🔔 Heartbeat."""
    name = info.get("name", "?")
    keys = info.get("keys", [])
    blocked = bool(info.get("blocked"))

    # Собираем (sort_key, line) — чтобы отсортировать по имени правила
    # (а для удалённых — по id-ключу). casefold для регистронезависимости.
    sub_items = []
    for k in keys:
        r = rules.get(k)
        if r is not None:
            sub_items.append((r.name.casefold(), f"• {r.name}"))
        else:
            sub_items.append((k.casefold(), f"• <i>{k} (удалена)</i>"))
    sub_items.sort(key=lambda x: x[0])
    sub_lines = [line for _, line in sub_items]

    lines = [
        f"<b>{name}</b>",
        f"<code>id: {chat_id}</code>",
    ]
    if blocked:
        lines.append("🚫 <i>заблокировал бота</i>")
    lines.append("")
    lines.append(f"<b>Подписки ({len(keys)}):</b>")
    if sub_lines:
        lines.extend(sub_lines)
    else:
        lines.append("<i>(нет)</i>")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="« К списку", callback_data=f"adm:users:p:{from_page}")],
    ])
    return "\n".join(lines), kb


# ========== Регистрация ==========

def register_admin_handlers(dp: Dispatcher, ctx: AdminContext):
    is_admin = AdminFilter(ctx)

    # ---- /admin ----
    @dp.message(Command("admin"), is_admin)
    async def cmd_admin(message: Message):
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
            reply_markup=admin_main_kb(),
        )
        await query.answer()

    def _sub_view(rule: Rule) -> tuple[str, InlineKeyboardMarkup]:
        """Текст и клавиатура экрана одной подписки. Используется при
        просмотре, после удаления слова и после выхода из add-word цикла.
        Два раздела: точные слова и подстроки; пустые разделы не показываем."""
        sections = []
        if rule.exact_words:
            sections.append(
                f"<b>🎯 Точное совпадение:</b>\n{', '.join(sorted(rule.exact_words))}"
            )
        if rule.words:
            sections.append(
                f"<b>🔎 Частичное совпадение:</b>\n{', '.join(sorted(rule.words))}"
            )
        if not sections:
            sections.append("<i>Слов-фильтров нет</i>")

        text = (
            f"<b>{rule.name}</b>\n"
            f"<code>id: {rule.id}</code>\n\n"
            + "\n\n".join(sections)
        )
        return text, sub_actions_kb(rule.id)

    async def _back_to_admin_menu(chat_id: int):
        """Возврат на главный экран /admin. Используется после выхода из FSM,
        чтобы не оставлять висеть устаревшие prompt-сообщения."""
        await ctx.replace_panel(
            chat_id,
            "<b>🛠 Админ-панель</b>\n\nЧто делаем?",
            reply_markup=admin_main_kb(),
        )

    async def _safe_delete_user_msg(message: Message):
        try:
            await message.delete()
        except Exception:
            pass

    # ---- Все подписки ----
    @dp.callback_query(F.data == "adm:list_subs", is_admin)
    async def cb_list_subs(query: CallbackQuery):
        text, kb = subs_list_view(ctx.cfg.rules, page=0)
        await query.message.edit_text(text, reply_markup=kb)
        await query.answer()

    @dp.callback_query(F.data.startswith("adm:list_subs:p:"), is_admin)
    async def cb_list_subs_page(query: CallbackQuery):
        try:
            page = int(query.data.split(":", 3)[3])
        except (ValueError, IndexError):
            page = 0
        text, kb = subs_list_view(ctx.cfg.rules, page=page)
        try:
            await query.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest:
            pass
        await query.answer()

    # ---- Просмотр конкретной подписки ----
    @dp.callback_query(F.data.startswith("adm:sub:"), is_admin)
    async def cb_sub_view(query: CallbackQuery):
        rule_id = query.data.split(":", 2)[2]
        rule = ctx.cfg.rules.get(rule_id)
        if rule is None:
            await query.answer("Подписка не найдена", show_alert=True)
            return
        text, kb = _sub_view(rule)
        await query.message.edit_text(text, reply_markup=kb)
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
        text, kb = subs_list_view(ctx.cfg.rules, page=0)
        await query.message.edit_text(text, reply_markup=kb)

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
        )
        await query.answer()

    @dp.message(RenameSub.waiting_name, is_admin)
    async def msg_rename_name(message: Message, state: FSMContext):
        data = await state.get_data()
        rule_id = data.get("rule_id")
        rule = ctx.cfg.rules.get(rule_id) if rule_id else None

        if message.text == "/cancel":
            await state.clear()
            await _safe_delete_user_msg(message)
            if rule is not None:
                text, kb = _sub_view(rule)
                await ctx.replace_panel(message.chat.id, text, reply_markup=kb)
            else:
                await _back_to_admin_menu(message.chat.id)
            await ctx.toast(message.chat.id, "Отменено")
            return

        new_name = message.text.strip()
        if not new_name:
            # Остаёмся в state, prompt-панель уже на экране
            await _safe_delete_user_msg(message)
            await ctx.toast(message.chat.id, "Название пустое, пришли ещё раз")
            return

        if rule is not None:
            rule.name = new_name
            ctx.cfg.save()
            log.info(f"Переименована {rule_id} → {new_name!r}")
        await state.clear()
        await _safe_delete_user_msg(message)
        if rule is not None:
            text, kb = _sub_view(rule)
            await ctx.replace_panel(message.chat.id, text, reply_markup=kb)
        else:
            await _back_to_admin_menu(message.chat.id)
        await ctx.toast(message.chat.id, f"✅ Переименовано: <b>{new_name}</b>")

    # ---- Добавление подписки (FSM) ----
    @dp.callback_query(F.data == "adm:add_sub", is_admin)
    async def cb_add_sub_start(query: CallbackQuery, state: FSMContext):
        await state.set_state(AddSub.waiting_id)
        await query.message.edit_text(
            "<b>➕ Новая подписка</b>\n\n"
            "Шаг 1/3. Пришли <b>id</b> подписки (латиница/цифры/_/-, например: <code>devops</code>).\n\n"
            "/cancel — отмена.",
        )
        await query.answer()

    @dp.message(AddSub.waiting_id, is_admin)
    async def msg_add_id(message: Message, state: FSMContext):
        if message.text == "/cancel":
            await state.clear()
            await _safe_delete_user_msg(message)
            await _back_to_admin_menu(message.chat.id)
            await ctx.toast(message.chat.id, "Отменено")
            return
        rid = message.text.strip()
        if not ID_RE.match(rid):
            await _safe_delete_user_msg(message)
            await ctx.toast(message.chat.id,
                            "❌ id может содержать только латиницу/цифры/_/-, 1-40 символов")
            return
        if rid in ctx.cfg.rules:
            await _safe_delete_user_msg(message)
            await ctx.toast(message.chat.id, f"❌ id <b>{rid}</b> уже занят")
            return
        await state.update_data(rid=rid)
        await state.set_state(AddSub.waiting_name)
        await _safe_delete_user_msg(message)
        # replace_panel вместо message.answer — иначе prompt-сообщения
        # каждого шага копятся в чате.
        await ctx.replace_panel(
            message.chat.id,
            f"id: <code>{rid}</code>\n\n"
            f"Шаг 2/3. Пришли <b>отображаемое название</b>.\n\n"
            f"/cancel — отмена",
        )

    @dp.message(AddSub.waiting_name, is_admin)
    async def msg_add_name(message: Message, state: FSMContext):
        if message.text == "/cancel":
            await state.clear()
            await _safe_delete_user_msg(message)
            await _back_to_admin_menu(message.chat.id)
            await ctx.toast(message.chat.id, "Отменено")
            return
        name = message.text.strip()
        if not name:
            await _safe_delete_user_msg(message)
            await ctx.toast(message.chat.id, "Название пустое")
            return
        await state.update_data(name=name)
        await state.set_state(AddSub.waiting_words)
        await _safe_delete_user_msg(message)
        await ctx.replace_panel(
            message.chat.id,
            f"Название: <b>{name}</b>\n\n"
            f"Шаг 3/3. Пришли <b>слова-фильтры</b> через запятую "
            f"(например: <code>python, django, =МЧС</code>).\n"
            f"Префикс <code>=</code> — точное совпадение слова "
            f"(без префикса — частичное).\n\n"
            f"/cancel — отмена",
        )

    @dp.message(AddSub.waiting_words, is_admin)
    async def msg_add_words(message: Message, state: FSMContext):
        if message.text == "/cancel":
            await state.clear()
            await _safe_delete_user_msg(message)
            await _back_to_admin_menu(message.chat.id)
            await ctx.toast(message.chat.id, "Отменено")
            return
        sub_words, exact_words = _parse_words_input(message.text)
        if not sub_words and not exact_words:
            await _safe_delete_user_msg(message)
            await ctx.toast(message.chat.id, "Слов нет, пришли ещё раз")
            return
        data = await state.get_data()
        rid, name = data["rid"], data["name"]
        ctx.cfg.rules[rid] = Rule(id=rid, name=name, words=sub_words, exact_words=exact_words)
        ctx.cfg.save()
        log.info(f"Добавлена подписка {rid} ({name}); подстроки={sub_words}, точные={exact_words}")
        await state.clear()
        await _safe_delete_user_msg(message)
        new_rule = ctx.cfg.rules[rid]
        text, kb = _sub_view(new_rule)
        await ctx.replace_panel(message.chat.id, text, reply_markup=kb)
        # Сводка для тоста
        summary = ", ".join(sub_words + [f"={w}" for w in exact_words])
        await ctx.toast(message.chat.id,
                        f"✅ Подписка <b>{name}</b> создана со словами: {summary}")

    # ---- Добавить слово (FSM) ----
    @dp.callback_query(F.data.startswith("adm:addword:"), is_admin)
    async def cb_addword_start(query: CallbackQuery, state: FSMContext):
        rule_id = query.data.split(":", 2)[2]
        rule = ctx.cfg.rules.get(rule_id)
        if rule is None:
            await query.answer("Нет такой", show_alert=True)
            return
        await state.set_state(AddWord.waiting_word)
        await state.update_data(rule_id=rule_id, added_count=0)
        await query.message.edit_text(
            f"<b>{rule.name}</b>\n\n"
            "Пришли слово или несколько через запятую "
            "(например: <code>django, flask, =МЧС</code>).\n"
            "Префикс <code>=</code> — точное совпадение слова "
            "(без префикса — частичное).\n"
            "Можно отправлять несколько сообщений подряд.\n\n"
            "/done — закончить и вернуться к подписке",
        )
        await query.answer()

    @dp.message(AddWord.waiting_word, is_admin)
    async def msg_addword(message: Message, state: FSMContext):
        data = await state.get_data()
        rule_id = data.get("rule_id")

        # Выход из цикла — возврат к экрану подписки.
        if message.text in ("/done", "/cancel"):
            added = data.get("added_count", 0)
            await state.clear()
            await _safe_delete_user_msg(message)
            rule = ctx.cfg.rules.get(rule_id)
            if rule is not None:
                text, kb = _sub_view(rule)
                await ctx.replace_panel(message.chat.id, text, reply_markup=kb)
            else:
                await _back_to_admin_menu(message.chat.id)
            if added:
                await ctx.toast(message.chat.id, f"✅ Добавлено слов: {added}")
            else:
                await ctx.toast(message.chat.id, "Готово")
            return

        # Парсим один или несколько слов через запятую (как при создании подписки),
        # с поддержкой префикса `=` для целых слов.
        sub_words, exact_words = _parse_words_input(message.text)
        if not sub_words and not exact_words:
            await _safe_delete_user_msg(message)
            await ctx.toast(message.chat.id, "Пусто, пришли ещё")
            return

        rule = ctx.cfg.rules.get(rule_id)
        if rule is None:
            await state.clear()
            await _safe_delete_user_msg(message)
            await _back_to_admin_menu(message.chat.id)
            await ctx.toast(message.chat.id, "Подписка исчезла")
            return

        added_display: list[str] = []
        duplicates_display: list[str] = []

        for word in sub_words:
            if word in rule.words:
                duplicates_display.append(word)
            else:
                rule.words.append(word)
                added_display.append(word)

        for word in exact_words:
            if word in rule.exact_words:
                duplicates_display.append(f"={word}")
            else:
                rule.exact_words.append(word)
                added_display.append(f"={word}")

        if added_display:
            ctx.cfg.save()
            log.info(f"К {rule.id} добавлены слова: {added_display}")
            new_total = data.get("added_count", 0) + len(added_display)
            await state.update_data(added_count=new_total)

        await _safe_delete_user_msg(message)

        # Сводный тост
        lines = []
        if added_display:
            lines.append(f"✅ Добавлено: {', '.join(f'<code>{w}</code>' for w in added_display)}")
        if duplicates_display:
            lines.append(f"⚠️ Уже есть: {', '.join(f'<code>{w}</code>' for w in duplicates_display)}")
        if lines:
            await ctx.toast(message.chat.id, "\n".join(lines))

    # ---- Удалить слово ----
    @dp.callback_query(F.data.startswith("adm:delwords:"), is_admin)
    async def cb_delwords_list(query: CallbackQuery):
        rule_id = query.data.split(":", 2)[2]
        rule = ctx.cfg.rules.get(rule_id)
        if rule is None or rule.total_word_count == 0:
            await query.answer("Слов нет", show_alert=True)
            return
        await query.message.edit_text(
            f"<b>{rule.name}</b>\n\n"
            "Выбери слово для удаления:\n"
            "🎯 — точное совпадение, 🔎 — частичное",
            reply_markup=words_delete_kb(rule.id, rule.words, rule.exact_words),
        )
        await query.answer()

    @dp.callback_query(F.data.startswith("adm:dw:"), is_admin)
    async def cb_delword(query: CallbackQuery):
        # Формат: adm:dw:<mode>:<rule_id>:<idx>, mode = e (exact) | s (substring)
        parts = query.data.split(":", 4)
        if len(parts) < 5:
            await query.answer()
            return
        mode, rule_id, idx_s = parts[2], parts[3], parts[4]
        rule = ctx.cfg.rules.get(rule_id)
        if rule is None:
            await query.answer("Нет подписки", show_alert=True)
            return
        target = rule.exact_words if mode == "e" else rule.words
        try:
            idx = int(idx_s)
            word = target[idx]
        except (ValueError, IndexError):
            await query.answer("Слова нет", show_alert=True)
            return
        target.pop(idx)
        ctx.cfg.save()
        log.info(f"Из {rule.id} удалено {'exact ' if mode == 'e' else ''}слово {word!r}")
        await query.answer(f"Удалено: {word}")
        if rule.total_word_count:
            await query.message.edit_text(
                f"<b>{rule.name}</b>\n\n"
                "Выбери слово для удаления:\n"
                "🎯 — точное совпадение, 🔎 — частичное",
                reply_markup=words_delete_kb(rule.id, rule.words, rule.exact_words),
            )
        else:
            text, kb = _sub_view(rule)
            await query.message.edit_text(text, reply_markup=kb)

    # ---- Пользователи ----
    @dp.callback_query(F.data == "adm:users", is_admin)
    async def cb_users(query: CallbackQuery):
        text, kb = users_list_view(ctx.storage.all_users(), page=0)
        await query.message.edit_text(text, reply_markup=kb)
        await query.answer()

    @dp.callback_query(F.data.startswith("adm:users:p:"), is_admin)
    async def cb_users_page(query: CallbackQuery):
        try:
            page = int(query.data.split(":", 3)[3])
        except (ValueError, IndexError):
            page = 0
        text, kb = users_list_view(ctx.storage.all_users(), page=page)
        try:
            await query.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest:
            pass
        await query.answer()

    @dp.callback_query(F.data.startswith("adm:user:"), is_admin)
    async def cb_user_detail(query: CallbackQuery):
        parts = query.data.split(":", 3)
        if len(parts) < 4:
            await query.answer()
            return
        try:
            chat_id = int(parts[2])
            from_page = int(parts[3])
        except ValueError:
            await query.answer()
            return
        info = ctx.storage.get(chat_id)
        if info is None:
            await query.answer("Пользователь не найден", show_alert=True)
            text, kb = users_list_view(ctx.storage.all_users(), page=from_page)
            try:
                await query.message.edit_text(text, reply_markup=kb)
            except TelegramBadRequest:
                pass
            return
        text, kb = user_detail_view(chat_id, info, ctx.cfg.rules, from_page)
        try:
            await query.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest:
            pass
        await query.answer()

    @dp.callback_query(F.data == "adm:noop", is_admin)
    async def cb_adm_noop(query: CallbackQuery):
        await query.answer()

    # ---- Heartbeat ----
    @dp.callback_query(F.data == "adm:hb", is_admin)
    async def cb_hb(query: CallbackQuery):
        current = ctx.storage.get_heartbeat(query.from_user.id)
        status = f"Текущая настройка: <b>{current}ч</b>" if current else "Пинг сейчас выключен."
        text = (
            "<b>🔔 Heartbeat</b>\n\n"
            "Бот будет периодически писать тебе «я живой». Если сообщение не пришло "
            "вовремя — что-то сломалось.\n\n"
            f"{status}\n\nВыбери интервал:"
        )
        await query.message.edit_text(
            text,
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

    # ---- Broadcast / объявление всем ----

    @dp.callback_query(F.data == "adm:broadcast", is_admin)
    async def cb_broadcast_start(query: CallbackQuery, state: FSMContext):
        recipients = ctx.storage.all_active_recipients()
        blocked = len(ctx.storage.all_users()) - len(recipients)
        await state.set_state(Broadcast.waiting_message)
        await query.message.edit_text(
            "<b>📣 Объявление</b>\n\n"
            f"Получателей будет: <b>{len(recipients)}</b>"
            + (f" (пропустим {blocked} заблокировавших)" if blocked else "")
            + "\n\n"
            "Пришли сообщение, которое разослать. Можно текст с разметкой "
            "(жирный/курсив через стандартное Telegram-меню), фото, видео, "
            "документ, голосовое — всё, что бот умеет копировать.\n\n"
            "/cancel — отменить",
        )
        await query.answer()

    @dp.message(Broadcast.waiting_message, is_admin)
    async def msg_broadcast_message(message: Message, state: FSMContext):
        if message.text == "/cancel":
            await state.clear()
            await ctx.replace_panel(
                message.chat.id,
                "<b>🛠 Админ-панель</b>\n\nЧто делаем?",
                reply_markup=admin_main_kb(),
            )
            try:
                await message.delete()
            except Exception:
                pass
            await ctx.toast(message.chat.id, "Отменено")
            return

        # Сохраняем ссылку на оригинал — на отправке будем копировать его
        # через bot.copy_message, чтобы целиком сохранить тип/разметку/медиа.
        await state.update_data(
            from_chat_id=message.chat.id,
            message_id=message.message_id,
        )
        await state.set_state(Broadcast.confirming)

        recipients = ctx.storage.all_active_recipients()
        blocked = len(ctx.storage.all_users()) - len(recipients)

        # Пред-просмотр: показываем админу, как сообщение будет выглядеть у получателей.
        bot = ctx.get_bot()
        try:
            await bot.copy_message(
                chat_id=message.chat.id,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
            )
        except Exception as e:
            log.error(f"broadcast preview не получилось: {e}")
            await state.clear()
            await ctx.toast(message.chat.id,
                            "❌ Не получилось сделать предпросмотр. Это сообщение бот переслать не может.")
            await ctx.replace_panel(
                message.chat.id,
                "<b>🛠 Админ-панель</b>\n\nЧто делаем?",
                reply_markup=admin_main_kb(),
            )
            return

        confirm_text = (
            "<b>📣 Объявление готово</b>\n\n"
            f"Получателей: <b>{len(recipients)}</b>"
            + (f"\nПропустим заблокировавших: {blocked}" if blocked else "")
            + "\n\nПредпросмотр выше ⬆️\n\nОтправить?"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"✅ Отправить всем ({len(recipients)})",
                                  callback_data="adm:bc:send")],
            [InlineKeyboardButton(text="« Отмена", callback_data="adm:bc:cancel")],
        ])
        await ctx.replace_panel(message.chat.id, confirm_text, reply_markup=kb)

    @dp.callback_query(F.data == "adm:bc:cancel", is_admin)
    async def cb_broadcast_cancel(query: CallbackQuery, state: FSMContext):
        await state.clear()
        await query.message.edit_text(
            "<b>🛠 Админ-панель</b>\n\nЧто делаем?",
            reply_markup=admin_main_kb(),
        )
        await query.answer("Отменено")

    @dp.callback_query(F.data == "adm:bc:send", is_admin)
    async def cb_broadcast_send(query: CallbackQuery, state: FSMContext):
        data = await state.get_data()
        from_chat_id = data.get("from_chat_id")
        message_id = data.get("message_id")
        await state.clear()

        if not from_chat_id or not message_id:
            await query.answer("Сессия рассылки протухла, начни заново", show_alert=True)
            return

        recipients = ctx.storage.all_active_recipients()
        if not recipients:
            await query.message.edit_text(
                "Получателей нет — рассылать некому.",
                reply_markup=admin_main_kb(),
            )
            await query.answer()
            return

        await query.answer("Поехали")
        try:
            await query.message.edit_text(
                f"📣 <b>Рассылка началась</b>\n\nВсего: {len(recipients)}\n"
                f"Отправлено: 0",
            )
        except TelegramBadRequest:
            pass

        sent = 0
        failed = 0
        newly_blocked = 0

        async def update_progress():
            try:
                await query.message.edit_text(
                    f"📣 <b>Рассылка идёт</b>\n\n"
                    f"Всего: {len(recipients)}\n"
                    f"Отправлено: {sent}\n"
                    + (f"🚫 Заблокировали: {newly_blocked}\n" if newly_blocked else "")
                    + (f"❌ Ошибок: {failed}\n" if failed else ""),
                )
            except Exception:
                pass  # rate-limit на edit_text — игнорируем

        for i, chat_id in enumerate(recipients, 1):
            bot = ctx.get_bot()  # перечитываем — bot мог быть пересоздан при смене прокси
            try:
                await bot.copy_message(
                    chat_id=chat_id,
                    from_chat_id=from_chat_id,
                    message_id=message_id,
                )
                sent += 1
            except TelegramForbiddenError:
                ctx.storage.mark_blocked(chat_id, True)
                newly_blocked += 1
                log.info(f"broadcast: {chat_id} заблокировал бота, пометил")
            except TelegramRetryAfter as e:
                log.warning(f"broadcast FloodWait {e.retry_after}с, жду")
                await asyncio.sleep(e.retry_after + 1)
                try:
                    await bot.copy_message(
                        chat_id=chat_id,
                        from_chat_id=from_chat_id,
                        message_id=message_id,
                    )
                    sent += 1
                except Exception as e2:
                    log.error(f"broadcast retry to {chat_id}: {e2}")
                    failed += 1
            except Exception as e:
                log.error(f"broadcast to {chat_id}: {e}")
                failed += 1

            if i % BROADCAST_PROGRESS_EVERY == 0:
                await update_progress()

            await asyncio.sleep(BROADCAST_DELAY)

        log.info(f"Рассылка завершена: отправлено {sent}, заблокировали {newly_blocked}, ошибок {failed}")

        summary_lines = [
            "<b>📣 Рассылка завершена</b>",
            "",
            f"✅ Отправлено: {sent}",
        ]
        if newly_blocked:
            summary_lines.append(f"🚫 Заблокировали при отправке: {newly_blocked}")
        if failed:
            summary_lines.append(f"❌ Ошибок: {failed}")
        summary_lines.append("")
        summary_lines.append(f"Всего получателей было: {len(recipients)}")

        try:
            await query.message.edit_text(
                "\n".join(summary_lines),
                reply_markup=admin_main_kb(),
            )
        except TelegramBadRequest:
            # Если за время рассылки сообщение протухло — отрисуем новое
            await ctx.replace_panel(
                from_chat_id,
                "\n".join(summary_lines),
                reply_markup=admin_main_kb(),
            )
