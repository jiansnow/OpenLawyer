# -*- coding: utf-8 -*-
"""宿主视觉模型直连：待看图清单、页面渲染与图片块。"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

__all__ = ["find_case_file", "pending_vision_entries", "render_visual_page"]


def find_case_file(case_dir: Any, filename: str, page: Optional[Dict[str, Any]] = None) -> Optional[Path]:
    root = Path(case_dir).expanduser().resolve()
    if isinstance(page, dict):
        for key in ("source_path", "path", "file_path"):
            val = page.get(key)
            if val and Path(str(val)).expanduser().is_file():
                return Path(str(val)).expanduser().resolve()
    if filename:
        direct = Path(filename).expanduser()
        if direct.is_absolute() and direct.is_file():
            return direct.resolve()
        candidate = root / "source" / filename
        if candidate.is_file():
            return candidate
        for path in root.rglob(filename):
            if path.is_file() and ".git" not in path.parts:
                return path
    # 回查 volume_map.json 中记录的外部 source_dir / input_dir 与各卷 path
    vmap_path = root / "volume_map.json"
    if vmap_path.is_file():
        try:
            vmap = json.loads(vmap_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            vmap = {}
        logical = str((page or {}).get("logical_vol") or "")
        for vol in vmap.get("volumes") or []:
            vpath = vol.get("path")
            if vpath and Path(str(vpath)).is_file():
                if filename and vol.get("original_filename") == filename:
                    return Path(str(vpath)).resolve()
                if logical and vol.get("logical_vol") == logical:
                    return Path(str(vpath)).resolve()
        search_dirs: List[str] = []
        if vmap.get("input_dir"):
            search_dirs.append(str(vmap["input_dir"]))
        for d in vmap.get("source_dirs") or []:
            if d and str(d) not in search_dirs:
                search_dirs.append(str(d))
        for d in search_dirs:
            dpath = Path(d).expanduser()
            if filename and (dpath / filename).is_file():
                return (dpath / filename).resolve()
    return None


def pending_vision_entries(pages: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    for page in pages:
        if not isinstance(page, dict):
            continue
        flags = [str(item) for item in page.get("risk_flags") or []]
        if page.get("visual_flag") != "RED" and "待视觉核验" not in flags:
            continue
        entries.append({
            "logical_vol": page.get("logical_vol"),
            "original_filename": page.get("original_filename"),
            "pdf_page": page.get("pdf_page"),
            "inner_page": page.get("inner_page"),
            "risk_flags": flags,
            "prior_visual": page.get("prior_visual") or [],
            "ocr_chaos": page.get("ocr_chaos") or {},
            "require_user_confirmation": True,
        })
    return entries


def _image_mime(path: Path) -> str:
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
        ".tif": "image/tiff",
        ".tiff": "image/tiff",
    }.get(path.suffix.lower(), "application/octet-stream")


def render_visual_page(case_dir: Any, page: Dict[str, Any]) -> Tuple[bytes, str]:
    """把一页 PDF 或独立图片渲染/读取为可直喂视觉模型的字节。"""
    filename = str(page.get("original_filename") or "")
    source = find_case_file(case_dir, filename, page=page)
    if source is None:
        raise FileNotFoundError("找不到原始材料：{}".format(filename))
    suffix = source.suffix.lower()
    if suffix in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
        return source.read_bytes(), _image_mime(source)
    try:
        import fitz  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("渲染 PDF 页面需要 pymupdf/fitz") from exc
    document = fitz.open(str(source))
    try:
        page_no = int(page.get("pdf_page") or 1) - 1
        if page_no < 0 or page_no >= document.page_count:
            raise ValueError("PDF 页码越界：{}".format(page.get("pdf_page")))
        pdf_page = document.load_page(page_no)
        pixmap = pdf_page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
        return pixmap.tobytes("png"), "image/png"
    finally:
        document.close()


def image_block(data: bytes, mime_type: str) -> Dict[str, Any]:
    return {
        "type": "image",
        "mimeType": mime_type,
        "data": base64.b64encode(data).decode("ascii"),
    }
