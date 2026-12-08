# -*- coding: utf-8 -*-
"""模块 8 · 证据缺口诊断 + 当事人大白话辅助两件套（``gap_and_layman.py``）

两部分
------
1. **证据不全补正诊断**：孤证、合同无交付、微信缺实名、扣押未随案移送、
   送达缺回执、原件缺失、金额无流水勾稽等；按案种给出补正路径，
   并锁死行政被告「诉讼中不得自行取证」红线（《行政诉讼法》第 35 条）。
2. **当事人大白话两件套**：严格按固定五节骨架生成与校验
   《证据补正与诉前准备实操指引》《大白话案情解读与庭审应对手册》。
"""

from __future__ import annotations

import datetime as _dt
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .docx_builder import build_document, format_deliverable_filename

__all__ = [
    "GapDiagnosisError",
    "EVIDENCE_GUIDE_HEADINGS",
    "LAYMAN_MANUAL_HEADINGS",
    "GUIDE_TABLE_HEADERS",
    "diagnose_gaps",
    "gaps_to_markdown",
    "build_evidence_guide",
    "build_layman_manual",
    "validate_layman_document",
    "render_layman_markdown",
    "export_layman_package",
]

EVIDENCE_GUIDE_HEADINGS = (
    "一、当前材料体检结论",
    "二、必须尽快补齐的关键材料清单",
    "三、现有材料的形式瑕疵修补提醒",
    "四、关键截止期限与管辖指引",
    "五、合法取证红线提醒",
)

LAYMAN_MANUAL_HEADINGS = (
    "一、咱这个案子用大白话讲清目前的赢面与风险",
    "二、每一笔钱/每一项期限是怎么算出来的",
    "三、对方开庭最可能怎么狡辩，咱怎么当庭回应",
    "四、法官/仲裁员最可能问你的核心问题与回答示范",
    "五、开庭当天通关准备清单与调解底线建议",
)

GUIDE_TABLE_HEADERS = ("缺什么材料", "不补会吃什么亏", "去哪里怎么拿（写清App导出步骤或部门窗口）", "是否已备齐□")

_CASE_LABELS = {
    "criminal": "刑事案件",
    "civil": "民商事案件",
    "labor": "劳动人事争议",
    "administrative": "行政诉讼/复议",
    "nonlitigation": "非诉专项",
    "刑事": "刑事案件",
    "民事": "民商事案件",
    "劳动": "劳动人事争议",
    "行政": "行政诉讼/复议",
    "非诉": "非诉专项",
}

_REDLINES = {
    "criminal": [
        "严禁诱导、威胁证人改变证言；严禁伪造、变造证据。",
        "会见核实只能记录当事人陈述，不得教唆串供或传递案情。",
        "涉案财物扣押、提取须有笔录与见证，检材链不得断点。",
    ],
    "civil": [
        "严禁篡改聊天记录、转账截图或合同文本；原始载体须保留。",
        "录音取证不得侵害他人隐私或违反法律禁止性规定。",
        "证人应出庭作证，不得代写证言或诱导。",
    ],
    "labor": [
        "不得伪造考勤、工资表；用人单位掌握的证据应通过仲裁委责令提交。",
        "解除通知、送达回执须保留原件。",
    ],
    "administrative": [
        "被告及其代理人不得在诉讼中自行向原告、第三人和证人收集证据（《行政诉讼法》第35条）。",
        "被告只能提交作出行政行为时已经收集的证据及原行政卷宗留存件。",
        "原告取证不得侵犯国家秘密、商业秘密和个人隐私。",
    ],
    "nonlitigation": [
        "尽职调查须保留底稿与来源；不得以非法手段获取工商、银行、不动产信息。",
    ],
}

