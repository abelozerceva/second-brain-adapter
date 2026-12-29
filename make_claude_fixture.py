#!/usr/bin/env python3
"""make_claude_fixture.py — синтетический экспорт claude.ai для проверки конвейера.

Настоящий экспорт чатов ещё не пришёл (запрос отправлен, PLAN.md п. 4), а
scan_claude_export.py и claudeweb2claude.py уже написаны и должны быть
проверены. Скрипт строит в целевой папке zipfile по описанию ТЗ (п. 2.4) со
всеми запланированными крайними случаями:

  чат A «обычный»       — user/assistant, у assistant текст и в text, и в
                          content-блоках (дубль), у второго ответа text пуст —
                          текст в text-блоках среди thinking/tool_use;
  чат B «картинки»      — offset-таймзона +03:00, [Image #1] в user-тексте
                          (чистится правилом коннектора), посторонний sender
                          system (пропускается);
  чат C «без user»      — только assistant; конвертер обязан пропустить;
  чат D «пустые реплики»— user с пустым text, затем нормальная пара;
  conversations.json    — рядом с zip: старая версия чата A (проверка склейки
                          версий по updated_at: побеждает zip) и дубль чата C;
  chat-export-*.json    — приманка в формате Qwen/ChatGPT: оба конвейера
                          обязаны пропустить файл, не падая;
  chatgpt-export.zip    — приманка-контур: zip с conversations.json в формате
                          ChatGPT (реалистичный случай будущего соседства в
                          inbox-raw) — пропускается проверкой looks_like_claude.

Ожидаемый итог конвертера: 3 файла (A, B, D), пропущены C и приманка.
Проверка end-to-end:
    python3 make_claude_fixture.py /tmp/claude-fixture
    python3 scan_claude_export.py /tmp/claude-fixture/claude-export-fixture.zip
    python3 claudeweb2claude.py --in /tmp/claude-fixture --out /tmp/claude-fixture/out \
        --state /tmp/claude-fixture/state.json
"""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

MSG_ID = [0]


def msg(sender: str, text, created: str, content=None, updated=None) -> dict:
    MSG_ID[0] += 1
    m: dict = {
        "uuid": f"{MSG_ID[0]:08d}-0000-4000-8000-fixture{MSG_ID[0]:012d}"[:36],
        "sender": sender,
        "created_at": created,
        "updated_at": updated or created,
        "text": text,
    }
    if content is not None:
        m["content"] = content
    return m


def chat(uuid: str, name: str, created: str, updated: str, messages: list) -> dict:
    return {"uuid": uuid, "name": name, "created_at": created, "updated_at": updated,
            "chat_messages": messages}


def build_chats() -> list:
    MSG_ID[0] = 0
    chat_a = chat(
        "aaaaaaaa-0000-4000-8000-000000000001", "Fixture: обычный диалог",
        "2025-05-01T10:00:00Z", "2025-05-01T11:30:00Z",
        [
            msg("human", "Привет! Объясни, что такое X?", "2025-05-01T10:00:00Z"),
            msg("assistant", "X — это просто пример для фикстуры.", "2025-05-01T10:01:00Z",
                content=[{"type": "text", "text": "X — это просто пример для фикстуры."}]),
            msg("human", "А как насчёт Y?", "2025-05-01T10:05:00Z"),
            msg("assistant", "", "2025-05-01T10:06:00Z", content=[
                {"type": "thinking", "text": "скрытые размышления — отбросить"},
                {"type": "tool_use", "name": "search"},
                {"type": "text", "text": "Ответ про Y собран из text-блоков."},
            ]),
        ])
    chat_b = chat(
        "bbbbbbbb-0000-4000-8000-000000000002", "Fixture: картинки и системные",
        "2025-06-02T14:00:00+03:00", "2025-06-02T14:05:00+03:00",
        [
            msg("human", "[Image #1]\nЧто на картинке?", "2025-06-02T14:00:00+03:00"),
            msg("system", "Системная реплика — не человек.", "2025-06-02T14:00:30+03:00"),
            msg("assistant", "На картинке схема конвейера.", "2025-06-02T14:04:00+03:00"),
            msg("human", "Спасибо!", "2025-06-02T14:05:00+03:00"),
        ])
    chat_c = chat(
        "cccccccc-0000-4000-8000-000000000003", "Fixture: без user-реплик",
        "2025-07-03T09:00:00Z", "2025-07-03T09:00:00Z",
        [
            msg("assistant", "Только мой ответ, вопросов не было.", "2025-07-03T09:00:00Z"),
        ])
    chat_d = chat(
        "dddddddd-0000-4000-8000-000000000004", "Fixture: пустые реплики",
        "2025-08-04T12:00:00Z", "2025-08-04T12:02:00Z",
        [
            msg("human", "", "2025-08-04T12:00:00Z"),
            msg("human", "Вопрос про W", "2025-08-04T12:01:00Z"),
            msg("assistant", "Ответ W.", "2025-08-04T12:02:00Z"),
        ])
    return [chat_a, chat_b, chat_c, chat_d]


