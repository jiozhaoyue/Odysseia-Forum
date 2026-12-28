"""Optional rjieba tokenizer adapter (install extra: odysseia-indexer[tokenizer])."""

from __future__ import annotations


class RjiebaTokenizer:
    name = "rjieba"

    def __init__(self) -> None:
        try:
            import rjieba  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "rjieba tokenizer requires optional dependency: pip install 'odysseia-indexer[tokenizer]'"
            ) from exc
        self._rjieba = rjieba

    def tokenize(self, text: str) -> str:
        if not text:
            return ""
        parts = [tok.strip().lower() for tok in self._rjieba.cut_for_search(text) if tok.strip()]
        return " ".join(parts)

    def tokenize_query(self, text: str) -> list[str]:
        if not text:
            return []
        seen: set[str] = set()
        out: list[str] = []
        for raw in self._rjieba.cut(text):
            tok = raw.strip().lower()
            if tok and tok not in seen:
                seen.add(tok)
                out.append(tok)
        return out
