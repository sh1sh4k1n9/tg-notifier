import os
import asyncio
import logging
from datetime import datetime
from typing import Optional
from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import Command, CommandStart
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, CallbackQuery, BotCommand,
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton,
)
from aiogram.exceptions import TelegramForbiddenError, TelegramBadRequest, TelegramNetworkError

load_dotenv()

from config import load_config
from matcher import find_matched_keys
from storage import Storage
from proxy import load_proxies, find_working_proxy, mask
from admin import register_admin_handlers, AdminContext

BOT_TOKEN = os.getenv("BOT_TOKEN")
USERBOT_ID = int(os.getenv("USERBOT_ID", "0"))

TOAST_TTL = 4

logging.basicConfig(format="%(asctime)s [%(levelname)s] %(message)s", level=logging.INFO)
log = logging.getLogger("bot")

cfg = load_config("config.yaml")
storage = Storage("subscribers.json")
proxies = load_proxies()

bot: Optional[Bot] = None
dp = Dispatcher(storage=MemoryStorage())


def _make_bot(proxy_url: Optional[str]) -> Bot:
    if proxy_url:
        session = AiohttpSession(proxy=proxy_url)
        return Bot(token=BOT_TOKEN, session=session)
    return Bot(token=BOT_TOKEN)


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


def main_keyboard(is_admin: bool = False) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=MAIN_MENU_TEXT)],
        [KeyboardButton(text=ALL_SUBS_TEXT), KeyboardButton(text=HELP_TEXT)],
    ]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, is_persistent=True)


