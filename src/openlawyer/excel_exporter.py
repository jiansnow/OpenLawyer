# -*- coding: utf-8 -*-
"""模块 6 · 双样式《全案综合证据总台账.xlsx》生成器（``excel_exporter.py``）

严格锁死两套 8 表 Schema（列名、顺序一字不改）：

* **样式 A：刑事案件专用 8 表版**
* **样式 B：民商事 / 行政 / 劳动 / 非诉通用 8 表版**（涉金额/工资/期限时另挂
  `8 专项数额与法定期限精算明细表`）

排版铁律
--------
1. 第 1 行大标题（12pt 加粗）、第 2 行口径说明（9pt 灰字自动换行）、
   第 3 行固定列头（10pt 加粗、灰底 D9D9D9、细边框、居中换行）；
2. 冻结前 3 行：``<pane ySplit="3" topLeftCell="A4" state="frozen"/>``；
3. 页码只有 ``PDF页码`` 与 ``卷内页码`` 两列，单元格写 ``4-16`` 这类区间；
4. 所有明细行在代码内部**强制**按 ``(逻辑卷号升序, PDF 起始页升序)`` 重排，
   不信任调用方传入顺序；
5. 仅用标准库 ``zipfile`` + OpenXML 生成原生 ``.xlsx``，不依赖 openpyxl。
"""

from __future__ import annotations

import copy
import datetime as _dt
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

try:
    from .volume_scanner import vol_sort_key
except ImportError:  # 允许脚本方式导入
    def vol_sort_key(volume: str) -> Tuple[int, int, str]:  # type: ignore
        text = str(volume or "")
        match = re.search(r"卷\s*(\d{1,3})", text)
        number = int(match.group(1)) if match else 0
        suffix = re.search(r"[（(]\s*([上中下一二三四五六七八九十])\s*[)）]", text)
        order = {"上": 0, "中": 1, "下": 2, "一": 0, "二": 1, "三": 2,
                 "四": 3, "五": 4, "六": 5, "七": 6, "八": 7, "九": 8, "十": 9}.get(
                     suffix.group(1) if suffix else "", -1
                 )
        return (number, order, text)

__all__ = [
    "ExcelExportError",
    "STYLE_A",
    "STYLE_B",
    "STYLE_A_SHEETS",
    "STYLE_B_SHEETS",
    "STYLE_CALC_SHEET",
    "export_workbook",
    "export_blank_workbook",
    "patch_workbook",
    "validate_xlsx",
    "read_workbook_headers",
    "get_sheets",
]

STYLE_A = "A"
STYLE_B = "B"

A_COVER_SUBCOLUMNS = ["逻辑卷册", "对应原始文件名", "PDF总页数", "封面载卷内页数", "页码前置偏移", "目录核对状态"]
B_COVER_SUBCOLUMNS = ["逻辑卷册", "对应原始文件名", "PDF总页数", "卷内页数", "页码前置偏移", "材料清点核对状态"]

STYLE_A_SHEETS: Tuple[Dict[str, Any], ...] = (
    {
        "index": 0,
        "name": "0 封面与卷册映射",
        "columns": ["项目", "内容说明"],
        "subcolumns": A_COVER_SUBCOLUMNS,
        "widths": [16, 34, 12, 16, 12, 18],
        "note": "本表列明每个逻辑卷册对应的具体原始文件名，禁止让用户猜文件；页码偏移为卷内第 1 页对应的 PDF 页码减 1。",
    },
    {
        "index": 1,
        "name": "1 各案卷索引目录",
        "columns": ["卷册", "对应原始文件名", "PDF页码", "卷内页码", "卷内目录序号", "材料/证据名称", "证据种类", "涉及人员", "核心内容摘要", "缺页/重扫/形式问题"],
        "widths": [10, 30, 9, 9, 10, 26, 12, 16, 46, 26],
        "note": "按案卷物理顺序排列（逻辑卷号升序 → PDF起始页升序）；页码口径固定为 PDF页码 / 卷内页码；本表仅供律师内部校对。",
    },
    {
        "index": 2,
        "name": "2 人员一表通",
        "columns": ["姓名（含异写/绰号）", "类别", "角色/身份（起诉意见书vs起诉书）", "到案经过要点", "强制措施及折抵起止", "行政处罚", "认罪认罚", "笔录总数", "所在卷册与PDF页码", "归属线"],
        "widths": [16, 10, 28, 28, 26, 16, 14, 9, 22, 12],
        "note": "人员汇总表，按人物归类，不参与物理顺序排序；异写/绰号须合并到同一行。",
        "sort": False,
    },
    {
        "index": 3,
        "name": "3 讯问与询问笔录",
        "columns": ["编号", "卷册", "PDF页码", "卷内页码", "姓名", "笔录性质", "表头第几次", "综合推定第几次", "日期与起止时间", "讯问/询问地点", "办案人及记录人", "核心供述要点", "关键原话直引", "与前次变化/翻供", "矛盾与排非形式瑕疵", "有利/不利"],
        "widths": [8, 10, 9, 9, 12, 12, 10, 12, 22, 20, 22, 44, 40, 30, 34, 10],
        "note": "16列硬锁定；综合推定第几次须结合首页编号、正文指向前次供述与时间序三维判定；办案人及记录人必须≥2名且严禁纯数字；核心供述要点必须以【核心争点结论：……｜首次/稳定/改口/翻供】开头。",
    },
    {
        "index": 4,
        "name": "4 辨认笔录核查",
        "columns": ["编号", "卷册", "PDF页码", "卷内页码", "辨认人", "辨认时间", "辨认对象", "指认结果与照片号", "照片列表及说明页码", "见证人", "十维程序与视觉暗示瑕疵", "有利/不利"],
        "widths": [8, 10, 9, 9, 12, 18, 18, 24, 24, 12, 40, 10],
        "note": "按案卷物理顺序排列；十维瑕疵须逐项写明，不得只写“有瑕疵”。",
    },
    {
        "index": 5,
        "name": "5 书证物证鉴定与电子数据",
        "columns": ["编号", "卷册", "PDF页码", "卷内页码", "材料名称", "细分类别", "文号与日期", "关键内容与涉案数额", "扣押移送检材链核查与质证要点", "有利/不利"],
        "widths": [8, 10, 9, 9, 26, 14, 20, 40, 44, 10],
        "note": "按案卷物理顺序排列；检材链断点、提取笔录缺失、哈希值不符等须写明。",
    },
    {
        "index": 6,
        "name": "6 辩点—法条—证据映射",
        "columns": ["编号", "指控事实/争议辩点", "辩方核心主张", "现行有效法条依据（含法源等级）", "有利支撑证据（卷册+PDF页码）", "不利证据原话及具体弱点分析"],
        "widths": [8, 30, 36, 34, 30, 46],
        "note": "争点映射表，不参与物理排序；每条不利证据必须写“弱点在于……”，并注明法源等级 T1–T4。",
        "sort": False,
    },
    {
        "index": 7,
        "name": "7 证据缺口与补正调取清单",
        "columns": ["序号", "缺失/待调取/待会见核实事项", "卷内线索出处", "证明目的", "处理路径（申请法院/检察院调取、会见核实、家属补证）", "当前状态"],
        "widths": [8, 30, 22, 26, 34, 12],
        "note": "按风险高低排列，不参与物理排序；行政被告仅限从原行政卷宗补齐，禁止诉讼中自行取证。",
        "sort": False,
    },
)

