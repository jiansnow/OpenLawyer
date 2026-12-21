# -*- coding: utf-8 -*-
"""模块 3 · L0 / L1 / L2 总分账与反向探针（``ledger_engine.py``）

职责
----
1. **体量路由**：总字符 ``<= 15,000`` 且总页数 ``<= 20`` 走 ``DIRECT`` 单次直通；
   否则强制 ``CHUNKED`` 微批次（每批 ``<= 8,000`` 字符），避免"中间迷失"；
2. **L2 原文切片库**：``l2_chunks.jsonl`` 逐条保存 100% 脱敏原文，严格按
   ``(卷册物理顺序, PDF 起始页)`` 排列，记录 ``chunk_id / logical_vol /
   original_filename / pdf_page_range / inner_page_range / source_seq /
   evidence_type / text_masked / visual_flag``；
3. **L0 / L1 校验**：L0 全局总账必须含**两张独立时间线**；L1 分册内部必须按 ``source_seq`` 升序，直引必须置于
   ``「……」``、概括必须前置 ``【转述】``
   （案件事实时间线 / 诉讼办案程序时间线）与"不利→弱点在于"对撞；
4. **反向探针**：``reverse_probe()`` 用后文争议焦点关键词全文回搜 L2，
   自动揪出前序批次被忽略的关联原文；
5. **精准回溯**：``surgical_fetch()`` 按卷/页/关键词定位到具体切片与页码。

仅使用 Python 3 标准库；不在此模块调用任何大模型。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import re
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple, Union

try:  # 同包内复用卷册排序键，保证 L2 与 Excel 物理顺序一致
    from .volume_scanner import vol_sort_key as _vol_sort_key
except ImportError:  # 允许以脚本方式单独载入
    def _vol_sort_key(volume: str) -> Tuple[int, int, str]:  # type: ignore
        text = unicodedata.normalize("NFKC", volume or "").strip()
        match = re.search(r"卷\s*(\d{1,3})", text)
        number = int(match.group(1)) if match else 0
        order = -1
        suffix = re.search(r"[（(]\s*([上中下一二三四五六七八九十])\s*[)）]", text)
        if suffix:
            order = {"上": 0, "中": 1, "下": 2, "一": 0, "二": 1, "三": 2,
                     "四": 3, "五": 4, "六": 5, "七": 6, "八": 7, "九": 8, "十": 9}.get(suffix.group(1), 99)
        return (number, order, text)

__all__ = [
    "DIRECT_MAX_CHARS",
    "DIRECT_MAX_PAGES",
    "CHUNK_MAX_CHARS",
    "L0_MAX_CHARS",
    "L1_LEDGER_MAX_CHARS",
    "L1_SHARD_MAX_CHARS",
    "VOLUME_SINGLE_TASK_MAX_PAGES",
    "VOLUME_SINGLE_TASK_MAX_CHARS",
    "L1_DISPUTE_CONTEXT_BUDGET",
    "L1_MAP_BATCH_MAX_CHARS",
    "L1_MAP_SUMMARY_MAX_CHARS",
    "plan_volume_distillation",
    "write_l2_distilled_md",
    "assert_l2_complete",
    "plan_l1_dispute_mapreduce",
    "VISUAL_FLAGS",
    "L2_REQUIRED_FIELDS",
    "LedgerError",
    "L2Store",
    "LedgerEngine",
    "route_by_size",
    "build_l2_chunks",
    "write_l2",
    "read_l2",
    "build_l1_skeleton",
    "write_l1_ledgers",
    "validate_l1",
    "validate_l0",
    "reverse_probe",
    "surgical_fetch",
    "vol_sort_key",
    "split_text",
    "max_visual_flag",
]

DIRECT_MAX_CHARS = 15_000
DIRECT_MAX_PAGES = 20
CHUNK_MAX_CHARS = 8_000
L0_MAX_CHARS = 6_000
L1_LEDGER_MAX_CHARS = 10_000
L1_SHARD_MAX_CHARS = 8_000
VOLUME_SINGLE_TASK_MAX_PAGES = 50
VOLUME_SINGLE_TASK_MAX_CHARS = 35_000
L1_DISPUTE_CONTEXT_BUDGET = 12_000
L1_MAP_BATCH_MAX_CHARS = 10_000
L1_MAP_SUMMARY_MAX_CHARS = 4_000

VISUAL_FLAGS = ("GREEN", "YELLOW", "RED")
_FLAG_RANK = {"GREEN": 0, "YELLOW": 1, "RED": 2}
_VALID_EVIDENCE_HINT = (
    "讯问笔录",
    "询问笔录",
    "辨认笔录",
    "书证",
    "物证",
    "鉴定意见",
    "电子数据",
    "视听资料",
    "勘验检查",
    "合同",
    "流水",
    "发票",
    "送达",
    "程序文书",
    "其他",
)

L2_REQUIRED_FIELDS = (
    "chunk_id",
    "logical_vol",
    "original_filename",
    "pdf_page_range",
    "inner_page_range",
    "source_seq",
    "evidence_type",
    "text_masked",
    "visual_flag",
)


class LedgerError(RuntimeError):
    """总分账构建或校验失败。"""


def vol_sort_key(volume: str) -> Tuple[int, int, str]:
    """对外暴露卷册排序键（与 volume_scanner 同一实现）。"""
    return _vol_sort_key(volume)


def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def max_visual_flag(*flags: Optional[str]) -> str:
    """取多个视觉标记中的最高风险等级。"""
    best = "GREEN"
    for flag in flags:
        if not flag:
            continue
        normalized = str(flag).upper()
        if normalized not in _FLAG_RANK:
            raise LedgerError("非法 visual_flag: {}（必须是 {} 之一）".format(flag, "/".join(VISUAL_FLAGS)))
        if _FLAG_RANK[normalized] > _FLAG_RANK[best]:
            best = normalized
    return best


def _page_range(start: Union[int, str, None], end: Union[int, str, None]) -> str:
    if start in (None, ""):
        return "-"
    try:
        start_i = int(start)
    except (TypeError, ValueError):
        return str(start)
    if end in (None, "", start):
        return str(start_i)
    try:
        end_i = int(end)
    except (TypeError, ValueError):
        return str(start_i)
    if end_i < start_i:
        start_i, end_i = end_i, start_i
    return "{}-{}".format(start_i, end_i)


def _range_start(page_range: str) -> int:
    match = re.match(r"(\d+)", page_range or "")
    return int(match.group(1)) if match else 10 ** 9


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 体量路由
# ---------------------------------------------------------------------------


def route_by_size(
    total_chars: int,
    total_pages: int,
    *,
    direct_max_chars: int = DIRECT_MAX_CHARS,
    direct_max_pages: int = DIRECT_MAX_PAGES,
    chunk_max_chars: int = CHUNK_MAX_CHARS,
) -> Dict[str, Any]:
    """判定 DIRECT / CHUNKED 并给出微批次计划。

    >>> route_by_size(12000, 12)["mode"]
    'DIRECT'
    >>> route_by_size(32000, 60)["mode"]
    'CHUNKED'
    """
    if total_chars < 0 or total_pages < 0:
        raise LedgerError("字符数与页数不能为负")
    if chunk_max_chars <= 0:
        raise LedgerError("chunk_max_chars 必须为正整数")

    if total_chars <= direct_max_chars and total_pages <= direct_max_pages:
        return {
            "mode": "DIRECT",
            "total_chars": int(total_chars),
            "total_pages": int(total_pages),
            "batch_chars": int(total_chars),
            "estimated_batches": 1,
            "reason": "字符 {} <= {} 且页数 {} <= {}，可单次直通。".format(
                total_chars, direct_max_chars, total_pages, direct_max_pages
            ),
            "must_persist_l2": True,
            "note": "即使 DIRECT 也必须先落 L2 原文切片库，再由 L1 分账归并 L0 全局总账，避免后续无法回溯。",
        }

    estimated = max(1, int(math.ceil(float(total_chars) / float(chunk_max_chars))))
    reasons: List[str] = []
    if total_chars > direct_max_chars:
        reasons.append("字符 {} > {}".format(total_chars, direct_max_chars))
    if total_pages > direct_max_pages:
        reasons.append("页数 {} > {}".format(total_pages, direct_max_pages))
    return {
        "mode": "CHUNKED",
        "total_chars": int(total_chars),
        "total_pages": int(total_pages),
        "batch_chars": int(chunk_max_chars),
        "estimated_batches": estimated,
        "reason": "；".join(reasons) + "，强制分批蒸馏，每批 <= {} 字符。".format(chunk_max_chars),
        "must_persist_l2": True,
        "note": "每批只读 L2 原文切片库，不得整库塞入上下文；批间以 L1 分类分账衔接，最后归并 L0 全局总账并跑反向探针。",
    }


# ---------------------------------------------------------------------------
# 文本切片
# ---------------------------------------------------------------------------


def split_text(text: str, max_chars: int = CHUNK_MAX_CHARS) -> List[str]:
    """按字符预算切分文本，优先在段落/句末断开；拼接可无损还原原文。"""
    if max_chars <= 0:
        raise LedgerError("max_chars 必须为正整数")
    if text is None:
        return [""]
    if text == "":
        return [""]
    if len(text) <= max_chars:
        return [text]

    pieces: List[str] = []
    start = 0
    length = len(text)
    while start < length:
        hard_end = min(start + max_chars, length)
        if hard_end >= length:
            pieces.append(text[start:])
            break
        floor = start + int(max_chars * 0.6)
        window = text[floor:hard_end]
        cut = -1
        for pattern in (r"\n\n", r"\n", r"[。！？；]"):
            matches = list(re.finditer(pattern, window))
            if matches:
                cut = floor + matches[-1].end()
                break
        if cut <= start:
            cut = hard_end
        pieces.append(text[start:cut])
        start = cut
    return pieces


# ---------------------------------------------------------------------------
# L2 构建
# ---------------------------------------------------------------------------


def _normalize_page(page: Dict[str, Any]) -> Dict[str, Any]:
    logical_vol = str(page.get("logical_vol") or page.get("volume") or "")
    if not logical_vol:
        raise LedgerError("L2 页记录缺少 logical_vol")
    pdf_page = page.get("pdf_page")
    if pdf_page in (None, ""):
        raise LedgerError("L2 页记录缺少 pdf_page: {}".format(page.get("original_filename")))
    inner_page = page.get("inner_page")
    if inner_page in (None, ""):
        inner_page = pdf_page
    text = page.get("text")
    if text is None:
        text = page.get("text_masked") or ""
    return {
        "logical_vol": logical_vol,
        "original_filename": str(page.get("original_filename") or page.get("source_file") or ""),
        "pdf_page": int(pdf_page),
        "inner_page": int(inner_page),
        "text": str(text),
        "evidence_type": str(page.get("evidence_type") or "其他"),
        "visual_flag": max_visual_flag(page.get("visual_flag")),
        "notes": page.get("notes") or "",
    }




# ---------------------------------------------------------------------------
# P0-3：按卷/材料单元全量蒸馏规划、L2 落盘与两阶段门禁
# ---------------------------------------------------------------------------


def _volume_items(volume_map: Any) -> List[Dict[str, Any]]:
    if isinstance(volume_map, dict):
        values = volume_map.get("volumes") or volume_map.get("items") or []
    elif isinstance(volume_map, (list, tuple)):
        values = list(volume_map)
    else:
        values = []
    return [dict(item) for item in values if isinstance(item, dict)]


def _page_number(page: Dict[str, Any]) -> int:
    for key in ("pdf_page", "pdf_page_start", "pdf_start_page"):
        try:
            value = int(page.get(key))
            if value > 0:
                return value
        except (TypeError, ValueError):
            continue
    return 0


def _page_inner_number(page: Dict[str, Any]) -> int:
    for key in ("inner_page", "inner_page_start", "inner_start_page"):
        try:
            value = int(page.get(key))
            if value > 0:
                return value
        except (TypeError, ValueError):
            continue
    return _page_number(page)


def _page_chars(page: Dict[str, Any]) -> int:
    try:
        explicit = int(page.get("char_count"))
        if explicit >= 0:
            return explicit
    except (TypeError, ValueError):
        pass
    return len(str(page.get("text_masked") or page.get("text") or ""))


def _toc_units(toc_baseline: Any, volume_map: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    if isinstance(toc_baseline, dict):
        volumes = toc_baseline.get("volumes")
        if isinstance(volumes, dict):
            for volume_name, payload in volumes.items():
                for entry in (payload or {}).get("entries") or []:
                    copied = dict(entry)
                    copied.setdefault("logical_vol", volume_name)
                    entries.append(copied)
        elif isinstance(volumes, list):
            entries.extend(item for item in volumes if isinstance(item, dict))
        if not entries and isinstance(toc_baseline.get("entries"), list):
            entries.extend(item for item in toc_baseline["entries"] if isinstance(item, dict))
    offsets = {
        str(item.get("logical_vol") or ""): int(item.get("front_offset") or 0)
        for item in volume_map
    }
    result: List[Dict[str, Any]] = []
    for entry in entries:
        volume = str(entry.get("logical_vol") or entry.get("volume") or "")
        if not volume:
            continue
        start = entry.get("pdf_page_start", entry.get("pdf_start_page"))
        end = entry.get("pdf_page_end", entry.get("pdf_end_page"))
        inner_start = entry.get("inner_page_start", entry.get("inner_page") or entry.get("inner_start_page"))
        inner_end = entry.get("inner_page_end", entry.get("inner_page") or entry.get("inner_end_page"))
        try:
            if start is None and inner_start is not None:
                start = int(inner_start) + offsets.get(volume, 0)
            if end is None and inner_end is not None:
                end = int(inner_end) + offsets.get(volume, 0)
            start_i = int(start) if start not in (None, "") else 0
            end_i = int(end) if end not in (None, "") else start_i
        except (TypeError, ValueError):
            start_i, end_i = 0, 0
        if end_i < start_i:
            start_i, end_i = end_i, start_i
        result.append({
            "name": str(entry.get("name") or entry.get("material_name") or entry.get("title") or "材料"),
            "evidence_type": str(entry.get("evidence_type") or entry.get("证据种类") or "其他"),
            "logical_vol": volume,
            "pdf_page_start": start_i,
            "pdf_page_end": end_i,
            "inner_page_start": int(inner_start) if str(inner_start or "").isdigit() else start_i,
            "inner_page_end": int(inner_end) if str(inner_end or "").isdigit() else end_i,
            "char_count": 0,
            "chunk_ids": [],
            "status": "pending",
        })
    return result


def plan_volume_distillation(
    volume_map: Any,
    pages: Sequence[Dict[str, Any]],
    toc_baseline: Any = None,
    *,
    chunks: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """按卷页数与字符预算生成全量 L2 蒸馏任务和材料单元清单。

    单卷 <=50 页且 <=35,000 字生成 1 个整卷任务；超限按连续、无重叠的
    50 页窗口切分。``units[]`` 尽量从卷内目录生成，目录缺失时以整卷为
    一个材料单元。该函数只做规划，不读取模型、不调用网络。
    """
    volumes = _volume_items(volume_map)
    page_rows = [dict(item) for item in pages or [] if isinstance(item, dict)]
    by_volume: Dict[str, List[Dict[str, Any]]] = {}
    for page in page_rows:
        volume = str(page.get("logical_vol") or page.get("volume") or "卷1")
        by_volume.setdefault(volume, []).append(page)
    for volume in volumes:
        name = str(volume.get("logical_vol") or "")
        if name:
            by_volume.setdefault(name, [])
    units = _toc_units(toc_baseline, volumes)
    units_by_volume: Dict[str, List[Dict[str, Any]]] = {}
    for unit in units:
        units_by_volume.setdefault(unit["logical_vol"], []).append(unit)
    tasks: List[Dict[str, Any]] = []
    volume_payloads: List[Dict[str, Any]] = []
    for volume in sorted(by_volume, key=_vol_sort_key):
        rows = sorted(by_volume[volume], key=lambda item: _page_number(item))
        chars = sum(_page_chars(item) for item in rows)
        declared_pages = next(
            (item.get("pdf_pages") for item in volumes if str(item.get("logical_vol") or "") == volume),
            None,
        )
        try:
            total_pages = max(len(rows), int(declared_pages or 0))
        except (TypeError, ValueError):
            total_pages = len(rows)
        # 没有逐页记录时仍可按卷页数生成一个空任务，供真实材料后续读取。
        if not rows:
            rows = [{"pdf_page": 1, "inner_page": 1, "text": "", "char_count": 0}]
        volume_units = units_by_volume.setdefault(volume, [])
        if not volume_units:
            fallback_unit = {
                "name": volume,
                "evidence_type": "其他",
                "logical_vol": volume,
                "pdf_page_start": _page_number(rows[0]),
                "pdf_page_end": max(_page_number(rows[-1]), total_pages),
                "inner_page_start": _page_inner_number(rows[0]),
                "inner_page_end": _page_inner_number(rows[-1]),
                "char_count": chars,
                "chunk_ids": [],
                "status": "pending",
            }
            volume_units.append(fallback_unit)
            units.append(fallback_unit)
        # 封面、未列入目录的附页等也要有可提交的编号，保留原有目录编号。
        listed = set()
        for u in volume_units:
            listed.update(range(max(1, u["pdf_page_start"]), min(total_pages, u["pdf_page_end"]) + 1))
        for page_no in range(1, total_pages + 1):
            if page_no in listed:
                continue
            extra = dict(logical_vol=volume, name="未编目页 P{}".format(page_no),
                         evidence_type="未编目", pdf_page_start=page_no, pdf_page_end=page_no,
                         inner_page_start=None, inner_page_end=None, chunk_ids=[], status="pending")
            units.append(extra)
            volume_units.append(extra)
        # 把字符数分配到目录单元；落在单元内的页字符数累加。
        for unit in volume_units:
            start, end = int(unit.get("pdf_page_start") or 0), int(unit.get("pdf_page_end") or 0)
            unit["char_count"] = sum(
                _page_chars(page) for page in by_volume[volume]
                if start <= _page_number(page) <= end
            ) if end >= start else int(unit.get("char_count") or 0)
        groups: List[List[Dict[str, Any]]] = []
        current: List[Dict[str, Any]] = []
        current_chars = 0
        for page in rows:
            size = _page_chars(page)
            if current and (
                len(current) >= VOLUME_SINGLE_TASK_MAX_PAGES
                or current_chars + size > VOLUME_SINGLE_TASK_MAX_CHARS
            ):
                groups.append(current)
                current, current_chars = [], 0
            current.append(page)
            current_chars += size
        if current:
            groups.append(current)
        if not groups:
            groups = [rows]
        for index, group in enumerate(groups, start=1):
            page_start = _page_number(group[0])
            page_end = _page_number(group[-1])
            if len(groups) == 1:
                task_id = "DISTILL-{}".format(volume)
            else:
                task_id = "DISTILL-{}-{} [P{}-{}]".format(volume, index, page_start, page_end)
            unit_ids = [
                unit["unit_id"] for unit in volume_units
                if int(unit.get("pdf_page_end") or 0) >= page_start
                and int(unit.get("pdf_page_start") or 0) <= page_end
            ] if any(unit.get("unit_id") for unit in volume_units) else []
            tasks.append({
                "task_id": task_id,
                "logical_vol": volume,
                "pdf_page_start": page_start,
                "pdf_page_end": page_end,
                "inner_page_start": _page_inner_number(group[0]),
                "inner_page_end": _page_inner_number(group[-1]),
                "char_count": sum(_page_chars(item) for item in group),
                "page_count": len(group),
                "unit_ids": unit_ids,
                "status": "pending",
            })
        volume_payloads.append({
            "logical_vol": volume,
            "pdf_pages": total_pages,
            "char_count": chars,
            "task_count": len([item for item in tasks if item["logical_vol"] == volume]),
        })
    # 统一编号 U001...；保留目录顺序（卷内顺序）。
    for index, unit in enumerate(units, start=1):
        unit.setdefault("unit_id", "U{:03d}".format(index))
        unit["status"] = unit.get("status") or "pending"
    # 给任务补 unit_ids（目录单元已编号之后）。
    for task in tasks:
        task["unit_ids"] = [
            unit["unit_id"] for unit in units
            if unit["logical_vol"] == task["logical_vol"]
            and int(unit.get("pdf_page_end") or 0) >= int(task["pdf_page_start"])
            and int(unit.get("pdf_page_start") or 0) <= int(task["pdf_page_end"])
        ]
    # 若调用方已有 L2 chunks，按卷页范围把 chunk_id 挂到材料单元。
    if chunks:
        for unit in units:
            unit["chunk_ids"] = [
                str(chunk.get("chunk_id")) for chunk in chunks
                if str(chunk.get("logical_vol") or "") == unit["logical_vol"]
                and int(str(chunk.get("pdf_page_range") or "0").split("-", 1)[0] or 0) <= int(unit.get("pdf_page_end") or 0)
                and int(str(chunk.get("pdf_page_range") or "0").split("-", 1)[-1] or 0) >= int(unit.get("pdf_page_start") or 0)
            ]
    return {
        "schema": "openlawyer.distillation_plan.v1",
        "plan_id": uuid.uuid4().hex,
        "generated_at": _now_iso(),
        "limits": {
            "single_task_max_pages": VOLUME_SINGLE_TASK_MAX_PAGES,
            "single_task_max_chars": VOLUME_SINGLE_TASK_MAX_CHARS,
        },
        "volumes": volume_payloads,
        "tasks": tasks,
        "task_count": len(tasks),
        "units": units,
        "unit_count": len(units),
        "note": "按卷页/字符连续切分；unit 为材料单元，L2 蒸馏完成后须 100% 覆盖。",
    }


def _read_plan(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError):
        return {}


_UNIT_CARD = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]+|[-*][ \t]+)?(?:\*\*)?\[UNIT:(U\d{3,})(?:[ \t]*\|([^\]\r\n]*))?\](?:\*\*)?",
    re.MULTILINE,
)
_CARD_RANGE = re.compile(r"(?<![A-Za-z])P(?:DF)?\s*(\d+)(?:\s*[-–—~至]\s*P?(\d+))?\s*$", re.I)


def _distilled_path(db: Path, task: Dict[str, Any]) -> Path:
    filename = "L2_{}_P{}-{}.md".format(_safe_slug(task["logical_vol"]),
                                       task["pdf_page_start"], task["pdf_page_end"])
    return db / "l2_distilled" / filename


def _check_cards(task: Dict[str, Any], units: Dict[str, Any], content: str,
                 declared: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """以独立的材料单元清单核对实际头卡、卷页及正文。跨任务材料每段均须有记录。"""
    start, end = task["pdf_page_start"], task["pdf_page_end"]
    volume = task["logical_vol"]
    ranges = {uid: (max(start, u["pdf_page_start"]), min(end, u["pdf_page_end"]))
              for uid, u in units.items() if u["logical_vol"] == volume
              and u["pdf_page_end"] >= start and u["pdf_page_start"] <= end}
    errors = []
    if not ranges:
        errors.append("此任务没有可核对的材料单元，请检查目录与页码")
    cards = list(_UNIT_CARD.finditer(content))
    if len(cards) != len(re.findall(r"\[UNIT:", content)):
        errors.append("存在格式错误的 UNIT 头卡")
    seen, valid, pages = set(), set(), set()
    for i, card in enumerate(cards):
        uid = card[1]
        if uid in seen:
            errors.append("重复编号 " + uid)
            continue
        seen.add(uid)
        if uid not in ranges:
            errors.append("本任务以外的编号 " + uid)
            continue
        body = content[card.end():cards[i+1].start() if i+1 < len(cards) else len(content)]
        body = re.sub(r"<!--.*?-->", "", body, flags=re.S).strip()
        if not re.search(r"[^\W_]", body) or body in ("待填", "待补充", "TODO"):
            errors.append(uid + " 缺少正文")
            continue
        coords = (card[2] or "").split("|", 1)[0].strip()
        match = _CARD_RANGE.search(coords)
        if not match or coords[:match.start()].strip() not in ("", volume):
            errors.append(uid + " 卷页格式应为 " + volume + " P起-止")
            continue
        lo, hi = ranges[uid]
        if (int(match[1]), int(match[2] or match[1])) != (lo, hi):
            errors.append("{} 应为 {} P{}-{}".format(uid, volume, lo, hi))
            continue
        valid.add(uid)
        pages.update(range(lo, hi + 1))
    if set(range(start, end + 1)) != pages:
        errors.append("单元未覆盖完整任务页范围，请检查缺项和目录")
    missing = sorted(set(ranges) - valid)
    for uid in missing:
        errors.append("缺失 {} {} P{}-{}".format(uid, volume, *ranges[uid]))
    if declared is not None and (not all(isinstance(x, str) for x in declared)
                                 or len(declared) != len(valid) or set(declared) != valid):
        errors.append("unit_ids 与实际有效头卡不符")
    return {"ok": not errors, "errors": errors, "unit_ids": sorted(valid),
            "missing_units": missing, "covered_pages": sorted(pages),
            "missing_pages": sorted(set(range(start, end + 1)) - pages),
            "header_card_count": len(cards), "header_card_ok": not errors}


def _write_l2_json(path: Path, payload: Dict[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def write_l2_distilled_md(
    case_dir: Any,
    task_id: str,
    logical_vol: str,
    page_start: int,
    page_end: int,
    markdown_content: str,
    *,
    unit_ids: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """提交完整任务。失败时保留旧底稿与计划，返回需要补齐的单元。"""
    db = Path(case_dir).expanduser().resolve() / "01_ledger_db"
    plan_path = db / "distillation_plan.json"
    plan = _read_plan(plan_path)
    task = next((t for t in plan.get("tasks", []) if t["task_id"] == task_id), None)
    if not task or (task["logical_vol"], task["pdf_page_start"], task["pdf_page_end"]) != (
            logical_vol, int(page_start), int(page_end)):
        raise LedgerError("任务编号、卷册或页码与蒸馏计划不符")
    if not markdown_content.strip():
        raise LedgerError("L2 蒸馏内容为空")
    units = {u["unit_id"]: u for u in plan["units"]}
    check = _check_cards(task, units, markdown_content, unit_ids)
    if not check["ok"]:
        return dict(check, task_id=task_id, saved=False)
    path = _distilled_path(db, task)
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path = db / "distillation_manifest.json"
    manifest = _read_plan(manifest_path)
    if manifest_path.exists() and not isinstance(manifest.get("tasks"), dict):
        raise LedgerError("蒸馏清单损坏，请核对后再提交")
    temp = path.with_suffix(".md.tmp")
    temp.write_bytes(markdown_content.encode("utf-8"))
    temp.replace(path)
    meta = dict(task_id=task_id, logical_vol=logical_vol, pdf_page_start=page_start,
                pdf_page_end=page_end, path=str(path), chars=len(markdown_content),
                header_card_count=check["header_card_count"], unit_ids=check["unit_ids"],
                status="completed", sha256=_hash_text(markdown_content), plan_id=plan.get("plan_id"))
    manifest.setdefault("schema", "openlawyer.distillation_manifest.v1")
    manifest.setdefault("tasks", {})[task_id] = meta
    manifest["updated_at"] = _now_iso()
    _write_l2_json(manifest_path, manifest)
    task.update(status="completed", path=str(path), header_card_count=len(check["unit_ids"]))
    # 保留原计划的 unit_ids。跨任务材料只在所有分段提交后完成。
    unfinished = {uid for t in plan["tasks"] if t["status"] != "completed" for uid in t["unit_ids"]}
    for uid in check["unit_ids"]:
        units[uid]["status"] = "pending" if uid in unfinished else "distilled"
    _write_l2_json(plan_path, plan)
    return dict(check, saved=True, task_id=task_id, path=str(path), chars=len(markdown_content))


def assert_l2_complete(case_dir: Any) -> Dict[str, Any]:
    """重新读取实际落盘产物。历史状态、声明的页码以及任务清单均不能单独证明完成。"""
    db = Path(case_dir).expanduser().resolve() / "01_ledger_db"
    plan_path = db / "distillation_plan.json"
    manifest_path = db / "distillation_manifest.json"
    plan = _read_plan(plan_path)
    if not plan_path.exists() and not manifest_path.exists():
        return {"ok": True, "skipped": True, "reason": "NO_DISTILLATION_PLAN",
                "pending_tasks": [], "pending_units": [], "coverage": {}}
    tasks = plan.get("tasks") or []
    rows = plan.get("units") or []
    volumes = plan.get("volumes") or []
    if (not tasks or not rows or not volumes
            or not all(isinstance(group, list) and all(isinstance(item, dict) for item in group)
                       for group in (tasks, rows, volumes))
            or len(tasks) != plan.get("task_count", len(tasks))
            or len({t.get("task_id") for t in tasks}) != len(tasks)
            or any(not v.get("logical_vol") or not isinstance(v.get("pdf_pages"), int) for v in volumes)
            or any(not u.get("unit_id") for u in rows)
            or any(not t.get("task_id") or not isinstance(t.get("unit_ids"), list) for t in tasks)
            or any(item.get("logical_vol") not in {v["logical_vol"] for v in volumes}
                   or not isinstance(item.get("pdf_page_start"), int)
                   or not isinstance(item.get("pdf_page_end"), int) for item in rows + tasks)):
        return {"ok": False, "errors": ["蒸馏计划无效或缺失，请重新核对入卷清单"],
                "pending_tasks": [], "pending_units": [], "coverage": {}}
    units = {u["unit_id"]: u for u in rows}
    records = _read_plan(manifest_path).get("tasks") or {}
    if not isinstance(records, dict) or not all(isinstance(r, dict) for r in records.values()):
        records = {}
    done, pending, errors = [], [], []
    pages = {v["logical_vol"]: set() for v in volumes}
    pending_units, seen_units = set(), set()
    if len(units) != len(rows) or len(rows) != plan.get("unit_count", len(rows)):
        errors.append("计划材料编号重复或总数不符")
    for task in tasks:
        key = task["task_id"]
        record = records.get(key) or {}
        path = _distilled_path(db, task)
        reasons = []
        if record.get("status") != "completed" or record.get("plan_id") != plan.get("plan_id"):
            reasons.append("尚未提交当前计划的底稿")
        else:
            try:
                content = path.read_bytes().decode("utf-8")
            except (OSError, UnicodeError):
                reasons.append("底稿缺失或无法读取")
            else:
                check = _check_cards(task, units, content, record.get("unit_ids"))
                reasons.extend(check["errors"])
                if record.get("sha256") and record["sha256"] != _hash_text(content):
                    reasons.append("底稿已改变，请复核后重新提交")
                if not reasons:
                    pages[task["logical_vol"]].update(check["covered_pages"])
                    seen_units.update(check["unit_ids"])
        if reasons:
            pending.append(key)
            pending_units.update(task["unit_ids"])
            errors.extend(key + " " + reason for reason in reasons)
        else:
            done.append(key)
    pending_units.update(set(units) - seen_units)
    if pending_units:
        errors.append("未完成单元 " + "、".join(sorted(pending_units)[:10]))
    coverage = {}
    for vol in volumes:
        name = vol["logical_vol"]
        expected = set(range(1, vol["pdf_pages"] + 1))
        missing = sorted(expected - pages[name])
        coverage[name] = {"expected_pages": len(expected), "covered_pages": len(expected & pages[name]),
                          "missing_pages": missing, "extra_pages": sorted(pages[name] - expected),
                          "pending_tasks": sum(t["task_id"] in pending and t["logical_vol"] == name for t in tasks)}
        if not expected or pages[name] != expected:
            errors.append("{} 页范围不完整或越界，缺页 {}".format(name, missing[:20]))
    return {"ok": not errors, "errors": errors, "pending_tasks": pending,
            "pending_units": sorted(pending_units), "completed_tasks": sorted(done),
            "coverage": coverage, "task_count": len(tasks), "unit_count": len(units)}


def plan_l1_dispute_mapreduce(
    dispute_id: str,
    dispute_name: str,
    matched_l2_items: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """按争点命中的 L2 正文预算生成 DIRECT / MAP_REDUCE 计划。"""
    items = [dict(item) for item in matched_l2_items or [] if isinstance(item, dict)]
    total = sum(len(str(item.get("text_masked") or item.get("text") or "")) for item in items)
    base = {
        "schema": "openlawyer.l1_dispute_mapreduce.v1",
        "dispute_id": str(dispute_id),
        "dispute_name": str(dispute_name),
        "matched_count": len(items),
        "total_chars": total,
        "max_context_chars": L1_DISPUTE_CONTEXT_BUDGET,
        "max_map_batch_chars": L1_MAP_BATCH_MAX_CHARS,
        "max_map_summary_chars": L1_MAP_SUMMARY_MAX_CHARS,
    }
    if total <= L1_DISPUTE_CONTEXT_BUDGET:
        base.update({"mode": "DIRECT", "map_batches": [], "reduce_step": None})
        return base
    expanded: List[Dict[str, Any]] = []
    for item in items:
        text = str(item.get("text_masked") or item.get("text") or "")
        if len(text) <= L1_MAP_BATCH_MAX_CHARS:
            expanded.append(item)
            continue
        # 单个超长证据也必须切片，保证 Map 每批 <=10,000 字。
        for offset in range(0, len(text), L1_MAP_BATCH_MAX_CHARS):
            segment = dict(item)
            segment["text_masked"] = text[offset:offset + L1_MAP_BATCH_MAX_CHARS]
            segment["segment_index"] = offset // L1_MAP_BATCH_MAX_CHARS + 1
            expanded.append(segment)
    batches: List[Dict[str, Any]] = []
    current: List[Dict[str, Any]] = []
    current_chars = 0
    for item in expanded:
        size = len(str(item.get("text_masked") or item.get("text") or ""))
        if current and current_chars + size > L1_MAP_BATCH_MAX_CHARS:
            batches.append({"items": current, "chars": current_chars})
            current, current_chars = [], 0
        current.append(item)
        current_chars += size
    if current:
        batches.append({"items": current, "chars": current_chars})
    map_batches = []
    for index, batch in enumerate(batches, start=1):
        first = batch["items"][0]
        last = batch["items"][-1]
        label = "P{}-P{}".format(first.get("pdf_page_range") or first.get("pdf_page") or "?",
                                 last.get("pdf_page_range") or last.get("pdf_page") or "?")
        map_batches.append({
            "batch_id": "M{}".format(index),
            "chars": batch["chars"],
            "chunk_ids": [item.get("chunk_id") for item in batch["items"] if item.get("chunk_id")],
            "output_hint": "L1_{}-{}_{}.md".format(_safe_slug(dispute_id), index, label),
            "max_summary_chars": L1_MAP_SUMMARY_MAX_CHARS,
        })
    base.update({
        "mode": "MAP_REDUCE",
        "map_batches": map_batches,
        "reduce_step": {
            "output_hint": "L1_{}_reduce.md".format(_safe_slug(dispute_id)),
            "max_summary_chars": L1_MAP_SUMMARY_MAX_CHARS,
            "instruction": "对每个 map 中间结论去重、保留卷页坐标与冲突，再归并总览。",
        },
        "note": "输入超过 12,000 字；必须先 Map 分批归纳，禁止一次塞入上下文。",
    })
    return base


def build_l2_chunks(
    pages: Sequence[Dict[str, Any]],
    *,
    max_chars: int = CHUNK_MAX_CHARS,
    start_seq: int = 1,
    case_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """把逐页文本构建成 L2 切片（严格按原卷物理顺序）。

    ``pages`` 每条须含 ``logical_vol / original_filename / pdf_page / inner_page /
    text``，可选 ``evidence_type`` 与 ``visual_flag``。

    切片规则：
    * 只有同卷、同证据类别、且未超字符预算的连续页才合并；
    * 单页文本超预算时按段落/句末再切，页码区间记同一页；
    * ``source_seq`` 从 ``start_seq`` 起全局递增（跨卷不重置）。
    """
    if not pages:
        return []

    normalized = [_normalize_page(page) for page in pages]
    normalized.sort(key=lambda item: (vol_sort_key(item["logical_vol"]), item["pdf_page"], item["inner_page"]))

    chunks: List[Dict[str, Any]] = []
    seq = int(start_seq)

    def flush(buffer: List[Dict[str, Any]], text_parts: List[str]) -> None:
        nonlocal seq
        if not buffer:
            return
        text = "\n".join(part for part in text_parts if part is not None)
        first, last = buffer[0], buffer[-1]
        chunk = {
            "chunk_id": "L2-{:05d}".format(seq),
            "logical_vol": first["logical_vol"],
            "original_filename": first["original_filename"],
            "pdf_page_range": _page_range(first["pdf_page"], last["pdf_page"]),
            "inner_page_range": _page_range(first["inner_page"], last["inner_page"]),
            "source_seq": seq,
            "evidence_type": first["evidence_type"],
            "text_masked": text,
            "visual_flag": max_visual_flag(*[item["visual_flag"] for item in buffer]),
            "char_count": len(text),
            "page_count": len(buffer),
            "sha256": _hash_text(text),
            "case_id": case_id,
            "built_at": _now_iso(),
        }
        chunks.append(chunk)
        seq += 1

    buffer: List[Dict[str, Any]] = []
    buffer_parts: List[str] = []
    buffer_chars = 0

    for page in normalized:
        can_merge = bool(buffer) and (
            buffer[0]["logical_vol"] == page["logical_vol"]
            and buffer[0]["evidence_type"] == page["evidence_type"]
            and page["pdf_page"] == buffer[-1]["pdf_page"] + 1
            and page["inner_page"] == buffer[-1]["inner_page"] + 1
            and buffer_chars + len(page["text"]) + 1 <= max_chars
        )
        if buffer and not can_merge:
            flush(buffer, buffer_parts)
            buffer, buffer_parts, buffer_chars = [], [], 0

        if len(page["text"]) > max_chars:
            if buffer:
                flush(buffer, buffer_parts)
                buffer, buffer_parts, buffer_chars = [], [], 0
            for piece in split_text(page["text"], max_chars):
                buffer = [page]
                buffer_parts = [piece]
                buffer_chars = len(piece)
                flush(buffer, buffer_parts)
                buffer, buffer_parts, buffer_chars = [], [], 0
            continue

        buffer.append(page)
        buffer_parts.append(page["text"])
        buffer_chars += len(page["text"]) + 1

    if buffer:
        flush(buffer, buffer_parts)
    return chunks


def write_l2(path: Union[str, Path], chunks: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """写出 ``l2_chunks.jsonl``；写入前按 ``source_seq`` 重排并校验物理顺序。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(chunks, key=lambda item: int(item["source_seq"]))
    physical = sorted(
        ordered,
        key=lambda item: (vol_sort_key(item["logical_vol"]), _range_start(item["pdf_page_range"]),
                           int(item["source_seq"])),
    )
    order_ok = [int(item["source_seq"]) for item in ordered] == [int(item["source_seq"]) for item in physical]
    with target.open("w", encoding="utf-8") as handle:
        for item in ordered:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    return {
        "path": str(target.resolve()),
        "count": len(ordered),
        "total_chars": sum(int(item.get("char_count") or len(item.get("text_masked") or "")) for item in ordered),
        "physical_order_ok": order_ok,
    }


