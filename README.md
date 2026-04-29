# Telegram Notifier (userbot + bot)

Двухкомпонентная система оповещений из Telegram-каналов:

- **userbot** (`userbot/`) — личный аккаунт через Telethon. Слушает каналы и
  пересылает все новые посты боту-приёмнику. Без фильтрации.
- **bot** (`bot/`) — обычный Telegram-бот через aiogram. Принимает форварды
  от userbot, фильтрует по словам, рассылает релевантным подписчикам.

## Возможности

**userbot:**
- Поддержка нескольких прокси (mtproto / http / socks4 / socks5) с автоматическим
  выбором рабочего и failover при сбоях.
- Keep-alive: при «висящем» соединении принудительно переподключается.

**bot:**
- Подписки через inline-меню с галочками. Тык по подписке — мгновенно
  включает/выключает, без команд.
- «Все подписки» — список доступных категорий и слов-фильтров.
- Reply-клавиатура внизу экрана с тремя основными кнопками.
- Самоудаляющиеся служебные сообщения, чтобы не засорять чат.
- Heartbeat: каждый пользователь может включить себе пинг с настраиваемым
  интервалом (1ч / 4ч / 12ч / 24ч).
- Несколько HTTP-прокси с failover и keep-alive.
- Админ-панель (`/admin`) для одного указанного user_id:
  - редактирование подписок (создание, переименование, удаление, добавление и
    удаление слов) с hot-reload — без рестарта;
  - просмотр всех пользователей и их настроек;
  - изменения сохраняются обратно в `config.yaml`.

## Структура

```
notifier/
├── userbot/
│   ├── main.py
│   ├── proxy.py
│   ├── .env.example
│   └── requirements.txt
├── bot/
│   ├── main.py
│   ├── admin.py
│   ├── config.py        ← парсинг и сохранение config.yaml
│   ├── config.yaml      ← admin_id + правила (подписки)
│   ├── matcher.py
│   ├── proxy.py
│   ├── storage.py       ← JSON-хранилище подписчиков
│   ├── .env.example
│   └── requirements.txt
├── systemd/
│   ├── tgbot-userbot.service
│   └── tgbot-bot.service
├── README.md
└── .gitignore
```

## Установка

### 1. Создать бота и узнать USERBOT_ID

В Telegram: [@BotFather](https://t.me/BotFather) → `/newbot` → задать имя и
username, получить токен. Username бота (без `@`) понадобится в `userbot/.env`.

USERBOT_ID — числовой id вашего личного аккаунта (с которого работает userbot).
Узнать через [@userinfobot](https://t.me/userinfobot).

### 2. Бот

```bash
cd bot
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
nano .env          # BOT_TOKEN, USERBOT_ID, HTTP_PROXY_URLS
nano config.yaml   # admin: <ваш user_id>, правила подписок
python main.py     # тестовый запуск
```

Открыть бота в Telegram, нажать Start, проверить кнопки и `/admin`.

### 3. Userbot

```bash
cd ../userbot
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
nano .env          # API_ID, API_HASH, CHANNELS, BOT_USERNAME, PROXY_LIST
```

**Важно:** перед запуском откройте в Telegram своего бота **с того аккаунта,
под которым работает userbot**, и нажмите Start. Без этого пересылка не
сработает.

Первый интерактивный запуск (попросит код подтверждения):

```bash
python main.py
```

### 4. systemd

```bash
sudo cp systemd/tgbot-userbot.service /etc/systemd/system/
sudo cp systemd/tgbot-bot.service /etc/systemd/system/
# поправить пути в обоих файлах под свою структуру
sudo systemctl daemon-reload
sudo systemctl enable --now tgbot-bot tgbot-userbot
sudo journalctl -u tgbot-bot -u tgbot-userbot -f
```

## Прокси

### bot (HTTP/HTTPS)
В `bot/.env` — `HTTP_PROXY_URLS` через запятую:
```
HTTP_PROXY_URLS=http://login:pass@host1:port,http://host2:port
```

### userbot (универсальный список)
В `userbot/.env` — `PROXY_LIST`, поддерживаются разные схемы:
```
PROXY_LIST=mtproto://host:port:secret,http://login:pass@host:port,socks5://host:port
```

При старте каждый компонент проверяет прокси по очереди и выбирает первый,
через который виден `api.telegram.org` (для бота) или MTProto-серверы (для userbot).

## Работа подписчика

Команды и кнопки:
- **/start** — регистрация и приветствие
- **📋 Мои подписки** — меню с галочками для управления
- **📚 Все подписки** — список категорий с их словами-фильтрами
- **❓ Помощь** — информация о боте

Подписчик видит сообщения из каналов только по выбранным категориям.

## Работа админа

Дополнительно к командам подписчика:
- **/admin** — открывает inline-панель администратора:
  - **📋 Все подписки** — выбрать подписку → переименовать / добавить слово /
    удалить слово / удалить подписку
  - **➕ Добавить подписку** — пошаговая FSM (id → название → слова через запятую)
  - **👥 Пользователи** — список всех с подписками и настройкой heartbeat
  - **🔔 Heartbeat** — выбор интервала пинга

Все правки применяются мгновенно (hot-reload) и сохраняются в `config.yaml`
**(комментарии и порядок ключей при этом теряются)**.

## Heartbeat

Любой пользователь через `/admin → 🔔 Heartbeat` может включить пинг.
Бот будет каждые N часов писать ему: «Бот живёт + статистика». Если пинг
не пришёл — что-то сломалось.

Состояние времени отправки хранится в памяти процесса и сбрасывается при
рестарте — это нормально.

## Управление конфигом

| Что меняли | Что перезапустить |
|---|---|
| `bot/config.yaml` руками | `tgbot-bot` |
| `bot/config.yaml` через /admin | ничего (hot-reload) |
| `bot/.env` | `tgbot-bot` |
| `userbot/.env` | `tgbot-userbot` |
| Любой `*.py` | соответствующий сервис |
| `subscribers.json` | ничего (читается на лету) |

## Безопасность и бэкапы

Не коммитить и периодически копировать на локальную машину:
- `userbot/session.session` — авторизация Telegram-аккаунта
- `bot/subscribers.json` — пользовательские подписки

Ротация логов journald, если диск начнёт заполняться:
```bash
sudo journalctl --vacuum-time=30d
```
