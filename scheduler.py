# -*- coding: utf-8 -*-
"""每日冲浪时刻和跨午夜分享窗口。"""

from __future__ import annotations

import datetime as dt
import hashlib
import random


def parse_hhmm(value: str) -> tuple[int, int]:
    parts = str(value or "").strip().split(":")
    if len(parts) != 2:
        raise ValueError("时间必须使用 HH:MM 格式")
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise ValueError("时间必须使用 HH:MM 格式") from exc
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError("时间超出有效范围")
    return hour, minute


def service_day(now: dt.datetime, start: str, end: str) -> dt.date:
    """返回当前时刻所属的分享窗口日期。跨午夜窗口按开始日归属。"""
    start_hm = parse_hhmm(start)
    end_hm = parse_hhmm(end)
    if start_hm < end_hm or start_hm == end_hm:
        return now.date()
    if (now.hour, now.minute) < end_hm:
        return now.date() - dt.timedelta(days=1)
    return now.date()


def window_bounds(day: dt.date, start: str, end: str) -> tuple[dt.datetime, dt.datetime]:
    start_hm = parse_hhmm(start)
    end_hm = parse_hhmm(end)
    begin = dt.datetime.combine(day, dt.time(*start_hm))
    if start_hm == end_hm:
        finish = begin + dt.timedelta(days=1)
    else:
        finish_day = day if start_hm < end_hm else day + dt.timedelta(days=1)
        finish = dt.datetime.combine(finish_day, dt.time(*end_hm))
    return begin, finish


def in_window(now: dt.datetime, start: str, end: str) -> bool:
    day = service_day(now, start, end)
    begin, finish = window_bounds(day, start, end)
    return begin <= now < finish


def build_daily_slots(
    umo: str,
    day: dt.date,
    start: str,
    end: str,
    count: int,
) -> list[float]:
    """为目标和日期生成稳定、均匀随机的扫描时刻。"""
    count = max(0, min(int(count or 0), 48))
    if count == 0:
        return []
    begin, finish = window_bounds(day, start, end)
    span = (finish - begin).total_seconds()
    if span <= 0:
        return []
    seed_text = f"{umo}|{day.isoformat()}|{start}|{end}|{count}"
    seed = int(hashlib.sha256(seed_text.encode("utf-8")).hexdigest()[:16], 16)
    rng = random.Random(seed)
    segment = span / count
    slots = []
    for index in range(count):
        left = index * segment
        right = (index + 1) * segment
        offset = rng.uniform(left + segment * 0.15, right - segment * 0.15)
        slots.append((begin + dt.timedelta(seconds=offset)).timestamp())
    return sorted(slots)


def format_slot(timestamp: float | None) -> str:
    if not timestamp:
        return "无"
    try:
        return dt.datetime.fromtimestamp(float(timestamp)).strftime("%m-%d %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return "无"
