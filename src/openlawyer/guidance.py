# -*- coding: utf-8 -*-
"""行为遥测自动升降档：PRO 专家高自由度 ↔ GUIDED 脚手架。"""

from __future__ import annotations

import datetime as _dt
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

__all__ = ["AdaptiveGuidanceController", "GUIDANCE_MODES"]


GUIDANCE_MODES = ("PRO", "GUIDED")


class AdaptiveGuidanceController:
    """不绑定模型名字，只根据可观察指标升降档。

    红灯：直引命中率 < 100%、平均实质记录 < 40 字、双时间线未一次通过、
    存在漏人。任一红灯 -> GUIDED；连续两次全绿 -> PRO。
    """

    def __init__(self, case_dir: Any = None) -> None:
        self.case_dir = Path(case_dir).expanduser().resolve() if case_dir else None
        self.path = self.case_dir / "01_ledger_db" / "guidance_state.json" if self.case_dir else None
        self.state = {
            "schema": "openlawyer.guidance_state.v1",
            "mode": "PRO",
            "green_streak": 0,
            "last_observed_at": None,
            "last_metrics": {},
            "last_reasons": [],
        }
        self.load()

    def load(self) -> Dict[str, Any]:
        if self.path and self.path.is_file():
            try:
                payload = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    self.state.update(payload)
            except (OSError, json.JSONDecodeError):
                pass
        if self.state.get("mode") not in GUIDANCE_MODES:
            self.state["mode"] = "PRO"
        return self.state

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.state, ensure_ascii=False, indent=2) + "\n"
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(text, encoding="utf-8")
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        os.replace(temp, self.path)

    def observe(self, metrics: Dict[str, Any]) -> Dict[str, Any]:
        metrics = metrics if isinstance(metrics, dict) else {}
        reasons = []
        quote_rate = float(metrics.get("quote_hit_rate", 1.0) or 0.0)
        density = float(metrics.get("min_density", metrics.get("avg_density", 40)) or 0.0)
        timeline_ok = bool(metrics.get("timeline_ok", True))
        missing_persons = int(metrics.get("missing_persons", 0) or 0)
        if quote_rate < 1.0:
            reasons.append("直引命中率未达 100%")
        if density < 40:
            reasons.append("实质记录平均不足 40 字")
        if not timeline_ok:
            reasons.append("双时间线未一次通过")
        if missing_persons > 0:
            reasons.append("存在漏人")
        if reasons:
            self.state["mode"] = "GUIDED"
            self.state["green_streak"] = 0
        else:
            self.state["green_streak"] = int(self.state.get("green_streak") or 0) + 1
            if self.state["mode"] == "GUIDED" and self.state["green_streak"] >= 2:
                self.state["mode"] = "PRO"
        self.state["last_metrics"] = metrics
        self.state["last_reasons"] = reasons
        self.state["last_observed_at"] = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
        self.save()
        return dict(self.state)

    def snapshot(self) -> Dict[str, Any]:
        return dict(self.state)
