"""Универсальный парсер и пробинг прокси для Telethon.

Поддерживаемые форматы в PROXY_LIST (через запятую/точку с запятой/перенос строки):
  mtproto://host:port:secret
  http://host:port
  http://login:password@host:port
  socks5://host:port
  socks5://login:password@host:port
  socks4://...

Также для обратной совместимости понимаются:
  - голый "host:port:secret" (без схемы) — считается mtproto
  - переменные PROXY_SERVER + PROXY_PORT + PROXY_SECRET (одиночный mtproto)
"""

import os
import logging
from typing import Optional
from urllib.parse import urlparse

from telethon import TelegramClient, connection

log = logging.getLogger("userbot.proxy")

CONNECT_TIMEOUT = 10  # секунд

# Внутренний формат: dict с полями
#   type:    "mtproto" | "http" | "socks5" | "socks4"
#   host:    str
#   port:    int
#   secret:  str | None      (только для mtproto)
#   user:    str | None      (для http/socks с auth)
#   pass:    str | None
ProxyInfo = dict


def _parse_one(raw: str) -> Optional[ProxyInfo]:
    raw = raw.strip()
    if not raw:
        return None

    # 1) Без схемы: считаем, что это старый mtproto-формат host:port:secret
    if "://" not in raw:
        parts = raw.split(":")
        if len(parts) != 3:
            log.warning(f"Пропускаю некорректный прокси (ожидаю host:port:secret или scheme://...): {raw!r}")
            return None
        host, port_s, secret = parts
        try:
            return {"type": "mtproto", "host": host.strip(), "port": int(port_s),
                    "secret": secret.strip(), "user": None, "pass": None}
        except ValueError:
            log.warning(f"Пропускаю некорректный прокси (порт не число): {raw!r}")
            return None

    # 2) С URI-схемой
    # mtproto:// разбираем вручную, чтобы не натыкаться на urlparse-проблемы
    # с двоеточием в "porte:secret"
    if raw.lower().startswith("mtproto://"):
        body = raw[len("mtproto://"):]
        parts = body.split(":")
        if len(parts) != 3:
            log.warning(f"mtproto-прокси: ожидаю host:port:secret, получил {raw!r}")
            return None
        h, p_s, secret = parts
        try:
            return {"type": "mtproto", "host": h.strip(), "port": int(p_s),
                    "secret": secret.strip(), "user": None, "pass": None}
        except ValueError:
            log.warning(f"mtproto-прокси: порт не число в {raw!r}")
            return None

    try:
        u = urlparse(raw)
    except Exception as e:
        log.warning(f"Пропускаю прокси, не разобрался ({e}): {raw!r}")
        return None

    scheme = (u.scheme or "").lower()
    try:
        host = u.hostname
        port = u.port
    except ValueError as e:
        log.warning(f"Прокси: некорректный port в {raw!r} ({e})")
        return None

    if scheme in ("http", "https", "socks4", "socks5", "socks5h"):
        if not host or not port:
            log.warning(f"{scheme}-прокси: нет host или port в {raw!r}")
            return None
        type_ = "http" if scheme in ("http", "https") else (
            "socks4" if scheme == "socks4" else "socks5"
        )
        return {"type": type_, "host": host, "port": port,
                "user": u.username, "pass": u.password, "secret": None}

    log.warning(f"Неизвестная схема {scheme!r} в прокси {raw!r}")
    return None


def load_proxies() -> list[ProxyInfo]:
    """Читает прокси из переменных окружения. Поддерживает PROXY_LIST
    и legacy-переменные PROXY_SERVER/PROXY_PORT/PROXY_SECRET."""
    items: list[ProxyInfo] = []

    raw = os.getenv("PROXY_LIST", "").strip()
    if raw:
        for chunk in raw.replace(";", ",").replace("\n", ",").split(","):
            parsed = _parse_one(chunk)
            if parsed:
                items.append(parsed)
        return items

    # Fallback: legacy переменные одиночного MTProto
    host = os.getenv("PROXY_SERVER", "").strip()
    port = os.getenv("PROXY_PORT", "").strip()
    secret = os.getenv("PROXY_SECRET", "").strip()
    if host and port and secret:
        try:
            items.append({"type": "mtproto", "host": host, "port": int(port),
                          "secret": secret, "user": None, "pass": None})
        except ValueError:
            log.error(f"PROXY_PORT не число: {port!r}")
    return items


