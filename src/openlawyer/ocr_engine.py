# -*- coding: utf-8 -*-
"""全平台离线 OCR 引擎（``ocr_engine.py``）

四层路由
--------
0. 原生文字层：优先 ``pymupdf``；macOS 无 ``pymupdf`` 时用内置 Swift PDFKit。
   有效字符 >= 30 且无强制核图标记时直接采用，跳过 OCR。
1. macOS：优先 ``~/.hermes/tools/swiftpdf/ocrboxes``（或 ``SWIFTPDF_DIR``）；
   不存在时调用内置 ``ocr_backends/mac_vision.swift``，用 ``swiftc -O`` 编译缓存。
2. Windows / Linux / 老款 Mac：``pymupdf`` 渲染 + ``rapidocr_onnxruntime``
   （PyPI wheel 内置 15MB PP-OCRv4 模型，运行时 0 次联网），并支持微信气泡还原。
3. Windows 10/11 零 pip 兜底：``ocr_backends/win_ocr.ps1`` 调系统 ``Windows.Media.Ocr``。

所有后端都在本机运行；``MODE_A_ZERO_CLOUD_IMAGE`` 下不会上传任何原图，
RED 页（辨认照片/印章/骑缝章/手写涂改/低置信度）只生成本地人工核图卡。
"""

from __future__ import annotations

import datetime as _dt
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .volume_scanner import vol_sort_key

__all__ = [
    "OcrError",
    "OcrBackendUnavailable",
    "OcrEngine",
    "OcrPage",
    "extract_pages",
    "ocr_doctor",
    "reconstruct_chat_bubbles",
    "generate_manual_review_card",
    "detect_ocr_chaos",
    "detect_prior_visual",
    "IMAGE_SUFFIXES",
    "PRIMARY_LANGUAGES",
    "MODE_A_ZERO_CLOUD_IMAGE",
]

PRIMARY_LANGUAGES = ["zh-Hans", "zh-Hant", "yue-Hans", "en-US"]
NATIVE_MIN_EFFECTIVE_CHARS = 30
DEFAULT_DPI = 200
MODE_A_ZERO_CLOUD_IMAGE = "MODE_A_ZERO_CLOUD_IMAGE"

RISK_MARKERS = (
    "辨认照片",
    "辨认",
    "印章",
    "骑缝章",
    "手写",
    "涂改",
    "签名",
    "捺印",
    "照片页",
    "低置信度",
)
CHAT_HINTS = ("微信", "聊天", "截图", "wechat", "chat")
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")
PRIOR_VISUAL_CATEGORIES = (
    ("辨认照片及签字页", ("辨认", "照片", "签字", "指认")),
    ("现场勘验/物损伤情图", ("现场", "勘验", "伤情", "物损", "照片")),
    ("手写借条/涂改页", ("借条", "手写", "涂改", "收条")),
    ("公章/骑缝章叠压页", ("公章", "印章", "骑缝章", "盖章")),
    ("复杂微信转账状态/群聊截图", ("微信", "转账", "群聊", "聊天", "截图")),
    ("票据背书/手写快递单", ("票据", "背书", "快递", "运单")),
    ("独立图片文件", ("图片", "独立图片")),
)

_CN_PAGE_RE = re.compile(
    r"^\s*(?:第\s*\d+\s*页(?:\s*[/／]?\s*共\s*\d+\s*页)?|[-—]\s*\d+\s*[-—]|\d{1,4})\s*$"
)
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_TIME_RE = re.compile(r"^\s*(?:\d{1,2}:\d{2}(?::\d{2})?|\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}.*)\s*$")


class OcrError(RuntimeError):
    """OCR 顶层可预期错误。"""


class OcrBackendUnavailable(OcrError):
    """当前机器没有可用的指定 OCR 后端。"""


class OcrPage(dict):
    """页面结果的字典别名，方便类型提示；序列化仍是普通 dict。"""


def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _temp_path(prefix: str, suffix: str) -> Path:
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=suffix)
    os.close(fd)
    return Path(path)


def _expand(path: Any) -> Path:
    return Path(str(path)).expanduser().resolve()


def _spec_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _fitz_module():
    """延迟导入 pymupdf/fitz，避免没有依赖时模块本身导入失败。"""
    for name in ("pymupdf", "fitz"):
        try:
            return __import__(name)
        except ImportError:
            continue
    return None


def _effective_chars(text: str) -> int:
    count = 0
    for char in text or "":
        if "\u3400" <= char <= "\u9fff" or char.isascii() and char.isalnum():
            count += 1
        elif char.isalpha() or char.isdigit():
            count += 1
    return count


def _looks_like_chat(filename: str, text: str = "") -> bool:
    haystack = "{} {}".format(filename or "", (text or "")[:400]).lower()
    return any(hint.lower() in haystack for hint in CHAT_HINTS)


def _risk_flags(text: str, filename: str = "") -> List[str]:
    haystack = "{} {}".format(filename or "", text or "")
    return [marker for marker in RISK_MARKERS if marker in haystack]


def _bbox_from_points(points: Sequence[Any]) -> Optional[List[float]]:
    """把 RapidOCR 的四点多边形转成 [x1,y1,x2,y2]。"""
    xs: List[float] = []
    ys: List[float] = []
    for point in points or []:
        if isinstance(point, (list, tuple)) and len(point) >= 2:
            try:
                xs.append(float(point[0]))
                ys.append(float(point[1]))
            except (TypeError, ValueError):
                continue
    if not xs or not ys:
        return None
    return [min(xs), min(ys), max(xs), max(ys)]


def _normalize_bbox(bbox: Sequence[Any], width: float, height: float) -> Optional[List[float]]:
    """统一为左上角原点的 [x, y, w, h] 归一化坐标。"""
    if not bbox or len(bbox) < 4 or width <= 0 or height <= 0:
        return None
    try:
        x1, y1, x2, y2 = [float(value) for value in bbox[:4]]
    except (TypeError, ValueError):
        return None
    if x2 <= 1.0 and y2 <= 1.0 and x1 <= 1.0 and y1 <= 1.0:
        return [round(x1, 6), round(y1, 6), round(max(0.0, x2 - x1), 6), round(max(0.0, y2 - y1), 6)]
    x = x1 / width
    y = y1 / height
    return [
        round(max(0.0, min(1.0, x)), 6),
        round(max(0.0, min(1.0, y)), 6),
        round(max(0.0, min(1.0, (x2 - x1) / width)), 6),
        round(max(0.0, min(1.0, (y2 - y1) / height)), 6),
    ]


