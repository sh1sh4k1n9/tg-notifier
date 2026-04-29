import json

import pytest

from storage import Storage


@pytest.fixture
def store(tmp_path):
    return Storage(str(tmp_path / "subs.json"))


# ---------- Базовые операции ----------

def test_ensure_user_creates_record(store):
    store.ensure_user(1, "Alice")
    assert store.get(1) == {"name": "Alice", "keys": []}


def test_ensure_user_updates_name_only(store):
    store.ensure_user(1, "Alice")
    store.subscribe(1, "k1")
    store.ensure_user(1, "Alice2")
    u = store.get(1)
    assert u["name"] == "Alice2"
    assert u["keys"] == ["k1"]  # подписки не сбрасываются


def test_subscribe_unsubscribe(store):
    store.ensure_user(1, "X")
    assert store.subscribe(1, "k1") is True
    assert store.subscribe(1, "k1") is False  # дубликат
    assert store.keys_of(1) == ["k1"]
    assert store.unsubscribe(1, "k1") is True
    assert store.unsubscribe(1, "k1") is False
    assert store.keys_of(1) == []


def test_subscribe_unknown_user_returns_false(store):
    assert store.subscribe(999, "k") is False


def test_keys_of_unknown_user_returns_empty(store):
    assert store.keys_of(999) == []


# ---------- recipients_for ----------

def test_recipients_for_returns_intersection(store):
    store.ensure_user(1, "A"); store.subscribe(1, "k1")
    store.ensure_user(2, "B"); store.subscribe(2, "k2")
    store.ensure_user(3, "C"); store.subscribe(3, "k1"); store.subscribe(3, "k2")

    assert sorted(store.recipients_for({"k1"})) == [1, 3]
    assert sorted(store.recipients_for({"k2"})) == [2, 3]
    assert sorted(store.recipients_for({"k1", "k2"})) == [1, 2, 3]
    assert store.recipients_for({"unknown"}) == []


def test_recipients_for_skips_blocked(store):
    store.ensure_user(1, "A"); store.subscribe(1, "k1")
    store.ensure_user(2, "B"); store.subscribe(2, "k1")
    store.mark_blocked(2, True)
    assert store.recipients_for({"k1"}) == [1]


def test_all_active_recipients_returns_non_blocked(store):
    store.ensure_user(1, "A")
    store.ensure_user(2, "B"); store.mark_blocked(2, True)
    store.ensure_user(3, "C")
    assert sorted(store.all_active_recipients()) == [1, 3]


def test_all_active_recipients_empty(store):
    assert store.all_active_recipients() == []


def test_all_active_recipients_includes_users_without_subscriptions(store):
    """Объявление шлётся всем — не только тем, кто подписан на правила."""
    store.ensure_user(1, "Lurker")  # ни на что не подписан
    assert store.all_active_recipients() == [1]


def test_remove_key_from_all(store):
    for u in (1, 2, 3):
        store.ensure_user(u, str(u))
        store.subscribe(u, "shared")
    store.subscribe(1, "exclusive")

    assert store.remove_key_from_all("shared") == 3
    for u in (1, 2, 3):
        assert "shared" not in store.keys_of(u)
    assert "exclusive" in store.keys_of(1)


# ---------- blocked ----------

def test_blocked_default_false(store):
    store.ensure_user(1, "X")
    assert store.is_blocked(1) is False


def test_mark_blocked_idempotent(store):
    store.ensure_user(1, "X")
    store.mark_blocked(1, True)
    store.mark_blocked(1, True)  # повторный вызов не должен ломать
    assert store.is_blocked(1) is True
    store.mark_blocked(1, False)
    store.mark_blocked(1, False)
    assert store.is_blocked(1) is False


def test_mark_blocked_unknown_user_noop(store):
    store.mark_blocked(999, True)  # юзера нет — не должно крешить
    assert store.is_blocked(999) is False


# ---------- heartbeat ----------

def test_heartbeat_set_get(store):
    store.ensure_user(1, "X")
    assert store.get_heartbeat(1) is None
    store.set_heartbeat(1, 4)
    assert store.get_heartbeat(1) == 4


def test_heartbeat_zero_disables(store):
    store.ensure_user(1, "X")
    store.set_heartbeat(1, 4)
    store.set_heartbeat(1, 0)
    assert store.get_heartbeat(1) is None


def test_heartbeat_disable_clears_last_ts(store):
    store.ensure_user(1, "X")
    store.set_heartbeat(1, 4)
    store.set_last_heartbeat(1, 100.5)
    assert store.get_last_heartbeat(1) == 100.5
    store.set_heartbeat(1, 0)
    assert store.get_last_heartbeat(1) is None


def test_all_with_heartbeat_only_enabled(store):
    store.ensure_user(1, "A"); store.set_heartbeat(1, 4)
    store.ensure_user(2, "B")  # без heartbeat
    store.ensure_user(3, "C"); store.set_heartbeat(3, 24)
    assert sorted(store.all_with_heartbeat()) == [(1, 4), (3, 24)]


def test_all_with_heartbeat_skips_blocked(store):
    store.ensure_user(1, "A"); store.set_heartbeat(1, 4)
    store.ensure_user(2, "B"); store.set_heartbeat(2, 12)
    store.mark_blocked(2, True)
    assert store.all_with_heartbeat() == [(1, 4)]


# ---------- Персистентность ----------

def test_persistence_full_roundtrip(tmp_path):
    p = tmp_path / "subs.json"
    s1 = Storage(str(p))
    s1.ensure_user(1, "Alice")
    s1.subscribe(1, "k1")
    s1.set_heartbeat(1, 24)
    s1.set_last_heartbeat(1, 1700.0)
    s1.mark_blocked(1, True)

    s2 = Storage(str(p))
    assert s2.keys_of(1) == ["k1"]
    assert s2.get_heartbeat(1) == 24
    assert s2.get_last_heartbeat(1) == 1700.0
    assert s2.is_blocked(1) is True


def test_save_produces_valid_json(tmp_path):
    p = tmp_path / "subs.json"
    s = Storage(str(p))
    s.ensure_user(1, "X")
    s.subscribe(1, "k1")

    data = json.loads(p.read_text(encoding="utf-8"))
    assert "1" in data
    assert data["1"]["keys"] == ["k1"]


def test_save_atomic_no_tmp_leftover(tmp_path):
    p = tmp_path / "subs.json"
    s = Storage(str(p))
    s.ensure_user(1, "X")
    # tmp-файл должен исчезнуть после atomic replace
    assert not (tmp_path / "subs.tmp").exists()


def test_broken_json_creates_backup_and_resets(tmp_path):
    p = tmp_path / "subs.json"
    p.write_text("{ this is not valid json", encoding="utf-8")
    s = Storage(str(p))

    # Битый файл переименован, оригинальный путь свободен (до первой записи).
    backups = list(tmp_path.glob("subs.json.broken-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{ this is not valid json"

    # In-memory состояние пустое
    assert s.get(1) is None
    assert s.recipients_for({"k1"}) == []


def test_missing_file_starts_empty(tmp_path):
    p = tmp_path / "no-such-file.json"
    s = Storage(str(p))
    assert s.get(1) is None
    assert not p.exists()  # пустой файл не должен быть создан до первой записи
