# -*- coding: utf-8 -*-
"""按聊天对象保存聊天记录（本机，明文 JSONL）。

**只有确认过的联系人才会写盘**：用户点过「记录」的人自动追加，其他人只在内存里分析。
目录：%APPDATA%\\jev-chat-windows\\records\\<名字>-<hash>.jsonl
一行一条：{"c":会话名,"t":时间,"w":"me|her","n":群昵称,"x":正文}
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path

MAX_KEEP = 4000


def _root() -> Path:
    base = Path(os.environ.get("APPDATA") or str(Path.home())) / "jev-chat-windows" / "records"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _file(chat: str) -> Path:
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", chat).strip("_")[:40] or "chat"
    h = hashlib.sha1(chat.encode("utf-8")).hexdigest()[:8]
    return _root() / (safe + "-" + h + ".jsonl")


def _stamp(ts: str) -> str:
    ts = (ts or "").strip()
    if not ts:
        return datetime.now().strftime("%Y-%m-%d %H:%M")
    if len(ts) <= 5:  # 只有 HH:MM
        return datetime.now().strftime("%Y-%m-%d ") + ts
    return ts


def append_line(chat: str, who: str, name: str, text: str, timestamp: str = "") -> None:
    """自动记录一条（只对已确认的联系人调用）。和上一条完全相同就跳过，防止 OCR 重复。"""
    if not chat or not text:
        return
    p = _file(chat)
    rec = {"c": chat, "t": _stamp(timestamp), "w": who, "n": name or "", "x": text}
    try:
        if p.exists():
            with p.open("rb") as f:
                f.seek(max(0, p.stat().st_size - 2000))
                tail = f.read().decode("utf-8", "ignore").splitlines()
            if tail:
                try:
                    last = json.loads(tail[-1])
                except Exception:
                    last = {}
                if last.get("w") == rec["w"] and last.get("x") == rec["x"]:
                    return
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def replace_chat(chat: str, entries: list) -> int:
    """按给定顺序整篇重写（收集完历史后用它把顺序理顺）。"""
    if not chat:
        return 0
    seen, rows, last_ts = set(), [], ""
    for entry in entries or []:
        if not isinstance(entry, tuple) or len(entry) < 3:
            continue
        who, name, text = entry[0], entry[1] or "", entry[2]
        if not text:
            continue
        ts = entry[3] if len(entry) > 3 else ""
        rec = {"c": chat, "t": _stamp(ts or last_ts), "w": who, "n": name, "x": text}
        last_ts = rec["t"]
        key = (rec["w"], rec["x"])
        if key in seen:
            continue
        seen.add(key)
        rows.append(rec)
    rows = rows[-MAX_KEEP:]
    try:
        p = _file(chat)
        tmp = p.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            for rec in rows:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        tmp.replace(p)
    except Exception:
        return 0
    return len(rows)


def merge_into(old: str, new: str, entries: list) -> int:
    """改备注导致名字变了：把记录写到新名字下，删掉旧文件。"""
    if not old or not new:
        return 0
    n = replace_chat(new, entries)
    try:
        delete_chat(old)
    except Exception:
        pass
    return n


def load_all(limit: int = 300) -> dict:
    """{会话名: [(who, name, text, timestamp), ...]}，只返回保存过的会话。"""
    out: dict[str, list] = {}
    try:
        files = sorted(_root().glob("*.jsonl"))
    except Exception:
        return out
    for p in files:
        rows = []
        chat = ""
        try:
            with p.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        o = json.loads(line)
                    except Exception:
                        continue
                    chat = chat or (o.get("c") or "")
                    rows.append((o.get("w") or "her", o.get("n") or "", o.get("x") or "", o.get("t") or ""))
        except Exception:
            continue
        if chat and rows:
            out[chat] = rows[-limit:]
    return out


def tail_texts(chat: str, n: int = 40) -> list:
    """读回某个联系人最近 n 条正文，补录时用来判断"已经录到哪了"。"""
    out = []
    try:
        p = _file(chat)
        if not p.exists():
            return out
        lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()[-n * 2:]
        for line in lines:
            try:
                o = json.loads(line)
            except Exception:
                continue
            x = o.get("x")
            if x:
                out.append(str(x))
    except Exception:
        pass
    return out[-n:]


def delete_chat(chat: str) -> bool:
    try:
        p = _file(chat)
        if p.exists():
            p.unlink()
            return True
    except Exception:
        pass
    return False


def list_saved() -> list:
    return sorted(load_all(1).keys())
