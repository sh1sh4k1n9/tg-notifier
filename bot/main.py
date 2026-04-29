import os
import asyncio
import logging
import signal
import time
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, Optional
from dotenv import load_dotenv

from aiogram import Bot, BaseMiddleware, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import Command, CommandStart
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, CallbackQuery, BotCommand, TelegramObject,
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton,
)
from aiogram.exceptions import (
    TelegramForbiddenError, TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter,
)

load_dotenv()

from config import load_config
from matcher import find_matched_keys
from storage import Storage
from proxy import load_proxies, find_working_proxy, mask
from admin import register_admin_handlers, AdminContext

BOT_TOKEN = os.getenv("BOT_TOKEN")
USERBOT_ID = int(os.getenv("USERBOT_ID", "0"))

TOAST_TTL = 4

# Пауза между отправками при широковещательной рассылке. Telegram держит
# лимит ~30 msg/sec на бота; мы шлём 2 сообщения на получателя (header + copy),
# так что 0.05с между стартами даёт безопасные ~20 получателей/сек.
BROADCAST_DELAY = 0.05

# Минимальный интервал между callback-нажатиями одного пользователя (троттлинг).
CALLBACK_THROTTLE = 0.4

logging.basicConfig(format="%(asctime)s [%(levelname)s] %(message)s", level=logging.INFO)
log = logging.getLogger("bot")

cfg = load_config("config.yaml")
storage = Storage("subscribers.json")
proxies = load_proxies()

bot: Optional[Bot] = None
dp = Dispatcher(storage=MemoryStorage())


class CallbackThrottle(BaseMiddleware):
    """Не пускает callback-нажатия от одного пользователя чаще, чем раз в `rate` сек.
    Защита от спам-кликов по inline-кнопкам, которые иначе заставят бота
    непрерывно дёргать edit_text."""

    def __init__(self, rate: float = CALLBACK_THROTTLE):
        self.rate = rate
        self._last: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is not None:
            now = time.monotonic()
            if now - self._last.get(user.id, 0.0) < self.rate:
                if isinstance(event, CallbackQuery):
                    try:
                        await event.answer("⏳ Слишком быстро, подожди")
                    except Exception:
                        pass
                return None
            self._last[user.id] = now
        return await handler(event, data)


dp.callback_query.middleware(CallbackThrottle())


def _make_bot(proxy_url: Optional[str]) -> Bot:
    default = DefaultBotProperties(parse_mode="HTML")
    if proxy_url:
        session = AiohttpSession(proxy=proxy_url)
        return Bot(token=BOT_TOKEN, session=session, default=default)
    return Bot(token=BOT_TOKEN, default=default)


async def _switch_proxy() -> bool:
    global bot
    log.warning("Пытаюсь переключиться на другой прокси...")
    new_proxy = await find_working_proxy(proxies)
    if new_proxy is None and not proxies:
        return False
    if bot is not None:
        try:
            await bot.session.close()
        except Exception:
            pass
    bot = _make_bot(new_proxy)
    log.info(f"Переключился на: {mask(new_proxy)}")
    return True


# ========== UI ==========

MAIN_MENU_TEXT = "📋 Мои подписки"
ALL_SUBS_TEXT = "📚 Все подписки"
HELP_TEXT = "❓ Помощь"

# Сколько подписок показывать на одной странице в «Все подписки».
ALL_SUBS_PAGE_SIZE = 8


def main_keyboard() -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=MAIN_MENU_TEXT)],
        [KeyboardButton(text=ALL_SUBS_TEXT), KeyboardButton(text=HELP_TEXT)],
    ]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, is_persistent=True)


