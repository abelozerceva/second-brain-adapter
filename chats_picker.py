#!/usr/bin/env python3
"""chats_picker.py — браузерный выбор исключаемых чатов (PLAN п. S3/R7).

Поднимает локальную страницу (stdlib http.server на 127.0.0.1) и открывает её
в браузере: чаты claude.ai и Qwen списком, у каждого чекбокс «игнорировать»,
поиск по заголовку, «отметить/снять видимые». Кнопка «Сохранить» пишет файлы
исключений и гасит сервер. Файлы при каждом прогоне читают конвертеры
(--exclude); их можно править и руками.

Хранитель истины — текстовые файлы (uuid с префиксом от 8 символов или
t:подстрока заголовка, строки с # — комментарии):
  ~/brain/tools/claude-exclude.txt
  ~/brain/tools/qwen-exclude.txt

Мозг не умеет удалять записи по-чатово после импорта (только по проекту),
поэтому отбирайте чаты ДО включения sync (шаг 6) — файлы исключённых
конвертер удалит сам при следующем прогоне.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from brain_purge import imported_ids, open_brain
from claudeweb2claude import (DEFAULT_EXCLUDE as CLAUDE_EX, DEFAULT_INPUTS as CLAUDE_IN,
                              canonical_sha, iso_z, iter_sources, load_excludes)
from qwen2chatgpt import (DEFAULT_EXCLUDE as QWEN_EX, DEFAULT_INPUTS as QWEN_IN,
                          INPUT_GLOB as QWEN_GLOB, load_export as qwen_load)

CLAUDE_STATE = "~/brain/tools/state-claudeweb.json"
QWEN_STATE = "~/brain/tools/state-qwen.json"

PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<title>Исключаемые чаты — second brain adapter</title>
<style>
 body{font-family:-apple-system,sans-serif;margin:0;background:#f5f5f7;color:#1d1d1f}
 header{position:sticky;top:0;background:#fff;border-bottom:1px solid #ddd;padding:10px 16px;display:flex;gap:10px;align-items:center;flex-wrap:wrap;z-index:1}
 h1{font-size:16px;margin:0}
 input#q{flex:1;min-width:200px;padding:6px 10px;border:1px solid #ccc;border-radius:8px;font-size:14px}
 button{padding:6px 12px;border:1px solid #ccc;border-radius:8px;background:#fff;font-size:13px;cursor:pointer}
 button.primary{background:#0a84ff;color:#fff;border-color:#0a84ff}
 #count{font-size:13px;color:#666}
 main{max-width:900px;margin:12px auto;padding:0 16px 40px}
 h2{font-size:14px;margin:18px 0 6px;color:#555}
 label.row{display:flex;gap:10px;align-items:baseline;padding:7px 10px;background:#fff;border:1px solid #e3e3e3;border-radius:8px;margin-bottom:4px;cursor:pointer}
 label.row input{transform:scale(1.2)}
 .date{color:#888;font-size:12px;white-space:nowrap}
 .meta{color:#999;font-size:12px;margin-left:auto;white-space:nowrap}
 .title{font-size:14px}
 .badge{font-size:11px;padding:1px 6px;border-radius:6px;white-space:nowrap}
 .badge.new{background:#e8f0fe;color:#0a84ff}
 .badge.brain{background:#e6f6e9;color:#1a7f37}
 #saved{color:#080;font-size:13px;font-weight:600}
</style></head><body>
<header>
 <h1>Чаты для второго мозга</h1>
 <input id="q" placeholder="поиск по заголовку…">
 <button onclick="setAll(true)">Отметить видимые</button>
 <button onclick="setAll(false)">Снять видимые</button>
 <span id="count"></span>
 <button class="primary" onclick="save()">Сохранить</button>
 <span id="saved"></span>
</header>
<main id="list"></main>
<script>
const DATA = __DATA__;
const sel = new Map(DATA.items.map(i => [i.key, i.excluded]));
const rows = [];
function esc(s){return (s||"").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]))}
function render(){
  const q = document.getElementById("q").value.trim().toLowerCase();
  const main = document.getElementById("list"); main.innerHTML = ""; rows.length = 0;
  for (const src of ["claude","qwen"]){
    const items = DATA.items.filter(i => i.source===src && (!q || (i.title||"").toLowerCase().includes(q)));
    if (!items.length) continue;
    const h = document.createElement("h2");
    h.textContent = (src==="claude"?"claude.ai":"Qwen") + " — " + items.length + " чатов";
    main.appendChild(h);
    for (const i of items){
      const label = document.createElement("label"); label.className="row";
      label.innerHTML = `<input type="checkbox" ${sel.get(i.key)?"checked":""}>
        <span class="date">${i.date}</span>
        ${i.new?'<span class="badge new">новый</span>':""}${i.in_brain?'<span class="badge brain">в мозге</span>':""}
        <span class="title">${esc(i.title)||"(без заголовка)"}</span>
        <span class="meta">${i.n} сообщ. · ${i.chars} симв. · ${i.id.slice(0,8)}</span>`;
      label.querySelector("input").onchange = e => { sel.set(i.key, e.target.checked); counters(); };
      main.appendChild(label); rows.push([i, label.querySelector("input")]);
    }
  }
  counters();
}
function counters(){
  const on = [...sel.values()].filter(Boolean).length;
  const nn = DATA.items.filter(i => i.new).length;
  document.getElementById("count").textContent =
    `исключено ${on} из ${sel.size}` + (nn ? ` · новых ${nn}` : "");
}
function setAll(v){
  const q = document.getElementById("q").value.trim().toLowerCase();
  for (const [i, box] of rows){
    if (q && !(i.title||"").toLowerCase().includes(q)) continue;
    sel.set(i.key, v); box.checked = v;
  }
  counters();
}
async function save(){
  const body = {claude:[], qwen:[]};
  for (const [k,v] of sel) if (v){ const [src,id] = k.split("|"); body[src].push(id); }
  const r = await fetch("/save", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify(body)});
  document.getElementById("saved").textContent = r.ok ? "Сохранено — можно закрыть вкладку" : "ошибка сохранения";
  if (r.ok) setTimeout(()=>{document.getElementById("saved").textContent += " (сервер остановлен)";}, 400);
}
document.getElementById("q").oninput = render;
render();
</script></body></html>"""