STYLE_B_SHEETS: Tuple[Dict[str, Any], ...] = (
    {
        "index": 0,
        "name": "0 封面与卷册映射",
        "columns": ["项目", "内容说明"],
        "subcolumns": B_COVER_SUBCOLUMNS,
        "widths": [16, 34, 12, 12, 12, 20],
        "note": "本表列明每个逻辑卷册对应的具体原始文件名；页码偏移为卷内第 1 页对应的 PDF 页码减 1。",
    },
    {
        "index": 1,
        "name": "1 各案卷索引目录",
        "columns": ["卷册", "对应原始文件名", "PDF页码", "卷内页码", "序号", "材料/证据名称", "来源方（本方/对方/法院）", "证据类型", "内容摘要", "原复印件与形式瑕疵"],
        "widths": [10, 30, 9, 9, 8, 26, 12, 14, 40, 26],
        "note": "按案卷物理顺序排列（逻辑卷号升序 → PDF起始页升序）；页码口径固定为 PDF页码 / 卷内页码。",
    },
    {
        "index": 2,
        "name": "2 主体与法律关系一表通",
        "columns": ["名称/姓名（含简称/昵称）", "本案诉讼地位", "主体适格要素（出生年月/信用代码）", "住所地与管辖连接点", "合同/行政/劳动关系角色", "涉及卷册与PDF页码"],
        "widths": [18, 14, 26, 30, 26, 22],
        "note": "主体汇总表，按主体归类，不参与物理顺序排序；简称/昵称须合并到同一行。",
        "sort": False,
    },
    {
        "index": 3,
        "name": "3 合同公文与权属书证",
        "columns": ["编号", "卷册", "PDF页码", "卷内页码", "文件名称", "签署/作出日期", "签约或发文主体", "核心条款/决定内容原话直引", "签章骑缝章与原复印件核查", "有利/不利及质证要点"],
        "widths": [8, 10, 9, 9, 26, 18, 20, 44, 28, 36],
        "note": "按案卷物理顺序排列；核心条款须原话直引并置于「」内，禁止概括代替。",
    },
    {
        "index": 4,
        "name": "4 履约交付与资金票据",
        "columns": ["编号", "卷册", "PDF页码", "卷内页码", "凭证类型（转账/流水/发票/签收单/考勤工资）", "发生日期", "付款/交付方", "收款/签收方", "精确金额或数量", "原始摘要备注", "勾稽核对与瑕疵"],
        "widths": [8, 10, 9, 9, 18, 18, 18, 18, 16, 30, 30],
        "note": "按案卷物理顺序排列；金额须与流水/发票/签收单勾稽，差额与缺口写在本行。",
    },
    {
        "index": 5,
        "name": "5 电子沟通与言词视听",
        "columns": ["编号", "卷册", "PDF页码", "卷内页码", "载体类型（微信/邮件/录音/笔录/现场图/鉴定）", "时间区间", "参与主体及实名归属核查", "核心事实要点", "关键原话直引", "完整性与三性质证要点"],
        "widths": [8, 10, 9, 9, 16, 20, 28, 36, 36, 34],
        "note": "按案卷物理顺序排列；微信/邮件须核查实名归属页，录音须附文字稿。",
    },
    {
        "index": 6,
        "name": "6 争点—法条—证据对撞映射",
        "columns": ["编号", "争议焦点/请求权或合法性要件", "我方核心主张", "现行有效法条依据（行政含行为时法对照）", "我方支撑证据（卷册+PDF页码）", "对方抗辩/不利证据及反制（含行政【内部不外露】标记）"],
        "widths": [8, 30, 34, 34, 30, 40],
        "note": "争点映射表，不参与物理排序；行政被告内部程序疏漏须打【内部不外露】标记，绝不写入对外文书。",
        "sort": False,
    },
    {
        "index": 7,
        "name": "7 证据补正清单与专项核算",
        "columns": ["序号", "证据不全待补正/待调取事项", "缺失败诉风险", "具体补正方式（自补/律师调查令/法院协查；行政被告限原卷留存件）"],
        "widths": [8, 32, 28, 40],
        "note": "按风险高低排列，不参与物理排序；行政被告仅限从原行政卷宗补齐。",
        "sort": False,
    },
)

STYLE_CALC_SHEET: Dict[str, Any] = {
    "index": 8,
    "name": "8 专项数额与法定期限精算明细表",
    "columns": ["序号", "核算项目", "计算口径/公式", "起算日", "截止日", "基数/本金", "利率/标准", "计算结果", "依据法条或合同条款", "备注"],
    "widths": [8, 22, 34, 12, 12, 16, 14, 16, 30, 24],
    "note": "由 Python Decimal 计算脚本输出，保留计算口径与依据；本表不参与物理排序。",
    "sort": False,
}

_SHEETS_BY_STYLE = {STYLE_A: STYLE_A_SHEETS, STYLE_B: STYLE_B_SHEETS}

_CASE_TYPE_LABELS = {
    "criminal": "刑事案件",
    "civil": "民商事案件",
    "labor": "劳动人事争议",
    "administrative": "行政诉讼/复议",
    "nonlitigation": "非诉专项",
    "非诉": "非诉专项",
}


