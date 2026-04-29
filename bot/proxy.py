import os
import logging
from typing import Optional

import aiohttp

log = logging.getLogger("bot.proxy")

PROBE_URL = "https://api.telegram.org"
PROBE_TIMEOUT = 10  # секунд


def load_proxies() -> list[str]:
    """Читает прокси из переменных окружения.

    Поддерживается два формата:
    1) HTTP_PROXY_URL  — одиночный URL (обратная совместимость)
    2) HTTP_PROXY_URLS — несколько URL через запятую/точку с запятой/перенос строки
    """
    multi = os.getenv("HTTP_PROXY_URLS", "").strip()
    single = os.getenv("HTTP_PROXY_URL", "").strip()

    raw = multi or single
    if not raw:
        return []

    items = []
    for chunk in raw.replace(";", ",").replace("\n", ",").split(","):
        chunk = chunk.strip()
        if chunk:
            items.append(chunk)
    return items


def mask(url: Optional[str]) -> str:
    """Прячет пароль в URL для логов."""
    if not url:
        return "(direct)"
    if "@" not in url:
        return url
    scheme_creds, _, host = url.partition("@")
    if "://" not in scheme_creds:
        return url
    scheme, _, creds = scheme_creds.partition("://")
    if ":" in creds:
        login, _ = creds.split(":", 1)
        return f"{scheme}://{login}:***@{host}"
    return url


async def _probe(proxy_url: Optional[str]) -> bool:
    """True, если через прокси (или напрямую, если None) виден Telegram."""
    try:
        timeout = aiohttp.ClientTimeout(total=PROBE_TIMEOUT)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(PROBE_URL, proxy=proxy_url) as resp:
                # Любой ответ от Telegram — успех (даже 404). Главное,
                # что соединение прошло насквозь.
                log.info(f"  ✓ {mask(proxy_url)} → HTTP {resp.status}")
                return True
    except Exception as e:
        log.info(f"  ✗ {mask(proxy_url)} → {type(e).__name__}: {e}")
        return False


async def find_working_proxy(proxies: list[str]) -> Optional[str]:
    """Возвращает URL первого рабочего прокси из списка.

    Возвращает None, если:
    - прямое подключение и так работает (тогда прокси не нужен)
    - или список пуст
    - или ни один прокси не подошёл (тогда лог ошибки + None)
    """
    log.info("Проверяю доступ к Telegram...")

    # Сначала пробуем напрямую — вдруг прокси и не нужен
    if await _probe(None):
        log.info("Прямое подключение работает — прокси не нужен")
        return None

    if not proxies:
        log.error("Прямое подключение не работает, а список прокси пуст")
        return None

    log.info(f"Перебираю {len(proxies)} прокси:")
    for proxy_url in proxies:
        if await _probe(proxy_url):
            log.info(f"Выбран прокси: {mask(proxy_url)}")
            return proxy_url

    log.error("Ни один прокси не работает с Telegram")
    return None
