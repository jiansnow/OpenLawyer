# -*- coding: utf-8 -*-
"""全流程核心单元测试（stdlib unittest，无网络、无真实案件数据）。"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET
import zipfile
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from openlawyer.calculators import (  # noqa: E402
    add_days,
    appeal_deadline,
    calculate_civil_interest,
    calculate_criminal_credit,
    calculate_labor_base,
)
from openlawyer.docx_builder import (  # noqa: E402
    build_document,
    build_evidence_catalog,
    docx_text,
    markdown_to_docx,
    validate_docx,
)
from openlawyer.excel_exporter import (  # noqa: E402
    STYLE_A_SHEETS,
    STYLE_B_SHEETS,
    export_workbook,
    read_workbook_headers,
    validate_xlsx,
)
from openlawyer.cli import main  # noqa: E402
from openlawyer.gap_and_layman import (  # noqa: E402
    LAYMAN_MANUAL_HEADINGS,
    build_layman_manual,
    validate_layman_document,
)
from openlawyer.law_validator import (  # noqa: E402
    LawGateError,
    LawSourceTier,
    LawSourceUnavailable,
    LawWaterfall,
    sanitize_law_query,
)
from openlawyer.ledger_engine import (  # noqa: E402
    L2Store,
    build_l2_chunks,
    reverse_probe,
    route_by_size,
    validate_l0,
    validate_l1,
)
from openlawyer.masker import (  # noqa: E402
    TYPE_BANK_ACCOUNT,
    TYPE_DOC_NO,
    TYPE_EMAIL,
    MappingVault,
    Masker,
    PrivacyGateError,
    assert_privacy_gate,
    find_codes,
)
from openlawyer.volume_scanner import (  # noqa: E402
    build_toc_baseline,
    group_volumes,
    reconcile_with_toc,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
MOCK_LAWS = FIXTURES / "mock_verified_laws.json"
XML_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


class StubLawClient:
    """不联网的 T3/T4 客户端桩。"""

    def __init__(self, *, text="T3 离线测试条文", error=None):
        self.text = text
        self.error = error

    def fetch_article(self, law, article, *, as_of=None, offline=False):
        if self.error:
            raise LawSourceUnavailable(self.error)
        return {
            "law": law,
            "law_normalized": law,
            "article_no": int(article),
            "article_cn": "第{}条".format(article),
            "text": self.text,
            "version_date": "2020-01-01",
            "source_tier": LawSourceTier.T3_LAWREFBOOK_FALLBACK,
            "source_url": "stub://law",
            "as_of": str(as_of) if as_of else None,
        }


def _sheet_values(path: Path, sheet_number: int):
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read("xl/worksheets/sheet{}.xml".format(sheet_number)))
    rows = []
    for row in root.findall(".//{}row".format(XML_NS)):
        values = []
        for cell in row.findall("{}c".format(XML_NS)):
            text = cell.find(".//{}t".format(XML_NS))
            values.append(text.text if text is not None and text.text else "")
        rows.append(values)
    return rows


class TestPrivacyGate(unittest.TestCase):
    def test_disclaimer_blocks_without_acknowledgement(self):
        with self.assertRaises(PrivacyGateError) as caught:
            assert_privacy_gate(
                {
                    "privacy_disclaimer_acknowledged": False,
                    "visual_privacy_mode": "MODE_A_ZERO_CLOUD_IMAGE",
                }
            )
        self.assertEqual(caught.exception.code, "DISCLAIMER_NOT_ACKNOWLEDGED")

    def test_disclaimer_requires_valid_visual_mode(self):
        with self.assertRaises(PrivacyGateError) as caught:
            assert_privacy_gate(
                {
                    "privacy_disclaimer_acknowledged": True,
                    "visual_privacy_mode": "MODE_NOT_ALLOWED",
                }
            )
        self.assertEqual(caught.exception.code, "VISUAL_MODE_INVALID")

    def test_valid_gate_returns_local_only_visual_policy(self):
        report = assert_privacy_gate(
            {
                "privacy_disclaimer_acknowledged": True,
                "visual_privacy_mode": "MODE_A_ZERO_CLOUD_IMAGE",
            }
        )
        self.assertTrue(report["privacy_disclaimer_acknowledged"])
        self.assertFalse(report["allow_cloud_vision"])
        self.assertFalse(report["allow_original_image_upload"])
        self.assertTrue(report["require_local_ocr"])


class TestVolumeScanner(unittest.TestCase):
    def test_split_volumes_group_and_bind_original_filenames(self):
        files = [
            {
                "original_filename": "诉讼证据卷一_001-060.pdf",
                "volume_hint": 1,
                "part_hint": None,
                "page_range_hint": [1, 60],
                "pdf_pages": 60,
                "file_format": "pdf",
                "encrypted": False,
                "stem_key": "诉讼证据",
            },
            {
                "original_filename": "诉讼证据卷一_061-120.pdf",
                "volume_hint": 1,
                "part_hint": None,
                "page_range_hint": [61, 120],
                "pdf_pages": 60,
                "file_format": "pdf",
                "encrypted": False,
                "stem_key": "诉讼证据",
            },
        ]
        grouped = group_volumes(files)
        self.assertEqual(
            [item["logical_vol"] for item in grouped["volumes"]],
            ["卷1（上）", "卷1（下）"],
        )
        self.assertEqual(
            [item["original_filename"] for item in grouped["volumes"]],
            ["诉讼证据卷一_001-060.pdf", "诉讼证据卷一_061-120.pdf"],
        )
        for item in grouped["volumes"]:
            self.assertIn("split_volume", item["signals"])
            self.assertEqual(item["group_id"], "卷1")

    def test_toc_reconcile_alerts_person_missing_from_roster(self):
        toc_text = (
            "卷内文件目录\n"
            "序号 材料名称 页码\n"
            "1 起诉意见书 1-4\n"
            "2 讯问笔录（李四） 5-10\n"
        )
        baseline = build_toc_baseline(
            {"卷1": toc_text},
            persons_table=[{"name": "张三"}],
            volume_pages={"卷1": 10},
            volume_offsets={"卷1": 0},
        )
        l1 = [
            {
                "logical_vol": "卷1",
                "name": "起诉意见书",
                "pdf_page": 1,
                "pdf_page_end": 4,
                "inner_page_start": 1,
                "inner_page_end": 4,
                "persons": ["张三"],
            },
            {
                "logical_vol": "卷1",
                "name": "讯问笔录（李四）",
                "pdf_page": 5,
                "pdf_page_end": 10,
                "inner_page_start": 5,
                "inner_page_end": 10,
                "persons": ["李四"],
            },
        ]
        report = reconcile_with_toc(baseline, l1, [{"name": "张三"}], excel_count=2)
        self.assertTrue(report["counts_match"])
        self.assertEqual(report["counts"]["toc_entries"], 2)
        self.assertFalse(report["ok"])
        self.assertIn("李四", [item["name"] for item in report["missing_persons"]])


class TestMasking(unittest.TestCase):
    def test_feature_preserving_mask_and_lossless_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault_path = Path(tmp) / ".case_secret.lawmap"
            vault = MappingVault.create(vault_path, "unit-test-passphrase")
            persons = [
                {"name": "张三", "aliases": ["小张"]},
                {"name": "深圳测试科技有限公司", "type": "org", "aliases": ["测试公司"]},
            ]
            masker = Masker(vault, persons_table=persons)
            original = (
                "张三（小张）身份证110101198805051234，住广东省深圳市南山区科技园路1号，"
                "电话13800138000，借款100000元，约定2024年3月1日归还。"
                "深圳测试科技有限公司承担连带责任。"
            )
            masked = masker.mask_text(original)
            restored = masker.restore_text(masked)

            self.assertNotIn("张三", masked)
            self.assertNotIn("小张", masked)
            self.assertNotIn("13800138000", masked)
            self.assertNotIn("科技园路1号", masked)
            self.assertNotIn("深圳测试科技有限公司", masked)
            self.assertIn("广东省深圳市南山区", masked)
            self.assertIn("1988年05月", masked)
            self.assertIn("男", masked)
            self.assertIn("100000元", masked)
            self.assertIn("2024年3月1日", masked)
            self.assertEqual(restored, original)
            self.assertEqual(find_codes(restored), [])
            self.assertTrue(masker.roundtrip_check(original)["ok"])
            self.assertEqual(stat.S_IMODE(vault_path.stat().st_mode), 0o600)


class TestNewMaskTypes(unittest.TestCase):
    def test_bank_account_doc_no_email_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = MappingVault.create(Path(tmp) / "types.lawmap", "unit-test-passphrase")
            masker = Masker(vault)
            original = (
                "案号（2026）粤0305刑初123号，文号深公刑字〔2026〕45号；"
                "收款账号6222020202020202020；邮箱test@example.com；金额100000元。"
            )
            masked = masker.mask_text(original)
            codes = find_codes(masked)
            self.assertEqual(masker.restore_text(masked), original)
            self.assertIn(TYPE_BANK_ACCOUNT, {item["type"] for item in codes})
            self.assertIn(TYPE_DOC_NO, {item["type"] for item in codes})
            self.assertIn(TYPE_EMAIL, {item["type"] for item in codes})
            self.assertIn("【账", masked)
            self.assertIn("【号", masked)
            self.assertIn("【邮", masked)
            self.assertGreaterEqual(masker.stats["doc_nos"], 2)
            self.assertEqual(masker.stats["emails"], 1)


class TestMarkdownConversion(unittest.TestCase):
    def test_markdown_headings_paragraph_lists_and_table(self):
        markdown = (
            "# 测试文档\n\n"
            "## 第一节\n\n"
            "这是正文，金额100000元，日期2024年3月1日。\n\n"
            "- 第一项\n- 第二项\n\n"
            "| 姓名 | 金额 | 备注 |\n|---|---|---|\n"
            "| 张三 | 100000 | 虚构 |\n| 李四 | 200000 | 测试 |\n\n"
            "### 小结\n\n结论。\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "转换.docx"
            result = markdown_to_docx(markdown, out)
            text = docx_text(out)
            self.assertEqual(result["tables"], 1)
            self.assertGreaterEqual(result["headings"], 3)
            self.assertIn("测试文档", text)
            self.assertIn("第一节", text)
            self.assertIn("第一项", text)
            self.assertIn("张三", text)
            self.assertTrue(validate_docx(out)["ok"])


class TestCliGateAndDelivery(unittest.TestCase):
    def test_mask_refuses_without_intake(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.txt"
            source.write_text("虚构文本", encoding="utf-8")
            with self.assertRaises(SystemExit):
                main([
                    "mask", "--vault", str(Path(tmp) / "x.lawmap"), "--create",
                    "--input", str(source), "--output", str(Path(tmp) / "out.txt"),
                ])

    def test_build_l2_refuses_without_intake(self):
        with tempfile.TemporaryDirectory() as tmp:
            pages = Path(tmp) / "pages.json"
            pages.write_text(json.dumps([{"logical_vol": "卷1", "pdf_page": 1, "text": "测试"}]), encoding="utf-8")
            with self.assertRaises(SystemExit):
                main(["build-l2", "--pages", str(pages), "--out", str(Path(tmp) / "l2.jsonl")])

    def test_verify_delivery_case_dir_full_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp) / "case"
            (case / "01_ledger_db").mkdir(parents=True)
            (case / "03_deliverables").mkdir(parents=True)
            shutil.copy2(MOCK_LAWS, case / "01_ledger_db" / "verified_laws.json")
            (case / "volume_map.json").write_text(json.dumps({
                "volumes": [{"logical_vol": "卷1", "original_filename": "合成.pdf", "pdf_pages": 10}]
            }, ensure_ascii=False), encoding="utf-8")
            (case / "01_ledger_db" / "toc_reconcile_report.json").write_text(
                json.dumps({"ok": True, "errors": []}, ensure_ascii=False), encoding="utf-8"
            )
            xlsx = case / "03_deliverables" / "台账.xlsx"
            export_workbook("criminal", {
                "case_name": "门禁测试",
                "volumes": [{"logical_vol": "卷1", "original_filename": "合成.pdf", "pdf_pages": 10}],
                "sheets": {"1 各案卷索引目录": [{
                    "卷册": "卷1", "PDF页码": "3-4", "卷内页码": "3-4",
                    "卷内目录序号": "1", "材料/证据名称": "测试材料",
                }]},
            }, xlsx)
            docx = case / "03_deliverables" / "文书.docx"
            build_document({
                "title": "测试文书",
                "sections": [{"heading": "法律依据", "level": 1, "paragraphs": ["依据《示例法》第9条，测试。"]}],
                "signature_required": False,
            }, docx)
            self.assertEqual(main(["verify-delivery", "--case-dir", str(case)]), 0)
            (case / "01_ledger_db" / "toc_reconcile_report.json").write_text(
                json.dumps({"ok": False}, ensure_ascii=False), encoding="utf-8"
            )
            self.assertEqual(main(["verify-delivery", "--case-dir", str(case)]), 1)

    def test_example_sample_outputs_have_no_markdown(self):
        examples = ROOT / "examples"
        for path in examples.glob("case_*/sample_output/*"):
            if path.is_file():
                self.assertNotEqual(path.suffix.lower(), ".md", str(path))


class TestLedger(unittest.TestCase):
    def test_reverse_probe_recalls_early_clause_and_excludes_cited(self):
        pages = [
            {
                "logical_vol": "卷1",
                "original_filename": "合成卷.pdf",
                "pdf_page": 1,
                "inner_page": 1,
                "evidence_type": "协议",
                "text": "第一份协议在第8.3条约定共管账户限制。",
            },
            {
                "logical_vol": "卷1",
                "original_filename": "合成卷.pdf",
                "pdf_page": 2,
                "inner_page": 2,
                "evidence_type": "流水",
                "text": "第二页记录分期付款，与关键词无关。",
            },
            {
                "logical_vol": "卷1",
                "original_filename": "合成卷.pdf",
                "pdf_page": 3,
                "inner_page": 3,
                "evidence_type": "会议纪要",
                "text": "末尾抗辩称已经转给第三人抵债。",
            },
        ]
        chunks = build_l2_chunks(pages, max_chars=40)
        store = L2Store(chunks)
        self.assertTrue(store.validate()["ok"])
        self.assertEqual(route_by_size(32000, 60)["mode"], "CHUNKED")

        report = reverse_probe(store, ["共管账户"])
        self.assertGreaterEqual(report["hit_count"], 1)
        self.assertEqual(report["hits"][0]["pdf_page_range"], "1")
        cited = report["hits"][0]["chunk_id"]
        second = reverse_probe(store, ["共管账户"], cited_chunk_ids=[cited])
        self.assertEqual(second["new_hit_count"], 0)

    def test_l2_ids_and_l0_master_validation(self):
        pages = [{
            "logical_vol": "卷1",
            "original_filename": "合成卷.pdf",
            "pdf_page": 1,
            "inner_page": 1,
            "evidence_type": "协议",
            "text": "第8.3条约定共管账户。",
        }]
        chunks = build_l2_chunks(pages)
        self.assertTrue(chunks[0]["chunk_id"].startswith("L2-"))
        self.assertEqual(route_by_size(1000, 1)["must_persist_l2"], True)
        invalid = validate_l1([{
            "summary": "协议",
            "chunk_ids": ["BAD-00001"],
            "evidence_type": "协议",
        }], L2Store(chunks))
        self.assertFalse(invalid["ok"])
        self.assertTrue(any("格式非法" in item for item in invalid["errors"]))
        valid = validate_l1([{
            "summary": "协议",
            "chunk_ids": [chunks[0]["chunk_id"]],
            "evidence_type": "协议",
        }], L2Store(chunks))
        self.assertTrue(valid["ok"], valid)
        l0 = """# L0 全局总账

