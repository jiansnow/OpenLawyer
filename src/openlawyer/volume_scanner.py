# -*- coding: utf-8 -*-
"""模块 1 · 案卷预检（``volume_scanner.py``）

职责
----
1. **加密检测**：不依赖任何第三方库，通过 PDF 结构特征与 OOXML/CFB 容器头
   判断文件是否被加密、是否需要密码；
2. **拆分卷智能归组**：同一逻辑卷因体积被拆成多个 PDF/文档时，依据
   ①文件名分卷模式 ②卷内页码区间连续性 ③分册标记 ④自然顺序 四类信号归组，
   统一命名为 ``卷1（上）/（中）/（下）``（≥4 份用 ``卷1（一）…``），
   并在 ``volume_map.json`` 中把 ``logical_vol`` 与**具体原始文件名**逐一绑定；
3. **卷内文件目录提取**：解析《卷内文件目录》的序号、材料名称、起止卷内页，
   形成 ``toc_baseline.json`` 基准；
4. **1:1 三方防漏对账**：``reconcile_with_toc()`` 核对
   *目录条目数 == L1 分账录入数 == Excel 明细行数*，并把目录、笔录表头、
   起诉/决定文书中出现的人名（合并同人异写/绰号）与《人员一表通》逐一比对，
   精准返回漏人、漏份、缺页断号与重复项。

设计约束
--------
* 仅使用 Python 3 标准库；
* 不读取、不写入任何案件正文到本模块之外；``volume_map.json`` 只记录
  文件名、页数、哈希摘要等元数据，**绝不记录 PDF 密码**；
* 所有"猜测"都带 ``signals`` 与 ``confidence`` 字段，便于 CLI 在开工 8 问中
  请用户确认。
"""

from __future__ import annotations

import datetime as _dt
import difflib
import hashlib
import json
import os
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

__all__ = [
    "VolumeScanError",
    "EncryptedFileError",
    "VolumeScanner",
    "scan_volumes",
    "probe_file",
    "detect_file_encryption",
    "pdf_page_count",
    "parse_volume_filename",
    "group_volumes",
    "parse_toc_text",
    "build_toc_baseline",
    "reconcile_with_toc",
    "normalize_volume_name",
    "vol_sort_key",
    "extract_person_names",
    "PASSWORD_ENV_HINT",
]

PASSWORD_ENV_HINT = (
    "加密文件需要密码：请勿把密码写入 volume_map.json / 日志 / 任何大模型上下文，"
    "由 CLI 通过隐藏输入或环境变量注入，本模块只记录 encrypted=true 与密码是否已提供。"
)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

_CN_DIGITS = "零一二三四五六七八九"
_CN_UNIT_CHARS = {"十": 10, "百": 100, "千": 1000, "万": 10000}
_CN_NUM_CHARS = set("零〇一二三四五六七八九十百千万两壹贰叁肆伍陆柒捌玖拾佰仟")

_PDF_MAGIC = b"%PDF-"
_CFB_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # OLE2 复合文档（加密 OOXML）
_ZIP_MAGIC = b"PK\x03\x04"

_OFFICE_SUFFIXES = {".docx", ".xlsx", ".pptx", ".docm", ".xlsm", ".pptm"}
_LEGACY_OFFICE_SUFFIXES = {".doc", ".xls", ".ppt"}
_PDF_SUFFIXES = {".pdf"}
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif", ".webp"}
_TEXT_SUFFIXES = {".txt", ".md", ".csv", ".json", ".log"}

_READ_LIMIT = 128 * 1024 * 1024  # 超过则只扫头尾，避免内存爆掉

_TOC_HEADER_HINTS = (
    "序号",
    "材料名称",
    "文件名称",
    "页码",
    "卷内页",
    "目录",
    "页次",
    "备注",
)

# 文件名中的分卷数字：第一卷 / 卷1 / 卷之三 / Vol.2
_VOLUME_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r"第\s*([0-9]{1,3}|[零〇一二三四五六七八九十百两]{1,6})\s*[卷册]"),
    re.compile(r"卷\s*(?:之\s*)?([0-9]{1,3}|[零〇一二三四五六七八九十百两]{1,6})"),
    re.compile(r"(?:^|[_\-—\s])(?:vol(?:ume)?\.?|v)\s*([0-9]{1,3})(?=$|[_\-\s.（(])", re.I),
)

_PAGE_RANGE_RE = re.compile(r"(?<!\d)(\d{2,4})\s*[-—~－至]\s*(\d{2,4})(?!\d)")
_PART_LABEL_RE = re.compile(
    r"(?:[（(]\s*(上|中|下|[一二三四五六七八九十])\s*[）)])"
    r"|(?:^|[_\-—\s])(上|中|下)\s*册"
    r"|第\s*([一二三四五六七八九十])\s*部分"
    r"|(?:^|[_\-—\s])(?:part|pt|p)\.?\s*(\d{1,2})(?![0-9])",
    re.I,
)
_TRAILING_NUM_RE = re.compile(r"[_\-—\s](\d{1,2})\s*$")
_DATE_SUFFIX_RE = re.compile(r"[（(]\s*(\d{4}[-年]\d{1,2}[-月]\d{1,2})\s*[）)]\s*$")

_PART_ORDER = {
    "上": 0,
    "中": 1,
    "下": 2,
    "一": 0,
    "二": 1,
    "三": 2,
    "四": 3,
    "五": 4,
    "六": 5,
    "七": 6,
    "八": 7,
    "九": 8,
    "十": 9,
}
_PART_LABELS_2 = ("上", "下")
_PART_LABELS_3 = ("上", "中", "下")
_PART_LABELS_MANY = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十")


class VolumeScanError(RuntimeError):
    """案卷预检过程中的可预期错误。"""


class EncryptedFileError(VolumeScanError):
    """文件已加密且需要密码。"""


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _cn_to_int(text: str) -> int:
    """把中文数字（含阿拉伯混写）转为整数，支持 1–99999。"""
    text = unicodedata.normalize("NFKC", text or "").strip()
    if not text:
        raise ValueError("空的中文数字")
    if text.isdigit():
        return int(text)
    text = text.replace("〇", "零").replace("两", "二").replace("壹", "一")
    text = text.replace("贰", "二").replace("叁", "三").replace("肆", "四")
    text = text.replace("伍", "五").replace("陆", "六").replace("柒", "七")
    text = text.replace("捌", "八").replace("玖", "九").replace("拾", "十")
    total = 0
    section = 0
    number = 0
    for ch in text:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS.index(ch)
        elif ch in ("十", "百", "千"):
            unit = _CN_UNIT_CHARS[ch]
            if number == 0:
                number = 1
            section += number * unit
            number = 0
        elif ch == "万":
            section += number
            total += section * 10000
            section = 0
            number = 0
        else:
            raise ValueError("无法识别的中文数字字符: {!r}（原串 {!r}）".format(ch, text))
    return total + section + number


