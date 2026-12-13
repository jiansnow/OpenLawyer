# -*- coding: utf-8 -*-
"""V0.7 第 1 批：Excel/Word 原位修补 + M0 多跳检索修复。"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
import xml.etree.ElementTree as ET

from openlawyer import cli
from openlawyer.checklist_audit import audit_checklist, list_checklists
from openlawyer.delivery_naming import DeliveryManifest
from openlawyer.docx_builder import build_document, docx_text, patch_docx
from openlawyer.electronic_records import ingest_electronic_file
from openlawyer.evidence_search import (
    _tokenize,
    build_entity_graph,
    multi_hop_trace,
    search_evidence,
)
from openlawyer.excel_exporter import (
    export_workbook,
    patch_workbook,
    read_workbook_headers,
)
from openlawyer.ledger_engine import (
    assert_l2_complete,
    build_l2_chunks,
    plan_l1_dispute_mapreduce,
    plan_volume_distillation,
    write_l2,
    write_l2_distilled_md,
)
from openlawyer.mcp_server import ToolError, _mask_page, tool_deliver_package, tool_search_evidence, tool_validate_and_reconcile_ledgers
from openlawyer.masker import Masker, MappingVault
from openlawyer.page_probe import probe_page, probe_pdf


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _criminal_row(row_id: str = "R001") -> dict:
    return {
        "编号": row_id,
        "卷册": "卷1",
        "PDF页码": "4",
        "卷内页码": "4",
        "姓名": "陈某",
        "笔录性质": "讯问笔录",
        "表头第几次": "第1次",
        "综合推定第几次": "第1次",
        "日期与起止时间": "2024-01-01 09:00-10:00",
        "讯问/询问地点": "虚构办案区",
        "办案人及记录人": "李警官、王警官",
        "核心供述要点": "【主观明知：否（称仅负责发货）｜首次】不知情。",
        "关键原话直引": "「我只负责发货」",
        "与前次变化/翻供": "首次",
        "矛盾与排非形式瑕疵": "无",
        "有利/不利": "有利",
    }


def _make_criminal_xlsx(path: Path, rows=None) -> None:
    data = {
        "case_name": "虚构原位修补测试",
        "case_type": "criminal",
        "volumes": [{
            "logical_vol": "卷1",
            "original_filename": "虚构卷.pdf",
            "pdf_pages": 20,
            "inner_pages": 20,
            "front_offset": 0,
        }],
        "sheets": {"3 讯问与询问笔录": list(rows or [_criminal_row()])},
    }
    export_workbook("criminal", data, path)


def _inject_custom_xlsx_members(path: Path) -> None:
    """模拟律师手加列、列宽和批注部件；修补后必须原样保留。"""
    with zipfile.ZipFile(path) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    target = None
    for name in entries:
        if not name.startswith("xl/worksheets/sheet") or not name.endswith(".xml"):
            continue
        root = ET.fromstring(entries[name])
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        for row in root.findall(".//m:row", ns):
            if str(row.get("r")) != "3":
                continue
            values = "".join(node.text or "" for node in row.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t"))
            if "编号" in values:
                target = (name, root)
                break
        if target:
            break
    if target is None:
        raise AssertionError("找不到样式 A 第 3 行")
    name, root = target
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    sheet_data = root.find("{}sheetData".format(ns))
    header = next(row for row in sheet_data.findall("{}row".format(ns)) if row.get("r") == "3")
    cell = ET.SubElement(header, "{}c".format(ns))
    cell.set("r", "Q3")
    cell.set("t", "inlineStr")
    inline = ET.SubElement(cell, "{}is".format(ns))
    ET.SubElement(inline, "{}t".format(ns)).text = "用户自加列"
    cols = root.find("{}cols".format(ns))
    if cols is not None:
        col = ET.SubElement(cols, "{}col".format(ns))
        col.set("min", "17")
        col.set("max", "17")
        col.set("width", "42")
        col.set("customWidth", "1")
    entries[name] = ET.tostring(root, encoding="UTF-8", xml_declaration=True)
    entries["xl/comments1.xml"] = b"<?xml version=\"1.0\"?><comments xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\"><authors><author>tester</author></authors><commentList/></comments>"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for member, data in entries.items():
            archive.writestr(member, data)


def _make_docx(path: Path) -> None:
    spec = {
        "title": "虚构文书",
        "signature_required": False,
        "sections": [{
            "heading": "一、事实",
            "paragraphs": [
                "第一段",
                "旧金额：100元",
                "删除我",
                {"type": "table", "headers": ["项目", "内容"], "rows": [["金额", "旧值"]]},
            ],
        }],
    }
    build_document(spec, path)


def _inject_docx_member(path: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    entries["word/comments.xml"] = b"<?xml version=\"1.0\"?><w:comments xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\"/>"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for member, data in entries.items():
            archive.writestr(member, data)


class TestPatchExcelAndDocx(unittest.TestCase):
    def test_excel_set_append_highlight_preserve_custom_format_and_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.xlsx"
            _make_criminal_xlsx(source, [_criminal_row("R001"), _criminal_row("R002")])
            _inject_custom_xlsx_members(source)
            source_hash = _sha(source)
            out = root / "out.xlsx"
            result = patch_workbook(source, [
                {"sheet": "3 讯问与询问笔录", "op": "set_cell",
                 "row_match": {"编号": "R001"}, "column": "核心供述要点",
                 "value": "【主观明知：是（改口承认）｜改口】新内容"},
                {"sheet": "3 讯问与询问笔录", "op": "append_row", "row": {
                    "编号": "R003", "卷册": "卷1", "PDF页码": "6", "卷内页码": "6",
                    "姓名": "周某", "笔录性质": "询问笔录", "表头第几次": "第1次",
                    "综合推定第几次": "第1次", "日期与起止时间": "2024-01-02 09:00-10:00",
                    "讯问/询问地点": "虚构办案区", "办案人及记录人": "赵警官、钱警官",
                    "核心供述要点": "【主观明知：部分承认｜稳定】部分知情。",
                    "关键原话直引": "「我听罗某说过」", "与前次变化/翻供": "稳定",
                    "矛盾与排非形式瑕疵": "无", "有利/不利": "不利", "用户自加列": "自定义值",
                }},
                {"sheet": "3 讯问与询问笔录", "op": "highlight_row", "row_match": {"编号": "R001"}},
            ], out)
            self.assertTrue(result["ok"])
            self.assertEqual(_sha(source), source_hash, "patch_workbook 不得覆盖原文件")
            info = read_workbook_headers(out)
            sheet = next(item for item in info["sheets"] if item["name"] == "3 讯问与询问笔录")
            self.assertIn("用户自加列", sheet["headers"])
            self.assertIn("用户自加列", [value for row in sheet["rows"] for value in row])
            self.assertTrue(any("自定义值" in value for row in sheet["rows"] for value in row))
            with zipfile.ZipFile(out) as archive:
                self.assertIn("xl/comments1.xml", archive.namelist())
                sheet_xml = b"".join(archive.read(name) for name in archive.namelist() if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"))
                self.assertIn(b'width="42"', sheet_xml)
                styles = archive.read("xl/styles.xml")
                self.assertIn(b"FFFFFF00", styles)

    def test_excel_delete_row_shifts_and_keeps_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.xlsx"
            _make_criminal_xlsx(source, [_criminal_row("R001"), _criminal_row("R002")])
            source_hash = _sha(source)
            out = root / "out.xlsx"
            patch_workbook(source, [{
                "sheet": "3 讯问与询问笔录", "op": "delete_row",
                "row_match": {"编号": "R001"},
            }], out)
            self.assertEqual(_sha(source), source_hash)
            info = read_workbook_headers(out)
            sheet = next(item for item in info["sheets"] if item["name"] == "3 讯问与询问笔录")
            self.assertEqual(sheet["headers"][0], "编号")
            values = [value for row in sheet["rows"][3:] for value in row]
            self.assertNotIn("R001", values)
            self.assertIn("R002", values)

    def test_docx_patch_run_replace_insert_table_and_delete_preserve_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.docx"
            _make_docx(source)
            _inject_docx_member(source)
            source_hash = _sha(source)
            out = root / "out.docx"
            result = patch_docx(source, [
                {"op": "replace_text", "find": "旧金额", "replace": "新金额（==重点==）"},
                {"op": "insert_after", "anchor_text": "第一段", "text": "新增段落==黄=="},
                {"op": "set_table_cell", "table_index": 0, "row_index": 1, "col_index": 1, "value": "新值"},
                {"op": "delete_paragraph", "match_text": "删除我"},
            ], out)
            self.assertTrue(result["ok"])
            self.assertEqual(_sha(source), source_hash, "patch_docx 不得覆盖原文件")
            text = docx_text(out)
            self.assertIn("新金额", text)
            self.assertNotIn("旧金额", text)
            self.assertIn("新增段落黄", text)
            self.assertIn("新值", text)
            self.assertNotIn("删除我", text)
            self.assertIn("第一段", text)
            with zipfile.ZipFile(out) as archive:
                self.assertIn("word/comments.xml", archive.namelist())
                document = archive.read("word/document.xml")
                self.assertIn(b"w:highlight", document)
                self.assertIn("w:val=\"yellow\"".encode(), document)

    def test_cli_patch_excel_and_patch_docx(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_xlsx = root / "source.xlsx"
            _make_criminal_xlsx(source_xlsx)
            patches_xlsx = root / "patches.json"
            patches_xlsx.write_text(json.dumps([{
                "sheet": "3 讯问与询问笔录", "op": "set_cell",
                "cell": "L4", "value": "【主观明知：是｜改口】CLI 修改",
            }], ensure_ascii=False), encoding="utf-8")
            out_xlsx = root / "out.xlsx"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["patch-excel", "--source", str(source_xlsx), "--patches", str(patches_xlsx), "--out", str(out_xlsx)]), 0)
            self.assertTrue(out_xlsx.is_file())
            source_docx = root / "source.docx"
            _make_docx(source_docx)
            patches_docx = root / "patches_docx.json"
            patches_docx.write_text(json.dumps([{
                "op": "replace_text", "find": "旧金额", "replace": "CLI 新金额",
            }], ensure_ascii=False), encoding="utf-8")
            out_docx = root / "out.docx"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["patch-docx", "--source", str(source_docx), "--patches", str(patches_docx), "--out", str(out_docx)]), 0)
            self.assertIn("CLI 新金额", docx_text(out_docx))

    def test_mcp_deliver_patch_versions_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            case = root / "case"
            case.mkdir()
            (case / "intake.json").write_text(json.dumps({
                "privacy_disclaimer_acknowledged": True,
                "privacy_disclaimer_acknowledged_at": "2026-12-12T00:00:00+08:00",
                "visual_privacy_mode": "MODE_A_ZERO_CLOUD_IMAGE",
                "case_type": "criminal",
            }), encoding="utf-8")
            source = case / "03_deliverables_restored" / "20261212 测试台账_V1.xlsx"
            source.parent.mkdir(parents=True)
            _make_criminal_xlsx(source)
            source_hash = _sha(source)
            with mock.patch.dict(os.environ, {"OPENLAWYER_HOME": str(home)}):
                result = tool_deliver_package({
                    "case_dir": str(case),
                    "edit_mode": "patch",
                    "source_file": source.name,
                    "patches": [{
                        "sheet": "3 讯问与询问笔录", "op": "set_cell",
                        "row_match": {"编号": "R001"},
                        "column": "核心供述要点",
                        "value": "【主观明知：是｜改口】MCP 原位修改",
                    }],
                })
            self.assertTrue(result["ok"])
            self.assertIn("_V2.xlsx", result["saved_filenames_masked"][0])
            self.assertEqual(_sha(source), source_hash)
            manifest = DeliveryManifest(case)
            self.assertEqual(manifest.current_version("测试台账"), 2)


class TestP02Retrieval(unittest.TestCase):
    def _make_case(self) -> Path:
        root = Path(tempfile.mkdtemp(prefix="ol-v07-search-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "01_ledger_db").mkdir()
        (root / "intake.json").write_text(json.dumps({
            "privacy_disclaimer_acknowledged": True,
            "privacy_disclaimer_acknowledged_at": "2026-12-12T00:00:00+08:00",
            "visual_privacy_mode": "MODE_A_ZERO_CLOUD_IMAGE",
            "case_type": "civil",
        }), encoding="utf-8")
        (root / "persons.json").write_text(json.dumps({
            "罗某": {"type": "person", "aliases": ["老罗"]},
        }, ensure_ascii=False), encoding="utf-8")
        return root

    def _chunks(self, root: Path, rows, *, evidence_types=None):
        pages = []
        for index, text in enumerate(rows, start=1):
            pages.append({
                "logical_vol": "卷1",
                "original_filename": "虚构卷.pdf",
                "pdf_page": index,
                "inner_page": index,
                "text": text,
                "evidence_type": (evidence_types or ["书证"] * len(rows))[index - 1],
            })
        chunks = build_l2_chunks(pages)
        write_l2(root / "01_ledger_db" / "l2_chunks.jsonl", chunks)
        build_entity_graph(chunks, case_dir=root)
        return chunks

    def test_chinese_tokenizer_and_natural_language_terms(self):
        terms = _tokenize("谁向实际控制人转账30万元")
        for term in ("实际控制人", "转账", "30", "万元"):
            self.assertIn(term, terms)
        self.assertNotIn("谁向实际控制人转账", terms)

    def test_two_hop_path_is_not_cut_by_global_visited(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._chunks(root, [
                "【人AAAAAA】向【人BBBBBB】转账30万元",
                "【人BBBBBB】是【人CCCCCC】的实际控制人",
                "【人CCCCCC】与【人AAAAAA】签订合同",
            ], evidence_types=["书证", "证人证言", "合同"])
            graph = json.loads((root / "01_ledger_db" / "entity_graph.json").read_text(encoding="utf-8"))
            trace = multi_hop_trace(graph, ["【人AAAAAA】"], max_hops=4)
            self.assertGreaterEqual(trace["path_count"], 2)
            self.assertTrue(any(path["hops"] >= 2 for path in trace["paths"]))
            self.assertTrue(any(len(path["chunk_ids"]) >= 2 for path in trace["paths"] if path["hops"] >= 2))

    def test_natural_language_query_hits_and_merges_hop_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._chunks(root, [
                "【人AAAAAA】向【人BBBBBB】转账30万元",
                "【人BBBBBB】是【人CCCCCC】的实际控制人，负责审批转账",
                "【人CCCCCC】与【人AAAAAA】签订合同",
            ], evidence_types=["书证", "证人证言", "合同"])
            result = search_evidence(root, "谁向实际控制人转账30万元", max_hops=4)
            self.assertGreater(result["hit_count"], 0)
            self.assertIn("实际控制人", result["expanded_terms"])
            self.assertIn("转账", result["expanded_terms"])
            self.assertGreater(result["multi_hop_trace"]["path_count"], 0)
            self.assertTrue(any(hit.get("source") == "multi_hop" for hit in result["hits"]) or result["multi_hop_trace"]["paths"])

    def test_mcp_query_masks_true_name_and_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            case = self._make_case()
            with mock.patch.dict(os.environ, {"OPENLAWYER_HOME": str(root / "home")}):
                from openlawyer.mcp_server import _make_masker
                masker = _make_masker(case)
                code = masker.mask_text("罗某")
                self._chunks(case, [code + " 向实际控制人转账30万元"], evidence_types=["书证"])
                result = tool_search_evidence({"case_dir": str(case), "query": "老罗", "limit": 10})
            self.assertTrue(result["hit_count"] > 0, result)
            self.assertEqual(result["query_masked"], code)
            self.assertTrue(any(code in str(hit.get("snippet") or "") for hit in result["hits"]))

    def test_electronic_sqlite_hits_are_merged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            case = self._make_case()
            vault = MappingVault.create(root / "x.lawmap", "test-passphrase")
            masker = Masker(vault, persons_table={"罗某": {"type": "person", "aliases": ["老罗"]}})
            source = root / "电1（虚构手机）.csv"
            source.write_text("序号,机主,内容\n1,罗某,转账30万元给供应商\n", encoding="utf-8")
            ingest_electronic_file(source, masker, case, keywords=["转账"])
            result = search_evidence(case, "转账", include_electronic=True)
            self.assertTrue(result["electronic_hits"])
            self.assertTrue(any(hit.get("source") == "electronic" for hit in result["hits"]))


class TestP03DistillationAndBarrier(unittest.TestCase):
    def _pages(self, count: int, chars: int = 100):
        return [
            {"logical_vol": "卷1", "pdf_page": index, "inner_page": index,
             "text": "x" * chars, "evidence_type": "书证"}
            for index in range(1, count + 1)
        ]

    def test_plan_single_task_and_120_page_split(self):
        single = plan_volume_distillation(
            {"volumes": [{"logical_vol": "卷1", "pdf_pages": 30}]},
            self._pages(30, 1000),
        )
        self.assertEqual(single["task_count"], 1)
        self.assertEqual(single["tasks"][0]["task_id"], "DISTILL-卷1")
        self.assertEqual(single["tasks"][0]["pdf_page_start"], 1)
        self.assertEqual(single["tasks"][0]["pdf_page_end"], 30)
        split = plan_volume_distillation(
            {"volumes": [{"logical_vol": "卷1", "pdf_pages": 120}]},
            self._pages(120, 100),
        )
        self.assertEqual(split["task_count"], 3)
        ranges = [(item["pdf_page_start"], item["pdf_page_end"]) for item in split["tasks"]]
        self.assertEqual(ranges, [(1, 50), (51, 100), (101, 120)])
        self.assertTrue(all(item["unit_ids"] for item in split["tasks"]))
        self.assertEqual(split["units"][0]["unit_id"], "U001")

    def test_write_l2_distilled_and_barrier(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp)
            plan = plan_volume_distillation(
                {"volumes": [{"logical_vol": "卷1", "pdf_pages": 2}]},
                self._pages(2, 20),
            )
            (case / "01_ledger_db").mkdir()
            (case / "01_ledger_db" / "distillation_plan.json").write_text(
                json.dumps(plan, ensure_ascii=False), encoding="utf-8"
            )
            self.assertFalse(assert_l2_complete(case)["ok"])
            task = plan["tasks"][0]
            result = write_l2_distilled_md(
                case, task["task_id"], "卷1", 1, 2,
                "[UNIT:U001 | 卷1 P1-2 | 书证 | 虚构事实]\n中性事实正文",
                unit_ids=task["unit_ids"],
            )
            self.assertTrue(result["ok"])
            self.assertTrue(result["header_card_ok"])
            self.assertTrue((case / "01_ledger_db" / "l2_distilled").is_dir())
            self.assertTrue(assert_l2_complete(case)["ok"])

    def test_no_plan_is_historical_compatible(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = assert_l2_complete(Path(tmp))
            self.assertTrue(result["ok"])
            self.assertTrue(result["skipped"])

    def test_l1_dispute_direct_and_map_reduce(self):
        direct = plan_l1_dispute_mapreduce("C01", "合同诈骗", [{"text_masked": "x" * 5000}])
        self.assertEqual(direct["mode"], "DIRECT")
        mapped = plan_l1_dispute_mapreduce("C01", "合同诈骗", [{"text_masked": "x" * 13000}])
        self.assertEqual(mapped["mode"], "MAP_REDUCE")
        self.assertTrue(mapped["map_batches"])
        self.assertTrue(all(item["chars"] <= 10000 for item in mapped["map_batches"]))
        self.assertTrue(mapped["reduce_step"]["output_hint"].startswith("L1_C01"))
        self.assertTrue(all("L1_C01-" in item["output_hint"] for item in mapped["map_batches"]))

    def test_validate_adds_checklist_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            case = root / "case"
            case.mkdir()
            (case / "01_ledger_db").mkdir()
            (case / "intake.json").write_text(json.dumps({
                "privacy_disclaimer_acknowledged": True,
                "privacy_disclaimer_acknowledged_at": "2026-12-12T00:00:00+08:00",
                "visual_privacy_mode": "MODE_A_ZERO_CLOUD_IMAGE",
                "case_type": "civil",
            }), encoding="utf-8")
            chunks = build_l2_chunks([{
                "logical_vol": "卷1", "original_filename": "虚构卷.pdf", "pdf_page": 1, "inner_page": 1,
                "text": "合同签订后存在虚假陈述、非法占有目的与损失", "evidence_type": "书证",
            }])
            write_l2(case / "01_ledger_db" / "l2_chunks.jsonl", chunks)
            l0 = (
                "# L0 全局总账\n\n## 案件事实时间线\n\n| 日期 | 事实 |\n|---|---|\n| 2024-01-01 | 签约 |\n\n"
                "## 诉讼/办案程序时间线\n\n| 日期 | 程序 |\n|---|---|\n| 2024-02-01 | 立案 |\n\n"
                "## 证据缺口\n\n- 无\n"
            )
            with mock.patch.dict(os.environ, {"OPENLAWYER_HOME": str(root / "home")}):
                result = tool_validate_and_reconcile_ledgers({
                    "case_dir": str(case),
                    "l1_entries": [{
                        "name": "合同", "summary": "合同签订后虚假陈述、非法占有、损失",
                        "chunk_ids": [chunks[0]["chunk_id"]], "evidence_type": "书证",
                    }],
                    "l0_markdown": l0,
                    "excel_count": 1,
                    "write": False,
                    "cause_of_action": "合同诈骗罪",
                })
            self.assertTrue(result["checklist_coverage"]["ok"])
            self.assertGreater(result["checklist_coverage"]["coverage_rate"], 0)

    def test_validate_barrier_raises_when_plan_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            case = root / "case"
            case.mkdir()
            (case / "intake.json").write_text(json.dumps({
                "privacy_disclaimer_acknowledged": True,
                "privacy_disclaimer_acknowledged_at": "2026-12-12T00:00:00+08:00",
                "visual_privacy_mode": "MODE_A_ZERO_CLOUD_IMAGE",
                "case_type": "criminal",
            }), encoding="utf-8")
            plan = plan_volume_distillation(
                {"volumes": [{"logical_vol": "卷1", "pdf_pages": 2}]},
                self._pages(2, 20),
            )
            (case / "01_ledger_db").mkdir()
            (case / "01_ledger_db" / "distillation_plan.json").write_text(
                json.dumps(plan, ensure_ascii=False), encoding="utf-8"
            )
            with mock.patch.dict(os.environ, {"OPENLAWYER_HOME": str(root / "home")}):
                with self.assertRaises(ToolError) as ctx:
                    tool_validate_and_reconcile_ledgers({"case_dir": str(case)})
            self.assertEqual(ctx.exception.code, "L2_DISTILLATION_INCOMPLETE")


class TestP11PageProbeAndLineBoxes(unittest.TestCase):
    def test_mask_page_keeps_line_boxes_without_character_offsets(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = MappingVault.create(Path(tmp) / "x.lawmap", "test-passphrase")
            masker = Masker(vault, persons_table=[{"name": "罗某", "aliases": ["老罗"]}])
            page = {
                "logical_vol": "卷1",
                "original_filename": "虚构卷.pdf",
                "pdf_page": 1,
                "inner_page": 1,
                "text": "罗某向实际控制人转账30万元",
                "ocr_boxes": [
                    {"line_id": "L001", "bbox": [0.1, 0.2, 0.3, 0.04], "text": "罗某向实际控制人转账30万元", "confidence": 0.93, "offset": 0},
                    {"line_id": "L002", "bbox": [0.1, 0.3, 0.2, 0.04], "text": "签字：老罗"},
                ],
            }
            masked = _mask_page(masker, page)
            self.assertEqual([item["line_id"] for item in masked["ocr_boxes"]], ["L001", "L002"])
            self.assertEqual(masked["ocr_boxes"][0]["bbox"], [0.1, 0.2, 0.3, 0.04])
            self.assertNotIn("offset", masked["ocr_boxes"][0])
            self.assertNotIn("罗某", masked["ocr_boxes"][0]["text_masked"])
            self.assertIn("【人", masked["ocr_boxes"][0]["text_masked"])

    def test_page_probe_text_full_image_and_red_candidate(self):
        try:
            import fitz
        except Exception:
            self.skipTest("pymupdf not installed")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text_pdf = root / "text.pdf"
            doc = fitz.open()
            page = doc.new_page()
            page.insert_text((72, 72), "纯文字页面，正文提到照片、印章、签名，但不应凭关键词误报")
            doc.save(text_pdf)
            doc.close()
            text_profile = probe_page(text_pdf)
            self.assertEqual(text_profile["page_kind"], "TEXT")
            self.assertTrue(probe_pdf(text_pdf)["page_count"] >= 1)

            image_pdf = root / "image.pdf"
            doc = fitz.open()
            page = doc.new_page()
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 200))
            pix.clear_with(180)
            page.insert_image(page.rect, pixmap=pix)
            doc.save(image_pdf)
            doc.close()
            self.assertEqual(probe_page(image_pdf)["page_kind"], "FULL_PAGE_IMAGE")

            red_pdf = root / "red.pdf"
            doc = fitz.open()
            page = doc.new_page()
            page.insert_text((72, 72), "签名：")
            page.draw_rect(fitz.Rect(100, 200, 160, 240), color=(1, 0, 0), fill=(1, 0, 0))
            doc.save(red_pdf)
            doc.close()
            red_profile = probe_page(red_pdf)
            self.assertEqual(red_profile["page_kind"], "TEXT_PLUS_OBJECTS")
            self.assertTrue(red_profile["red_components"])
            for component in red_profile["red_components"]:
                self.assertEqual(component["kind"], "red_mark_candidate")
                self.assertIsNone(component["verified_by"])


class TestP12ChecklistAudit(unittest.TestCase):
    def test_eight_checklists_and_coverage(self):
        self.assertGreaterEqual(len(list_checklists()), 8)
        entries = [
            {"name": "合同", "summary": "虚构合同签订并约定履行，存在虚假陈述与非法占有目的，造成损失"},
            {"name": "流水", "summary": "转账流水显示资金进入个人账户，未归还"},
        ]
        result = audit_checklist("合同诈骗罪", entries)
        self.assertTrue(result["ok"])
        self.assertGreater(result["coverage_rate"], 0)
        self.assertTrue(result["covered_elements"])
        self.assertTrue(result["uncovered_elements"] is not None)
        unknown = audit_checklist("不存在的虚构案由", entries)
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["reason"], "UNKNOWN_CHECKLIST")

    def test_checklist_audit_does_not_write_case_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp)
            before = {item.name for item in case.iterdir()}
            audit_checklist("民间借贷纠纷", [{"summary": "借款转账流水"}])
            after = {item.name for item in case.iterdir()}
            self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
