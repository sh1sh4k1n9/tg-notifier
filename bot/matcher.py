import re

from config import Rule


def _has_exact_word(text: str, words: list[str]) -> bool:
    """Проверяет, есть ли хоть одно слово из `words` в `text` как ЦЕЛОЕ слово.
    Границей считается край строки или не-«word» символ (re.\\w в Python 3
    учитывает Unicode, так что русские буквы — тоже \\w)."""
    for word in words:
        if not word:
            continue
        if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text):
            return True
    return False


def find_matched_keys(text: str, rules: dict[str, Rule]) -> set[str]:
    """Возвращает множество id правил, чьи слова найдены в тексте.

    Два режима матчинга на правило:
      - rule.words         — подстрочный поиск (substring)
      - rule.exact_words   — whole-word, регистронезависимо

    Достаточно совпадения по любому слову (любой режим, любое слово).
    """
    if not text:
        return set()
    text_lower = text.casefold()
    matched: set[str] = set()
    for rule_id, rule in rules.items():
        if any(word in text_lower for word in rule.words):
            matched.add(rule_id)
            continue
        if rule.exact_words and _has_exact_word(text_lower, rule.exact_words):
            matched.add(rule_id)
    return matched