class ExcelExportError(RuntimeError):
    """Excel 生成或校验失败。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _col_letter(index: int) -> str:
    if index < 1:
        raise ExcelExportError("列号从 1 开始")
    letters = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _xml_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        text = format(value, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text
    if isinstance(value, (_dt.date, _dt.datetime)):
        return value.isoformat()[:10]
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (list, tuple, set)):
        return "、".join(str(item) for item in value)
    return str(value)


def _page_text(value: Any) -> str:
    """把页码统一为 ``4-16`` / ``23`` / ``-``。"""
    if value is None or value == "":
        return "-"
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return "{}-{}".format(int(value[0]), int(value[1]))
    if isinstance(value, dict):
        start = value.get("start", value.get("page_start", value.get("start_page")))
        end = value.get("end", value.get("page_end", value.get("end_page")))
        if start is not None and end is not None:
            return "{}-{}".format(int(start), int(end))
        if start is not None:
            return str(int(start))
    if isinstance(value, int):
        return str(value)
    text = str(value).strip()
    if not text:
        return "-"
    text = text.replace("—", "-").replace("－", "-").replace("~", "-").replace("至", "-")
    text = re.sub(r"\s*-\s*", "-", text)
    text = re.sub(r"(\d)\s+(\d)", r"\1-\2", text)
    text = re.sub(r"(?<!\d)0+(\d)", r"\1", text)
    return text or "-"


def _page_start(value: Any) -> int:
    text = _page_text(value)
    match = re.match(r"(\d+)", text)
    return int(match.group(1)) if match else 10 ** 9


_BASE_COLUMN_RE = re.compile(r"（.*?）|\(.*?\)")


def _base_column(name: str) -> str:
    return _BASE_COLUMN_RE.sub("", name).strip()


_ALIASES: Dict[str, Sequence[str]] = {
    "卷册": ("logical_vol", "volume", "vol", "卷", "卷号"),
    "对应原始文件名": ("original_filename", "filename", "source_file", "file_name", "文件名"),
    "PDF页码": ("pdf_page_range", "pdf_page", "pdf_start_page", "pdf_range"),
    "卷内页码": ("inner_page_range", "inner_page", "inner_range"),
    "卷内目录序号": ("seq", "序号", "index"),
    "编号": ("id", "no", "number", "serial", "编号（内部）"),
    "序号": ("seq", "no", "id", "index", "number"),
    "材料/证据名称": ("name", "title", "material_name", "evidence_name", "文件名称"),
    "文件名称": ("name", "title", "document_name"),
    "姓名": ("name", "person", "person_name"),
    "姓名（含异写/绰号）": ("name", "person", "person_name"),
    "名称/姓名（含简称/昵称）": ("name", "person", "entity_name"),
    "核心内容摘要": ("summary", "content_summary", "abstract"),
    "内容摘要": ("summary", "content_summary", "abstract"),
    "证据种类": ("evidence_type", "type"),
    "证据类型": ("evidence_type", "type"),
    "涉及人员": ("persons", "people", "involved_persons"),
    "有利/不利": ("stance", "favorability", "advantage"),
    "有利/不利及质证要点": ("stance", "favorability", "cross_exam"),
    "精确金额或数量": ("amount", "金额", "quantity"),
    "发生日期": ("date", "occur_date", "transaction_date"),
    "付款/交付方": ("payer", "paying_party", "deliverer"),
    "收款/签收方": ("payee", "receiving_party", "receiver"),
    "凭证类型": ("voucher_type", "instrument_type"),
    "核心供述要点": ("summary", "key_points", "statement_summary"),
    "关键原话直引": ("quote", "verbatim", "key_quote"),
    "日期与起止时间": ("datetime", "time_range", "date_time"),
    "讯问/询问地点": ("location", "place", "讯问地点", "询问地点"),
    "办案人及记录人": ("investigator", "officers", "办案人", "记录人", "investigators"),
    "笔录性质": ("record_type", "nature"),
    "表头第几次": ("header_seq", "stated_seq"),
    "综合推定第几次": ("inferred_seq", "estimated_seq", "综合推定第几次"),
    "与前次变化/翻供": ("change", "recantation"),
    "矛盾与排非形式瑕疵": ("defects", "exclusion_issues"),
    "辨认人": ("identifier", "witness"),
    "辨认时间": ("identify_time", "date"),
    "辨认对象": ("target", "identify_target"),
    "指认结果与照片号": ("result", "photo_no"),
    "照片列表及说明页码": ("photo_list", "photo_pages"),
    "见证人": ("witness", "observer"),
    "十维程序与视觉暗示瑕疵": ("defects", "procedure_issues"),
    "材料名称": ("name", "material_name"),
    "细分类别": ("subtype", "category"),
    "文号与日期": ("doc_no_date", "document_no"),
    "关键内容与涉案数额": ("content", "amount_content"),
    "扣押移送检材链核查与质证要点": ("chain_check", "seizure_chain"),
    "指控事实/争议辩点": ("issue", "dispute", "charge"),
    "辩方核心主张": ("claim", "defense_claim"),
    "现行有效法条依据": ("legal_basis", "law_basis"),
    "有利支撑证据": ("supporting_evidence", "favorable_evidence"),
    "不利证据原话及具体弱点分析": ("adverse_analysis", "weakness"),
    "缺失/待调取/待会见核实事项": ("issue", "item"),
    "卷内线索出处": ("source", "clue"),
    "证明目的": ("purpose", "proves"),
    "处理路径": ("path", "action"),
    "当前状态": ("status",),
    "证据不全待补正/待调取事项": ("issue", "item"),
    "缺失败诉风险": ("risk",),
    "具体补正方式": ("path", "action"),
    "名称/姓名（含简称/昵称）": ("name", "person", "entity_name"),
    "本案诉讼地位": ("status", "litigation_status"),
    "主体适格要素": ("qualification", "identity"),
    "住所地与管辖连接点": ("domicile", "address"),
    "合同/行政/劳动关系角色": ("role",),
    "涉及卷册与PDF页码": ("location", "vol_page"),
    "签署/作出日期": ("date", "issue_date"),
    "签约或发文主体": ("issuer", "party"),
    "核心条款/决定内容原话直引": ("quote", "key_terms"),
    "签章骑缝章与原复印件核查": ("seal_check", "signature_check"),
    "载体类型": ("carrier", "medium"),
    "时间区间": ("period", "time_range"),
    "参与主体及实名归属核查": ("participants", "identity_check"),
    "核心事实要点": ("facts", "key_facts"),
    "完整性与三性质证要点": ("authenticity", "integrity"),
    "争议焦点/请求权或合法性要件": ("issue", "dispute"),
    "我方核心主张": ("claim",),
    "现行有效法条依据": ("legal_basis", "law_basis"),
    "我方支撑证据": ("supporting_evidence",),
    "对方抗辩/不利证据及反制": ("counter", "defense"),
    "核算项目": ("item", "project"),
    "计算口径/公式": ("formula", "method"),
    "基数/本金": ("principal", "base"),
    "利率/标准": ("rate", "standard"),
    "计算结果": ("result", "amount"),
    "依据法条或合同条款": ("basis", "legal_basis"),
    "备注": ("note", "remark"),
    "类别": ("category", "type"),
    "角色/身份": ("role", "identity"),
    "归属线": ("line", "track"),
    "到案经过要点": ("arrest_process", "arrival"),
    "强制措施及折抵起止": ("coercion", "detention"),
    "行政处罚": ("admin_penalty",),
    "认罪认罚": ("plea",),
    "笔录总数": ("record_count",),
    "所在卷册与PDF页码": ("location", "vol_page"),
    "来源方": ("source_party", "source"),
    "原复印件与形式瑕疵": ("form_issue", "original_status"),
    "原始摘要备注": ("memo", "remark"),
    "勾稽核对与瑕疵": ("reconciliation", "check"),
    "缺页/重扫/形式问题": ("issues", "defects", "form_issues"),
    "核心内容摘要": ("summary", "content_summary"),
    "证据种类": ("evidence_type", "type"),
    "涉及人员": ("persons", "people"),
}


def _lookup_value(row: Dict[str, Any], column: str) -> Any:
    if column in row:
        return row[column]
    for alias in _ALIASES.get(column, ()):
        if alias in row:
            return row[alias]
    base = _base_column(column)
    if base and base in row:
        return row[base]
    for alias in _ALIASES.get(base, ()):
        if alias in row:
            return row[alias]
    return None


def _normalize_row(row: Any, columns: Sequence[str]) -> Dict[str, str]:
    if isinstance(row, (list, tuple)):
        values = list(row) + [""] * (len(columns) - len(row))
        return {column: _xml_text(value) for column, value in zip(columns, values)}
    if not isinstance(row, dict):
        raise ExcelExportError("数据行必须是 dict 或 list: {!r}".format(type(row).__name__))
    result: Dict[str, str] = {}
    for column in columns:
        value = _lookup_value(row, column)
        if column in ("PDF页码", "卷内页码"):
            result[column] = _page_text(value)
        else:
            result[column] = _xml_text(value)
    return result


def _sort_key(row: Dict[str, str]) -> Tuple[Any, ...]:
    return (
        vol_sort_key(row.get("卷册", "")),
        _page_start(row.get("PDF页码")),
        _page_start(row.get("卷内页码")),
        row.get("编号") or row.get("序号") or "",
    )


def _sort_rows(rows: List[Dict[str, str]], enabled: bool) -> List[Dict[str, str]]:
    if not enabled:
        return list(rows)
    return sorted(rows, key=_sort_key)


# ---------------------------------------------------------------------------
# 样式与工作簿 XML
# ---------------------------------------------------------------------------

_STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <numFmts count="0"/>
  <fonts count="7">
    <font><sz val="11"/><color theme="1"/><name val="宋体"/><charset val="134"/></font>
    <font><b/><sz val="12"/><color rgb="FF1F1F1F"/><name val="微软雅黑"/><charset val="134"/></font>
    <font><sz val="9"/><color rgb="FF595959"/><name val="宋体"/><charset val="134"/></font>
    <font><b/><sz val="10"/><color rgb="FF000000"/><name val="微软雅黑"/><charset val="134"/></font>
    <font><sz val="10"/><color rgb="FF000000"/><name val="宋体"/><charset val="134"/></font>
    <font><b/><sz val="10"/><color rgb="FF000000"/><name val="宋体"/><charset val="134"/></font>
    <font><sz val="9"/><color rgb="FF7F7F7F"/><name val="宋体"/><charset val="134"/></font>
  </fonts>
  <fills count="4">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFD9D9D9"/><bgColor indexed="64"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFF2F2F2"/><bgColor indexed="64"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border>
      <left style="thin"><color rgb="FFBFBFBF"/></left>
      <right style="thin"><color rgb="FFBFBFBF"/></right>
      <top style="thin"><color rgb="FFBFBFBF"/></top>
      <bottom style="thin"><color rgb="FFBFBFBF"/></bottom>
      <diagonal/>
    </border>
  </borders>
  <cellStyleXfs count="1">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>
  </cellStyleXfs>
  <cellXfs count="8">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">
      <alignment horizontal="center" vertical="center" wrapText="1"/>
    </xf>
    <xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">
      <alignment horizontal="left" vertical="top" wrapText="1"/>
    </xf>
    <xf numFmtId="0" fontId="3" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="center" vertical="center" wrapText="1"/>
    </xf>
    <xf numFmtId="0" fontId="4" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="left" vertical="top" wrapText="1"/>
    </xf>
    <xf numFmtId="0" fontId="4" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="center" vertical="center" wrapText="1"/>
    </xf>
    <xf numFmtId="0" fontId="5" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="left" vertical="top" wrapText="1"/>
    </xf>
    <xf numFmtId="0" fontId="6" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">
      <alignment horizontal="left" vertical="top" wrapText="1"/>
    </xf>
  </cellXfs>
  <cellStyles count="1">
    <cellStyle name="Normal" xfId="0" builtinId="0"/>
  </cellStyles>
  <dxfs count="0"/>
  <tableStyles count="0" defaultTableStyle="TableStyleMedium2" defaultPivotStyle="PivotStyleLight16"/>
</styleSheet>
"""

_STYLE_TITLE = 1
_STYLE_NOTE = 2
_STYLE_HEADER = 3
_STYLE_BODY = 4
_STYLE_CENTER = 5
_STYLE_KEY = 6
_STYLE_SUBNOTE = 7


def _cell_xml(ref: str, value: Any, style: int) -> str:
    text = _xml_text(value)
    if text == "":
        return '<c r="{}" s="{}"/>'.format(ref, style)
    return (
        '<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
    ).format(ref=ref, style=style, text=escape(text))


