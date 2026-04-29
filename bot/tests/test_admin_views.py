"""Тесты UI-helpers админ-панели: список подписок, список пользователей, детальный экран."""
from config import Rule
from admin import (
    ADMIN_PAGE_SIZE,
    ADMIN_USERS_PAGE_SIZE,
    _parse_words_input,
    subs_list_view,
    user_detail_view,
    users_list_view,
    words_delete_kb,
)


def make_users(n: int) -> list[tuple[int, dict]]:
    return [
        (1000 + i, {"name": f"User{i}", "keys": []})
        for i in range(n)
    ]


def make_rules(n: int) -> dict[str, Rule]:
    """Имена с zero-padding — алфавитный порядок == числовой.
    Без этого "Правило 10" окажется между "Правило 1" и "Правило 2"."""
    return {
        f"r{i}": Rule(id=f"r{i}", name=f"Правило {i:02d}", words=["a", "b"])
        for i in range(n)
    }


# ---------- subs_list_view (admin paginated) ----------

def test_subs_empty_returns_main_kb():
    text, kb = subs_list_view({})
    assert "пока нет" in text.lower()
    btn_texts = [b.text for row in kb.inline_keyboard for b in row]
    assert any("Все подписки" in t for t in btn_texts)  # это главное меню админа


def test_subs_one_page_no_pagination_row():
    rules = make_rules(5)
    _, kb = subs_list_view(rules, page=0)
    # 5 кнопок имён + 1 «« Назад», без nav
    assert len(kb.inline_keyboard) == 6
    back = kb.inline_keyboard[-1][0]
    assert back.callback_data == "adm:back"


def test_subs_button_includes_word_count_and_sorted():
    """Кнопки показывают счётчик слов и сортируются по имени правила.
    Регистронезависимо: Apple < machine < Python."""
    rules = {
        "r1": Rule(id="r1", name="Python", words=["a", "b", "c"]),
        "r2": Rule(id="r2", name="Apple", words=[]),
        "r3": Rule(id="r3", name="machine", words=["x"]),
    }
    _, kb = subs_list_view(rules)
    name_buttons = [row[0] for row in kb.inline_keyboard if row[0].callback_data.startswith("adm:sub:")]
    labels = [b.text for b in name_buttons]
    callbacks = [b.callback_data for b in name_buttons]
    assert labels == ["Apple (0 слов)", "machine (1 слов)", "Python (3 слов)"]
    assert callbacks == ["adm:sub:r2", "adm:sub:r3", "adm:sub:r1"]


def test_subs_page_size_filled_exactly():
    rules = make_rules(ADMIN_PAGE_SIZE)
    _, kb = subs_list_view(rules, page=0)
    assert len(kb.inline_keyboard) == ADMIN_PAGE_SIZE + 1  # + Назад


def test_subs_pagination_when_many_rules():
    rules = make_rules(20)
    _, kb = subs_list_view(rules, page=0)
    # 8 кнопок + 1 nav + 1 «« Назад»
    assert len(kb.inline_keyboard) == ADMIN_PAGE_SIZE + 2
    nav = kb.inline_keyboard[-2]
    assert [b.text for b in nav] == ["1/3", "▶️"]


def test_subs_middle_page_has_both_arrows():
    rules = make_rules(20)
    _, kb = subs_list_view(rules, page=1)
    nav = kb.inline_keyboard[-2]
    assert [b.text for b in nav] == ["◀️", "2/3", "▶️"]


def test_subs_last_page_partial_chunk():
    rules = make_rules(20)
    _, kb = subs_list_view(rules, page=2)
    name_rows = kb.inline_keyboard[:-2]  # исключаем nav и Назад
    assert len(name_rows) == 4
    nav = kb.inline_keyboard[-2]
    assert [b.text for b in nav] == ["◀️", "3/3"]


def test_subs_pagination_callback_data():
    rules = make_rules(20)
    _, kb = subs_list_view(rules, page=1)
    nav = kb.inline_keyboard[-2]
    prev_btn, indicator, next_btn = nav
    assert prev_btn.callback_data == "adm:list_subs:p:0"
    assert next_btn.callback_data == "adm:list_subs:p:2"
    assert indicator.callback_data == "adm:noop"


def test_subs_out_of_range_page_clamped():
    rules = make_rules(20)
    _, kb_high = subs_list_view(rules, page=99)
    _, kb_last = subs_list_view(rules, page=2)
    assert _kb_repr(kb_high) == _kb_repr(kb_last)


def test_subs_total_count_in_header():
    rules = make_rules(42)
    text, _ = subs_list_view(rules, page=0)
    assert "(42)" in text


# ---------- users_list_view ----------

def test_empty_users_returns_main_kb():
    text, kb = users_list_view([])
    assert "пока нет" in text.lower()
    # На пустом экране показываем главное меню админа — чтобы было куда вернуться
    btn_texts = [b.text for row in kb.inline_keyboard for b in row]
    assert any("Все подписки" in t for t in btn_texts)


