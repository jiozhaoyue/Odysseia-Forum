"""Pure-stdlib PNG character card metadata extractor (chara / ccv3).

Reuses the clean tEXt/zTXt/iTXt parsing logic from odysseia-crawler without
requiring any third-party image dependencies.
"""

from __future__ import annotations

import base64
import json
import struct
import zlib
from pathlib import Path
from typing import Any


def parse_png_bytes(png_bytes: bytes) -> tuple[dict[str, Any] | None, str]:
    if len(png_bytes) < 8 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        return None, "not a valid PNG"

    idx = 8
    total = len(png_bytes)
    while idx + 8 <= total:
        chunk_len = struct.unpack(">I", png_bytes[idx:idx + 4])[0]
        chunk_type = png_bytes[idx + 4:idx + 8]
        chunk_end = idx + 8 + chunk_len
        if chunk_end + 4 > total:
            break
        data = png_bytes[idx + 8:chunk_end]
        idx = chunk_end + 4

        if chunk_type not in (b"tEXt", b"zTXt", b"iTXt"):
            continue

        head, _, tail = data.partition(b"\x00")
        keyword = head.decode("latin-1", errors="ignore")
        if keyword not in ("chara", "ccv3"):
            continue

        candidates: list[bytes] = []
        if chunk_type == b"tEXt":
            candidates.append(tail)
        elif chunk_type == b"zTXt" and tail:
            try:
                candidates.append(zlib.decompress(tail[1:]))
            except zlib.error:
                pass
        elif chunk_type == b"iTXt" and len(tail) >= 2:
            comp_flag = tail[0]
            parts = tail[2:].split(b"\x00", 2)
            if len(parts) == 3:
                body = parts[2]
                if comp_flag == 1:
                    try:
                        candidates.append(zlib.decompress(body))
                    except zlib.error:
                        pass
                else:
                    candidates.append(body)

        for cand in candidates:
            text = cand.decode("utf-8", errors="ignore")
            try:
                obj = json.loads(text)
                if isinstance(obj, dict):
                    return obj, f"{keyword}:json"
            except json.JSONDecodeError:
                pass
            try:
                decoded = base64.b64decode(text).decode("utf-8", errors="ignore")
                obj = json.loads(decoded)
                if isinstance(obj, dict):
                    return obj, f"{keyword}:base64"
            except (ValueError, json.JSONDecodeError):
                continue

    return None, "no chara/ccv3 chunk found"


def parse_png_file(path: str | Path) -> tuple[dict[str, Any] | None, str]:
    try:
        return parse_png_bytes(Path(path).read_bytes())
    except OSError as exc:
        return None, f"read failed: {exc}"


def card_summary(card: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(card, dict):
        return {}
    data = card.get("data") if isinstance(card.get("data"), dict) else card
    book = data.get("character_book") if isinstance(data.get("character_book"), dict) else {}
    entries = book.get("entries") if isinstance(book.get("entries"), list) else []
    ext = data.get("extensions") if isinstance(data.get("extensions"), dict) else {}
    regex_scripts = ext.get("regex_scripts") if isinstance(ext.get("regex_scripts"), list) else []
    greetings = data.get("alternate_greetings") if isinstance(data.get("alternate_greetings"), list) else []
    return {
        "spec": card.get("spec") or ("chara_card_v2" if "data" in card else "chara_card_v1"),
        "spec_version": card.get("spec_version") or "",
        "name": data.get("name") or "",
        "creator": data.get("creator") or "",
        "character_version": data.get("character_version") or "",
        "tags": data.get("tags") if isinstance(data.get("tags"), list) else [],
        "description_len": len(str(data.get("description") or "")),
        "first_mes_len": len(str(data.get("first_mes") or "")),
        "alternate_greetings_count": len(greetings),
        "worldbook_entries_count": len(entries),
        "regex_scripts_count": len(regex_scripts),
    }
