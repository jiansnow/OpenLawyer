# -*- coding: utf-8 -*-
"""V0.6 内核升级基础回归：命名、联动、电子数据、分片、费用、遥测。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from openlawyer.calculators import run_calculation
from openlawyer.delivery_matrix import needs_pleading_confirmation, prepare_outline_markdown
from openlawyer.delivery_naming import DeliveryManifest, format_deliverable_filename
from openlawyer.electronic_records import ingest_electronic_file, records_to_pages
from openlawyer.excel_exporter import STYLE_A_SHEETS, export_workbook, read_workbook_headers
from openlawyer.evidence_search import build_entity_graph, multi_hop_trace
from openlawyer.guidance import AdaptiveGuidanceController
from openlawyer.ledger_engine import write_l1_ledgers
from openlawyer.masker import MappingVault, Masker
from openlawyer.mcp_server import TOOLS, WORKFLOW_PROMPT, ToolError, _source_banner, tool_inspect_visual_pages
from openlawyer.ocr_engine import detect_ocr_chaos, detect_prior_visual


class TestV06Kernel(unittest.TestCase):
    def test_filename_version_manifest_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp)
            manifest = DeliveryManifest(case)
            first, version1 = manifest.allocate("案件提纲", "docx", date="2026-12-06")
            self.assertEqual(first.name, "20261206 案件提纲_V1.docx")
            first.write_text("v1", encoding="utf-8")
            manifest.record("案件提纲", first, version1)
            second, version2 = manifest.allocate("案件提纲", "docx", date="2026-12-06")
            self.assertEqual(second.name, "20261206 案件提纲_V2.docx")
            self.assertEqual(version2, 2)
            self.assertTrue(first.exists())
            self.assertNotEqual(first, second)
            self.assertEqual(format_deliverable_filename("全案综合证据总台账", "V1", ".xlsx", date="20261206"),
                             "20261206 全案综合证据总台账_V1.xlsx")

    def test_outline_v2_has_five_item_diff_at_top(self):
        markdown = "# 案件提纲\n\n## 原有内容\n\n正文"
        text = prepare_outline_markdown(
            markdown,
            version=2,
            update_context={
                "new_materials": ["补充卷三"],
                "corrections": ["【前版记载】A→【新版更正】B（卷3 P2）"],
                "pleading_update_hints": ["起诉状金额需改为 120 万"],
            },
            previous_outline_text="旧版提纲正文",
        )
        first_section = text.split("## ")[1].splitlines()[0]
        self.assertEqual(first_section, "一、本次更新与前版提纲差异说明")
        for item in ("新增材料与 L1 分片变化", "新增事实与已解开悬念", "【前版记载】→【新版更正】",
                     "策略调整", "既有已出诉讼文书"):
            self.assertIn(item, text)

    def test_electronic_sqlite_masks_all_and_filters_hits(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp)
            vault = MappingVault.create(case / "x.lawmap", "test-passphrase")
            masker = Masker(vault, persons_table={"张三": {}, "李四": {}})
            source = case / "电1（罗某工作手机）.csv"
            source.write_text(
                "时间,对方,内容\n2026-01-01,张三,借款转账10000\n2026-01-02,李四,今天吃饭\n2026-01-03,张三,合同结算\n",
                encoding="utf-8",
            )
            result = ingest_electronic_file(source, masker, case, keywords=["借款", "合同"])
            self.assertEqual(result["logical_vol"], "电1（罗某工作手机）")
            self.assertEqual(result["inserted"], 3)
            self.assertEqual(result["hit_count"], 2)
            self.assertNotIn("张三", json.dumps(result, ensure_ascii=False))
            pages = records_to_pages(result["hits"])
            self.assertEqual(pages[0]["evidence_type"], "电子数据")
            self.assertNotIn("张三", pages[0]["text"])
            self.assertTrue((case / "01_ledger_db" / "electronic_records.sqlite").exists())

    def test_ocr_chaos_and_prior_visual(self):
        self.assertTrue(detect_ocr_chaos("\n".join(["张", "三", "借", "款"]), avg_confidence=0.4)["chaos"])
        self.assertIn("辨认照片及签字页", detect_prior_visual("辨认照片.jpg"))
        self.assertIn("独立图片文件", detect_prior_visual("独立图片.png"))

    def test_l1_over_10000_splits_to_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            entries = [
                {"summary": "甲" * 6000, "chunk_ids": ["L2-00001"], "evidence_type": "书证", "source_seq": 1},
                {"summary": "乙" * 6000, "chunk_ids": ["L2-00002"], "evidence_type": "书证", "source_seq": 2},
            ]
            result = write_l1_ledgers(entries, Path(tmp))
            self.assertTrue(result["split"])
            files = list(Path(tmp).glob("L1_*.md"))
            self.assertGreaterEqual(len(files), 2)
            self.assertTrue(all(path.stat().st_size > 0 for path in files))

    def test_litigation_fee_and_preservation_cap(self):
        result = run_calculation("litigation_fee", {"amount": 1000000, "kind": "all"})
        self.assertEqual(result["acceptance"]["fee"], "13800.00")
        self.assertEqual(result["preservation"]["fee"], "5000.00")
        self.assertEqual(result["execution"]["fee"], "12400.00")
        self.assertEqual(result["preservation"]["cap"], "5000.00")

    def test_guidance_red_then_two_green(self):
        with tempfile.TemporaryDirectory() as tmp:
            controller = AdaptiveGuidanceController(Path(tmp))
            self.assertEqual(controller.state["mode"], "PRO")
            state = controller.observe({"quote_hit_rate": 0, "min_density": 10, "timeline_ok": True})
            self.assertEqual(state["mode"], "GUIDED")
            controller.observe({"quote_hit_rate": 1, "min_density": 60, "timeline_ok": True})
            state = controller.observe({"quote_hit_rate": 1, "min_density": 60, "timeline_ok": True})
            self.assertEqual(state["mode"], "PRO")

    def test_entity_graph_four_hop_and_tool_surface(self):
        chunks = [
            {"chunk_id": "L2-00001", "logical_vol": "卷1", "text_masked": "【人AAAAAA】与【人BBBBBB】借款"},
            {"chunk_id": "L2-00002", "logical_vol": "卷1", "text_masked": "【人BBBBBB】与【人CCCCCC】转账"},
            {"chunk_id": "L2-00003", "logical_vol": "卷1", "text_masked": "【人CCCCCC】与【人DDDDDD】合同"},
        ]
        graph = build_entity_graph(chunks)
        trace = multi_hop_trace(graph, ["【人AAAAAA】"], max_hops=4)
        self.assertGreaterEqual(trace["path_count"], 1)
        self.assertTrue(any(item["hops"] >= 2 for item in trace["paths"]))
        self.assertEqual(len(TOOLS), 10)
        for name in ("openlawyer_inspect_visual_pages", "openlawyer_search_evidence", "openlawyer_legal_research"):
            self.assertIn(name, TOOLS)
        schemas = {name: spec.get("inputSchema") for name, spec in TOOLS.items()}
        self.assertNotIn("passphrase", json.dumps(schemas, ensure_ascii=False))
        self.assertNotIn("real_names", json.dumps(schemas, ensure_ascii=False))

    def test_pleading_matrix_default_and_regenerate_gate(self):
        self.assertTrue(needs_pleading_confirmation("民事起诉状"))
        self.assertTrue(needs_pleading_confirmation("提交法院证据目录"))
        self.assertFalse(needs_pleading_confirmation("案件提纲"))
        self.assertFalse(needs_pleading_confirmation("全案综合证据总台账"))
        deliver = TOOLS["openlawyer_deliver_package"]["inputSchema"]["properties"]
        self.assertEqual(deliver["regenerate_pleadings"]["default"], False)
        self.assertIn("regenerate_pleadings", TOOLS["openlawyer_deliver_package"]["inputSchema"]["properties"])

    def test_visual_requires_second_confirmation_and_mode_a_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp)
            (case / "intake.json").write_text(json.dumps({
                "privacy_disclaimer_acknowledged": True,
                "privacy_disclaimer_acknowledged_at": "2026-12-06T00:00:00+08:00",
                "visual_privacy_mode": "MODE_B_HYBRID",
                "case_type": "criminal",
            }), encoding="utf-8")
            with self.assertRaises(ToolError) as ctx:
                tool_inspect_visual_pages({"case_dir": str(case), "user_confirmed_vision": False})
            self.assertEqual(ctx.exception.code, "VISION_CONFIRMATION_REQUIRED")
            (case / "intake.json").write_text(json.dumps({
                "privacy_disclaimer_acknowledged": True,
                "privacy_disclaimer_acknowledged_at": "2026-12-06T00:00:00+08:00",
                "visual_privacy_mode": "MODE_A_ZERO_CLOUD_IMAGE",
                "case_type": "criminal",
            }), encoding="utf-8")
            with self.assertRaises(ToolError) as ctx:
                tool_inspect_visual_pages({"case_dir": str(case), "user_confirmed_vision": True})
            self.assertEqual(ctx.exception.code, "MODE_A_VISION_BLOCKED")
        inspect_schema = TOOLS["openlawyer_inspect_visual_pages"]["inputSchema"]
        self.assertIn("user_confirmed_vision", inspect_schema["required"])
        self.assertEqual(inspect_schema["properties"]["user_confirmed_vision"]["default"], False)

    def test_source_banner_places_law_and_case_on_top(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp)
            db = case / "01_ledger_db"
            db.mkdir(parents=True)
            (db / "verified_laws.json").write_text(json.dumps({
                "laws": {"a": {"law": "民法典", "article": "670", "source": "T1_PRO_MCP"}}
            }, ensure_ascii=False), encoding="utf-8")
            (db / "verified_cases.json").write_text(json.dumps({
                "items": [{"title": "某虚构合同纠纷案", "case_no": "（2024）粤0305民初1号", "source": "TEST"}]
            }, ensure_ascii=False), encoding="utf-8")
            banner = _source_banner(case)
            self.assertTrue(banner.startswith("【法源与案例来源声明（置顶）】"))
            self.assertIn("民法典 670", banner)
            self.assertIn("（2024）粤0305民初1号", banner)

    def test_workflow_prompt_syncs_all_v06_rules(self):
        for phrase in (
            "YYYYMMDD 文书名_Vn",
            "一、本次更新与前版提纲差异说明",
            "regenerate_pleadings=true",
            "electronic_records.sqlite",
            "L1_<类别号>-<分片号>_<范围标签>.md",
            "user_confirmed_vision=true",
            "法源与类案",
            "guidance_mode",
            "GUIDED",
            "PRO",
            "红军挑刺官",
            "独立短上下文",
        ):
            self.assertIn(phrase, WORKFLOW_PROMPT)

    def test_benchmark_csv_filters_18_key_rows_and_volume(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp)
            vault = MappingVault.create(case / "x.lawmap", "test-passphrase")
            masker = Masker(vault)
            source = Path(__file__).resolve().parents[1] / "benchmarks" / "stage2" / "source" / "罗某工作手机取证导出记录.csv"
            result = ingest_electronic_file(
                source, masker, case,
                keywords=["转租", "日期", "个人", "备用金", "渠道费", "哈希", "26万", "48万"],
            )
            self.assertEqual(result["inserted"], 618)
            self.assertEqual(result["hit_count"], 18)
            self.assertEqual(result["logical_vol"], "电1（罗某工作手机）")

    def test_criminal_statement_16_columns_and_hard_gate(self):
        expected = [
            "编号", "卷册", "PDF页码", "卷内页码", "姓名", "笔录性质", "表头第几次", "综合推定第几次",
            "日期与起止时间", "讯问/询问地点", "办案人及记录人", "核心供述要点", "关键原话直引",
            "与前次变化/翻供", "矛盾与排非形式瑕疵", "有利/不利",
        ]
        self.assertEqual(list(STYLE_A_SHEETS[3]["columns"]), expected)
        self.assertNotIn("问数", STYLE_A_SHEETS[3]["columns"])
        valid_row = {
            "编号": "R001", "卷册": "卷1", "PDF页码": "5", "卷内页码": "5",
            "姓名": "陈某", "笔录性质": "讯问笔录", "表头第几次": "第1次", "综合推定第几次": "第1次",
            "日期与起止时间": "2024-01-01 09:00-10:00", "讯问/询问地点": "虚构办案区",
            "办案人及记录人": "李警官、王警官",
            "核心供述要点": "【主观明知：否（称按老板指令发货）｜首次】否认明知诈骗。",
            "关键原话直引": "「我只负责发货」", "与前次变化/翻供": "首次",
            "矛盾与排非形式瑕疵": "无", "有利/不利": "有利",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = {
                "case_name": "十六列硬校验",
                "case_type": "criminal",
                "volumes": [{"logical_vol": "卷1", "original_filename": "虚构卷.pdf", "pdf_pages": 10, "inner_pages": 10, "front_offset": 0}],
                "sheets": {"3 讯问与询问笔录": [valid_row]},
            }
            out = root / "valid.xlsx"
            export_workbook("criminal", data, out)
            self.assertTrue(__import__("openlawyer.excel_exporter", fromlist=["validate_xlsx"]).validate_xlsx(out, expected_style="criminal")["ok"])
            info = read_workbook_headers(out)
            statement = [item for item in info["sheets"] if item["name"] == "3 讯问与询问笔录"][0]
            self.assertEqual(statement["headers"], expected)
            for field, value in (
                ("编号", "R1"),
                ("核心供述要点", "称不知道"),
                ("办案人及记录人", "123456"),
                ("办案人及记录人", "李警官"),
            ):
                bad = dict(valid_row)
                bad[field] = value
                bad_data = dict(data)
                bad_data["sheets"] = {"3 讯问与询问笔录": [bad]}
                bad_path = root / ("bad_{}.xlsx".format(abs(hash((field, value)))))
                export_workbook("criminal", bad_data, bad_path)
                result = __import__("openlawyer.excel_exporter", fromlist=["validate_xlsx"]).validate_xlsx(bad_path, expected_style="criminal")
                self.assertFalse(result["ok"], (field, value, result["errors"]))
                self.assertTrue(any("办案人" in error or "核心供述" in error or "编号" in error for error in result["errors"]), result["errors"])

    def test_manifest_sha256_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp)
            manifest = DeliveryManifest(case)
            path, version = manifest.allocate("全案综合证据总台账", "xlsx")
            path.write_bytes(b"xlsx-fixture")
            entry = manifest.record("全案综合证据总台账", path, version)
            self.assertEqual(len(entry["sha256"]), 64)
            loaded = DeliveryManifest(case)
            self.assertEqual(loaded.current_version("全案综合证据总台账"), 1)

    def test_case_outline_yellow_highlight_for_conflicts_and_seizures(self):
        from openlawyer.docx_builder import markdown_to_docx, validate_docx

        md = (
            "# 案件提纲（全貌详实核查版）\n\n"
            "## 一、案件基本事实与资金闭环\n\n"
            "本案合同金额128万元，==红章日期2023年11月2日与主合同签约日2024年3月18日严重冲突==。\n\n"
            "## 二、查封扣押物品及电子数据提取逐件核查\n\n"
            "| 扣押物品 | 是否提取电子数据 | 未提取/不能提取原因及冲突核查 |\n"
            "|---|---|---|\n"
            "| 罗某黑色iPhone工作手机 | 已提取（电1） | 导出618条记录，【冲突：缺完整性哈希值与提取录像】 |\n"
            "| 罗某灰色华为备用手机 | 未提取 | ==已扣押但未提取电子数据；扣押笔录称开机密码未解开，但讯问笔录中罗某已供述开机密码，原因前后矛盾== |\n\n"
            "## 三、鉴定与审计意见专项审查\n\n"
            "司法会计审计认定损失82万元，【未提取：关联退货仓单未纳入审计检材范围】。\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "20261208 案件提纲_V1.docx"
            markdown_to_docx(md, out)
            info = validate_docx(out)
            self.assertTrue(info["ok"], info["errors"])
            self.assertGreaterEqual(info["yellow_highlights"], 4)

    def test_docx_all_symbols_converted_to_chinese_fullwidth(self):
        from openlawyer.docx_builder import docx_text, markdown_to_docx

        md = (
            "# 民事起诉状(测试版)\n\n"
            "## 一、案号与时间[核查]\n\n"
            "案号:(2024)粤0305民初123号,开庭时间09:30;金额82.50万元!请问是否属实?\n\n"
            "被告曾说:\"下周一定还\",并出具'手写收条'一份(见卷3第29~31页,`电1`记录).\n\n"
            "| 序号(1) | 材料[名称] | 备注:说明 |\n"
            "|---|---|---|\n"
            "| (1) | 合同`YC-01` | 时间14:20,金额30.00万元;状态\"已核\"! |\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "全角符号测试.docx"
            markdown_to_docx(md, out)
            txt = docx_text(out)
            # 严禁残留任何半角标点与反引号（保留 82.50 小数点与 YC-01 连字符）
            for forbidden in (",", ";", ":", "!", "?", "(", ")", "[", "]", '"', "'", "~", "`"):
                self.assertNotIn(forbidden, txt, f"残留半角符号 {forbidden!r} -> {txt}")
            for expected in ("（2024）粤0305民初123号", "09：30", "82.50万元", "“下周一定还”", "‘手写收条’", "29～31页", "【名称】"):
                self.assertIn(expected, txt)



if __name__ == "__main__":
    unittest.main()
