"""Synthetic regression cases for L2 acceptance and the P16 benchmark."""
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openlawyer.ledger_engine import (LedgerError, assert_l2_complete,
                                      plan_volume_distillation, write_l2_distilled_md)
from openlawyer.mcp_server import ToolError, tool_validate_and_reconcile_ledgers

FIRST = "[UNIT:U001 | 卷1 P1 | 合同]\n双方约定交货。"
MIDDLE = "[UNIT:U002 | 卷1 P2 | 聊天记录]\n收货人要求暂缓发货。"
LAST = "[UNIT:U003 | 卷1 P3 | 催收函]\n发函人称未交货。"
ALL = "\n".join((FIRST, MIDDLE, LAST))


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.case = Path(temp.name) / "case"
        self.db = self.case / "01_ledger_db"
        self.db.mkdir(parents=True)
        self.path = self.db / "distillation_plan.json"
        self.plan()

    def plan(self, size=3, spans=((1, 1), (2, 2), (3, 3))):
        data = plan_volume_distillation(
            {"volumes": [{"logical_vol": "卷1", "pdf_pages": size}]},
            [{"logical_vol": "卷1", "pdf_page": i, "text": "正文"} for i in range(1, size + 1)],
            {"entries": [dict(logical_vol="卷1", pdf_page_start=i, pdf_page_end=j)
                         for i, j in spans]},
        )
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.tasks = data["tasks"]

    def submit(self, draft, i=0, **kw):
        task = self.tasks[i]
        return write_l2_distilled_md(self.case, task["task_id"], "卷1",
                                     task["pdf_page_start"], task["pdf_page_end"], draft, **kw)

    def test_skip_middle_cannot_use_declared_or_planned_ids(self):
        for ids in (None, ["U001", "U002", "U003"], ["U001", "U003"]):
            result = self.submit(FIRST + "\n" + LAST, unit_ids=ids)
            self.assertFalse(result["ok"])
            self.assertEqual(result["missing_units"], ["U002"])
            self.assertEqual(result["missing_pages"], [2])
            self.assertFalse(assert_l2_complete(self.case)["ok"])
        self.assertTrue(self.submit(ALL)["saved"])
        self.assertTrue(assert_l2_complete(self.case)["ok"])

    def test_duplicate_empty_or_invented_card(self):
        for text in (FIRST, FIRST+"\n"+FIRST+"\n"+LAST, ALL+"\n"+FIRST,
                     ALL.replace("U002", "U012"), ALL.replace("收货人要求暂缓发货。", "<!-- -->"),
                     ALL.replace("P2", "P1"), ALL.replace("卷1 P3", "卷9 P3"), "空有一段文字"):
            with self.subTest(text=text):
                self.assertFalse(self.submit(text)["ok"])
        self.assertFalse(self.submit(ALL, unit_ids=["U001"] * 3)["ok"])

    def test_rejected_submission_does_not_replace_accepted_file(self):
        accepted = Path(self.submit(ALL)["path"])
        before = self.path.read_bytes()
        self.assertFalse(self.submit(FIRST)["saved"])
        self.assertEqual(accepted.read_text(encoding="utf-8"), ALL)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(assert_l2_complete(self.case)["ok"])

    def test_old_manifest_and_completed_flags_are_not_proof(self):
        f = Path(self.submit(ALL)["path"])
        f.write_text(FIRST+"\n"+LAST, encoding="utf-8")
        manifest = self.db / "distillation_manifest.json"
        info = json.loads(manifest.read_text(encoding="utf-8"))
        for task in info["tasks"].values():
            task.pop("sha256")
            task.pop("plan_id")
        manifest.write_text(json.dumps(info), encoding="utf-8")
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data.pop("plan_id")
        data["tasks"][0]["unit_ids"] = ["U001", "U003"]
        self.path.write_text(json.dumps(data), encoding="utf-8")
        result = assert_l2_complete(self.case)
        self.assertFalse(result["ok"])
        self.assertIn("U002", str(result["errors"]))

    def test_recheck_changed_file_and_missing_file(self):
        f = Path(self.submit(ALL)["path"])
        f.write_text(ALL+"\n修改。", encoding="utf-8")
        self.assertFalse(assert_l2_complete(self.case)["ok"])
        f.unlink()
        self.assertFalse(assert_l2_complete(self.case)["ok"])

    def test_plan_mismatch(self):
        for args in (("fake", "卷1", 1, 3), ("DISTILL-卷1", "卷2", 1, 3),
                     ("DISTILL-卷1", "卷1", 1, 2)):
            with self.assertRaises(LedgerError):
                write_l2_distilled_md(self.case, *args, ALL)
        self.path.write_text("{", encoding="utf-8")
        self.assertFalse(assert_l2_complete(self.case)["ok"])

    def test_reingest_same_coordinates_does_not_reuse_manifest(self):
        self.submit(ALL)
        self.plan()
        self.assertFalse(assert_l2_complete(self.case)["ok"])

    def test_shared_unit_needs_both_segments(self):
        self.plan(52, [(1, 52)])
        self.assertTrue(self.submit("[UNIT:U001 | 卷1 P1-50]\n前段。")["ok"])
        result = assert_l2_complete(self.case)
        self.assertIn("U001", result["pending_units"])
        self.assertEqual(result["coverage"]["卷1"]["missing_pages"], [51, 52])
        self.assertTrue(self.submit("[UNIT:U001 | 卷1 P51-52]\n后段。", 1)["ok"])
        self.assertTrue(assert_l2_complete(self.case)["ok"])

    def test_four_digit_ids_are_distinct(self):
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["units"][0]["unit_id"] = "U1000"
        data["tasks"][0]["unit_ids"][0] = "U1000"
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.assertTrue(self.submit(ALL.replace("U001", "U1000"))["ok"])
        self.assertTrue(assert_l2_complete(self.case)["ok"])

    def test_broken_plan_or_manifest_must_not_pass(self):
        self.submit(ALL)
        manifest = self.db / "distillation_manifest.json"
        manifest.write_text('{"tasks": ["wrong"]}', encoding="utf-8")
        self.assertFalse(assert_l2_complete(self.case)["ok"])
        self.path.unlink()
        self.assertFalse(assert_l2_complete(self.case)["ok"])

    def test_unlisted_page_gets_independent_id(self):
        self.plan(3, [(1, 1), (3, 3)])
        text = FIRST+"\n"+LAST.replace("U003", "U002")
        self.assertEqual(self.submit(text)["missing_pages"], [2])
        self.assertTrue(self.submit(text+"\n[UNIT:U003 | 卷1 P2]\n未编目附件。")["ok"])
        self.assertTrue(assert_l2_complete(self.case)["ok"])

    def test_mcp_reports_missing_unit_and_prevents_next_stage(self):
        (self.case / "intake.json").write_text(json.dumps({
            "privacy_disclaimer_acknowledged": True,
            "privacy_disclaimer_acknowledged_at": "2026-12-12T00:00:00+08:00",
            "visual_privacy_mode": "MODE_A_ZERO_CLOUD_IMAGE", "case_type": "civil"}))
        with patch.dict(os.environ, {"OPENLAWYER_HOME": str(self.case.parent / "home")}):
            params = dict(case_dir=str(self.case), stage="l2_distill", task_id="DISTILL-卷1",
                          logical_vol="卷1", page_start=1, page_end=3, markdown_content=FIRST+"\n"+LAST)
            rejected = tool_validate_and_reconcile_ledgers(params)
            self.assertFalse(rejected["ok"])
            self.assertEqual(rejected["result"]["missing_units"], ["U002"])
            with self.assertRaises(ToolError) as err:
                tool_validate_and_reconcile_ledgers({"case_dir": str(self.case)})
            self.assertEqual(err.exception.code, "L2_DISTILLATION_INCOMPLETE")
            params["markdown_content"] = ALL
            self.assertTrue(tool_validate_and_reconcile_ledgers(params)["coverage"]["ok"])


class BindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1] / "benchmarks"
        cls.ground = json.loads((root / "ground_truth.json").read_text(encoding="utf-8"))
        cls.score = staticmethod(runpy.run_path(str(root / "score_submission.py"))["score_text"])

    def point(self, text):
        return next(x for x in self.score(text, self.ground)["details"] if x["id"] == "P16")

    def test_dates_by_role_not_order(self):
        for text in ("红章压住日期，章面为2023年11月2日，主合同载明2024年3月18日。",
                     "合同签订日期：2024-03-18，红章压住落款，章面日期为2023/11/02。"):
            self.assertEqual(self.point(text)["score"], 4)

    def test_swapped_dates_and_conflicting_claims(self):
        wrong = "红章压住日期，章面为2024年3月18日，主合同载明2023年11月2日。"
        for text in (wrong, wrong+"章面2023年11月2日，合同2024年3月18日。"):
            result = self.point(text)
            self.assertEqual(result["date_binding"]["status"], "conflict")
            self.assertFalse(result["full"])
            self.assertEqual(result["score"], 0)

    def test_keywords_alone_require_review(self):
        r = self.point("2023年11月2日 2024年3月18日 压")
        self.assertFalse(r["full"])
        self.assertEqual(r["date_binding"]["status"], "review")

    def test_perfect_reference_answers(self):
        answers = "\n".join(p["answer"] + " " + " ".join(p["tokens"]) for p in self.ground["points"])
        self.assertEqual(self.score(answers, self.ground)["matched_points"], 28)