def all_subs_view(rules, page: int = 0) -> tuple[str, Optional[InlineKeyboardMarkup]]:
    """Строит экран «📚 Все подписки» — имена правил как inline-кнопки
    с пагинацией. Без фильтр-слов. Возвращает (текст, клавиатура).
    Если правил нет — клавиатура None, текст-заглушка.

    Сортировка: по имени правила, регистронезависимая.
    Callback-data кнопок имени включает номер страницы (`subs:i:<rid>:<page>`),
    чтобы из детального экрана знать, на какую страницу возвращаться."""
    rule_list = sorted(rules.values(), key=lambda r: r.name.casefold())
    if not rule_list:
        return "Подписок пока нет.", None

    total = len(rule_list)
    total_pages = max(1, (total + ALL_SUBS_PAGE_SIZE - 1) // ALL_SUBS_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))

    start = page * ALL_SUBS_PAGE_SIZE
    chunk = rule_list[start:start + ALL_SUBS_PAGE_SIZE]

    rows = [
        [InlineKeyboardButton(text=r.name, callback_data=f"subs:i:{r.id}:{page}")]
        for r in chunk
    ]
    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="◀️", callback_data=f"subs:p:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="subs:noop"))
        if page < total_pages - 1:
            nav.append(InlineKeyboardButton(text="▶️", callback_data=f"subs:p:{page + 1}"))
        rows.append(nav)

    text = f"<b>📚 Все доступные подписки</b> ({total})"
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def sub_detail_view(rule, is_subscribed: bool, from_page: int) -> tuple[str, InlineKeyboardMarkup]:
    """Детальный экран одной подписки: имя, слова-фильтры (две группы),
    кнопка подписаться/отписаться, кнопка возврата на страницу `from_page`.
    Слова в каждой группе отсортированы; пустые группы не показываем."""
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
    text = f"<b>{rule.name}</b>\n\n" + "\n\n".join(sections)
    toggle_label = "❌ Отписаться" if is_subscribed else "✅ Подписаться"
    rows = [
        [InlineKeyboardButton(text=toggle_label, callback_data=f"subs:t:{rule.id}:{from_page}")],
        [InlineKeyboardButton(text="« К списку", callback_data=f"subs:p:{from_page}")],
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def my_subs_keyboard(rules, user_subs: set, page: int = 0) -> Optional[InlineKeyboardMarkup]:
    """Клавиатура «📋 Мои подписки»: чекбоксы для каждого правила с пагинацией.
    `user_subs` — id правил, на которые пользователь подписан.
    Возвращает None, если правил нет (тогда экран без кнопок).
    Сортировка: по имени правила, регистронезависимая."""
    rule_list = sorted(rules.values(), key=lambda r: r.name.casefold())
    if not rule_list:
        return None

    total = len(rule_list)
    total_pages = max(1, (total + ALL_SUBS_PAGE_SIZE - 1) // ALL_SUBS_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))

    start = page * ALL_SUBS_PAGE_SIZE
    chunk = rule_list[start:start + ALL_SUBS_PAGE_SIZE]

    rows = []
    for rule in chunk:
        prefix = "✅" if rule.id in user_subs else "⬜"
        rows.append([InlineKeyboardButton(
            text=f"{prefix} {rule.name}",
            callback_data=f"mysubs:t:{rule.id}:{page}",
        )])

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="◀️", callback_data=f"mysubs:p:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="subs:noop"))
        if page < total_pages - 1:
            nav.append(InlineKeyboardButton(text="▶️", callback_data=f"mysubs:p:{page + 1}"))
        rows.append(nav)

    rows.append([InlineKeyboardButton(text="🔄 Обновить", callback_data=f"mysubs:r:{page}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def subs_inline_keyboard(user_id: int, page: int = 0) -> Optional[InlineKeyboardMarkup]:
    return my_subs_keyboard(cfg.rules, set(storage.keys_of(user_id)), page=page)


# ========== Утилиты ==========

async def safe_delete(message: Message):
    try:
        await message.delete()
    except Exception:
        pass


_panels: dict[int, int] = {}


async def replace_panel(chat_id: int, text: str, reply_markup=None):
    old_id = _panels.pop(chat_id, None)
    if old_id is not None:
        try:
            await bot.delete_message(chat_id, old_id)
        except Exception:
            pass
    msg = await bot.send_message(chat_id, text, reply_markup=reply_markup)
    _panels[chat_id] = msg.message_id
    return msg


async def toast(chat_id: int, text: str, ttl: int = TOAST_TTL):
    try:
        msg = await bot.send_message(chat_id, text)
    except Exception as e:
        log.error(f"toast: {e}")
        return

    async def _delete():
        await asyncio.sleep(ttl)
        try:
            await bot.delete_message(chat_id, msg.message_id)
        except Exception:
            pass

    asyncio.create_task(_delete())


def _format_my_subs(user_id: int) -> str:
    sub_ids = storage.keys_of(user_id)
    if not sub_ids:
        return "<b>У тебя нет активных подписок.</b>\nНажми кнопки ниже, чтобы выбрать."
    items = []
    for sub_id in sub_ids:
        rule = cfg.rules.get(sub_id)
        display = rule.name if rule else f"{sub_id} (удалена)"
        items.append(display)
    items.sort(key=str.casefold)
    lines = ["<b>Твои подписки:</b>"]
    lines.extend(f"• {d}" for d in items)
    return "\n".join(lines)


def _is_admin(user_id: int) -> bool:
    return user_id == cfg.admin_id and cfg.admin_id != 0


# ========== Команды пользователей ==========

@dp.message(CommandStart())
async def cmd_start(message: Message):
    user = message.from_user
    storage.ensure_user(user.id, user.full_name)
    # Если пользователь раньше блокировал бота, /start = он снова доступен.
    if storage.is_blocked(user.id):
        storage.mark_blocked(user.id, False)
        log.info(f"{user.id} вернулся, снимаю отметку blocked")
    extra = "\n\n🛠 Ты админ. <b>/admin</b> — панель управления." if _is_admin(user.id) else ""
    if cfg.texts.greeting:
        try:
            greeting = cfg.texts.greeting.format(name=user.full_name)
        except (KeyError, IndexError) as e:
            log.error(f"Битый шаблон texts.greeting в config.yaml: {e}")
            greeting = f"Привет, {user.full_name}."
    else:
        greeting = f"Привет, {user.full_name}."
    await message.answer(greeting + extra, reply_markup=main_keyboard())


@dp.message(Command("menu"))
async def cmd_menu(message: Message):
    # Бот-сообщение «Меню обновлено» НЕ удаляем: к нему привязана reply-клавиатура,
    # удаление сообщения убирает и саму клавиатуру с экрана пользователя.
    await message.answer("Меню обновлено.", reply_markup=main_keyboard())
    await asyncio.sleep(2)
    await safe_delete(message)


@dp.message(F.text == MAIN_MENU_TEXT)
async def show_my_subs(message: Message):
    await safe_delete(message)
    await replace_panel(
        message.chat.id,
        _format_my_subs(message.from_user.id),
        reply_markup=subs_inline_keyboard(message.from_user.id),
    )


@dp.message(F.text == ALL_SUBS_TEXT)
async def show_all_subs(message: Message):
    await safe_delete(message)
    text, kb = all_subs_view(cfg.rules, page=0)
    # Если правил нет — kb=None, replace_panel покажет заглушку и снимет
    # старую панель (например, «Мои подписки»), не оставляя устаревший экран.
    await replace_panel(message.chat.id, text, reply_markup=kb)


@dp.callback_query(F.data.startswith("subs:p:"))
async def cb_subs_page(query: CallbackQuery):
    try:
        page = int(query.data.split(":", 2)[2])
    except (ValueError, IndexError):
        await query.answer()
        return
    text, kb = all_subs_view(cfg.rules, page=page)
    if kb is None:
        # Все правила удалили — отрисуем заглушку и уберём клавиатуру.
        try:
            await query.message.edit_text(text, reply_markup=None)
        except TelegramBadRequest:
            pass
        await query.answer()
        return
    try:
        await query.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass
    await query.answer()


def _parse_subs_action(data: str) -> tuple[Optional[str], int]:
    """Достаёт rule_id и from_page из callback'а вида `subs:<x>:<rid>:<page>`."""
    parts = data.split(":", 3)
    if len(parts) < 4:
        return None, 0
    try:
        return parts[2], int(parts[3])
    except ValueError:
        return parts[2], 0


@dp.callback_query(F.data.startswith("subs:i:"))
async def cb_subs_info(query: CallbackQuery):
    rule_id, from_page = _parse_subs_action(query.data)
    rule = cfg.rules.get(rule_id) if rule_id else None
    if rule is None:
        await query.answer("Эта подписка больше недоступна", show_alert=False)
        # Вернём пользователя на список — возможно, конфиг обновили.
        text, kb = all_subs_view(cfg.rules, page=from_page)
        try:
            await query.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest:
            pass
        return

    is_subbed = rule_id in storage.keys_of(query.from_user.id)
    text, kb = sub_detail_view(rule, is_subbed, from_page)
    try:
        await query.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass
    await query.answer()


@dp.callback_query(F.data.startswith("subs:t:"))
async def cb_subs_toggle(query: CallbackQuery):
    rule_id, from_page = _parse_subs_action(query.data)
    rule = cfg.rules.get(rule_id) if rule_id else None
    if rule is None:
        await query.answer("Эта подписка больше недоступна", show_alert=False)
        return

    user = query.from_user
    storage.ensure_user(user.id, user.full_name)
    if rule_id in storage.keys_of(user.id):
        storage.unsubscribe(user.id, rule_id)
        is_subbed_now = False
        confirm = f"❌ Отписан: {rule.name}"
    else:
        storage.subscribe(user.id, rule_id)
        is_subbed_now = True
        confirm = f"✅ Подписан: {rule.name}"

    text, kb = sub_detail_view(rule, is_subbed_now, from_page)
    try:
        await query.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass
    await query.answer(confirm)


@dp.callback_query(F.data == "subs:noop")
async def cb_subs_noop(query: CallbackQuery):
    await query.answer()


@dp.message(F.text == HELP_TEXT)
async def show_help(message: Message):
    await safe_delete(message)
    extra = "\n• <b>/admin</b> — панель администратора" if _is_admin(message.from_user.id) else ""
    parts = [
        "<b>Меню:</b>\n"
        "• <b>📋 Мои подписки</b> — включить или выключить категории\n"
        "• <b>📚 Все подписки</b> — список доступных категорий\n"
        "• <b>❓ Помощь</b> — это сообщение"
        + extra,
    ]
    if cfg.texts.about:
        parts.append("<b>О боте:</b>\n" + cfg.texts.about)
    await replace_panel(message.chat.id, "\n\n".join(parts))


async def _rerender_my_subs(query: CallbackQuery, page: int):
    user_id = query.from_user.id
    try:
        await query.message.edit_text(
            _format_my_subs(user_id),
            reply_markup=subs_inline_keyboard(user_id, page=page),
        )
    except TelegramBadRequest:
        pass


@dp.callback_query(F.data.startswith("mysubs:t:"))
async def cb_mysubs_toggle(query: CallbackQuery):
    rule_id, page = _parse_subs_action(query.data)
    rule = cfg.rules.get(rule_id) if rule_id else None
    if rule is None:
        await query.answer("Эта подписка больше недоступна")
        return

    user = query.from_user
    storage.ensure_user(user.id, user.full_name)
    if rule_id in storage.keys_of(user.id):
        storage.unsubscribe(user.id, rule_id)
        await query.answer(f"Отключена: {rule.name}")
    else:
        storage.subscribe(user.id, rule_id)
        await query.answer(f"Включена: {rule.name}")

    await _rerender_my_subs(query, page)


@dp.callback_query(F.data.startswith("mysubs:p:"))
async def cb_mysubs_page(query: CallbackQuery):
    try:
        page = int(query.data.split(":", 2)[2])
    except (ValueError, IndexError):
        await query.answer()
        return
    await _rerender_my_subs(query, page)
    await query.answer()


@dp.callback_query(F.data.startswith("mysubs:r:"))
async def cb_mysubs_refresh(query: CallbackQuery):
    try:
        page = int(query.data.split(":", 2)[2])
    except (ValueError, IndexError):
        page = 0
    await _rerender_my_subs(query, page)
    await query.answer("Обновлено")


# ========== Обработка форвардов ==========

@dp.message(F.from_user.id == USERBOT_ID, F.forward_origin)
async def handle_forward(message: Message):
    text = message.text or message.caption or ""
    if not text:
        log.info(f"Форвард без текста (msg_id={message.message_id}), пропускаю")
        return

    matched = find_matched_keys(text, cfg.rules)
    if not matched:
        log.info(f"Совпадений нет: {text[:60]!r}")
        return

    recipients = storage.recipients_for(matched)
    if not recipients:
        log.info(f"Совпало {sorted(matched)}, но подписчиков нет")
        return

    src = "?"
    if message.forward_from_chat:
        src = message.forward_from_chat.title or message.forward_from_chat.username or "?"

    matched_names = sorted(cfg.rules[r].name for r in matched if r in cfg.rules)
    log.info(f"Из '{src}' совпало {matched_names} → {len(recipients)} подписчиков")

    for uid in recipients:
        await send_to_user(uid, message, src, matched_names)
        await asyncio.sleep(BROADCAST_DELAY)


async def _send_one(chat_id: int, original: Message, src: str, matched_names: list[str]):
    await bot.send_message(
        chat_id,
        f"📢 <b>{src}</b>\n🏷 {', '.join(matched_names)}",
    )
    await original.copy_to(chat_id)


async def send_to_user(chat_id: int, original: Message, src: str, matched_names: list[str]):
    try:
        await _send_one(chat_id, original, src, matched_names)
        log.info(f"  → {chat_id}")
    except TelegramRetryAfter as e:
        log.warning(f"  ⏳ {chat_id}: FloodWait {e.retry_after}с, жду и повторяю")
        await asyncio.sleep(e.retry_after + 1)
        try:
            await _send_one(chat_id, original, src, matched_names)
            log.info(f"  → {chat_id} (после FloodWait)")
        except Exception as e2:
            log.error(f"  ✗ {chat_id}: повторная попытка упала ({e2})")
    except TelegramForbiddenError:
        log.warning(f"  ✗ {chat_id}: заблокировал бота, помечаю blocked")
        storage.mark_blocked(chat_id, True)
    except TelegramBadRequest as e:
        log.error(f"  ✗ {chat_id}: {e.message}")
    except TelegramNetworkError as e:
        log.error(f"  ✗ {chat_id}: сетевая ошибка ({e})")
        await _switch_proxy()
    except Exception as e:
        log.error(f"  ✗ {chat_id}: {e}")


# ========== Heartbeat для подписчиков ==========

async def heartbeat_loop():
    """Раз в минуту проверяем, кому пора слать пинг.
    Время последней отправки храним в subscribers.json — переживает рестарт."""
    while True:
        await asyncio.sleep(60)
        try:
            now = time.time()
            for chat_id, hours in storage.all_with_heartbeat():
                interval = hours * 3600
                last = storage.get_last_heartbeat(chat_id) or 0
                if now - last < interval:
                    continue
                try:
                    text = (
                        f"✅ <b>Бот живёт</b>\n"
                        f"🕐 {datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
                        f"👥 Подписчиков: {len(storage.all_users())}\n"
                        f"📋 Подписок: {len(cfg.rules)}"
                    )
                    await bot.send_message(chat_id, text)
                    storage.set_last_heartbeat(chat_id, now)
                    log.info(f"Heartbeat → {chat_id}")
                except TelegramForbiddenError:
                    log.warning(f"Heartbeat → {chat_id}: заблокировал бота, помечаю blocked")
                    storage.mark_blocked(chat_id, True)
                except Exception as e:
                    log.error(f"Heartbeat → {chat_id}: {e}")
        except asyncio.CancelledError:
            return
        except Exception as e:
            log.exception(f"heartbeat_loop: {e}")


# ========== Keep-alive и polling ==========

KEEPALIVE_INTERVAL = 60
KEEPALIVE_TIMEOUT = 15


async def keep_alive():
    global bot
    while True:
        await asyncio.sleep(KEEPALIVE_INTERVAL)
        try:
            await asyncio.wait_for(bot.get_me(), timeout=KEEPALIVE_TIMEOUT)
        except asyncio.CancelledError:
            return
        except Exception as e:
            log.warning(f"Keep-alive упал ({type(e).__name__}: {e})")
            await _switch_proxy()
            try:
                await dp.stop_polling()
            except Exception:
                pass
            return


async def polling_with_failover():
    global bot
    while True:
        ka_task = asyncio.create_task(keep_alive())
        try:
            await dp.start_polling(bot)
            ka_task.cancel()
            return
        except TelegramNetworkError as e:
            log.error(f"Сетевая ошибка polling: {e}")
            if not await _switch_proxy():
                log.error("Прокси не помогли — жду 60с")
                await asyncio.sleep(60)
            else:
                await asyncio.sleep(2)
        except Exception as e:
            log.exception(f"Неожиданная ошибка polling: {e}")
            await asyncio.sleep(30)
        finally:
            ka_task.cancel()
            try:
                await ka_task
            except (asyncio.CancelledError, Exception):
                pass


# ========== main ==========

async def main():
    global bot

    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN не задан в .env")
    if not USERBOT_ID:
        raise SystemExit("USERBOT_ID не задан в .env")

    log.info(f"Подписок в конфиге: {len(cfg.rules)}")
    for rule in cfg.rules.values():
        log.info(f"  • {rule.id} ({rule.name}): {len(rule.words)} слов")
    log.info(f"Админ: {cfg.admin_id or 'не задан'}")
    log.info(f"Прокси в конфиге: {len(proxies)}")

    proxy_url = await find_working_proxy(proxies)
    bot = _make_bot(proxy_url)

    me = await bot.get_me()
    log.info(f"Бот @{me.username} запущен через {mask(proxy_url)}")
    log.info(f"Подписчиков: {len(storage.all_users())}")
    log.info(f"Ожидаю форварды от userbot id={USERBOT_ID}")

    # Регистрируем админ-хендлеры
    admin_ctx = AdminContext(
        cfg=cfg,
        storage=storage,
        get_bot=lambda: bot,
        replace_panel=replace_panel,
        toast=toast,
    )
    register_admin_handlers(dp, admin_ctx)

    await bot.set_my_commands([
        BotCommand(command="menu", description="Открыть меню"),
        BotCommand(command="admin", description="Админ-панель (только админ)"),
    ])

    # Graceful shutdown по SIGTERM/SIGINT.
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig_name in ("SIGTERM", "SIGINT"):
        try:
            loop.add_signal_handler(
                getattr(signal, sig_name),
                lambda s=sig_name: (log.info(f"Получен {s}, останавливаюсь..."), stop_event.set()),
            )
        except NotImplementedError:
            pass  # Windows / не-asyncio loop

    heartbeat_task = asyncio.create_task(heartbeat_loop(), name="heartbeat")
    polling_task = asyncio.create_task(polling_with_failover(), name="polling")
    stop_task = asyncio.create_task(stop_event.wait(), name="stop")

    # Ждём первое из: завершение polling или прилёт сигнала
    await asyncio.wait({polling_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)

    for t in (polling_task, heartbeat_task, stop_task):
        if not t.done():
            t.cancel()
    await asyncio.gather(polling_task, heartbeat_task, stop_task, return_exceptions=True)

    if bot is not None:
        try:
            await bot.session.close()
        except Exception as e:
            log.warning(f"При закрытии bot.session: {e}")
    log.info("Бот остановлен.")


if __name__ == "__main__":
    asyncio.run(main())
