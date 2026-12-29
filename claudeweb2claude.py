#!/usr/bin/env python3
"""claudeweb2claude.py — экспорт чатов claude.ai → формат Claude Code JSONL.

Вход:  ~/brain/inbox-raw/ — *.zip (внутри ищем conversations(-N).json по регэкспу
       коннектора) или голые conversations*.json. Поиск рекурсивный (подпапки
       вроде claude-chats/ и processed/ просматриваются сами).
       Распаковка в памяти; несколько экспортов склеиваются по uuid чата —
       побеждает самая свежая версия (max по updated_at, при равенстве — по хешу).
       Файл, не похожий на экспорт claude.ai (например, будущий zip ChatGPT с тем
       же именем conversations.json), молча пропускается с пометкой в stderr.
Выход: ~/brain/inbox-claude-web/web/<chat-uuid>.jsonl — по файлу на чат, ровно
       один уровень подпапок (так требует glob коннектора: base.glob("*/*.jsonl")).

Формат строк — ровно то, что парсит brain/connectors/claude_code.py:
  {"type": "custom-title", "customTitle": ...}   — первая строка, если есть name
  {"type": "user"|"assistant", "message": {"role": ..., "content": "<текст>"},
   "timestamp": "2026-10-27T09:50:12Z", "cwd": "...", "sessionId": "..."}
sender экспорта маппится human→user, assistant→assistant; прочие sender'ы
(например system) пропускаются. cwd синтетический (~/brain/claude-web) —
так в панели появляется отдельный «проект» claude-web.

Правила (см. PLAN.md п. 2.4, 3.3):
- у сообщений экспорта текст в поле text; если оно пусто, берём text-блоки из
  content (thinking/tool_use и прочие блоки отбрасываем — счётчики в state);
- чистка user-текста повторяет clean_user_text коннектора — двойная чистка
  безвредна, регэкспы идемпотентны;
- чат без user-реплики с текстом не пишется (коннектор всё равно вернул бы []);
- детерминизм: чаты сортируются по uuid, реплики по (created_at, uuid), вывод —
  json.dumps(sort_keys=True) → байт-стабильный результат между прогонами;
- идемпотентность: файл перезаписывается только при изменившемся sha256
  (state в ~/brain/tools/state-claudeweb.json). Нетронутые файлы сохраняют
  mtime — иначе вечный mtime ломает idle-гейт синхронизации мозга.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

try:
    from brain_purge import purge_from_brain
except ImportError:  # чистка мозга — опция; без brain_purge рядом конвертер работает
    purge_from_brain = None

DEFAULT_INPUTS = ("~/brain/inbox-raw",)  # processed/ и подпапки ищутся рекурсивно
DEFAULT_OUT = "~/brain/inbox-claude-web"
DEFAULT_STATE = "~/brain/tools/state-claudeweb.json"
DEFAULT_GROUP = "web"
DEFAULT_CWD = "~/brain/claude-web"
CONVERSATIONS_RE = re.compile(r"(^|/)conversations(-\d+)?\.json$")
TS_FMT = "%Y-%m-%dT%H:%M:%SZ"

SENDER_MAP = {"human": "user", "assistant": "assistant"}
DEFAULT_EXCLUDE = "~/brain/tools/claude-exclude.txt"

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


def canonical_sha(obj) -> str:
    """Стабильный хеш произвольного JSON-объекта (для склейки версий чатов)."""
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def iso_z(value) -> str:
    """ISO-строка или epoch → '2026-10-27T09:50:12Z'; '' если не разобрать."""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc).strftime(TS_FMT)
    s = re.sub(r"\.\d+", "", str(value).strip()).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime(TS_FMT)


def load_json_bytes(blob: bytes, label: str) -> list:
    try:
        data = json.loads(blob.decode("utf-8", errors="strict"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"{label}: не JSON — {exc}") from exc
    if isinstance(data, dict):
        data = data.get("conversations")
    if not isinstance(data, list):
        raise ValueError(f"{label}: ожидался список чатов, получено {type(data).__name__}")
    return data


def looks_like_claude(chats: list) -> bool:
    """Отсекаем чужие экспорты с тем же именем файла (например, ChatGPT)."""
    for chat in chats:
        if isinstance(chat, dict) and isinstance(chat.get("chat_messages"), list) and chat.get("uuid"):
            return True
    return False


def iter_sources(inputs: list) -> Iterator[tuple[str, list]]:
    """(метка, список чатов) из каждого файла-экспорта; zip читается из памяти."""
    for raw in inputs:
        path = Path(raw).expanduser()
        targets: list[Path]
        if path.is_dir():
            targets = sorted(path.rglob("*.zip")) + sorted(path.rglob("conversations*.json"))
        elif path.exists():
            targets = [path]
        else:
            print(f"  нет входа: {path}", file=sys.stderr)
            continue
        for src in targets:
            if src.suffix.lower() == ".zip":
                try:
                    with zipfile.ZipFile(src) as zf:
                        names = [n for n in zf.namelist()
                                 if CONVERSATIONS_RE.search(n.replace(os.sep, "/"))]
                        blobs = [(n, zf.read(n)) for n in names]
                except (OSError, zipfile.BadZipFile, ValueError) as exc:
                    print(f"  пропуск {src}: {exc}", file=sys.stderr)
                    continue
                for name, blob in blobs:
                    label = f"{src.name}!{name}"
                    yield label, load_json_bytes(blob, label)
            elif src.suffix.lower() == ".json":
                yield f"{src}", load_json_bytes(src.read_bytes(), str(src))
            else:
                continue


def message_text(msg: dict, dropped: Counter) -> tuple[str, str]:
    """(текст, откуда) из реплики экспорта; не-text блоки считаем в dropped."""
    text = msg.get("text")
    text = text if isinstance(text, str) else ""
    block_parts: list[str] = []
    blocks = msg.get("content")
    if isinstance(blocks, list):
        for b in blocks:
            if not isinstance(b, dict):
                continue
            btype, btext = b.get("type"), b.get("text")
            if btype == "text" and isinstance(btext, str) and btext.strip():
                block_parts.append(btext)
            elif btype:
                dropped[btype] += 1
    if text.strip():
        return text.strip(), "text"
    joined = "\n".join(block_parts).strip()
    if joined:
        return joined, "content"
    return "", ""


def load_excludes(path: Path) -> list[tuple[str, str]]:
    """Правила исключения: '#' — комментарий, 't:текст' — подстрока заголовка
    (без учёта регистра), остальное — префикс uuid чата (рекомендуется ≥8 симв.)."""
    rules: list[tuple[str, str]] = []
    if not path.exists():
        return rules
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("t:"):
            rules.append(("title", line[2:].strip().lower()))
        else:
            rules.append(("uuid", line.lower()))
    return rules


def is_excluded(chat: dict, rules: list[tuple[str, str]]) -> bool:
    uuid = str(chat.get("uuid") or "").lower()
    title = str(chat.get("name") or "").lower()
    for kind, token in rules:
        if kind == "title":
            if token and token in title:
                return True
        elif uuid.startswith(token):
            return True
    return False


def dump(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def chat_lines(chat: dict, cwd: str, stats: dict) -> tuple[list[str], bool]:
    """Строки JSONL одного чата + признак наличия user-реплики с текстом."""
    lines: list[str] = []
    uuid = str(chat.get("uuid") or "")
    title = str(chat.get("name") or "").strip()
    if title:
        lines.append(dump({"type": "custom-title", "customTitle": title}))

    msgs = chat.get("chat_messages")
    if not isinstance(msgs, list):
        stats["skipped"]["нет chat_messages"] = stats["skipped"].get("нет chat_messages", 0) + 1
        return lines, False

    def sort_key(m: dict):
        return (iso_z(m.get("created_at")) or "9999", str(m.get("uuid")))

    has_user = False
    for msg in sorted((m for m in msgs if isinstance(m, dict)), key=sort_key):
        role = SENDER_MAP.get(str(msg.get("sender") or ""))
        if role is None:
            sender = str(msg.get("sender"))
            stats["senders"][sender] += 1
            continue
        text, src = message_text(msg, stats["dropped_blocks"])
        stats["text_from"][src] += 1
        if not text:
            stats["empty_messages"] += 1
            continue
        if role == "user":
            text = clean_user_text(text)
        else:
            text = text.strip()
        if not text:
            stats["empty_messages"] += 1
            continue
        if role == "user":
            has_user = True
        ts = iso_z(msg.get("created_at")) or iso_z(msg.get("updated_at"))
        lines.append(dump({
            "type": role,
            "message": {"role": role, "content": text},
            "timestamp": ts, "cwd": cwd, "sessionId": uuid,
        }))
    return lines, has_user


def write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(payload)
    os.replace(tmp, path)


def main() -> int:
    ap = argparse.ArgumentParser(description="Экспорт claude.ai → Claude Code JSONL")
    ap.add_argument("--in", dest="inputs", nargs="*", default=list(DEFAULT_INPUTS),
                    help="папки/zip/json с экспортом (по умолчанию карман inbox-raw)")
    ap.add_argument("--out", default=DEFAULT_OUT, help="корень выгрузки inbox-claude-web")
    ap.add_argument("--state", default=DEFAULT_STATE, help="state-файл с хешами")
    ap.add_argument("--group", default=DEFAULT_GROUP, help="подпапка под --out")
    ap.add_argument("--cwd", default=DEFAULT_CWD, help="синтетический cwd в строках JSONL")
    ap.add_argument("--force", action="store_true", help="перезаписать всё, игнорируя хеши")
    ap.add_argument("--prune", action="store_true",
                    help="удалить файлы чатов, которых нет в текущих экспортах")
    ap.add_argument("--exclude", default=DEFAULT_EXCLUDE,
                    help="файл исключений (uuid или t:подстрока заголовка)")
    ap.add_argument("--list", action="store_true",
                    help="показать таблицу чатов и выйти, ничего не писать")
    ap.add_argument("--limit", type=int, default=0, help="не более N чатов (тест)")
    ap.add_argument("--quiet", action="store_true", help="без початовых сообщений")
    args = ap.parse_args()

    out_root = Path(args.out).expanduser()
    group_dir = out_root / args.group
    state_path = Path(args.state).expanduser()
    cwd = str(Path(args.cwd).expanduser())

    state: dict = {"version": 1, "chats": {}}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text())
        except ValueError:
            print("state-файл повреждён, начинаю с нуля", file=sys.stderr)
    chats_state: dict = state.setdefault("chats", {})
    rules = load_excludes(Path(args.exclude).expanduser())
    if rules and not args.quiet:
        print(f"фильтр: {len(rules)} правил из {args.exclude}")

    # 1. читаем все файлы, склеиваем версии одного чата (свежайшая побеждает)
    candidates: dict = {}  # uuid -> (sortkey, chat, label)
    stats = {"files": 0, "not_claude": [], "seen": 0, "broken": 0,
             "senders": Counter(), "text_from": Counter(), "dropped_blocks": Counter(),
             "empty_messages": 0, "skipped": {}}
    for label, chats in iter_sources(args.inputs):
        if not looks_like_claude(chats):
            stats["not_claude"].append(label)
            print(f"  пропуск {label}: не похоже на экспорт claude.ai", file=sys.stderr)
            continue
        stats["files"] += 1
        if not args.quiet:
            print(f"  {label}: {len(chats)} чатов")
        for chat in chats:
            if not isinstance(chat, dict) or not chat.get("uuid"):
                stats["broken"] += 1
                continue
            stats["seen"] += 1
            uuid = str(chat["uuid"])
            key = (iso_z(chat.get("updated_at")) or iso_z(chat.get("created_at")) or "",
                   canonical_sha(chat))
            prev = candidates.get(uuid)
            if prev is None or key > prev[0]:
                candidates[uuid] = (key, chat, label)

    # 2. конвертируем и пишем только изменившиеся файлы
    if args.list:
        excluded = 0
        for uuid in sorted(candidates):
            chat = candidates[uuid][1]
            mark = is_excluded(chat, rules)
            excluded += mark
            msgs = [m for m in (chat.get("chat_messages") or []) if isinstance(m, dict)]
            chars = sum(len(str(m.get("text") or "")) for m in msgs)
            print(f" [{'x' if mark else ' '}] {(iso_z(chat.get('created_at')) or '?')[:10]}  "
                  f"{uuid[:8]}  {len(msgs):3} сообщ.  {chars:6} симв.  "
                  f"{str(chat.get('name') or '').strip()[:60]}")
        print(f"итого: {len(candidates)} чатов, исключено {excluded} "
              f"(файл: {args.exclude})")
        return 0

    seen_ids: set[str] = set()
    written = unchanged = empty = 0
    total_chars = 0
    filtered: list[str] = []
    removed_paths: list[str] = []
    for uuid in sorted(candidates):
        if args.limit and len(seen_ids) >= args.limit:
            break
        seen_ids.add(uuid)
        chat = candidates[uuid][1]
        if is_excluded(chat, rules):
            filtered.append(uuid)
            prev = chats_state.pop(uuid, None)  # файл исключённого удаляем, если был
            if prev:
                gone = Path(prev.get("path") or group_dir / f"{uuid}.jsonl").expanduser()
                if gone.exists():
                    gone.unlink()
                removed_paths.append(str(gone))
            continue
        lines, has_user = chat_lines(chat, cwd, stats)
        if not has_user:
            empty += 1
            continue
        target = group_dir / f"{uuid}.jsonl"
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        prev = chats_state.get(uuid) or {}
        if not args.force and prev.get("hash") == digest and target.exists():
            unchanged += 1
            continue
        # папка/группа сменились → старый файл убираем, чтобы не плодить дубли
        old_path = prev.get("path")
        if old_path and old_path != str(target):
            old = Path(old_path).expanduser()
            if old.exists():
                old.unlink()
        write_bytes(target, payload)
        chats_state[uuid] = {"hash": digest, "path": str(target),
                             "title": str(chat.get("name") or "").strip(),
                             "updated": iso_z(chat.get("updated_at")),
                             "lines": len(lines), "chars": len(payload)}
        written += 1
        total_chars += len(payload)
        if not args.quiet:
            print(f"  {uuid} → {target} ({len(lines)} строк)")

    # 3. чаты, исчезнувшие из экспортов: по умолчанию только предупреждаем
    stale = sorted(set(chats_state) - seen_ids)
    if stale and args.prune and not args.limit:
        for uuid in stale:
            gone = Path(chats_state[uuid].get("path") or "").expanduser()
            if gone.exists():
                gone.unlink()
            chats_state.pop(uuid, None)
    elif stale:
        print(f"  предупреждение: {len(stale)} чатов из state нет в текущих экспортах "
              f"(удалить вручную: --prune): {', '.join(stale[:5])}{'…' if len(stale) > 5 else ''}",
              file=sys.stderr)

    # исключённые чаты, которые успел импортировать мозг, вычищаем из его базы
    purged = None
    if filtered:
        if purge_from_brain is None:
            print("чистка мозга недоступна: brain_purge.py не найден рядом", file=sys.stderr)
        else:
            purged = purge_from_brain("claude_code", filtered, tuple(removed_paths),
                                      quiet=args.quiet)

    now_iso = datetime.now(timezone.utc).strftime(TS_FMT)
    state["output"] = {"group": args.group, "cwd": cwd, "path": str(group_dir)}
    state["last_run"] = {
        "finished": now_iso,
        "files": stats["files"], "not_claude": stats["not_claude"],
        "chats_seen": stats["seen"], "chats_unique": len(candidates),
        "written": written, "unchanged": unchanged, "empty": empty,
        "broken": stats["broken"], "empty_messages": stats["empty_messages"],
        "text_from": dict(stats["text_from"]),
        "dropped_blocks": dict(stats["dropped_blocks"]),
        "odd_senders": dict(stats["senders"]),
        "skipped": stats["skipped"], "stale": stale, "chars": total_chars,
        "filtered": filtered, "purged": purged,
    }
    write_bytes(state_path, json.dumps(state, ensure_ascii=False, indent=1,
                                       sort_keys=True).encode())

    purged_str = f", из мозга удалено {purged}" if purged else ""
    print(f"итог: файлов {stats['files']} (чужих пропущено {len(stats['not_claude'])}), "
          f"чатов {stats['seen']} (уникальных {len(candidates)}), "
          f"записано {written}, без изменений {unchanged}, "
          f"без user-реплик пропущено {empty}, исключено фильтром {len(filtered)}, "
          f"{total_chars} символов{purged_str}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
