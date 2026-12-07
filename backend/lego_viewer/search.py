from __future__ import annotations

import re


def normalized_search_value(value: str) -> str:
    return re.sub(r"[^0-9a-z]", "", value.casefold())


def search_terms(query: str | None) -> list[str]:
    if not query or not query.strip():
        return []
    return [
        term.casefold()
        for term in query.split()
        if any(character.isalnum() for character in term)
    ]