_BASIS = {
    "hearsay": "《刑事诉讼法》第55条（重证据、不轻信口供）",
    "civil_burden": "《民事诉讼法》第67条（谁主张谁举证）",
    "electronic": "《最高人民法院关于民事诉讼证据的若干规定》第94条（电子数据真实性）",
    "admin_redline": "《行政诉讼法》第35条（被告不得自行取证）",
    "labor_burden": "《劳动争议调解仲裁法》第6条（用人单位掌握证据应提供）",
    "service": "《民事诉讼法》关于送达回证的规定",
    "seizure": "《刑事诉讼法》关于扣押、提取、移送的规定",
}


class GapDiagnosisError(ValueError):
    """证据缺口诊断参数错误。"""


# ---------------------------------------------------------------------------
# 证据缺口诊断
# ---------------------------------------------------------------------------


def _case_type(data: Dict[str, Any]) -> str:
    raw = str(data.get("case_type") or data.get("案件类型") or "civil").strip().lower()
    mapping = {
        "刑事": "criminal", "刑事案件": "criminal",
        "民事": "civil", "民商事": "civil", "民商事案件": "civil",
        "劳动": "labor", "劳动争议": "labor", "劳动人事": "labor",
        "行政": "administrative", "行政诉讼": "administrative", "行政复议": "administrative",
        "非诉": "nonlitigation", "非诉专项": "nonlitigation",
    }
    return mapping.get(raw, raw if raw in _REDLINES else "civil")


def _path_for(case_type: str, category: str) -> str:
    if case_type == "criminal":
        if category in ("电子数据", "书证", "鉴定"):
            return "申请检察院调取/补充侦查；会见核实来源；家属仅补交客观书证"
        return "申请检察院调取；会见核实；家属补交客观材料（不得诱导证人）"
    if case_type == "labor":
        return "申请仲裁委责令用人单位提交；自行补正；必要时申请法院调查令"
    if case_type == "administrative":
        return "仅限从原行政卷宗补齐；原告可申请法院调取；被告不得诉中自行取证"
    if case_type == "nonlitigation":
        return "补充尽职调查；要求对方提供；委托第三方核查"
    return "自行补正；律师调查令；申请法院调取/协查"


def _risk_for(severity: str, issue: str) -> str:
    if severity == "high":
        return "可能导致该事实无法认定、被对方抗辩击穿或承担举证不能后果。"
    if severity == "medium":
        return "可能影响证据三性或证明力，需在开庭前补强。"
    return "形式瑕疵，及时补正即可，通常不直接影响实体认定。"


def _evidence_name(item: Dict[str, Any]) -> str:
    return str(item.get("name") or item.get("名称") or item.get("title") or "未命名证据")


def _evidence_type(item: Dict[str, Any]) -> str:
    return str(item.get("type") or item.get("category") or item.get("证据类型") or "")


