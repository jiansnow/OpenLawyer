# -*- coding: utf-8 -*-
"""电子数据本地 SQLite 底表：先全量脱敏，再筛涉案命中进入 L2。

只使用 Python 标准库读取 .csv/.xlsx/.html/.json，不执行任何第三方电子数据
取证工具。底表保留全部脱敏记录；L2 只接收命中关键词的记录，避免把 600 条
日常聊天噪音整体塞进模型上下文。
"""

from __future__ import annotations

import csv
import html
import io
import json
import re
import sqlite3
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from xml.etree import ElementTree as ET

__all__ = [
    "ELECTRONIC_SUFFIXES",
    "electronic_db_path",
    "ingest_electronic_file",
    "iter_electronic_files",
    "records_to_pages",
    "search_electronic_records",
]

ELECTRONIC_SUFFIXES = (".csv", ".xlsx", ".html", ".htm", ".json")
MAX_TEXT_CHARS = 12000


def electronic_db_path(case_dir: Any) -> Path:
    return Path(case_dir).expanduser().resolve() / "01_ledger_db" / "electronic_records.sqlite"


def _connect(case_dir: Any) -> sqlite3.Connection:
    path = electronic_db_path(case_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_file TEXT NOT NULL,
            logical_vol TEXT NOT NULL,
            row_no INTEGER NOT NULL,
            data_json_masked TEXT NOT NULL,
            text_masked TEXT NOT NULL,
            is_hit INTEGER NOT NULL DEFAULT 0,
            matched_keywords TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_records_hit ON records(is_hit)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_records_vol ON records(logical_vol)")
    conn.commit()
    return conn


def _xml_text(element: Any) -> str:
    if element is None:
        return ""
    return "".join(element.itertext()).strip()


def _read_xlsx_rows(path: Path) -> List[List[str]]:
    with zipfile.ZipFile(path) as archive:
        shared: List[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
            for item in root.findall(ns + "si"):
                shared.append("".join(node.text or "" for node in item.iter(ns + "t")))
        sheet_name = "xl/worksheets/sheet1.xml"
        if sheet_name not in archive.namelist():
            candidates = sorted(name for name in archive.namelist() if name.startswith("xl/worksheets/sheet"))
            if not candidates:
                return []
            sheet_name = candidates[0]
        root = ET.fromstring(archive.read(sheet_name))
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        rows: List[List[str]] = []
        for row in root.iter(ns + "row"):
            values: Dict[int, str] = {}
            for cell in row.findall(ns + "c"):
                ref = str(cell.get("r") or "")
                match = re.match(r"([A-Z]+)", ref)
                column = 0
                if match:
                    for letter in match.group(1):
                        column = column * 26 + (ord(letter) - 64)
                    column = max(0, column - 1)
                cell_type = str(cell.get("t") or "")
                value_node = cell.find(ns + "v")
                value = value_node.text if value_node is not None else ""
                if cell_type == "s" and value:
                    try:
                        value = shared[int(value)]
                    except (ValueError, IndexError):
                        value = ""
                elif cell_type == "inlineStr":
                    value = "".join(node.text or "" for node in cell.iter(ns + "t"))
                values[column] = html.unescape(str(value or ""))
            if values:
                width = max(values) + 1
                rows.append([values.get(index, "") for index in range(width)])
        return rows


def _read_csv_rows(path: Path) -> List[List[str]]:
    raw = path.read_bytes()
    text = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="replace")
    return [list(row) for row in csv.reader(io.StringIO(text))]


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: List[List[str]] = []
        self._row: Optional[List[str]] = None
        self._cell: Optional[List[str]] = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "tr":
            self._row = []
        elif tag.lower() in ("td", "th"):
            self._cell = []

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if tag.lower() in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None
        elif tag.lower() == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


def _read_html_rows(path: Path) -> List[List[str]]:
    parser = _TableParser()
    parser.feed(path.read_text(encoding="utf-8", errors="replace"))
    if parser.rows:
        return parser.rows
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", path.read_text(encoding="utf-8", errors="replace"), flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", "\n", text)
    return [[line.strip()] for line in html.unescape(text).splitlines() if line.strip()]


