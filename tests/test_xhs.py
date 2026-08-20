from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import xhs_discovery
import xhs_fetch


class XhsTests(unittest.TestCase):
    def test_parse_feed_and_pick(self):
        state = {
            "feed": {
                "feeds": [
                    {
                        "id": "note1",
                        "xsecToken": "token1",
                        "noteCard": {
                            "displayTitle": "测试笔记",
                            "type": "normal",
                            "user": {"nickname": "作者"},
                            "interactInfo": {"likedCount": "12"},
                        },
                    }
                ]
            }
        }
        html = "<script>window.__INITIAL_STATE__ = " + json.dumps(state) + "</script>"
        items = xhs_discovery.parse_feed(html)
        self.assertEqual("note1", items[0]["id"])
        self.assertIn("xsec_token=token1", items[0]["url"])
        self.assertEqual([], xhs_discovery.pick_candidates(items, {"note1"}))

    def test_parse_note(self):
        note = {
            "noteData": {
                "data": {
                    "noteData": {
                        "title": "标题",
                        "desc": "正文",
                        "user": {"nickname": "作者"},
                        "interactInfo": {"likedCount": 2},
                        "imageList": [],
                    },
                    "commentData": {"comments": []},
                }
            }
        }
        html = "<script>window.__INITIAL_STATE__ = " + json.dumps(note) + "</script>"
        info = xhs_fetch.parse_note(html)
        self.assertIsNotNone(info)
        self.assertEqual("正文", info["description"])

    def test_real_jpeg_normalization(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        source = io.BytesIO()
        Image.new("RGBA", (64, 64), (255, 0, 0, 128)).save(source, format="PNG")
        output = xhs_fetch.normalize_image_to_jpeg(source.getvalue())
        self.assertTrue(output.startswith(b"\xff\xd8\xff"))
        with Image.open(io.BytesIO(output)) as image:
            self.assertEqual("JPEG", image.format)
            self.assertEqual("RGB", image.mode)


if __name__ == "__main__":
    unittest.main()
