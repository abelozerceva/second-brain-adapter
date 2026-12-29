#!/usr/bin/env python3
"""qwen2chatgpt.py — экспорт чатов Qwen → голый JSON-список в формате ChatGPT.

Вход:  ~/brain/inbox-raw/chat-export-*.json — обёртка {"success", "request_id",
       "data": [...]}. Поиск рекурсивный (подпапки и processed/ просматриваются
       сами), дополнительно сканируется ~/brain/inbox/: чат с одним id берётся
       из самой свежей версии
       (max по updated_at, при равенстве — по хешу содержимого), поэтому перенос
       отработанного оригинала в processed/ не «теряет» чаты.
Выход: ~/brain/inbox/qwen-adapted-chatgpt-format.json — голый список разговоров.
       Ровно то, что ждёт _load коннектора brain/connectors/chatgpt_export.py:
       обёртка-словарь вернула бы [] и файл молча пометился бы разобранным.

Формат источника (проверено на chat-export-1798533129824.json, 210 чатов):
- дерево реплик: chat.chat.history.messages — dict по id сообщения; активная
  ветка задаётся history.currentId (верхнеуровневый chat.currentId всегда null,
  а chat.messages — дублирующий список, оба игнорируем);
- user: текст в content (str); assistant: content всегда пуст, текст лежит в
  content_list по фазам — берём ТОЛЬКО phase == "answer";
- у 22 реплик несколько answer-фаз: это варианты-регенерации одного ответа,
  а не куски текста — берём самый поздний по item["timestamp"] (при равенстве —
  последний в списке); прочие фазы (thinking_summary, web_search, …) — мусор;
- подстраховка: если answer-фаз нет, но content непуст — берём content.

Правила (см. PLAN.md):
- разговор, в активной ветке которого нет user-реплики с текстом, не пишется
  (коннектор всё равно вернул бы None); реплики с пустым текстом остаются
  узлами дерева с parts: [], чтобы не рвать parent-цепочку active_branch();
- детерминизм: разговоры сортируются по (create_time, id), вывод —
  json.dumps(sort_keys=True) → байт-стабильный результат между прогонами;
- идемпотентность: выходной файл перезаписывается только при изменившемся
  sha256 (state в ~/brain/tools/state-qwen.json). Нетронутый mtime критичен:
  sync мозга импортирует файл лишь после 30 минут «тишины».
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

try:
    from brain_purge import purge_from_brain
except ImportError:  # чистка мозга — опция; без brain_purge рядом конвертер работает
    purge_from_brain = None

DEFAULT_INPUTS = ("~/brain/inbox-raw", "~/brain/inbox")  # processed/ ищется рекурсивно
DEFAULT_OUT = "~/brain/inbox/qwen-adapted-chatgpt-format.json"
DEFAULT_STATE = "~/brain/tools/state-qwen.json"
INPUT_GLOB = "chat-export-*.json"
DEFAULT_EXCLUDE = "~/brain/tools/qwen-exclude.txt"


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def canonical_sha(obj) -> str:
    """Стабильный хеш произвольного JSON-объекта (для склейки версий чатов)."""
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def load_excludes(path: Path) -> list[tuple[str, str]]:
    """Правила исключения: '#' — комментарий, 't:текст' — подстрока заголовка
    (без учёта регистра), остальное — префикс id чата (рекомендуется ≥8 симв.)."""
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
    uuid = str(chat.get("id") or "").lower()
    title = str(chat.get("title") or "").lower()
    for kind, token in rules:
        if kind == "title":
            if token and token in title:
                return True
        elif uuid.startswith(token):
            return True
    return False


def load_export(path: Path) -> list:
    """Список чатов из файла экспорта: обёртка {"data": [...]} или голый список."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("data")
    if not isinstance(data, list):
        raise ValueError("ожидался список чатов (data или голый список)")
    return data


def answer_text(msg: dict) -> str:
    """Текст assistant-реплики: самая поздняя answer-фаза content_list.

    Варианты-регенерации отличаются только timestamp'ом, склеивать их нельзя —
    задвоится контент; берём max по (timestamp, индекс в списке).
    """
    best_key, best_text = None, ""
    for i, item in enumerate(msg.get("content_list") or []):
        if not isinstance(item, dict) or item.get("phase") != "answer":
            continue
        content = item.get("content")
        if not isinstance(content, str):
            continue
        ts = item.get("timestamp")
        key = (ts if isinstance(ts, (int, float)) else 0, i)
        if best_key is None or key > best_key:
            best_key, best_text = key, content
    if best_text:
        return best_text.strip()
    # подстраховка: у этой версии экспорта content у assistant всегда пуст,
    # но если когда-нибудь текст окажется там — не теряем его.
    content = msg.get("content")
    return content.strip() if isinstance(content, str) else ""


def user_text(msg: dict) -> str:
    content = msg.get("content")
    return content.strip() if isinstance(content, str) else ""


