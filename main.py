# -*- coding: utf-8 -*-
"""AstrBot 小红书冲浪分享插件入口。"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import time
from pathlib import Path
from typing import Any

import astrbot.api.star as star
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest
from astrbot.core.message.components import Plain
from astrbot.core.message.message_event_result import MessageChain

from . import analyzer, history, scheduler, xhs_discovery, xhs_fetch
from .state import StateError, SurfStateStore

PLUGIN_NAME = "astrbot_plugin_xhs_surf"
LOG_PREFIX = "[小红书冲浪]"
TICK_SECONDS = 30
LATE_GRACE_SECONDS = 10 * 60


def _as_int(value: Any, default: int, minimum: int = 0, maximum: int = 10_000) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


@star.register(
    PLUGIN_NAME,
    "沈菀",
    "免登录浏览小红书公开内容，由小模型分析、主模型挑选并按人设分享文字和原链接",
    "v0.1.0",
)
class XhsSurfPlugin(star.Star):
    def __init__(self, context: star.Context, config: AstrBotConfig):
        super().__init__(context)
        self.context = context
        self.config = config
        self.data_dir = star.StarTools.get_data_dir(PLUGIN_NAME)
        self.state = SurfStateStore(self.data_dir / "surf_state.json")
        self.system_prompt_file = self.data_dir / "captured_system.json"
        self.system_prompts: dict[str, str] = self._load_json_dict(self.system_prompt_file)
        self.last_user_times: dict[str, float] = {}
        self._busy_targets: set[str] = set()
        self._tick_task: asyncio.Task | None = None
        self._warned_state_error = False

    @staticmethod
    def _load_json_dict(path: Path) -> dict[str, str]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                return {str(key): str(item) for key, item in value.items() if item}
        except FileNotFoundError:
            pass
        except Exception as exc:
            logger.warning(f"{LOG_PREFIX} 读取系统提示缓存失败：{exc}")
        return {}

    def _save_system_prompts(self) -> None:
        self.system_prompt_file.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.system_prompt_file.with_suffix(".json.tmp")
        temp_path.write_text(
            json.dumps(self.system_prompts, ensure_ascii=False), encoding="utf-8"
        )
        os.replace(temp_path, self.system_prompt_file)

    async def initialize(self):
        self._tick_task = asyncio.create_task(self._tick_loop())
        logger.info(
            f"{LOG_PREFIX} 定时循环已启动；全局开关="
            f"{'开' if self.config.get('enable', False) else '关'}。"
        )
        if not self.state.healthy:
            logger.error(f"{LOG_PREFIX} {self.state.load_error}；定时冲浪已安全停用。")

    async def terminate(self):
        if self._tick_task:
            self._tick_task.cancel()
            try:
                await self._tick_task
            except asyncio.CancelledError:
                pass
            self._tick_task = None
        logger.info(f"{LOG_PREFIX} 定时循环已停止。")

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    async def on_private_message(self, event: AstrMessageEvent, *args, **kwargs):
        self.last_user_times[event.unified_msg_origin] = time.time()

    @filter.on_llm_request()
    async def on_llm_request(
        self,
        event: AstrMessageEvent,
        request: ProviderRequest | None = None,
        *args,
        **kwargs,
    ):
        prompt = ""
        for candidate in (request, *args):
            value = getattr(candidate, "system_prompt", None)
            if value:
                prompt = str(value)
                break
        if prompt and self.system_prompts.get(event.unified_msg_origin) != prompt:
            self.system_prompts[event.unified_msg_origin] = prompt
            try:
                self._save_system_prompts()
            except OSError as exc:
                logger.warning(f"{LOG_PREFIX} 持久化系统提示失败：{exc}")

    @filter.on_llm_response()
    async def on_llm_response(self, event: AstrMessageEvent, response=None, *args, **kwargs):
        try:
            request = event.get_extra("provider_request")
        except Exception:
            request = None
        prompt = str(getattr(request, "system_prompt", "") or "")
        if prompt and self.system_prompts.get(event.unified_msg_origin) != prompt:
            self.system_prompts[event.unified_msg_origin] = prompt
            try:
                self._save_system_prompts()
            except OSError as exc:
                logger.warning(f"{LOG_PREFIX} 持久化系统提示失败：{exc}")

    def _target_configs(self) -> list[dict[str, Any]]:
        targets = self.config.get("targets", [])
        return [target for target in targets if isinstance(target, dict)] if isinstance(targets, list) else []

    def _find_target(self, umo: str) -> dict[str, Any] | None:
        for target in self._target_configs():
            if str(target.get("umo") or "").strip() == umo:
                return target
        return None

    def _enabled_targets(self) -> list[dict[str, Any]]:
        return [
            target
            for target in self._target_configs()
            if target.get("enabled", True) and str(target.get("umo") or "").strip()
        ]

    @staticmethod
    def _target_defaults(umo: str) -> dict[str, Any]:
        return {
            "enabled": True,
            "umo": umo,
            "daily_scan_count": 4,
            "daily_share_limit": 2,
            "share_window_start": "09:00",
            "share_window_end": "23:00",
            "min_quiet_after_user_minutes": 30,
            "history_keep_shares": 3,
            "interest_prompt": "",
        }

    def _target_numbers(self, target: dict[str, Any]) -> dict[str, int]:
        return {
            "daily_scan_count": _as_int(target.get("daily_scan_count"), 4, 0, 48),
            "daily_share_limit": _as_int(target.get("daily_share_limit"), 2, 0, 48),
            "min_quiet_after_user_minutes": _as_int(
                target.get("min_quiet_after_user_minutes"), 30, 0, 1440
            ),
            "history_keep_shares": _as_int(target.get("history_keep_shares"), 3, 0, 500),
        }

    def _validate_target(self, target: dict[str, Any]) -> str:
        umo = str(target.get("umo") or "").strip()
        if len(umo.split(":")) != 3:
            return "目标 UMO 格式无效，应从目标私聊的 /sid 输出完整复制"
        try:
            scheduler.parse_hhmm(str(target.get("share_window_start") or "09:00"))
            scheduler.parse_hhmm(str(target.get("share_window_end") or "23:00"))
        except ValueError as exc:
            return str(exc)
        if not str(self.config.get("reader_model_id") or "").strip():
            return "尚未选择小红书阅读模型"
        return ""

    def _ensure_schedule(self, target: dict[str, Any], now: dt.datetime) -> dict[str, Any]:
        umo = str(target.get("umo") or "").strip()
        start = str(target.get("share_window_start") or "09:00")
        end = str(target.get("share_window_end") or "23:00")
        day = scheduler.service_day(now, start, end)
        count = self._target_numbers(target)["daily_scan_count"]
        slots = scheduler.build_daily_slots(umo, day, start, end, count)
        return self.state.ensure_day(umo, day.isoformat(), slots)

    async def _tick_loop(self):
        while True:
            await asyncio.sleep(TICK_SECONDS)
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(f"{LOG_PREFIX} 定时检查异常：{exc}", exc_info=True)

    async def _tick(self):
        if not self.config.get("enable", False):
            return
        if not self.state.healthy:
            if not self._warned_state_error:
                logger.error(f"{LOG_PREFIX} {self.state.load_error}；本轮跳过。")
                self._warned_state_error = True
            return
        now = dt.datetime.now()
        for target in self._enabled_targets():
            umo = str(target.get("umo") or "").strip()
            if umo in self._busy_targets:
                continue
            invalid = self._validate_target(target)
            if invalid:
                continue
            self._ensure_schedule(target, now)
            slot = self.state.claim_due_slot(umo, time.time(), LATE_GRACE_SECONDS)
            if slot is None:
                continue
            self._busy_targets.add(umo)
            try:
                try:
                    result = await self._run_scan(target, test_mode=False)
                except Exception as exc:
                    result = self._record_failure(umo, "未捕获异常", str(exc), True)
                try:
                    self.state.finish_slot(
                        umo,
                        slot,
                        result.get("outcome") or result.get("stage") or "done",
                    )
                except Exception as exc:
                    logger.error(f"{LOG_PREFIX} {umo} 扫描完成但计数写入失败：{exc}")
            finally:
                self._busy_targets.discard(umo)

    async def _reader_model_call(self, prompt: str, image_paths: list[str]) -> str:
        provider_id = str(self.config.get("reader_model_id") or "").strip()
        if not provider_id:
            raise RuntimeError("尚未选择小红书阅读模型")
        response = await self.context.llm_generate(
            chat_provider_id=provider_id,
            prompt=prompt,
            image_urls=image_paths or None,
        )
        text = str(getattr(response, "completion_text", "") or "").strip()
        if not text:
            raise RuntimeError("小模型返回空内容")
        return text

    async def _conversation_request(self, umo: str) -> dict[str, Any]:
        conversation_id = await self.context.conversation_manager.get_curr_conversation_id(umo)
        if not conversation_id:
            raise RuntimeError("当前目标还没有主对话记录")
        conversation = await self.context.conversation_manager.get_conversation(umo, conversation_id)
        raw_history = getattr(conversation, "history", None) if conversation else None
        if isinstance(raw_history, str):
            try:
                raw_history = json.loads(raw_history)
            except (json.JSONDecodeError, TypeError) as exc:
                raise RuntimeError("主对话历史无法解析") from exc
        if not isinstance(raw_history, list):
            raw_history = []
        system_prompt = self.system_prompts.get(umo, "")
        if not system_prompt:
            raise RuntimeError("尚未捕获该会话的系统提示，请先和 Bot 正常聊一句")
        provider_id = await self.context.get_current_chat_provider_id(umo)
        return {
            "conversation_id": conversation_id,
            "history": raw_history,
            "contexts": history.sanitize_contexts(raw_history),
            "system_prompt": system_prompt,
            "provider_id": provider_id,
        }

    async def _selector_model_call(
        self,
        request: dict[str, Any],
        prompt: str,
    ) -> str:
        response = await self.context.llm_generate(
            chat_provider_id=request["provider_id"],
            prompt=prompt,
            contexts=request["contexts"],
            system_prompt=request["system_prompt"],
        )
        text = str(getattr(response, "completion_text", "") or "").strip()
        if not text:
            raise RuntimeError("主模型返回空内容")
        return text

    def _record_failure(self, umo: str, stage: str, reason: str, official: bool) -> dict[str, Any]:
        if official and self.state.healthy:
            try:
                self.state.record_failure(umo, stage, reason)
            except Exception:
                pass
        logger.warning(f"{LOG_PREFIX} {umo} 在 {stage} 失败：{reason}")
        return {"ok": False, "stage": stage, "reason": reason, "outcome": "failed"}

    async def _write_history_and_forget(
        self,
        umo: str,
        conversation_id: str,
        target: dict[str, Any],
        item: dict[str, Any],
        analysis_result: dict[str, Any],
        final_message: str,
    ) -> tuple[bool, str]:
        user_message, assistant_message = history.make_history_pair(
            str(item.get("title") or ""),
            str(item.get("url") or ""),
            str(analysis_result.get("core_summary") or ""),
            final_message,
        )
        try:
            await self.context.conversation_manager.add_message_pair(
                cid=conversation_id,
                user_message=user_message,
                assistant_message=assistant_message,
            )
        except Exception as exc:
            return False, f"主历史追加失败：{exc}"

        keep = self._target_numbers(target)["history_keep_shares"]
        if keep == 0:
            return True, ""
        try:
            first = await self.context.conversation_manager.get_conversation(umo, conversation_id)
            first_history = getattr(first, "history", None) if first else None
            if isinstance(first_history, str):
                first_history = json.loads(first_history)
            if not isinstance(first_history, list):
                return True, "遗忘跳过：读取不到列表历史"
            pruned, removed = history.prune_share_pairs(first_history, keep)
            if removed == 0:
                return True, ""
            second = await self.context.conversation_manager.get_conversation(umo, conversation_id)
            second_history = getattr(second, "history", None) if second else None
            if isinstance(second_history, str):
                second_history = json.loads(second_history)
            if not isinstance(second_history, list) or not history.histories_equal(
                first_history, second_history
            ):
                return True, "遗忘跳过：历史在校验期间发生变化"
            await self.context.conversation_manager.update_conversation(
                unified_msg_origin=umo,
                conversation_id=conversation_id,
                history=pruned,
            )
            return True, f"已遗忘 {removed} 次旧分享"
        except Exception as exc:
            return True, f"遗忘跳过：{exc}"

    async def _run_scan(self, target: dict[str, Any], test_mode: bool) -> dict[str, Any]:
        umo = str(target.get("umo") or "").strip()
        official = not test_mode
        invalid = self._validate_target(target)
        if invalid:
            return self._record_failure(umo, "配置", invalid, official)
        if not self.state.healthy:
            return self._record_failure(umo, "状态", self.state.load_error, False)

        user_snapshot = self.last_user_times.get(umo, 0.0)
        timeout = _as_int(self.config.get("fetch_timeout_seconds"), 20, 5, 120)
        proxy = str(self.config.get("proxy") or "").strip()
        max_images = _as_int(self.config.get("max_images_per_note"), 3, 0, 9)
        candidate_limit = _as_int(self.config.get("candidates_per_scan"), 3, 1, 8)
        channels = self.config.get("xhs_channels") or ["推荐"]
        seen_retention_days = _as_int(
            self.config.get("seen_retention_days"), 90, 0, 3650
        )
        seen_max_items = _as_int(self.config.get("seen_max_items"), 500, 20, 5000)

        try:
            channel, discovered = await xhs_discovery.discover(
                channels, timeout=timeout, proxy=proxy
            )
        except Exception as exc:
            return self._record_failure(umo, "公开候选发现", str(exc), official)
        if not discovered:
            return self._record_failure(umo, "公开候选发现", "当前页面没有可解析的公开候选", official)
        candidates = xhs_discovery.pick_candidates(
            discovered,
            self.state.seen_keys(umo, retention_days=seen_retention_days),
            max_items=max(candidate_limit * 2, candidate_limit),
        )
        if not candidates:
            return self._record_failure(umo, "候选去重", "本轮信息流候选都已处理过", official)

        analyzed: list[dict[str, Any]] = []
        analysis_errors: list[str] = []
        for item in candidates[:candidate_limit]:
            paths: list[str] = []
            try:
                info = await xhs_fetch.fetch_note_info(
                    str(item.get("url") or ""), timeout=timeout, proxy=proxy
                )
                if not info:
                    analysis_errors.append(f"{item.get('title')}: 详情页解析失败")
                    continue
                content = xhs_fetch.note_to_text(info)
                if max_images > 0 and info.get("image_urls"):
                    paths = await xhs_fetch.download_images(
                        info["image_urls"],
                        max_images=max_images,
                        timeout=timeout,
                        proxy=proxy,
                    )
                prompt = analyzer.build_reader_prompt(
                    content,
                    str(item.get("title") or ""),
                    str(item.get("channel") or channel),
                )
                raw = await self._reader_model_call(prompt, paths)
                analysis_result = analyzer.parse_reader_result(raw)
                analyzed.append({"item": item, "analysis": analysis_result})
                if official:
                    self.state.mark_seen(umo, item, "analyzed", keep=seen_max_items)
            except Exception as exc:
                analysis_errors.append(f"{item.get('title')}: {exc}")
            finally:
                xhs_fetch.cleanup_files(paths)
        if not analyzed:
            detail = "；".join(analysis_errors[:3]) or "没有候选完成分析"
            return self._record_failure(umo, "小模型分析", detail, official)

        try:
            conversation = await self._conversation_request(umo)
        except Exception as exc:
            return self._record_failure(umo, "主会话准备", str(exc), official)
        selector_prompt = analyzer.build_selector_prompt(
            analyzed,
            str(target.get("interest_prompt") or ""),
            self.state.recent_shares(umo, 6),
        )
        try:
            selector_raw = await self._selector_model_call(conversation, selector_prompt)
            selection = analyzer.parse_selector_result(selector_raw, len(analyzed))
        except Exception as exc:
            return self._record_failure(umo, "主模型选择", str(exc), official)

        if selection["decision"] == "SKIP":
            if official:
                for candidate in analyzed:
                    self.state.mark_seen(
                        umo,
                        candidate["item"],
                        "selected_skip",
                        keep=seen_max_items,
                    )
                self.state.clear_failure(umo)
            return {
                "ok": True,
                "stage": "完成",
                "outcome": "skip",
                "decision": "SKIP",
                "reason": selection.get("reason") or "主模型认为本轮没有值得分享的内容",
                "channel": channel,
                "analyzed_count": len(analyzed),
            }

        selected = analyzed[selection["selected_index"]]
        item = selected["item"]
        final_message = str(selection["message"] or "").strip()
        url = str(item.get("url") or "").strip()
        if not url:
            return self._record_failure(umo, "发送准备", "主模型选择的候选缺少原链接", official)
        if url not in final_message:
            final_message = f"{final_message.rstrip()}\n{url}"

        result = {
            "ok": True,
            "stage": "完成",
            "outcome": "selected",
            "decision": "SHARE",
            "reason": selection.get("reason") or "",
            "channel": channel,
            "analyzed_count": len(analyzed),
            "item": item,
            "analysis": selected["analysis"],
            "message": final_message,
            "delivered": False,
        }
        if test_mode:
            return result

        numbers = self._target_numbers(target)
        _, share_count = self.state.counts(umo)
        if share_count >= numbers["daily_share_limit"]:
            result.update(outcome="share_limit", reason="今日分享上限已满")
            return result
        start = str(target.get("share_window_start") or "09:00")
        end = str(target.get("share_window_end") or "23:00")
        if not scheduler.in_window(dt.datetime.now(), start, end):
            result.update(outcome="outside_window", reason="分析完成时已离开允许分享时段")
            return result
        latest_user = self.last_user_times.get(umo, 0.0)
        quiet_seconds = numbers["min_quiet_after_user_minutes"] * 60
        if latest_user > user_snapshot or (latest_user and time.time() - latest_user < quiet_seconds):
            result.update(outcome="user_active", reason="用户刚在聊天，本次不打断")
            return result

        try:
            sent = await self.context.send_message(umo, MessageChain([Plain(final_message)]))
            if not sent:
                raise RuntimeError("AstrBot 未找到可发送的目标平台")
        except Exception as exc:
            return self._record_failure(umo, "消息发送", str(exc), True)

        history_written, history_note = await self._write_history_and_forget(
            umo,
            conversation["conversation_id"],
            target,
            item,
            selected["analysis"],
            final_message,
        )
        state_note = ""
        try:
            self.state.record_delivery(
                umo,
                item,
                selected["analysis"],
                final_message,
                history_written,
                seen_keep=seen_max_items,
            )
        except Exception as exc:
            state_note = f"状态写入失败：{exc}"
            logger.error(f"{LOG_PREFIX} {umo} 消息已送达但状态写入失败：{exc}")
        result.update(
            outcome=(
                "delivered_state_error"
                if state_note
                else "delivered"
                if history_written
                else "delivered_unrecorded"
            ),
            delivered=True,
            history_written=history_written,
            history_note="；".join(note for note in (history_note, state_note) if note),
        )
        logger.info(
            f"{LOG_PREFIX} {umo} 已分享：{str(item.get('title') or '')[:40]}；"
            f"历史写回={'成功' if history_written else '失败'}。"
        )
        return result

    @filter.command("小红书冲浪测试")
    async def cmd_test(self, event: AstrMessageEvent):
        umo = event.unified_msg_origin
        if not self.config.get("enable", False):
            yield event.plain_result("❌ 冲浪失败｜配置：插件全局开关未开启。")
            return
        target = self._find_target(umo)
        if not target or not target.get("enabled", True):
            yield event.plain_result("❌ 冲浪失败｜配置：当前会话没有开启冲浪。")
            return
        if umo in self._busy_targets:
            yield event.plain_result("❌ 冲浪失败｜并发保护：当前会话已有冲浪任务在运行。")
            return
        self._busy_targets.add(umo)
        try:
            result = await self._run_scan(target, test_mode=True)
        finally:
            self._busy_targets.discard(umo)
        if not result.get("ok"):
            yield event.plain_result(
                f"❌ 冲浪失败｜{result.get('stage', '未知阶段')}："
                f"{result.get('reason', '未知原因')}"
            )
            return
        if result.get("decision") == "SKIP":
            yield event.plain_result(
                f"✅ 冲浪成功｜分析 {result.get('analyzed_count', 0)} 条｜"
                f"主模型选择 SKIP：{result.get('reason') or '本轮不值得分享'}\n"
                "（测试未发送、未写历史、未占正式次数）"
            )
            return
        item = result.get("item") or {}
        yield event.plain_result(
            f"✅ 冲浪成功｜频道：{result.get('channel')}｜"
            f"分析 {result.get('analyzed_count', 0)} 条｜主模型选择 SHARE\n"
            f"标题：{item.get('title')}\n链接：{item.get('url')}\n"
            f"选择原因：{result.get('reason') or '未说明'}\n"
            "（测试未发送、未写历史、未占正式次数）"
        )

    @filter.command("小红书冲浪查询")
    async def cmd_query(self, event: AstrMessageEvent):
        umo = event.unified_msg_origin
        target = self._find_target(umo)
        if not target:
            yield event.plain_result("当前会话尚未配置小红书冲浪。")
            return
        if self.state.healthy:
            try:
                self._ensure_schedule(target, dt.datetime.now())
            except Exception as exc:
                yield event.plain_result(f"查询失败：调度配置无效：{exc}")
                return
        scan_count, share_count = self.state.counts(umo) if self.state.healthy else (0, 0)
        numbers = self._target_numbers(target)
        failure = self.state.last_failure(umo) if self.state.healthy else {}
        next_slot = self.state.next_slot(umo) if self.state.healthy else None
        global_state = "开" if self.config.get("enable", False) else "关"
        target_state = "开" if target.get("enabled", True) else "关"
        last_failure = (
            f"{failure.get('stage')}：{failure.get('reason')}" if failure else "无"
        )
        recent = self.state.recent_shares(umo, 1) if self.state.healthy else []
        last_success = (
            f"{recent[0].get('title')}" if recent else "无"
        )
        yield event.plain_result(
            "小红书冲浪查询\n"
            f"全局开关：{global_state}｜当前目标：{target_state}\n"
            f"今日扫描：{scan_count}/{numbers['daily_scan_count']}\n"
            f"今日分享：{share_count}/{numbers['daily_share_limit']}\n"
            f"允许时段：{target.get('share_window_start', '09:00')}–"
            f"{target.get('share_window_end', '23:00')}\n"
            f"下一次扫描：{scheduler.format_slot(next_slot)}\n"
            f"主历史保留：{'全部' if numbers['history_keep_shares'] == 0 else str(numbers['history_keep_shares']) + ' 次'}\n"
            f"最近成功：{last_success}\n最近失败：{last_failure}"
        )

    @filter.command("小红书冲浪开")
    async def cmd_enable(self, event: AstrMessageEvent):
        if not self.config.get("enable", False):
            yield event.plain_result("开启失败：插件全局开关仍是关闭，请先在 WebUI 打开。")
            return
        umo = event.unified_msg_origin
        target = self._find_target(umo)
        if target is None:
            target = self._target_defaults(umo)
            targets = self.config.get("targets")
            if not isinstance(targets, list):
                targets = []
                self.config["targets"] = targets
            targets.append(target)
        target["enabled"] = True
        invalid = self._validate_target(target)
        if invalid:
            target["enabled"] = False
            self.config.save_config()
            yield event.plain_result(f"开启失败：{invalid}")
            return
        self.config.save_config()
        if self.state.healthy:
            self._ensure_schedule(target, dt.datetime.now())
        yield event.plain_result("✅ 当前会话的小红书冲浪已开启。")

    @filter.command("小红书冲浪关")
    async def cmd_disable(self, event: AstrMessageEvent):
        target = self._find_target(event.unified_msg_origin)
        if target is None:
            yield event.plain_result("当前会话原本就没有开启小红书冲浪。")
            return
        target["enabled"] = False
        self.config.save_config()
        yield event.plain_result("当前会话的小红书冲浪已关闭；历史、去重和今日统计均已保留。")
