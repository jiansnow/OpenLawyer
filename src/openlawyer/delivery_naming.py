# -*- coding: utf-8 -*-
"""交付件统一命名、版本清单与 SHA-256 记录。

命名铁律：
    YYYYMMDD <文书标准名>_V<版本号>.<后缀>

清单落在 ``<case_dir>/01_ledger_db/delivery_manifest.json``。任何新版本先查
清单与磁盘是否已有同名文件；有则版本号继续递增，绝不覆盖旧版或律师手改稿。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

__all__ = [
    "DELIVERY_CATEGORIES",
    "DeliveryManifest",
    "delivery_manifest_path",
    "file_sha256",
    "format_deliverable_filename",
    "infer_delivery_category",
    "normalize_title",
    "normalize_version",
]

_DATE_RE = re.compile(r"^\s*(\d{8})\s+")
_VERSION_RE = re.compile(r"_V(\d+)\s*$", re.IGNORECASE)
_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")

DELIVERY_CATEGORIES = {
    "案件提纲": "case_outline",
    "全案综合证据总台账": "evidence_ledger",
    "本地人工肉眼核图卡片": "visual_card",
    "证据补正与诉前准备实操指引": "evidence_guide",
    "大白话案情解读与庭审应对手册": "layman_manual",
    "提交法院证据目录": "court_evidence_catalog",
    "民事起诉状": "pleading",
    "刑事自诉状": "pleading",
    "起诉状": "pleading",
    "答辩状": "pleading",
    "辩护词": "pleading",
    "代理词": "pleading",
    "质证意见": "pleading",
    "上诉状": "pleading",
    "申请书": "pleading",
    "法律意见书": "pleading",
}


def _local_now() -> _dt.datetime:
    return _dt.datetime.now().astimezone()


def _date_stamp(value: Any = None) -> str:
    if value is None:
        return _local_now().strftime("%Y%m%d")
    if isinstance(value, _dt.datetime):
        return value.strftime("%Y%m%d")
    if isinstance(value, _dt.date):
        return value.strftime("%Y%m%d")
    text = str(value).strip()
    if re.fullmatch(r"\d{8}", text):
        return text
    match = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
    if match:
        return "{}{:02d}{:02d}".format(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    raise ValueError("日期必须是 YYYYMMDD、YYYY-MM-DD 或 date/datetime：{!r}".format(value))


def normalize_title(title: Any) -> str:
    """清理标题中的路径、扩展名、日期前缀与旧版本后缀。"""
    value = Path(str(title or "").strip()).name
    value = _EXT_RE.sub("", value)
    value = _DATE_RE.sub("", value)
    value = _VERSION_RE.sub("", value)
    value = re.sub(r"[\\/:*?\"<>|]+", "_", value).strip(" ._")
    value = re.sub(r"\s+", " ", value)
    if not value:
        raise ValueError("文书标准名不能为空")
    return value


def normalize_version(version: Any = 1) -> int:
    if isinstance(version, bool):
        return 1
    if isinstance(version, int):
        return max(1, version)
    text = str(version or "1").strip().upper()
    text = text[1:] if text.startswith("V") else text
    if not text.isdigit():
        raise ValueError("版本号必须是正整数或 Vn：{!r}".format(version))
    return max(1, int(text))


def format_deliverable_filename(
    doc_title: Any,
    version: Any = 1,
    ext: Any = "docx",
    date: Any = None,
) -> str:
    """生成唯一允许的新交付文件名。"""
    title = normalize_title(doc_title)
    number = normalize_version(version)
    suffix = str(ext or "docx").strip().lstrip(".").lower()
    if not re.fullmatch(r"[a-z0-9]{1,8}", suffix):
        raise ValueError("扩展名非法：{!r}".format(ext))
    return "{} {}_V{}.{}".format(_date_stamp(date), title, number, suffix)


def infer_delivery_category(title: Any) -> str:
    clean = normalize_title(title)
    for key in sorted(DELIVERY_CATEGORIES, key=len, reverse=True):
        if key in clean:
            return DELIVERY_CATEGORIES[key]
    return "other"


def file_sha256(path: Union[str, Path]) -> str:
    target = Path(path)
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def delivery_manifest_path(case_dir: Union[str, Path]) -> Path:
    return Path(case_dir).expanduser().resolve() / "01_ledger_db" / "delivery_manifest.json"


def _empty_manifest() -> Dict[str, Any]:
    return {
        "schema": "openlawyer.delivery_manifest.v1",
        "updated_at": None,
        "deliverables": {},
    }


class DeliveryManifest:
    """按文书标准名管理的版本清单。"""

    def __init__(self, case_dir: Union[str, Path]) -> None:
        self.case_dir = Path(case_dir).expanduser().resolve()
        self.path = delivery_manifest_path(self.case_dir)
        self.out_dir = self.case_dir / "03_deliverables_restored"
        self.data = _empty_manifest()
        self._reserved: Dict[str, int] = {}
        self.load()

    def load(self) -> Dict[str, Any]:
        if self.path.is_file():
            try:
                payload = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                payload = _empty_manifest()
            if isinstance(payload, dict):
                self.data = payload
                if not isinstance(self.data.get("deliverables"), dict):
                    self.data["deliverables"] = {}
        return self.data

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data["updated_at"] = _local_now().isoformat(timespec="seconds")
        text = json.dumps(self.data, ensure_ascii=False, indent=2) + "\n"
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(text, encoding="utf-8")
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        os.replace(temp, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _record(self, title: str) -> Dict[str, Any]:
        clean = normalize_title(title)
        records = self.data.setdefault("deliverables", {})
        item = records.get(clean)
        if not isinstance(item, dict):
            item = {"title": clean, "category": infer_delivery_category(clean), "version": 0, "history": []}
            records[clean] = item
        if not isinstance(item.get("history"), list):
            item["history"] = []
        return item

    def current_version(self, title: Any) -> int:
        clean = normalize_title(title)
        item = self.data.get("deliverables", {}).get(clean) or {}
        try:
            value = int(item.get("version") or 0)
        except (TypeError, ValueError):
            value = 0
        return max(value, int(self._reserved.get(clean) or 0), 0)

    def allocate(
        self,
        title: Any,
        ext: Any = "docx",
        *,
        date: Any = None,
        version: Any = None,
    ) -> Tuple[Path, int]:
        """分配一个不会覆盖旧文件的新版本路径。"""
        clean = normalize_title(title)
        suffix = str(ext or "docx").strip().lstrip(".").lower()
        if version is None:
            number = self.current_version(clean) + 1
        else:
            number = normalize_version(version)
            if number <= self.current_version(clean):
                number = self.current_version(clean) + 1
        self.out_dir.mkdir(parents=True, exist_ok=True)
        while True:
            candidate = self.out_dir / format_deliverable_filename(clean, number, suffix, date=date)
            if not candidate.exists():
                break
            number += 1
        self._reserved[clean] = number
        item = self._record(clean)
        item["category"] = item.get("category") or infer_delivery_category(clean)
        return candidate, number

    def record(
        self,
        title: Any,
        path: Union[str, Path],
        version: Any,
        *,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        clean = normalize_title(title)
        target = Path(path).expanduser().resolve()
        number = normalize_version(version)
        item = self._record(clean)
        entry = {
            "version": number,
            "filename": target.name,
            "path": str(target),
            "sha256": file_sha256(target) if target.is_file() else None,
            "created_at": _local_now().isoformat(timespec="seconds"),
        }
        if isinstance(metadata, dict):
            entry.update({str(key): value for key, value in metadata.items() if key not in entry})
        history = item.setdefault("history", [])
        history[:] = [old for old in history if int(old.get("version") or 0) != number]
        history.append(entry)
        history.sort(key=lambda old: int(old.get("version") or 0))
        item["version"] = max(int(item.get("version") or 0), number)
        item["latest"] = entry
        self.save()
        return entry

    def latest_entry(self, title: Any) -> Optional[Dict[str, Any]]:
        clean = normalize_title(title)
        item = self.data.get("deliverables", {}).get(clean) or {}
        latest = item.get("latest")
        return latest if isinstance(latest, dict) else None

    def latest_text_path(self, title: Any) -> Optional[Path]:
        latest = self.latest_entry(title)
        if not latest:
            return None
        path = Path(str(latest.get("path") or ""))
        return path if path.is_file() else None
