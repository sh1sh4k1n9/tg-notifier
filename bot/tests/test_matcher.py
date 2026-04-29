from config import Rule
from matcher import find_matched_keys


def make_rules(spec: dict[str, list[str]]) -> dict[str, Rule]:
    """Все слова в spec — substring-фильтры."""
    return {
        rid: Rule(id=rid, name=rid, words=[w.casefold() for w in words])
        for rid, words in spec.items()
    }


def make_rules_exact(spec: dict[str, list[str]]) -> dict[str, Rule]:
    """Все слова в spec — exact-фильтры."""
    return {
        rid: Rule(id=rid, name=rid, words=[], exact_words=[w.casefold() for w in words])
        for rid, words in spec.items()
    }


def test_empty_rules_returns_empty_set():
    assert find_matched_keys("Hello world", {}) == set()


def test_empty_text_returns_empty_set():
    rules = make_rules({"r1": ["python"]})
    assert find_matched_keys("", rules) == set()


def test_none_text_returns_empty_set():
    rules = make_rules({"r1": ["python"]})
    assert find_matched_keys(None, rules) == set()


def test_single_match():
    rules = make_rules({"r1": ["python"], "r2": ["javascript"]})
    assert find_matched_keys("Учим python", rules) == {"r1"}


def test_multiple_rules_match_simultaneously():
    rules = make_rules({"r1": ["python"], "r2": ["удалёнк"]})
    assert find_matched_keys("Python-разработчик удалёнка", rules) == {"r1", "r2"}


def test_match_is_case_insensitive():
    rules = make_rules({"r1": ["python"]})
    assert find_matched_keys("PYTHON Развивается", rules) == {"r1"}
    assert find_matched_keys("PyThOn", rules) == {"r1"}


def test_substring_match():
    rules = make_rules({"r1": ["удалёнк"]})  # подстрока корня слова
    assert find_matched_keys("удалёнка из Москвы", rules) == {"r1"}
    assert find_matched_keys("удалёнки нет", rules) == {"r1"}
    assert find_matched_keys("удалённое управление", rules) == set()


def test_no_match_returns_empty():
    rules = make_rules({"r1": ["python"]})
    assert find_matched_keys("чисто js-вакансия", rules) == set()


def test_any_word_in_rule_triggers_match():
    rules = make_rules({"r1": ["python", "django", "fastapi"]})
    assert find_matched_keys("django shop", rules) == {"r1"}
    assert find_matched_keys("работаем на FastAPI", rules) == {"r1"}
    assert find_matched_keys("Python скрипт", rules) == {"r1"}
    assert find_matched_keys("про golang", rules) == set()


def test_unicode_normalization_via_casefold():
    # casefold более агрессивен, чем lower; для русского эффект тот же,
    # но проверяем, что специальные символы сравниваются корректно.
    rules = make_rules({"r1": ["ёлка"]})
    assert find_matched_keys("Ёлка наряжена", rules) == {"r1"}


# ---------- exact_words / whole-word матчинг ----------

def test_exact_word_match_basic():
    rules = make_rules_exact({"r1": ["python"]})
    assert find_matched_keys("Учим python с нуля", rules) == {"r1"}


def test_exact_word_does_not_match_substring():
    """Главное отличие от substring: 'python' не должен совпасть с 'Pythonic'."""
    rules = make_rules_exact({"r1": ["python"]})
    assert find_matched_keys("Pythonic style", rules) == set()
    assert find_matched_keys("Pythoneer needed", rules) == set()


def test_exact_word_case_insensitive():
    rules = make_rules_exact({"r1": ["python"]})
    assert find_matched_keys("PYTHON nice", rules) == {"r1"}
    assert find_matched_keys("PyThOn", rules) == {"r1"}


def test_exact_word_at_string_edges():
    rules = make_rules_exact({"r1": ["python"]})
    assert find_matched_keys("python", rules) == {"r1"}
    assert find_matched_keys("python is great", rules) == {"r1"}
    assert find_matched_keys("learn python", rules) == {"r1"}


def test_exact_word_with_punctuation_boundary():
    rules = make_rules_exact({"r1": ["python"]})
    assert find_matched_keys("ищу python, есть варианты", rules) == {"r1"}
    assert find_matched_keys("(python) — это норм", rules) == {"r1"}
    assert find_matched_keys("python.", rules) == {"r1"}


def test_exact_word_russian():
    rules = make_rules_exact({"r1": ["мчс"]})
    assert find_matched_keys("сообщение от МЧС", rules) == {"r1"}
    # 'мчс' не должен совпасть с подстрокой "омчски" (несуществующее, но иллюстрация)
    assert find_matched_keys("домчс ", rules) == set()


def test_exact_multi_word_phrase():
    rules = make_rules_exact({"r1": ["machine learning"]})
    assert find_matched_keys("Need machine learning engineer", rules) == {"r1"}
    # Часть фразы не сработает
    assert find_matched_keys("learning new stuff", rules) == set()


def test_exact_and_substring_in_same_rule():
    """Гибридное правило: один substring + один exact."""
    rule = Rule(
        id="hybrid",
        name="hybrid",
        words=["удалёнк"],          # подстрочный — поймает удалёнка/удалёнки
        exact_words=["python"],     # точное — не поймёт Pythonic
    )
    rules = {"hybrid": rule}
    assert find_matched_keys("ищем python разработчика", rules) == {"hybrid"}
    assert find_matched_keys("удалёнка от Москвы", rules) == {"hybrid"}
    assert find_matched_keys("Pythonic only", rules) == set()
    assert find_matched_keys("обычный текст", rules) == set()


def test_multiple_rules_mixed_modes():
    rules = {
        "r_sub": Rule(id="r_sub", name="r_sub", words=["удалёнк"], exact_words=[]),
        "r_exact": Rule(id="r_exact", name="r_exact", words=[], exact_words=["python"]),
    }
    assert find_matched_keys("python и удалёнка", rules) == {"r_sub", "r_exact"}
    assert find_matched_keys("Pythonic удалёнка", rules) == {"r_sub"}
    assert find_matched_keys("python only", rules) == {"r_exact"}


def test_empty_exact_words_list_is_safe():
    rules = {"r1": Rule(id="r1", name="r1", words=[], exact_words=[])}
    assert find_matched_keys("любой текст", rules) == set()
