"""Zero-dependency offline read-only HTTP server for local archive browsing.

Binds to 127.0.0.1 by default. Exposes JSON API plus a clean built-in HTML UI.
No Discord gateway, no Bot token, no external CDN requests.
"""

from __future__ import annotations

import json
import mimetypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from local_index.pngcard import card_summary, parse_png_file
from local_index.repository import LocalIndexRepository
from shared.paths import resolve_under_data_root

_INDEX_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>Odysseia Local Index</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 0; background: #111318; color: #e6e8ee; }
  header { padding: 14px 20px; border-bottom: 1px solid #262a34; display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  input, select, button { background: #1a1e27; color: #e6e8ee; border: 1px solid #2f3542; padding: 6px 10px; border-radius: 6px; }
  button { cursor: pointer; }
  main { padding: 18px 20px; display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 14px; }
  .card { background: #171a22; border: 1px solid #262a34; border-radius: 10px; padding: 14px; }
  .title { font-weight: 600; margin-bottom: 6px; }
  .meta { font-size: 12px; color: #9aa3b2; margin-bottom: 8px; }
  .tag { display: inline-block; font-size: 11px; background: #232a38; padding: 2px 7px; border-radius: 99px; margin: 2px 4px 0 0; }
  .status { padding: 10px 20px; font-size: 12px; color: #9aa3b2; }
</style>
</head>
<body>
<header>
  <strong>Odysseia Local Index</strong>
  <input id="q" placeholder="Keyword...">
  <select id="channel"><option value="">All channels</option></select>
  <input id="tags" placeholder="Include tags (comma)">
  <select id="tagMode"><option value="and">AND</option><option value="or">OR</option></select>
  <input id="exclude" placeholder="Exclude tags (comma)">
  <label><input id="hasCard" type="checkbox"> Has card</label>
  <button id="go">Search</button>
</header>
<div class="status" id="status">Loading...</div>
<main id="grid"></main>
<script>
async function loadChannels() {
  const res = await fetch('/api/channels');
  const data = await res.json();
  const sel = document.getElementById('channel');
  for (const c of data.channels || []) {
    const opt = document.createElement('option');
    opt.value = c.channel_id;
    opt.textContent = `${c.name} (${c.thread_count})`;
    sel.appendChild(opt);
  }
}
async function search() {
  const p = new URLSearchParams();
  const q = document.getElementById('q').value.trim();
  const ch = document.getElementById('channel').value;
  const tags = document.getElementById('tags').value.trim();
  const ex = document.getElementById('exclude').value.trim();
  const mode = document.getElementById('tagMode').value;
  const card = document.getElementById('hasCard').checked;
  if (q) p.set('q', q);
  if (ch) p.set('channel_id', ch);
  if (tags) p.set('tags', tags);
  if (ex) p.set('exclude_tags', ex);
  p.set('tag_mode', mode);
  if (card) p.set('has_card', '1');
  const res = await fetch('/api/threads?' + p.toString());
  const data = await res.json();
  document.getElementById('status').textContent = `Total: ${data.total} | Schema: ${data.schema_kind} | Read-only offline mode`;
  const grid = document.getElementById('grid');
  grid.innerHTML = '';
  for (const item of data.items || []) {
    const el = document.createElement('div');
    el.className = 'card';
    const title = document.createElement('div');
    title.className = 'title';
    title.textContent = item.title || item.thread_id;
    const meta = document.createElement('div');
    meta.className = 'meta';
    meta.textContent = `#${item.thread_id} | ${item.author || ''} | ${item.created_at || ''}`;
    el.appendChild(title);
    el.appendChild(meta);
    for (const t of item.tags || []) {
      const sp = document.createElement('span');
      sp.className = 'tag';
      sp.textContent = t;
      el.appendChild(sp);
    }
    grid.appendChild(el);
  }
}
document.getElementById('go').onclick = search;
loadChannels().then(search);
</script>
</body>
</html>
"""


def _split_csv(val: str) -> list[str]:
    return [part.strip() for part in val.split(",") if part.strip()]


def make_handler(repo: LocalIndexRepository):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, payload: Any, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html: str, status: int = 200) -> None:
            body = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _resolve_asset(self, rel_raw: str) -> Path | None:
            try:
                target = resolve_under_data_root(unquote(rel_raw), repo.data_root)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                return None
            if not target.is_file():
                self._send_json({"error": "file not found"}, HTTPStatus.NOT_FOUND)
                return None
            return target

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/":
                self._send_html(_INDEX_HTML)
                return
            if path == "/api/health":
                self._send_json(repo.health())
                return
            if path == "/api/channels":
                self._send_json({"channels": repo.list_channels()})
                return
            if path == "/api/tags":
                limit = int((qs.get("limit") or ["200"])[0])
                self._send_json({"tags": repo.list_tags(limit=limit)})
                return
            if path == "/api/threads":
                result = repo.search_threads(
                    q=(qs.get("q") or [""])[0],
                    channel_id=(qs.get("channel_id") or [""])[0],
                    include_tags=_split_csv((qs.get("tags") or [""])[0]),
                    exclude_tags=_split_csv((qs.get("exclude_tags") or [""])[0]),
                    tag_mode=(qs.get("tag_mode") or ["and"])[0],
                    author=(qs.get("author") or [""])[0],
                    has_card=(qs.get("has_card") or ["0"])[0] in ("1", "true", "yes"),
                    page=int((qs.get("page") or ["1"])[0]),
                    page_size=int((qs.get("page_size") or ["24"])[0]),
                )
                self._send_json(result)
                return
            if path.startswith("/api/threads/"):
                tid = unquote(path[len("/api/threads/"):]).strip("/")
                detail = repo.get_thread_detail(tid)
                if detail is None:
                    self._send_json({"error": "thread not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(detail)
                return
            if path.startswith("/api/preview/"):
                target = self._resolve_asset(path[len("/api/preview/"):])
                if target is None:
                    return
                suffix = target.suffix.lower()
                if suffix == ".png":
                    card, note = parse_png_file(target)
                    self._send_json(
                        {
                            "kind": "png_card" if card else "png_image",
                            "note": note,
                            "summary": card_summary(card) if card else {},
                            "size": target.stat().st_size,
                        }
                    )
                    return
                if suffix == ".json":
                    try:
                        obj = json.loads(target.read_text(encoding="utf-8"))
                        self._send_json({"kind": "json", "data": obj, "size": target.stat().st_size})
                    except (OSError, json.JSONDecodeError) as exc:
                        self._send_json({"error": f"invalid json: {exc}"}, HTTPStatus.UNPROCESSABLE_ENTITY)
                    return
                if suffix in (".md", ".txt", ".yaml", ".yml"):
                    text = target.read_text(encoding="utf-8", errors="replace")[:200_000]
                    self._send_json({"kind": "text", "content": text, "size": target.stat().st_size})
                    return
                self._send_json({"kind": "binary", "size": target.stat().st_size})
                return
            if path.startswith("/api/download/"):
                target = self._resolve_asset(path[len("/api/download/"):])
                if target is None:
                    return
                ctype, _ = mimetypes.guess_type(target.name)
                data = target.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{target.name}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    return Handler


def create_server(repo: LocalIndexRepository, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(repo))