def message_text(msg: dict) -> str:
    role = msg.get("role")
    if role == "user":
        return user_text(msg)
    if role == "assistant":
        return answer_text(msg)
    return ""


def pick_leaf(messages: dict) -> Optional[str]:
    """Запасной current_node: бездетная реплика с максимальным (timestamp, id)."""
    parents = {m.get("parentId") for m in messages.values()}
    leaves = [m for mid, m in messages.items() if mid not in parents]
    if not leaves:
        return None

    def key(m: dict):
        ts = m.get("timestamp")
        return (ts if isinstance(ts, (int, float)) else 0, str(m.get("id")))

    return max(leaves, key=key).get("id")


def build_conversation(chat: dict) -> tuple[Optional[dict], str]:
    """ChatGPT-формат одного разговора. Второе значение — причина пропуска."""
    body = chat.get("chat") or {}
    hist = body.get("history") or {}
    messages = hist.get("messages")
    if not isinstance(messages, dict) or not messages:
        return None, "нет history.messages"

    current = hist.get("currentId")
    if not current or current not in messages:
        current = pick_leaf(messages)
    if not current:
        return None, "не найден current_node"

    nodes = {}
    for mid, msg in messages.items():
        text = message_text(msg) if isinstance(msg, dict) else ""
        ts = msg.get("timestamp") if isinstance(msg, dict) else None
        nodes[mid] = {
            "message": {
                "id": mid,
                "author": {"role": msg.get("role"), "name": None, "metadata": {}},
                "create_time": float(ts) if isinstance(ts, (int, float)) else None,
                "content": {"content_type": "text", "parts": [text] if text else []},
                "metadata": {},
            },
            "parent": msg.get("parentId"),
            "children": [],
        }

    # дети: заполняем по parent-ссылкам и сортируем детерминированно
    for mid, node in nodes.items():
        parent = node.get("parent")
        if parent in nodes:
            nodes[parent]["children"].append(mid)
    for node in nodes.values():
        node["children"].sort(key=lambda cid: (
            nodes[cid]["message"]["create_time"] or 0, cid))

    # активная ветка — ровно то, что отрендерит active_branch() коннектора
    branch, seen = [], set()
    node_id = current
    while node_id and node_id in nodes and node_id not in seen:
        seen.add(node_id)
        branch.append(nodes[node_id])
        node_id = nodes[node_id].get("parent")
    has_user = any(n["message"]["author"]["role"] == "user"
                   and n["message"]["content"]["parts"] for n in branch)
    if not has_user:
        return None, "в активной ветке нет user-реплики с текстом"

    mapping = {mid: nodes[mid] for mid in sorted(
        nodes, key=lambda cid: (nodes[cid]["message"]["create_time"] or 0, cid))}
    created = chat.get("created_at")
    updated = chat.get("updated_at")
    conv = {
        "conversation_id": str(chat.get("id")),
        "title": (chat.get("title") or "").strip(),
        "create_time": float(created) if isinstance(created, (int, float)) else None,
        "update_time": float(updated) if isinstance(updated, (int, float)) else None,
        "current_node": current,
        "mapping": mapping,
    }
    return conv, ""


def write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(payload)
    os.replace(tmp, path)


