"""Zero-dependency pure-Python CJK bigram + ASCII word tokenizer.

Produces space-delimited lowercase tokens compatible with SQLite/D1 FTS5 unicode61
and Postgres 'simple' tsvector without requiring custom C/Rust DB extensions.
"""

from __future__ import annotations

import re

_ASCII_WORD_RE = re.compile(r"[a-z0-9_]+")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")


def _extract_tokens(text: str) -> list[str]:
    if not text:
        return []
    lowered = text.lower()
    tokens: list[str] = []
    tokens.extend(_ASCII_WORD_RE.findall(lowered))
    for run in _CJK_RUN_RE.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
        else:
            for i in range(len(run) - 1):
                tokens.append(run[i : i + 2])
    return tokens


class CjkBigramTokenizer:
    name = "cjk_bigram"

    def tokenize(self, text: str) -> str:
        return " ".join(_extract_tokens(text))

    def tokenize_query(self, text: str) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for tok in _extract_tokens(text):
            if tok not in seen:
                seen.add(tok)
                out.append(tok)
        return out