class _Sheet:
    def __init__(self, name: str, columns: Sequence[str], widths: Sequence[int]):
        self.name = name
        self.columns = list(columns)
        self.widths = list(widths)
        self.rows: List[Dict[str, Any]] = []

    @property
    def max_columns(self) -> int:
        return max([len(self.columns)] + [len(row.get("cells", [])) for row in self.rows])

    def add(
        self,
        cells: Sequence[Any],
        *,
        style: int = _STYLE_BODY,
        merge: Optional[Tuple[int, int]] = None,
        height: Optional[int] = None,
    ) -> int:
        self.rows.append({"cells": list(cells), "style": style, "merge": merge, "height": height})
        return len(self.rows)

    def to_xml(self, freeze: bool = True) -> str:
        max_cols = self.max_columns
        last_col = _col_letter(max_cols)
        last_row = max(1, len(self.rows))
        dimension = "A1:{}{}".format(last_col, last_row)

        cols_xml = []
        for index, width in enumerate(self.widths, start=1):
            cols_xml.append(
                '<col min="{min}" max="{max}" width="{width}" customWidth="1"/>'.format(
                    min=index, max=index, width=max(6, min(60, int(width)))
                )
            )
        if max_cols > len(self.widths):
            cols_xml.append(
                '<col min="{min}" max="{max}" width="14" customWidth="1"/>'.format(
                    min=len(self.widths) + 1, max=max_cols
                )
            )

        rows_xml: List[str] = []
        merges: List[str] = []
        header_row_index = 3
        for row_number, row in enumerate(self.rows, start=1):
            attrs = ' r="{}"'.format(row_number)
            if row.get("height"):
                attrs += ' ht="{}" customHeight="1"'.format(row["height"])
            cells_xml: List[str] = []
            for col_index, value in enumerate(row["cells"], start=1):
                reference = "{}{}".format(_col_letter(col_index), row_number)
                cells_xml.append(_cell_xml(reference, value, row["style"]))
            rows_xml.append("<row{}>{}</row>".format(attrs, "".join(cells_xml)))
            merge = row.get("merge")
            if merge:
                merges.append(
                    "{}{}:{}{}".format(
                        _col_letter(merge[0]), row_number, _col_letter(merge[1]), row_number
                    )
                )

        pane = ""
        if freeze:
            pane = (
                '<pane ySplit="3" topLeftCell="A4" activePane="bottomLeft" state="frozen"/>'
                '<selection pane="bottomLeft" activeCell="A4" sqref="A4"/>'
            )
        sheet_view = '<sheetViews><sheetView tabSelected="1" workbookViewId="0">{}</sheetView></sheetViews>'.format(pane)

        merge_xml = ""
        if merges:
            merge_xml = '<mergeCells count="{}">{}</mergeCells>'.format(
                len(merges), "".join('<mergeCell ref="{}"/>'.format(item) for item in merges)
            )

        auto_filter = ""
        if freeze and last_row > header_row_index and len(self.columns) > 2:
            auto_filter = '<autoFilter ref="A{0}:{1}{2}"/>'.format(header_row_index, last_col, last_row)

        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            "<sheetPr><outlinePr summaryBelow=\"1\" summaryRight=\"1\"/></sheetPr>"
            "<dimension ref=\"{dimension}\"/>"
            "{views}"
            "<sheetFormatPr defaultRowHeight=\"18\" baseColWidth=\"10\"/>"
            "<cols>{cols}</cols>"
            "<sheetData>{rows}</sheetData>"
            "{merges}"
            "{filter}"
            "<pageMargins left=\"0.5\" right=\"0.5\" top=\"0.6\" bottom=\"0.6\" header=\"0.3\" footer=\"0.3\"/>"
            "<pageSetup paperSize=\"9\" orientation=\"landscape\" fitToWidth=\"1\"/>"
            "</worksheet>"
        ).format(
            dimension=dimension,
            views=sheet_view,
            cols="".join(cols_xml),
            rows="".join(rows_xml),
            merges=merge_xml,
            filter=auto_filter,
        )


def _workbook_xml(sheet_names: Sequence[str]) -> str:
    sheets = "".join(
        '<sheet name="{name}" sheetId="{sheet_id}" r:id="rId{rel}"/>'.format(
            name=escape(name, {'"': "&quot;"}), sheet_id=index + 1, rel=index + 1
        )
        for index, name in enumerate(sheet_names)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<fileVersion appName="xl" lastEdited="7" lowestEdited="7" rupBuild="26429"/>'
        '<workbookPr defaultThemeVersion="164011"/>'
        '<bookViews><workbookView xWindow="0" yWindow="0" windowWidth="28800" windowHeight="14400"/></bookViews>'
        "<sheets>{}</sheets>"
        '<calcPr calcId="191029" fullCalcOnLoad="1"/>'
        "</workbook>"
    ).format(sheets)


def _workbook_rels(sheet_count: int) -> str:
    rels = [
        '<Relationship Id="rId{id}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{id}.xml"/>'.format(
            id=index + 1
        )
        for index in range(sheet_count)
    ]
    rels.append(
        '<Relationship Id="rId{id}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'.format(
            id=sheet_count + 1
        )
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        "{}"
        "</Relationships>"
    ).format("".join(rels))


def _root_rels() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
        "</Relationships>"
    )


def _content_types(sheet_count: int) -> str:
    overrides = [
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>',
        '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>',
    ]
    for index in range(sheet_count):
        overrides.append(
            '<Override PartName="/xl/worksheets/sheet{}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'.format(
                index + 1
            )
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        "{}"
        "</Types>"
    ).format("".join(overrides))


def _core_xml(title: str) -> str:
    now = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<dc:title>{}</dc:title><dc:creator>OpenLawyer</dc:creator><cp:lastModifiedBy>OpenLawyer</cp:lastModifiedBy>"
        '<dcterms:created xsi:type="dcterms:W3CDTF">{}</dcterms:created>'
        '<dcterms:modified xsi:type="dcterms:W3CDTF">{}</dcterms:modified>'
        "</cp:coreProperties>"
    ).format(escape(title), now, now)


def _app_xml(sheet_names: Sequence[str]) -> str:
    titles = "".join("<vt:lpstr>{}</vt:lpstr>".format(escape(name)) for name in sheet_names)
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        "<Application>OpenLawyer</Application><DocSecurity>0</DocSecurity><ScaleCrop>false</ScaleCrop>"
        "<HeadingPairs><vt:vector size=\"2\" baseType=\"variant\"><vt:variant><vt:lpstr>Worksheets</vt:lpstr></vt:variant>"
        "<vt:variant><vt:i4>{}</vt:i4></vt:variant></vt:vector></HeadingPairs>"
        "<TitlesOfParts><vt:vector size=\"{}\" baseType=\"lpstr\">{}</vt:vector></TitlesOfParts>"
        "<Company></Company><LinksUpToDate>false</LinksUpToDate><SharedDoc>false</SharedDoc>"
        "<HyperlinksChanged>false</HyperlinksChanged><AppVersion>16.0300</AppVersion>"
        "</Properties>"
    ).format(len(sheet_names), len(sheet_names), titles)


# ---------------------------------------------------------------------------
# 工作表构建
# ---------------------------------------------------------------------------


