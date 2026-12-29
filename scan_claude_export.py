#!/usr/bin/env python3
"""scan_claude_export.py — сканер структуры экспорта claude.ai (шаг 4.1 плана).

Формат claude.ai описан «по памяти» (PLAN.md п. 2.4) и ТРЕБУЕТ верификации на
реальном экспорте до/вместе с конвертером. Сканер читает zip (conversations.json
внутри), голый conversations.json или папку с ними — и печатает фактическую
структуру: поля чатов и сообщений с покрытием, распределение sender'ов и блоков
content, типы времён, дубликаты — и вердикт по пунктам, на которых стоит
claudeweb2claude.py.

Только чтение: ничего не пишет, state не ведёт. Код возврата: 0 — все жёсткие
проверки пройдены (допустимы предупреждения), 1 — есть расхождения с ТЗ.

Запуск (когда экспорт придёт в ~/brain/inbox-raw/):
    python3 scan_claude_export.py                      # самый свежий вход сам
    python3 scan_claude_export.py путь/до/export.zip   # zip / json / папка
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import zipfile
from collections import Counter
from pathlib import Path
from typing import Optional

DEFAULT_DIRS = ("~/brain/inbox-raw", "~/brain/inbox-raw/processed", "~/brain/inbox")
CONVERSATIONS_RE = re.compile(r"(^|/)conversations(-\d+)?\.json$")

ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")
TRUNC = 72


def is_iso(value) -> bool:
    return isinstance(value, str) and bool(ISO_RE.match(value))


def is_epoch(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def kind_of(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, str):
        return "str"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "dict"
    return type(value).__name__


def short(value, limit: int = TRUNC) -> str:
    s = str(value).replace("\n", "\\n")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def resolve_target(explicit: Optional[str]) -> Optional[Path]:
    if explicit:
        p = Path(explicit).expanduser()
        return p if p.exists() else None
    newest: Optional[tuple[float, Path]] = None
    for d in DEFAULT_DIRS:
        base = Path(d).expanduser()
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.zip")) + sorted(base.rglob("conversations*.json")):
            key = p.stat().st_mtime
            if newest is None or key > newest[0]:
                newest = (key, p)
    return newest[1] if newest else None


def collect_chats(target: Path) -> list[tuple[str, list]]:
    """[(метка, список чатов)] — из zip (все conversations(-N).json внутри) или json."""
    out: list[tuple[str, list]] = []
    if target.is_dir():
        for src in sorted(target.rglob("*.zip")) + sorted(target.rglob("conversations*.json")):
            out.extend(collect_chats(src))
        return out
    if target.suffix.lower() == ".zip":
        with zipfile.ZipFile(target) as zf:
            for name in zf.namelist():
                if CONVERSATIONS_RE.search(name.replace(os.sep, "/")):
                    data = json.loads(zf.read(name).decode("utf-8"))
                    if isinstance(data, dict):
                        data = data.get("conversations")
                    out.append((f"{target.name}!{name}", data if isinstance(data, list) else []))
        return out
    if target.suffix.lower() == ".json":
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = data.get("conversations")
        out.append((str(target), data if isinstance(data, list) else []))
        return out
    raise ValueError(f"не умею читать {target}")


def pct(part: int, total: int) -> str:
    return f"{(100.0 * part / total):5.1f}%" if total else "  n/a"


def coverage_table(items: list, label: str) -> tuple[list[str], Counter, Counter]:
    """Строки таблицы полей + счётчики типов и значений-примеров."""
    keys = Counter()
    types: dict[str, Counter] = {}
    samples: dict[str, Counter] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        for k, v in item.items():
            keys[k] += 1
            types.setdefault(k, Counter())[kind_of(v)] += 1
            if isinstance(v, (str, int, float)) and v not in (None, ""):
                samples.setdefault(k, Counter())[short(v, 48)] += 1
    total = len(items)
    lines = [f"  {label}: {total}, полей уникальных: {len(keys)}"]
    for k in sorted(keys, key=lambda x: (-keys[x], x)):
        type_str = "+".join(f"{t}×{c}" for t, c in types[k].most_common())
        sample = next(iter(samples[k]), "") if k in samples else ""
        lines.append(f"    {k:<22} {pct(keys[k], total)}  {type_str}"
                     + (f"  напр. «{sample}»" if sample else ""))
    return lines, keys, types


def main() -> int:
    ap = argparse.ArgumentParser(description="Сканер структуры экспорта claude.ai")
    ap.add_argument("target", nargs="?", default=None,
                    help="zip / conversations.json / папка (по умолчанию — новейший в inbox-raw)")
    args = ap.parse_args()

    target = resolve_target(args.target)
    if target is None:
        print("экспорт не найден: положи zip в ~/brain/inbox-raw/ или укажи путь", file=sys.stderr)
        return 1

    print(f"=== сканер экспорта claude.ai: {target} ===")
    try:
        sources = collect_chats(target)
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        print(f"читать не удалось: {exc}", file=sys.stderr)
        return 1
    if not sources:
        print("файлов conversations(-N).json внутри не найдено", file=sys.stderr)
        return 1

    checks: list[tuple[bool, str]] = []   # (жёсткая проверка пройдена, текст)
    warns: list[str] = []
    chats: list = []
    foreign = 0
    for label, data in sources:
        looks = any(isinstance(c, dict) and c.get("uuid") and isinstance(c.get("chat_messages"), list)
                    for c in data)
        print(f"источник: {label} — чатов {len(data)}, "
              f"{'похож на claude.ai' if looks else 'НЕ похож на claude.ai'}")
        if not looks:
            foreign += 1
            continue  # чужой экспорт репортим, но в анализ не мешаем
        if isinstance(data, list):
            chats.extend(data)
    if foreign:
        warns.append(f"источников не из claude.ai: {foreign} — исключены из анализа")
    if not isinstance(chats, list) or not chats:
        print("нет чатов для анализа", file=sys.stderr)
        return 1

    # --- уровень чатов ---
    chat_dicts = [c for c in chats if isinstance(c, dict)]
    non_dicts = len(chats) - len(chat_dicts)
    checks.append((not non_dicts and bool(chat_dicts),
                   f"верхний уровень — список чатов-dict: {len(chat_dicts)}"
                   + (f", не-dict: {non_dicts}" if non_dicts else "")))
    uuids = [str(c.get("uuid")) for c in chat_dicts if c.get("uuid")]
    dup_chats = len(uuids) - len(set(uuids))
    print()
    lines, chat_keys, chat_types = coverage_table(chat_dicts, "чатов")
    print("\n".join(lines))
    checks.append((bool(chat_keys.get("uuid")) and all(isinstance(c.get("uuid"), str) for c in chat_dicts),
                   "chat.uuid — строка у всех чатов" if chat_keys.get("uuid") == len(chat_dicts)
                   else f"chat.uuid — только у {chat_keys.get('uuid', 0)} из {len(chat_dicts)}"))
    checks.append((bool(chat_keys.get("chat_messages"))
                   and all(isinstance(c.get("chat_messages"), list) for c in chat_dicts
                           if "chat_messages" in c),
                   f"chat.chat_messages — список у всех" if chat_keys.get("chat_messages") == len(chat_dicts)
                   else f"chat.chat_messages — у {chat_keys.get('chat_messages', 0)} из {len(chat_dicts)}"))
    name_ok = sum(1 for c in chat_dicts if isinstance(c.get("name"), str))
    checks.append((name_ok == len(chat_dicts), f"chat.name — строка у {name_ok} из {len(chat_dicts)}"))
    if dup_chats:
        warns.append(f"дубликатов uuid чатов: {dup_chats} — конвертер склеит по свежему updated_at")

    for field in ("created_at", "updated_at"):
        values = [c.get(field) for c in chat_dicts if field in c]
        iso = sum(1 for v in values if is_iso(v))
        epoch = sum(1 for v in values if is_epoch(v))
        sample = next((v for v in values if v not in (None, "")), "")
        print(f"  время chat.{field}: ISO-строки {iso}, epoch {epoch}, прочих {len(values) - iso - epoch}"
              f"  напр. {short(sample, 40)!r}")
        if iso and not epoch:
            checks.append((True, f"chat.{field} — ISO-строки ({iso}/{len(values)})"))
        elif epoch:
            warns.append(f"chat.{field} — epoch, а не ISO ({epoch} шт.); конвертер понимает оба")

    # --- уровень сообщений ---
    msgs: list = []
    sizes = []
    for c in chat_dicts:
        m = c.get("chat_messages")
        if isinstance(m, list):
            msgs.extend(x for x in m if isinstance(x, dict))
            sizes.append(len(m))
    if sizes:
        print(f"\n  chat_messages: min {min(sizes)}, max {max(sizes)}, среднее {sum(sizes)/len(sizes):.1f}")
    if not msgs:
        print("ни у одного чата нет сообщений — смотреть экспорт вручную", file=sys.stderr)
        return 1

    print()
    lines, msg_keys, msg_types = coverage_table(msgs, "сообщений")
    print("\n".join(lines))

    senders = Counter(str(m.get("sender")) for m in msgs)
    print(f"  sender: " + ", ".join(f"{s}={n} ({pct(n, len(msgs)).strip()})"
                                     for s, n in senders.most_common()))
    bad_senders = {s for s in senders if s not in ("human", "assistant")}
    if bad_senders:
        warns.append(f"неизвестные sender'ы: {sorted(bad_senders)} — конвертер их пропустит")
    checks.append((bool(senders) and not (senders.get("human", 0) + senders.get("assistant", 0)) == 0,
                   f"sender human/assistant: {senders.get('human', 0)}+{senders.get('assistant', 0)}"))

    texts = [m.get("text") for m in msgs]
    str_texts = [t for t in texts if isinstance(t, str)]
    empty_texts = sum(1 for t in str_texts if not t.strip())
    total_chars = sum(len(t) for t in str_texts)
    print(f"  text: строк {len(str_texts)}/{len(msgs)}, пустых {empty_texts}, "
          f"символов всего {total_chars}, максимум {max((len(t) for t in str_texts), default=0)}")

    contents = [m.get("content") for m in msgs if isinstance(m.get("content"), list)]
    blocks: Counter = Counter()
    text_blocks_only = 0
    for c in contents:
        for b in c:
            if isinstance(b, dict):
                blocks[b.get("type")] += 1
                if b.get("type") == "text" and isinstance(b.get("text"), str) and b.get("text").strip():
                    text_blocks_only += 1
    print("  content-блоки: " + (", ".join(f"{t}={n}" for t, n in blocks.most_common()) or "нет"))
    rescue = sum(1 for m in msgs
                 if not (isinstance(m.get("text"), str) and m.get("text").strip())
                 and any(isinstance(b, dict) and b.get("type") == "text"
                         and isinstance(b.get("text"), str) and b.get("text").strip()
                         for b in (m.get("content") or [])))
    if rescue:
        warns.append(f"у {rescue} сообщений text пуст, но text-блоки в content есть — "
                     f"конвертер возьмёт текст оттуда")

    m_created = [m.get("created_at") for m in msgs if "created_at" in m]
    m_iso = sum(1 for v in m_created if is_iso(v))
    m_epoch = sum(1 for v in m_created if is_epoch(v))
    print(f"  время message.created_at: ISO {m_iso}, epoch {m_epoch}, прочих {len(m_created) - m_iso - m_epoch}")
    if m_created and not m_epoch:
        checks.append((True, f"message.created_at — ISO-строки ({m_iso}/{len(m_created)})"))
    elif m_epoch:
        warns.append("message.created_at — epoch; конвертер понимает оба")

    # --- образцы для глаза ---
    print("\n--- образцы (обрезано) ---")
    shown = {"human": 0, "assistant": 0}
    for m in msgs:
        sender = str(m.get("sender"))
        if sender in shown and shown[sender] < 2:
            text = m.get("text")
            blocks_kinds = [b.get("type") for b in (m.get("content") or []) if isinstance(b, dict)]
            print(f"  [{sender}] text={short(text, 100)!r} content-блоки={blocks_kinds}")
            shown[sender] += 1
        if all(v >= 2 for v in shown.values()):
            break

    # --- вердикт ---
    print("\n--- вердикт по ТЗ (п. 2.4) ---")
    ok = True
    for passed, text in checks:
        print(f"  [{'OK' if passed else 'FAIL'}] {text}")
        ok = ok and passed
    for w in warns:
        print(f"  [WARN] {w}")
    if ok:
        print("\nформат соответствует ТЗ — можно запускать: "
              "python3 claudeweb2claude.py (входы: ~/brain/inbox-raw, processed)")
    else:
        print("\nесть расхождения с ТЗ — править claudeweb2claude.py до запуска", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