def build_stale_chats() -> list:
    """Голый conversations.json: УСТАРЕВШАЯ версия чата A и дубль чата C."""
    MSG_ID[0] = 0
    chat_a_old = chat(
        "aaaaaaaa-0000-4000-8000-000000000001", "Fixture: обычный диалог (черновик)",
        "2025-05-01T10:00:00Z", "2025-05-01T11:00:00Z",
        [
            msg("human", "Привет! Объясни, что такое X?", "2025-05-01T10:00:00Z"),
            msg("assistant", "Промежуточная версия ответа.", "2025-05-01T10:01:00Z"),
        ])
    chat_c = build_chats()[2]
    return [chat_a_old, chat_c]


def build_decoy() -> dict:
    """Приманка: обёртка Qwen с chat-структурой — файл обязан быть пропущен."""
    return {"success": True, "request_id": "decoy", "data": [
        {"id": "decoy-1", "title": "Не claude.ai", "created_at": 1700000000,
         "updated_at": 1700000001,
         "chat": {"history": {"messages": {"m1": {"role": "user", "content": "приманка",
                                                  "parentId": None, "childrenIds": [],
                                                  "timestamp": 1700000000}},
                              "currentId": "m1"}}}]}


def build_chatgpt_decoy() -> list:
    """Приманка-контур: список разговоров в формате ChatGPT (mapping, conversation_id)."""
    return [{
        "conversation_id": "gggggggg-0000-4000-8000-00000000ffff",
        "title": "Приманка в формате ChatGPT",
        "create_time": 1700000000.0, "update_time": 1700000100.0,
        "current_node": "m1",
        "mapping": {"m1": {
            "message": {"id": "m1", "author": {"role": "user", "name": None, "metadata": {}},
                        "create_time": 1700000000.0,
                        "content": {"content_type": "text", "parts": ["приманка"]},
                        "metadata": {}},
            "parent": None, "children": []}},
    }]


def write_fixture(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    zip_path = target / "claude-export-fixture.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("conversations.json",
                    json.dumps(build_chats(), ensure_ascii=False, indent=1))
    (target / "conversations.json").write_text(
        json.dumps(build_stale_chats(), ensure_ascii=False, indent=1), encoding="utf-8")
    (target / "chat-export-notclaude.json").write_text(
        json.dumps(build_decoy(), ensure_ascii=False, indent=1), encoding="utf-8")
    with zipfile.ZipFile(target / "chatgpt-export-fixture.zip", "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("conversations.json",
                    json.dumps(build_chatgpt_decoy(), ensure_ascii=False, indent=1))

    print(f"фикстура записана в {target}:")
    print(f"  {zip_path.name} — 4 чата (A диалог, B картинки/system, C без user, D пустые реплики)")
    print("  conversations.json — устаревшая версия чата A + дубль C (склейка версий)")
    print("  chat-export-notclaude.json — приманка в формате Qwen (обязан быть пропущен)")
    print("  chatgpt-export-fixture.zip — приманка: conversations.json в формате ChatGPT (пропуск)")
    print("\nожидание от claudeweb2claude: 3 файла (A, B, D); C пропущен;")
    print("версия A — из zip (обновлена позже); приманка пропущена с пометкой.")


def main() -> int:
    ap = argparse.ArgumentParser(description="Синтетический экспорт claude.ai")
    ap.add_argument("target", nargs="?", default=None,
                    help="папка (по умолчанию — свежая временная)")
    args = ap.parse_args()
    if args.target:
        write_fixture(Path(args.target).expanduser())
    else:
        import tempfile
        write_fixture(Path(tempfile.mkdtemp(prefix="claude-fixture-")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