def main() -> int:
    ap = argparse.ArgumentParser(description="Qwen export → список разговоров ChatGPT")
    ap.add_argument("--in", dest="inputs", nargs="*", default=list(DEFAULT_INPUTS),
                    help="папки с chat-export-*.json (inbox-raw, processed, inbox)")
    ap.add_argument("--out", default=DEFAULT_OUT, help="выходной JSON-список")
    ap.add_argument("--state", default=DEFAULT_STATE, help="state-файл с хешами")
    ap.add_argument("--exclude", default=DEFAULT_EXCLUDE,
                    help="файл исключений (id или t:подстрока заголовка)")
    ap.add_argument("--list", action="store_true",
                    help="показать таблицу чатов и выйти, ничего не писать")
    ap.add_argument("--skip-archived", action="store_true",
                    help="исключить archived-чаты (в текущем экспорте их 0)")
    ap.add_argument("--force", action="store_true", help="перезаписать выход, игнорируя хеш")
    ap.add_argument("--limit", type=int, default=0, help="не более N разговоров (тест)")
    ap.add_argument("--quiet", action="store_true", help="без пофайловых сообщений")
    args = ap.parse_args()

    out_path = Path(args.out).expanduser()
    state_path = Path(args.state).expanduser()
    state = {"version": 1, "chats": {}, "output": {}}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text())
        except ValueError:
            print("state-файл повреждён, начинаю с нуля", file=sys.stderr)
    chats_state: dict = state.setdefault("chats", {})
    rules = load_excludes(Path(args.exclude).expanduser())
    if rules and not args.quiet:
        print(f"фильтр: {len(rules)} правил из {args.exclude}")

    # 1. читаем все файлы, склеиваем версии одного чата (свежейшая побеждает)
    candidates: dict = {}  # id -> (sortkey, chat, filename)
    stats = {"files": 0, "seen": 0, "broken": 0, "archived": 0}
    for root in args.inputs:
        for path in sorted(Path(root).expanduser().rglob(INPUT_GLOB)):
            try:
                chats = load_export(path)
            except (OSError, ValueError) as exc:
                print(f"  пропуск {path}: {exc}", file=sys.stderr)
                continue
            stats["files"] += 1
            if not args.quiet:
                print(f"  {path}: {len(chats)} чатов")
            for chat in chats:
                if not isinstance(chat, dict) or not chat.get("id"):
                    stats["broken"] += 1
                    continue
                if args.skip_archived and chat.get("archived"):
                    stats["archived"] += 1
                    continue
                stats["seen"] += 1
                updated = chat.get("updated_at")
                key = (updated if isinstance(updated, (int, float)) else 0,
                       canonical_sha(chat))
                cid = str(chat["id"])
                prev = candidates.get(cid)
                if prev is None or key > prev[0]:
                    candidates[cid] = (key, chat, path.name)

    # 2. конвертируем
    if args.list:
        def qsize(chat: dict) -> tuple[int, int]:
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

        excluded = 0
        for cid in sorted(candidates, key=lambda c: (candidates[c][1].get("created_at") or 0, c)):
            chat = candidates[cid][1]
            mark = is_excluded(chat, rules)
            excluded += mark
            n, chars = qsize(chat)
            created = chat.get("created_at")
            date = (datetime.fromtimestamp(created, tz=timezone.utc).strftime("%Y-%m-%d")
                    if isinstance(created, (int, float)) else "?")
            print(f" [{'x' if mark else ' '}] {date}  {cid[:8]}  {n:3} сообщ.  "
                  f"{chars:6} симв.  {str(chat.get('title') or '').strip()[:60]}")
        print(f"итого: {len(candidates)} чатов, исключено {excluded} (файл: {args.exclude})")
        return 0

    conversations, skip_reasons = [], {}
    changed_chats = 0
    filtered: list[str] = []
    for cid in sorted(candidates, key=lambda c: (candidates[c][1].get("created_at") or 0, c)):
        chat, fname = candidates[cid][1], candidates[cid][2]
        if is_excluded(chat, rules):
            filtered.append(cid)
            chats_state.pop(cid, None)  # исключённый пропадает из выходного файла
            continue
        conv, reason = build_conversation(chat)
        if conv is None:
            skip_reasons[reason] = skip_reasons.get(reason, 0) + 1
            continue
        blob = json.dumps(conv, ensure_ascii=False, sort_keys=True).encode("utf-8")
        digest = sha256_bytes(blob)
        if chats_state.get(cid, {}).get("hash") != digest:
            changed_chats += 1
        chats_state[cid] = {"hash": digest, "updated_at": conv["update_time"],
                            "title": conv["title"], "source": fname}
        conversations.append(conv)
        if args.limit and len(conversations) >= args.limit:
            break

    conversations.sort(key=lambda c: (c["create_time"] or 0, c["conversation_id"]))

    # 3. пишем выход только при изменившемся содержимом (mtime → idle-гейт sync)
    payload = json.dumps(conversations, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    out_hash = sha256_bytes(payload)
    already = (not args.force and state.get("output", {}).get("hash") == out_hash
               and out_path.exists())
    if already:
        action = "без изменений, не перезаписан"
    else:
        write_bytes(out_path, payload)
        action = f"записан ({len(payload)} байт)"
    state["output"] = {"hash": out_hash, "path": str(out_path),
                       "conversations": len(conversations), "bytes": len(payload)}
    # исключённые чаты, которые успел импортировать мозг, вычищаем из его базы
    purged = None
    if filtered:
        if purge_from_brain is None:
            print("чистка мозга недоступна: brain_purge.py не найден рядом", file=sys.stderr)
        else:
            purged = purge_from_brain("chatgpt", filtered, quiet=args.quiet)

    state["last_run"] = {
        "finished": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": stats["files"], "chats_seen": stats["seen"],
        "chats_unique": len(candidates), "kept": len(conversations),
        "changed_chats": changed_chats, "skipped": skip_reasons,
        "broken": stats["broken"], "archived_skipped": stats["archived"],
        "written": not already, "filtered": filtered, "purged": purged,
    }
    write_bytes(state_path, json.dumps(state, ensure_ascii=False, indent=1,
                                       sort_keys=True).encode())

    skipped = ", ".join(f"{k}: {v}" for k, v in skip_reasons.items()) or "нет"
    print(f"итог: файлов {stats['files']}, чатов {stats['seen']} "
          f"(уникальных {len(candidates)}), пропущено — {skipped}; "
          f"изменившихся чатов {changed_chats}; исключено фильтром {len(filtered)}; "
          f"выход {action}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
