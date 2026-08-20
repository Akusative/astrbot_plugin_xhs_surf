# -*- coding: utf-8 -*-
"""主对话历史写回标记、上下文清洗和有限遗忘。"""

from __future__ import annotations

import json
from typing import Any

SHARE_MARKER = "[XHS_SURF_SHARE_V1]"


def message_role(message: Any) -> str:
    if hasattr(message, "to_dict"):
        message = message.to_dict()
    return str(message.get("role") or "") if isinstance(message, dict) else ""


def message_text(message: Any) -> str:
    if hasattr(message, "to_dict"):
        message = message.to_dict()
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks = []
        for segment in content:
            if isinstance(segment, dict):
                chunks.append(str(segment.get("text") or segment.get("content") or ""))
            elif hasattr(segment, "text"):
                chunks.append(str(getattr(segment, "text") or ""))
            elif isinstance(segment, str):
                chunks.append(segment)
        return "".join(chunks)
    return "" if content is None else str(content)


def sanitize_contexts(history: list[Any]) -> list[dict[str, str]]:
    contexts = []
    for message in history or []:
        role = message_role(message)
        content = message_text(message)
        if role in {"user", "assistant", "system"} and content.strip():
            contexts.append({"role": role, "content": content})
    return contexts


def make_history_pair(
    title: str,
    url: str,
    summary: str,
    final_message: str,
) -> tuple[dict[str, str], dict[str, str]]:
    user_content = (
        f"{SHARE_MARKER}\n"
        f"你刚主动分享了一篇小红书笔记。\n"
        f"标题：{title}\n链接：{url}\n内容重点：{summary}"
    )
    return (
        {"role": "user", "content": user_content},
        {"role": "assistant", "content": final_message},
    )


def _share_pair_indexes(history: list[Any]) -> list[int]:
    indexes = []
    for index in range(len(history) - 1):
        if message_role(history[index]) != "user":
            continue
        if not message_text(history[index]).startswith(SHARE_MARKER):
            continue
        if message_role(history[index + 1]) != "assistant":
            continue
        indexes.append(index)
    return indexes


def last_assistant_text(history: list[Any]) -> str:
    for message in reversed(history or []):
        if message_role(message) == "assistant" and message_text(message).strip():
            return message_text(message).strip()
    return ""


def prune_share_pairs(history: list[Any], keep: int) -> tuple[list[Any], int]:
    """只删除本插件旧分享对；``keep=0`` 表示全部保留。"""
    if keep <= 0:
        return list(history), 0
    indexes = _share_pair_indexes(history)
    if len(indexes) <= keep:
        return list(history), 0
    drop: set[int] = set()
    for index in indexes[:-keep]:
        drop.add(index)
        drop.add(index + 1)
    result = [message for index, message in enumerate(history) if index not in drop]
    if last_assistant_text(result) != last_assistant_text(history):
        raise ValueError("遗忘会改变最后一条 assistant，已拒绝")
    if len(result) != len(history) - len(drop):
        raise ValueError("遗忘条数校验失败")
    return result, len(drop) // 2


def histories_equal(left: list[Any], right: list[Any]) -> bool:
    def normalize(items: list[Any]) -> str:
        serializable = []
        for item in items or []:
            if hasattr(item, "to_dict"):
                item = item.to_dict()
            serializable.append(item)
        return json.dumps(serializable, ensure_ascii=False, sort_keys=True, default=str)

    return normalize(left) == normalize(right)
