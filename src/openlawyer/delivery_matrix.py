# -*- coding: utf-8 -*-
"""五类交付件的增量联动规则。

本模块只做确定性文本编排与分类，不调用大模型，不编造事实。模型或律师
把本次新增材料、已解悬念与更正项以结构化字段传入；缺什么就明确写“待补充”。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from .delivery_naming import infer_delivery_category, normalize_title

__all__ = [
    "OUTLINE_UPDATE_HEADING",
    "PLEADING_CATEGORIES",
    "build_outline_update_section",
    "classify_deliverable",
    "needs_pleading_confirmation",
    "prepare_outline_markdown",
]


OUTLINE_UPDATE_HEADING = "一、本次更新与前版提纲差异说明"
PLEADING_CATEGORIES = {
    "PLEADING",
    "court_evidence_catalog",
}


def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)]


def _bullet_lines(items: Iterable[str], empty: str) -> List[str]:
    values = [str(item).strip() for item in items if str(item).strip()]
    if not values:
        return ["- " + empty]
    return ["- " + item for item in values]


def build_outline_update_section(version: int, context: Optional[Dict[str, Any]] = None) -> str:
    """生成 V2+ 提纲置顶差异节，固定五小项。"""
    payload = context if isinstance(context, dict) else {}
    materials = _as_list(payload.get("new_materials") or payload.get("new_material"))
    l1_changes = _as_list(payload.get("l1_changes") or payload.get("l1_change"))
    new_facts = _as_list(payload.get("new_facts") or payload.get("new_fact"))
    resolved = _as_list(payload.get("resolved_clues") or payload.get("resolved_clue"))
    corrections = _as_list(payload.get("corrections") or payload.get("correction"))
    strategy = _as_list(payload.get("strategy_adjustments") or payload.get("strategy"))
    pleading_hints = _as_list(
        payload.get("pleading_update_hints")
        or payload.get("pleading_update_prompt")
        or payload.get("linked_documents")
    )
    previous_note = str(payload.get("previous_outline_note") or "").strip()

    lines: List[str] = [
        "## " + OUTLINE_UPDATE_HEADING,
        "",
        "> 本节为 V{} 自动置顶差异说明。旧版提纲及其中的律师手改内容已保留，不覆盖；本节只列本次可核对的变化。".format(max(2, int(version))),
        "",
        "### （一）新增材料与 L1 分片变化",
        "",
    ]
    lines.extend(_bullet_lines(materials + l1_changes, "本次未提供新增材料或 L1 分片变化明细，待律师补充。"))
    if previous_note:
        lines.extend(["", "前版读取说明：" + previous_note])

    lines.extend(["", "### （二）新增事实与已解开悬念", ""])
    lines.extend(_bullet_lines(new_facts + resolved, "本次未提供新增事实或已解悬念，待复核。"))

    lines.extend(["", "### （三）【前版记载】→【新版更正】（依据卷页）", ""])
    if corrections:
        lines.extend("- " + item for item in corrections)
    else:
        lines.append("- 本次未提供可定位的更正对照；不得凭空改写前版事实。")

    lines.extend(["", "### （四）策略调整", ""])
    lines.extend(_bullet_lines(strategy, "暂无策略调整；维持前版策略。"))

    lines.extend(["", "### （五）《对既有已出诉讼文书/法院证据目录的联动修改提示》", ""])
    if pleading_hints:
        lines.extend("- " + item for item in pleading_hints)
    else:
        lines.append("- 本次未提供已出诉讼文书或法院证据目录的联动修改点；请在交付前人工核对。")
    lines.extend([
        "",
        "> 正式诉讼文书与《提交法院证据目录》默认不自动重写。只有律师明确确认 `regenerate_pleadings=true` 后，系统才生成新版；否则仅保留本提示。",
        "",
    ])
    return "\n".join(lines)


def prepare_outline_markdown(
    markdown: str,
    *,
    version: int,
    update_context: Optional[Dict[str, Any]] = None,
    previous_outline_text: Optional[str] = None,
) -> str:
    """确保 V2+ 提纲第一节为差异说明；V1 原样返回。"""
    text = str(markdown or "").strip()
    if version <= 1:
        return text
    context = dict(update_context or {})
    if previous_outline_text and not context.get("previous_outline_note"):
        context["previous_outline_note"] = "已读取前版提纲正文约 {} 字，保留其结构与律师手改痕迹；本节仅列本次可核对差异。".format(
            len(previous_outline_text)
        )
    section = build_outline_update_section(version, context)
    lines = text.splitlines()
    if lines and lines[0].lstrip().startswith("#"):
        # 已存在同名差异节时先移除旧的，避免 V3 叠加多份。
        cleaned: List[str] = [lines[0]]
        skip = False
        for line in lines[1:]:
            if line.strip() == "## " + OUTLINE_UPDATE_HEADING:
                skip = True
                continue
            if skip and line.startswith("## "):
                skip = False
            if not skip:
                cleaned.append(line)
        return "\n".join([cleaned[0], "", section] + cleaned[1:]).strip() + "\n"
    return "\n".join(["# 案件提纲", "", section, text]).strip() + "\n"


def classify_deliverable(title: Any) -> str:
    return infer_delivery_category(title)


def needs_pleading_confirmation(title: Any) -> bool:
    category = classify_deliverable(title)
    return category == "pleading" or category == "court_evidence_catalog"