def test_one_page_no_pagination_row():
    users = make_users(5)
    text, kb = users_list_view(users, page=0)
    # 5 кнопок-имён + 1 «« Назад», без nav
    assert len(kb.inline_keyboard) == 6
    back = kb.inline_keyboard[-1][0]
    assert back.callback_data == "adm:back"


def test_button_label_includes_sub_count():
    users = [
        (100, {"name": "Alice", "keys": ["k1", "k2"]}),
        (200, {"name": "Bob", "keys": []}),
    ]
    _, kb = users_list_view(users)
    assert kb.inline_keyboard[0][0].text == "Alice (2)"
    assert kb.inline_keyboard[1][0].text == "Bob (0)"


def test_blocked_user_marked_with_emoji():
    users = [
        (100, {"name": "Alice", "keys": ["k1"], "blocked": True}),
        (200, {"name": "Bob", "keys": ["k1"]}),
    ]
    _, kb = users_list_view(users)
    assert "🚫" in kb.inline_keyboard[0][0].text
    assert "🚫" not in kb.inline_keyboard[1][0].text


def test_page_size_filled_exactly():
    users = make_users(ADMIN_USERS_PAGE_SIZE)
    _, kb = users_list_view(users, page=0)
    # ровно одна страница — без nav, только кнопки + Назад
    assert len(kb.inline_keyboard) == ADMIN_USERS_PAGE_SIZE + 1


def test_page_size_plus_one_adds_pagination():
    users = make_users(ADMIN_USERS_PAGE_SIZE + 1)
    _, kb = users_list_view(users, page=0)
    # 8 кнопок + 1 nav + 1 «« Назад»
    assert len(kb.inline_keyboard) == ADMIN_USERS_PAGE_SIZE + 2
    nav = kb.inline_keyboard[-2]
    assert [b.text for b in nav] == ["1/2", "▶️"]


def test_first_page_only_forward_arrow():
    users = make_users(20)
    _, kb = users_list_view(users, page=0)
    nav = kb.inline_keyboard[-2]
    assert [b.text for b in nav] == ["1/3", "▶️"]


def test_middle_page_has_both_arrows():
    users = make_users(20)
    _, kb = users_list_view(users, page=1)
    nav = kb.inline_keyboard[-2]
    assert [b.text for b in nav] == ["◀️", "2/3", "▶️"]


def test_last_page_only_back_arrow_and_partial_chunk():
    users = make_users(20)
    _, kb = users_list_view(users, page=2)
    # 20 = 8 + 8 + 4: на последней странице 4 кнопки + nav + Назад
    assert len(kb.inline_keyboard) == 4 + 1 + 1
    nav = kb.inline_keyboard[-2]
    assert [b.text for b in nav] == ["◀️", "3/3"]


def test_out_of_range_page_clamped():
    users = make_users(20)
    _, kb_high = users_list_view(users, page=99)
    _, kb_last = users_list_view(users, page=2)
    assert _kb_repr(kb_high) == _kb_repr(kb_last)


def test_user_button_callback_includes_page():
    """При тапе на пользователя нужно знать, на какую страницу возвращаться."""
    users = make_users(20)
    _, kb = users_list_view(users, page=2)
    # Первый пользователь на странице 2 — индекс 16
    btn = kb.inline_keyboard[0][0]
    assert btn.callback_data == "adm:user:1016:2"


def test_pagination_callback_data():
    users = make_users(20)
    _, kb = users_list_view(users, page=1)
    nav = kb.inline_keyboard[-2]
    prev_btn, indicator, next_btn = nav
    assert prev_btn.callback_data == "adm:users:p:0"
    assert next_btn.callback_data == "adm:users:p:2"
    assert indicator.callback_data == "adm:noop"


def test_total_count_in_header():
    users = make_users(42)
    text, _ = users_list_view(users, page=0)
    assert "(42)" in text


# ---------- user_detail_view ----------

def _rules(spec: dict[str, str]) -> dict[str, Rule]:
    return {rid: Rule(id=rid, name=name, words=["x"]) for rid, name in spec.items()}


def test_detail_basic_fields():
    rules = _rules({"r1": "Python", "r2": "ML"})
    info = {"name": "Alice", "keys": ["r1", "r2"]}
    text, _ = user_detail_view(100, info, rules, from_page=0)
    assert "Alice" in text
    assert "id: 100" in text
    assert "Python" in text
    assert "ML" in text
    assert "Подписки (2)" in text


def test_detail_no_subscriptions():
    info = {"name": "Bob", "keys": []}
    text, _ = user_detail_view(200, info, {}, from_page=0)
    assert "Подписки (0)" in text
    assert "(нет)" in text


def test_detail_marks_deleted_rule():
    rules = _rules({"r1": "Python"})
    info = {"name": "Alice", "keys": ["r1", "r_gone"]}
    text, _ = user_detail_view(100, info, rules, from_page=0)
    assert "Python" in text
    assert "удалена" in text
    assert "r_gone" in text


