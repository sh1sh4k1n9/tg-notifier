"""Тесты UI-helpers, которые строят inline-клавиатуры для пользовательских экранов."""
import os

# Чтобы импорт main.py не требовал реального BOT_TOKEN/USERBOT_ID на CI.
os.environ.setdefault("BOT_TOKEN", "test")
os.environ.setdefault("USERBOT_ID", "1")

from config import Rule
from main import ALL_SUBS_PAGE_SIZE, all_subs_view, my_subs_keyboard, sub_detail_view


def make_rules(n: int) -> dict[str, Rule]:
    """Имена с zero-padding, чтобы алфавитный порядок совпадал с числовым.
    Без этого "Правило 10" окажется между "Правило 1" и "Правило 2"."""
    return {
        f"r{i}": Rule(id=f"r{i}", name=f"Правило {i:02d}", words=["a"])
        for i in range(n)
    }


# ---------- all_subs_view ----------

def test_empty_returns_no_keyboard():
    text, kb = all_subs_view({})
    assert kb is None
    assert "нет" in text.lower()


def test_one_page_no_pagination_row():
    rules = make_rules(5)
    text, kb = all_subs_view(rules, page=0)
    assert kb is not None
    assert len(kb.inline_keyboard) == 5  # только кнопки имён
    for row, expected_id in zip(kb.inline_keyboard, range(5)):
        assert len(row) == 1
        btn = row[0]
        assert btn.text == f"Правило {expected_id:02d}"
        # callback включает страницу для возврата
        assert btn.callback_data == f"subs:i:r{expected_id}:0"


def test_page_size_filled_exactly():
    rules = make_rules(ALL_SUBS_PAGE_SIZE)
    _, kb = all_subs_view(rules, page=0)
    assert len(kb.inline_keyboard) == ALL_SUBS_PAGE_SIZE


def test_page_size_plus_one_adds_pagination():
    rules = make_rules(ALL_SUBS_PAGE_SIZE + 1)
    _, kb = all_subs_view(rules, page=0)
    assert len(kb.inline_keyboard) == ALL_SUBS_PAGE_SIZE + 1
    nav = kb.inline_keyboard[-1]
    assert [b.text for b in nav] == ["1/2", "▶️"]


def test_first_page_only_forward_arrow():
    rules = make_rules(20)
    _, kb = all_subs_view(rules, page=0)
    nav = kb.inline_keyboard[-1]
    assert [b.text for b in nav] == ["1/3", "▶️"]


def test_middle_page_has_both_arrows():
    rules = make_rules(20)
    _, kb = all_subs_view(rules, page=1)
    nav = kb.inline_keyboard[-1]
    assert [b.text for b in nav] == ["◀️", "2/3", "▶️"]


def test_last_page_only_back_arrow_and_partial_chunk():
    rules = make_rules(20)
    _, kb = all_subs_view(rules, page=2)
    name_rows = kb.inline_keyboard[:-1]
    assert len(name_rows) == 4  # 20 = 8 + 8 + 4
    nav = kb.inline_keyboard[-1]
    assert [b.text for b in nav] == ["◀️", "3/3"]


def test_out_of_range_page_is_clamped():
    rules = make_rules(20)
    _, kb_high = all_subs_view(rules, page=99)
    _, kb_last = all_subs_view(rules, page=2)
    assert _kb_repr(kb_high) == _kb_repr(kb_last)


def test_negative_page_is_clamped_to_zero():
    rules = make_rules(20)
    _, kb_neg = all_subs_view(rules, page=-5)
    _, kb_zero = all_subs_view(rules, page=0)
    assert _kb_repr(kb_neg) == _kb_repr(kb_zero)


def test_total_count_in_header():
    rules = make_rules(20)
    text, _ = all_subs_view(rules, page=0)
    assert "(20)" in text


def test_all_subs_sorted_alphabetically_case_insensitive():
    """Правила в выдаче сортируются по имени, регистронезависимо.
    Порядок в исходном dict — произвольный."""
    rules = {
        "r3": Rule(id="r3", name="Zebra", words=["x"]),
        "r1": Rule(id="r1", name="apple", words=["x"]),
        "r2": Rule(id="r2", name="Mango", words=["x"]),
    }
    _, kb = all_subs_view(rules, page=0)
    names_in_order = [row[0].text for row in kb.inline_keyboard]
    assert names_in_order == ["apple", "Mango", "Zebra"]