def read_l2(path: Union[str, Path]) -> List[Dict[str, Any]]:
    """读取 ``l2_chunks.jsonl``，并做最小结构校验。"""
    target = Path(path)
    if not target.exists():
        raise LedgerError("L2 文件不存在: {}".format(target))
    chunks: List[Dict[str, Any]] = []
    with target.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise LedgerError("L2 第 {} 行不是合法 JSON: {}".format(line_number, exc)) from exc
            missing = [field for field in L2_REQUIRED_FIELDS if field not in record]
            if missing:
                raise LedgerError("L2 第 {} 行缺字段: {}".format(line_number, ", ".join(missing)))
            chunks.append(record)
    chunks.sort(key=lambda item: int(item["source_seq"]))
    return chunks


# ---------------------------------------------------------------------------
# L2Store
# ---------------------------------------------------------------------------


class L2Store:
    """L2 原文切片库的查询门面。"""

    def __init__(self, chunks: Sequence[Dict[str, Any]]):
        self.chunks: List[Dict[str, Any]] = sorted(chunks, key=lambda item: int(item["source_seq"]))
        self._by_id: Dict[str, Dict[str, Any]] = {item["chunk_id"]: item for item in self.chunks}

    @classmethod
    def from_file(cls, path: Union[str, Path]) -> "L2Store":
        return cls(read_l2(path))

    def to_file(self, path: Union[str, Path]) -> Dict[str, Any]:
        return write_l2(path, self.chunks)

    def __len__(self) -> int:
        return len(self.chunks)

    def __iter__(self) -> Iterator[Dict[str, Any]]:
        return iter(self.chunks)

    def get(self, chunk_id: str) -> Dict[str, Any]:
        record = self._by_id.get(chunk_id)
        if record is None:
            raise LedgerError("L2 中不存在 chunk_id={}".format(chunk_id))
        return record

    def volumes(self) -> List[str]:
        seen: List[str] = []
        for chunk in self.chunks:
            if chunk["logical_vol"] not in seen:
                seen.append(chunk["logical_vol"])
        return sorted(seen, key=vol_sort_key)

    def stats(self) -> Dict[str, Any]:
        by_vol: Dict[str, Dict[str, Any]] = {}
        by_flag: Dict[str, int] = {flag: 0 for flag in VISUAL_FLAGS}
        by_type: Dict[str, int] = {}
        for chunk in self.chunks:
            vol = chunk["logical_vol"]
            slot = by_vol.setdefault(vol, {"chunks": 0, "chars": 0, "pdf_pages": [], "files": set()})
            slot["chunks"] += 1
            slot["chars"] += int(chunk.get("char_count") or len(chunk.get("text_masked") or ""))
            slot["files"].add(chunk.get("original_filename") or "")
            start = _range_start(chunk["pdf_page_range"])
            if start < 10 ** 9:
                slot["pdf_pages"].append(start)
            by_flag[chunk.get("visual_flag", "GREEN")] = by_flag.get(chunk.get("visual_flag", "GREEN"), 0) + 1
            by_type[chunk.get("evidence_type", "其他")] = by_type.get(chunk.get("evidence_type", "其他"), 0) + 1
        volumes = {}
        for vol, slot in by_vol.items():
            volumes[vol] = {
                "chunks": slot["chunks"],
                "chars": slot["chars"],
                "files": sorted(name for name in slot["files"] if name),
                "pdf_page_min": min(slot["pdf_pages"]) if slot["pdf_pages"] else None,
                "pdf_page_max": max(slot["pdf_pages"]) if slot["pdf_pages"] else None,
            }
        return {
            "chunks": len(self.chunks),
            "chars": sum(int(item.get("char_count") or len(item.get("text_masked") or "")) for item in self.chunks),
            "volumes": volumes,
            "by_visual_flag": by_flag,
            "by_evidence_type": by_type,
            "source_seq_range": [self.chunks[0]["source_seq"], self.chunks[-1]["source_seq"]] if self.chunks else None,
        }

    def validate(self) -> Dict[str, Any]:
        """校验 L2 结构、排序与哈希。"""
        errors: List[str] = []
        warnings: List[str] = []
        if not self.chunks:
            errors.append("L2 为空")
            return {"ok": False, "errors": errors, "warnings": warnings}
        previous_seq = None
        previous_key: Optional[Tuple[Any, ...]] = None
        for chunk in self.chunks:
            missing = [field for field in L2_REQUIRED_FIELDS if field not in chunk]
            if missing:
                errors.append("{} 缺字段 {}".format(chunk.get("chunk_id"), ",".join(missing)))
                continue
            seq = int(chunk["source_seq"])
            if previous_seq is not None and seq != previous_seq + 1:
                errors.append("source_seq 不连续：{} → {}".format(previous_seq, seq))
            previous_seq = seq
            key = (vol_sort_key(chunk["logical_vol"]), _range_start(chunk["pdf_page_range"]), seq)
            if previous_key is not None and key < previous_key:
                errors.append("{} 违反原卷物理顺序".format(chunk["chunk_id"]))
            previous_key = key
            if chunk.get("sha256") and chunk["sha256"] != _hash_text(chunk.get("text_masked") or ""):
                errors.append("{} 文本哈希不匹配".format(chunk["chunk_id"]))
            if not _CHUNK_ID_RE.match(str(chunk.get("chunk_id") or "")):
                errors.append("{} chunk_id 格式非法（应为 L2-xxxxx）".format(chunk.get("chunk_id")))
            if chunk.get("visual_flag") not in VISUAL_FLAGS:
                errors.append("{} visual_flag 非法".format(chunk["chunk_id"]))
            if not chunk.get("text_masked"):
                warnings.append("{} 文本为空".format(chunk["chunk_id"]))
        return {"ok": not errors, "errors": errors, "warnings": warnings, "checked": len(self.chunks)}

    def find(
        self,
        *,
        keyword: Optional[str] = None,
        logical_vol: Optional[str] = None,
        pdf_page: Optional[int] = None,
        evidence_type: Optional[str] = None,
        visual_flag: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for chunk in self.chunks:
            if logical_vol and chunk["logical_vol"] != logical_vol:
                continue
            if evidence_type and chunk.get("evidence_type") != evidence_type:
                continue
            if visual_flag and chunk.get("visual_flag") != visual_flag:
                continue
            if pdf_page is not None:
                start = _range_start(chunk["pdf_page_range"])
                match = re.match(r"(\d+)(?:-(\d+))?$", chunk["pdf_page_range"] or "")
                end = int(match.group(2)) if (match and match.group(2)) else start
                if not (start <= int(pdf_page) <= end):
                    continue
            if keyword and keyword not in (chunk.get("text_masked") or ""):
                continue
            results.append(chunk)
        return results


# ---------------------------------------------------------------------------
# L1 构建与校验
# ---------------------------------------------------------------------------


def _safe_slug(text: str) -> str:
    slug = re.sub(r"[\\/:*?\"<>|\s]+", "_", text or "未分类").strip("_")
    return slug or "未分类"


def build_l1_skeleton(
    chunks: Sequence[Dict[str, Any]],
    *,
    evidence_fields: Optional[Dict[str, Sequence[str]]] = None,
) -> Dict[str, Any]:
    """按证据类别建立 L1 分册骨架，分册内部严格保留物理顺序。

    返回 ``{"ledgers": {类别: [条目骨架...]}, "order_ok": bool}``；
    条目只含坐标与占位字段，供后续蒸馏填入摘要/直引。
    """
    ledgers: Dict[str, List[Dict[str, Any]]] = {}
    for chunk in sorted(chunks, key=lambda item: int(item["source_seq"])):
        evidence_type = chunk.get("evidence_type") or "其他"
        fields = (evidence_fields or {}).get(evidence_type, ())
        entry = {
            "logical_vol": chunk["logical_vol"],
            "original_filename": chunk.get("original_filename"),
            "pdf_page_range": chunk.get("pdf_page_range"),
            "inner_page_range": chunk.get("inner_page_range"),
            "chunk_ids": [chunk["chunk_id"]],
            "source_seq": int(chunk["source_seq"]),
            "summary": "",
            "quote": "",
            "persons": [],
            "fields": {name: "" for name in fields},
        }
        ledgers.setdefault(evidence_type, []).append(entry)
    order_ok = all(
        [int(item["source_seq"]) for item in entries] == sorted(int(item["source_seq"]) for item in entries)
        for entries in ledgers.values()
    )
    return {"ledgers": ledgers, "order_ok": order_ok}


def _entry_chars(entry: Dict[str, Any]) -> int:
    return len(json.dumps(entry, ensure_ascii=False, separators=(",", ":")))


def _shard_entries(entries: Sequence[Dict[str, Any]], max_chars: int = L1_SHARD_MAX_CHARS) -> List[List[Dict[str, Any]]]:
    shards: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    size = 0
    for entry in entries:
        item_size = _entry_chars(entry)
        if current and size + item_size > max_chars:
            shards.append(current)
            current, size = [], 0
        current.append(dict(entry))
        size += item_size
    if current:
        shards.append(current)
    return shards


def _shard_markdown(evidence_type: str, entries: Sequence[Dict[str, Any]], *, shard_no: int, total: int) -> str:
    first = int(entries[0].get("source_seq") or 0) if entries else 0
    last = int(entries[-1].get("source_seq") or 0) if entries else 0
    lines = [
        "# L1 分类分账：{}（分片 {}/{}）".format(evidence_type, shard_no, total),
        "",
        "- 类别：{}".format(evidence_type),
        "- 范围标签：seq{}-seq{}".format(first, last),
        "- 说明：按原卷物理顺序排列；引用坐标指向 L2。",
        "",
    ]
    for index, entry in enumerate(entries, start=1):
        lines.append("## 条目 {}-{}".format(shard_no, index))
        lines.append("")
        lines.append("- source_seq：{}".format(entry.get("source_seq") or ""))
        lines.append("- chunk_ids：{}".format("、".join(str(item) for item in entry.get("chunk_ids") or [])))
        lines.append("- summary：{}".format(entry.get("summary") or ""))
        if entry.get("quote"):
            lines.append("- quote：{}".format(entry.get("quote")))
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def write_l1_ledgers(entries: Sequence[Dict[str, Any]], out_dir: Union[str, Path]) -> Dict[str, Any]:
    """按证据类别写 L1；单分类超过 10,000 字自动分片为 md，单片 ≤8,000 字。"""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for entry in entries:
        evidence_type = entry.get("evidence_type") or "其他"
        grouped.setdefault(evidence_type, []).append(dict(entry))
    written: List[Dict[str, Any]] = []
    for category_no, evidence_type in enumerate(sorted(grouped), start=1):
        ordered = sorted(grouped[evidence_type], key=lambda item: int(item.get("source_seq") or 0))
        payload = {
            "schema": "openlawyer.l1_ledger.v1",
            "evidence_type": evidence_type,
            "generated_at": _now_iso(),
            "count": len(ordered),
            "entries": ordered,
        }
        total_chars = len(json.dumps(payload, ensure_ascii=False))
        if total_chars <= L1_LEDGER_MAX_CHARS:
            path = target_dir / "l1_{}.json".format(_safe_slug(evidence_type))
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written.append({"evidence_type": evidence_type, "path": str(path.resolve()), "count": len(ordered), "chars": total_chars})
            continue
        shards = _shard_entries(ordered)
        for shard_no, shard in enumerate(shards, start=1):
            first = int(shard[0].get("source_seq") or 0) if shard else 0
            last = int(shard[-1].get("source_seq") or 0) if shard else 0
            path = target_dir / "L1_{:02d}-{:02d}_seq{}-{}.md".format(category_no, shard_no, first, last)
            path.write_text(_shard_markdown(evidence_type, shard, shard_no=shard_no, total=len(shards)), encoding="utf-8")
            sidecar = path.with_suffix(".json")
            sidecar.write_text(json.dumps({
                "schema": "openlawyer.l1_ledger.v1",
                "evidence_type": evidence_type,
                "shard": shard_no,
                "shards": len(shards),
                "range": "seq{}-seq{}".format(first, last),
                "entries": shard,
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written.append({
                "evidence_type": evidence_type,
                "path": str(path.resolve()),
                "count": len(shard),
                "chars": sum(_entry_chars(item) for item in shard),
                "shard": shard_no,
                "shards": len(shards),
            })
    return {
        "written": written,
        "total": sum(item["count"] for item in written),
        "split": any(item.get("shard") for item in written),
    }


def validate_l1(
    entries: Sequence[Dict[str, Any]],
    l2: Union[L2Store, Sequence[Dict[str, Any]]],
    *,
    volume_pages: Optional[Dict[str, int]] = None,
    volume_offsets: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    """校验 L1 分账：坐标可回溯、直引格式、转述标记、物理顺序与页码越界。"""
    store = l2 if isinstance(l2, L2Store) else L2Store(l2)
    errors: List[str] = []
    warnings: List[str] = []
    by_type: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {}

    for index, entry in enumerate(entries):
        label = "条目#{}".format(index + 1)
        if not entry.get("summary"):
            errors.append("{} 缺少 summary（概括内容）".format(label))
        chunk_ids = entry.get("chunk_ids") or []
        if isinstance(chunk_ids, str):
            chunk_ids = [chunk_ids]
        if not chunk_ids:
            errors.append("{} 缺少 chunk_ids，无法回溯 L2".format(label))
            seq = int(entry.get("source_seq") or 0)
        else:
            seq = 10 ** 12
            for chunk_id in chunk_ids:
                if not _CHUNK_ID_RE.match(str(chunk_id)):
                    errors.append("{} 引用原文切片 ID 格式非法（应为 L2-xxxxx）：{}".format(label, chunk_id))
                    continue
                try:
                    chunk = store.get(str(chunk_id))
                except LedgerError:
                    errors.append("{} 引用了不存在的 {}".format(label, chunk_id))
                    continue
                seq = min(seq, int(chunk["source_seq"]))
                if volume_pages:
                    vol = chunk["logical_vol"]
                    start = _range_start(chunk["pdf_page_range"])
                    match = re.match(r"(\d+)(?:-(\d+))?$", chunk["pdf_page_range"] or "")
                    end = int(match.group(2)) if (match and match.group(2)) else start
                    limit = volume_pages.get(vol)
                    if limit is not None and end > limit:
                        errors.append("{} 在 {} 的 PDF 页码 {} 超出总页数 {}".format(label, vol, chunk["pdf_page_range"], limit))
            if seq == 10 ** 12:
                seq = int(entry.get("source_seq") or 0)

        quote = entry.get("quote") or entry.get("verbatim") or entry.get("key_quote") or ""
        chunk_text_corpus = ""
        for chunk_id in chunk_ids:
            try:
                chunk_text_corpus += store.get(str(chunk_id)).get("text_masked") or ""
            except LedgerError:
                pass
        if quote:
            if not (quote.startswith("「") and quote.endswith("」")):
                errors.append("{} 直引必须整体置于「……」内".format(label))
            else:
                body = quote[1:-1]
                fragments = [part.strip() for part in re.split(r"…+", body) if part.strip()]
                normalized_corpus = re.sub(r"\s+", "", chunk_text_corpus)
                missing_fragments = [
                    fragment for fragment in fragments
                    if re.sub(r"\s+", "", fragment) not in normalized_corpus
                ]
                if chunk_text_corpus and missing_fragments:
                    errors.append(
                        "{} 直引与 L2 原文不一致（未命中：{}）".format(
                            label, " / ".join(item[:20] for item in missing_fragments[:3])
                        )
                    )
        transcript = entry.get("transcript") or entry.get("paraphrase") or ""
        if transcript and not str(transcript).startswith("【转述】"):
            errors.append("{} 转述内容必须前置【转述】".format(label))
        content = entry.get("content") or ""
        if content:
            open_count = content.count("「")
            close_count = content.count("」")
            if open_count != close_count:
                errors.append("{} content 中「」不配对".format(label))

        evidence_type = entry.get("evidence_type") or "其他"
        by_type.setdefault(evidence_type, []).append((seq, entry))

    for evidence_type, items in by_type.items():
        seqs = [seq for seq, _ in items]
        if seqs != sorted(seqs):
            errors.append("L1 分册《{}》未按 source_seq 升序（必须保留原卷物理顺序）".format(evidence_type))
        if len(seqs) != len(set(seqs)):
            warnings.append("L1 分册《{}》存在相同 source_seq，可能有重复录入".format(evidence_type))

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "checked": len(entries),
        "by_type": {key: len(value) for key, value in by_type.items()},
    }


# ---------------------------------------------------------------------------
# L0 校验
# ---------------------------------------------------------------------------


_TABLE_ROW_RE = re.compile(r"^\s*\|")
_CHUNK_ID_RE = re.compile(r"^L2-\d{5}$")


def validate_l0(markdown: str) -> Dict[str, Any]:
    """校验 L0 全局总账的硬性结构。

    必须包含：
    * 《案件事实时间线》与《诉讼/办案程序时间线》**两张独立表**；
    * 角色/代号对照表；
    * 正反证据对撞：含"不利"的行必须在同行或后两行出现"弱点在于"；
    * 《证据缺口清单》。
    """
    errors: List[str] = []
    warnings: List[str] = []
    text = markdown or ""
    if len(text) > L0_MAX_CHARS:
        errors.append("L0 全局总账超过 {} 字硬限（当前 {} 字）；L0 永不拆分文件".format(L0_MAX_CHARS, len(text)))
    lines = text.splitlines()

    timeline_headings = [
        line for line in lines
        if "时间线" in line and not line.strip().startswith("|") and line.strip()
    ]
    fact_timeline = [line for line in timeline_headings if "事实" in line]
    procedure_timeline = [line for line in timeline_headings if ("程序" in line or "诉讼" in line)]

    if not fact_timeline:
        errors.append("缺少《案件事实时间线》独立表标题")
    if not procedure_timeline:
        errors.append("缺少《诉讼/办案程序时间线》独立表标题（不得与事实时间线合并）")
    if fact_timeline and procedure_timeline and fact_timeline[0].strip() == procedure_timeline[0].strip():
        errors.append("事实时间线与程序时间线被合并为同一标题，违反红线一")

    if not re.search(r"代号|角色对照|角色表", text):
        warnings.append("未发现代号/角色对照表，L0 可能缺少角色映射")

    def table_rows_after(heading: str) -> List[str]:
        try:
            index = next(i for i, line in enumerate(lines) if line.strip() == heading.strip())
        except StopIteration:
            return []
        rows: List[str] = []
        for line in lines[index + 1:]:
            if line.lstrip().startswith("#"):
                break
            if _TABLE_ROW_RE.match(line):
                rows.append(line)
        return rows

    for heading in (fact_timeline + procedure_timeline):
        rows = table_rows_after(heading)
        if len(rows) < 3:
            errors.append("《{}》不是有效表格（至少需要表头、分隔行与一行数据）".format(heading.strip("# ").strip()))

    for index, line in enumerate(lines):
        if "不利" not in line:
            continue
        if "有利/不利" in line or "有利／不利" in line:
            continue  # 表头列名，不是数据行
        if not _TABLE_ROW_RE.match(line):
            continue
        if re.match(r"^\s*\|[\s|:\-]+\|\s*$", line):
            continue
        window = " ".join(lines[index:index + 3])
        if "弱点在于" not in window:
            errors.append("第 {} 行的不利证据未紧跟『弱点在于……』".format(index + 1))

    if not re.search(r"证据缺口|补正|调取清单", text):
        errors.append("缺少证据缺口/补正调取清单")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "timeline_headings": [line.strip("# ").strip() for line in timeline_headings],
    }


# ---------------------------------------------------------------------------
# 反向探针
# ---------------------------------------------------------------------------


def _snippet(text: str, position: int, keyword: str, context: int = 60) -> str:
    start = max(0, position - context)
    end = min(len(text), position + len(keyword) + context)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return "{}{}{}".format(prefix, text[start:end].replace("\n", " "), suffix)


def reverse_probe(
    l2: Union[L2Store, Sequence[Dict[str, Any]]],
    keywords: Sequence[str],
    *,
    cited_chunk_ids: Optional[Iterable[str]] = None,
    require_all: bool = False,
    max_hits: int = 100,
    context_chars: int = 60,
) -> Dict[str, Any]:
    """用争议焦点关键词全文回搜 L2，召回前序批次可能漏掉的关联切片。

    * 结果按 ``source_seq``（原卷物理顺序）返回，便于直接补进 L0/L1；
    * ``new_hits`` 只含尚未被引用的切片；
    * ``ranked`` 按命中次数降序，便于优先复核。
    """
    store = l2 if isinstance(l2, L2Store) else L2Store(l2)
    cleaned: List[str] = []
    for keyword in keywords or []:
        keyword = (keyword or "").strip()
        if keyword and keyword not in cleaned:
            cleaned.append(keyword)
    if not cleaned:
        return {"keywords": [], "hits": [], "new_hits": [], "searched_chunks": len(store), "note": "无关键词"}

    cited = set(cited_chunk_ids or [])
    hits: List[Dict[str, Any]] = []
    for chunk in store:
        text = chunk.get("text_masked") or ""
        matched = [keyword for keyword in cleaned if keyword in text]
        if not matched:
            continue
        if require_all and len(matched) < len(cleaned):
            continue
        score = sum(text.count(keyword) for keyword in matched)
        first_pos = min(text.find(keyword) for keyword in matched)
        hits.append(
            {
                "chunk_id": chunk["chunk_id"],
                "logical_vol": chunk["logical_vol"],
                "original_filename": chunk.get("original_filename"),
                "pdf_page_range": chunk.get("pdf_page_range"),
                "inner_page_range": chunk.get("inner_page_range"),
                "source_seq": int(chunk["source_seq"]),
                "evidence_type": chunk.get("evidence_type"),
                "matched_keywords": matched,
                "score": score,
                "cited": chunk["chunk_id"] in cited,
                "snippet": _snippet(text, first_pos, matched[0], context_chars),
            }
        )
        if len(hits) >= max_hits:
            break

    hits.sort(key=lambda item: item["source_seq"])
    ranked = sorted(hits, key=lambda item: (-item["score"], item["source_seq"]))[: min(20, len(hits))]
    new_hits = [item for item in hits if not item["cited"]]
    return {
        "keywords": cleaned,
        "hits": hits,
        "new_hits": new_hits,
        "ranked": ranked,
        "searched_chunks": len(store),
        "hit_count": len(hits),
        "new_hit_count": len(new_hits),
        "note": "new_hits 为尚未被 L0/L1 引用的切片，应逐条复核后补入总分账；不得直接照抄进文书。",
    }


# ---------------------------------------------------------------------------
# 精准回溯
# ---------------------------------------------------------------------------


def surgical_fetch(
    l2: Union[L2Store, Sequence[Dict[str, Any]]],
    *,
    chunk_id: Optional[str] = None,
    logical_vol: Optional[str] = None,
    pdf_page: Optional[int] = None,
    keyword: Optional[str] = None,
    context_chars: int = 240,
    max_results: int = 20,
) -> List[Dict[str, Any]]:
    """精准回溯：取回指定切片/卷页/关键词附近的原文与精确坐标。

    至少提供 ``chunk_id``、``logical_vol``+``pdf_page``、或 ``keyword`` 之一。
    """
    store = l2 if isinstance(l2, L2Store) else L2Store(l2)
    if chunk_id:
        chunk = store.get(chunk_id)
        return [
            {
                "chunk_id": chunk["chunk_id"],
                "logical_vol": chunk["logical_vol"],
                "original_filename": chunk.get("original_filename"),
                "pdf_page_range": chunk.get("pdf_page_range"),
                "inner_page_range": chunk.get("inner_page_range"),
                "source_seq": int(chunk["source_seq"]),
                "text": chunk.get("text_masked") or "",
                "matched_keyword": None,
                "truncated": False,
            }
        ]

    if not (logical_vol or pdf_page is not None or keyword):
        raise LedgerError("surgical_fetch 需要 chunk_id / logical_vol / pdf_page / keyword 至少一项")

    candidates = store.find(logical_vol=logical_vol, pdf_page=pdf_page, keyword=keyword)
    results: List[Dict[str, Any]] = []
    for chunk in candidates:
        text = chunk.get("text_masked") or ""
        if keyword:
            position = text.find(keyword)
            if position < 0:
                continue
            start = max(0, position - context_chars)
            end = min(len(text), position + len(keyword) + context_chars)
            snippet = text[start:end]
            results.append(
                {
                    "chunk_id": chunk["chunk_id"],
                    "logical_vol": chunk["logical_vol"],
                    "original_filename": chunk.get("original_filename"),
                    "pdf_page_range": chunk.get("pdf_page_range"),
                    "inner_page_range": chunk.get("inner_page_range"),
                    "source_seq": int(chunk["source_seq"]),
                    "text": snippet,
                    "matched_keyword": keyword,
                    "truncated": start > 0 or end < len(text),
                }
            )
        else:
            results.append(
                {
                    "chunk_id": chunk["chunk_id"],
                    "logical_vol": chunk["logical_vol"],
                    "original_filename": chunk.get("original_filename"),
                    "pdf_page_range": chunk.get("pdf_page_range"),
                    "inner_page_range": chunk.get("inner_page_range"),
                    "source_seq": int(chunk["source_seq"]),
                    "text": text,
                    "matched_keyword": None,
                    "truncated": False,
                }
            )
        if len(results) >= max_results:
            break
    return results


# ---------------------------------------------------------------------------
# 门面
# ---------------------------------------------------------------------------


class LedgerEngine:
    """总分账门面：构建 L2、路由批次、反向探针与精准回溯。"""

    def __init__(
        self,
        case_dir: Optional[Union[str, Path]] = None,
        *,
        chunk_max_chars: int = CHUNK_MAX_CHARS,
        masker: Optional[Any] = None,
    ):
        self.case_dir = Path(case_dir) if case_dir else None
        self.chunk_max_chars = int(chunk_max_chars)
        self.masker = masker
        self.store: Optional[L2Store] = None

    # -- 路径 -------------------------------------------------------------
    def default_l2_path(self) -> Path:
        base = self.case_dir or Path.cwd()
        return base / "01_ledger_db" / "l2_chunks.jsonl"

    def default_l1_dir(self) -> Path:
        base = self.case_dir or Path.cwd()
        return base / "01_ledger_db" / "l1_evidence_ledgers"

    # -- 构建 -------------------------------------------------------------
    def build(
        self,
        pages: Sequence[Dict[str, Any]],
        *,
        out_path: Optional[Union[str, Path]] = None,
        case_id: Optional[str] = None,
    ) -> L2Store:
        prepared: List[Dict[str, Any]] = []
        for page in pages:
            item = dict(page)
            if self.masker is not None and item.get("text"):
                item["text"] = self.masker.mask_text(item["text"])
            prepared.append(item)
        chunks = build_l2_chunks(prepared, max_chars=self.chunk_max_chars, case_id=case_id)
        store = L2Store(chunks)
        target = Path(out_path) if out_path else self.default_l2_path()
        write_l2(target, store.chunks)
        self.store = store
        return store

    def load(self, path: Optional[Union[str, Path]] = None) -> L2Store:
        target = Path(path) if path else self.default_l2_path()
        self.store = L2Store.from_file(target)
        return self.store

    # -- 路由 -------------------------------------------------------------
    def route(self, total_chars: Optional[int] = None, total_pages: Optional[int] = None) -> Dict[str, Any]:
        if total_chars is None or total_pages is None:
            if self.store is None:
                raise LedgerError("未加载 L2，无法估算体量")
            stats = self.store.stats()
            total_chars = stats["chars"] if total_chars is None else total_chars
            if total_pages is None:
                pages: set = set()
                for chunk in self.store:
                    match = re.match(r"(\d+)(?:-(\d+))?$", chunk["pdf_page_range"] or "")
                    if not match:
                        continue
                    start = int(match.group(1))
                    end = int(match.group(2)) if match.group(2) else start
                    for page in range(start, end + 1):
                        pages.add((chunk["logical_vol"], page))
                total_pages = len(pages)
        return route_by_size(total_chars, total_pages)

    def plan_batches(self, max_chars: Optional[int] = None) -> List[Dict[str, Any]]:
        """把 L2 切片按字符预算分成连续批次（跨批次不重排）。"""
        if self.store is None:
            raise LedgerError("未加载 L2")
        budget = int(max_chars or self.chunk_max_chars)
        batches: List[Dict[str, Any]] = []
        current: List[str] = []
        current_chars = 0
        for chunk in self.store:
            size = int(chunk.get("char_count") or len(chunk.get("text_masked") or ""))
            if current and current_chars + size > budget:
                batches.append({"batch_index": len(batches) + 1, "chunk_ids": current, "chars": current_chars})
                current, current_chars = [], 0
            current.append(chunk["chunk_id"])
            current_chars += size
        if current:
            batches.append({"batch_index": len(batches) + 1, "chunk_ids": current, "chars": current_chars})
        return batches

    # -- 查询 -------------------------------------------------------------
    def probe(self, keywords: Sequence[str], **kwargs: Any) -> Dict[str, Any]:
        if self.store is None:
            raise LedgerError("未加载 L2")
        return reverse_probe(self.store, keywords, **kwargs)

    def fetch(self, **kwargs: Any) -> List[Dict[str, Any]]:
        if self.store is None:
            raise LedgerError("未加载 L2")
        return surgical_fetch(self.store, **kwargs)

    # -- 校验 -------------------------------------------------------------
    def validate(self) -> Dict[str, Any]:
        if self.store is None:
            raise LedgerError("未加载 L2")
        return self.store.validate()
