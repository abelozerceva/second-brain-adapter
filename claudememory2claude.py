#!/usr/bin/env python3
"""claudememory2claude.py — память claude.ai → формат Claude Code JSONL.

Два входных формата (PLAN п. 3.3a + поправка S3-2026-12-29):

1. Папка md-файлов claude-memory-* (первый экспорт): profile.md, preferences.md,
   projects/, areas/, people/, topics/. Каждый файл → синтетическая «сессия».

2. memories/*.json из официальной выгрузки чатов (inbox-raw/claude-chats/):
   {"conversations_memory": str, "project_memories": {uuid: str},
    "memory_files": [{"path", "content"}], "account_uuid"}.
   - conversations_memory → сессия "conversations-memory";
   - project_memories → сессии "project_<uuid>" (title — имя проекта из
     соседнего projects/*.json, файлы проектов только как справочник имён);
   - memory_files → те же slug'и, что у md-канала (slugify_rel(path)) —
     контент схлопывается с уже импортированным без дублей: один external_id,
     версии побеждает более свежий источник.

Формат строк — ровно то, что парсит brain/connectors/claude_code.py:
  {"type": "custom-title", "customTitle": ...}
  {"type": "user", "message": {"role": "user", "content": "<текст>"},
   "timestamp": "...Z", "cwd": "...", "sessionId": "<slug>"}

Решения:
- память — факты о пользователе → текст идёт одной user-репликой (коннектор
  пропускает сессии без user-реплик);
- фронтматтер name: → customTitle (нет — имя файла); description: → первая
  строка текста; у devices.md два фронтматтера подряд — склеиваются,
  поздний ключ побеждает;
- external_id = slug относительного пути (юникодный, кэш-стабильный):
  projects/Творческий партнер/overview.md → projects_Творческий_партнер_overview;
- при нескольких входных папках/файлах побеждает более свежий (mtime);
- идемпотентность: перезапись только при изменившемся содержимом; хеш по
  title+тексту БЕЗ mtime (копирование папки не вызывает перезапись, mtime
  не ломает idle-гейт синхронизации мозга);
- исчезнувшие файлы по умолчанию только считаются устаревшими; --prune удаляет.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

DEFAULT_INPUTS = ("~/brain/inbox", "~/brain/inbox-raw")
INPUT_GLOB = "claude-memory-*"
DEFAULT_OUT = "~/brain/inbox-claude-web"
DEFAULT_STATE = "~/brain/tools/state-claudememory.json"
DEFAULT_GROUP = "memory"
DEFAULT_CWD = "~/brain/claude-memory"
TS_FMT = "%Y-%m-%dT%H:%M:%SZ"


def canonical_sha(obj) -> str:
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def epoch_to_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime(TS_FMT)


def split_frontmatter(text: str) -> tuple[dict, str]:
    """(метаданные, тело). Фронтматтеры могут идти подряд — склеиваем, поздний ключ побеждает."""
    meta: dict = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines) and lines[i].strip() == "---":
        i += 1
        while i < len(lines) and lines[i].strip() != "---":
            m = re.match(r"^([\w-]+)\s*:\s*(.*)$", lines[i])
            if m:
                value = m.group(2).strip().strip('"').strip("'").strip()
                if value:
                    meta[m.group(1)] = value
            i += 1
        if i < len(lines):
            i += 1  # закрывающая ---
        while i < len(lines) and lines[i].strip() == "":
            i += 1
    body = "\n".join(lines[i:]).strip() if i else text.strip()
    return meta, body


def slugify_rel(rel: str) -> str:
    """Относительный путь → стабильное имя файла без расширения."""
    stem = rel[:-3] if rel.lower().endswith(".md") else rel
    slug = re.sub(r"[^\w.-]+", "_", stem, flags=re.UNICODE).strip("_") or "file"
    if len(slug) > 60:
        digest = hashlib.sha1(rel.encode()).hexdigest()[:8]
        slug = slug[:60].rstrip("_") + "-" + digest
    return slug


def dump(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def md_from_text(content: str, stem: str) -> Optional[tuple[str, str]]:
    """(title, text) из содержимого md — единая логика для файла и memory_files."""
    meta, body = split_frontmatter(content)
    title = meta.get("name") or stem
    text = body
    if meta.get("description"):
        text = f"{meta['description']}\n\n{body}" if body else meta["description"]
    if not text.strip():
        return None
    return title, text


def collect_virtual(inputs: list) -> dict:
    """slug → {title, text, ts, source}; более свежий источник побеждает."""
    staged: list[tuple[float, str, dict]] = []  # (mtime, slug, entry)

    # --- md-папки claude-memory-* ---
    for raw in inputs:
        base = Path(raw).expanduser()
        roots = sorted(base.glob(INPUT_GLOB)) if base.is_dir() and not base.name.startswith("claude-memory-") else [base]
        for root in roots:
            if not root.is_dir():
                continue
            for path in sorted(root.rglob("*.md")):
                if path.name.startswith("."):
                    continue
                rel = path.relative_to(root).as_posix()
                try:
                    built = md_from_text(path.read_text(encoding="utf-8", errors="replace"), path.stem)
                except OSError as exc:
                    print(f"  чтение не удалось {path}: {exc}", file=sys.stderr)
                    continue
                if built is None:
                    continue
                mtime = path.stat().st_mtime
                staged.append((mtime, slugify_rel(rel),
                               {"title": built[0], "text": built[1],
                                "ts": epoch_to_iso(mtime), "source": f"md:{rel}"}))

    # --- memories/*.json из выгрузки чатов ---
    for raw in inputs:
        base = Path(raw).expanduser()
        if not base.is_dir():
            continue
        for jpath in sorted(base.rglob("memories/*.json"), key=lambda p: p.stat().st_mtime):
            try:
                data = json.loads(jpath.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                print(f"  пропуск {jpath}: {exc}", file=sys.stderr)
                continue
            if not isinstance(data, dict):
                continue
            ts = epoch_to_iso(jpath.stat().st_mtime)
            mtime = jpath.stat().st_mtime
            names: dict = {}
            for pj in sorted(jpath.parent.parent.glob("projects/*.json")):
                try:
                    proj = json.loads(pj.read_text(encoding="utf-8"))
                    if isinstance(proj, dict) and proj.get("uuid"):
                        names[str(proj["uuid"])] = str(proj.get("name") or "").strip()
                except (OSError, ValueError):
                    continue
            conv = data.get("conversations_memory")
            if isinstance(conv, str) and conv.strip():
                staged.append((mtime, "conversations-memory",
                               {"title": "Claude memory: разговоры", "text": conv.strip(),
                                "ts": ts, "source": f"json:{jpath.name}"}))
            for puuid, ptext in (data.get("project_memories") or {}).items():
                if not isinstance(ptext, str) or not ptext.strip():
                    continue
                pname = names.get(str(puuid)) or f"проект {str(puuid)[:8]}"
                staged.append((mtime, f"project_{puuid}",
                               {"title": f"Claude memory: {pname}", "text": ptext.strip(),
                                "ts": ts, "source": f"json:{jpath.name}"}))
            for entry in (data.get("memory_files") or []):
                if not isinstance(entry, dict):
                    continue
                rel = str(entry.get("path") or "").lstrip("/")
                content = entry.get("content")
                if not rel or not isinstance(content, str):
                    continue
                built = md_from_text(content, Path(rel).stem)
                if built is None:
                    continue
                staged.append((mtime, slugify_rel(rel),
                               {"title": built[0], "text": built[1],
                                "ts": ts, "source": f"json:{jpath.name}:{rel}"}))

    virtual: dict[str, dict] = {}
    for mtime, slug, entry in sorted(staged, key=lambda x: x[0]):  # поздний mtime побеждает
        virtual[slug] = entry
    return virtual


def write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(payload)
    os.replace(tmp, path)


def main() -> int:
    ap = argparse.ArgumentParser(description="Память claude.ai (md и memories/*.json) → Claude Code JSONL")
    ap.add_argument("--in", dest="inputs", nargs="*", default=list(DEFAULT_INPUTS),
                    help="папки с claude-memory-* и memories/*.json (по умолчанию inbox и inbox-raw)")
    ap.add_argument("--out", default=DEFAULT_OUT, help="корень выгрузки inbox-claude-web")
    ap.add_argument("--state", default=DEFAULT_STATE, help="state-файл с хешами")
    ap.add_argument("--group", default=DEFAULT_GROUP, help="подпапка под --out")
    ap.add_argument("--cwd", default=DEFAULT_CWD, help="синтетический cwd в строках JSONL")
    ap.add_argument("--force", action="store_true", help="перезаписать всё, игнорируя хеши")
    ap.add_argument("--prune", action="store_true",
                    help="удалить выходы файлов, которых нет в текущей выгрузке")
    ap.add_argument("--limit", type=int, default=0, help="не более N сессий (тест)")
    ap.add_argument("--quiet", action="store_true", help="без пофайловых сообщений")
    args = ap.parse_args()

    group_dir = Path(args.out).expanduser() / args.group
    state_path = Path(args.state).expanduser()
    cwd = str(Path(args.cwd).expanduser())

    state: dict = {"version": 1, "files": {}}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text())
        except ValueError:
            print("state-файл повреждён, начинаю с нуля", file=sys.stderr)
    files_state: dict = state.setdefault("files", {})

    virtual = collect_virtual(args.inputs)
    stats: Counter = Counter()
    written = unchanged = 0
    seen_slugs: set[str] = set()

    for slug in sorted(virtual):
        if args.limit and len(seen_slugs) >= args.limit:
            break
        seen_slugs.add(slug)
        entry = virtual[slug]
        target = group_dir / f"{slug}.jsonl"
        payload = ("\n".join([
            dump({"type": "custom-title", "customTitle": entry["title"]}),
            dump({
                "type": "user",
                "message": {"role": "user", "content": entry["text"]},
                "timestamp": entry["ts"],
                "cwd": cwd, "sessionId": slug,
            }),
        ]) + "\n").encode("utf-8")
        # хеш содержимого без mtime: копирование папки не должно вызывать перезапись
        digest = canonical_sha({"slug": slug, "title": entry["title"], "text": entry["text"]})
        prev = files_state.get(slug) or {}
        if not args.force and prev.get("hash") == digest and target.exists():
            unchanged += 1
            continue
        old_path = prev.get("path")
        if old_path and old_path != str(target):
            old = Path(old_path).expanduser()
            if old.exists():
                old.unlink()
        write_bytes(target, payload)
        files_state[slug] = {"hash": digest, "path": str(target), "source": entry["source"],
                             "title": entry["title"], "chars": len(payload)}
        written += 1
        stats["chars"] += len(payload)
        if not args.quiet:
            print(f"  {entry['source']} → {target} ({len(payload)} байт)")

    stale = sorted(set(files_state) - seen_slugs)
    if stale and args.prune and not args.limit:
        for slug in stale:
            gone = Path(files_state[slug].get("path") or "").expanduser()
            if gone.exists():
                gone.unlink()
            files_state.pop(slug, None)
    elif stale:
        print(f"  предупреждение: {len(stale)} файлов из state нет в выгрузке "
              f"(удалить вручную: --prune): {', '.join(stale[:5])}{'…' if len(stale) > 5 else ''}",
              file=sys.stderr)

    now_iso = datetime.now(timezone.utc).strftime(TS_FMT)
    state["output"] = {"group": args.group, "cwd": cwd, "path": str(group_dir)}
    state["last_run"] = {
        "finished": now_iso, "found": len(virtual), "written": written,
        "unchanged": unchanged, "empty": stats["empty"], "stale": stale,
        "chars": stats["chars"],
    }
    write_bytes(state_path, json.dumps(state, ensure_ascii=False, indent=1,
                                       sort_keys=True).encode())

    print(f"итог: сессий {len(virtual)}, записано {written}, без изменений {unchanged}, "
          f"устаревших {len(stale)}, {stats['chars']} символов")
    return 0


if __name__ == "__main__":
    sys.exit(main())
