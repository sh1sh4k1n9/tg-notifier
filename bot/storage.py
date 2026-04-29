import json
import logging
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
          "heartbeat_hours": 24    # опционально
        }
      }
    """

    def __init__(self, path: str = "subscribers.json"):
        self.path = Path(path)
        self._lock = Lock()
        self._data: dict[str, dict] = {}
        self._load()

    def _load(self):
        if self.path.exists():
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception as e:
                log.error(f"Не удалось прочитать {self.path}: {e}")
                self._data = {}
        else:
            self._data = {}

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def get(self, chat_id: int) -> dict | None:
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
        user = self._data.get(str(chat_id))
        return list(user["keys"]) if user else []

    def recipients_for(self, matched_keys: set[str]) -> list[int]:
        result = []
        for chat_id_str, user in self._data.items():
            if set(user.get("keys", [])) & matched_keys:
                result.append(int(chat_id_str))
        return result

    def all_users(self) -> list[tuple[int, dict]]:
        return [(int(k), v) for k, v in self._data.items()]

    # ---------- heartbeat ----------

    def set_heartbeat(self, chat_id: int, hours: int | None):
        """hours = None или 0 — выключить."""
        with self._lock:
            user = self._data.get(str(chat_id))
            if user is None:
                return
            if hours is None or hours == 0:
                user.pop("heartbeat_hours", None)
            else:
                user["heartbeat_hours"] = int(hours)
            self._save()

    def get_heartbeat(self, chat_id: int) -> int | None:
        user = self._data.get(str(chat_id))
        if not user:
            return None
        return user.get("heartbeat_hours")

    def all_with_heartbeat(self) -> list[tuple[int, int]]:
        """Возвращает [(chat_id, hours), ...] для всех, у кого включён heartbeat."""
        out = []
        for chat_id_str, user in self._data.items():
            h = user.get("heartbeat_hours")
            if h:
                out.append((int(chat_id_str), int(h)))
        return out
