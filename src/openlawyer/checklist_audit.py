# -*- coding: utf-8 -*-
"""外部要件 Checklist 覆盖率审计（仅核账阶段使用）。

边界
----
* 只读取已经形成的 L1/L0 摘要与证据条目，计算“要件—证据”覆盖率；
* 绝不反向驱动第一遍 L2 抽取，也不写入或改写原卷目录；
* 未命中的案由/罪名优雅跳过，不报错、不猜测。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence

__all__ = [
    "CHECKLISTS",
    "list_checklists",
    "get_checklist",
    "resolve_checklist",
    "audit_checklist",
    "audit",
    "compute_coverage",
]

CHECKLISTS: Dict[str, Dict[str, Any]] = {
    "合同诈骗罪": {
        "cause": "合同诈骗罪",
        "elements": [
            {"id": "contract", "name": "合同签订与履行外观", "keywords": ["合同", "协议", "签订", "履行", "条款"]},
            {"id": "false_statement", "name": "虚构事实或隐瞒真相", "keywords": ["虚构", "虚假", "隐瞒", "伪造", "假冒"]},
            {"id": "ability", "name": "履约能力与担保", "keywords": ["履约能力", "担保", "保证金", "资金", "货源"]},
            {"id": "possession", "name": "非法占有目的", "keywords": ["非法占有", "挥霍", "逃匿", "转移", "个人消费"]},
            {"id": "loss", "name": "被害人损失与数额", "keywords": ["损失", "数额", "未归还", "无法返还", "骗取"]},
        ],
    },
    "诈骗罪": {
        "cause": "诈骗罪",
        "elements": [
            {"id": "deception", "name": "虚构事实或隐瞒真相", "keywords": ["虚构", "虚假", "隐瞒", "冒充", "伪造"]},
            {"id": "mistake", "name": "被害人陷入错误认识", "keywords": ["错误认识", "误信", "信以为真", "受骗"]},
            {"id": "disposal", "name": "基于错误认识处分财产", "keywords": ["处分", "交付", "转账", "付款", "交付财物"]},
            {"id": "possession", "name": "行为人取得财产", "keywords": ["取得", "占有", "收款", "到账", "挥霍"]},
            {"id": "loss", "name": "被害人财产损失", "keywords": ["损失", "未归还", "无法追回", "数额"]},
        ],
    },
    "职务侵占罪": {
        "cause": "职务侵占罪",
        "elements": [
            {"id": "position", "name": "利用职务便利", "keywords": ["职务", "岗位", "职责", "权限", "经手"]},
            {"id": "unit_property", "name": "本单位财物", "keywords": ["本单位", "公司", "货款", "公款", "财物"]},
            {"id": "take", "name": "非法占为己有", "keywords": ["占有", "侵吞", "截留", "私分", "转入个人"]},
            {"id": "amount", "name": "数额较大", "keywords": ["数额", "金额", "万元", "审计", "账目"]},
            {"id": "intent", "name": "主观故意", "keywords": ["明知", "故意", "个人使用", "不归还"]},
        ],
    },
    "非法吸收公众存款罪": {
        "cause": "非法吸收公众存款罪",
        "elements": [
            {"id": "public", "name": "向社会公众吸收", "keywords": ["社会公众", "不特定", "公开宣传", "口口相传", "集资"]},
            {"id": "return", "name": "承诺还本付息或给付回报", "keywords": ["还本付息", "利息", "回报", "收益", "保本"]},
            {"id": "illegal", "name": "未经依法许可", "keywords": ["未经许可", "无资质", "非法", "批准", "金融"]},
            {"id": "fund", "name": "吸收资金数额与人数", "keywords": ["金额", "人数", "集资款", "账户", "流水"]},
            {"id": "use", "name": "资金去向与返还能力", "keywords": ["去向", "用途", "返还", "兑付", "损失"]},
        ],
    },
    "民间借贷纠纷": {
        "cause": "民间借贷纠纷",
        "elements": [
            {"id": "agreement", "name": "借贷合意", "keywords": ["借款", "借条", "借据", "协议", "聊天"]},
            {"id": "delivery", "name": "款项实际交付", "keywords": ["转账", "交付", "流水", "现金", "收款"]},
            {"id": "principal", "name": "本金与利息约定", "keywords": ["本金", "利息", "利率", "砍头息", "违约金"]},
            {"id": "repayment", "name": "还款与抵销", "keywords": ["还款", "偿还", "抵销", "已还", "转账"]},
            {"id": "limitation", "name": "诉讼时效与催告", "keywords": ["催告", "催收", "时效", "还款期限", "到期"]},
        ],
    },
    "买卖合同纠纷": {
        "cause": "买卖合同纠纷",
        "elements": [
            {"id": "contract", "name": "合同成立与标的", "keywords": ["合同", "订单", "供货", "标的", "数量"]},
            {"id": "delivery", "name": "交付与验收", "keywords": ["交付", "发货", "签收", "验收", "物流"]},
            {"id": "payment", "name": "价款支付", "keywords": ["付款", "货款", "转账", "发票", "对账"]},
            {"id": "breach", "name": "违约事实", "keywords": ["违约", "逾期", "质量", "拒收", "未付款"]},
            {"id": "damage", "name": "损失与救济", "keywords": ["损失", "赔偿", "解除", "退货", "利息"]},
        ],
    },
    "劳动争议解除赔偿": {
        "cause": "劳动争议解除赔偿",
        "elements": [
            {"id": "relationship", "name": "劳动关系成立", "keywords": ["劳动合同", "工资", "考勤", "社保", "用工"]},
            {"id": "termination", "name": "解除或终止事实", "keywords": ["解除", "辞退", "终止", "离职", "通知"]},
            {"id": "reason", "name": "解除理由与程序", "keywords": ["严重违纪", "不能胜任", "协商", "程序", "工会"]},
            {"id": "wage", "name": "工资与补偿基数", "keywords": ["工资", "平均工资", "经济补偿", "赔偿金", "基数"]},
            {"id": "procedure", "name": "仲裁时效与前置程序", "keywords": ["仲裁", "时效", "申请", "调解", "送达"]},
        ],
    },
    "行政处罚合法性审查": {
        "cause": "行政处罚合法性审查",
        "elements": [
            {"id": "authority", "name": "主体与职权依据", "keywords": ["职权", "法定职责", "授权", "主体", "管辖"]},
            {"id": "facts", "name": "事实认定与证据", "keywords": ["事实", "证据", "调查", "笔录", "现场"]},
            {"id": "procedure", "name": "法定程序", "keywords": ["告知", "听证", "陈述申辩", "送达", "期限"]},
            {"id": "law", "name": "法律适用", "keywords": ["法律", "法规", "条款", "适用", "行为时法"]},
            {"id": "penalty", "name": "处罚种类与幅度", "keywords": ["处罚", "罚款", "幅度", "裁量", "从轻"]},
        ],
    },
}

_ALIASES = {
    "合同诈骗": "合同诈骗罪",
    "诈骗": "诈骗罪",
    "职务侵占": "职务侵占罪",
    "非法吸收公众存款": "非法吸收公众存款罪",
    "民间借贷": "民间借贷纠纷",
    "买卖": "买卖合同纠纷",
    "供货合同": "买卖合同纠纷",
    "劳动争议": "劳动争议解除赔偿",
    "劳动解除": "劳动争议解除赔偿",
    "行政处罚": "行政处罚合法性审查",
    "行政合法性": "行政处罚合法性审查",
}


def list_checklists() -> List[str]:
    return list(CHECKLISTS.keys())


def resolve_checklist(name: Any) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", "", str(name or ""))
    if not text:
        return None
    if text in CHECKLISTS:
        return CHECKLISTS[text]
    for key, value in CHECKLISTS.items():
        if key in text or text in key:
            return value
    for alias, key in _ALIASES.items():
        if alias in text:
            return CHECKLISTS[key]
    return None


def get_checklist(name: Any) -> Optional[Dict[str, Any]]:
    return resolve_checklist(name)


def _entry_text(entry: Dict[str, Any]) -> str:
    pieces: List[str] = []
    for key in ("name", "summary", "content", "quote", "verbatim", "evidence_type", "facts", "finding"):
        value = entry.get(key)
        if value:
            pieces.append(str(value))
    return " ".join(pieces)


def audit_checklist(
    cause_of_action: Any,
    entries: Sequence[Dict[str, Any]] = (),
    *,
    text: str = "",
) -> Dict[str, Any]:
    """计算要件覆盖率；只读，不写原卷目录、不驱动抽取。"""
    checklist = resolve_checklist(cause_of_action)
    if checklist is None:
        return {
            "schema": "openlawyer.checklist_coverage.v1",
            "ok": False,
            "reason": "UNKNOWN_CHECKLIST",
            "cause": str(cause_of_action or ""),
            "coverage_rate": None,
            "covered_elements": [],
            "uncovered_elements": [],
            "note": "未命中内置 8 套清单；跳过审计，不影响正文。",
        }
    corpus_parts = [str(text or "")]
    valid_entries = [dict(item) for item in entries or [] if isinstance(item, dict)]
    corpus_parts.extend(_entry_text(item) for item in valid_entries)
    corpus = "\n".join(corpus_parts)
    elements: List[Dict[str, Any]] = []
    covered: List[str] = []
    uncovered: List[str] = []
    for element in checklist["elements"]:
        keywords = [str(item) for item in element.get("keywords") or []]
        hits = [keyword for keyword in keywords if keyword and keyword in corpus]
        evidence_refs = []
        for entry in valid_entries:
            entry_text = _entry_text(entry)
            if any(keyword in entry_text for keyword in hits):
                evidence_refs.append({
                    "chunk_ids": list(entry.get("chunk_ids") or []),
                    "name": entry.get("name") or entry.get("summary") or "",
                })
        item = {
            "id": element["id"],
            "name": element["name"],
            "covered": bool(hits),
            "matched_keywords": hits,
            "evidence_refs": evidence_refs[:20],
        }
        elements.append(item)
        (covered if hits else uncovered).append(element["name"])
    total = len(elements)
    return {
        "schema": "openlawyer.checklist_coverage.v1",
        "ok": True,
        "cause": checklist["cause"],
        "entry_count": len(valid_entries),
        "element_count": total,
        "covered_count": len(covered),
        "coverage_rate": round(len(covered) / float(total), 4) if total else 0.0,
        "covered_elements": covered,
        "uncovered_elements": uncovered,
        "elements": elements,
        "note": "仅用于核账阶段覆盖率审计；不得反向驱动 L2 抽取或改写卷内目录。",
    }


def audit(cause_of_action: Any, entries: Sequence[Dict[str, Any]] = (), *, text: str = "") -> Dict[str, Any]:
    return audit_checklist(cause_of_action, entries, text=text)


def compute_coverage(cause_of_action: Any, entries: Sequence[Dict[str, Any]] = (), *, text: str = "") -> Dict[str, Any]:
    return audit_checklist(cause_of_action, entries, text=text)