def qwen_sizes(chat: dict) -> tuple[int, int]:
    msgs = ((chat.get("chat") or {}).get("history") or {}).get("messages") or {}
    chars = 0
    for m in msgs.values():
        if not isinstance(m, dict):
            continue
        if m.get("role") == "user":
            chars += len(str(m.get("content") or ""))
        else:
            for it in (m.get("content_list") or []):
                if isinstance(it, dict) and it.get("phase") == "answer":
                    chars += len(str(it.get("content") or ""))
    return len(msgs), chars


def matches(uuid: str, title: str, rules: list[tuple[str, str]]) -> bool:
    uuid, title = uuid.lower(), (title or "").lower()
    for kind, token in rules:
        if kind == "title":
            if token and token in title:
                return True
        elif uuid.startswith(token):
            return True
    return False


def collect_items(args) -> list[dict]:
    items: list[dict] = []

    # claude: склейка версий, как в конвертере
    cand: dict = {}
    for label, chats in iter_sources(args.claude_in):
        for chat in chats:
            if not (isinstance(chat, dict) and chat.get("uuid")
                    and isinstance(chat.get("chat_messages"), list)):
                continue
            key = (iso_z(chat.get("updated_at")) or "", canonical_sha(chat))
            prev = cand.get(str(chat["uuid"]))
            if prev is None or key > prev[0]:
                cand[str(chat["uuid"])] = (key, chat)
    for uuid, (_, chat) in cand.items():
        msgs = [m for m in chat["chat_messages"] if isinstance(m, dict)]
        items.append({"source": "claude", "id": uuid,
                      "title": str(chat.get("name") or "").strip(),
                      "date": (iso_z(chat.get("created_at")) or "?")[:10],
                      "n": len(msgs),
                      "chars": sum(len(str(m.get("text") or "")) for m in msgs)})

    # qwen: свежайшая версия по max(updated_at, hash)
    qbest: dict = {}
    for root in args.qwen_in:
        for p in sorted(Path(root).expanduser().rglob(QWEN_GLOB)):
            try:
                chats = qwen_load(p)
            except (OSError, ValueError):
                continue
            for chat in chats:
                if not isinstance(chat, dict) or not chat.get("id"):
                    continue
                key = (chat.get("updated_at") or 0, canonical_sha(chat))
                prev = qbest.get(str(chat["id"]))
                if prev is None or key > prev[0]:
                    qbest[str(chat["id"])] = (key, chat)
    for cid, (_, chat) in qbest.items():
        n, chars = qwen_sizes(chat)
        created = chat.get("created_at")
        date = (datetime.fromtimestamp(created, tz=timezone.utc).strftime("%Y-%m-%d")
                if isinstance(created, (int, float)) else "?")
        items.append({"source": "qwen", "id": cid,
                      "title": str(chat.get("title") or "").strip(),
                      "date": date, "n": n, "chars": chars})

    items.sort(key=lambda i: (i["source"], i["date"], i["id"]))
    return items