def diagnose_gaps(data: Dict[str, Any]) -> Dict[str, Any]:
    """诊断证据缺口，返回结构化报告。"""
    if not isinstance(data, dict):
        raise GapDiagnosisError("data 必须是 dict")
    case_type = _case_type(data)
    evidence = [item for item in (data.get("evidence") or []) if isinstance(item, dict)]
    facts = [item for item in (data.get("facts") or []) if isinstance(item, dict)]
    gaps: List[Dict[str, Any]] = []
    form_defects: List[Dict[str, Any]] = []

    def add(
        category: str,
        issue: str,
        *,
        severity: str = "high",
        evidence_items: Optional[Sequence[str]] = None,
        basis: str = "",
        path: str = "",
    ) -> None:
        gap_id = "G{:02d}".format(len(gaps) + 1)
        gaps.append(
            {
                "id": gap_id,
                "case_type": case_type,
                "category": category,
                "issue": issue,
                "risk": _risk_for(severity, issue),
                "path": path or _path_for(case_type, category),
                "basis": basis,
                "severity": severity,
                "related_evidence": list(evidence_items or []),
                "status": "待补正",
            }
        )

    # 1. 孤证
    for fact in facts:
        refs = fact.get("evidence_ids") or fact.get("evidence") or fact.get("证据") or []
        if isinstance(refs, str):
            refs = [refs]
        refs = [str(item) for item in refs if item]
        if len(refs) < 2:
            add(
                "孤证",
                "事实「{}」仅有 {} 份证据支撑，属于孤证。".format(
                    fact.get("fact") or fact.get("事实") or fact.get("name") or "未命名", len(refs)
                ),
                severity="high",
                evidence_items=refs,
                basis=_BASIS["hearsay"] if case_type == "criminal" else _BASIS["civil_burden"],
            )

    # 2. 合同无交付/付款凭证
    has_contract = any("合同" in _evidence_name(item) or "合同" in _evidence_type(item) or item.get("contract") for item in evidence)
    has_payment = any(
        any(marker in _evidence_type(item) + _evidence_name(item) for marker in ("流水", "转账", "付款", "交付", "发票", "收据", "签收"))
        for item in evidence
    )
    if has_contract and not has_payment:
        add(
            "合同无履行凭证",
            "已有合同/协议，但未见付款、交付、验收或发票等履行凭证。",
            severity="high",
            basis=_BASIS["civil_burden"],
        )

    # 3. 电子数据缺实名归属
    for item in evidence:
        text = _evidence_type(item) + _evidence_name(item)
        if any(marker in text for marker in ("微信", "聊天", "QQ", "邮件", "短信")):
            if not (item.get("real_name_verified") or item.get("实名") or item.get("account_owner_verified")):
                add(
                    "电子数据实名归属",
                    "「{}」缺少微信号/账号实名归属页或机主证明。".format(_evidence_name(item)),
                    severity="high",
                    evidence_items=[str(item.get("id") or _evidence_name(item))],
                    basis=_BASIS["electronic"],
                )
            if not (item.get("original_device") or item.get("原始载体")):
                form_defects.append(
                    {
                        "issue": "「{}」未注明原始载体（手机/电脑）及提取过程。".format(_evidence_name(item)),
                        "fix": "补拍手机型号、微信号详情页、聊天记录连续截屏或做电子数据提取笔录。",
                    }
                )

    # 4. 扣押未随案移送
    for item in evidence:
        if item.get("seized") or item.get("扣押"):
            if not (item.get("transferred") or item.get("随案移送") or item.get("transfer_list")):
                add(
                    "扣押物未随案移送",
                    "「{}」已扣押但未见随案移送清单/移交手续。".format(_evidence_name(item)),
                    severity="high",
                    evidence_items=[str(item.get("id") or _evidence_name(item))],
                    basis=_BASIS["seizure"],
                )

    # 5. 送达缺回执
    for item in evidence:
        text = _evidence_type(item) + _evidence_name(item)
        if "送达" in text and not (item.get("service_receipt") or item.get("送达回证")):
            add(
                "送达缺回执",
                "「{}」未见送达回证或签收记录。".format(_evidence_name(item)),
                severity="medium",
                evidence_items=[str(item.get("id") or _evidence_name(item))],
                basis=_BASIS["service"],
            )

    # 6. 原件缺失 / 形式瑕疵
    for item in evidence:
        if item.get("has_original") is False or item.get("原件") is False:
            form_defects.append(
                {
                    "issue": "「{}」目前只有复印件/截图，未见原件核对。".format(_evidence_name(item)),
                    "fix": "开庭前带原件核对；复印件注明“与原件核对一致”并签名。",
                }
            )
        if item.get("pages_missing") or item.get("缺页"):
            form_defects.append(
                {
                    "issue": "「{}」存在缺页/跳页。".format(_evidence_name(item)),
                    "fix": "补扫缺页并向法院说明来源；不得自行补造。",
                }
            )

    # 7. 金额无流水勾稽
    claims = data.get("claims") or data.get("requests") or []
    total_amount = Decimal(0)
    for claim in claims:
        if isinstance(claim, dict) and claim.get("amount") is not None:
            try:
                total_amount += Decimal(str(claim["amount"]))
            except Exception:  # noqa: BLE001
                continue
    if total_amount > 0 and not has_payment:
        add(
            "金额无流水勾稽",
            "诉请金额约 {} 元，但未见银行流水、发票或收据勾稽。".format(total_amount),
            severity="high",
            basis=_BASIS["civil_burden"],
        )

    # 8. 刑事专项
    if case_type == "criminal":
        for item in evidence:
            text = _evidence_type(item) + _evidence_name(item)
            if "讯问" in text and not (item.get("sync_recording") or item.get("同步录音录像")):
                add(
                    "讯问同步录音录像",
                    "「{}」未见同步录音录像或调取说明。".format(_evidence_name(item)),
                    severity="high",
                    evidence_items=[str(item.get("id") or _evidence_name(item))],
                    basis="《刑事诉讼法》第123条（讯问录音录像）",
                )
            if "辨认" in text:
                if not (item.get("witness") or item.get("见证人")):
                    add("辨认程序", "「{}」缺少见证人。".format(_evidence_name(item)), severity="high")
                if not (item.get("photos") or item.get("照片列表")):
                    add("辨认程序", "「{}」缺少辨认照片列表及说明。".format(_evidence_name(item)), severity="high")
        if data.get("co_defendant_unserved"):
            add("同案犯到案", "同案犯未到案/未并案，可能影响事实认定与量刑均衡。", severity="medium")

    # 9. 劳动专项
    if case_type == "labor":
        employer_held = [item for item in evidence if item.get("held_by_employer") or item.get("用人单位掌握")]
        if employer_held:
            add(
                "用人单位掌握证据",
                "考勤、工资表、解除通知等由用人单位掌握，劳动者无法自行取得。",
                severity="high",
                basis=_BASIS["labor_burden"],
                path="申请仲裁委责令用人单位提交；逾期不提交的，主张对其不利推定",
            )
        if not any("劳动合同" in _evidence_name(item) for item in evidence):
            add("劳动合同", "未见书面劳动合同，需补工资流水、工牌、考勤、社保记录证明劳动关系。", severity="high")

    # 10. 行政专项
    if case_type == "administrative":
        for item in evidence:
            if item.get("post_litigation") or item.get("诉后取得"):
                add(
                    "行政被告诉中取证",
                    "「{}」系诉讼中自行取得，违反《行政诉讼法》第35条。".format(_evidence_name(item)),
                    severity="high",
                    basis=_BASIS["admin_redline"],
                    path="立即剔除；只能使用原行政卷宗留存件",
                )
        if not data.get("administrative_file_received"):
            add(
                "原行政卷宗",
                "尚未调取完整原行政卷宗（含受案、调查、告知、决定、送达材料）。",
                severity="high",
                path="向法院申请调取被告原行政卷宗；被告只能提交原卷留存件",
            )

    # 11. 非诉专项
    if case_type == "nonlitigation":
        for item in data.get("due_diligence_missing") or []:
            add("尽职调查缺项", str(item), severity="medium", path="补充尽调并保留底稿")

    # 汇总
    severity_counts = {"high": 0, "medium": 0, "low": 0}
    for gap in gaps:
        severity_counts[gap["severity"]] = severity_counts.get(gap["severity"], 0) + 1
    report = {
        "case_type": case_type,
        "case_label": _CASE_LABELS.get(case_type, case_type),
        "gap_count": len(gaps),
        "gaps": gaps,
        "form_defects": form_defects,
        "redlines": list(_REDLINES.get(case_type, [])),
        "severity_counts": severity_counts,
        "conclusion": (
            "当前材料存在 {} 项实体缺口、{} 项形式瑕疵，暂不建议直接立案/开庭，请先按清单补正。".format(
                len(gaps), len(form_defects)
            )
            if gaps or form_defects
            else "未发现明显证据缺口，仍建议开庭前逐项核对原件与页码。"
        ),
        "note": "本报告为程序性体检，不构成对胜诉率的承诺；补正路径须结合当地法院要求调整。",
    }
    return report


