#!/usr/bin/env python3
"""opencode2claude.py — сессии OpenCode (SQLite) → формат Claude Code JSONL.

Вход:  ~/.local/share/opencode/opencode.db — читается через URI mode=ro,
       чтобы не мешать живому WAL-писателю; при блокировке база копируется
       во временную папку вместе с wal/shm.
Выход: ~/brain/inbox-opencode/<slug-проекта>/<session-id>.jsonl — по файлу на
       сессию, ровно один уровень подпапок (так требует glob коннектора
       claude_code: base.glob("*/*.jsonl")).

Формат строк — ровно то, что парсит brain/connectors/claude_code.py:
  {"type": "custom-title", "customTitle": ...}   — первая строка, если есть title
  {"type": "user"|"assistant", "message": {"role": ..., "content": "<текст>"},
   "timestamp": "2026-10-27T09:50:12Z", "cwd": "...", "sessionId": "..."}

Правила (см. PLAN.md):
- текст реплики — только части part.data.type == "text", склеенные \\n-ом;
  reasoning/tool/step-start и прочий мусор не экспортируются;
- чистка user-текста повторяет clean_user_text коннектора (SKIP_PREFIXES,
  DROP_BLOCKS и т.д.) — двойная чистка безвредна, регэкспы идемпотентны;
- сессия без user-реплик не пишется (коннектор всё равно вернул бы []);
- дочерние сессии (parent_id, субагенты) пропускаются по умолчанию — аналог
  isSidechain; флаг --all включает их;
- идемпотентность: файл перезаписывается только при изменившемся sha256
  содержимого (состояние в state-файле). Нетронутые файлы сохраняют mtime —
  иначе вечный mtime ломает idle-гейт синхронизации мозга.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

DEFAULT_DB = "~/.local/share/opencode/opencode.db"
DEFAULT_OUT = "~/brain/inbox-opencode"
DEFAULT_STATE = "~/brain/tools/state-opencode.json"

# --- чистка user-текста: копия правил brain/connectors/claude_code.py ---
SKIP_PREFIXES = (
    "<task-notification>",
    "Another Claude session",
    "<local-command-stdout>",
    "<local-command-stderr>",
    "<local-command-caveat>",
    "Caveat: The messages below",
    "[Request interrupted",
)
DROP_BLOCKS = re.compile(r"<(system-reminder|command-message)>.*?</\1>", re.S)
UNWRAP_TAGS = re.compile(r"</?(?:command-name|command-args|pasted_content)[^>]*>")
IMAGE_LINES = re.compile(r"^\[Image[^\]\n]*\]\s*$", re.M)


def clean_user_text(text: str) -> str:
    if text.lstrip().startswith(SKIP_PREFIXES):
        return ""
    text = DROP_BLOCKS.sub("", text)
    text = UNWRAP_TAGS.sub("", text)
    text = IMAGE_LINES.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def ms_to_iso(ms: Optional[int]) -> str:
    """Миллисекунды epoch → ISO-строка вида 2026-10-27T09:50:12Z (формат brain.timeutil)."""
    if not ms:
        return ""
    return datetime.fromtimestamp(int(ms) // 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def join_text_parts(part_datas: list[dict]) -> str:
    return "\n".join(str(d.get("text") or "") for d in part_datas).strip()


def slugify(directory: str) -> str:
    """Путь проекта → одно имя папки (одноуровневый slug для glob коннектора)."""
    rel = directory
    home = str(Path.home())
    if rel.startswith(home):
        rel = rel[len(home):].lstrip("/")
    elif rel.startswith("~/"):
        rel = rel[2:]
    rel = rel.strip("/ ") or "home"
    slug = re.sub(r"[^A-Za-z0-9._\- ]+", "_", rel).replace(" ", "_").strip("_") or "home"
    if len(slug) > 60:
        digest = hashlib.sha1(rel.encode()).hexdigest()[:8]
        slug = slug[:60].rstrip("_") + "-" + digest
    return slug


def connect_ro(db_path: Path) -> sqlite3.Connection:
    """Read-only подключение; при блокировке живого WAL — работа на копии."""
    uri = f"file:{db_path}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.OperationalError as exc:
        if "locked" not in str(exc) and "busy" not in str(exc):
            raise
    tmp = Path(tempfile.mkdtemp(prefix="opencode2claude-"))
    for suffix in ("", "-wal", "-shm"):
        src = Path(str(db_path) + suffix)
        if src.exists():
            shutil.copy2(src, tmp / src.name)
    print(f"база заблокирована, работаю на копии: {tmp / db_path.name}", file=sys.stderr)
    conn = sqlite3.connect(f"file:{tmp / db_path.name}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def iter_sessions(conn: sqlite3.Connection, include_children: bool) -> Iterator[sqlite3.Row]:
    """Сессии в стабильном порядке; ORDER BY id даёт одинаковый порядок прогонов."""
    sql = "SELECT id, directory, title, parent_id, time_created FROM session"
    if not include_children:
        sql += " WHERE parent_id IS NULL"
    sql += " ORDER BY id"
    yield from conn.execute(sql)


def session_lines(conn: sqlite3.Connection, row: sqlite3.Row) -> tuple[list[str], int, bool]:
    """Строки JSONL одной сессии, число text-частей и признак наличия user-реплик.

    Порядок реплик: time_created, id (индекс message_session_time_created_id_idx);
    порядок частей внутри реплики: time_created, id (part_message_id_id_idx).
    """
    directory = row["directory"] or str(Path.home())
    lines: list[str] = []
    state = {"parts": 0, "user": False}

    title = (row["title"] or "").strip()
    if title:
        lines.append(json.dumps(
            {"type": "custom-title", "customTitle": title},
            ensure_ascii=False, sort_keys=True, separators=(",", ":")))

    sql = """
        SELECT m.id AS mid, m.time_created AS mts, m.data AS mdata,
               p.time_created AS pts, p.data AS pdata
        FROM message m
        LEFT JOIN part p ON p.message_id = m.id AND p.session_id = m.session_id
        WHERE m.session_id = ?
        ORDER BY m.time_created, m.id, p.time_created, p.id
    """

    def dump(obj: dict) -> str:
        return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    current = {"mid": None, "role": None, "ts": "", "cwd": "", "parts": []}

    def flush() -> None:
        if current["mid"] is None or current["role"] not in ("user", "assistant"):
            return
        text = join_text_parts(current["parts"])
        used = len(current["parts"])
        current["parts"] = []
        if not text:
            return
        if current["role"] == "user":
            text = clean_user_text(text)
        else:
            text = text.strip()
        if not text:
            return
        state["parts"] += used
        if current["role"] == "user":
            state["user"] = True
        lines.append(dump({
            "type": current["role"],
            "message": {"role": current["role"], "content": text},
            "timestamp": current["ts"], "cwd": current["cwd"], "sessionId": row["id"],
        }))

    for mid, mts, mdata, pts, pdata in conn.execute(sql, (row["id"],)):
        if mid != current["mid"]:
            flush()
            try:
                data = json.loads(mdata or "{}")
            except ValueError:
                data = {}
            current["mid"] = mid
            current["role"] = data.get("role")
            current["ts"] = ms_to_iso((data.get("time") or {}).get("created") or mts)
            current["cwd"] = (data.get("path") or {}).get("cwd") or directory
            current["parts"] = []
        if pdata:
            try:
                part = json.loads(pdata)
            except ValueError:
                part = {}
            if isinstance(part, dict) and part.get("type") == "text":
                current["parts"].append(part)
    flush()
    return lines, state["parts"], state["user"]


def write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(payload)
    os.replace(tmp, path)


def main() -> int:
    ap = argparse.ArgumentParser(description="OpenCode (SQLite) → Claude Code JSONL")
    ap.add_argument("--db", default=DEFAULT_DB, help="путь к opencode.db")
    ap.add_argument("--out", default=DEFAULT_OUT, help="корень выгрузки inbox-opencode")
    ap.add_argument("--state", default=DEFAULT_STATE, help="state-файл с хешами")
    ap.add_argument("--all", action="store_true",
                    help="включая дочерние сессии-субагенты (parent_id)")
    ap.add_argument("--force", action="store_true", help="перезаписать всё, игнорируя хеши")
    ap.add_argument("--limit", type=int, default=0, help="обработать не более N сессий (тест)")
    ap.add_argument("--quiet", action="store_true", help="без построчных сообщений")
    args = ap.parse_args()

    db_path = Path(args.db).expanduser()
    out_root = Path(args.out).expanduser()
    state_path = Path(args.state).expanduser()
    if not db_path.exists():
        print(f"нет базы: {db_path}", file=sys.stderr)
        return 1

    state: dict = {"version": 1, "sessions": {}}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text())
        except ValueError:
            print("state-файл повреждён, начинаю с нуля", file=sys.stderr)
    sessions_state: dict = state.setdefault("sessions", {})

    conn = connect_ro(db_path)
    stats = {"written": 0, "unchanged": 0, "empty": 0, "chars": 0, "parts": 0}
    seen_ids: set[str] = set()

    for i, row in enumerate(iter_sessions(conn, args.all)):
        if args.limit and i >= args.limit:
            break
        sid = row["id"]
        seen_ids.add(sid)
        lines, parts_used, has_user = session_lines(conn, row)
        if not has_user:
            stats["empty"] += 1
            continue
        slug_dir = out_root / slugify(row["directory"] or "")
        target = slug_dir / f"{sid}.jsonl"
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        prev = sessions_state.get(sid) or {}
        if not args.force and prev.get("hash") == digest and target.exists():
            stats["unchanged"] += 1
            continue
        # проект сменил папку → старый файл убираем, чтобы не плодить дубли
        old_path = prev.get("path")
        if old_path and old_path != str(target):
            old = Path(old_path).expanduser()
            if old.exists():
                old.unlink()
        write_bytes(target, payload)
        sessions_state[sid] = {"hash": digest, "path": str(target),
                               "lines": len(lines), "chars": len(payload)}
        stats["written"] += 1
        stats["chars"] += len(payload)
        stats["parts"] += parts_used
        if not args.quiet:
            print(f"  {sid[:14]}… → {target} ({len(lines)} строк, {parts_used} text-частей)")

    children = conn.execute(
        "SELECT COUNT(*) FROM session WHERE parent_id IS NOT NULL").fetchone()[0]
    conn.close()

    # исчезнувшие из базы сессии из state убираем — но не в тестовых прогонах с --limit
    if not args.limit:
        for gone in set(sessions_state) - seen_ids:
            sessions_state.pop(gone, None)

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    state["last_run"] = {**stats, "processed": len(seen_ids), "children_in_db": children,
                         "finished": now_iso}
    write_bytes(state_path, json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True).encode())

    print(f"итог: записано {stats['written']}, без изменений {stats['unchanged']}, "
          f"пустых пропущено {stats['empty']}, дочерних в базе {children}, "
          f"экспортировано {stats['chars']} символов")
    return 0


if __name__ == "__main__":
    sys.exit(main())
