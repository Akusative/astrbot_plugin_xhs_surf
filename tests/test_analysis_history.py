from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import analyzer
import history


class AnalyzerTests(unittest.TestCase):
    def test_reader_result(self):
        value = analyzer.parse_reader_result(
            json.dumps(
                {
                    "topic": "测试",
                    "core_summary": "有重点",
                    "interesting_points": ["细节一"],
                    "image_findings": [],
                    "useful_details": [],
                    "user_relevance": "可能有用",
                    "ad_risk": "low",
                    "uncertainties": [],
                    "recommendation_score": 88,
                },
                ensure_ascii=False,
            )
        )
        self.assertEqual(88, value["recommendation_score"])

    def test_reader_result_rejects_bad_risk(self):
        with self.assertRaises(analyzer.ModelOutputError):
            analyzer.parse_reader_result(
                '{"topic":"t","core_summary":"s","user_relevance":"r",'
                '"ad_risk":"unknown","recommendation_score":1}'
            )

    def test_selector_share_and_skip(self):
        shared = analyzer.parse_selector_result(
            '{"decision":"SHARE","selected_index":1,"message":"发它","reason":"有趣"}',
            2,
        )
        self.assertEqual(1, shared["selected_index"])
        skipped = analyzer.parse_selector_result(
            '{"decision":"SKIP","selected_index":-1,"message":"","reason":"一般"}',
            2,
        )
        self.assertEqual("SKIP", skipped["decision"])


class HistoryTests(unittest.TestCase):
    def _pair(self, index: int):
        return history.make_history_pair(
            f"标题{index}",
            f"https://www.xiaohongshu.com/explore/{index}",
            f"重点{index}",
            f"分享{index}",
        )

    def test_prune_only_marked_pairs(self):
        normal = [
            {"role": "user", "content": "普通聊天"},
            {"role": "assistant", "content": "普通回复"},
        ]
        first = self._pair(1)
        second = self._pair(2)
        third = self._pair(3)
        source = [*normal, *first, *second, *third]
        result, removed = history.prune_share_pairs(source, keep=2)
        self.assertEqual(1, removed)
        self.assertEqual("普通聊天", result[0]["content"])
        self.assertEqual("分享3", history.last_assistant_text(result))
        self.assertNotIn("标题1", "\n".join(history.message_text(x) for x in result))

    def test_zero_keeps_all(self):
        source = [*self._pair(1), *self._pair(2)]
        result, removed = history.prune_share_pairs(source, keep=0)
        self.assertEqual(source, result)
        self.assertEqual(0, removed)


if __name__ == "__main__":
    unittest.main()
