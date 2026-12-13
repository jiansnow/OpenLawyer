# -*- coding: utf-8 -*-
"""零 Token 页面探针：结构分流 + 可选的多模态视觉前置。

设计边界
--------
* 核心包不强制依赖 pymupdf；未安装时 ``available=False`` 优雅降级，不崩溃；
* 只输出页面结构、文字密度、对象覆盖与 ``red_mark_candidate`` 候选；
* 红色连通域不能证明捺印、印章或真伪；``verified_by`` 永远为 ``None``；
* 不改变 L0–L2 三层命名，不新增第四层。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:  # 可选依赖：缺失时零 Token 降级，不让核心包崩溃
    import fitz  # type: ignore
except Exception:  # pragma: no cover - 取决于运行环境
    fitz = None

__all__ = [
    "PageProbe",
    "probe_page",
    "probe_pdf",
    "classify_page",
    "build_page_profile",
    "page_profile",
    "page_probe",
    "route_page",
    "write_page_profile",
]

_VISUAL_LABELS = ("照片", "盖章", "印章", "签名", "捺印", "手写", "见证人", "检材")
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_RED_MIN_AREA = 20


def _page_text(page: Any) -> str:
    try:
        return str(page.get_text("text") or "")
    except Exception:
        try:
            return str(page.get_text() or "")
        except Exception:
            return ""


def _line_metrics(text: str) -> Tuple[List[str], float, float]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return lines, 0.0, 1.0
    average = sum(len(line) for line in lines) / float(len(lines))
    short = sum(1 for line in lines if len(line) <= 8) / float(len(lines))
    return lines, average, short


def _image_coverage(page: Any) -> Tuple[int, float]:
    try:
        images = page.get_images(full=True)
    except Exception:
        return 0, 0.0
    page_area = max(1.0, float(page.rect.width) * float(page.rect.height))
    covered = 0.0
    for image in images or []:
        xref = image[0]
        try:
            rects = page.get_image_rects(xref)
        except Exception:
            rects = []
        for rect in rects or []:
            area = max(0.0, float(rect.width)) * max(0.0, float(rect.height))
            covered += min(area, page_area)
    return len(images or []), min(1.0, covered / page_area)


def _render_red_stats(page: Any, dpi: int = 60) -> Tuple[float, List[Dict[str, Any]], bytes]:
    if fitz is None:
        return 0.0, [], b""
    try:
        pix = page.get_pixmap(matrix=fitz.Matrix(dpi / 72.0, dpi / 72.0), colorspace=fitz.csRGB, alpha=False)
    except Exception:
        return 0.0, [], b""
    width, height, samples = int(pix.width), int(pix.height), bytes(pix.samples)
    if width <= 0 or height <= 0 or len(samples) < width * height * 3:
        return 0.0, [], samples
    total = width * height
    red = bytearray(total)
    red_count = 0
    for index in range(total):
        offset = index * 3
        r, g, b = samples[offset], samples[offset + 1], samples[offset + 2]
        if r > 120 and r > 1.35 * g and r > 1.35 * b:
            red[index] = 1
            red_count += 1
    if not red_count:
        return 0.0, [], samples
    components: List[Dict[str, Any]] = []
    visited = bytearray(total)
    for start in range(total):
        if not red[start] or visited[start]:
            continue
        stack = [start]
        visited[start] = 1
        pixels: List[int] = []
        while stack:
            current = stack.pop()
            pixels.append(current)
            x, y = current % width, current // width
            if x > 0:
                nxt = current - 1
                if red[nxt] and not visited[nxt]:
                    visited[nxt] = 1
                    stack.append(nxt)
            if x + 1 < width:
                nxt = current + 1
                if red[nxt] and not visited[nxt]:
                    visited[nxt] = 1
                    stack.append(nxt)
            if y > 0:
                nxt = current - width
                if red[nxt] and not visited[nxt]:
                    visited[nxt] = 1
                    stack.append(nxt)
            if y + 1 < height:
                nxt = current + width
                if red[nxt] and not visited[nxt]:
                    visited[nxt] = 1
                    stack.append(nxt)
        if len(pixels) < _RED_MIN_AREA:
            continue
        xs = [item % width for item in pixels]
        ys = [item // width for item in pixels]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        bbox = [
            round(x0 / float(width), 6),
            round(y0 / float(height), 6),
            round((x1 - x0 + 1) / float(width), 6),
            round((y1 - y0 + 1) / float(height), 6),
        ]
        area = (x1 - x0 + 1) * (y1 - y0 + 1)
        components.append({
            "kind": "red_mark_candidate",
            "verified_by": None,
            "bbox": bbox,
            "area": len(pixels),
            "fill_ratio": round(len(pixels) / float(max(1, area)), 4),
            "label": "红色印记候选（待人工/鉴定核验）",
        })
        if len(components) >= 30:
            break
    return round(red_count / float(total), 6), components, samples


def classify_page(profile: Dict[str, Any]) -> str:
    """按结构指标分流，文字页提到“照片/印章”不会仅凭关键词误报。"""
    chars = int(profile.get("chars") or 0)
    img_count = int(profile.get("img_count") or 0)
    img_cov = float(profile.get("img_cov") or 0)
    red_components = profile.get("red_components") or []
    drawings = int(profile.get("drawings") or 0)
    if chars == 0 and (img_cov >= 0.8 or img_count > 0):
        return "FULL_PAGE_IMAGE"
    if chars == 0:
        return "VISUAL_DEFERRED"
    if img_count > 0 or red_components or drawings > 20:
        return "TEXT_PLUS_OBJECTS"
    if int(profile.get("lines") or 0) >= 8 and float(profile.get("short_ratio") or 0) > 0.45:
        return "TABLE_OR_FORM"
    return "TEXT"


def _page_profile(page: Any, *, page_index: int, dpi: int) -> Dict[str, Any]:
    text = _page_text(page)
    lines, average, short_ratio = _line_metrics(text)
    img_count, img_cov = _image_coverage(page)
    red_pct, red_components, samples = _render_red_stats(page, dpi=dpi)
    try:
        drawings = len(page.get_drawings())
    except Exception:
        drawings = 0
    try:
        rect = page.rect
        page_size = {"width": round(float(rect.width), 3), "height": round(float(rect.height), 3)}
    except Exception:
        page_size = {"width": 0, "height": 0}
    page_hash = hashlib.sha256(samples or text.encode("utf-8")).hexdigest()
    profile = {
        "schema": "openlawyer.page_profile.v1",
        "page_index": int(page_index),
        "page_number": int(page_index) + 1,
        "page_size": page_size,
        "chars": len(text.strip()),
        "lines": len(lines),
        "avg_line_len": round(average, 2),
        "short_ratio": round(short_ratio, 4),
        "img_count": img_count,
        "img_cov": round(img_cov, 4),
        "red_pct": red_pct,
        "drawings": drawings,
        "red_components": red_components,
        "page_sha256": page_hash,
        "available": True,
    }
    profile["page_kind"] = classify_page(profile)
    profile["route"] = profile["page_kind"]
    profile["confidence"] = 0.95 if profile["page_kind"] in ("TEXT", "FULL_PAGE_IMAGE") else 0.75
    return profile


def probe_page(
    pdf_path: Any,
    page_index: int = 0,
    *,
    page_number: Optional[int] = None,
    dpi: int = 60,
) -> Dict[str, Any]:
    """探测单页；支持 0-based ``page_index`` 与 1-based ``page_number``。"""
    if fitz is None:
        return {
            "schema": "openlawyer.page_profile.v1",
            "available": False,
            "page_kind": "UNAVAILABLE",
            "route": "UNAVAILABLE",
            "confidence": 0.0,
            "note": "pymupdf 未安装；跳过结构探针，不伪报页型。",
        }
    index = int(page_number) - 1 if page_number is not None else int(page_index)
    try:
        document = fitz.open(str(Path(pdf_path).expanduser()))
    except Exception as exc:
        return {
            "schema": "openlawyer.page_profile.v1",
            "available": False,
            "page_kind": "UNAVAILABLE",
            "route": "UNAVAILABLE",
            "confidence": 0.0,
            "error": str(exc)[:300],
        }
    try:
        if index < 0 or index >= document.page_count:
            raise IndexError("page index out of range: {}".format(index))
        return _page_profile(document[index], page_index=index, dpi=dpi)
    finally:
        document.close()


def probe_pdf(pdf_path: Any, *, dpi: int = 60, max_pages: Optional[int] = None) -> Dict[str, Any]:
    """探测整份 PDF；返回 pages 列表，单页失败不影响其它页。"""
    if fitz is None:
        return {"schema": "openlawyer.page_profiles.v1", "available": False, "pages": [],
                "note": "pymupdf 未安装；跳过结构探针。"}
    try:
        document = fitz.open(str(Path(pdf_path).expanduser()))
    except Exception as exc:
        return {"schema": "openlawyer.page_profiles.v1", "available": False, "pages": [], "error": str(exc)[:300]}
    pages: List[Dict[str, Any]] = []
    try:
        limit = min(document.page_count, int(max_pages)) if max_pages is not None else document.page_count
        for index in range(limit):
            try:
                pages.append(_page_profile(document[index], page_index=index, dpi=dpi))
            except Exception as exc:
                pages.append({"schema": "openlawyer.page_profile.v1", "page_index": index,
                              "page_number": index + 1, "available": False,
                              "page_kind": "UNAVAILABLE", "route": "UNAVAILABLE",
                              "error": str(exc)[:200]})
    finally:
        document.close()
    return {
        "schema": "openlawyer.page_profiles.v1",
        "available": True,
        "page_count": len(pages),
        "pages": pages,
    }


def build_page_profile(page: Any, *, page_index: int = 0, dpi: int = 60) -> Dict[str, Any]:
    """内部/测试入口：对已打开的 pymupdf page 生成 profile。"""
    return _page_profile(page, page_index=page_index, dpi=dpi)


def page_profile(pdf_path: Any, page_index: int = 0, *, page_number: Optional[int] = None, dpi: int = 60) -> Dict[str, Any]:
    return probe_page(pdf_path, page_index, page_number=page_number, dpi=dpi)


def write_page_profile(pdf_path: Any, out_path: Any, *, dpi: int = 60, max_pages: Optional[int] = None) -> Dict[str, Any]:
    import json
    result = probe_pdf(pdf_path, dpi=dpi, max_pages=max_pages)
    target = Path(out_path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    result["written_to"] = str(target)
    return result


# 兼容不同宿主的命名习惯；三者都是同一实现。
page_probe = probe_page
route_page = classify_page


class PageProbe:
    """轻量门面，便于宿主按对象方式调用。"""

    def __init__(self, pdf_path: Any, *, dpi: int = 60) -> None:
        self.pdf_path = Path(pdf_path).expanduser()
        self.dpi = dpi

    def page(self, page_index: int = 0, *, page_number: Optional[int] = None) -> Dict[str, Any]:
        return probe_page(self.pdf_path, page_index, page_number=page_number, dpi=self.dpi)

    def all(self, *, max_pages: Optional[int] = None) -> Dict[str, Any]:
        return probe_pdf(self.pdf_path, dpi=self.dpi, max_pages=max_pages)
