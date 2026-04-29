from pathlib import Path

import pytest
import yaml

from config import Rule, load_config


def write_yaml(path: Path, data: dict) -> Path:
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def test_empty_config(tmp_path):
    p = write_yaml(tmp_path / "c.yaml", {})
    cfg = load_config(str(p))
    assert cfg.admin_id == 0
    assert cfg.rules == {}
    assert cfg.texts.greeting == ""
    assert cfg.texts.about == ""


def test_admin_only(tmp_path):
    p = write_yaml(tmp_path / "c.yaml", {"admin": 12345})
    cfg = load_config(str(p))
    assert cfg.admin_id == 12345
    assert cfg.rules == {}


def test_rules_dict_format(tmp_path):
    p = write_yaml(tmp_path / "c.yaml", {
        "admin": 1,
        "rules": {"r1": {"name": "Foo", "words": ["Bar", "BAZ"]}},
    })
    cfg = load_config(str(p))
    r = cfg.rules["r1"]
    assert r.id == "r1"
    assert r.name == "Foo"
    # words нормализуются к casefold
    assert r.words == ["bar", "baz"]


def test_rules_list_legacy_format(tmp_path):
    """Старый формат: rule_id → list[str], без обёртки name/words."""
    p = write_yaml(tmp_path / "c.yaml", {
        "admin": 1,
        "rules": {"r1": ["one", "TWO"]},
    })
    cfg = load_config(str(p))
    r = cfg.rules["r1"]
    assert r.name == "r1"  # name = id, если не задано
    assert r.words == ["one", "two"]


def test_invalid_rule_body_raises(tmp_path):
    p = write_yaml(tmp_path / "c.yaml", {
        "admin": 1,
        "rules": {"r1": "string-not-list-not-dict"},
    })
    with pytest.raises(ValueError):
        load_config(str(p))


def test_texts_loaded(tmp_path):
    p = write_yaml(tmp_path / "c.yaml", {
        "admin": 1,
        "texts": {"greeting": "Hi {name}!", "about": "Some about"},
    })
    cfg = load_config(str(p))
    assert cfg.texts.greeting == "Hi {name}!"
    assert cfg.texts.about == "Some about"


def test_texts_partial_keeps_defaults(tmp_path):
    p = write_yaml(tmp_path / "c.yaml", {"admin": 1, "texts": {"greeting": "Hi"}})
    cfg = load_config(str(p))
    assert cfg.texts.greeting == "Hi"
    assert cfg.texts.about == ""


def test_save_roundtrip(tmp_path):
    p = tmp_path / "c.yaml"
    write_yaml(p, {
        "admin": 7,
        "texts": {"greeting": "Hello {name}", "about": "..."},
        "rules": {"r1": {"name": "Foo", "words": ["bar"]}},
    })
    cfg = load_config(str(p))
    cfg.save()
    cfg2 = load_config(str(p))
    assert cfg2.admin_id == 7
    assert cfg2.texts.greeting == "Hello {name}"
    assert cfg2.texts.about == "..."
    assert cfg2.rules["r1"].words == ["bar"]


def test_save_preserves_texts_when_rules_change(tmp_path):
    """Регрессия: правки rules через /admin не должны стирать секцию texts."""
    p = tmp_path / "c.yaml"
    write_yaml(p, {
        "admin": 1,
        "texts": {"greeting": "G", "about": "A"},
        "rules": {"r1": {"name": "Foo", "words": ["x"]}},
    })
    cfg = load_config(str(p))
    cfg.rules["r2"] = Rule(id="r2", name="Bar", words=["y"])
    cfg.save()

    cfg2 = load_config(str(p))
    assert cfg2.texts.greeting == "G"
    assert cfg2.texts.about == "A"
    assert set(cfg2.rules.keys()) == {"r1", "r2"}


def test_loads_exact_words_with_equals_prefix(tmp_path):
    """Слова с префиксом `=` загружаются в exact_words без префикса."""
    p = write_yaml(tmp_path / "c.yaml", {
        "admin": 1,
        "rules": {"r1": {"name": "X", "words": ["удалёнк", "=python", "=МЧС", "django"]}},
    })
    cfg = load_config(str(p))
    r = cfg.rules["r1"]
    assert r.words == ["удалёнк", "django"]
    assert r.exact_words == ["python", "мчс"]  # casefold


def test_save_serializes_exact_words_with_equals(tmp_path):
    """save() пишет точные слова обратно с префиксом `=`."""
    p = tmp_path / "c.yaml"
    write_yaml(p, {
        "admin": 1,
        "rules": {"r1": {"name": "X", "words": ["a", "=b"]}},
    })
    cfg = load_config(str(p))
    cfg.save()
    cfg2 = load_config(str(p))
    assert cfg2.rules["r1"].words == ["a"]
    assert cfg2.rules["r1"].exact_words == ["b"]


def test_total_word_count_property():
    from config import Rule
    r = Rule(id="r", name="r", words=["a", "b"], exact_words=["c"])
    assert r.total_word_count == 3


def test_empty_equals_skipped(tmp_path):
    """`=` без слова — игнорируется, не падает."""
    p = write_yaml(tmp_path / "c.yaml", {
        "admin": 1,
        "rules": {"r1": {"name": "X", "words": ["python", "=", "=  "]}},
    })
    cfg = load_config(str(p))
    assert cfg.rules["r1"].words == ["python"]
    assert cfg.rules["r1"].exact_words == []


def test_save_atomic_writes_via_tmp_file(tmp_path):
    """save() должен использовать tmp + replace, чтобы не оставить
    битый файл при сбое посередине. Косвенно проверяем, что .tmp не
    остаётся после успеха."""
    p = tmp_path / "c.yaml"
    write_yaml(p, {"admin": 1, "rules": {"r1": {"name": "F", "words": ["x"]}}})
    cfg = load_config(str(p))
    cfg.save()
    assert p.exists()
    assert not (tmp_path / "c.tmp").exists()