def test_my_subs_sorted_alphabetically():
    rules = {
        "r3": Rule(id="r3", name="Zebra", words=["x"]),
        "r1": Rule(id="r1", name="apple", words=["x"]),
        "r2": Rule(id="r2", name="Mango", words=["x"]),
    }
    kb = my_subs_keyboard(rules, user_subs=set(), page=0)
    # Чекбоксы тоже отсортированы по имени, regardless of dict insertion order
    names = [row[0].text for row in kb.inline_keyboard if row[0].callback_data.startswith("mysubs:t:")]
    assert names == ["⬜ apple", "⬜ Mango", "⬜ Zebra"]


def test_pagination_callback_data_format():
    rules = make_rules(20)
    _, kb = all_subs_view(rules, page=1)
    nav = kb.inline_keyboard[-1]
    prev_btn, indicator, next_btn = nav
    assert prev_btn.callback_data == "subs:p:0"
    assert next_btn.callback_data == "subs:p:2"
    assert indicator.callback_data == "subs:noop"


def test_name_buttons_remember_source_page():
    """Drill-down должен знать, на какую страницу возвращаться по «« К списку»."""
    rules = make_rules(20)
    _, kb_p0 = all_subs_view(rules, page=0)
    _, kb_p1 = all_subs_view(rules, page=1)
    # на странице 0 → callback'и хранят :0
    btn_p0 = kb_p0.inline_keyboard[0][0]
    assert btn_p0.callback_data.endswith(":0")
    # на странице 1 → callback'и хранят :1
    btn_p1 = kb_p1.inline_keyboard[0][0]
    assert btn_p1.callback_data.endswith(":1")


# ---------- sub_detail_view ----------

def test_detail_shows_words_comma_separated_and_sorted():
    """Слова через запятую (компактнее булет-списка) и отсортированы."""
    rule = Rule(id="r1", name="Python", words=["python", "django", "fastapi"])
    text, kb = sub_detail_view(rule, is_subscribed=False, from_page=0)
    assert "Python" in text
    # Алфавитный порядок: django, fastapi, python
    assert "django, fastapi, python" in text
    # Старого булет-списка быть не должно
    assert "• python" not in text


def test_detail_empty_words_shows_placeholder():
    rule = Rule(id="r1", name="Empty", words=[])
    text, _ = sub_detail_view(rule, is_subscribed=False, from_page=0)
    assert "слов-фильтров нет" in text.lower()


def test_detail_shows_only_substring_section_when_no_exact():
    rule = Rule(id="r1", name="X", words=["a", "b"], exact_words=[])
    text, _ = sub_detail_view(rule, is_subscribed=False, from_page=0)
    assert "🔎 Частичное совпадение" in text
    assert "🎯" not in text


def test_detail_shows_only_exact_section_when_no_substring():
    rule = Rule(id="r1", name="X", words=[], exact_words=["python"])
    text, _ = sub_detail_view(rule, is_subscribed=False, from_page=0)
    assert "🎯 Точное совпадение" in text
    assert "python" in text
    assert "🔎" not in text


def test_detail_shows_both_sections():
    rule = Rule(id="r1", name="X", words=["удалёнк"], exact_words=["мчс", "python"])
    text, _ = sub_detail_view(rule, is_subscribed=False, from_page=0)
    assert "🎯 Точное совпадение" in text
    assert "🔎 Частичное совпадение" in text
    assert "удалёнк" in text
    # Точные сортируются: латиница (U+007X) идёт перед кириллицей (U+04XX),
    # поэтому "python" перед "мчс".
    assert "python, мчс" in text


def test_detail_subscribe_button_when_not_subscribed():
    rule = Rule(id="r1", name="X", words=["a"])
    _, kb = sub_detail_view(rule, is_subscribed=False, from_page=2)
    toggle = kb.inline_keyboard[0][0]
    assert "Подписаться" in toggle.text
    assert toggle.callback_data == "subs:t:r1:2"