def _sort_boxes(boxes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    def key(item: Dict[str, Any]):
        bbox = item.get("bbox") or [0, 0, 0, 0]
        try:
            return (round(float(bbox[1]), 3), round(float(bbox[0]), 3))
        except (TypeError, ValueError, IndexError):
            return (0.0, 0.0)

    return sorted([dict(item) for item in boxes], key=key)


def _clean_native_text(text: str) -> str:
    """清洗页眉/水印/页码行，不改变正文顺序。"""
    normalized = unicodedata.normalize("NFC", text or "").replace("\u00a0", " ")
    lines: List[str] = []
    for raw in normalized.splitlines():
        line = re.sub(r"[ \t]+", " ", raw).strip()
        if not line:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        if _CN_PAGE_RE.match(line):
            continue
        # 常见扫描水印：单独一行“扫描全能王”“仅供内部使用”
        if line in ("扫描全能王", "CS 扫描全能王", "仅供内部使用", "内部资料"):
            continue
        lines.append(line)
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines).strip()


def _remove_repeated_margins(pages: Sequence[Dict[str, Any]]) -> None:
    """去掉重复率过高的首/末行（页眉、律所名、案件名水印）。"""
    if len(pages) < 3:
        return
    for position in ("first", "last"):
        candidates: Dict[str, int] = {}
        for page in pages:
            lines = [line.strip() for line in (page.get("text") or "").splitlines() if line.strip()]
            if not lines:
                continue
            line = lines[0] if position == "first" else lines[-1]
            if 2 <= len(line) <= 60:
                candidates[line] = candidates.get(line, 0) + 1
        threshold = max(2, int(math.ceil(len(pages) * 0.6)))
        repeated = {line for line, count in candidates.items() if count >= threshold}
        if not repeated:
            continue
        for page in pages:
            lines = (page.get("text") or "").splitlines()
            if len([v for v in lines if v.strip()]) <= 1:
                continue
            if position == "first" and lines and lines[0].strip() in repeated:
                page["text"] = "\n".join(lines[1:]).strip()
            elif position == "last" and lines and lines[-1].strip() in repeated:
                page["text"] = "\n".join(lines[:-1]).strip()


def _page_spec(pages: Optional[Iterable[int]]) -> Optional[str]:
    if not pages:
        return None
    values = sorted({int(page) for page in pages if int(page) > 0})
    if not values:
        return None
    groups: List[str] = []
    start = previous = values[0]
    for value in values[1:]:
        if value == previous + 1:
            previous = value
            continue
        groups.append(str(start) if start == previous else "{}-{}".format(start, previous))
        start = previous = value
    groups.append(str(start) if start == previous else "{}-{}".format(start, previous))
    return ",".join(groups)


