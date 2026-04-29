import yaml
from dataclasses import dataclass, field, asdict
from pathlib import Path
from threading import Lock


@dataclass
class Rule:
    id: str
    name: str
    words: list[str]


@dataclass
class Config:
    admin_id: int
    rules: dict[str, Rule]
    _path: str = "config.yaml"
    _lock: Lock = field(default_factory=Lock, repr=False, compare=False)

    def save(self):
        """Сохраняет текущее состояние обратно в YAML.
        Комментарии и форматирование исходного файла теряются."""
        with self._lock:
            data = {
                "admin": self.admin_id,
                "rules": {
                    rid: {"name": r.name, "words": list(r.words)}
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
            words = body
            name = rule_id
        elif isinstance(body, dict):
            words = body.get("words") or []
            name = body.get("name") or rule_id
        else:
            raise ValueError(f"Правило {rule_id}: ожидается dict или list")
        rules[rule_id] = Rule(
            id=rule_id,
            name=name,
            words=[w.casefold().strip() for w in words],
        )

    admin_id = int(data.get("admin") or 0)
    return Config(admin_id=admin_id, rules=rules, _path=path)


# Для обратной совместимости со старым кодом, который ожидает dict[str, Rule]
def load_rules(path: str = "config.yaml") -> dict[str, Rule]:
    return load_config(path).rules