def _cover_rows(
    style: str,
    data: Dict[str, Any],
    columns: Sequence[str],
    subcolumns: Sequence[str],
    widths: Sequence[int],
) -> _Sheet:
    sheet = _Sheet("0 封面与卷册映射", columns, widths)
    case_type = data.get("case_type") or ("criminal" if style == STYLE_A else "civil")
    case_label = _CASE_TYPE_LABELS.get(str(case_type).lower(), str(case_type))
    title = data.get("title") or "全案综合证据总台账（{}专用）".format(case_label)
    sheet.add([title], style=_STYLE_TITLE, merge=(1, len(subcolumns)), height=30)
    note = data.get("cover_note") or (
        "本工作簿为律师内部校对用总台账，不得直接提交法院；所有明细按案卷物理顺序排列；"
        "页码口径固定为 PDF页码 / 卷内页码；卷册与原始文件名的对应关系见下表。"
    )
    sheet.add([note], style=_STYLE_NOTE, merge=(1, len(subcolumns)), height=38)
    sheet.add(["项目", "内容说明"], style=_STYLE_HEADER, merge=(2, len(subcolumns)), height=28)

    cover = dict(data.get("cover") or {})
    defaults = [
        ("案件名称", data.get("case_name") or cover.pop("案件名称", "")),
        ("案件类型", case_label),
        ("案号", data.get("case_no") or cover.pop("案号", "")),
        ("委托方/代理对象", data.get("client") or cover.pop("委托方/代理对象", "")),
        ("承办律师", data.get("lawyer") or cover.pop("承办律师", "")),
        ("制作日期", data.get("date") or _dt.date.today().isoformat()),
        ("版本/说明", data.get("version") or "v1.0 · OpenLawyer"),
    ]
    for key, value in defaults:
        if key in cover and cover[key]:
            value = cover[key]
        sheet.add([key, value], style=_STYLE_BODY, merge=(2, len(subcolumns)))
    for key, value in cover.items():
        if key in ("案件名称", "案号", "委托方/代理对象", "承办律师", "制作日期", "版本/说明"):
            continue
        sheet.add([key, value], style=_STYLE_BODY, merge=(2, len(subcolumns)))

    sheet.add([""], style=_STYLE_BODY, merge=(1, len(subcolumns)), height=8)
    sheet.add(list(subcolumns), style=_STYLE_HEADER, height=30)

    volumes = data.get("volumes")
    if volumes is None and isinstance(data.get("volume_map"), dict):
        volumes = data["volume_map"].get("volumes") or []
    volumes = sorted(
        [item for item in (volumes or []) if isinstance(item, dict)],
        key=lambda item: vol_sort_key(item.get("logical_vol") or item.get("卷册") or ""),
    )
    for volume in volumes:
        if not isinstance(volume, dict):
            continue
        inner_key = "封面载卷内页数" if style == STYLE_A else "卷内页数"
        row = {
            subcolumns[0]: volume.get("logical_vol") or volume.get("卷册") or "",
            subcolumns[1]: volume.get("original_filename") or volume.get("对应原始文件名") or "",
            subcolumns[2]: volume.get("pdf_pages") if volume.get("pdf_pages") is not None else volume.get("PDF总页数", ""),
            subcolumns[3]: (
                volume.get("inner_pages")
                if volume.get("inner_pages") is not None
                else (
                    max(0, int(volume.get("pdf_pages", 0)) - int(volume.get("front_offset", 0)))
                    if volume.get("pdf_pages") is not None
                    else volume.get(inner_key, "")
                )
            ),
            subcolumns[4]: volume.get("front_offset", volume.get("页码前置偏移", 0)),
            subcolumns[5]: volume.get("toc_status") or volume.get("目录核对状态") or volume.get(
                "材料清点核对状态", "待核对"
            ),
        }
        sheet.add([row.get(column, "") for column in subcolumns], style=_STYLE_BODY)
    return sheet


def _data_sheet(defn: Dict[str, Any], rows: Sequence[Any]) -> _Sheet:
    columns = list(defn["columns"])
    sheet = _Sheet(defn["name"], columns, defn.get("widths") or [14] * len(columns))
    title = "全案综合证据总台账 · {}".format(defn["name"])
    sheet.add([title], style=_STYLE_TITLE, merge=(1, len(columns)), height=30)
    sheet.add([defn.get("note", "")], style=_STYLE_NOTE, merge=(1, len(columns)), height=38)
    sheet.add(columns, style=_STYLE_HEADER, height=36)
    normalized = [_normalize_row(row, columns) for row in rows]
    normalized = _sort_rows(normalized, bool(defn.get("sort", True)))
    for row in normalized:
        sheet.add([row.get(column, "") for column in columns], style=_STYLE_BODY)
    return sheet


def _sheet_data(data: Dict[str, Any], defn: Dict[str, Any]) -> List[Any]:
    sheets = data.get("sheets") or {}
    for key in (defn["name"], str(defn["index"]), "sheet{}".format(defn["index"])):
        if key in sheets:
            value = sheets[key]
            if value is None:
                return []
            if not isinstance(value, list):
                raise ExcelExportError("{} 的数据必须是数组".format(defn["name"]))
            return value
    return []


def _fill_filenames(rows: List[Dict[str, Any]], volumes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    mapping = {}
    for volume in volumes or []:
        if not isinstance(volume, dict):
            continue
        logical = volume.get("logical_vol") or volume.get("卷册")
        if logical:
            mapping[logical] = volume.get("original_filename") or volume.get("对应原始文件名") or ""
    result: List[Dict[str, Any]] = []
    for row in rows:
        if isinstance(row, dict):
            row = dict(row)
            if not (row.get("对应原始文件名") or row.get("original_filename")):
                logical = row.get("卷册") or row.get("logical_vol") or row.get("volume")
                if logical and logical in mapping:
                    row["对应原始文件名"] = mapping[logical]
        result.append(row)
    return result


# ---------------------------------------------------------------------------
# 对外接口
# ---------------------------------------------------------------------------


def _normalize_style(case_type: str) -> str:
    key = (case_type or "").strip().lower()
    if key in ("a", "criminal", "刑事", "刑事案件"):
        return STYLE_A
    if key in ("b", "civil", "labor", "administrative", "nonlitigation", "民事", "民商事", "劳动", "行政", "非诉"):
        return STYLE_B
    raise ExcelExportError("未知案件类型: {}（应为 criminal / civil / labor / administrative / nonlitigation 或 A/B）".format(case_type))


def get_sheets(style: str, include_calc_sheet: bool = False) -> List[Dict[str, Any]]:
    normalized = _normalize_style(style)
    sheets = list(_SHEETS_BY_STYLE[normalized])
    if normalized == STYLE_B and include_calc_sheet:
        sheets.append(dict(STYLE_CALC_SHEET))
    return sheets


def export_workbook(
    case_type: str,
    data: Dict[str, Any],
    out_path: Any,
    *,
    include_calc_sheet: Optional[bool] = None,
) -> Dict[str, Any]:
    """生成双样式台账。

    ``include_calc_sheet``：样式 B 是否加挂第 9 张精算明细表；默认在
    ``data["calc_sheet"]`` 非空时自动加挂。
    """
    style = _normalize_style(case_type)
    defs = list(_SHEETS_BY_STYLE[style])
    calc_rows = data.get("calc_sheet") or data.get("calc_rows") or []
    if include_calc_sheet is None:
        include_calc_sheet = style == STYLE_B and bool(calc_rows)
    if style == STYLE_A and include_calc_sheet:
        raise ExcelExportError("样式 A 为刑事专用 8 表版，不提供第 9 张精算表；请把核算内容写入第 6 表或单独出具说明。")
    if include_calc_sheet:
        defs.append(dict(STYLE_CALC_SHEET))

    volumes = data.get("volumes")
    if volumes is None and isinstance(data.get("volume_map"), dict):
        volumes = data["volume_map"].get("volumes") or []

    built: List[_Sheet] = []
    for defn in defs:
        if defn["index"] == 0:
            built.append(_cover_rows(style, data, defn["columns"], defn["subcolumns"], defn["widths"]))
            continue
        rows = _sheet_data(data, defn)
        if defn["name"] == "1 各案卷索引目录":
            rows = _fill_filenames(rows, volumes or [])
        if defn["index"] == 8:
            rows = calc_rows
        built.append(_data_sheet(defn, rows))

    names = [sheet.name for sheet in built]
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".tmp")
    with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _content_types(len(built)))
        archive.writestr("_rels/.rels", _root_rels())
        archive.writestr("docProps/core.xml", _core_xml("全案综合证据总台账"))
        archive.writestr("docProps/app.xml", _app_xml(names))
        archive.writestr("xl/workbook.xml", _workbook_xml(names))
        archive.writestr("xl/_rels/workbook.xml.rels", _workbook_rels(len(built)))
        archive.writestr("xl/styles.xml", _STYLES_XML)
        for index, sheet in enumerate(built, start=1):
            archive.writestr("xl/worksheets/sheet{}.xml".format(index), sheet.to_xml())
    os.replace(temp, target)
    row_counts: Dict[str, int] = {}
    for defn, sheet in zip(defs, built):
        if defn["index"] == 0:
            row_counts[sheet.name] = len(volumes or [])
        else:
            row_counts[sheet.name] = max(0, len(sheet.rows) - 3)
    return {
        "path": str(target.resolve()),
        "style": style,
        "sheet_count": len(built),
        "sheet_names": names,
        "row_counts": row_counts,
    }


