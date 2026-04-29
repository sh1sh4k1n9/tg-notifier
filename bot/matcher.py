from config import Rule


def find_matched_keys(text: str, rules: dict[str, Rule]) -> set[str]:
    """Возвращает множество id правил, чьи слова найдены в тексте.
    Матчинг регистронезависимый, по подстроке."""
    if not text:
        return set()
    text_lower = text.casefold()
    return {
        rule_id for rule_id, rule in rules.items()
        if any(word in text_lower for word in rule.words)
    }