def test_detail_unsubscribe_button_when_subscribed():
    rule = Rule(id="r1", name="X", words=["a"])
    _, kb = sub_detail_view(rule, is_subscribed=True, from_page=0)
    toggle = kb.inline_keyboard[0][0]
    assert "Отписаться" in toggle.text


def test_detail_back_button_returns_to_source_page():
    rule = Rule(id="r1", name="X", words=["a"])
    _, kb = sub_detail_view(rule, is_subscribed=False, from_page=2)
    back = kb.inline_keyboard[1][0]
    assert "« К списку" == back.text
    assert back.callback_data == "subs:p:2"


# ---------- my_subs_keyboard ----------

def test_my_subs_empty_rules_returns_none():
    assert my_subs_keyboard({}, set()) is None


def test_my_subs_no_pagination_when_few_rules():
    rules = make_rules(5)
    kb = my_subs_keyboard(rules, set(), page=0)
    # 5 чекбоксов + 1 строка «🔄 Обновить», без nav
    assert len(kb.inline_keyboard) == 6
    refresh = kb.inline_keyboard[-1][0]
    assert "Обновить" in refresh.text
    assert refresh.callback_data == "mysubs:r:0"


def test_my_subs_pagination_when_many_rules():
    rules = make_rules(20)
    kb = my_subs_keyboard(rules, set(), page=0)
    # 8 чекбоксов + 1 nav-строка + 1 «🔄 Обновить»
    assert len(kb.inline_keyboard) == 10
    nav = kb.inline_keyboard[-2]
    assert [b.text for b in nav] == ["1/3", "▶️"]
    refresh = kb.inline_keyboard[-1][0]
    assert refresh.callback_data == "mysubs:r:0"


def test_my_subs_subscribed_prefix():
    rules = make_rules(3)
    kb = my_subs_keyboard(rules, user_subs={"r1"}, page=0)
    btn0 = kb.inline_keyboard[0][0]  # r0 — не подписан
    btn1 = kb.inline_keyboard[1][0]  # r1 — подписан
    btn2 = kb.inline_keyboard[2][0]  # r2 — не подписан
    assert btn0.text.startswith("⬜")
    assert btn1.text.startswith("✅")
    assert btn2.text.startswith("⬜")


def test_my_subs_toggle_callback_includes_page():
    """После тапа чекбокса нужно ремайтить ту же страницу — page зашит в callback."""
    rules = make_rules(20)
    kb = my_subs_keyboard(rules, set(), page=2)
    # На странице 2 — последние 4 правила (r16..r19)
    btn = kb.inline_keyboard[0][0]
    assert btn.callback_data == "mysubs:t:r16:2"


def test_my_subs_pagination_navigation_callbacks():
    rules = make_rules(20)
    kb = my_subs_keyboard(rules, set(), page=1)
    nav = kb.inline_keyboard[-2]  # nav-строка перед refresh
    prev_btn, indicator, next_btn = nav
    assert prev_btn.callback_data == "mysubs:p:0"
    assert indicator.callback_data == "subs:noop"
    assert next_btn.callback_data == "mysubs:p:2"


def test_my_subs_refresh_keeps_page():
    rules = make_rules(20)
    kb = my_subs_keyboard(rules, set(), page=2)
    refresh = kb.inline_keyboard[-1][0]
    assert refresh.callback_data == "mysubs:r:2"


def test_my_subs_out_of_range_page_clamped():
    rules = make_rules(20)
    kb_high = my_subs_keyboard(rules, set(), page=99)
    kb_last = my_subs_keyboard(rules, set(), page=2)
    assert _kb_repr(kb_high) == _kb_repr(kb_last)


def test_my_subs_first_page_no_back_arrow():
    rules = make_rules(20)
    kb = my_subs_keyboard(rules, set(), page=0)
    nav = kb.inline_keyboard[-2]
    assert [b.text for b in nav] == ["1/3", "▶️"]


def test_my_subs_last_page_no_forward_arrow():
    rules = make_rules(20)
    kb = my_subs_keyboard(rules, set(), page=2)
    nav = kb.inline_keyboard[-2]
    assert [b.text for b in nav] == ["◀️", "3/3"]


# ---------- helper ----------

def _kb_repr(kb):
    return [[(b.text, b.callback_data) for b in row] for row in kb.inline_keyboard]