def write_exclude(path: Path, ids: list, label: str) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# Исключённые чаты {label} — пишет chats_picker.py, можно править руками.",
        "# Формат: uuid (можно префикс от 8 символов) или t:подстрока заголовка.",
        "# Строки с # — комментарии. Пустой список = импортировать все чаты.",
        "",
    ]
    lines += sorted(set(ids)) + [""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return len(set(ids))


class Handler(BaseHTTPRequestHandler):
    entries: list = []
    out: dict = {}

    def _send(self, code: int, blob: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def do_GET(self):
        if self.path != "/":
            self.send_error(404)
            return
        page = PAGE.replace("__DATA__", json.dumps({"items": Handler.entries}, ensure_ascii=False))
        self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

    def do_POST(self):
        if self.path != "/save":
            self.send_error(404)
            return
        n = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            self._send(400, b'{"ok":false}', "application/json")
            return
        report = {src: write_exclude(path, payload.get(src) or [], src)
                  for src, path in Handler.out.items()}
        self._send(200, json.dumps({"ok": True, "written": report}).encode(), "application/json")
        threading.Timer(0.3, self.server.shutdown).start()  # сохранили — гасим сервер

    def log_message(self, *args):  # тишина в консоли
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description="Браузерный выбор исключаемых чатов")
    ap.add_argument("--claude-in", nargs="*", default=list(CLAUDE_IN),
                    help="папки с выгрузками claude.ai")
    ap.add_argument("--qwen-in", nargs="*", default=list(QWEN_IN),
                    help="папки с выгрузками Qwen")
    ap.add_argument("--claude-exclude", default=CLAUDE_EX)
    ap.add_argument("--qwen-exclude", default=QWEN_EX)
    ap.add_argument("--claude-state", default=CLAUDE_STATE,
                    help="state конвертера claude — источник метки «новый»")
    ap.add_argument("--qwen-state", default=QWEN_STATE,
                    help="state конвертера qwen — источник метки «новый»")
    ap.add_argument("--port", type=int, default=0, help="0 — свободный порт автоматически")
    ap.add_argument("--no-browser", action="store_true", help="не открывать браузер")
    args = ap.parse_args()

    items = collect_items(args)
    if not items:
        print("чаты не найдены", file=sys.stderr)
        return 1
    rules_c = load_excludes(Path(args.claude_exclude).expanduser())
    rules_q = load_excludes(Path(args.qwen_exclude).expanduser())

    def state_ids(path: str) -> set:
        try:
            return set(json.loads(Path(path).expanduser().read_text()).get("chats", {}))
        except (OSError, ValueError):
            return set()

    seen = {"claude": state_ids(args.claude_state), "qwen": state_ids(args.qwen_state)}
    in_brain = {"claude": set(), "qwen": set()}
    opened = open_brain()
    if opened:
        conn, _cfg = opened
        try:
            in_brain["claude"] = set(imported_ids(conn, "claude_code"))
            in_brain["qwen"] = set(imported_ids(conn, "chatgpt"))
        finally:
            conn.close()
    for it in items:
        rules = rules_c if it["source"] == "claude" else rules_q
        it["excluded"] = matches(it["id"], it["title"], rules)
        it["new"] = it["id"] not in seen.get(it["source"], set())
        it["in_brain"] = it["id"] in in_brain.get(it["source"], set())
        it["key"] = f'{it["source"]}|{it["id"]}'

    Handler.entries = items
    Handler.out = {"claude": Path(args.claude_exclude).expanduser(),
                   "qwen": Path(args.qwen_exclude).expanduser()}
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    excl = sum(1 for i in items if i["excluded"])
    print(f"чатов: {len(items)} (уже исключено {excl})", flush=True)
    print(f"страница: {url}", flush=True)
    print("Кнопка «Сохранить» запишет файлы исключений и остановит сервер.", flush=True)
    if not args.no_browser:
        threading.Timer(0.3, webbrowser.open, (url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    print("готово")
    return 0


if __name__ == "__main__":
    sys.exit(main())