## 角色对照
| 代号 | 角色 |
|---|---|
| 甲 | 原告 |

## 案件事实时间线
| 日期 | 事实 | 证据 |
|---|---|---|
| 2024-01-01 | 签订协议 | 卷1 P1 |

## 诉讼/办案程序时间线
| 日期 | 程序 | 文书 |
|---|---|---|
| 2024-02-01 | 立案 | 起诉状 |

## 正反证据对撞
| 证据 | 评价 |
|---|---|
| 协议（有利） | 约定共管账户 |
| 流水（不利） | 弱点在于款项去向不明 |

## 证据缺口清单
- 完整流水
"""
        self.assertTrue(validate_l0(l0)["ok"])


class TestCalculators(unittest.TestCase):
    def test_civil_interest_cut_interest_and_amortization_precision(self):
        result = calculate_civil_interest(
            {
                "contract_principal": "100000",
                "upfront_interest": "3000",
                "annual_rate_percent": "12",
                "start_date": "2024-01-01",
                "end_date": "2025-01-01",
                "apply_lpr_cap": False,
                "repayments": [{"date": "2024-07-01", "amount": "10000"}],
            }
        )
        self.assertEqual(result["actual_principal"], Decimal("97000.00"))
        self.assertEqual(result["days"], 366)
        self.assertEqual(result["interest_accrued"], Decimal("11418.06"))
        self.assertEqual(result["interest_paid"], Decimal("5804.05"))
        self.assertEqual(result["principal_repaid"], Decimal("4195.95"))
        self.assertEqual(result["principal_outstanding"], Decimal("92804.05"))

    def test_labor_and_criminal_calculators_exact_results(self):
        labor = calculate_labor_base(
            {
                "months": [{"month": "2025-{:02d}".format(index), "amount": 8000} for index in range(1, 12)]
                + [{"month": "2025-12", "amount": 2000}]
            }
        )
        self.assertEqual(labor["literal_average"], Decimal("7500.00"))
        self.assertEqual(labor["adjusted_average"], Decimal("8000.00"))
        self.assertEqual(labor["excluded_months"][0]["amount"], Decimal("2000.00"))

        criminal = calculate_criminal_credit(
            {
                "sentence_type": "fixed_term",
                "term": {"years": 3},
                "sentence_start": "2024-07-01",
                "custody_periods": [{"start": "2024-01-01", "end": "2024-06-30"}],
            }
        )
        self.assertEqual(criminal["credit_days"], 182)
        self.assertEqual(criminal["term_end_without_credit"].isoformat(), "2027-07-01")
        self.assertEqual(criminal["release_date"].isoformat(), "2026-12-31")

        appeal = appeal_deadline("2026-12-05")
        self.assertEqual(appeal["due_date_before_extension"].isoformat(), "2026-12-20")
        self.assertEqual(appeal["due_date"].isoformat(), "2026-12-21")
        self.assertEqual(
            add_days("2026-12-05", 10, day_type="workday")["due_date"].isoformat(),
            "2026-12-18",
        )


class TestExcelExporter(unittest.TestCase):
    def _assert_style(self, case_type, expected_defs, table_rows):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "ledger.xlsx"
            data = {
                "case_name": "单元测试台账",
                "case_type": case_type,
                "volumes": [
                    {
                        "logical_vol": "卷1",
                        "original_filename": "合成卷.pdf",
                        "pdf_pages": 50,
                        "inner_pages": 50,
                        "front_offset": 0,
                    }
                ],
                "sheets": {"1 各案卷索引目录": table_rows},
            }
            export_workbook(case_type, data, out)
            info = read_workbook_headers(out)
            self.assertEqual(len(info["sheets"]), 8)
            self.assertEqual(
                [(sheet["name"], sheet["headers"]) for sheet in info["sheets"]],
                [(definition["name"], list(definition["columns"])) for definition in expected_defs],
            )
            for sheet in info["sheets"]:
                self.assertTrue(sheet["freeze"])
                # 人员一表通等汇总表允许“所在卷册与PDF页码”合并列；
                # 明细表只要出现 PDF页码，就必须严格只有 PDF页码 / 卷内页码 两列。
                if "PDF页码" in sheet["headers"]:
                    self.assertEqual(sheet["headers"].count("PDF页码"), 1)
                    self.assertEqual(sheet["headers"].count("卷内页码"), 1)
                    self.assertNotIn("页码", sheet["headers"])
                    self.assertNotIn("卷内编码", sheet["headers"])
            self.assertTrue(validate_xlsx(out, expected_style=case_type)["ok"])

            rows = _sheet_values(out, 2)
            data_rows = [row for row in rows if row and row[0] == "卷1"]
            self.assertEqual([row[2] for row in data_rows[:2]], ["4-6", "20-22"])

    def test_criminal_style_a_headers_sorting_and_two_page_columns(self):
        self._assert_style(
            "criminal",
            STYLE_A_SHEETS,
            [
                {"卷册": "卷1", "PDF页码": "20-22", "卷内页码": "20-22", "卷内目录序号": "2", "材料/证据名称": "后一份"},
                {"卷册": "卷1", "PDF页码": "4-6", "卷内页码": "4-6", "卷内目录序号": "1", "材料/证据名称": "前一份"},
            ],
        )

    def test_civil_style_b_headers_sorting_and_two_page_columns(self):
        self._assert_style(
            "civil",
            STYLE_B_SHEETS,
            [
                {"卷册": "卷1", "PDF页码": "20-22", "卷内页码": "20-22", "序号": "2", "材料/证据名称": "后一份"},
                {"卷册": "卷1", "PDF页码": "4-6", "卷内页码": "4-6", "序号": "1", "材料/证据名称": "前一份"},
            ],
        )


class TestLawValidator(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _tier_report(law, tier, text="测试条文"):
        return {"law": law, "text": text, "source_tier": tier, "version_date": "2025-01-01"}

    def test_four_tier_waterfall_and_old_law_gate(self):
        t1 = lambda law, article, as_of: {"law": law, "text": "T1 专业 MCP 条文", "version_date": "2025-01-01"}
        waterfall = LawWaterfall(case_dir=self.case_dir, mcp_client=t1, client=StubLawClient(error="T3 disabled"))
        result = waterfall.fetch("示例法", 9)
        self.assertEqual(result["source_tier"], LawSourceTier.T1_PRO_MCP)
        self.assertTrue(waterfall.gate("依据《示例法》第9条，测试。")["ok"])
        self.assertEqual(sanitize_law_query("《示例法》第9条 【人ABC234】张三 13800138000", names=["张三"]), "示例法第9条")

        def t1_down(law, article, as_of):
            raise RuntimeError("T1 down")

        t2 = lambda law, article, as_of: {"law": law, "text": "T2 官方源条文", "version_date": "2025-01-01"}
        waterfall0 = LawWaterfall(
            case_dir=self.case_dir / "t2",
            mcp_client=t1_down,
            official_client=t2,
            client=StubLawClient(error="T3 disabled"),
        )
        result2 = waterfall0.fetch("示例法", 9)
        self.assertEqual(result2["source_tier"], LawSourceTier.T2_OFFICIAL_NPC)
        self.assertEqual([item["tier"] for item in result2["attempts"]], [
            LawSourceTier.T1_PRO_MCP,
            LawSourceTier.T2_OFFICIAL_NPC,
        ])

        with mock.patch.dict(os.environ, {"CHINA_LAW_API_URL": ""}):
            waterfall3 = LawWaterfall(
                case_dir=self.case_dir / "t3",
                client=StubLawClient(text="T3 在线回退条文"),
            )
            result3 = waterfall3.fetch("示例法", 9)
        self.assertEqual(result3["source_tier"], LawSourceTier.T3_LAWREFBOOK_FALLBACK)
        self.assertEqual(result3["text"], "T3 在线回退条文")

        registry_copy = self.case_dir / "mock_verified_laws.json"
        shutil.copy2(MOCK_LAWS, registry_copy)
        waterfall4 = LawWaterfall(
            registry_path=registry_copy,
            offline=True,
            client=StubLawClient(error="offline cache miss"),
        )
        result4 = waterfall4.fetch("示例法", 9)
        self.assertEqual(result4["source_tier"], LawSourceTier.T4_LOCAL_CACHE)
        self.assertTrue(result4["from_registry"])

        with self.assertRaises(LawGateError):
            waterfall4.gate("依据《示例旧法》第1条，测试。")
        with self.assertRaises(LawSourceUnavailable):
            waterfall4.fetch("示例旧法", 1)

    def test_dual_version_fetch_for_administrative_conduct_time(self):
        def mcp(law, article, as_of):
            text = "行为时版本" if as_of else "现行版本"
            return {"law": law, "text": text, "version_date": "2020-01-01" if as_of else "2025-01-01"}

        waterfall = LawWaterfall(case_dir=self.case_dir / "dual", mcp_client=mcp)
        dual = waterfall.fetch_dual("示例行政法", 35, "2020-01-01")
        self.assertEqual(dual["conduct_time"]["text"], "行为时版本")
        self.assertEqual(dual["current"]["text"], "现行版本")
        self.assertFalse(dual["identical"])


class TestLaymanAndEvidenceCatalog(unittest.TestCase):
    def _manual_data(self):
        return {
            "case_type": "civil",
            "party_name": "张三",
            "strengths": ["合同条款明确", "付款流水完整"],
            "weaknesses": ["微信实名待核"],
            "calculations": [
                {"item": "未还本金", "result": "100000", "formula": "本金减已还", "basis": "民法典第670条"}
            ],
            "opponent_arguments": [
                {"they_say": "款项已经转给第三人", "you_answer": "未经我方同意不构成清偿", "page_ref": "1-2"},
                {"they_say": "金额应扣减", "you_answer": "应按流水逐笔核对", "page_ref": "3-4"},
                {"they_say": "合同无效", "you_answer": "合同已实际履行", "page_ref": "5-6"},
                {"they_say": "已过诉讼时效", "you_answer": "存在催告中断", "page_ref": "7-8"},
                {"they_say": "损失不存在", "you_answer": "有付款凭证", "page_ref": "9-10"},
            ],
            "judge_questions": [
                {"q": "合同总价多少？", "a": "1500000元"},
                {"q": "实际付了多少？", "a": "1500000元"},
                {"q": "为何主张返还？", "a": "对方未交付"},
                {"q": "利息怎么算？", "a": "按精算明细"},
                {"q": "是否同意调解？", "a": "依法协商"},
            ],
            "mediation_bottom_line": "不低于800000元",
        }

    def test_layman_manual_five_sections_and_validation(self):
        document = build_layman_manual(self._manual_data())
        report = validate_layman_document(document)
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual([section["heading"] for section in document["sections"]], list(LAYMAN_MANUAL_HEADINGS))
        self.assertGreaterEqual(document["question_count"], 5)
        broken = dict(document)
        broken["sections"] = document["sections"][:-1]
        self.assertFalse(validate_layman_document(broken)["ok"])

    def test_evidence_catalog_filters_internal_weakness(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "证据目录.docx"
            result = build_evidence_catalog(
                [
                    {"name": "合同", "purpose": "证明合同关系", "page": "卷1 P1-3"},
                    {"name": "微信记录", "purpose": "证明催款", "page": "卷1 P4-8", "weakness": "内部弱点，不提交"},
                ],
                out,
                court="测试法院",
                case_caption="张三诉李四案",
                submitter="张三",
            )
            self.assertEqual(result["submitted"], 1)
            self.assertEqual(result["filtered"], 1)
            text = docx_text(out)
            self.assertIn("合同", text)
            self.assertNotIn("微信记录", text)
            self.assertNotIn("内部弱点", text)


if __name__ == "__main__":
    unittest.main()