def export_blank_workbook(case_type: str, out_path: Any, *, include_calc_sheet: bool = False) -> Dict[str, Any]:
    """生成只有表头与封面映射的空白样例（用于交付自检）。"""
    style = _normalize_style(case_type)
    data = {
        "case_name": "（空白样例）",
        "case_type": case_type,
        "cover": {"版本/说明": "空白样例，仅用于校验列头与版式"},
        "volumes": [
            {
                "logical_vol": "卷1（上）",
                "original_filename": "【示例】诉讼证据卷一_001-120.pdf",
                "pdf_pages": 120,
                "inner_pages": 116,
                "front_offset": 4,
                "toc_status": "示例",
            },
            {
                "logical_vol": "卷1（下）",
                "original_filename": "【示例】诉讼证据卷一_121-240.pdf",
                "pdf_pages": 120,
                "inner_pages": 120,
                "front_offset": 0,
                "toc_status": "示例",
            },
        ],
        "sheets": {defn["name"]: [] for defn in _SHEETS_BY_STYLE[style]},
    }
    if include_calc_sheet:
        data["calc_sheet"] = []
    return export_workbook(case_type, data, out_path, include_calc_sheet=include_calc_sheet)



# ---------------------------------------------------------------------------
# 原位修补（P0-1）：只改目标 cell / row，保留原工作簿其它所有 XML 成员
# ---------------------------------------------------------------------------

_XLSX_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_XLSX_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_XLSX_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_XLSX_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def _xlsx_qn(tag: str) -> str:
    return "{{{}}}{}".format(_XLSX_MAIN_NS, tag)


def _xlsx_col_letter(index: int) -> str:
    value = ""
    index = max(1, int(index))
    while index:
        index, remainder = divmod(index - 1, 26)
        value = chr(65 + remainder) + value
    return value


def _xlsx_col_index(reference: str) -> int:
    letters = re.match(r"^([A-Za-z]+)", str(reference or ""))
    if not letters:
        raise ExcelExportError("非法单元格坐标: {!r}".format(reference))
    value = 0
    for char in letters.group(1).upper():
        value = value * 26 + (ord(char) - 64)
    return value


def _xlsx_row_index(reference: str) -> int:
    match = re.search(r"(\d+)$", str(reference or ""))
    if not match:
        raise ExcelExportError("非法单元格坐标: {!r}".format(reference))
    return int(match.group(1))


def _xlsx_cell_text(cell: Any, shared: Sequence[str]) -> str:
    if cell is None:
        return ""
    kind = str(cell.get("t") or "")
    if kind == "inlineStr":
        return "".join(node.text or "" for node in cell.iter(_xlsx_qn("t")))
    value = cell.find(_xlsx_qn("v"))
    raw = value.text if value is not None and value.text is not None else ""
    if kind == "s" and raw.isdigit():
        index = int(raw)
        return shared[index] if 0 <= index < len(shared) else ""
    if kind == "b":
        return "TRUE" if raw == "1" else "FALSE"
    return raw


def _xlsx_shared_strings(entries: Dict[str, bytes]) -> List[str]:
    if "xl/sharedStrings.xml" not in entries:
        return []
    root = ET.fromstring(entries["xl/sharedStrings.xml"])
    result: List[str] = []
    for item in root.findall(_xlsx_qn("si")):
        result.append("".join(node.text or "" for node in item.iter(_xlsx_qn("t"))))
    return result


def _xlsx_sheet_paths(entries: Dict[str, bytes]) -> Dict[str, str]:
    if "xl/workbook.xml" not in entries:
        raise ExcelExportError("xlsx 缺少 xl/workbook.xml")
    workbook = ET.fromstring(entries["xl/workbook.xml"])
    rels_root = ET.fromstring(entries.get("xl/_rels/workbook.xml.rels", b"<Relationships/>"))
    rels: Dict[str, str] = {}
    for rel in rels_root.findall("{{{}}}Relationship".format(_XLSX_PKG_REL_NS)):
        target = str(rel.get("Target") or "").lstrip("/")
        if not target.startswith("xl/"):
            target = "xl/" + target
        rels[str(rel.get("Id") or "")] = target
    result: Dict[str, str] = {}
    for sheet in workbook.findall(".//" + _xlsx_qn("sheet")):
        name = str(sheet.get("name") or "")
        rel_id = str(sheet.get("{{{}}}id".format(_XLSX_REL_NS)) or "")
        target = rels.get(rel_id)
        if name and target in entries:
            result[name] = target
    if not result:
        for name in entries:
            if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name):
                result[name.rsplit("/", 1)[-1].replace(".xml", "")] = name
    return result


def _xlsx_header_map(sheet: Any, shared: Sequence[str]) -> Dict[str, int]:
    rows = sheet.find(_xlsx_qn("sheetData"))
    if rows is None:
        return {}
    header = None
    for row in rows.findall(_xlsx_qn("row")):
        if int(row.get("r") or 0) == 3:
            header = row
            break
    if header is None:
        return {}
    result: Dict[str, int] = {}
    for cell in header.findall(_xlsx_qn("c")):
        text = _xlsx_cell_text(cell, shared).strip()
        if text:
            result[text] = _xlsx_col_index(str(cell.get("r") or ""))
    return result


def _xlsx_find_cell(row: Any, column: int) -> Any:
    reference = "{}{}".format(_xlsx_col_letter(column), int(row.get("r") or 0))
    for cell in row.findall(_xlsx_qn("c")):
        if str(cell.get("r") or "") == reference:
            return cell
    return None


def _xlsx_find_row(
    sheet: Any,
    shared: Sequence[str],
    *,
    row_match: Optional[Dict[str, Any]] = None,
    row_index: Optional[int] = None,
) -> Any:
    rows = sheet.find(_xlsx_qn("sheetData"))
    if rows is None:
        raise ExcelExportError("工作表缺少 sheetData")
    header = _xlsx_header_map(sheet, shared)
    candidates = []
    for row in rows.findall(_xlsx_qn("row")):
        number = int(row.get("r") or 0)
        if number < 4:
            continue
        if row_index is not None and number == int(row_index):
            candidates.append(row)
        elif row_match:
            matched = True
            for key, expected in row_match.items():
                column = header.get(str(key))
                if not column:
                    raise ExcelExportError("找不到列头: {}".format(key))
                actual = _xlsx_cell_text(_xlsx_find_cell(row, column), shared).strip()
                if actual != str(expected).strip():
                    matched = False
                    break
            if matched:
                candidates.append(row)
    if not candidates:
        target = "row_index={}".format(row_index) if row_index is not None else "row_match={}".format(row_match)
        raise ExcelExportError("找不到目标数据行: {}".format(target))
    if len(candidates) > 1:
        raise ExcelExportError("目标数据行不唯一: {}".format(row_match or row_index))
    return candidates[0]


def _xlsx_set_cell_value(cell: Any, value: Any) -> None:
    for child in list(cell):
        if child.tag in (_xlsx_qn("f"), _xlsx_qn("v"), _xlsx_qn("is")):
            cell.remove(child)
    text = "" if value is None else str(value)
    if text == "":
        cell.attrib.pop("t", None)
        return
    cell.set("t", "inlineStr")
    inline = ET.SubElement(cell, _xlsx_qn("is"))
    node = ET.SubElement(inline, _xlsx_qn("t"))
    node.set(_XLSX_XML_SPACE, "preserve")
    node.text = text


def _xlsx_get_or_create_cell(row: Any, reference: str) -> Any:
    for cell in row.findall(_xlsx_qn("c")):
        if str(cell.get("r") or "") == reference:
            return cell
    cell = ET.SubElement(row, _xlsx_qn("c"))
    cell.set("r", reference)
    return cell


def _xlsx_update_dimension(sheet: Any) -> None:
    rows = sheet.find(_xlsx_qn("sheetData"))
    if rows is None:
        return
    max_row = 1
    max_col = 1
    for row in rows.findall(_xlsx_qn("row")):
        max_row = max(max_row, int(row.get("r") or 0))
        for cell in row.findall(_xlsx_qn("c")):
            max_col = max(max_col, _xlsx_col_index(str(cell.get("r") or "")))
    dimension = sheet.find(_xlsx_qn("dimension"))
    if dimension is not None:
        dimension.set("ref", "A1:{}{}".format(_xlsx_col_letter(max_col), max_row))


