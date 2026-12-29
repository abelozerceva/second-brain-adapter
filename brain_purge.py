#!/usr/bin/env python3
"""brain_purge.py — точечная чистка записей мозга (PLAN S4, фаза 1).

Зачем: мозг не умеет удалять записи по одной — файл-исключённого чата
конвертер удаляет, но запись с пересказом остаётся в базе (forget_files чистит
только file_state, штатный purge работает по проекту целиком). Этот скрипт
использует мозг как библиотеку (import brain.db) — код мозга не меняется.

Два режима:
1. Библиотека для конвертеров: purge_from_brain(source, ids, locations) —
   вызывается автоматически при исключении чатов (файл удалён → запись вычищена).
2. CLI для точечных случаев:
     python3 brain_purge.py --list                       # что импортировано
     python3 brain_purge.py delete <uuid> [<uuid…>]      # удалить по external_id
     python3 brain_purge.py delete --file <файл.jsonl>   # id = имя файла

Безопасность: удаляются только записи с source из нашей зоны
(claude_code, chatgpt), перед удалением показывается список, --yes отключает
подтверждение. Одновременная запись с sync безопасна (SQLite WAL, короткие
транзакции, timeout 30 c).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional

BRAIN_REPO = Path("~/AI_Projects/modern-second-brain").expanduser()
SOURCES = ("claude_code", "chatgpt")
OUR_SOURCES_SQL = "('claude_code', 'chatgpt')"


def open_brain():
    """(conn, cfg) мозга либо None с пояснением в stderr."""
    if not BRAIN_REPO.is_dir():
        print(f"нет репозитория мозга: {BRAIN_REPO}", file=sys.stderr)
        return None
    if str(BRAIN_REPO) not in sys.path:
        sys.path.insert(0, str(BRAIN_REPO))
    try:
        from brain import config as brain_config, db as brain_db
        cfg = brain_config.load()
        return brain_db.connect(cfg["db_path"]), cfg
    except Exception as exc:  # мозг сломан/недоступен — не роняем вызывающий прогон
        print(f"мозг недоступен, чистка пропущена ({exc})", file=sys.stderr)
        return None


def imported_ids(conn, source: str) -> dict[str, dict]:
    """external_id → {title, updated_at, location} для одного источника."""
    rows = conn.execute(
        "SELECT external_id, title, updated_at, location FROM records WHERE source=?",
        (source,)).fetchall()
    return {r["external_id"]: {"title": r["title"], "updated_at": r["updated_at"],
                               "location": r["location"]} for r in rows}


def find_records(conn, source: str, ids: list) -> dict:
    found = {}
    for ext in ids:
        row = conn.execute(
            "SELECT id, external_id, title, location, updated_at FROM records "
            "WHERE source=? AND external_id=?", (source, ext)).fetchone()
        if row:
            found[ext] = row
    return found


def purge_records(conn, source: str, ids: list, locations: tuple = ()) -> int:
    """Удалить записи (records + FTS) по external_id + их file_state. → число записей."""
    from brain import db as brain_db
    found = find_records(conn, source, ids)
    if found:
        brain_db.delete_records(conn, [r["id"] for r in found.values()])
    paths = {str(Path(loc).expanduser()) for loc in locations if loc}
    paths |= {r["location"] for r in found.values() if r["location"]}
    for p in paths:
        conn.execute("DELETE FROM file_state WHERE path = ?", (p,))
    conn.commit()
    return len(found)


def purge_from_brain(source: str, ids: list, locations: tuple = (),
                     quiet: bool = False) -> Optional[int]:
    """Точка входа конвертеров. → число удалённых записей, None — мозг недоступен."""
    if not ids:
        return 0
    opened = open_brain()
    if opened is None:
        return None
    conn, _cfg = opened
    try:
        n = purge_records(conn, source, ids, locations)
        if n and not quiet:
            print(f"чистка мозга: удалено записей {n} ({source})")
        return n
    finally:
        conn.close()


def _abs(loc: Optional[str]) -> Optional[str]:
    return str(Path(loc).expanduser()) if loc else None


def cmd_list(conn, source: Optional[str]) -> int:
    sql = ("SELECT source, external_id, title, updated_at FROM records "
           "WHERE source IN " + OUR_SOURCES_SQL)
    params: tuple = ()
    if source:
        sql = sql.replace(OUR_SOURCES_SQL, "(?)")
        params = (source,)
    rows = conn.execute(sql + " ORDER BY source, updated_at", params).fetchall()
    if not rows:
        print("записей нашей зоны в мозге нет (источники ещё не импортировали)")
        return 0
    print(f"записей: {len(rows)}")
    for r in rows:
        print(f"  {r['source']:<11} {r['external_id'][:12]:<13} "
              f"{(r['updated_at'] or '')[:10]}  {(r['title'] or '')[:48]}")
    return 0


def cmd_delete(conn, ids: list, files: list, source: Optional[str], yes: bool) -> int:
    targets = [(s, i) for i in ids for s in ([source] if source else SOURCES)]
    for f in files:
        p = Path(f).expanduser()
        targets.append(("claude_code", p.stem))
    if not targets:
        print("укажите id и/или --file", file=sys.stderr)
        return 1

    plan, missing = [], list(ids)
    for src, ext in targets:
        row = conn.execute(
            "SELECT id, source, external_id, title, location FROM records "
            "WHERE source=? AND external_id=?", (src, ext)).fetchone()
        if row:
            plan.append(row)
    if not plan:
        print("совпадений в мозге нет — удалять нечего")
        return 0

    print("будет удалено:")
    for r in plan:
        print(f"  {r['source']:<11} {r['external_id'][:12]:<13} {(r['title'] or '')[:48]}")
    if not yes:
        answer = input("Удалить? [y/N] ").strip().lower()
        if answer not in ("y", "yes", "д", "да"):
            print("отменено")
            return 0

    from brain import db as brain_db
    brain_db.delete_records(conn, [r["id"] for r in plan])
    for r in plan:
        loc = _abs(r["location"])
        if loc:
            conn.execute("DELETE FROM file_state WHERE path = ?", (loc,))
    conn.commit()
    print(f"удалено записей: {len(plan)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Точечная чистка записей мозга")
    ap.add_argument("command", nargs="?", choices=["list", "delete"], default="list")
    ap.add_argument("--list", action="store_true", help="то же, что команда list")
    ap.add_argument("ids", nargs="*", help="external_id (uuid чата / id сессии)")
    ap.add_argument("--source", help="source записи (claude_code, chatgpt); "
                                     "по умолчанию ищем по всем нашим")
    ap.add_argument("--file", nargs="*", help="jsonl-файлы: id = имя без расширения, "
                                              "source=claude_code")
    ap.add_argument("--yes", action="store_true", help="без подтверждения удаления")
    args = ap.parse_args()
    if args.list:
        args.command = "list"

    opened = open_brain()
    if opened is None:
        return 1
    conn, _cfg = opened
    try:
        if args.command == "list":
            return cmd_list(conn, args.source)
        return cmd_delete(conn, args.ids, args.file or [], args.source, args.yes)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