def _natural_key(name: str) -> Tuple[Any, ...]:
    """自然排序键：``卷2`` 排在 ``卷10`` 前面。"""
    parts = re.split(r"(\d+)", name)
    key: List[Any] = []
    for part in parts:
        if part.isdigit():
            key.append((1, int(part)))
        else:
            key.append((0, part))
    return tuple(key)


def _safe_stem(filename: str) -> str:
    return Path(filename).stem


def _stem_without_date(stem: str) -> Tuple[str, Optional[str]]:
    match = _DATE_SUFFIX_RE.search(stem)
    if not match:
        return stem.strip(), None
    raw = match.group(1).replace("年", "-").replace("月", "-")
    base = stem[: match.start()].strip()
    return base, raw


def _file_head_tail(path: Path, head: int = 512 * 1024, tail: int = 512 * 1024) -> Tuple[bytes, bytes]:
    size = path.stat().st_size
    with path.open("rb") as handle:
        head_bytes = handle.read(min(head, size))
        if size > tail:
            handle.seek(max(0, size - tail))
            tail_bytes = handle.read(tail)
        else:
            tail_bytes = head_bytes
    return head_bytes, tail_bytes


def full_sha256(path: Path) -> str:
    """Read the entire source, including interior pages of same-size replacements."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def normalize_volume_name(name: str) -> str:
    """把各种卷册写法归一为 ``卷N`` / ``卷N（上）`` 形式。

    仅用于**已有逻辑卷名**的标准化（例如 ``第一卷`` → ``卷1``，
    ``卷1上`` → ``卷1（上）``）；不负责拆分归组。
    """
    if not name:
        raise ValueError("空的卷册名")
    text = unicodedata.normalize("NFKC", name).strip()
    text = text.replace("（", "(").replace("）", ")")
    base: Optional[str] = None
    for pattern in _VOLUME_PATTERNS:
        match = pattern.search(text)
        if match:
            raw = match.group(1)
            try:
                number = int(raw) if raw.isdigit() else _cn_to_int(raw)
            except ValueError:
                continue
            if 1 <= number <= 999:
                base = "卷{}".format(number)
                break
    if base is None:
        raise ValueError("无法从 {!r} 解析卷号".format(name))

    suffix = ""
    for label in ("上", "中", "下"):
        if re.search(r"(?:[(（]\s*{}\s*[)）])|(?:^{}$)|(?:[_\-\s]{}册?$)".format(label, label, label), text):
            suffix = label
            break
    if not suffix:
        match = re.search(r"[(（]\s*([一二三四五六七八九十])\s*[)）]", text)
        if match:
            suffix = match.group(1)
    return "{}{}".format(base, "（{}）".format(suffix) if suffix else "")


def vol_sort_key(volume: str) -> Tuple[int, int, str]:
    """卷册排序键：先卷号，再分册序（上/中/下/一/二/三…），最后原串。

    同时被 ``ledger_engine`` 用于保证 L0 / Excel 的**原卷物理顺序**。
    """
    text = unicodedata.normalize("NFKC", volume or "").strip()
    number = 0
    match = re.search(r"卷\s*([0-9]{1,3}|[零〇一二三四五六七八九十百两]{1,6})", text)
    if match:
        raw = match.group(1)
        try:
            number = int(raw) if raw.isdigit() else _cn_to_int(raw)
        except ValueError:
            number = 0
    else:
        digits = re.findall(r"\d+", text)
        if digits:
            number = int(digits[0])
    suffix_order = -1
    match = re.search(r"[(（]\s*([上中下一二三四五六七八九十])\s*[)）]", text)
    if match:
        suffix_order = _PART_ORDER.get(match.group(1), 99)
    return (number, suffix_order, text)


# ---------------------------------------------------------------------------
# 加密检测与页数探测
# ---------------------------------------------------------------------------


def detect_file_encryption(path: os.PathLike) -> Dict[str, Any]:
    """检测单个文件是否加密。

    返回字段::

        {
          "path": str, "format": "pdf|ooxml|zip|ole|image|text|unknown",
          "encrypted": bool, "requires_password": bool,
          "method": "pdf_encrypt|ooxml_cfb|zip_crypto|none|unknown",
          "confidence": "high|medium|low", "note": str
        }
    """
    file_path = Path(path)
    if not file_path.exists():
        raise VolumeScanError("文件不存在: {}".format(file_path))
    if not file_path.is_file():
        raise VolumeScanError("不是普通文件: {}".format(file_path))

    suffix = file_path.suffix.lower()
    head, tail = _file_head_tail(file_path)
    result: Dict[str, Any] = {
        "path": str(file_path),
        "format": "unknown",
        "encrypted": False,
        "requires_password": False,
        "method": "none",
        "confidence": "low",
        "note": "",
    }

    # PDF
    if suffix in _PDF_SUFFIXES or _PDF_MAGIC in head[:1024]:
        result["format"] = "pdf"
        if _PDF_MAGIC not in head[:1024] and _PDF_MAGIC not in tail:
            result.update(
                format="pdf",
                encrypted=True,
                requires_password=True,
                method="pdf_encrypt",
                confidence="low",
                note="找不到 %PDF- 文件头，疑似损坏或被外层容器包裹。",
            )
            return result
        has_encrypt = b"/Encrypt" in tail or b"/Encrypt" in head
        standard_filter = b"/Standard" in tail or b"/Standard" in head
        if has_encrypt:
            result.update(
                encrypted=True,
                requires_password=True,
                method="pdf_encrypt",
                confidence="high" if standard_filter else "medium",
                note="PDF 尾部存在 /Encrypt 字典，需密码或证书才能打开；请由 CLI 隐藏输入密码，本扫描器不保存密码。",
            )
        else:
            result.update(confidence="high", note="未发现 /Encrypt 字典。")
        return result

    # 旧版二进制 Office（.doc/.xls/.ppt）：OLE2 容器，无法区分是否加密，按未加密处理并要求转换
    if suffix in _LEGACY_OFFICE_SUFFIXES:
        if head.startswith(_CFB_MAGIC):
            result.update(
                format="ole_legacy",
                encrypted=False,
                confidence="medium",
                note="旧版 OLE2 二进制文档；本扫描器不做解密探测，建议先转换为 PDF/docx 再扫描页数。",
            )
        else:
            result.update(format="unknown", confidence="low", note="扩展名为旧版 Office，但文件头不是 OLE2。")
        return result

    # 加密 OOXML（Word/Excel/PPT）会退化为 OLE2 复合文档
    if suffix in _OFFICE_SUFFIXES:
        if head.startswith(_CFB_MAGIC):
            result.update(
                format="ooxml_encrypted",
                encrypted=True,
                requires_password=True,
                method="ooxml_cfb",
                confidence="high",
                note="Office 文档已加密（OLE2 复合文档容器），需密码解密后再扫描。",
            )
            return result
        if head.startswith(_ZIP_MAGIC):
            try:
                with zipfile.ZipFile(file_path) as archive:
                    names = archive.namelist()
                if any(name.startswith("word/") or name.startswith("xl/") or name.startswith("ppt/") for name in names):
                    result.update(format="ooxml", confidence="high", note="标准 OOXML 包，未加密。")
                else:
                    result.update(format="zip", confidence="medium", note="ZIP 容器但不是典型 OOXML 结构。")
            except RuntimeError as exc:
                result.update(
                    format="zip",
                    encrypted=True,
                    requires_password=True,
                    method="zip_crypto",
                    confidence="medium",
                    note="ZIP 读取失败（可能加密）: {}".format(exc),
                )
            except zipfile.BadZipFile:
                result.update(format="unknown", confidence="low", note="文件头像 ZIP 但无法解析，疑似损坏。")
            return result
        result.update(format="unknown", confidence="low", note="扩展名是 Office，但文件头既非 ZIP 也非 OLE2。")
        return result

    if head.startswith(_ZIP_MAGIC):
        try:
            with zipfile.ZipFile(file_path) as archive:
                archive.namelist()
            result.update(format="zip", confidence="high", note="普通 ZIP，未加密。")
        except RuntimeError as exc:
            result.update(
                format="zip",
                encrypted=True,
                requires_password=True,
                method="zip_crypto",
                confidence="medium",
                note="ZIP 读取失败（可能加密）: {}".format(exc),
            )
        except zipfile.BadZipFile:
            result.update(format="zip", confidence="low", note="ZIP 结构损坏。")
        return result

    if suffix in _IMAGE_SUFFIXES:
        result.update(format="image", confidence="high", note="图片文件，无容器级加密。")
        return result

    if suffix in _TEXT_SUFFIXES:
        result.update(format="text", confidence="high", note="纯文本，无容器级加密。")
        return result

    result.update(note="未识别的文件类型，按未加密处理，需人工确认。")
    return result


def pdf_page_count(path: os.PathLike) -> Optional[int]:
    """用 PDF 结构特征估算页数；加密或对象流压缩导致无法判定时返回 ``None``。

    优先统计 ``/Type /Page`` 对象数，其次取页树 ``/Count`` 的最大值。
    """
    file_path = Path(path)
    info = detect_file_encryption(file_path)
    if info["encrypted"]:
        return None
    size = file_path.stat().st_size
    with file_path.open("rb") as handle:
        data = handle.read(min(size, _READ_LIMIT))
        if size > _READ_LIMIT:
            handle.seek(max(0, size - 4 * 1024 * 1024))
            data += handle.read(4 * 1024 * 1024)

    page_objects = len(re.findall(rb"/Type\s*/Page(?![s])", data))
    counts = [int(value) for value in re.findall(rb"/Count\s+(\d{1,6})", data)]
    counts = [value for value in counts if 0 < value <= 100000]
    candidates = [value for value in (page_objects, max(counts) if counts else 0) if value > 0]
    if not candidates:
        return None
    return max(candidates)


def probe_file(
    path: os.PathLike,
    *,
    front_offset: int = 0,
    compute_hash: bool = True,
) -> Dict[str, Any]:
    """采集单个案卷文件的预检元数据（不含任何正文）。"""
    file_path = Path(path)
    info = detect_file_encryption(file_path)
    stat = file_path.stat()
    pages: Optional[int] = None
    if info["format"] == "pdf" and not info["encrypted"]:
        pages = pdf_page_count(file_path)
    elif info["format"] in ("ooxml", "text"):
        pages = None  # 非 PDF 没有稳定页概念，由后续转换步骤补齐

    parsed = parse_volume_filename(file_path.name)
    record: Dict[str, Any] = {
        "original_filename": file_path.name,
        "path": str(file_path.resolve()),
        "suffix": file_path.suffix.lower(),
        "size_bytes": stat.st_size,
        "modified_at": _dt.datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds"),
        "file_format": info["format"],
        "encrypted": info["encrypted"],
        "requires_password": info["requires_password"],
        "encryption_method": info["method"],
        "encryption_note": info["note"],
        "pdf_pages": pages,
        "front_offset": int(front_offset),
        "inner_pages": (pages - int(front_offset)) if (pages is not None and pages >= front_offset) else None,
        "volume_hint": parsed["volume_no"],
        "volume_hint_source": parsed["volume_source"],
        "part_hint": parsed["part_label"],
        "part_number_hint": parsed["part_number"],
        "page_range_hint": parsed["page_range"],
        "stem_key": parsed["stem_key"],
        "confidence": parsed["confidence"],
        "sha256": full_sha256(file_path) if compute_hash else None,
    }
    return record


# ---------------------------------------------------------------------------
# 文件名解析与拆分卷归组
# ---------------------------------------------------------------------------


def parse_volume_filename(filename: str) -> Dict[str, Any]:
    """解析文件名中的卷号、分册标记与页码区间。

    返回::

        {"volume_no": 1|None, "volume_source": "第N卷|卷N|vol|None",
         "part_label": "上|中|下|一…|None", "part_number": int|None,
         "page_range": [start, end]|None, "stem_key": str, "confidence": "high|medium|low"}
    """
    stem = _safe_stem(filename)
    normalized = unicodedata.normalize("NFKC", stem)

    volume_no: Optional[int] = None
    volume_source = "None"
    for index, pattern in enumerate(_VOLUME_PATTERNS):
        match = pattern.search(normalized)
        if not match:
            continue
        raw = match.group(1)
        try:
            candidate = int(raw) if raw.isdigit() else _cn_to_int(raw)
        except ValueError:
            continue
        if 1 <= candidate <= 999:
            volume_no = candidate
            volume_source = ("第N卷", "卷N", "vol")[index]
            break

    part_label: Optional[str] = None
    part_number: Optional[int] = None
    match = _PART_LABEL_RE.search(normalized)
    if match:
        if match.group(1):
            part_label = match.group(1)
        elif match.group(2):
            part_label = match.group(2)
        elif match.group(3):
            part_label = match.group(3)
        elif match.group(4):
            part_number = int(match.group(4))
            if part_number > 0:
                part_label = _PART_LABELS_MANY[part_number - 1] if part_number <= 10 else None
    if part_label is None and part_number is None:
        tail = _TRAILING_NUM_RE.search(normalized)
        if tail and volume_no is not None:
            candidate = int(tail.group(1))
            if 2 <= candidate <= 20:
                part_number = candidate
                part_label = _PART_LABELS_MANY[candidate - 1] if candidate <= 10 else None

    page_range: Optional[List[int]] = None
    match = _PAGE_RANGE_RE.search(normalized)
    if match:
        start, end = int(match.group(1)), int(match.group(2))
        if start <= end:
            page_range = [start, end]
        else:
            page_range = [end, start]

    stem_key = normalized
    stem_key = re.sub(r"第\s*[0-9零〇一二三四五六七八九十百两]{1,6}\s*[卷册]", "", stem_key)
    stem_key = re.sub(r"卷\s*之?\s*[0-9零〇一二三四五六七八九十百两]{1,6}", "", stem_key)
    stem_key = re.sub(r"(?:vol(?:ume)?\.?|v)\s*\d{1,3}", "", stem_key, flags=re.I)
    stem_key = _PART_LABEL_RE.sub("", stem_key)
    stem_key = _PAGE_RANGE_RE.sub("", stem_key)
    stem_key = re.sub(r"[\s_\-—（）()【】\[\]]+", "", stem_key)

    confidence = "low"
    if volume_no is not None and (part_label or part_number or page_range):
        confidence = "high"
    elif volume_no is not None:
        confidence = "medium"
    elif part_label or page_range:
        confidence = "medium"

    return {
        "volume_no": volume_no,
        "volume_source": volume_source,
        "part_label": part_label,
        "part_number": part_number,
        "page_range": page_range,
        "stem_key": stem_key,
        "confidence": confidence,
    }


def _part_sort_key(item: Dict[str, Any]) -> Tuple[Any, ...]:
    page_range = item.get("page_range_hint")
    if page_range:
        return (0, page_range[0], _natural_key(item["original_filename"]))
    part_label = item.get("part_hint")
    if part_label in _PART_ORDER:
        return (1, _PART_ORDER[part_label], _natural_key(item["original_filename"]))
    part_number = item.get("part_number_hint")
    if part_number:
        return (2, part_number, _natural_key(item["original_filename"]))
    return (3, 0, _natural_key(item["original_filename"]))


def _part_labels_for_count(count: int) -> Tuple[str, ...]:
    if count == 1:
        return ("",)
    if count == 2:
        return _PART_LABELS_2
    if count == 3:
        return _PART_LABELS_3
    if count <= len(_PART_LABELS_MANY):
        return _PART_LABELS_MANY[:count]
    return tuple(_PART_LABELS_MANY) + tuple("第{}份".format(i) for i in range(len(_PART_LABELS_MANY) + 1, count + 1))


def group_volumes(
    files: Sequence[Dict[str, Any]],
    *,
    min_split_group: int = 2,
) -> Dict[str, Any]:
    """把预检文件归组为逻辑卷册。

    ``files`` 为 :func:`probe_file` 的输出列表。返回::

        {"volumes": [ {logical_vol, original_filename, group_id, ...} ],
         "groups": [...], "unresolved": [...], "signals": {...}}

    归组信号按优先级：
    1. 文件名中的卷号（``第一卷`` / ``卷1`` / ``Vol.2``）；
    2. 无卷号时，用去掉分册标记/页码区间后的词干作为同组键；
    3. 组内按页码区间起点 → 分册标记 → 自然文件名排序；
    4. 分册数量决定后缀：2→上下，3→上中下，≥4→一二三四。
    """
    if not files:
        return {"volumes": [], "groups": [], "unresolved": [], "warnings": ["输入文件为空"]}

    groups: Dict[str, List[Dict[str, Any]]] = {}
    group_meta: Dict[str, Dict[str, Any]] = {}

    for item in files:
        parsed_volume = item.get("volume_hint")
        if parsed_volume is not None:
            key = "vol:{}".format(parsed_volume)
            meta = {"group_id": "卷{}".format(parsed_volume), "volume_no": parsed_volume, "inferred": False,
                    "key_kind": "filename_volume"}
        else:
            stem_key = item.get("stem_key") or _safe_stem(item["original_filename"])
            key = "stem:{}".format(stem_key)
            meta = {"group_id": None, "volume_no": None, "inferred": True, "key_kind": "stem_prefix"}
        groups.setdefault(key, []).append(item)
        group_meta.setdefault(key, meta)

    # 纯词干归组只有在同键文件 ≥2 且没有卷号时才成立；否则每个文件独立成组
    final_groups: List[Tuple[str, List[Dict[str, Any]], Dict[str, Any]]] = []
    for key, items in groups.items():
        meta = group_meta[key]
        if len(items) < min_split_group and meta["key_kind"] == "stem_prefix":
            for item in items:
                single_key = "single:{}".format(item["original_filename"])
                final_groups.append(
                    (single_key, [item], {"group_id": None, "volume_no": None, "inferred": True,
                                          "key_kind": "single_file"})
                )
        else:
            final_groups.append((key, items, meta))

    # 给无卷号的组补卷号：按首个文件名的自然顺序，接在已有最大卷号之后
    numbered = [meta["volume_no"] for _, _, meta in final_groups if meta.get("volume_no")]
    next_number = (max(numbered) + 1) if numbered else 1
    unnumbered = [entry for entry in final_groups if not entry[2].get("volume_no")]
    unnumbered.sort(key=lambda entry: _natural_key(entry[1][0]["original_filename"]))
    for _, _, meta in unnumbered:
        meta["volume_no"] = next_number
        meta["group_id"] = "卷{}".format(next_number)
        meta["inferred"] = True
        next_number += 1

    volumes: List[Dict[str, Any]] = []
    group_reports: List[Dict[str, Any]] = []
    unresolved: List[Dict[str, Any]] = []

    final_groups.sort(key=lambda entry: int(entry[2]["volume_no"]))
    for key, items, meta in final_groups:
        items_sorted = sorted(items, key=_part_sort_key)
        labels = _part_labels_for_count(len(items_sorted))
        signals = set()
        if meta["key_kind"] == "filename_volume":
            signals.add("filename_volume_no")
        elif meta["key_kind"] == "stem_prefix":
            signals.add("shared_stem_prefix")
        else:
            signals.add("single_file")
        if len(items_sorted) > 1:
            signals.add("split_volume")
            if all(item.get("page_range_hint") for item in items_sorted):
                signals.add("filename_page_range")
                ranges = [item["page_range_hint"] for item in items_sorted]
                continuous = all(
                    ranges[index][1] + 1 == ranges[index + 1][0] or ranges[index][1] == ranges[index + 1][0]
                    for index in range(len(ranges) - 1)
                )
                if continuous:
                    signals.add("page_continuity")
            if any(item.get("part_hint") for item in items_sorted):
                signals.add("part_marker")

        for index, item in enumerate(items_sorted):
            label = labels[index] if index < len(labels) else "第{}份".format(index + 1)
            logical_vol = "卷{}{}".format(
                meta["volume_no"], "（{}）".format(label) if label else ""
            )
            item["logical_vol"] = logical_vol
            item["part_index"] = index
            item["part_label"] = label
            item["group_id"] = meta["group_id"]
            item["volume_no"] = meta["volume_no"]
            item["volume_no_inferred"] = bool(meta.get("inferred"))
            item["signals"] = sorted(signals)
            volumes.append(item)

            if item.get("encrypted") and not item.get("password_provided"):
                unresolved.append(
                    {
                        "logical_vol": logical_vol,
                        "original_filename": item["original_filename"],
                        "issue": "encrypted_pdf_or_office",
                        "action": PASSWORD_ENV_HINT,
                    }
                )
            if item.get("pdf_pages") is None and item.get("file_format") == "pdf":
                unresolved.append(
                    {
                        "logical_vol": logical_vol,
                        "original_filename": item["original_filename"],
                        "issue": "page_count_unknown",
                        "action": "PDF 可能加密或页树被对象流压缩；请解密后重扫，或人工填写页数。",
                    }
                )

        group_reports.append(
            {
                "group_id": meta["group_id"],
                "volume_no": meta["volume_no"],
                "logical_vols": ["卷{}{}".format(meta["volume_no"], "（{}）".format(labels[i]) if labels[i] else "")
                                 for i in range(len(items_sorted))],
                "part_count": len(items_sorted),
                "original_filenames": [item["original_filename"] for item in items_sorted],
                "signals": sorted(signals),
                "inferred_volume_no": bool(meta.get("inferred")),
                "confidence": "high" if "page_continuity" in signals or "part_marker" in signals
                else ("medium" if len(items_sorted) > 1 else "high"),
            }
        )

    volumes.sort(key=lambda item: (vol_sort_key(item["logical_vol"]), item["part_index"]))
    return {"volumes": volumes, "groups": group_reports, "unresolved": unresolved, "warnings": []}


# ---------------------------------------------------------------------------
# 卷内文件目录解析
# ---------------------------------------------------------------------------

_TOC_ENTRY_RE = re.compile(
    r"^(?:(\d{1,3})\s*[\.、,，)）]?\s+)?"
    r"(.{2,80}?)"
    r"\s+"
    r"(\d{1,4})(?:\s*[-—~－至]\s*(\d{1,4}))?"
    r"$"
)
_TOC_ENTRY_LOOSE_RE = re.compile(
    r"^(?:(\d{1,3})\s*[\.、,，)）]?\s*)?"
    r"(.{2,80}?[\u4e00-\u9fa5）)])"
    r"(\d{1,4})(?:\s*[-—~－至]\s*(\d{1,4}))?$"
)

_PERSON_TAG_RE = re.compile(r"[（(]\s*([\u4e00-\u9fa5]{2,4})\s*[)）]")
_PERSON_HEADER_RE = re.compile(
    r"(?:姓名|当事人|被询问人|被讯问人|讯问对象|询问对象|被告人|犯罪嫌疑人|证人|辨认人|举报人|被害人)"
    r"\s*[：:]\s*([\u4e00-\u9fa5]{2,4})"
)
_PERSON_OF_RE = re.compile(r"(?:关于|对)\s*([\u4e00-\u9fa5]{2,4})\s*(?:的|涉嫌|被)")
_PERSON_STOPWORDS = {
    "原件", "复印件", "副本", "照片", "附件", "说明", "证明", "情况", "材料", "笔录",
    "证据", "目录", "封面", "户籍", "身份", "信息", "记录", "清单", "报告", "意见",
    "决定", "通知", "回执", "收据", "发票", "合同", "协议", "鉴定", "辨认", "讯问",
    "询问", "提取", "扣押", "调取", "送达", "立案", "破案", "抓获", "到案",
    "公章", "签名", "捺印", "手印", "骑缝章", "手写", "打印", "扫描", "复制",
}


def _normalize_toc_line(line: str) -> str:
    text = unicodedata.normalize("NFKC", line)
    text = text.replace("\u3000", " ")
    text = re.sub(r"[.·…]{2,}", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_toc_text(
    text: str,
    *,
    logical_vol: str = "",
    persons_table: Optional[Sequence[Any]] = None,
) -> List[Dict[str, Any]]:
    """解析《卷内文件目录》文本为条目列表。

    返回条目字段：``seq``、``name``、``inner_page_start``、``inner_page_end``、
    ``persons``、``raw_line``、``logical_vol``。

    解析策略：先按"序号 + 名称 + 页码"严格模式匹配；对 OCR 质量较差、
    名称与页码之间没有空格的目录行，退回宽松模式；表头行与说明行一律跳过。
    """
    alias_index, _canonical, _meta = _build_person_index(persons_table)
    entries: List[Dict[str, Any]] = []
    seen: set = set()
    for raw_line in (text or "").splitlines():
        line = _normalize_toc_line(raw_line)
        if not line or len(line) < 3:
            continue
        if any(hint in line for hint in _TOC_HEADER_HINTS) and not re.search(r"\d\s*$", line):
            continue
        if re.match(r"^[-—=]{3,}$", line):
            continue
        match = _TOC_ENTRY_RE.match(line)
        if not match:
            match = _TOC_ENTRY_LOOSE_RE.match(line)
        if not match:
            continue
        seq_raw, name_raw, start_raw, end_raw = match.groups()
        name = re.sub(r"[\s\.·…]+$", "", name_raw).strip(" .·…-—_")
        if len(name) < 2 or re.fullmatch(r"[\d\s\-—._]+", name):
            continue
        start = int(start_raw)
        end = int(end_raw) if end_raw else start
        if end < start:
            start, end = end, start
        if start > 50000 or end > 50000:
            continue
        dedupe_key = (name, start, end)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        persons = extract_person_names(name, persons_table=persons_table, alias_index=alias_index)
        entries.append(
            {
                "seq": int(seq_raw) if seq_raw else None,
                "name": name,
                "inner_page_start": start,
                "inner_page_end": end,
                "persons": persons,
                "logical_vol": logical_vol,
                "raw_line": line,
            }
        )
    for index, entry in enumerate(entries, start=1):
        if entry["seq"] is None:
            entry["seq"] = index
    return entries


def _build_person_index(
    persons_table: Optional[Sequence[Any]],
) -> Tuple[Dict[str, str], List[str], Dict[str, Dict[str, Any]]]:
    """把《人员一表通》规范化为 (别名→正名, 正名列表, 正名→元数据)。"""
    alias_index: Dict[str, str] = {}
    canonical: List[str] = []
    meta: Dict[str, Dict[str, Any]] = {}

    def add(name: str, aliases: Iterable[str], extra: Optional[Dict[str, Any]] = None) -> None:
        name = (name or "").strip()
        if not name:
            return
        canonical.append(name)
        alias_index[name] = name
        record = {"name": name, "aliases": []}
        if extra:
            record.update(extra)
        for alias in aliases:
            alias = (alias or "").strip()
            if alias:
                alias_index[alias] = name
                record["aliases"].append(alias)
        meta[name] = record

    if not persons_table:
        return alias_index, canonical, meta

    if isinstance(persons_table, dict):
        for name, value in persons_table.items():
            if isinstance(value, dict):
                add(name, value.get("aliases") or [], {k: v for k, v in value.items() if k != "aliases"})
            elif isinstance(value, (list, tuple, set)):
                add(name, list(value))
            else:
                add(name, [])
        return alias_index, canonical, meta

    for item in persons_table:
        if isinstance(item, str):
            add(item, [])
        elif isinstance(item, dict):
            name = item.get("name") or item.get("姓名") or item.get("canonical") or ""
            aliases = item.get("aliases") or item.get("alias") or item.get("异写") or item.get("绰号") or []
            if isinstance(aliases, str):
                aliases = [aliases]
            add(str(name), [str(alias) for alias in aliases], {k: v for k, v in item.items() if k not in ("name", "aliases")})
    return alias_index, canonical, meta


def extract_person_names(
    text: str,
    *,
    persons_table: Optional[Sequence[Any]] = None,
    alias_index: Optional[Dict[str, str]] = None,
) -> List[str]:
    """从目录条目/笔录表头文本中提取人名，并归并同人异写与绰号。

    * 若提供《人员一表通》，则以表为准做最长匹配；
    * 否则仅从"姓名：X""（X）""关于X的"等强特征位置提取，避免把材料名当人名。
    """
    if not text:
        return []
    if alias_index is None:
        alias_index, _canonical, _meta = _build_person_index(persons_table)

    found: List[str] = []
    seen: set = set()

    if alias_index:
        for alias in sorted(alias_index.keys(), key=len, reverse=True):
            if len(alias) < 2:
                continue
            if alias in text:
                canonical = alias_index[alias]
                if canonical not in seen:
                    seen.add(canonical)
                    found.append(canonical)

    # 即使已提供人员表，也要从"（姓名）""姓名：X""关于X的"等强特征位置补提未知人名，
    # 否则人员表漏登的人永远不会被发现。
    candidates: List[str] = []
    candidates.extend(_PERSON_TAG_RE.findall(text))
    candidates.extend(_PERSON_HEADER_RE.findall(text))
    candidates.extend(_PERSON_OF_RE.findall(text))
    for candidate in candidates:
        if candidate in _PERSON_STOPWORDS:
            continue
        if not (2 <= len(candidate) <= 4):
            continue
        canonical = alias_index.get(candidate, candidate) if alias_index else candidate
        if canonical not in seen:
            seen.add(canonical)
            found.append(canonical)
    return found


def build_toc_baseline(
    volume_toc_texts: Dict[str, str],
    *,
    persons_table: Optional[Sequence[Any]] = None,
    volume_pages: Optional[Dict[str, int]] = None,
    volume_offsets: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    """构建 ``toc_baseline.json``：逐卷目录条目、合计份数、人名清单、页码缺口。"""
    alias_index, _canonical, _meta = _build_person_index(persons_table)
    volumes: Dict[str, Any] = {}
    all_persons: List[str] = []
    total_entries = 0

    for logical_vol in sorted(volume_toc_texts.keys(), key=vol_sort_key):
        text = volume_toc_texts[logical_vol] or ""
        entries = parse_toc_text(text, logical_vol=logical_vol, persons_table=persons_table)
        entries.sort(key=lambda item: (item["inner_page_start"], item["inner_page_end"], item["seq"]))
        for entry in entries:
            for person in entry["persons"]:
                if person not in all_persons:
                    all_persons.append(person)

        gaps: List[Dict[str, Any]] = []
        duplicates: List[Dict[str, Any]] = []
        previous_end = 0
        for entry in entries:
            start, end = entry["inner_page_start"], entry["inner_page_end"]
            if previous_end and start > previous_end + 1:
                gaps.append(
                    {
                        "after_page": previous_end,
                        "before_page": start,
                        "missing": start - previous_end - 1,
                        "next_entry": entry["name"],
                    }
                )
            if start <= previous_end:
                duplicates.append(
                    {"name": entry["name"], "page_start": start, "page_end": end,
                     "overlaps_previous_end": previous_end}
                )
            previous_end = max(previous_end, end)

        pages = (volume_pages or {}).get(logical_vol)
        offset = (volume_offsets or {}).get(logical_vol)
        if offset is not None:
            for entry in entries:
                entry["pdf_page_start"] = entry["inner_page_start"] + int(offset)
                entry["pdf_page_end"] = entry["inner_page_end"] + int(offset)
        beyond = []
        if pages is not None and offset is not None:
            for entry in entries:
                pdf_end = entry["inner_page_end"] + int(offset)
                if pdf_end > pages:
                    beyond.append(
                        {"name": entry["name"], "inner_page_end": entry["inner_page_end"],
                         "pdf_page": pdf_end, "volume_pdf_pages": pages}
                    )

        volumes[logical_vol] = {
            "logical_vol": logical_vol,
            "entry_count": len(entries),
            "entries": entries,
            "persons": sorted({person for entry in entries for person in entry["persons"]}),
            "page_gaps": gaps,
            "page_overlaps": duplicates,
            "pages_beyond_volume": beyond,
            "page_span": [entries[0]["inner_page_start"], entries[-1]["inner_page_end"]] if entries else None,
            "text_length": len(text),
        }
        total_entries += len(entries)

    if not all_persons and alias_index:
        all_persons = sorted(set(alias_index.values()))

    return {
        "schema": "openlawyer.toc_baseline.v1",
        "generated_at": _now_iso(),
        "volumes": volumes,
        "total_entries": total_entries,
        "persons": all_persons,
        "note": "本文件由《卷内文件目录》或文件清点提取，是 1:1 三方对账的唯一基准。",
    }


# ---------------------------------------------------------------------------
# 1:1 三方防漏对账
# ---------------------------------------------------------------------------


def _flatten_toc(toc_baseline: Dict[str, Any]) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    for logical_vol, payload in (toc_baseline.get("volumes") or {}).items():
        for entry in payload.get("entries") or []:
            copied = dict(entry)
            copied.setdefault("logical_vol", logical_vol)
            entries.append(copied)
    if not entries:
        entries = list(toc_baseline.get("entries") or [])
    return entries


def _entry_page_range(entry: Dict[str, Any]) -> Tuple[Optional[int], Optional[int]]:
    start = entry.get("pdf_start_page", entry.get("pdf_page_start", entry.get("pdf_page")))
    end = entry.get("pdf_end_page", entry.get("pdf_page_end", start))
    try:
        start_i = int(start) if start not in (None, "", "-") else None
    except (TypeError, ValueError):
        start_i = None
    try:
        end_i = int(end) if end not in (None, "", "-") else start_i
    except (TypeError, ValueError):
        end_i = start_i
    if start_i is not None and end_i is not None and end_i < start_i:
        start_i, end_i = end_i, start_i
    return start_i, end_i


def _entry_name(entry: Dict[str, Any]) -> str:
    for key in ("name", "material_name", "title", "材料名称", "文件名称"):
        if entry.get(key):
            return str(entry[key])
    return ""


def _similarity(left: str, right: str) -> float:
    left_norm = re.sub(r"[\s\-—_.·（）()\[\]【】]", "", left or "")
    right_norm = re.sub(r"[\s\-—_.·（）()\[\]【】]", "", right or "")
    if not left_norm or not right_norm:
        return 0.0
    return difflib.SequenceMatcher(None, left_norm, right_norm).ratio()


def reconcile_with_toc(
    toc_baseline: Dict[str, Any],
    l1_entries: Sequence[Dict[str, Any]],
    persons_table: Optional[Sequence[Any]] = None,
    *,
    excel_count: Optional[int] = None,
    similarity_threshold: float = 0.62,
) -> Dict[str, Any]:
    """执行 1:1 三方防漏对账。

    参数
    ----
    toc_baseline : :func:`build_toc_baseline` 的结果
    l1_entries   : L1 分类分账记录（每条至少含 ``name`` 与 ``logical_vol`` 或页码）
    persons_table: 《人员一表通》；支持 ``[{"name": "张三", "aliases": ["小张"]}]``
                   或 ``{"张三": ["小张"]}`` 两种写法
    excel_count  : Excel 台账明细实际行数；不传则报告中标注为未提供，且
                   ``counts_match`` 只按目录 vs L1 判定

    返回
    ----
    ``counts``（目录 / L1 / Excel 三方）、``counts_match``、``missing_entries``、
    ``extra_entries``、``missing_persons``、``page_gaps``、``anomalies``、``ok``。
    """
    alias_index, canonical_persons, _meta = _build_person_index(persons_table)
    toc_entries = _flatten_toc(toc_baseline)
    l1_list = [dict(item) for item in (l1_entries or [])]

    toc_count = len(toc_entries)
    l1_count = len(l1_list)
    excel_total = int(excel_count) if excel_count is not None else None

    counts_match = toc_count == l1_count
    if excel_total is not None:
        counts_match = counts_match and (excel_total == toc_count)

    # ---- 目录 ↔ L1 逐条匹配 ------------------------------------------------
    used_l1: set = set()
    missing_entries: List[Dict[str, Any]] = []
    for toc_entry in toc_entries:
        toc_name = _entry_name(toc_entry)
        toc_vol = toc_entry.get("logical_vol")
        toc_start, toc_end = _entry_page_range(toc_entry)
        best_index = -1
        best_score = 0.0
        for index, l1_entry in enumerate(l1_list):
            if index in used_l1:
                continue
            l1_vol = l1_entry.get("logical_vol") or l1_entry.get("volume")
            vol_penalty = 0.0 if (not toc_vol or not l1_vol or toc_vol == l1_vol) else 0.35
            score = _similarity(toc_name, _entry_name(l1_entry))
            l1_start, l1_end = _entry_page_range(l1_entry)
            if toc_start is not None and l1_start is not None:
                if l1_start == toc_start or (l1_start <= (toc_end or toc_start) and (l1_end or l1_start) >= toc_start):
                    score += 0.12
                elif abs(l1_start - toc_start) <= 2:
                    score += 0.05
            score -= vol_penalty
            if score > best_score:
                best_score = score
                best_index = index
        if best_index >= 0 and best_score >= similarity_threshold:
            used_l1.add(best_index)
        else:
            missing_entries.append(
                {
                    "logical_vol": toc_vol,
                    "name": toc_name,
                    "inner_page_start": toc_entry.get("inner_page_start"),
                    "inner_page_end": toc_entry.get("inner_page_end"),
                    "best_candidate": _entry_name(l1_list[best_index]) if best_index >= 0 else None,
                    "best_score": round(best_score, 3),
                    "action": "目录有条目但 L1 未录入：请补录分账并核对页码。",
                }
            )

    extra_entries: List[Dict[str, Any]] = []
    for index, l1_entry in enumerate(l1_list):
        if index not in used_l1:
            start, end = _entry_page_range(l1_entry)
            extra_entries.append(
                {
                    "logical_vol": l1_entry.get("logical_vol") or l1_entry.get("volume"),
                    "name": _entry_name(l1_entry),
                    "pdf_page_start": start,
                    "pdf_page_end": end,
                    "action": "L1 有记录但目录找不到：可能是目录漏印/散件，或 L1 重复录入，需人工裁定。",
                }
            )

    # ---- 人名核对 ---------------------------------------------------------
    names_in_toc: List[str] = []
    for entry in toc_entries:
        candidates = list(entry.get("persons") or [])
        if alias_index:
            candidates.extend(extract_person_names(_entry_name(entry), alias_index=alias_index))
        for person in candidates:
            canonical = alias_index.get(person, person)
            if canonical and canonical not in names_in_toc:
                names_in_toc.append(canonical)
    names_in_l1: List[str] = []
    for entry in l1_list:
        raw_persons = (
            entry.get("persons")
            or entry.get("people")
            or entry.get("involved_persons")
            or entry.get("涉及人员")
            or []
        )
        if isinstance(raw_persons, str):
            raw_persons = [part for part in re.split(r"[、,，/\s]+", raw_persons) if part]
        for person in raw_persons:
            canonical = alias_index.get(str(person).strip(), str(person).strip())
            if canonical and canonical not in names_in_l1:
                names_in_l1.append(canonical)
        text = "{} {}".format(_entry_name(entry), entry.get("summary") or "")
        for person in extract_person_names(text, alias_index=alias_index) if alias_index else []:
            if person not in names_in_l1:
                names_in_l1.append(person)

    known = set(canonical_persons)
    missing_map: Dict[str, Dict[str, Any]] = {}

    def add_missing(person: str, source: str, action: str) -> None:
        record = missing_map.setdefault(person, {"name": person, "sources": [], "action": action})
        if source not in record["sources"]:
            record["sources"].append(source)

    if known:
        for person in names_in_toc:
            if person not in known:
                add_missing(person, "卷内文件目录", "人员一表通未收录，请补录正名/别名。")
        for person in names_in_l1:
            if person not in known:
                add_missing(person, "L1 分账", "人员一表通未收录，请补录正名/别名。")
    else:
        for person in names_in_toc:
            if person not in names_in_l1:
                add_missing(person, "卷内文件目录", "目录出现但 L1 未出现；请提供人员一表通或补录分账。")
    missing_persons = list(missing_map.values())

    unused_persons = [name for name in canonical_persons if name not in names_in_toc and name not in names_in_l1]
    persons_missing_in_l1 = [name for name in names_in_toc if name not in names_in_l1]

    # ---- 页码缺口 / 越界 --------------------------------------------------
    page_gaps: List[Dict[str, Any]] = []
    anomalies: List[Dict[str, Any]] = []
    for logical_vol, payload in (toc_baseline.get("volumes") or {}).items():
        for gap in payload.get("page_gaps") or []:
            page_gaps.append(dict(gap, logical_vol=logical_vol,
                                  action="缺页断号：核对原卷是否漏扫/重扫，必要时补扫并在异常报告中单列。"))
        for overlap in payload.get("page_overlaps") or []:
            anomalies.append(dict(overlap, logical_vol=logical_vol, kind="页码重叠"))
        for beyond in payload.get("pages_beyond_volume") or []:
            anomalies.append(dict(beyond, logical_vol=logical_vol, kind="PDF页码越界"))

    if excel_total is not None and excel_total != l1_count:
        anomalies.append(
            {
                "kind": "Excel与L1行数不一致",
                "excel_count": excel_total,
                "l1_count": l1_count,
                "action": "Excel 生成后必须回写实际行数；严禁用 L1 行数冒充 Excel 行数。",
            }
        )

    ok = bool(
        counts_match
        and not missing_entries
        and not extra_entries
        and not missing_persons
        and not anomalies
    )

    return {
        "schema": "openlawyer.toc_reconcile_report.v1",
        "generated_at": _now_iso(),
        "counts": {
            "toc_entries": toc_count,
            "l1_entries": l1_count,
            "excel_rows": excel_total,
            "excel_count_provided": excel_total is not None,
        },
        "counts_match": counts_match,
        "missing_entries": missing_entries,
        "extra_entries": extra_entries,
        "missing_persons": missing_persons,
        "persons_missing_in_l1": persons_missing_in_l1,
        "unused_persons": unused_persons,
        "names_in_toc": names_in_toc,
        "names_in_l1": names_in_l1,
        "page_gaps": page_gaps,
        "anomalies": anomalies,
        "ok": ok,
        "note": "ok=true 要求份数三方一致、无漏项、无漏人、无异常；页码缺口单列于 page_gaps，交由人工裁定是否补扫。",
    }


# ---------------------------------------------------------------------------
# 门面类与目录扫描
# ---------------------------------------------------------------------------


@dataclass
class VolumeScanner:
    """案卷预检门面。

    >>> scanner = VolumeScanner()
    >>> result = scanner.scan("/path/to/case", out_path="/path/to/case/volume_map.json")
    >>> report = scanner.reconcile(toc_baseline, l1_entries, persons_table)
    """

    passwords: Dict[str, str] = field(default_factory=dict)
    front_offsets: Dict[str, int] = field(default_factory=dict)
    default_front_offset: int = 0
    recursive: bool = False
    compute_hash: bool = True

    def probe_directory(self, input_dir: os.PathLike) -> List[Dict[str, Any]]:
        base = Path(input_dir)
        if not base.exists():
            raise VolumeScanError("目录不存在: {}".format(base))
        if not base.is_dir():
            raise VolumeScanError("不是目录: {}".format(base))
        iterator = base.rglob("*") if self.recursive else base.iterdir()
        files: List[Dict[str, Any]] = []
        for item in iterator:
            if not item.is_file():
                continue
            if item.name.startswith("."):
                continue
            if item.suffix.lower() not in (
                _PDF_SUFFIXES | _OFFICE_SUFFIXES | _LEGACY_OFFICE_SUFFIXES | _IMAGE_SUFFIXES | _TEXT_SUFFIXES
            ):
                continue
            offset = self.front_offsets.get(item.name, self.default_front_offset)
            record = probe_file(item, front_offset=offset, compute_hash=self.compute_hash)
            if item.name in self.passwords:
                record["password_provided"] = True
                record["encryption_note"] = "密码已由调用方在内存中提供（不落盘、不写日志）。"
            files.append(record)
        files.sort(key=lambda item: _natural_key(item["original_filename"]))
        return files

    def scan(
        self,
        input_dir: os.PathLike,
        *,
        out_path: Optional[os.PathLike] = None,
        case_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        files = self.probe_directory(input_dir)
        primary = [
            item for item in files
            if item.get("file_format") in ("pdf", "ooxml", "ooxml_encrypted", "ole_legacy")
            or item.get("suffix") in (_PDF_SUFFIXES | _OFFICE_SUFFIXES | _LEGACY_OFFICE_SUFFIXES)
        ]
        auxiliary = [item for item in files if item not in primary]
        grouped = group_volumes(primary)
        payload: Dict[str, Any] = {
            "schema": "openlawyer.volume_map.v1",
            "generated_at": _now_iso(),
            "case_id": case_id,
            "input_dir": str(Path(input_dir).resolve()),
            "file_count": len(files),
            "primary_file_count": len(primary),
            "auxiliary_file_count": len(auxiliary),
            "volumes": grouped["volumes"],
            "groups": grouped["groups"],
            "unresolved": grouped["unresolved"],
            "warnings": grouped["warnings"],
            "auxiliary_files": [
                {
                    "original_filename": item["original_filename"],
                    "path": item["path"],
                    "file_format": item["file_format"],
                    "size_bytes": item["size_bytes"],
                    "note": "非 PDF/Word 材料，未参与卷册归组；如需作为卷内附件，请转 PDF 后重新扫描。",
                }
                for item in auxiliary
            ],
            "encrypted_files": [
                {
                    "original_filename": item["original_filename"],
                    "path": item["path"],
                    "method": item["encryption_method"],
                    "note": item["encryption_note"],
                }
                for item in files
                if item.get("encrypted")
            ],
            "confirmation_required": bool(grouped["volumes"]),
            "note": "拆分卷归组与原始文件名映射须经用户在开工 8 问中确认；本文件不含任何正文与密码。",
        }
        if out_path is not None:
            target = Path(out_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            payload["written_to"] = str(target.resolve())
        return payload

    def build_toc(
        self,
        volume_toc_texts: Dict[str, str],
        *,
        persons_table: Optional[Sequence[Any]] = None,
        volume_pages: Optional[Dict[str, int]] = None,
        volume_offsets: Optional[Dict[str, int]] = None,
    ) -> Dict[str, Any]:
        return build_toc_baseline(
            volume_toc_texts,
            persons_table=persons_table,
            volume_pages=volume_pages,
            volume_offsets=volume_offsets,
        )

    def reconcile(
        self,
        toc_baseline: Dict[str, Any],
        l1_entries: Sequence[Dict[str, Any]],
        persons_table: Optional[Sequence[Any]] = None,
        *,
        excel_count: Optional[int] = None,
    ) -> Dict[str, Any]:
        return reconcile_with_toc(toc_baseline, l1_entries, persons_table, excel_count=excel_count)

    @staticmethod
    def verify_map(volume_map: Dict[str, Any]) -> Dict[str, Any]:
        """校验 volume_map 中每个原始文件名仍存在、页数与磁盘一致。"""
        issues: List[Dict[str, Any]] = []
        for item in volume_map.get("volumes") or []:
            path = Path(item["path"])
            if not path.exists():
                issues.append({"logical_vol": item["logical_vol"], "issue": "missing_file",
                               "original_filename": item["original_filename"]})
                continue
            size = path.stat().st_size
            if item.get("size_bytes") is not None and size != item["size_bytes"]:
                issues.append({"logical_vol": item["logical_vol"], "issue": "size_changed",
                               "expected": item["size_bytes"], "actual": size})
            elif item.get("sha256") and full_sha256(path) != item["sha256"]:
                issues.append({"logical_vol": item["logical_vol"], "issue": "content_changed"})
        return {"ok": not issues, "issues": issues, "checked": len(volume_map.get("volumes") or [])}


def scan_volumes(
    input_dir: os.PathLike,
    *,
    out_path: Optional[os.PathLike] = None,
    passwords: Optional[Dict[str, str]] = None,
    front_offsets: Optional[Dict[str, int]] = None,
    default_front_offset: int = 0,
    recursive: bool = False,
    case_id: Optional[str] = None,
) -> Dict[str, Any]:
    """函数式入口：扫描目录并（可选）写出 ``volume_map.json``。"""
    scanner = VolumeScanner(
        passwords=dict(passwords or {}),
        front_offsets=dict(front_offsets or {}),
        default_front_offset=default_front_offset,
        recursive=recursive,
    )
    return scanner.scan(input_dir, out_path=out_path, case_id=case_id)
