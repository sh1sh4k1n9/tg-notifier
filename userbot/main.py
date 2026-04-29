import os
import asyncio
import logging
import signal
from typing import Optional
from dotenv import load_dotenv
from telethon import TelegramClient, events
from telethon.errors import FloodWaitError

load_dotenv()

from proxy import load_proxies, find_working_proxy, mask, make_client_kwargs, ProxyInfo

API_ID = int(os.getenv("API_ID"))
API_HASH = os.getenv("API_HASH")
CHANNELS = [c.strip() for c in os.getenv("CHANNELS", "").split(",") if c.strip()]
BOT_USERNAME = os.getenv("BOT_USERNAME")
SESSION_NAME = "session"

# Прогрессивный backoff между перезапусками сессии (секунды)
BACKOFF_STEPS = [5, 15, 30, 60, 120]

# Как часто пинговать соединение, чтобы детектить «висящий» прокси
KEEPALIVE_INTERVAL = 60
KEEPALIVE_TIMEOUT = 15

logging.basicConfig(format="%(asctime)s [%(levelname)s] %(message)s", level=logging.INFO)
log = logging.getLogger("userbot")

proxies = load_proxies()


def _make_client(proxy: Optional[ProxyInfo]) -> TelegramClient:
    """Создаёт TelegramClient с управляемыми параметрами reconnect.

    auto_reconnect=False — критично: иначе Telethon будет сам бесконечно
    пытаться подключиться к мёртвому прокси, и наш внешний цикл переподбора
    никогда не сработает.
    """
    kwargs = {
        "auto_reconnect": False,
        "connection_retries": 1,
        "retry_delay": 2,
        "request_retries": 2,
        "timeout": 10,
    }
    kwargs.update(make_client_kwargs(proxy))
    return TelegramClient(SESSION_NAME, API_ID, API_HASH, **kwargs)


async def keep_alive(cli: TelegramClient):
    """Фоновая проверка соединения: раз в минуту делает дешёвый запрос.
    Если запрос упал — рвём соединение, и run_until_disconnected вернётся,
    что запустит переподбор прокси."""
    while True:
        await asyncio.sleep(KEEPALIVE_INTERVAL)
        try:
            await asyncio.wait_for(cli.get_me(), timeout=KEEPALIVE_TIMEOUT)
        except asyncio.CancelledError:
            return
        except Exception as e:
            log.warning(f"Keep-alive упал ({type(e).__name__}: {e}) — рву соединение")
            try:
                await cli.disconnect()
            except Exception:
                pass
            return


def _register_handlers(cli: TelegramClient):
    @cli.on(events.NewMessage(chats=CHANNELS))
    async def handler(event):
        chat = event.chat.title if event.chat else "?"
        try:
            await event.message.forward_to(BOT_USERNAME)
            log.info(f"Переслано из '{chat}' → @{BOT_USERNAME}")
        except FloodWaitError as e:
            log.warning(f"FloodWait {e.seconds}s, жду")
            await asyncio.sleep(e.seconds + 1)
            try:
                await event.message.forward_to(BOT_USERNAME)
            except Exception as e2:
                log.error(f"Повторная ошибка: {e2}")
        except Exception as e:
            log.error(f"Ошибка пересылки из '{chat}': {e}")


async def run_session(stop_event: asyncio.Event) -> bool:
    """Один цикл работы: подобрать прокси, подключиться, слушать.
    Возвращает True, если сессия прошла без падений (что в норме не бывает —
    обычно завершается через keep-alive или disconnect).

    stop_event — выставляется обработчиком SIGTERM/SIGINT; при срабатывании
    дисконнектим клиента, и run_until_disconnected возвращается."""
    proxy = await find_working_proxy(API_ID, API_HASH, SESSION_NAME, proxies)
    cli = _make_client(proxy)

    try:
        await cli.start()
    except Exception as e:
        log.error(f"client.start() упал на {mask(proxy)}: {e}")
        return False

    me = await cli.get_me()
    log.info(f"Запущен как {me.username or me.first_name} через {mask(proxy)}")
    log.info(f"Слушаю каналов: {len(CHANNELS)} → @{BOT_USERNAME}")

    # Прогрев бота-приёмника
    try:
        await cli.get_input_entity(BOT_USERNAME)
        log.info(f"Бот @{BOT_USERNAME} разрешён")
    except Exception as e:
        log.error(f"Не могу разрешить @{BOT_USERNAME}: {e}")
        log.error("Откройте чат с ботом из этого аккаунта и нажмите Start")
        await cli.disconnect()
        raise SystemExit(1)

    _register_handlers(cli)

    # Watchdog: при выставлении stop_event разрываем соединение → run_until_disconnected вернётся.
    async def stop_watcher():
        await stop_event.wait()
        log.info("Получен сигнал, отключаю клиента")
        try:
            await cli.disconnect()
        except Exception:
            pass

    ka_task = asyncio.create_task(keep_alive(cli))
    sw_task = asyncio.create_task(stop_watcher())
    try:
        await cli.run_until_disconnected()
    except Exception as e:
        log.error(f"run_until_disconnected: {type(e).__name__}: {e}")
    finally:
        for t in (ka_task, sw_task):
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        try:
            await cli.disconnect()
        except Exception:
            pass

    return True


def _next_backoff(attempt: int) -> int:
    """Прогрессивный backoff: 5, 15, 30, 60, 120, 120, 120..."""
    if attempt < len(BACKOFF_STEPS):
        return BACKOFF_STEPS[attempt]
    return BACKOFF_STEPS[-1]


async def main():
    if not API_ID or not API_HASH:
        raise SystemExit("API_ID или API_HASH не заданы в .env")
    if not BOT_USERNAME:
        raise SystemExit("BOT_USERNAME не задан в .env")
    if not CHANNELS:
        raise SystemExit("CHANNELS не задан в .env")

    log.info(f"Прокси в конфиге: {len(proxies)}")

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

    attempt = 0
    while not stop_event.is_set():
        try:
            success = await run_session(stop_event)
        except SystemExit:
            raise
        except Exception as e:
            log.exception(f"Сессия упала с исключением: {e}")
            success = False

        if stop_event.is_set():
            break

        # Если сессия отработала и упала по keep-alive/disconnect — пробуем
        # быстро (сбрасываем счётчик попыток). Если start() сразу упал —
        # значит что-то совсем не так, увеличиваем backoff.
        if success:
            attempt = 0
            delay = BACKOFF_STEPS[0]
        else:
            delay = _next_backoff(attempt)
            attempt += 1

        log.warning(f"Сессия завершена. Жду {delay}с и пробую снова "
                    f"(включая повторный выбор прокси)")
        # Прерываемое ожидание: при сигнале выходим из цикла сразу.
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
            break
        except asyncio.TimeoutError:
            pass

    log.info("Userbot остановлен.")


if __name__ == "__main__":
    asyncio.run(main())
