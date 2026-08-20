# -*- coding: utf-8 -*-
"""按目标保存冲浪计划、计数、去重和最近结果。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

STATE_VERSION = 1


class StateError(RuntimeError):
    pass


class SurfStateStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.data: dict[str, Any] = {"version": STATE_VERSION, "targets": {}}
        self.load_error = ""
        self.load()

    @property
    def healthy(self) -> bool:
        return not self.load_error

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("targets"), dict):
                raise ValueError("状态文件结构无效")
            self.data = raw
            self.data["version"] = STATE_VERSION
        except FileNotFoundError:
            return
        except Exception as exc:
            self.load_error = f"状态文件读取失败：{exc}"

    def save(self) -> None:
        if not self.healthy:
            raise StateError(self.load_error)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        temp_path.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(temp_path, self.path)

    def target(self, umo: str) -> dict[str, Any]:
        targets = self.data.setdefault("targets", {})
        target = targets.setdefault(
            umo,
            {
                "day": {},
                "seen": [],
                "shared": [],
                "failure": {},
            },
        )
        return target

    def ensure_day(self, umo: str, day: str, slots: list[float]) -> dict[str, Any]:
        target = self.target(umo)
        current = target.get("day") or {}
        if current.get("date") != day:
            target["day"] = {
                "date": day,
                "slots": [{"ts": float(ts), "status": "pending"} for ts in slots],
                "scan_count": 0,
                "share_count": 0,
            }
            self.save()
        else:
            changed = False
            for slot in current.get("slots") or []:
                if slot.get("status") == "running":
                    slot["status"] = "missed"
                    slot["reason"] = "插件重启前任务未完成"
                    changed = True
            if changed:
                self.save()
        return target["day"]

    def claim_due_slot(self, umo: str, now: float, grace_seconds: int = 600) -> float | None:
        day = self.target(umo).get("day") or {}
        slots = day.get("slots") or []
        changed = False
        claimed = None
        for slot in slots:
            if slot.get("status") != "pending":
                continue
            timestamp = float(slot.get("ts") or 0)
            if timestamp < now - max(0, grace_seconds):
                slot["status"] = "missed"
                slot["reason"] = "超过补执行宽限时间"
                changed = True
                continue
            if timestamp <= now and claimed is None:
                slot["status"] = "running"
                claimed = timestamp
                changed = True
        if changed:
            self.save()
        return claimed

    def finish_slot(self, umo: str, slot_ts: float, outcome: str) -> None:
        day = self.target(umo).get("day") or {}
        for slot in day.get("slots") or []:
            if abs(float(slot.get("ts") or 0) - float(slot_ts)) < 0.001:
                slot["status"] = "done"
                slot["outcome"] = str(outcome or "completed")[:80]
                break
        day["scan_count"] = int(day.get("scan_count") or 0) + 1
        self.save()

    def counts(self, umo: str) -> tuple[int, int]:
        day = self.target(umo).get("day") or {}
        return int(day.get("scan_count") or 0), int(day.get("share_count") or 0)

    def next_slot(self, umo: str) -> float | None:
        slots = self.target(umo).get("day", {}).get("slots") or []
        values = [float(slot.get("ts") or 0) for slot in slots if slot.get("status") == "pending"]
        return min(values) if values else None

    def seen_keys(self, umo: str, retention_days: int = 90) -> set[str]:
        keys: set[str] = set()
        cutoff = 0.0
        if retention_days > 0:
            cutoff = time.time() - int(retention_days) * 86400
        for item in self.target(umo).get("seen") or []:
            if cutoff and float(item.get("ts") or 0) < cutoff:
                continue
            if item.get("id"):
                keys.add(str(item["id"]))
            if item.get("url"):
                keys.add(str(item["url"]))
        return keys

    def mark_seen(
        self,
        umo: str,
        item: dict[str, Any],
        status: str,
        keep: int = 500,
    ) -> None:
        target = self.target(umo)
        note_id = str(item.get("id") or "")
        url = str(item.get("url") or "")
        seen = [
            entry
            for entry in target.get("seen") or []
            if str(entry.get("id") or "") != note_id
            and str(entry.get("url") or "") != url
        ]
        seen.append(
            {
                "id": note_id,
                "url": url,
                "title": str(item.get("title") or "")[:160],
                "status": status,
                "ts": time.time(),
            }
        )
        target["seen"] = seen[-max(20, int(keep or 500)) :]
        self.save()

    def record_delivery(
        self,
        umo: str,
        item: dict[str, Any],
        analysis: dict[str, Any],
        message: str,
        history_written: bool,
        seen_keep: int = 500,
    ) -> None:
        target = self.target(umo)
        day = target.get("day") or {}
        day["share_count"] = int(day.get("share_count") or 0) + 1
        shared = target.get("shared") or []
        shared.append(
            {
                "id": str(item.get("id") or ""),
                "url": str(item.get("url") or ""),
                "title": str(item.get("title") or "")[:160],
                "summary": str(analysis.get("core_summary") or "")[:400],
                "message": str(message or "")[:1000],
                "history_written": bool(history_written),
                "ts": time.time(),
            }
        )
        target["shared"] = shared[-200:]
        self.mark_seen(
            umo,
            item,
            "delivered" if history_written else "delivered_unrecorded",
            keep=seen_keep,
        )
        target["failure"] = {}
        self.save()

    def recent_shares(self, umo: str, limit: int = 6) -> list[dict[str, Any]]:
        items = self.target(umo).get("shared") or []
        return list(reversed(items[-max(0, int(limit)) :]))

    def record_failure(self, umo: str, stage: str, reason: str) -> None:
        target = self.target(umo)
        old = target.get("failure") or {}
        target["failure"] = {
            "stage": str(stage or "unknown")[:80],
            "reason": str(reason or "未知原因")[:500],
            "streak": int(old.get("streak") or 0) + 1,
            "ts": time.time(),
        }
        self.save()

    def clear_failure(self, umo: str) -> None:
        target = self.target(umo)
        if target.get("failure"):
            target["failure"] = {}
            self.save()

    def last_failure(self, umo: str) -> dict[str, Any]:
        return dict(self.target(umo).get("failure") or {})
