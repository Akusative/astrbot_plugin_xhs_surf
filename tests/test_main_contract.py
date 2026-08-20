from __future__ import annotations

import asyncio
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch


class FakeLogger:
    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass


class FakeConfig(dict):
    def save_config(self):
        self["_saved"] = True


class FakeFilter:
    class EventMessageType:
        PRIVATE_MESSAGE = "private"

    @staticmethod
    def _decorator(*args, **kwargs):
        return lambda function: function

    command = _decorator
    event_message_type = _decorator
    on_llm_request = _decorator
    on_llm_response = _decorator


class FakePlain:
    def __init__(self, text):
        self.text = text


class FakeMessageChain(list):
    pass


class FakeConversationManager:
    def __init__(self, history):
        self.history = list(history)

    async def add_message_pair(self, cid, user_message, assistant_message):
        self.history.extend([user_message, assistant_message])

    async def get_curr_conversation_id(self, umo):
        return "conversation-id"

    async def get_conversation(self, umo, conversation_id):
        return types.SimpleNamespace(history=list(self.history))

    async def update_conversation(self, unified_msg_origin, conversation_id, history):
        self.history = list(history)


class FakeContext:
    def __init__(self, history=None):
        self.conversation_manager = FakeConversationManager(history or [])
        self.sent = []

    async def get_current_chat_provider_id(self, umo):
        return "main-provider"

    async def send_message(self, umo, chain):
        self.sent.append((umo, chain))
        return True


class FakeEvent:
    def __init__(self, umo="p:PrivateMessage:1"):
        self.unified_msg_origin = umo

    def plain_result(self, text):
        return text


async def collect(generator):
    return [item async for item in generator]


def install_astrbot_stubs(data_dir: Path):
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    star = types.ModuleType("astrbot.api.star")
    event = types.ModuleType("astrbot.api.event")
    provider = types.ModuleType("astrbot.api.provider")
    core = types.ModuleType("astrbot.core")
    message = types.ModuleType("astrbot.core.message")
    components = types.ModuleType("astrbot.core.message.components")
    result = types.ModuleType("astrbot.core.message.message_event_result")

    class Star:
        def __init__(self, context=None):
            self.context = context

    class Context:
        pass

    class StarTools:
        @staticmethod
        def get_data_dir(name):
            return data_dir

    star.Star = Star
    star.Context = Context
    star.StarTools = StarTools
    star.register = lambda *args, **kwargs: (lambda cls: cls)
    api.star = star
    api.AstrBotConfig = FakeConfig
    api.logger = FakeLogger()
    event.AstrMessageEvent = object
    event.filter = FakeFilter()
    provider.ProviderRequest = object
    components.Plain = FakePlain
    result.MessageChain = FakeMessageChain

    sys.modules.update(
        {
            "astrbot": astrbot,
            "astrbot.api": api,
            "astrbot.api.star": star,
            "astrbot.api.event": event,
            "astrbot.api.provider": provider,
            "astrbot.core": core,
            "astrbot.core.message": message,
            "astrbot.core.message.components": components,
            "astrbot.core.message.message_event_result": result,
        }
    )


class MainContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        install_astrbot_stubs(Path(cls.temp.name))
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from astrbot_plugin_xhs_surf import history, main

        cls.history_module = history
        cls.main_module = main

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_target_validation(self):
        config = FakeConfig(reader_model_id="reader", targets=[])
        plugin = self.main_module.XhsSurfPlugin(FakeContext(), config)
        target = plugin._target_defaults("p:PrivateMessage:1")
        self.assertEqual("", plugin._validate_target(target))
        target["share_window_start"] = "99:00"
        self.assertIn("范围", plugin._validate_target(target))

    def test_history_write_and_forget(self):
        history_module = self.history_module
        normal = [
            {"role": "user", "content": "正常聊天"},
            {"role": "assistant", "content": "正常回复"},
        ]
        old1 = history_module.make_history_pair("旧1", "https://x/1", "重点1", "分享1")
        old2 = history_module.make_history_pair("旧2", "https://x/2", "重点2", "分享2")
        context = FakeContext([*normal, *old1, *old2])
        config = FakeConfig(reader_model_id="reader", targets=[])
        plugin = self.main_module.XhsSurfPlugin(context, config)
        target = plugin._target_defaults("p:PrivateMessage:1")
        target["history_keep_shares"] = 2
        ok, note = asyncio.run(
            plugin._write_history_and_forget(
                "p:PrivateMessage:1",
                "conversation-id",
                target,
                {"title": "新", "url": "https://x/3"},
                {"core_summary": "重点3"},
                "分享3",
            )
        )
        self.assertTrue(ok)
        self.assertIn("遗忘 1 次", note)
        joined = "\n".join(history_module.message_text(x) for x in context.conversation_manager.history)
        self.assertIn("正常聊天", joined)
        self.assertNotIn("旧1", joined)
        self.assertIn("旧2", joined)
        self.assertIn("分享3", joined)

    def test_enable_rejects_missing_reader_model(self):
        config = FakeConfig(enable=True, reader_model_id="", targets=[])
        plugin = self.main_module.XhsSurfPlugin(FakeContext(), config)
        output = asyncio.run(collect(plugin.cmd_enable(FakeEvent())))
        self.assertIn("开启失败", output[0])
        self.assertIn("阅读模型", output[0])

    def test_enable_and_disable_persist_target_switch(self):
        umo = "p:PrivateMessage:3"
        config = FakeConfig(enable=True, reader_model_id="reader", targets=[])
        plugin = self.main_module.XhsSurfPlugin(FakeContext(), config)
        enabled = asyncio.run(collect(plugin.cmd_enable(FakeEvent(umo))))
        self.assertIn("已开启", enabled[0])
        self.assertTrue(plugin._find_target(umo)["enabled"])
        disabled = asyncio.run(collect(plugin.cmd_disable(FakeEvent(umo))))
        self.assertIn("已关闭", disabled[0])
        self.assertFalse(plugin._find_target(umo)["enabled"])
        self.assertTrue(config["_saved"])

    def test_test_command_returns_failure_stage_and_reason(self):
        umo = "p:PrivateMessage:4"
        target = self.main_module.XhsSurfPlugin._target_defaults(umo)
        config = FakeConfig(enable=True, reader_model_id="reader", targets=[target])
        plugin = self.main_module.XhsSurfPlugin(FakeContext(), config)
        with patch.object(
            plugin,
            "_run_scan",
            AsyncMock(
                return_value={
                    "ok": False,
                    "stage": "小模型分析",
                    "reason": "结构化结果无效",
                }
            ),
        ):
            output = asyncio.run(collect(plugin.cmd_test(FakeEvent(umo))))
        self.assertIn("小模型分析", output[0])
        self.assertIn("结构化结果无效", output[0])

    def test_query_reports_counts_and_switches(self):
        query_umo = "p:PrivateMessage:2"
        target = {
            "enabled": True,
            "umo": query_umo,
            "daily_scan_count": 4,
            "daily_share_limit": 2,
            "share_window_start": "09:00",
            "share_window_end": "23:00",
            "history_keep_shares": 0,
        }
        config = FakeConfig(enable=True, reader_model_id="reader", targets=[target])
        plugin = self.main_module.XhsSurfPlugin(FakeContext(), config)
        output = asyncio.run(collect(plugin.cmd_query(FakeEvent(query_umo))))
        self.assertIn("今日扫描：0/4", output[0])
        self.assertIn("今日分享：0/2", output[0])
        self.assertIn("主历史保留：全部", output[0])

    def test_official_scan_sends_plain_text_and_writes_history(self):
        umo = "p:PrivateMessage:1"
        target = self.main_module.XhsSurfPlugin._target_defaults(umo)
        target.update(
            {
                "share_window_start": "00:00",
                "share_window_end": "00:00",
                "min_quiet_after_user_minutes": 0,
            }
        )
        config = FakeConfig(
            enable=True,
            reader_model_id="reader",
            targets=[target],
            xhs_channels=["推荐"],
            candidates_per_scan=1,
            max_images_per_note=0,
        )
        context = FakeContext(
            [
                {"role": "user", "content": "你好"},
                {"role": "assistant", "content": "你好呀"},
            ]
        )
        plugin = self.main_module.XhsSurfPlugin(context, config)
        plugin.system_prompts[umo] = "保持当前人设"
        plugin._ensure_schedule(target, __import__("datetime").datetime.now())
        item = {
            "id": "n1",
            "url": "https://www.xiaohongshu.com/explore/n1",
            "title": "有意思的一条",
            "channel": "推荐",
        }
        reader_json = (
            '{"topic":"生活","core_summary":"一个具体发现",'
            '"interesting_points":["重点"],"image_findings":[],"useful_details":[],'
            '"user_relevance":"值得聊","ad_risk":"low","uncertainties":[],'
            '"recommendation_score":90}'
        )
        selector_json = (
            '{"decision":"SHARE","selected_index":0,'
            '"message":"我刚刷到一个挺有意思的发现。","reason":"内容具体"}'
        )
        with (
            patch.object(
                self.main_module.xhs_discovery,
                "discover",
                AsyncMock(return_value=("推荐", [item])),
            ),
            patch.object(
                self.main_module.xhs_discovery,
                "pick_candidates",
                return_value=[item],
            ),
            patch.object(
                self.main_module.xhs_fetch,
                "fetch_note_info",
                AsyncMock(return_value={"description": "内容", "image_urls": []}),
            ),
            patch.object(
                self.main_module.xhs_fetch,
                "note_to_text",
                return_value="正文：内容",
            ),
            patch.object(plugin, "_reader_model_call", AsyncMock(return_value=reader_json)),
            patch.object(plugin, "_selector_model_call", AsyncMock(return_value=selector_json)),
        ):
            result = asyncio.run(plugin._run_scan(target, test_mode=False))
        self.assertTrue(result["delivered"])
        self.assertEqual(1, len(context.sent))
        chain = context.sent[0][1]
        self.assertEqual(1, len(chain))
        self.assertIsInstance(chain[0], FakePlain)
        self.assertIn(item["url"], chain[0].text)
        joined = "\n".join(
            self.history_module.message_text(message)
            for message in context.conversation_manager.history
        )
        self.assertIn(self.history_module.SHARE_MARKER, joined)
        self.assertIn("我刚刷到", joined)


if __name__ == "__main__":
    unittest.main()
