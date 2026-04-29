import yaml
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock


@dataclass
class Rule:
    id: str
    name: str
    words: list[str]                                    # подстрочный поиск
    exact_words: list[str] = field(default_factory=list)  # whole-word поиск

    @property
    def total_word_count(self) -> int:
        return len(self.words) + len(self.exact_words)


@dataclass
class Texts:
    """Тексты, видимые пользователю. Читаются из секции `texts:` в config.yaml.
    Пустая строка = использовать минимальный fallback в коде."""
    greeting: str = ""   # поддерживает {name} для подстановки имени пользователя
    about: str = ""      # секция «О боте» в /help


@dataclass
class Config:
    admin_id: int
    rules: dict[str, Rule]
    texts: Texts = field(default_factory=Texts)
    _path: str = "config.yaml"
    _lock: Lock = field(default_factory=Lock, repr=False, compare=False)

    def save(self):
        """Сохраняет текущее состояние обратно в YAML.
        Точные слова сериализуются с префиксом `=`. Комментарии и форматирование
        исходного файла теряются."""
        with self._lock:
            data = {
                "admin": self.admin_id,
                "texts": {
                    "greeting": self.texts.greeting,
                    "about": self.texts.about,
                },
                "rules": {
                    rid: {
                        "name": r.name,
                        "words": list(r.words) + [f"={w}" for w in r.exact_words],
                    }
                    for rid, r in self.rules.items()
                },
            }
            tmp = Path(self._path).with_suffix(".tmp")
            tmp.write_text(
                yaml.safe_dump(data, allow_unicode=True, sort_keys=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(self._path)


def load_config(path: str = "config.yaml") -> Config:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}

    rules: dict[str, Rule] = {}
    for rule_id, body in (data.get("rules") or {}).items():
        if isinstance(body, list):
            raw_words = body
            name = rule_id
        elif isinstance(body, dict):
            raw_words = body.get("words") or []
            name = body.get("name") or rule_id
        else:
            raise ValueError(f"Правило {rule_id}: ожидается dict или list")

        substring_words: list[str] = []
        exact_words: list[str] = []
        for raw in raw_words:
            w = str(raw).casefold().strip()
            if w.startswith("="):
                stripped = w[1:].strip()
                if stripped:
                    exact_words.append(stripped)
            elif w:
                substring_words.append(w)

        rules[rule_id] = Rule(
            id=rule_id,
            name=name,
            words=substring_words,
            exact_words=exact_words,
        )

    texts_raw = data.get("texts") or {}
    texts = Texts(
        greeting=str(texts_raw.get("greeting") or ""),
        about=str(texts_raw.get("about") or ""),
    )

    admin_id = int(data.get("admin") or 0)
    return Config(admin_id=admin_id, rules=rules, texts=texts, _path=path)


# Для обратной совместимости со старым кодом, который ожидает dict[str, Rule]
def load_rules(path: str = "config.yaml") -> dict[str, Rule]:
    return load_config(path).rules