def test_detail_blocked_flag_shown():
    info = {"name": "Alice", "keys": [], "blocked": True}
    text, _ = user_detail_view(100, info, {}, from_page=0)
    assert "заблокировал" in text.lower()


def test_detail_no_blocked_flag_when_not_blocked():
    info = {"name": "Alice", "keys": []}
    text, _ = user_detail_view(100, info, {}, from_page=0)
    assert "заблокировал" not in text.lower()


def test_detail_no_heartbeat_displayed_even_if_set():
    """Heartbeat доступен только админу. В детальном экране не показываем,
    чтобы не вводить в заблуждение."""
    info = {"name": "Alice", "keys": [], "heartbeat_hours": 24}
    text, _ = user_detail_view(100, info, {}, from_page=0)
    assert "пинг" not in text.lower()
    assert "heartbeat" not in text.lower()
    assert "24" not in text


def test_detail_back_button_returns_to_source_page():
    info = {"name": "Alice", "keys": []}
    _, kb = user_detail_view(100, info, {}, from_page=2)
    back = kb.inline_keyboard[0][0]
    assert back.text == "« К списку"
    assert back.callback_data == "adm:users:p:2"


# ---------- _parse_words_input ----------

def test_parse_words_simple_substring():
    sub, exact = _parse_words_input("python, django, fastapi")
    assert sub == ["python", "django", "fastapi"]
    assert exact == []


def test_parse_words_only_exact():
    sub, exact = _parse_words_input("=python, =МЧС")
    assert sub == []
    assert exact == ["python", "мчс"]  # casefold


def test_parse_words_mixed():
    sub, exact = _parse_words_input("удалёнк, =python, бэкенд, =МЧС")
    assert sub == ["удалёнк", "бэкенд"]
    assert exact == ["python", "мчс"]


def test_parse_words_strips_whitespace():
    sub, exact = _parse_words_input("  a  ,  =b  ,c")
    assert sub == ["a", "c"]
    assert exact == ["b"]


def test_parse_words_dedupe_within_input():
    sub, exact = _parse_words_input("a, a, =b, =b, A")
    # Дубликаты схлопываются (casefold-aware)
    assert sub == ["a"]
    assert exact == ["b"]


def test_parse_words_substring_and_exact_with_same_word_kept_separate():
    """=python и python — это разные фильтры (один по слову, другой по подстроке)."""
    sub, exact = _parse_words_input("python, =python")
    assert sub == ["python"]
    assert exact == ["python"]


def test_parse_words_empty_equals_ignored():
    sub, exact = _parse_words_input("a, =, b, =   ")
    assert sub == ["a", "b"]
    assert exact == []


def test_parse_words_empty_input():
    sub, exact = _parse_words_input("")
    assert sub == []
    assert exact == []


# ---------- words_delete_kb ----------

def test_words_delete_kb_groups_exact_first():
    kb = words_delete_kb("r1", substring_words=["alpha", "beta"], exact_words=["zulu", "omega"])
    rows_before_back = kb.inline_keyboard[:-1]  # последняя — «« Назад»
    # Точные сверху, в каждой группе алфавитно: omega, zulu, alpha, beta
    assert [row[0].text for row in rows_before_back] == [
        "🎯 omega",
        "🎯 zulu",
        "🔎 alpha",
        "🔎 beta",
    ]


def test_words_delete_kb_callback_data_keeps_original_index():
    """callback хранит индекс в оригинальном (несортированном) списке —
    иначе после сортировки удалится не то слово."""
    kb = words_delete_kb("r1", substring_words=["beta", "alpha"], exact_words=["zulu", "omega"])
    rows = kb.inline_keyboard[:-1]
    # exact_words[0]=zulu, exact_words[1]=omega → отсортированы как omega, zulu
    # → callback omega = idx 1, zulu = idx 0
    assert rows[0][0].callback_data == "adm:dw:e:r1:1"  # omega = exact_words[1]
    assert rows[1][0].callback_data == "adm:dw:e:r1:0"  # zulu = exact_words[0]
    # substring_words[0]=beta, substring_words[1]=alpha → alpha, beta
    assert rows[2][0].callback_data == "adm:dw:s:r1:1"  # alpha = substring_words[1]
    assert rows[3][0].callback_data == "adm:dw:s:r1:0"  # beta = substring_words[0]


def test_words_delete_kb_only_substring():
    kb = words_delete_kb("r1", substring_words=["a", "b"], exact_words=[])
    rows = kb.inline_keyboard[:-1]
    assert all(row[0].text.startswith("🔎") for row in rows)


def test_words_delete_kb_only_exact():
    kb = words_delete_kb("r1", substring_words=[], exact_words=["a", "b"])
    rows = kb.inline_keyboard[:-1]
    assert all(row[0].text.startswith("🎯") for row in rows)


# ---------- helper ----------

def _kb_repr(kb):
    return [[(b.text, b.callback_data) for b in row] for row in kb.inline_keyboard]