def mask(proxy: Optional[ProxyInfo]) -> str:
    """Безопасное представление прокси для логов (без пароля/секрета)."""
    if proxy is None:
        return "(direct)"
    t = proxy["type"]
    host, port = proxy["host"], proxy["port"]
    if t == "mtproto":
        s = proxy.get("secret") or ""
        short = s[:6] + "…" if len(s) > 6 else s
        return f"mtproto://{host}:{port} ({short})"
    auth = ""
    if proxy.get("user"):
        auth = f"{proxy['user']}:***@"
    return f"{t}://{auth}{host}:{port}"


def _telethon_kwargs(proxy: Optional[ProxyInfo]) -> dict:
    """Собирает kwargs для TelegramClient под конкретный тип прокси."""
    if proxy is None:
        return {}

    t = proxy["type"]
    if t == "mtproto":
        return {
            "connection": connection.ConnectionTcpMTProxyRandomizedIntermediate,
            "proxy": (proxy["host"], proxy["port"], proxy["secret"]),
        }

    # http/socks4/socks5 — формат словаря для python-socks
    proxy_kwargs = {
        "proxy_type": t,
        "addr": proxy["host"],
        "port": proxy["port"],
        "rdns": True,
    }
    if proxy.get("user"):
        proxy_kwargs["username"] = proxy["user"]
    if proxy.get("pass"):
        proxy_kwargs["password"] = proxy["pass"]
    return {"proxy": proxy_kwargs}


def make_client_kwargs(proxy: Optional[ProxyInfo]) -> dict:
    """Возвращает kwargs для TelegramClient(...) с заданным прокси.
    Используется и при пробинге, и в основном коде userbot'а."""
    return _telethon_kwargs(proxy)


async def find_working_proxy(
    api_id: int,
    api_hash: str,
    session_name: str,
    proxies: list[ProxyInfo],
) -> Optional[ProxyInfo]:
    """Перебирает прокси и возвращает первый рабочий.
    None — если прямое подключение работает или ни один не подошёл."""
    log.info("Проверяю доступ к Telegram...")

    # 1) Прямое подключение
    try:
        client = TelegramClient(
            session_name, api_id, api_hash,
            timeout=CONNECT_TIMEOUT,
            auto_reconnect=False,
            connection_retries=1,
        )
        await client.connect()
        ok = client.is_connected()
        await client.disconnect()
        if ok:
            log.info("  ✓ (direct)")
            log.info("Прямое подключение работает — прокси не нужен")
            return None
    except Exception as e:
        log.info(f"  ✗ (direct) → {type(e).__name__}: {e}")

    if not proxies:
        log.error("Прямое подключение не работает, а список прокси пуст")
        return None

    log.info(f"Перебираю {len(proxies)} прокси:")
    for proxy in proxies:
        try:
            client = TelegramClient(
                session_name, api_id, api_hash,
                timeout=CONNECT_TIMEOUT,
                auto_reconnect=False,
                connection_retries=1,
                **make_client_kwargs(proxy),
            )
            await client.connect()
            ok = client.is_connected()
            await client.disconnect()
            if ok:
                log.info(f"  ✓ {mask(proxy)}")
                log.info(f"Выбран прокси: {mask(proxy)}")
                return proxy
            else:
                log.info(f"  ✗ {mask(proxy)} — connect не дал is_connected=True")
        except Exception as e:
            log.info(f"  ✗ {mask(proxy)} → {type(e).__name__}: {e}")

    log.error("Ни один прокси не работает")
    return None
