"""匿名公开页实时烟雾测试；不属于默认单元测试。"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import xhs_discovery
import xhs_fetch


async def main() -> None:
    channel, items = await xhs_discovery.discover(["推荐"], timeout=30)
    if not items:
        raise RuntimeError("公开推荐页没有解析出候选")
    info = await xhs_fetch.fetch_note_info(items[0]["url"], timeout=30)
    if not info:
        raise RuntimeError("候选详情页解析失败")
    paths = await xhs_fetch.download_images(info.get("image_urls") or [], max_images=1, timeout=30)
    try:
        for path in paths:
            with open(path, "rb") as file:
                if not file.read(3).startswith(b"\xff\xd8\xff"):
                    raise RuntimeError("临时图片不是有效 JPEG 文件头")
        print(
            "LIVE_SMOKE_OK",
            f"channel={channel}",
            f"candidates={len(items)}",
            f"images_in_note={len(info.get('image_urls') or [])}",
            f"normalized_images={len(paths)}",
        )
    finally:
        xhs_fetch.cleanup_files(paths)
        if any(os.path.exists(path) for path in paths):
            raise RuntimeError("临时图片未清理干净")


if __name__ == "__main__":
    asyncio.run(main())
