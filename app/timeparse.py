# -*- coding: utf-8 -*-
"""微信/QQ 聊天里的时间分隔（00:10 / 昨天 20:08 / 星期三 15:00 / 2026/08/11 22:59）→ 真时间。

聊天软件只在间隔较久时插一条时间，同一条时间下面的消息共用它。
解析不出来就返回 None，调用方退回"上一条已知时间"或"当前时间"。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

_PATTERNS = [
    (re.compile(r"^(?P<y>\d{4})年(?P<m>\d{1,2})月(?P<d>\d{1,2})日\s*(?P<H>\d{1,2}):(?P<M>\d{2})$"), "ymd_hm"),
    (re.compile(r"^(?P<y>\d{4})[/-](?P<m>\d{1,2})[/-](?P<d>\d{1,2})\s*(?P<H>\d{1,2}):(?P<M>\d{2})$"), "ymd_hm"),
    (re.compile(r"^(?P<m>\d{1,2})[/-](?P<d>\d{1,2})\s+(?P<H>\d{1,2}):(?P<M>\d{2})$"), "md_hm"),
    (re.compile(r"^(?P<m>\d{1,2})月(?P<d>\d{1,2})日\s*(?P<H>\d{1,2}):(?P<M>\d{2})$"), "md_hm"),
    (re.compile(r"^(昨天|前天)\s*(?P<H>\d{1,2}):(?P<M>\d{2})$"), "rel_hm"),
    (re.compile(r"^星期(?P<w>[一二三四五六日天])\s*(?P<H>\d{1,2}):(?P<M>\d{2})$"), "week_hm"),
    (re.compile(r"^周(?P<w>[一二三四五六日天])\s*(?P<H>\d{1,2}):(?P<M>\d{2})$"), "week_hm"),
    (re.compile(r"^(?P<H>\d{1,2}):(?P<M>\d{2})$"), "hm"),
]

_WEEK = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def looks_like_time(text: str) -> bool:
    return parse(text) is not None


def parse(text: str, now: datetime | None = None):
    """→ datetime 或 None。now 默认当前时间（用于昨天/星期几/只给时分的推断）。"""
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    if not raw or len(raw) > 18:
        return None
    now = now or datetime.now()
    for rx, kind in _PATTERNS:
        m = rx.match(raw)
        if not m:
            continue
        g = m.groupdict()
        try:
            H, M = int(g["H"]), int(g["M"])
            if not (0 <= H <= 23 and 0 <= M <= 59):
                return None
            if kind == "ymd_hm":
                return datetime(int(g["y"]), int(g["m"]), int(g["d"]), H, M)
            if kind == "md_hm":
                dt = datetime(now.year, int(g["m"]), int(g["d"]), H, M)
                return dt if dt <= now + timedelta(minutes=1) else dt.replace(year=now.year - 1)
            if kind == "rel_hm":
                days = 2 if raw.startswith("前天") else 1
                return (now - timedelta(days=days)).replace(hour=H, minute=M, second=0, microsecond=0)
            if kind == "week_hm":
                target = _WEEK.get(g["w"], 0)
                back = (now.weekday() - target) % 7
                dt = (now - timedelta(days=back)).replace(hour=H, minute=M, second=0, microsecond=0)
                if dt > now + timedelta(minutes=1):
                    dt -= timedelta(days=7)
                return dt
            if kind == "hm":
                dt = now.replace(hour=H, minute=M, second=0, microsecond=0)
                if dt > now + timedelta(minutes=2):
                    dt -= timedelta(days=1)
                return dt
        except ValueError:
            return None
    return None


def fmt(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%d %H:%M") if dt else ""