def _xlsx_highlight_style(styles: Any, old_style: int, cache: Dict[int, int]) -> int:
    if old_style in cache:
        return cache[old_style]
    fills = styles.find(_xlsx_qn("fills"))
    xfs = styles.find(_xlsx_qn("cellXfs"))
    if fills is None or xfs is None:
        raise ExcelExportError("styles.xml 缺少 fills/cellXfs")
    fill_id = len(fills.findall(_xlsx_qn("fill")))
    fill = ET.SubElement(fills, _xlsx_qn("fill"))
    pattern = ET.SubElement(fill, _xlsx_qn("patternFill"))
    pattern.set("patternType", "solid")
    ET.SubElement(pattern, _xlsx_qn("fgColor")).set("rgb", "FFFFFF00")
    ET.SubElement(pattern, _xlsx_qn("bgColor")).set("indexed", "64")
    fills.set("count", str(fill_id + 1))
    existing = xfs.findall(_xlsx_qn("xf"))
    base = existing[old_style] if 0 <= old_style < len(existing) else existing[0]
    new_xf = copy.deepcopy(base)
    new_xf.set("fillId", str(fill_id))
    new_xf.set("applyFill", "1")
    xfs.append(new_xf)
    xfs.set("count", str(len(existing) + 1))
    new_style = len(existing)
    cache[old_style] = new_style
    return new_style