class OcrEngine:
    """四层离线 OCR 路由。"""

    def __init__(
        self,
        *,
        intake: Any = None,
        volume_map: Any = None,
        swiftpdf_dir: Any = None,
        cache_dir: Any = None,
        dpi: int = DEFAULT_DPI,
        visual_mode: Optional[str] = None,
        force_backend: Optional[str] = None,
    ):
        self.intake = intake
        self.volume_map = volume_map
        self.dpi = int(dpi or DEFAULT_DPI)
        self.cache_dir = Path(cache_dir).expanduser() if cache_dir else Path(
            os.environ.get("OPENLAWYER_CACHE_DIR", "~/.cache/openlawyer")
        ).expanduser()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.swiftpdf_dir = (
            Path(swiftpdf_dir).expanduser()
            if swiftpdf_dir
            else Path(os.environ.get("SWIFTPDF_DIR", "~/.hermes/tools/swiftpdf")).expanduser()
        )
        self.visual_mode = visual_mode or self._mode_from_intake(intake)
        self.force_backend = force_backend
        self.notes: List[str] = []

    @staticmethod
    def _mode_from_intake(intake: Any) -> Optional[str]:
        if isinstance(intake, dict):
            return intake.get("visual_privacy_mode")
        if intake:
            try:
                payload = json.loads(Path(str(intake)).expanduser().read_text(encoding="utf-8"))
                return payload.get("visual_privacy_mode")
            except (OSError, json.JSONDecodeError):
                return None
        return None

    # -- 后端探测 -------------------------------------------------------
    def _swiftpdf_tool(self, *names: str) -> Optional[Path]:
        for name in names:
            candidate = self.swiftpdf_dir / name
            if candidate.is_file() and os.access(str(candidate), os.X_OK):
                return candidate
        return None

    def _mac_vision_source(self) -> Path:
        return Path(__file__).resolve().parent / "ocr_backends" / "mac_vision.swift"

    def _win_ocr_script(self) -> Path:
        return Path(__file__).resolve().parent / "ocr_backends" / "win_ocr.ps1"

    def doctor(self) -> Dict[str, Any]:
        fitz = _fitz_module()
        pymupdf_available = fitz is not None
        mac = sys.platform == "darwin"
        windows = sys.platform.startswith("win")
        swiftpdf_boxes = self._swiftpdf_tool("ocrboxes")
        swiftpdf_text = self._swiftpdf_tool("pdfocr", "pdftext")
        mac_swift = mac and Path("/usr/bin/swift").is_file() and self._mac_vision_source().is_file()
        rapidocr = _spec_available("rapidocr_onnxruntime")
        win_ps = windows and bool(shutil.which("powershell") or shutil.which("pwsh"))
        backends = [
            {
                "layer": 0,
                "name": "native_text_pymupdf",
                "available": pymupdf_available,
                "detail": "pymupdf/fitz 原生文字层直抽" if pymupdf_available else "未安装 pymupdf",
            },
            {
                "layer": 0,
                "name": "native_text_pdfkit_swift",
                "available": mac_swift,
                "detail": "内置 Swift PDFKit 文字层直抽" if mac_swift else "非 macOS 或缺少 /usr/bin/swift",
            },
            {
                "layer": 1,
                "name": "swiftpdf",
                "available": bool(swiftpdf_boxes or swiftpdf_text),
                "detail": str(swiftpdf_boxes or swiftpdf_text or "未发现 swiftpdf"),
            },
            {
                "layer": 1,
                "name": "mac_vision_swift",
                "available": mac_swift,
                "detail": "内置 mac_vision.swift（PDFKit + Vision，编译缓存）" if mac_swift else "不可用",
            },
            {
                "layer": 2,
                "name": "rapidocr_onnxruntime",
                "available": pymupdf_available and rapidocr,
                "detail": "pymupdf + RapidOCR（离线 PP-OCRv4）" if (pymupdf_available and rapidocr)
                else "缺少 pymupdf 或 rapidocr_onnxruntime",
            },
            {
                "layer": 3,
                "name": "windows_media_ocr",
                "available": win_ps,
                "detail": "Windows.Media.Ocr 零 pip 兜底" if win_ps else "仅 Windows 可用",
            },
        ]
        if mac:
            preferred = ["swiftpdf", "mac_vision_swift", "rapidocr_onnxruntime"]
        elif windows:
            preferred = ["rapidocr_onnxruntime", "windows_media_ocr"]
        else:
            preferred = ["rapidocr_onnxruntime"]
        best = next((name for name in preferred if any(
            item["name"] == name and item["available"] for item in backends
        )), None)
        return {
            "schema": "openlawyer.ocr_doctor.v1",
            "checked_at": _now_iso(),
            "platform": sys.platform,
            "python": sys.version.split()[0],
            "native_text_available": pymupdf_available or mac_swift,
            "best_ocr_backend": best,
            "backends": backends,
            "mode_a_zero_cloud": True,
            "note": "所有后端都在本机运行；RapidOCR 的 onnx 模型已在 wheel 内，不需要在线下载。",
        }

    def _backend_order(self) -> List[str]:
        if self.force_backend:
            return [self.force_backend]
        if sys.platform == "darwin":
            if self._swiftpdf_tool("ocrboxes", "pdfocr"):
                return ["mac_vision", "swiftpdf", "rapidocr"]
            return ["mac_vision", "rapidocr"]
        if sys.platform.startswith("win"):
            return ["rapidocr", "windows_ocr"]
        return ["rapidocr"]

    # -- 进程调用 -------------------------------------------------------
    @staticmethod
    def _run(command: Sequence[str], *, timeout: int = 300) -> subprocess.CompletedProcess:
        try:
            result = subprocess.run(
                [str(item) for item in command],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise OcrError("OCR 子进程失败: {}".format(exc)) from exc
        if result.returncode != 0:
            raise OcrError(
                "OCR 子进程返回 {}: {}\n{}".format(
                    result.returncode, " ".join(str(item) for item in command[:2]), (result.stderr or "")[:1200]
                )
            )
        return result

    def _swift_binary(self) -> Optional[Path]:
        source = self._mac_vision_source()
        if not source.is_file():
            return None
        binary = self.cache_dir / "bin" / "mac_vision_ocr"
        binary.parent.mkdir(parents=True, exist_ok=True)
        if binary.is_file() and binary.stat().st_mtime >= source.stat().st_mtime:
            return binary
        swiftc = shutil.which("swiftc") or "/usr/bin/swiftc"
        if not Path(swiftc).exists():
            return None
        temp = binary.with_name(binary.name + ".tmp.{}".format(os.getpid()))
        try:
            result = subprocess.run(
                [swiftc, "-O", str(source), "-o", str(temp)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=240,
            )
            if result.returncode != 0:
                self.notes.append("swiftc 编译失败，退回 /usr/bin/swift 解释执行：{}".format(
                    (result.stderr or "")[:500]
                ))
                return None
            os.chmod(str(temp), 0o755)
            os.replace(str(temp), str(binary))
            return binary
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.notes.append("swiftc 编译异常：{}".format(exc))
            return None
        finally:
            if temp.exists():
                try:
                    temp.unlink()
                except OSError:
                    pass

    def _run_mac_vision(
        self,
        pdf_path: Path,
        *,
        pages: Optional[Iterable[int]] = None,
        text_only: bool = False,
    ) -> Dict[str, Any]:
        source = self._mac_vision_source()
        if not source.is_file():
            raise OcrBackendUnavailable("内置 mac_vision.swift 不存在")
        binary = self._swift_binary()
        output = _temp_path("openopenlawyer_macvision_", ".json")
        try:
            command: List[str] = []
            if binary is not None:
                command.append(str(binary))
            else:
                command.extend(["/usr/bin/swift", str(source)])
            command.extend(["--input", str(pdf_path), "--output", str(output), "--dpi", str(self.dpi)])
            page_spec = _page_spec(pages)
            if page_spec:
                command.extend(["--pages", page_spec])
            if text_only:
                command.append("--text-only")
            self._run(command, timeout=360)
            payload = json.loads(output.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or not isinstance(payload.get("pages"), list):
                raise OcrError("mac_vision 返回结构不是合法 JSON pages")
            return payload
        except json.JSONDecodeError as exc:
            raise OcrError("mac_vision 返回非 JSON: {}".format(exc)) from exc
        finally:
            try:
                output.unlink()
            except OSError:
                pass

    def _run_swiftpdf(self, pdf_path: Path, pages: Optional[Iterable[int]] = None) -> Dict[str, Any]:
        boxes_tool = self._swiftpdf_tool("ocrboxes")
        if boxes_tool:
            output = _temp_path("openopenlawyer_swiftpdf_", ".jsonl")
            try:
                command = [str(boxes_tool), str(pdf_path), str(output), "--dpi", str(self.dpi)]
                if pages:
                    values = sorted({int(page) for page in pages})
                    command.extend(["--start", str(values[0]), "--end", str(values[-1])])
                self._run(command, timeout=360)
                records: Dict[int, Dict[str, Any]] = {}
                for line in output.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    item = json.loads(line)
                    page_no = int(item.get("page"))
                    width = float(item.get("w") or 0)
                    height = float(item.get("h") or 0)
                    boxes: List[Dict[str, Any]] = []
                    for line_item in item.get("lines") or []:
                        bbox = line_item.get("b")
                        normalized = _normalize_bbox(
                            [bbox[0] / width, bbox[1] / height, bbox[2] / width, bbox[3] / height]
                            if bbox and width and height else bbox,
                            1.0,
                            1.0,
                        ) if bbox and width and height else None
                        # PDFKit/ocrboxes 的 y 轴原点在左下，转为左上原点
                        if normalized:
                            normalized[1] = round(max(0.0, 1.0 - normalized[1] - normalized[3]), 6)
                        boxes.append({
                            "text": str(line_item.get("t") or ""),
                            "confidence": None,
                            "bbox": normalized,
                        })
                    boxes = _sort_boxes([box for box in boxes if box["text"]])
                    records[page_no] = {
                        "pdf_page": page_no,
                        "text": "\n".join(box["text"] for box in boxes),
                        "boxes": boxes,
                        "width": width,
                        "height": height,
                    }
                return {"backend": "swiftpdf", "pages": list(records.values())}
            finally:
                try:
                    output.unlink()
                except OSError:
                    pass
        text_tool = self._swiftpdf_tool("pdfocr")
        if not text_tool:
            raise OcrBackendUnavailable("swiftpdf 目录里没有 ocrboxes/pdfocr")
        output = _temp_path("openopenlawyer_pdfocr_", ".txt")
        try:
            command = [str(text_tool), str(pdf_path), str(output)]
            self._run(command, timeout=360)
            text = output.read_text(encoding="utf-8", errors="replace")
            pages: List[Dict[str, Any]] = []
            chunks = re.split(r"\n?===== page (\d+) =====\n?", text)
            for index in range(1, len(chunks), 2):
                page_no = int(chunks[index])
                page_text = chunks[index + 1].strip() if index + 1 < len(chunks) else ""
                pages.append({"pdf_page": page_no, "text": page_text, "boxes": [], "width": 0, "height": 0})
            return {"backend": "swiftpdf", "pages": pages}
        finally:
            try:
                output.unlink()
            except OSError:
                pass

    def _render_pages(self, pdf_path: Path, pages: Sequence[int], tempdir: Path) -> Dict[int, Tuple[Path, int, int]]:
        fitz = _fitz_module()
        rendered: Dict[int, Tuple[Path, int, int]] = {}
        if fitz is not None:
            document = fitz.open(str(pdf_path))
            try:
                for page_no in pages:
                    if page_no < 1 or page_no > document.page_count:
                        continue
                    page = document.load_page(page_no - 1)
                    pixmap = page.get_pixmap(dpi=self.dpi, alpha=False)
                    png = tempdir / "page_{:04d}.png".format(page_no)
                    pixmap.save(str(png))
                    rendered[page_no] = (png, pixmap.width, pixmap.height)
            finally:
                document.close()
            return rendered
        pdftoppm = shutil.which("pdftoppm")
        if not pdftoppm:
            raise OcrBackendUnavailable("第 2/3 层需要 pymupdf 或 pdftoppm 渲染 PDF")
        prefix = tempdir / "page"
        command = [pdftoppm, "-png", "-r", str(self.dpi)]
        if pages:
            command.extend(["-f", str(min(pages)), "-l", str(max(pages))])
        command.extend([str(pdf_path), str(prefix)])
        self._run(command, timeout=360)
        for png in sorted(tempdir.glob("page*.png")):
            match = re.search(r"(\d+)$", png.stem)
            if not match:
                continue
            page_no = int(match.group(1))
            if page_no in pages:
                # pdftoppm 输出数字不定长；用 PIL 不可依赖，退化为 page 序号
                rendered[page_no] = (png, 0, 0)
        return rendered

    def _run_rapidocr(self, pdf_path: Path, pages: Sequence[int]) -> Dict[str, Any]:
        if not _spec_available("rapidocr_onnxruntime") or _fitz_module() is None:
            raise OcrBackendUnavailable("需要 pymupdf + rapidocr_onnxruntime；请运行 scripts/install_ocr_cn.*")
        from rapidocr_onnxruntime import RapidOCR  # type: ignore

        engine = RapidOCR()
        result_pages: List[Dict[str, Any]] = []
        for page_no in pages:
            with tempfile.TemporaryDirectory(prefix="openlawyer_render_") as work:
                rendered = self._render_pages(pdf_path, [page_no], Path(work))
                if page_no not in rendered:
                    continue
                png, width, height = rendered[page_no]
                if not width or not height:
                    fitz = _fitz_module()
                    if fitz is not None:
                        with fitz.open(str(pdf_path)) as document:
                            page = document.load_page(page_no - 1)
                            width, height = page.rect.width, page.rect.height
                raw, _elapsed = engine(str(png))
                boxes: List[Dict[str, Any]] = []
                for item in raw or []:
                    if not isinstance(item, (list, tuple)) or len(item) < 2:
                        continue
                    points, text = item[0], str(item[1])
                    score = float(item[2]) if len(item) > 2 and item[2] is not None else None
                    bbox = _bbox_from_points(points) if points else None
                    normalized = _normalize_bbox(bbox, width, height) if bbox else None
                    if normalized:
                        boxes.append({"text": text, "confidence": score, "bbox": normalized})
                boxes = _sort_boxes(boxes)
                result_pages.append({
                    "pdf_page": page_no,
                    "text": "\n".join(box["text"] for box in boxes),
                    "boxes": boxes,
                    "width": width,
                    "height": height,
                })
        return {"backend": "rapidocr_onnxruntime", "pages": result_pages}

    def _run_windows_ocr(self, pdf_path: Path, pages: Sequence[int]) -> Dict[str, Any]:
        if not sys.platform.startswith("win"):
            raise OcrBackendUnavailable("Windows.Media.Ocr 仅在 Windows 可用")
        powershell = shutil.which("powershell") or shutil.which("pwsh")
        if not powershell:
            raise OcrBackendUnavailable("找不到 PowerShell")
        script = self._win_ocr_script()
        if not script.is_file():
            raise OcrBackendUnavailable("缺少 ocr_backends/win_ocr.ps1")
        result_pages: List[Dict[str, Any]] = []
        for page_no in pages:
            with tempfile.TemporaryDirectory(prefix="openlawyer_render_") as work:
                rendered = self._render_pages(pdf_path, [page_no], Path(work))
                if page_no not in rendered:
                    continue
                png, width, height = rendered[page_no]
                output = _temp_path("openopenlawyer_winocr_", ".json")
                try:
                    self._run([
                        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", str(script), "-ImagePath", str(png), "-OutputPath", str(output),
                    ], timeout=180)
                    payload = json.loads(output.read_text(encoding="utf-8"))
                    boxes: List[Dict[str, Any]] = []
                    for item in payload.get("lines") or []:
                        bbox = item.get("bbox")
                        normalized = _normalize_bbox(bbox, width, height) if bbox else None
                        boxes.append({
                            "text": str(item.get("text") or ""),
                            "confidence": item.get("confidence"),
                            "bbox": normalized,
                        })
                    boxes = _sort_boxes([box for box in boxes if box["text"]])
                    result_pages.append({
                        "pdf_page": page_no,
                        "text": payload.get("text") or "\n".join(box["text"] for box in boxes),
                        "boxes": boxes,
                        "width": width,
                        "height": height,
                    })
                finally:
                    try:
                        output.unlink()
                    except OSError:
                        pass
        return {
            "backend": "windows_media_ocr",
            "pages": result_pages,
            "warning": "当前使用 Windows 系统基础 OCR，建议双击运行 scripts/install_ocr_cn.bat（清华镜像 5 秒安装高精度 RapidOCR 引擎）",
        }

    def _ocr_pages(self, pdf_path: Path, pages: Sequence[int]) -> Dict[str, Any]:
        errors: List[str] = []
        for backend in self._backend_order():
            try:
                if backend == "swiftpdf":
                    return self._run_swiftpdf(pdf_path, pages)
                if backend == "mac_vision":
                    return self._run_mac_vision(pdf_path, pages=pages)
                if backend == "rapidocr":
                    return self._run_rapidocr(pdf_path, pages)
                if backend in ("windows_ocr", "win_ocr"):
                    return self._run_windows_ocr(pdf_path, pages)
                raise OcrBackendUnavailable("未知 OCR 后端: {}".format(backend))
            except (OcrError, OcrBackendUnavailable, ImportError, OSError) as exc:
                errors.append("{}: {}".format(backend, exc))
        raise OcrBackendUnavailable("；".join(errors) or "没有可用 OCR 后端")

    # -- 原生文字 -------------------------------------------------------
    def _native_pages(self, pdf_path: Path) -> Dict[int, Dict[str, Any]]:
        fitz = _fitz_module()
        if fitz is not None:
            pages: Dict[int, Dict[str, Any]] = {}
            try:
                document = fitz.open(str(pdf_path))
                try:
                    for index in range(document.page_count):
                        page = document.load_page(index)
                        raw = page.get_text("text") or ""
                        pages[index + 1] = {
                            "pdf_page": index + 1,
                            "text": _clean_native_text(raw),
                            "width": float(page.rect.width),
                            "height": float(page.rect.height),
                            "backend": "native_text_pymupdf",
                        }
                finally:
                    document.close()
            except Exception:
                # 加密/损坏/对象流异常：交给 Swift 或 OCR 层，不把整个文件判死。
                pages = {}
            if pages:
                _remove_repeated_margins(list(pages.values()))
                return pages
        if sys.platform == "darwin":
            try:
                payload = self._run_mac_vision(pdf_path, text_only=True)
                pages = {}
                for item in payload.get("pages") or []:
                    pages[int(item["pdf_page"])] = {
                        "pdf_page": int(item["pdf_page"]),
                        "text": _clean_native_text(item.get("text") or ""),
                        "width": float(item.get("width") or 0),
                        "height": float(item.get("height") or 0),
                        "backend": "native_text_pdfkit_swift",
                    }
                _remove_repeated_margins(list(pages.values()))
                return pages
            except OcrError:
                pass
        return {}

    # -- 主流程 ---------------------------------------------------------
    def _load_volume_map(self) -> Dict[str, Dict[str, Any]]:
        payload = self.volume_map
        if isinstance(payload, (str, os.PathLike)):
            path = Path(str(payload)).expanduser()
            if path.is_file():
                payload = json.loads(path.read_text(encoding="utf-8"))
        mapping: Dict[str, Dict[str, Any]] = {}
        if isinstance(payload, dict):
            for item in payload.get("volumes") or []:
                if not isinstance(item, dict):
                    continue
                filename = str(item.get("original_filename") or "")
                if filename:
                    mapping[filename] = item
                    mapping[Path(filename).stem] = item
        return mapping

    def _volume_for(self, pdf_path: Path, mapping: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        info = mapping.get(pdf_path.name) or mapping.get(pdf_path.stem)
        if info:
            return info
        # 无 volume_map 时用文件名里的卷号兜底，绝不假设只有一卷
        match = re.search(r"卷\s*([0-9一二三四五六七八九十]+)", pdf_path.stem)
        if match:
            logical = "卷{}".format(match.group(1))
        else:
            special = re.search(r"(电\s*[0-9]{1,3}(?:[（(][^）)]+[）)])?|补\s*[0-9]{1,3}|对方证\s*[0-9]{1,3}|法调\s*[0-9]{1,3})", pdf_path.stem)
            logical = special.group(1).replace(" ", "") if special else "卷1"
        return {
            "logical_vol": logical,
            "original_filename": pdf_path.name,
            "front_offset": 0,
            "pdf_pages": None,
        }

    def extract(
        self,
        input_path: Any,
        *,
        out_path: Any = None,
        cards_docx: Any = None,
        pages: Optional[Iterable[int]] = None,
        force_ocr: bool = False,
        chat_screenshot: Optional[bool] = None,
    ) -> Dict[str, Any]:
        paths = _collect_pdfs(input_path)
        image_paths = _collect_images(input_path)
        if not paths and not image_paths:
            raise OcrError("没有找到 PDF 或图片：{}".format(input_path))
        mapping = self._load_volume_map()
        all_pages: List[Dict[str, Any]] = []
        red_pages: List[Dict[str, Any]] = []
        backends_used: List[str] = []
        for pdf_path in paths:
            volume = self._volume_for(pdf_path, mapping)
            logical_vol = str(volume.get("logical_vol") or "卷1")
            offset = int(volume.get("front_offset") or 0)
            native = self._native_pages(pdf_path)
            page_numbers = sorted({int(item) for item in (pages or [])}) or sorted(native.keys())
            payload: Dict[str, Any] = {}
            initial_ocr: Dict[int, Dict[str, Any]] = {}
            if not page_numbers:
                # 没有原生文字层且不知道页数时，让 OCR 后端全量返回
                payload = self._ocr_pages(pdf_path, [])
                initial_ocr = {int(item["pdf_page"]): item for item in payload.get("pages") or []}
                page_numbers = sorted(initial_ocr.keys())
                backends_used.append(str(payload.get("backend") or ""))
            ocr_needed: List[int] = []
            for page_no in page_numbers:
                native_page = native.get(page_no, {})
                text = native_page.get("text") or ""
                flags = _risk_flags(text, pdf_path.name)
                if force_ocr or not text or _effective_chars(text) < NATIVE_MIN_EFFECTIVE_CHARS or flags:
                    ocr_needed.append(page_no)
            ocr_result: Dict[int, Dict[str, Any]] = dict(initial_ocr)
            # 若初始 OCR 已经覆盖全部页，不重复 OCR；否则只补需要 OCR 的页
            missing_ocr = [page_no for page_no in ocr_needed if page_no not in ocr_result]
            if missing_ocr:
                try:
                    payload = self._ocr_pages(pdf_path, missing_ocr)
                except OcrBackendUnavailable:
                    payload = {"backend":"unavailable", "pages":[], "warning":"本机OCR不可用，相关页须核图"}
                backends_used.append(str(payload.get("backend") or ""))
                ocr_result.update({int(item["pdf_page"]): item for item in payload.get("pages") or []})
                warning = payload.get("warning")
                if warning:
                    self.notes.append(warning)
            for page_no in page_numbers:
                native_page = native.get(page_no, {})
                ocr_page = ocr_result.get(page_no, {})
                if (not force_ocr and native_page.get("text")
                        and _effective_chars(native_page["text"]) >= NATIVE_MIN_EFFECTIVE_CHARS
                        and not _risk_flags(native_page["text"], pdf_path.name)):
                    text = native_page["text"]
                    boxes = []
                    backend = native_page.get("backend") or "native_text"
                    source = "native_text"
                else:
                    text = ocr_page.get("text") or native_page.get("text") or ""
                    boxes = _sort_boxes(ocr_page.get("boxes") or [])
                    backend = ocr_page.get("backend") or payload_backend(payload)
                    source = "ocr"
                flags = _risk_flags(text, pdf_path.name)
                confidence_values = [
                    float(box["confidence"]) for box in boxes
                    if box.get("confidence") is not None
                ]
                avg_confidence = (
                    sum(confidence_values) / len(confidence_values) if confidence_values else None
                )
                low_confidence = avg_confidence is not None and avg_confidence < 0.55
                if low_confidence:
                    flags.append("低置信度")
                prior_visual = detect_prior_visual(pdf_path.name, text)
                if prior_visual:
                    flags.extend(prior_visual)
                chaos = detect_ocr_chaos(
                    text,
                    avg_confidence=avg_confidence,
                    low_confidence_ratio=None,
                    boxes=boxes,
                )
                if chaos.get("chaos"):
                    flags.append("OCR混乱")
                is_chat = _looks_like_chat(pdf_path.name, text) if chat_screenshot is None else bool(chat_screenshot)
                chat_lines: List[Dict[str, Any]] = []
                if is_chat and boxes:
                    chat_lines = reconstruct_chat_bubbles(
                        boxes,
                        float(ocr_page.get("width") or native_page.get("width") or 1),
                    )
                    if chat_lines:
                        text = "\n".join(item["line"] for item in chat_lines)
                visual_flag = "RED" if flags else ("GREEN" if source == "native_text" else "YELLOW")
                page = {
                    "logical_vol": logical_vol,
                    "original_filename": pdf_path.name,
                    "pdf_page": int(page_no),
                    "inner_page": int(page_no) + offset,
                    "text": text,
                    "text_source": "native_fallback" if source=="ocr" and not ocr_page.get("text") and text else source,
                    "ocr_status": ("not_run" if source=="native_text" else "ok" if ocr_page.get("text")
                                   else "empty" if ocr_page and not ocr_page.get("recognition_failed") else "failed"),
                    "ocr_backend": backend,
                    "ocr_boxes": boxes,
                    "ocr_confidence": round(avg_confidence, 4) if avg_confidence is not None else None,
                    "visual_flag": visual_flag,
                    "risk_flags": sorted(set(flags)),
                    "is_chat_screenshot": is_chat,
                    "chat_lines": chat_lines,
                    "page_width": float(ocr_page.get("width") or native_page.get("width") or 0),
                    "page_height": float(ocr_page.get("height") or native_page.get("height") or 0),
                    "prior_visual": prior_visual,
                    "ocr_chaos": chaos,
                }
                all_pages.append(page)
                if visual_flag == "RED":
                    red_pages.append(page)
        for image_path in image_paths:
            volume = self._volume_for(image_path, mapping)
            logical_vol = str(volume.get("logical_vol") or "电1")
            page = {
                "logical_vol": logical_vol,
                "original_filename": image_path.name,
                "pdf_page": 1,
                "inner_page": 1,
                "text": "",
                "text_source": "image_pending_vision",
                "ocr_backend": "none",
                "ocr_boxes": [],
                "ocr_confidence": None,
                "visual_flag": "RED",
                "risk_flags": ["独立图片", "待视觉核验"],
                "is_chat_screenshot": False,
                "chat_lines": [],
                "page_width": 0,
                "page_height": 0,
                "local_image_path": str(image_path.resolve()),
                "ocr_chaos": {"chaos": True, "reasons": ["独立图片未 OCR"], "metrics": {}},
            }
            all_pages.append(page)
            red_pages.append(page)
        all_pages.sort(key=lambda item: (vol_sort_key(item["logical_vol"]), item["pdf_page"]))
        warnings = list(dict.fromkeys(self.notes))
        result = {
            "schema": "openlawyer.pages.v1",
            "generated_at": _now_iso(),
            "backend": ",".join(sorted({item for item in backends_used if item})) or "native_text",
            "page_count": len(all_pages),
            "red_count": len(red_pages),
            "warnings": warnings,
            "pages": all_pages,
        }
        if out_path:
            target = Path(out_path).expanduser()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            result["written_to"] = str(target)
        if self.visual_mode == MODE_A_ZERO_CLOUD_IMAGE and red_pages:
            card_path = Path(cards_docx).expanduser() if cards_docx else (
                Path(out_path).expanduser().parent / "本地人工肉眼核图卡片.docx"
                if out_path else Path("本地人工肉眼核图卡片.docx").resolve()
            )
            result["manual_card"] = generate_manual_review_card(red_pages, card_path)
        return result


def payload_backend(payload: Dict[str, Any]) -> str:
    return str(payload.get("backend") or "ocr")


def _collect_pdfs(input_path: Any) -> List[Path]:
    values = input_path if isinstance(input_path, (list, tuple, set)) else [input_path]
    files: List[Path] = []
    for value in values:
        path = Path(str(value)).expanduser()
        if path.is_dir():
            files.extend(sorted(
                item for item in path.rglob("*")
                if item.is_file() and not item.name.startswith((".", "~$")) and item.suffix.lower() == ".pdf"
            ))
        elif path.is_file() and not path.name.startswith((".", "~$")) and path.suffix.lower() == ".pdf":
            files.append(path)
    unique: List[Path] = []
    seen = set()
    for path in files:
        key = str(path.resolve())
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique



def detect_prior_visual(filename: str, text: str = "") -> List[str]:
    """7 类先验必看图证据；仅按文件名/OCR 文本给出待核线索，不自动下结论。"""
    haystack = "{} {}".format(filename or "", text or "")
    hits = [label for label, markers in PRIOR_VISUAL_CATEGORIES if any(marker in haystack for marker in markers)]
    return hits


def detect_ocr_chaos(
    text: str,
    *,
    avg_confidence: Optional[float] = None,
    low_confidence_ratio: Optional[float] = None,
    boxes: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """初轮 OCR 混乱检测（路径 B）。

    阈值固定：平均置信度 <0.78；低置信行 >25%；有效汉字 <15；单字碎行率
    >45%；异常符号噪点 >12%；金额数字周边残缺。返回命中项供 ingest 标 RED。
    """
    raw = str(text or "")
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    cjk = len(_CJK_RE.findall(raw))
    single_char_lines = sum(1 for line in lines if len(_CJK_RE.findall(line)) == 1)
    fragment_ratio = (single_char_lines / float(len(lines))) if lines else 1.0
    noise = len(re.findall(r"[�\x00-\x08\x0b\x0c\x0e-\x1f]", raw))
    symbol_noise = len(re.findall(r"[^\w\s\u3400-\u9fff，。；：！？、“”‘’（）《》【】—…·%％.,;:!?()\[\]{}<>/\\+\-*=#@&￥$]", raw))
    noise_ratio = (noise + symbol_noise) / float(max(1, len(raw)))
    if low_confidence_ratio is None:
        ratios = []
        for box in boxes or []:
            try:
                confidence = float(box.get("confidence"))
            except (TypeError, ValueError):
                continue
            ratios.append(1.0 if confidence < 0.60 else 0.0)
        low_confidence_ratio = (sum(ratios) / float(len(ratios))) if ratios else 0.0
    amount_broken = bool(re.search(r"(?:金额|借款|本金|利息|元)[^\n]{0,8}[-—_?]{1,}", raw))
    reasons: List[str] = []
    if avg_confidence is not None and float(avg_confidence) < 0.78:
        reasons.append("平均置信度<0.78")
    if float(low_confidence_ratio or 0.0) > 0.25:
        reasons.append("低置信度行>25%")
    if len(lines) and cjk < 15:
        reasons.append("有效汉字<15")
    if len(lines) >= 3 and fragment_ratio > 0.45:
        reasons.append("单字碎行率>45%")
    if noise_ratio > 0.12:
        reasons.append("异常符号噪点>12%")
    if amount_broken:
        reasons.append("金额数字周边残缺")
    return {
        "chaos": bool(reasons),
        "reasons": reasons,
        "metrics": {
            "cjk_chars": cjk,
            "line_count": len(lines),
            "single_char_line_ratio": round(fragment_ratio, 4),
            "avg_confidence": avg_confidence,
            "low_confidence_ratio": round(float(low_confidence_ratio or 0.0), 4),
            "noise_ratio": round(noise_ratio, 4),
        },
        "note": "只作为待看/核验触发器，不替代人工或视觉模型判断。",
    }




def _collect_images(input_path: Any) -> List[Path]:
    values = input_path if isinstance(input_path, (list, tuple, set)) else [input_path]
    files: List[Path] = []
    for value in values:
        path = Path(str(value)).expanduser()
        if path.is_dir():
            files.extend(sorted(
                item for item in path.rglob("*")
                if item.is_file() and not item.name.startswith((".", "~$")) and item.suffix.lower() in IMAGE_SUFFIXES
            ))
        elif path.is_file() and not path.name.startswith((".", "~$")) and path.suffix.lower() in IMAGE_SUFFIXES:
            files.append(path)
    unique: List[Path] = []
    seen = set()
    for path in files:
        key = str(path.resolve())
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def reconstruct_chat_bubbles(
    ocr_boxes: Sequence[Dict[str, Any]],
    page_width: float,
    *,
    left_threshold: float = 0.42,
    right_threshold: float = 0.58,
) -> List[Dict[str, Any]]:
    """按文本框水平中心还原微信聊天气泡。

    ``ocr_boxes`` 的 ``bbox`` 统一为左上角原点的归一化 ``[x,y,w,h]``；
    兼容直接传像素坐标（给 ``page_width`` 即按页宽归一化）。
    返回按 y 轴从上到下排序的 ``speaker/label/line`` 列表。
    """
    prepared: List[Dict[str, Any]] = []
    for index, item in enumerate(ocr_boxes or []):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or item.get("t") or "").strip()
        if not text:
            continue
        bbox = item.get("bbox") or item.get("b") or item.get("box")
        if not bbox or len(bbox) < 4:
            continue
        try:
            x, y, w, h = [float(value) for value in bbox[:4]]
        except (TypeError, ValueError):
            continue
        if x > 1.0 or y > 1.0 or w > 1.0 or h > 1.0:
            if page_width and page_width > 0:
                x, w = x / page_width, w / page_width
                # 像素坐标的 y 无法在没有页高时归一化，保留相对顺序
                y = y / max(page_width, 1.0)
                h = h / max(page_width, 1.0)
        center = max(0.0, min(1.0, x + w / 2.0))
        if _TIME_RE.match(text) or (0.42 <= center <= 0.58 and len(text) <= 24):
            speaker = "系统时间"
            label = "[系统时间]"
        elif center < left_threshold:
            speaker = "对方"
            label = "[对方]"
        else:
            speaker = "我方"
            label = "[我方]"
        prepared.append({
            "text": text,
            "speaker": speaker,
            "label": label,
            "line": "{}: {}".format(label, text),
            "bbox": [round(x, 6), round(y, 6), round(w, 6), round(h, 6)],
            "confidence": item.get("confidence"),
            "index": index,
        })
    prepared.sort(key=lambda item: (round(item["bbox"][1], 3), round(item["bbox"][0], 3)))
    return prepared


def generate_manual_review_card(
    red_pages: Sequence[Dict[str, Any]],
    out_path: Any,
    *,
    title: str = "本地人工肉眼核图卡片",
    case_name: str = "",
) -> Dict[str, Any]:
    """把 RED 页导出成本地人工核图卡（不调用任何云视觉）。"""
    pages = [page for page in red_pages if isinstance(page, dict)]
    if not pages:
        return {"path": None, "count": 0, "note": "没有 RED 页"}
    from .docx_builder import build_document  # 避免循环导入

    rows = []
    for page in pages:
        flags = "、".join(page.get("risk_flags") or []) or "低置信度/需人工复核"
        if any(marker in flags for marker in ("辨认", "照片")):
            question = "照片与本人是否一致？照片列表是否完整？有无办案人暗示或单人辨认？"
        elif any(marker in flags for marker in ("印章", "骑缝章")):
            question = "印章文字、骑缝章是否连续？有无压字、补盖、涂改？"
        elif any(marker in flags for marker in ("手写", "签名", "捺印", "涂改")):
            question = "手写字迹、签名、日期是否本人？有无涂改/添写/换页？"
        else:
            question = "逐字核对 OCR 文本与原图；数字、日期、姓名、金额是否一致？"
        rows.append([
            str(page.get("logical_vol") or ""),
            str(page.get("pdf_page") or ""),
            str(page.get("original_filename") or ""),
            flags,
            question,
            "□ 已核对",
        ])
    spec = {
        "title": title,
        "subtitle": case_name or "本地人工核图清单",
        "sections": [
            {"heading": "使用说明", "level": 1, "paragraphs": [
                "本卡片列出 OCR 引擎标记为 RED 的页面。该页原图不得上传任何云端视觉模型；请在本机逐页打开原件，按“核对问题”人工核验并勾选。"
            ]},
            {"heading": "人工核图清单", "level": 1, "paragraphs": [
                {"type": "table", "headers": ["卷册", "PDF页码", "原始文件名", "风险线索", "核对问题", "结果"],
                 "rows": rows, "widths": [900, 900, 2600, 1800, 3600, 1000]}
            ]},
        ],
        "signature_required": False,
        "auto_number": True,
    }
    result = build_document(spec, out_path)
    result["count"] = len(rows)
    result["pages"] = [
        {"logical_vol": page.get("logical_vol"), "pdf_page": page.get("pdf_page"),
         "original_filename": page.get("original_filename"), "risk_flags": page.get("risk_flags")}
        for page in pages
    ]
    return result


def _find_intake(input_path: Any) -> Optional[Path]:
    candidates: List[Path] = []
    values = input_path if isinstance(input_path, (list, tuple, set)) else [input_path]
    for value in values:
        path = Path(str(value)).expanduser()
        base = path if path.is_dir() else path.parent
        candidates.append(base / "intake.json")
        candidates.append(base.parent / "intake.json")
    candidates.append(Path.cwd() / "intake.json")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def extract_pages(
    input_path: Any,
    *,
    volume_map: Any = None,
    intake: Any = None,
    out_path: Any = None,
    cards_docx: Any = None,
    dpi: int = DEFAULT_DPI,
    force_backend: Optional[str] = None,
    force_ocr: bool = False,
    chat_screenshot: Optional[bool] = None,
) -> Dict[str, Any]:
    """CLI/库共用入口：先过免责门禁，再逐页原生取字或 OCR。"""
    from .privacy import model_mode

    intake_value = intake if intake is not None else _find_intake(input_path)
    if intake_value is None:
        raise OcrError("未找到 intake.json：必须先展示《重要隐私风险告知与免责声明》并取得确认")
    mode = model_mode(intake_value)
    engine = OcrEngine(
        intake=intake_value,
        volume_map=volume_map,
        dpi=dpi,
        visual_mode=mode,
        force_backend=force_backend,
    )
    return engine.extract(
        input_path,
        out_path=out_path,
        cards_docx=cards_docx,
        force_ocr=force_ocr,
        chat_screenshot=chat_screenshot,
    )


def ocr_doctor() -> Dict[str, Any]:
    return OcrEngine().doctor()
