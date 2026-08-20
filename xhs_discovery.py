# -*- coding: utf-8 -*-
"""免登录发现小红书公开推荐与频道笔记。"""

from __future__ import annotations

import asyncio
import json
import random
import re
from typing import Any

PC_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)
STATE_RE = re.compile(
    r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*</script>", re.DOTALL
)

CHANNELS = {
    "homefeed.fashion_v3": "穿搭",
    "homefeed.food_v3": "美食",
    "homefeed.cosmetics_v3": "彩妆",
    "homefeed.movie_and_tv_v3": "影视",
    "homefeed.career_v3": "职场",
    "homefeed.love_v3": "情感",
    "homefeed.household_product_v3": "家居",
    "homefeed.gaming_v3": "游戏",
    "homefeed.travel_v3": "旅行",
    "homefeed.fitness_v3": "健身",
    "homefeed.video_v3": "视频",
}
RECOMMEND_LABEL = "推荐"
CHANNEL_LABELS = [RECOMMEND_LABEL, *CHANNELS.values()]
_LABEL_TO_ID = {label: channel_id for channel_id, label in CHANNELS.items()}


class DiscoveryError(RuntimeError):
    """公开信息流发现失败。"""


async def _curl_text(url: str, timeout: int = 20, proxy: str = "") -> str:
    args = [
        "curl",
        "-sS",
        "-L",
        "--fail",
        "--compressed",
        "--max-time",
        str(max(1, int(timeout))),
        "-A",
        PC_USER_AGENT,
    ]
    if proxy:
        args.extend(["-x", proxy])
    args.append(url)
    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise DiscoveryError("系统中未找到 curl") from exc
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        raise DiscoveryError(detail or f"curl 退出码 {process.returncode}")
    return stdout.decode("utf-8", errors="replace")


def parse_feed(html: str) -> list[dict[str, Any]]:
    """解析公开信息流页面；结构不匹配时返回空列表。"""
    match = STATE_RE.search(html or "")
    if not match:
        return []
    try:
        state = json.loads(re.sub(r"\bundefined\b", "null", match.group(1)))
    except (json.JSONDecodeError, TypeError):
        return []
    feeds = ((state.get("feed") or {}).get("feeds")) if isinstance(state, dict) else None
    if isinstance(feeds, dict):
        feeds = feeds.get("_value")
    if not isinstance(feeds, list):
        return []

    results: list[dict[str, Any]] = []
    for item in feeds:
        if not isinstance(item, dict):
            continue
        note_id = str(item.get("id") or "").strip()
        token = str(item.get("xsecToken") or "").strip()
        if not note_id or not token:
            continue
        card = item.get("noteCard") or {}
        user = card.get("user") or {}
        results.append(
            {
                "source": "小红书",
                "id": note_id,
                "url": (
                    f"https://www.xiaohongshu.com/explore/{note_id}"
                    f"?xsec_token={token}&xsec_source=pc_feed"
                ),
                "title": str(card.get("displayTitle") or "(无标题)"),
                "author": str(user.get("nickname") or user.get("nickName") or "匿名"),
                "likes": str((card.get("interactInfo") or {}).get("likedCount") or "0"),
                "is_video": card.get("type") == "video",
            }
        )
    return results


async def discover(
    channel_labels: list[str] | None = None,
    timeout: int = 20,
    proxy: str = "",
    rng: random.Random | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """随机选择一个允许频道并返回 ``(频道名, 候选列表)``。"""
    allowed = [label for label in (channel_labels or []) if label in CHANNEL_LABELS]
    labels = allowed or [RECOMMEND_LABEL]
    picker = rng or random
    label = picker.choice(labels)
    url = "https://www.xiaohongshu.com/explore"
    if label != RECOMMEND_LABEL:
        url += f"?channel_id={_LABEL_TO_ID[label]}"
    html = await _curl_text(url, timeout=timeout, proxy=proxy)
    items = parse_feed(html)
    for item in items:
        item["channel"] = label
    return label, items


def pick_candidates(
    items: list[dict[str, Any]],
    seen_keys: set[str],
    max_items: int = 8,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """排除见过的候选，优先图文笔记并随机化同类顺序。"""
    fresh = [
        item
        for item in items
        if str(item.get("url") or "") not in seen_keys
        and str(item.get("id") or "") not in seen_keys
    ]
    picker = rng or random
    images = [item for item in fresh if not item.get("is_video")]
    videos = [item for item in fresh if item.get("is_video")]
    picker.shuffle(images)
    picker.shuffle(videos)
    return (images + videos)[: max(0, int(max_items))]