def subs_inline_keyboard(user_id: int) -> InlineKeyboardMarkup:
    user_subs = set(storage.keys_of(user_id))
    rows = []
    for rule_id, rule in cfg.rules.items():
        prefix = "✅" if rule_id in user_subs else "⬜"
        rows.append([InlineKeyboardButton(
            text=f"{prefix} {rule.name}",
            callback_data=f"toggle:{rule_id}",
        )])
    rows.append([InlineKeyboardButton(text="🔄 Обновить", callback_data="refresh")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ========== Утилиты ==========

async def safe_delete(message: Message):
    try:
        await message.delete()
    except Exception:
        pass


_panels: dict[int, int] = {}


async def replace_panel(chat_id: int, text: str, reply_markup=None, parse_mode="HTML"):
    old_id = _panels.pop(chat_id, None)
    if old_id is not None:
        try:
            await bot.delete_message(chat_id, old_id)
        except Exception:
            pass
    msg = await bot.send_message(chat_id, text, parse_mode=parse_mode, reply_markup=reply_markup)
    _panels[chat_id] = msg.message_id
    return msg


async def toast(chat_id: int, text: str, ttl: int = TOAST_TTL):
    try:
        msg = await bot.send_message(chat_id, text, parse_mode="HTML")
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
    lines = ["<b>Твои подписки:</b>"]
    for sub_id in sub_ids:
        rule = cfg.rules.get(sub_id)
        display = rule.name if rule else f"{sub_id} (удалена)"
        lines.append(f"• {display}")
    return "\n".join(lines)


def _is_admin(user_id: int) -> bool:
    return user_id == cfg.admin_id and cfg.admin_id != 0


# ========== Команды пользователей ==========

@dp.message(CommandStart())
async def cmd_start(message: Message):
    user = message.from_user
    storage.ensure_user(user.id, user.full_name)
    extra = "\n\n🛠 Ты админ. <b>/admin</b> — панель управления." if _is_admin(user.id) else ""
    await message.answer(
        f"Привет, {user.full_name}.\n\n"
        f"Я пересылаю уведомления об угрозе БПЛА из публичных каналов.\n\n"
        f"<b>Как настроить:</b>\n"
        f"• <b>📚 Все подписки</b> — посмотреть категории\n"
        f"• <b>📋 Мои подписки</b> — выбрать нужные галочками\n\n"
        f"⚠️ Бот не первоисточник. Официальные системы оповещения "
        f"(МЧС, региональные власти) приоритетнее."
        f"{extra}",
        parse_mode="HTML",
        reply_markup=main_keyboard(_is_admin(user.id)),
    )


@dp.message(Command("menu"))
async def cmd_menu(message: Message):
    await message.answer("Меню обновлено.", reply_markup=main_keyboard(_is_admin(message.from_user.id)))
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
    if not cfg.rules:
        await toast(message.chat.id, "Подписок пока нет.")
        return
    lines = ["<b>Все доступные подписки:</b>\n"]
    for rule in cfg.rules.values():
        lines.append(f"<b>{rule.name}</b>\n  <i>фильтр:</i> {', '.join(rule.words)}\n")
    await replace_panel(message.chat.id, "\n".join(lines))


@dp.message(F.text == HELP_TEXT)
async def show_help(message: Message):
    await safe_delete(message)
    extra = "\n• <b>/admin</b> — панель администратора" if _is_admin(message.from_user.id) else ""
    await replace_panel(
        message.chat.id,
        "<b>Меню:</b>\n"
        "• <b>📋 Мои подписки</b> — включить или выключить категории\n"
        "• <b>📚 Все подписки</b> — список доступных категорий\n"
        "• <b>❓ Помощь</b> — это сообщение"
        + extra +
        "\n\n<b>О боте:</b>\n"
        "Пересылаю сообщения об угрозе БПЛА из публичных каналов. "
        "Я не первоисточник — официальные системы оповещения приоритетнее. "
        "Если в моих источниках о событии не написали, я промолчу.",
    )


@dp.callback_query(F.data.startswith("toggle:"))
async def cb_toggle(query: CallbackQuery):
    rule_id = query.data.split(":", 1)[1]
    user_id = query.from_user.id
    rule = cfg.rules.get(rule_id)
    if rule is None:
        await query.answer("Эта подписка больше недоступна")
        return

    storage.ensure_user(user_id, query.from_user.full_name)
    if rule_id in storage.keys_of(user_id):
        storage.unsubscribe(user_id, rule_id)
        await query.answer(f"Отключена: {rule.name}")
    else:
        storage.subscribe(user_id, rule_id)
        await query.answer(f"Включена: {rule.name}")

    try:
        await query.message.edit_text(
            _format_my_subs(user_id),
            parse_mode="HTML",
            reply_markup=subs_inline_keyboard(user_id),
        )
    except TelegramBadRequest:
        pass


@dp.callback_query(F.data == "refresh")
async def cb_refresh(query: CallbackQuery):
    user_id = query.from_user.id
    try:
        await query.message.edit_text(
            _format_my_subs(user_id),
            parse_mode="HTML",
            reply_markup=subs_inline_keyboard(user_id),
        )
    except TelegramBadRequest:
        pass
    await query.answer("Обновлено")


# ========== Обработка форвардов ==========

@dp.message(F.from_user.id == USERBOT_ID)
async def handle_forward(message: Message):
    text = message.text or message.caption or ""
    if not text:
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

    await asyncio.gather(*(send_to_user(uid, message, src, matched_names) for uid in recipients))


async def send_to_user(chat_id: int, original: Message, src: str, matched_names: list[str]):
    try:
        await bot.send_message(
            chat_id,
            f"📢 <b>{src}</b>\n🏷 {', '.join(matched_names)}",
            parse_mode="HTML",
        )
        await original.copy_to(chat_id)
        log.info(f"  → {chat_id}")
    except TelegramForbiddenError:
        log.warning(f"  ✗ {chat_id}: заблокировал бота")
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
    Состояние времени последней отправки храним в памяти процесса."""
    last_sent: dict[int, float] = {}  # chat_id -> timestamp
    while True:
        await asyncio.sleep(60)
        try:
            now = asyncio.get_event_loop().time()
            for chat_id, hours in storage.all_with_heartbeat():
                interval = hours * 3600
                last = last_sent.get(chat_id, 0)
                if now - last < interval:
                    continue
                # Шлём
                try:
                    text = (
                        f"✅ <b>Бот живёт</b>\n"
                        f"🕐 {datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
                        f"👥 Подписчиков: {len(storage.all_users())}\n"
                        f"📋 Подписок: {len(cfg.rules)}"
                    )
                    await bot.send_message(chat_id, text, parse_mode="HTML")
                    last_sent[chat_id] = now
                    log.info(f"Heartbeat → {chat_id}")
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

    # Фоновый heartbeat
    asyncio.create_task(heartbeat_loop())

    await polling_with_failover()


if __name__ == "__main__":
    asyncio.run(main())