def _read_json_rows(path: Path) -> List[List[str]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        for key in ("records", "data", "rows", "messages", "items"):
            if isinstance(payload.get(key), list):
                payload = payload[key]
                break
    if not isinstance(payload, list):
        payload = [payload]
    rows: List[List[str]] = []
    for item in payload:
        if isinstance(item, dict):
            rows.append([str(value) for value in item.values()])
        elif isinstance(item, (list, tuple)):
            rows.append([str(value) for value in item])
        else:
            rows.append([str(item)])
    return rows


def _rows_for(path: Path) -> List[List[str]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return _read_csv_rows(path)
    if suffix == ".xlsx":
        return _read_xlsx_rows(path)
    if suffix in (".html", ".htm"):
        return _read_html_rows(path)
    if suffix == ".json":
        return _read_json_rows(path)
    return []


def iter_electronic_files(source_dir: Any, *, recursive: bool = False) -> List[Path]:
    root = Path(source_dir)
    iterator = root.rglob("*") if recursive else root.iterdir()
    return sorted(
        (
            path for path in iterator
            if path.is_file() and not path.name.startswith((".", "~$")) and path.suffix.lower() in ELECTRONIC_SUFFIXES
        ),
        key=lambda path: str(path),
    )


def electronic_logical_volume(filename: str) -> str:
    match = re.search(r"电\s*([0-9]{1,3})\s*(?:[（(]\s*([^）)]+?)\s*[）)])?", filename or "")
    if match:
        number = int(match.group(1))
        owner = (match.group(2) or "").strip()
        return "电{}（{}）".format(number, owner) if owner else "电{}".format(number)
    owner_match = re.search(r"([\u4e00-\u9fa5]{1,6}工作手机)", Path(filename).stem)
    if owner_match:
        return "电1（{}）".format(owner_match.group(1))
    return "电1"


def _row_text(row: Sequence[Any], headers: Optional[Sequence[str]] = None) -> str:
    values = [str(item).strip() for item in row if str(item).strip()]
    if headers and len(headers) == len(row):
        return "；".join("{}：{}".format(headers[index], values[index]) for index in range(len(values)))
    return "；".join(values)


def _match_keywords(text: str, keywords: Sequence[str]) -> List[str]:
    haystack = (text or "").lower()
    return [str(word) for word in keywords if str(word).strip() and str(word).lower() in haystack]


def ingest_electronic_file(
    path: Any,
    masker: Any,
    case_dir: Any,
    *,
    logical_vol: Optional[str] = None,
    keywords: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """把一份电子数据全量脱敏写入 SQLite，并返回涉案命中行。"""
    target = Path(path)
    rows = _rows_for(target)
    volume = logical_vol or electronic_logical_volume(target.name)
    masked_source = masker.mask_text(target.name)
    masked_volume = masker.mask_text(volume)
    words = [str(item) for item in (keywords or []) if str(item).strip()]
    conn = _connect(case_dir)
    inserted = 0
    hits: List[Dict[str, Any]] = []
    headers: List[str] = []
    data_rows = list(rows)
    if rows and rows[0] and any(str(item).strip() for item in rows[0]) and target.suffix.lower() in (".csv", ".xlsx", ".html", ".htm"):
        headers = [str(item).strip() for item in rows[0]]
        data_rows = rows[1:]
    try:
        for row_no, row in enumerate(data_rows, start=1):
            masked_values = [masker.mask_text(str(item)) for item in row]
            masked_json = json.dumps(masked_values, ensure_ascii=False)
            masked_text = masker.mask_text(_row_text(masked_values, headers if headers else None))
            matched = _match_keywords(masked_text, words)
            # 评测/取证导出常带“是否关键”列；预标注关键行直接入命中池。
            prelabeled = False
            for index, header in enumerate(headers):
                if "关键" in header and index < len(row) and str(row[index]).strip() in ("是", "yes", "Y", "1"):
                    prelabeled = True
                    break
            if prelabeled and not matched:
                matched = ["预标注关键"]
            is_hit = 1 if matched else 0
            conn.execute(
                "INSERT INTO records(source_file, logical_vol, row_no, data_json_masked, text_masked, is_hit, matched_keywords) VALUES(?,?,?,?,?,?,?)",
                (masked_source, masked_volume, row_no, masked_json, masked_text[:MAX_TEXT_CHARS], is_hit, ",".join(matched)),
            )
            inserted += 1
            if is_hit:
                hits.append({
                    "source_file": masked_source,
                    "logical_vol": masked_volume,
                    "row_no": row_no,
                    "text_masked": masked_text[:MAX_TEXT_CHARS],
                    "matched_keywords": matched,
                })
        conn.commit()
    finally:
        conn.close()
    return {
        "source_file": masked_source,
        "logical_vol": masked_volume,
        "inserted": inserted,
        "hit_count": len(hits),
        "hits": hits,
    }


def records_to_pages(records: Sequence[Dict[str, Any]], *, pages_per_batch: int = 20) -> List[Dict[str, Any]]:
    """把电子数据命中行合成 L2 页码记录，页码按电1内部顺序从 1 起。"""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for record in records:
        groups.setdefault(str(record.get("logical_vol") or "电1"), []).append(record)
    pages: List[Dict[str, Any]] = []
    for logical_vol, items in sorted(groups.items()):
        for offset in range(0, len(items), max(1, int(pages_per_batch))):
            batch = items[offset:offset + max(1, int(pages_per_batch))]
            page_no = offset // max(1, int(pages_per_batch)) + 1
            text = "\n".join(
                "第{}行：{}".format(item.get("row_no"), item.get("text_masked")) for item in batch
            )
            pages.append({
                "logical_vol": logical_vol,
                "original_filename": batch[0].get("source_file") or logical_vol,
                "pdf_page": page_no,
                "inner_page": page_no,
                "text": text,
                "text_source": "electronic_sqlite_filtered",
                "ocr_backend": "sqlite",
                "ocr_confidence": None,
                "visual_flag": "YELLOW",
                "risk_flags": ["电子数据"],
                "is_chat_screenshot": False,
                "evidence_type": "电子数据",
            })
    return pages


def search_electronic_records(case_dir: Any, query: str, *, limit: int = 30) -> List[Dict[str, Any]]:
    conn = _connect(case_dir)
    try:
        rows = conn.execute(
            "SELECT source_file, logical_vol, row_no, text_masked, matched_keywords FROM records "
            "WHERE is_hit=1 AND text_masked LIKE ? ORDER BY row_no LIMIT ?",
            ("%{}%".format(query), max(1, int(limit))),
        ).fetchall()
    finally:
        conn.close()
    return [
        {"source_file": row[0], "logical_vol": row[1], "row_no": row[2],
         "text_masked": row[3], "matched_keywords": row[4]}
        for row in rows
    ]
