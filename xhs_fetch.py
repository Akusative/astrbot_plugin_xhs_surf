# -*- coding: utf-8 -*-
"""小红书公开笔记详情的只读解析和安全图片归一化。"""

from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import os
import re
import tempfile
import warnings
from typing import Any

MOBILE_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 "
    "Mobile/15E148 Safari/604.1"
)
STATE_RE = re.compile(
    r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*</script>", re.DOTALL
)
MAX_IMAGE_SIDE = 2048
MAX_IMAGE_PIXELS = 40_000_000
TEMP_PREFIX = "astrbot_xhs_surf_"


class FetchError(RuntimeError):
    """公开笔记或图片抓取失败。"""


async def _curl_bytes(url: str, timeout: int, proxy: str = "") -> bytes:
    args = [
        "curl",
        "-sS",
        "-L",
        "--fail",
        "--compressed",
        "--max-time",
        str(max(1, int(timeout))),
        "-A",
        MOBILE_USER_AGENT,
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
        raise FetchError("系统中未找到 curl") from exc
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        raise FetchError(detail or f"curl 退出码 {process.returncode}")
    return stdout


async def fetch_html(url: str, timeout: int = 20, proxy: str = "") -> str:
    data = await _curl_bytes(url, timeout=timeout, proxy=proxy)
    return data.decode("utf-8", errors="replace")


def _format_time(value: Any) -> str:
    try:
        timestamp = int(value)
        if timestamp > 10_000_000_000:
            timestamp //= 1000
        return dt.datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def _nickname(user: Any) -> str:
    if not isinstance(user, dict):
        return "匿名"
    return str(user.get("nickname") or user.get("nickName") or "匿名")


def _pick_note(state: dict[str, Any]) -> dict[str, Any] | None:
    note_data = state.get("noteData") or {}
    note = ((note_data.get("data") or {}).get("noteData"))
    if isinstance(note, dict):
        return note
    detail_map = ((state.get("note") or {}).get("noteDetailMap") or {})
    if isinstance(detail_map, dict):
        for value in detail_map.values():
            if isinstance(value, dict) and isinstance(value.get("note"), dict):
                return value["note"]
    return None


def parse_note(html: str) -> dict[str, Any] | None:
    match = STATE_RE.search(html or "")
    if not match:
        return None
    try:
        state = json.loads(re.sub(r"\bundefined\b", "null", match.group(1)))
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(state, dict):
        return None
    note = _pick_note(state)
    if not note:
        return None

    note_data = state.get("noteData") or {}
    comment_data = ((note_data.get("data") or {}).get("commentData") or {})
    comments = comment_data.get("comments") or (comment_data.get("data") or {}).get("comments") or []
    interaction = note.get("interactInfo") or {}

    image_urls: list[str] = []
    for image in note.get("imageList") or []:
        if not isinstance(image, dict):
            continue
        detail = next(
            (
                entry
                for entry in image.get("infoList") or []
                if isinstance(entry, dict) and entry.get("imageScene") == "H5_DTL"
            ),
            None,
        )
        image_url = (detail or {}).get("url") or image.get("url") or ""
        if image_url:
            image_urls.append(str(image_url))

    parsed_comments: list[dict[str, Any]] = []
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        replies = [
            {
                "author": _nickname(reply.get("user")),
                "content": str(reply.get("content") or "").replace("\n", " "),
            }
            for reply in comment.get("subComments") or []
            if isinstance(reply, dict)
        ]
        parsed_comments.append(
            {
                "author": _nickname(comment.get("user")),
                "content": str(comment.get("content") or "").replace("\n", " "),
                "replies": replies,
            }
        )

    tags = [
        str(tag["name"])
        for tag in note.get("tagList") or []
        if isinstance(tag, dict) and tag.get("name")
    ]
    return {
        "title": str(note.get("title") or "(无标题)"),
        "author": _nickname(note.get("user")),
        "date": _format_time(note.get("time")),
        "type": str(note.get("type") or ""),
        "description": str(note.get("desc") or ""),
        "tags": tags,
        "likes": interaction.get("likedCount") or 0,
        "collects": interaction.get("collectedCount") or 0,
        "comment_count": interaction.get("commentCount") or comment_data.get("commentCount") or 0,
        "shares": interaction.get("shareCount") or 0,
        "image_count": len(note.get("imageList") or []),
        "image_urls": image_urls,
        "comments": parsed_comments,
    }


def _clean_external_text(value: Any) -> str:
    text = str(value or "").replace("\x00", "")
    text = text.replace("【", "〖").replace("】", "〗")
    return re.sub(r"</?xhs_(?:reference|note)\b[^>]*>", "", text, flags=re.I)


def note_to_text(
    info: dict[str, Any], max_description: int = 1800, max_comments: int = 6
) -> str:
    note_type = "视频帖（仅文字与封面）" if info.get("type") == "video" else "图文帖"
    lines = [
        f"标题：{_clean_external_text(info.get('title'))}",
        f"作者：{_clean_external_text(info.get('author'))}",
        f"发布日期：{_clean_external_text(info.get('date')) or '未知'}",
        f"类型：{note_type}；图片：{info.get('image_count', 0)} 张",
        (
            f"互动：点赞 {info.get('likes', 0)}；收藏 {info.get('collects', 0)}；"
            f"评论 {info.get('comment_count', 0)}；分享 {info.get('shares', 0)}"
        ),
    ]
    if info.get("tags"):
        lines.append("话题：" + " ".join(f"#{_clean_external_text(tag)}" for tag in info["tags"]))
    description = _clean_external_text(info.get("description")).strip()
    if len(description) > max_description:
        description = description[:max_description] + "……（正文过长已截断）"
    lines.extend(["", "正文：", description or "（无正文）"])
    comments = (info.get("comments") or [])[:max_comments]
    if comments:
        lines.extend(["", f"首屏评论（展示 {len(comments)} 条）："])
        for comment in comments:
            lines.append(
                f"- {_clean_external_text(comment.get('author'))}："
                f"{_clean_external_text(comment.get('content'))}"
            )
            for reply in comment.get("replies") or []:
                lines.append(
                    f"  回复（{_clean_external_text(reply.get('author'))}）："
                    f"{_clean_external_text(reply.get('content'))}"
                )
    return "\n".join(lines)


async def fetch_note_info(
    url: str, timeout: int = 20, proxy: str = ""
) -> dict[str, Any] | None:
    return parse_note(await fetch_html(url, timeout=timeout, proxy=proxy))


def normalize_image_to_jpeg(data: bytes, max_side: int = MAX_IMAGE_SIDE) -> bytes:
    """真实解码并统一编码为 JPEG，杜绝声明类型与内容不一致。"""
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise RuntimeError("图片分析需要 Pillow") from exc
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data)) as source:
            source.seek(0)
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise ValueError("图片像素数量超过安全上限")
            source.load()
            image = ImageOps.exif_transpose(source)
            if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                rgba = image.convert("RGBA")
                rgb = Image.new("RGB", rgba.size, "white")
                rgb.paste(rgba, mask=rgba.getchannel("A"))
                image = rgb
            else:
                image = image.convert("RGB")
            max_side = max(256, int(max_side))
            image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=90, optimize=True)
    jpeg = output.getvalue()
    if not jpeg.startswith(b"\xff\xd8\xff"):
        raise ValueError("JPEG 转码结果文件头校验失败")
    return jpeg


async def download_images(
    urls: list[str], max_images: int = 3, timeout: int = 20, proxy: str = ""
) -> list[str]:
    paths: list[str] = []
    for url in urls[: max(0, int(max_images))]:
        try:
            data = await _curl_bytes(url, timeout=timeout, proxy=proxy)
            if len(data) < 1000:
                continue
            jpeg = normalize_image_to_jpeg(data)
            fd, path = tempfile.mkstemp(prefix=TEMP_PREFIX, suffix=".jpg")
            with os.fdopen(fd, "wb") as file:
                file.write(jpeg)
            paths.append(path)
        except Exception:
            continue
    return paths


def cleanup_files(paths: list[str]) -> None:
    temp_root = os.path.realpath(tempfile.gettempdir())
    for path in paths or []:
        try:
            resolved = os.path.realpath(path)
            if os.path.commonpath([temp_root, resolved]) != temp_root:
                continue
            if os.path.basename(resolved).startswith(TEMP_PREFIX):
                os.remove(resolved)
        except (OSError, ValueError):
            continue