def patch_workbook(source_xlsx: Any, patches: Sequence[Dict[str, Any]], out_xlsx: Any) -> Dict[str, Any]:
    """以原 xlsx 为基底原位修改，绝不重造整表或覆盖原文件。"""
    source = Path(source_xlsx).expanduser().resolve()
    target = Path(out_xlsx).expanduser().resolve()
    if not source.is_file():
        raise ExcelExportError("源工作簿不存在: {}".format(source))
    if source == target:
        raise ExcelExportError("patch_workbook 禁止覆盖源文件，请输出 _V(n+1) 新文件")
    if not isinstance(patches, Sequence) or isinstance(patches, (str, bytes, dict)):
        raise ExcelExportError("patches 必须是数组")
    try:
        with zipfile.ZipFile(source) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
    except zipfile.BadZipFile as exc:
        raise ExcelExportError("源工作簿不是合法 xlsx: {}".format(exc)) from exc
    shared = _xlsx_shared_strings(entries)
    paths = _xlsx_sheet_paths(entries)
    sheet_cache: Dict[str, Any] = {}
    styles = None
    style_cache: Dict[int, int] = {}
    touched: List[str] = []
    applied = 0
    for index, patch in enumerate(patches, start=1):
        if not isinstance(patch, dict):
            raise ExcelExportError("patches[{}] 必须是对象".format(index))
        sheet_name = str(patch.get("sheet") or patch.get("sheet_name") or "")
        if not sheet_name or sheet_name not in paths:
            raise ExcelExportError("patches[{}] 指定了不存在的工作表: {!r}".format(index, sheet_name))
        if sheet_name not in sheet_cache:
            sheet_cache[sheet_name] = ET.fromstring(entries[paths[sheet_name]])
        sheet = sheet_cache[sheet_name]
        operation = str(patch.get("op") or "set_cell").lower()
        if operation == "set_cell":
            row_match = patch.get("row_match") if isinstance(patch.get("row_match"), dict) else None
            row_index = patch.get("row_index")
            if patch.get("cell"):
                reference = str(patch["cell"])
                row_number = _xlsx_row_index(reference)
                rows = sheet.find(_xlsx_qn("sheetData"))
                row = next((item for item in (rows.findall(_xlsx_qn("row")) if rows is not None else []) if int(item.get("r") or 0) == row_number), None)
                if row is None:
                    raise ExcelExportError("找不到单元格所在行: {}".format(reference))
                cell = _xlsx_get_or_create_cell(row, reference)
            else:
                row = _xlsx_find_row(sheet, shared, row_match=row_match, row_index=row_index)
                column = patch.get("column")
                headers = _xlsx_header_map(sheet, shared)
                column_index = int(column) if isinstance(column, int) else headers.get(str(column))
                if not column_index:
                    raise ExcelExportError("找不到目标列: {!r}".format(column))
                cell = _xlsx_get_or_create_cell(row, "{}{}".format(_xlsx_col_letter(column_index), int(row.get("r") or 0)))
            _xlsx_set_cell_value(cell, patch.get("value"))
            applied += 1
        elif operation == "append_row":
            row_data = patch.get("row") or patch.get("values") or {}
            if not isinstance(row_data, dict):
                raise ExcelExportError("append_row.row 必须是对象")
            rows = sheet.find(_xlsx_qn("sheetData"))
            if rows is None:
                raise ExcelExportError("工作表缺少 sheetData")
            all_rows = rows.findall(_xlsx_qn("row"))
            data_rows = [item for item in all_rows if int(item.get("r") or 0) >= 4]
            last = data_rows[-1] if data_rows else None
            new_number = max([int(item.get("r") or 0) for item in all_rows] + [3]) + 1
            new_row = ET.SubElement(rows, _xlsx_qn("row"))
            new_row.set("r", str(new_number))
            if last is not None and last.get("ht"):
                new_row.set("ht", str(last.get("ht")))
                new_row.set("customHeight", "1")
            headers = _xlsx_header_map(sheet, shared)
            for header, column in headers.items():
                if header not in row_data:
                    continue
                new_cell = _xlsx_get_or_create_cell(new_row, "{}{}".format(_xlsx_col_letter(column), new_number))
                if last is not None:
                    source_cell = _xlsx_find_cell(last, column)
                    if source_cell is not None and source_cell.get("s") is not None:
                        new_cell.set("s", str(source_cell.get("s")))
                _xlsx_set_cell_value(new_cell, row_data.get(header))
            applied += 1
        elif operation in ("highlight_row", "highlight_cell"):
            if styles is None:
                if "xl/styles.xml" not in entries:
                    raise ExcelExportError("xlsx 缺少 xl/styles.xml，无法高亮")
                styles = ET.fromstring(entries["xl/styles.xml"])
            row_match = patch.get("row_match") if isinstance(patch.get("row_match"), dict) else None
            row_index = patch.get("row_index")
            if operation == "highlight_cell" and patch.get("cell"):
                reference = str(patch["cell"])
                row_number = _xlsx_row_index(reference)
                rows = sheet.find(_xlsx_qn("sheetData"))
                row = next((item for item in (rows.findall(_xlsx_qn("row")) if rows is not None else []) if int(item.get("r") or 0) == row_number), None)
                if row is None:
                    raise ExcelExportError("找不到高亮单元格所在行: {}".format(reference))
                cells = [_xlsx_get_or_create_cell(row, reference)]
            else:
                row = _xlsx_find_row(sheet, shared, row_match=row_match, row_index=row_index)
                cells = list(row.findall(_xlsx_qn("c")))
            for cell in cells:
                old = int(cell.get("s") or 0)
                cell.set("s", str(_xlsx_highlight_style(styles, old, style_cache)))
            applied += 1
        elif operation == "delete_row":
            if patch.get("row_index") is not None and int(patch.get("row_index")) <= 3:
                raise ExcelExportError("禁止删除前 3 行表头")
            if patch.get("row_index") is None and str((patch.get("row_match") or {}).get("编号") or "") == "":
                # 其余 row_match 仍允许；仅防止无匹配条件误删
                pass
            row = _xlsx_find_row(sheet, shared, row_match=patch.get("row_match"), row_index=patch.get("row_index"))
            number = int(row.get("r") or 0)
            if number <= 3:
                raise ExcelExportError("禁止删除前 3 行表头")
            rows = sheet.find(_xlsx_qn("sheetData"))
            rows.remove(row)
            for later in rows.findall(_xlsx_qn("row")):
                later_number = int(later.get("r") or 0)
                if later_number > number:
                    later.set("r", str(later_number - 1))
                    for cell in later.findall(_xlsx_qn("c")):
                        ref = str(cell.get("r") or "")
                        if re.search(r"\d+$", ref):
                            cell.set("r", re.sub(r"\d+$", str(later_number - 1), ref))
            applied += 1
        else:
            raise ExcelExportError("未知 patch op: {}".format(operation))
        if sheet_name not in touched:
            touched.append(sheet_name)
    if styles is not None:
        entries["xl/styles.xml"] = ET.tostring(styles, encoding="UTF-8", xml_declaration=True)
    for name, sheet in sheet_cache.items():
        _xlsx_update_dimension(sheet)
        entries[paths[name]] = ET.tostring(sheet, encoding="UTF-8", xml_declaration=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    os.replace(temp, target)
    return {"ok": True, "source": str(source), "out": str(target), "applied": applied, "sheets_touched": touched}


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def _read_sheet_rows(xml_bytes: bytes) -> List[List[str]]:
    import xml.etree.ElementTree as ET

    namespace = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    root = ET.fromstring(xml_bytes)
    rows: List[List[str]] = []
    for row in root.findall("m:sheetData/m:row", namespace):
        values: List[str] = []
        for cell in row.findall("m:c", namespace):
            text_node = cell.find("m:is/m:t", namespace)
            if text_node is None:
                value_node = cell.find("m:v", namespace)
                values.append(value_node.text if value_node is not None and value_node.text else "")
            else:
                values.append(text_node.text or "")
        rows.append(values)
    return rows


def read_workbook_headers(path: Any) -> Dict[str, Any]:
    """读取每个 Sheet 的第 3 行表头、冻结窗格与行数。"""
    target = Path(path)
    if not target.exists():
        raise ExcelExportError("文件不存在: {}".format(target))
    result: Dict[str, Any] = {"sheets": [], "ok": True, "errors": []}
    with zipfile.ZipFile(target) as archive:
        names = set(archive.namelist())
        required = {"[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/styles.xml"}
        missing = required - names
        if missing:
            raise ExcelExportError("xlsx 缺少必需部件: {}".format(", ".join(sorted(missing))))
        root = ET.fromstring(archive.read("xl/workbook.xml"))
        namespace = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        sheets = root.findall("m:sheets/m:sheet", namespace)
        for index, sheet in enumerate(sheets, start=1):
            sheet_name = sheet.get("name") or ""
            sheet_xml = archive.read("xl/worksheets/sheet{}.xml".format(index))
            rows = _read_sheet_rows(sheet_xml)
            headers = rows[2] if len(rows) >= 3 else []
            subheaders = next((row for row in rows if row and row[0] == "逻辑卷册"), [])
            pane = b'ySplit="3"' in sheet_xml and b'state="frozen"' in sheet_xml
            result["sheets"].append(
                {
                    "name": sheet_name,
                    "headers": headers,
                    "subheaders": subheaders,
                    "freeze": pane,
                    "row_count": len(rows),
                    "rows": rows,
                }
            )
    return result


def _cell(row: Sequence[str], index: int) -> str:
    return str(row[index] if index < len(row) else "").strip()


def _investigator_names(value: str) -> List[str]:
    return [item.strip() for item in re.split(r"[、,，;；/\s]+", value) if item.strip()]


def _validate_style_a_data(sheet: Dict[str, Any], errors: List[str]) -> None:
    headers = list(sheet.get("headers") or [])
    rows = list(sheet.get("rows") or [])
    if len(rows) <= 3:
        return
    index = {name: position for position, name in enumerate(headers)}
    if "问数" in index:
        errors.append("刑事《3 讯问与询问笔录》不得出现“问数”列")
    required = ("编号", "综合推定第几次", "讯问/询问地点", "办案人及记录人", "核心供述要点")
    missing = [name for name in required if name not in index]
    if missing:
        errors.append("刑事《3 讯问与询问笔录》缺少硬校验列：{}".format("、".join(missing)))
        return
    seen_times: Dict[tuple, str] = {}
    for row_number, row in enumerate(rows[3:], start=4):
        if not any(str(value).strip() for value in row):
            continue
        record_id = _cell(row, index["编号"])
        if not re.fullmatch(r"R\d{3}", record_id):
            errors.append("第{}行 编号“{}”不符合 R001... 规则".format(row_number, record_id))
        inferred = _cell(row, index["综合推定第几次"])
        if not inferred:
            errors.append("第{}行 综合推定第几次为空".format(row_number))
        location = _cell(row, index["讯问/询问地点"])
        if not location:
            errors.append("第{}行 讯问/询问地点为空".format(row_number))
        investigators = _cell(row, index["办案人及记录人"])
        if not investigators:
            errors.append("第{}行 办案人及记录人为空".format(row_number))
        elif re.fullmatch(r"[\d\s,，、;；/]+", investigators):
            errors.append("第{}行 办案人及记录人疑似页码/纯数字：{}".format(row_number, investigators))
        elif len(_investigator_names(investigators)) < 2:
            errors.append("第{}行 办案人及记录人少于2名：{}".format(row_number, investigators))
        core = _cell(row, index["核心供述要点"])
        if not core.startswith("【") or "】" not in core or "｜" not in core:
            errors.append("第{}行 核心供述要点未以【核心争点结论：……｜首次/稳定/改口/翻供】开头".format(row_number))
        elif not any(token in core for token in ("首次", "稳定", "改口", "翻供")):
            errors.append("第{}行 核心供述要点缺少供述状态（首次/稳定/改口/翻供）".format(row_number))
        if inferred and location:
            key = (_cell(row, index.get("姓名", 4)), _cell(row, index.get("日期与起止时间", 8)))
            prior = seen_times.get(key)
            if prior and prior != location:
                errors.append("第{}行 同人同时间跨地点“分身”讯问：{} vs {}".format(row_number, prior, location))
            seen_times[key] = location


def _validate_style_a_ids(sheet: Dict[str, Any], prefix: str, errors: List[str]) -> None:
    headers = list(sheet.get("headers") or [])
    if "编号" not in headers:
        return
    position = headers.index("编号")
    for row_number, row in enumerate(list(sheet.get("rows") or [])[3:], start=4):
        if not any(str(value).strip() for value in row):
            continue
        value = _cell(row, position)
        if not re.fullmatch(prefix + r"\d{3}", value):
            errors.append("第{}行 编号“{}”不符合 {}{{001...}} 规则".format(row_number, value, prefix))


def validate_xlsx(path: Any, *, expected_style: Optional[str] = None) -> Dict[str, Any]:
    """校验 xlsx 可解压、XML 合法、Sheet 名与第 3 行表头完全匹配、冻结窗格存在。"""
    target = Path(path)
    errors: List[str] = []
    try:
        info = read_workbook_headers(target)
    except (zipfile.BadZipFile, OSError, ValueError, ET.ParseError) as exc:
        return {"ok": False, "errors": ["无法解析 xlsx: {}".format(exc)], "style": None, "sheets": []}
    names = [sheet["name"] for sheet in info["sheets"]]
    style = _normalize_style(expected_style) if expected_style else (
        STYLE_A if "2 人员一表通" in names else STYLE_B
    )
    defs = list(_SHEETS_BY_STYLE[style])
    if "8 专项数额与法定期限精算明细表" in names:
        defs.append(dict(STYLE_CALC_SHEET))
    expected_names = [defn["name"] for defn in defs]
    if names != expected_names:
        errors.append("Sheet 名称或顺序不符：期望 {}，实际 {}".format(expected_names, names))
    by_name = {sheet["name"]: sheet for sheet in info["sheets"]}
    for defn in defs:
        sheet = by_name.get(defn["name"])
        if sheet is None:
            errors.append("缺少 Sheet：{}".format(defn["name"]))
            continue
        if not sheet["freeze"]:
            errors.append("{} 未设置 ySplit=3 冻结窗格".format(defn["name"]))
        expected_headers = list(defn["columns"])
        actual = [value for value in sheet["headers"][: len(expected_headers)]]
        if actual != expected_headers:
            errors.append(
                "{} 表头不符：\n期望 {}\n实际 {}".format(defn["name"], expected_headers, actual)
            )
        if defn.get("subcolumns"):
            expected_sub = list(defn["subcolumns"])
            actual_sub = list(sheet.get("subheaders") or [])[: len(expected_sub)]
            if actual_sub != expected_sub:
                errors.append(
                    "{} 卷册映射子表表头不符：\n期望 {}\n实际 {}".format(
                        defn["name"], expected_sub, actual_sub
                    )
                )
        if style == STYLE_A and defn["name"] == "3 讯问与询问笔录":
            _validate_style_a_data(sheet, errors)
        if style == STYLE_A and defn["name"] == "4 辨认笔录核查":
            _validate_style_a_ids(sheet, "I", errors)
        if style == STYLE_A and defn["name"] == "5 书证物证鉴定与电子数据":
            _validate_style_a_ids(sheet, "E", errors)
    return {
        "ok": not errors,
        "errors": errors,
        "style": style,
        "sheets": info["sheets"],
    }