def gaps_to_markdown(report: Dict[str, Any]) -> str:
    lines = ["# 证据缺口与补正诊断报告", "", report.get("conclusion", ""), ""]
    lines.append("## 一、缺口清单")
    if not report.get("gaps"):
        lines.append("- 未发现明显实体缺口。")
    for gap in report.get("gaps") or []:
        lines.append(
            "- **{}｜{}**（{}）：{}  \n  补正路径：{}  \n  依据：{}".format(
                gap["id"], gap["category"], gap["severity"], gap["issue"], gap["path"], gap["basis"] or "—"
            )
        )
    lines.extend(["", "## 二、形式瑕疵"])
    if not report.get("form_defects"):
        lines.append("- 未发现。")
    for item in report.get("form_defects") or []:
        lines.append("- {}  \n  修补：{}".format(item["issue"], item["fix"]))
    lines.extend(["", "## 三、合法取证红线"])
    for item in report.get("redlines") or []:
        lines.append("- " + item)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 大白话两件套
# ---------------------------------------------------------------------------


def _case_label(data: Dict[str, Any]) -> str:
    return _CASE_LABELS.get(_case_type(data), "案件")


def _party(data: Dict[str, Any]) -> str:
    return str(data.get("party_name") or data.get("当事人") or "您")


def _deadline_lines(data: Dict[str, Any]) -> List[str]:
    lines: List[str] = []
    for item in data.get("deadlines") or []:
        if isinstance(item, dict):
            lines.append(
                "{}：{}（{}）".format(
                    item.get("name") or item.get("事项") or "期限",
                    item.get("date") or item.get("截止日") or "待核算",
                    item.get("rule") or item.get("依据") or "",
                )
            )
        else:
            lines.append(str(item))
    if not lines:
        lines.append("目前尚未录入具体期限；请把判决书/受理通知书/仲裁通知的送达日期发给律师核算。")
    return lines


