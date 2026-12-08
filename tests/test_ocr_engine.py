# -*- coding: utf-8 -*-
"""OCR 引擎的离线路由、微信气泡与 MODE_A 核图卡测试。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from openlawyer.docx_builder import docx_text  # noqa: E402
from openlawyer.ocr_engine import (  # noqa: E402
    OcrEngine,
    MODE_A_ZERO_CLOUD_IMAGE,
    OcrError,
    extract_pages,
    generate_manual_review_card,
    ocr_doctor,
    reconstruct_chat_bubbles,
)


class TestOcrEngine(unittest.TestCase):
    def test_chat_bubbles_left_right_and_system_time(self):
        boxes = [
            {"text": "对方这一笔钱什么时候还", "bbox": [0.06, 0.25, 0.34, 0.05], "confidence": 0.92},
            {"text": "12:30", "bbox": [0.46, 0.05, 0.08, 0.03], "confidence": 0.99},
            {"text": "我明天转给你", "bbox": [0.62, 0.18, 0.30, 0.05], "confidence": 0.95},
        ]
        lines = reconstruct_chat_bubbles(boxes, 1.0)
        by_text = {item["text"]: item for item in lines}
        self.assertEqual(by_text["对方这一笔钱什么时候还"]["label"], "[对方]")
        self.assertEqual(by_text["我明天转给你"]["label"], "[我方]")
        self.assertEqual(by_text["12:30"]["label"], "[系统时间]")
        self.assertEqual(lines[0]["text"], "12:30")
        self.assertTrue(all(": " in item["line"] for item in lines))

    def test_manual_review_card_contains_volume_page_and_questions(self):
        pages = [
            {
                "logical_vol": "卷1（上）",
                "pdf_page": 7,
                "original_filename": "合成辨认卷.pdf",
                "risk_flags": ["辨认照片", "印章"],
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "本地人工肉眼核图卡片.docx"
            result = generate_manual_review_card(pages, out, case_name="虚构测试案")
            self.assertEqual(result["count"], 1)
            text = docx_text(out)
            self.assertIn("卷1（上）", text)
            self.assertIn("7", text)
            self.assertIn("合成辨认卷.pdf", text)
            self.assertIn("辨认照片", text)
            self.assertIn("已核对", text)

    def test_ocr_doctor_lists_all_local_layers(self):
        report = ocr_doctor()
        names = {item["name"] for item in report["backends"]}
        self.assertTrue({"native_text_pymupdf", "native_text_pdfkit_swift", "swiftpdf",
                         "mac_vision_swift", "rapidocr_onnxruntime", "windows_media_ocr"} <= names)
        self.assertTrue(report["mode_a_zero_cloud"])
        self.assertIn("best_ocr_backend", report)

    def test_extract_pages_refuses_without_intake(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            source.mkdir()
            # 即使目录里没有 PDF，也必须先因免责声明门禁失败，而不是先读文件。
            with self.assertRaises(OcrError):
                extract_pages(source, out_path=Path(tmp) / "pages.json")

    def test_mode_a_generates_card_for_red_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "red.pdf"
            pdf.write_bytes(b"%PDF-1.4\n% synthetic placeholder\n")
            engine = OcrEngine(visual_mode=MODE_A_ZERO_CLOUD_IMAGE)
            engine._native_pages = lambda _path: {  # type: ignore[method-assign]
                1: {"pdf_page": 1, "text": "辨认照片及印章页", "width": 595, "height": 842,
                    "backend": "native_text_pymupdf"}
            }
            engine._ocr_pages = lambda _path, _pages: {  # type: ignore[method-assign]
                "backend": "mac_vision",
                "pages": [{"pdf_page": 1, "text": "辨认照片及印章页", "boxes": [],
                           "width": 595, "height": 842}],
            }
            card = Path(tmp) / "卡片.docx"
            result = engine.extract(pdf, out_path=Path(tmp) / "pages.json", cards_docx=card)
            self.assertEqual(result["red_count"], 1)
            self.assertEqual(result["manual_card"]["count"], 1)
            self.assertTrue(card.is_file())

    def test_short_native_text_falls_back_to_ocr(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "short.pdf"
            pdf.write_bytes(b"%PDF-1.4\n% synthetic placeholder\n")
            engine = OcrEngine()
            engine._native_pages = lambda _path: {  # type: ignore[method-assign]
                1: {"pdf_page": 1, "text": "短", "width": 595, "height": 842,
                    "backend": "native_text_pymupdf"}
            }
            engine._ocr_pages = lambda _path, _pages: {  # type: ignore[method-assign]
                "backend": "fake_ocr",
                "pages": [{"pdf_page": 1, "text": "这是 OCR 识别出来的较长文本。", "boxes": [],
                           "width": 595, "height": 842}],
            }
            result = engine.extract(pdf, out_path=Path(tmp) / "pages.json", pages=[1])
            page = result["pages"][0]
            self.assertEqual(page["text_source"], "ocr")
            self.assertEqual(page["ocr_backend"], "fake_ocr")

    def test_native_text_route_skips_ocr(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "clean.pdf"
            pdf.write_bytes(b"%PDF-1.4\n% synthetic placeholder\n")
            engine = OcrEngine(force_backend="mac_vision")
            engine._native_pages = lambda _path: {  # type: ignore[method-assign]
                1: {"pdf_page": 1, "text": "这是一段足够长的原生文字层测试文本，" * 3,
                    "width": 595, "height": 842, "backend": "native_text_pymupdf"}
            }

            def must_not_run(*_args, **_kwargs):
                raise AssertionError("原生文字层足够时不应调用 OCR")

            engine._ocr_pages = must_not_run  # type: ignore[method-assign]
            result = engine.extract(pdf, out_path=Path(tmp) / "pages.json", pages=[1])
            self.assertEqual(result["pages"][0]["text_source"], "native_text")
            self.assertEqual(result["pages"][0]["ocr_backend"], "native_text_pymupdf")


if __name__ == "__main__":
    unittest.main()
