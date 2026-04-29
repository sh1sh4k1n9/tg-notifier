import json
import logging
import time
from pathlib import Path
from threading import Lock

log = logging.getLogger("bot.storage")


class Storage:
    """JSON-хранилище подписчиков.

    Структура:
      {
        "<chat_id>": {
          "name": "...",
          "keys": ["sub_id", ...],
          "heartbeat_hours": 24,        # опционально
          "last_heartbeat_ts": 1700.5,  # опционально, epoch seconds
          "blocked": true               # опционально, пользователь заблокировал бота
        }
      }
    """

    def __init__(self, path: str = "subscribers.json"):
        self.path = Path(path)
        self._lock = Lock()
        self._data: dict[str, dict] = {}
        self._load()

    def _load(self):
        if not self.path.exists():
            self._data = {}
            return
        try:
            self._data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as e:
            backup = self.path.with_name(f"{self.path.name}.broken-{int(time.time())}")
            try:
                self.path.rename(backup)
                log.error(f"Не удалось прочитать {self.path}: {e}; перенёс в {backup}")
            except Exception as e2:
                log.error(f"Не удалось прочитать {self.path}: {e}; и не смог сделать бэкап: {e2}")
            self._data = {}

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def get(self, chat_id: int) -> dict | None:
        with self._lock:
            return self._data.get(str(chat_id))

    def ensure_user(self, chat_id: int, name: str):
        with self._lock:
            key = str(chat_id)
            if key not in self._data:
                self._data[key] = {"name": name, "keys": []}
                self._save()
            elif self._data[key].get("name") != name:
                self._data[key]["name"] = name
                self._save()

    def subscribe(self, chat_id: int, key: str) -> bool:
        with self._lock:
            user = self._data.get(str(chat_id))
            if user is None:
                return False
            if key in user["keys"]:
                return False
            user["keys"].append(key)
            self._save()
            return True

    def unsubscribe(self, chat_id: int, key: str) -> bool:
        with self._lock:
            user = self._data.get(str(chat_id))
            if user is None or key not in user["keys"]:
                return False
            user["keys"].remove(key)
            self._save()
            return True

    def remove_key_from_all(self, key: str) -> int:
        """Удаляет указанный ключ из подписок всех пользователей.
        Возвращает количество затронутых юзеров."""
        with self._lock:
            count = 0
            for user in self._data.values():
                if key in user.get("keys", []):
                    user["keys"].remove(key)
                    count += 1
            if count:
                self._save()
            return count

    def keys_of(self, chat_id: int) -> list[str]:
        with self._lock:
            user = self._data.get(str(chat_id))
            return list(user["keys"]) if user else []

    def recipients_for(self, matched_keys: set[str]) -> list[int]:
        """Возвращает chat_id пользователей, у кого есть пересечение с matched_keys.
        Заблокировавшие бота пропускаются."""
        with self._lock:
            result = []
            for chat_id_str, user in self._data.items():
                if user.get("blocked"):
                    continue
                if set(user.get("keys", [])) & matched_keys:
                    result.append(int(chat_id_str))
            return result

    def all_users(self) -> list[tuple[int, dict]]:
        with self._lock:
            return [(int(k), v) for k, v in self._data.items()]

    def all_active_recipients(self) -> list[int]:
        """chat_id всех пользователей, не заблокировавших бота.
        Используется для broadcast-рассылок."""
        with self._lock:
            return [int(k) for k, user in self._data.items() if not user.get("blocked")]

    # ---------- blocked ----------

    def mark_blocked(self, chat_id: int, blocked: bool):
        """Помечает / снимает пометку «заблокировал бота».
        Заблокированные пропускаются в recipients_for и all_with_heartbeat."""
        with self._lock:
            user = self._data.get(str(chat_id))
            if user is None:
                return
            if blocked:
                if not user.get("blocked"):
                    user["blocked"] = True
                    self._save()
            else:
                if user.pop("blocked", None) is not None:
                    self._save()

    def is_blocked(self, chat_id: int) -> bool:
        with self._lock:
            user = self._data.get(str(chat_id))
            return bool(user and user.get("blocked"))

    # ---------- heartbeat ----------

    def set_heartbeat(self, chat_id: int, hours: int | None):
        """hours = None или 0 — выключить."""
        with self._lock:
            user = self._data.get(str(chat_id))
            if user is None:
                return
            if hours is None or hours == 0:
                user.pop("heartbeat_hours", None)
                user.pop("last_heartbeat_ts", None)
            else:
                user["heartbeat_hours"] = int(hours)
            self._save()

    def get_heartbeat(self, chat_id: int) -> int | None:
        with self._lock:
            user = self._data.get(str(chat_id))
            if not user:
                return None
            return user.get("heartbeat_hours")

    def all_with_heartbeat(self) -> list[tuple[int, int]]:
        """Возвращает [(chat_id, hours), ...] для всех, у кого включён heartbeat
        и кто не заблокировал бота."""
        with self._lock:
            out = []
            for chat_id_str, user in self._data.items():
                if user.get("blocked"):
                    continue
                h = user.get("heartbeat_hours")
                if h:
                    out.append((int(chat_id_str), int(h)))
            return out

    def get_last_heartbeat(self, chat_id: int) -> float | None:
        """Время последней успешной отправки heartbeat (epoch seconds), или None."""
        with self._lock:
            user = self._data.get(str(chat_id))
            if not user:
                return None
            v = user.get("last_heartbeat_ts")
            return float(v) if v else None

    def set_last_heartbeat(self, chat_id: int, ts: float):
        with self._lock:
            user = self._data.get(str(chat_id))
            if user is None:
                return
            user["last_heartbeat_ts"] = float(ts)
            self._save()