def _default_gap_rows(report: Dict[str, Any]) -> List[List[str]]:
    rows: List[List[str]] = []
    for gap in (report.get("gaps") or [])[:12]:
        rows.append(
            [
                gap["issue"],
                gap["risk"],
                gap["path"],
                "□",
            ]
        )
    if not rows:
        rows.append(
            [
                "暂未发现必须补交的材料",
                "仍需带原件核对",
                "按法院/仲裁委通知到窗口提交",
                "□",
            ]
        )
    return rows


def build_evidence_guide(data: Dict[str, Any], report: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """生成《证据补正与诉前准备实操指引》固定五节结构。"""
    diagnosis = report or diagnose_gaps(data)
    party = _party(data)
    case_label = _case_label(data)
    section1 = [
        diagnosis.get("conclusion", ""),
        "本指引只解决“材料够不够、形式合不合规、期限来不来得及”，不代替律师对案情的实体判断。",
    ]
    section2_rows = _default_gap_rows(diagnosis)
    completed = data.get("completed_items") or data.get("supplemented_materials") or data.get("已补齐材料") or []
    if isinstance(completed, str):
        completed = [completed]
    completed_terms = [str(item) for item in completed if str(item).strip()]
    for row in section2_rows:
        if len(row) >= 4 and any(term and term in " ".join(str(cell) for cell in row) for term in completed_terms):
            row[3] = "✅ 已补齐"
    section3 = [
        "{}  \n修补：{}".format(item["issue"], item["fix"]) for item in diagnosis.get("form_defects") or []
    ] or ["暂未发现形式瑕疵；开庭前仍须带原件逐页核对。"]
    section4 = _deadline_lines(data)
    section4.append("管辖：{}".format(data.get("court") or data.get("管辖法院") or "以起诉状/仲裁申请书载明的法院或仲裁委为准"))
    section5 = list(diagnosis.get("redlines") or [])
    sections = [
        {"heading": EVIDENCE_GUIDE_HEADINGS[0], "paragraphs": section1},
        {
            "heading": EVIDENCE_GUIDE_HEADINGS[1],
            "paragraphs": ["下表按“缺什么—不补的后果—去哪里拿—是否已备齐”四列列出，请逐项打勾。"],
            "table": {"headers": list(GUIDE_TABLE_HEADERS), "rows": section2_rows},
        },
        {"heading": EVIDENCE_GUIDE_HEADINGS[2], "paragraphs": section3},
        {"heading": EVIDENCE_GUIDE_HEADINGS[3], "paragraphs": section4},
        {"heading": EVIDENCE_GUIDE_HEADINGS[4], "paragraphs": section5},
    ]
    return {
        "title": "证据补正与诉前准备实操指引",
        "party": party,
        "case_label": case_label,
        "sections": sections,
        "report": diagnosis,
    }


def _default_questions(data: Dict[str, Any]) -> List[Dict[str, str]]:
    questions = data.get("judge_questions") or data.get("法官问题") or []
    normalized: List[Dict[str, str]] = []
    for item in questions:
        if isinstance(item, dict):
            normalized.append({"q": str(item.get("q") or item.get("问") or ""), "a": str(item.get("a") or item.get("答") or "")})
        else:
            normalized.append({"q": str(item), "a": "实事求是回答；记不清的说明记不清，不猜测。"})
    defaults = [
        ("这个事情发生的具体时间、地点、经过，请您按顺序说一下。", "按时间顺序讲清；记不清的日期说“记不清具体哪天，但记得是在……之后”。"),
        ("这份材料上的签字/手印是您本人签的吗？", "是本人签的就说“是”；不是本人签的立即说明并申请鉴定。"),
        ("对方说的……，您怎么解释？", "只回应自己亲身经历的事实，不评价对方人品。"),
        ("您主张的金额是怎么算出来的？", "按“本金—利率—起止时间—已还金额”四步说明，并指向计算明细。"),
        ("是否愿意调解？底线是多少？", "先说明愿意在合法范围内协商，具体底线按律师事先确认的金额回答。"),
    ]
    for question, answer in defaults:
        if len(normalized) >= 5:
            break
        normalized.append({"q": question, "a": answer})
    return normalized[:10]


def build_layman_manual(data: Dict[str, Any]) -> Dict[str, Any]:
    """生成《大白话案情解读与庭审应对手册》固定五节结构。"""
    party = _party(data)
    strengths = data.get("strengths") or data.get("优势") or []
    weaknesses = data.get("weaknesses") or data.get("风险") or []
    section1 = []
    section1.append("先说结论：这个案子{}。".format("有得打，但不是稳赢" if strengths else "目前证据偏弱，需要先补材料"))
    if strengths:
        section1.append("咱们的优势：")
        section1.extend("· {}".format(item) for item in strengths)
    if weaknesses:
        section1.append("咱们的软肋：")
        section1.extend("· {}".format(item) for item in weaknesses)
    if not strengths and not weaknesses:
        section1.append("目前尚未录入优势与风险点，请律师结合证据逐项补充。")

    calculations = data.get("calculations") or data.get("精算") or []
    section2: List[str] = []
    if calculations:
        for item in calculations:
            if isinstance(item, dict):
                section2.append(
                    "{}：{}（口径：{}；依据：{}）".format(
                        item.get("item") or item.get("项目") or "核算项",
                        item.get("result") or item.get("结果") or "",
                        item.get("formula") or item.get("口径") or "",
                        item.get("basis") or item.get("依据") or "",
                    )
                )
            else:
                section2.append(str(item))
    else:
        section2.append("目前尚未录入精算结果；涉及本金、利息、工资、期限的，一律由律师用脚本算好后补入，不凭印象估。")

    arguments = data.get("opponent_arguments") or data.get("对方可能说") or []
    section3: List[str] = []
    for item in arguments:
        if isinstance(item, dict):
            section3.append(
                "【对方可能说】{} → 【你可以这样答】{}（翻看材料第{}页）".format(
                    item.get("they_say") or item.get("对方说法") or "",
                    item.get("you_answer") or item.get("应答") or "",
                    item.get("page_ref") or item.get("页码") or "X",
                )
            )
        else:
            section3.append(str(item))
    if not section3:
        section3.append(
            "【对方可能说】你的证据不完整。 → 【你可以这样答】我已按法院要求提交现有材料，缺失部分正在依法补正。"
            "（翻看材料第X页）"
        )

    questions = _default_questions(data)
    section4 = ["问：{}  \n答：{}".format(item["q"], item["a"]) for item in questions]
    checklist = data.get("checklist") or [
        "身份证原件及复印件",
        "证据原件袋（按证据目录顺序装好）",
        "起诉状/答辩状/证据目录各份数",
        "授权委托书、律师事务所函（如委托律师）",
        "开庭传票/通知",
    ]
    section5 = ["必带物品："] + ["□ " + str(item) for item in checklist]
    section5.append("调解底线：{}".format(data.get("mediation_bottom_line") or "由当事人与律师事先书面确认，开庭时不临时加价或让步。"))
    sections = [
        {"heading": LAYMAN_MANUAL_HEADINGS[0], "paragraphs": section1},
        {"heading": LAYMAN_MANUAL_HEADINGS[1], "paragraphs": section2},
        {"heading": LAYMAN_MANUAL_HEADINGS[2], "paragraphs": section3},
        {"heading": LAYMAN_MANUAL_HEADINGS[3], "paragraphs": section4},
        {"heading": LAYMAN_MANUAL_HEADINGS[4], "paragraphs": section5},
    ]
    return {
        "title": "大白话案情解读与庭审应对手册",
        "party": party,
        "case_label": _case_label(data),
        "sections": sections,
        "question_count": len(questions),
    }


def _headings_from_text(text: str) -> List[str]:
    found: List[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip().strip("#").strip()
        if stripped in EVIDENCE_GUIDE_HEADINGS or stripped in LAYMAN_MANUAL_HEADINGS:
            found.append(stripped)
    return found


def validate_layman_document(document: Any) -> Dict[str, Any]:
    """校验大白话两件套五节骨架是否完整、顺序正确、关键表格/句式是否在位。"""
    errors: List[str] = []
    warnings: List[str] = []
    if isinstance(document, dict):
        title = document.get("title") or ""
        headings = [section.get("heading") for section in document.get("sections") or []]
        text = render_layman_markdown(document)
        sections = document.get("sections") or []
    else:
        text = str(document or "")
        headings = _headings_from_text(text)
        title = "证据补正" if EVIDENCE_GUIDE_HEADINGS[0] in headings else (
            "大白话" if LAYMAN_MANUAL_HEADINGS[0] in headings else ""
        )
        sections = []

    expected = EVIDENCE_GUIDE_HEADINGS if title.startswith("证据补正") else (
        LAYMAN_MANUAL_HEADINGS if title.startswith("大白话") else ()
    )
    if not expected:
        # 文本中可能同时包含两份文件，按出现的第一组判断
        if EVIDENCE_GUIDE_HEADINGS[0] in headings:
            expected = EVIDENCE_GUIDE_HEADINGS
        elif LAYMAN_MANUAL_HEADINGS[0] in headings:
            expected = LAYMAN_MANUAL_HEADINGS
        else:
            errors.append("无法识别是哪一份大白话文书（缺少固定第一节标题）")

    if expected:
        if headings != list(expected):
            errors.append("五节骨架不完整或顺序错误：期望 {}，实际 {}".format(list(expected), headings))

    if expected == EVIDENCE_GUIDE_HEADINGS:
        table_headers: Optional[Sequence[str]] = None
        for section in sections:
            if section.get("heading") == EVIDENCE_GUIDE_HEADINGS[1]:
                table = section.get("table") or {}
                table_headers = table.get("headers")
        if table_headers is not None:
            if list(table_headers) != list(GUIDE_TABLE_HEADERS):
                errors.append("第二节补证清单四列表头不符：{}".format(list(table_headers)))
        else:
            for header in GUIDE_TABLE_HEADERS:
                if header not in text:
                    errors.append("第二节补证清单缺少列头：{}".format(header))
        if "不补会吃什么亏" not in text and table_headers is None:
            errors.append("缺少“不补会吃什么亏”风险列")

    if expected == LAYMAN_MANUAL_HEADINGS:
        patterns = re.findall(
            r"【对方可能说】.+?→\s*【你可以这样答】.+?（翻看材料第[^）]*页）", text, flags=re.S
        )
        if not patterns:
            errors.append("第三节缺少固定句式：【对方可能说】……→【你可以这样答】……（翻看材料第X页）")
        q_count = len(re.findall(r"(?:^|\n)\s*问[：:]", text))
        if not (5 <= q_count <= 10):
            errors.append("第四节问题数量应为 5–10 个，实际 {}".format(q_count))
        if "调解底线" not in text:
            warnings.append("第五节未写调解底线建议")
        if "必带" not in text and "□" not in text:
            warnings.append("第五节未列开庭必带清单")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "title": title,
        "headings": headings,
        "char_count": len(text),
    }


def render_layman_markdown(document: Dict[str, Any]) -> str:
    lines = ["# {}".format(document.get("title") or "")]
    for section in document.get("sections") or []:
        lines.append("")
        lines.append("## {}".format(section.get("heading") or ""))
        for paragraph in section.get("paragraphs") or []:
            lines.append(str(paragraph))
            lines.append("")
        table = section.get("table")
        if table:
            headers = table.get("headers") or []
            lines.append("| " + " | ".join(str(item) for item in headers) + " |")
            lines.append("| " + " | ".join("---" for _ in headers) + " |")
            for row in table.get("rows") or []:
                lines.append("| " + " | ".join(str(item) for item in row) + " |")
            lines.append("")
    return "\n".join(lines)


def export_layman_package(
    data: Dict[str, Any],
    out_dir: Any,
    *,
    guide_path: Any = None,
    manual_path: Any = None,
) -> Dict[str, Any]:
    """把两件套生成为两份独立 docx；可传入已分配的版本化路径。"""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    report = diagnose_gaps(data)
    guide = build_evidence_guide(data, report)
    manual = build_layman_manual(data)
    guide_path = Path(guide_path) if guide_path else target_dir / format_deliverable_filename("证据补正与诉前准备实操指引", 1, "docx")
    manual_path = Path(manual_path) if manual_path else target_dir / format_deliverable_filename("大白话案情解读与庭审应对手册", 1, "docx")

    def to_spec(document: Dict[str, Any]) -> Dict[str, Any]:
        sections = []
        for section in document["sections"]:
            paragraphs: List[Any] = []
            for paragraph in section.get("paragraphs") or []:
                paragraphs.append({"text": str(paragraph), "indent": False if section["heading"].startswith("二、") and document is guide else True})
            if section.get("table"):
                paragraphs.append(
                    {
                        "type": "table",
                        "headers": section["table"]["headers"],
                        "rows": section["table"]["rows"],
                        "widths": [1800, 2200, 2600, 1200],
                    }
                )
            sections.append({"heading": section["heading"], "level": 1, "paragraphs": paragraphs})
        return {
            "title": document["title"],
            "parties": [],
            "sections": sections,
            "auto_number": False,
            "signature": {"label": "提供人", "party": document.get("party") or ""},
        }

    guide_result = build_document(to_spec(guide), guide_path)
    manual_result = build_document(to_spec(manual), manual_path)
    return {
        "guide": guide_result,
        "manual": manual_result,
        "guide_validation": validate_layman_document(guide),
        "manual_validation": validate_layman_document(manual),
        "report": report,
    }
