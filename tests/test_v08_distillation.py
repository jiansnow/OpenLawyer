"""Hermetic source-refresh and visual-coverage tests. All inputs are synthetic."""
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openlawyer.ledger_engine import assert_l2_complete
from openlawyer.mcp_server import (ToolError, tool_ingest_volumes, tool_read_l2_chunks,
                                  tool_validate_and_reconcile_ledgers, tool_inspect_visual_pages)
from openlawyer.volume_scanner import full_sha256


class RefreshTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        env = patch.dict(os.environ, OPENLAWYER_HOME=str(home / "home"))
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("OPENLAWYER_MASTER_KEY_PATH", None)
        self.case = home / "case"
        self.src = self.case / "source"
        self.src.mkdir(parents=True)
        self.db = self.case / "01_ledger_db"
        self.args = {"case_dir": str(self.case)}
        (self.case / "intake.json").write_text(json.dumps(dict(privacy_disclaimer_acknowledged=True,
            privacy_disclaimer_acknowledged_at="2026-12-01T00:00:00+08:00",
            visual_privacy_mode="MODE_A_ZERO_CLOUD_IMAGE", case_type="civil")), encoding="utf-8")

    def put(self, name="卷1.txt", text="MONDAY"):
        p = self.src / name
        p.write_text(text, encoding="utf-8")
        return p

    def ingest(self, **kw):
        self.res = tool_ingest_volumes(dict(self.args, **kw))
        self.plan = self.res["distillation_plan"]
        return self.res

    def read(self, index=0):
        return tool_read_l2_chunks(dict(self.args, task_id=self.plan["tasks"][index]["task_id"]))["chunks"]

    def submit(self, index=0, **kw):
        t = self.plan["tasks"][index]
        text = "\n".join("[UNIT:{} | {} P{}-{}]\nSynthetic record.".format(
            uid, t["logical_vol"], t["pdf_page_start"], t["pdf_page_end"]) for uid in t["unit_ids"])
        args = dict(self.args, stage="l2_distill", task_id=t["task_id"], plan_id=self.plan["plan_id"],
                    logical_vol=t["logical_vol"], page_start=t["pdf_page_start"], page_end=t["pdf_page_end"],
                    markdown_content=text)
        args.update(kw)
        return tool_validate_and_reconcile_ledgers(args)

    def test_same_filename_invalidates_changed_source_and_stale_plan(self):
        path = self.put()
        self.ingest()
        old = self.plan["plan_id"]
        self.assertTrue(self.submit()["coverage"]["ok"])
        path.write_text("FRIDAY", encoding="utf-8")
        self.assertFalse(assert_l2_complete(self.case)["ok"])
        self.assertEqual(self.ingest(ingest_mode="append")["changes"]["replaced"], ["卷1"])
        self.assertEqual(self.read()[0]["text_masked"], "FRIDAY")
        self.assertFalse(assert_l2_complete(self.case)["ok"])
        with self.assertRaises(ToolError):
            self.submit(plan_id=old)
        self.assertTrue(self.submit()["coverage"]["ok"])

    def test_task_read_filters_volume_and_fallback(self):
        self.put()
        self.put("卷2.txt", "FRIDAY")
        self.ingest()
        self.assertEqual([c["logical_vol"] for c in self.read()], ["卷1"])
        for t in self.plan["tasks"]:
            t.pop("chunk_ids")
        (self.db / "distillation_plan.json").write_text(json.dumps(self.plan), encoding="utf-8")
        self.assertEqual([c["logical_vol"] for c in self.read(1)], ["卷2"])

    def test_extra_source_reuses_only_verified_drafts_and_toc(self):
        self.put()
        self.ingest(toc_texts={"卷1": "1 合同 1 1"})
        self.assertTrue(self.submit()["coverage"]["ok"])
        (self.case / "second").mkdir()
        (self.case / "second" / "卷2.txt").write_text("FRIDAY", encoding="utf-8")
        self.ingest(ingest_mode="append", source_dir=str(self.case / "second"))
        self.assertEqual(self.res["reused_tasks"], ["DISTILL-卷1"])
        self.assertEqual(self.res["toc"]["entry_count"], 1)
        self.assertTrue(self.submit(1)["coverage"]["ok"])
        next((self.db / "l2_distilled").glob("*卷1*")).write_text("missing", encoding="utf-8")
        self.ingest(ingest_mode="append")
        self.assertNotIn("DISTILL-卷1", self.res["reused_tasks"])

    def test_confirmed_removal_drops_old_chunks_and_flags_outputs(self):
        self.put()
        path = self.put("卷2.txt", "FRIDAY")
        self.ingest()
        path.unlink()
        with self.assertRaises(ValueError):
            self.ingest(ingest_mode="append")
        self.ingest(ingest_mode="append", confirm_removed=True)
        self.assertEqual(self.res["changes"]["removed"], ["卷2"])
        self.assertNotIn("FRIDAY", (self.db / "l2_chunks.jsonl").read_text(encoding="utf-8"))
        self.assertIn("卷2", self.res["review_volumes"])

    def test_no_duplicate_electronic_records(self):
        self.put("电1.csv", "field\n合同收据\n")
        self.ingest()
        self.ingest(ingest_mode="append")
        conn = sqlite3.connect(self.db / "electronic_records.sqlite")
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT count(*) FROM records").fetchone()[0], 1)

    def test_visual_manual_gate_and_identification_roster(self):
        self.put()
        self.ingest(visual_pages=[dict(logical_vol="卷1", pdf_page=1)])
        vid = self.plan["visual_units"][0]["visual_id"]
        self.assertFalse(self.submit()["ok"])
        with self.assertRaises(ToolError):
            tool_inspect_visual_pages(dict(self.args, user_confirmed_vision=True))
        r = dict(visual_id=vid, kind="辨认", method="manual", location="P1 A", description="两幅照片",
                 review="已人工核图", expected=2)
        self.assertFalse(self.submit(visual_reviews=[r])["ok"])
        cand = dict(group="A", number="01", person_code="P01", identity_check="一致", source="卷1 P1")
        r["candidates"] = [cand, cand]
        self.assertFalse(self.submit(visual_reviews=[r])["ok"])
        r["candidates"][1] = dict(cand, number="02", person_code="P02")
        self.assertTrue(self.submit(visual_reviews=[r])["coverage"]["ok"])
        m = self.db / "distillation_manifest.json"
        m.write_text(m.read_text(encoding="utf-8").replace("P02", "P03"), encoding="utf-8")
        self.assertFalse(assert_l2_complete(self.case)["ok"])

    def test_corrupt_manifest_stops_refresh(self):
        self.put()
        self.ingest()
        m = self.db / "distillation_manifest.json"
        m.write_bytes(b"{")
        with self.assertRaises(ToolError):
            self.ingest(ingest_mode="append")
        self.assertEqual(m.read_bytes(), b"{")

    def test_full_fingerprint(self):
        path = self.put()
        pad = b"A" * 1100000
        path.write_bytes(pad + b"x" + pad)
        old = full_sha256(path)
        path.write_bytes(pad + b"y" + pad)
        self.assertNotEqual(full_sha256(path), old)

    def test_multivolume_pages_and_replacement(self):
        def extract(files, **kw):
            return {"pages": [dict(original_filename=p.name, logical_vol=p.stem, pdf_page=i, inner_page=i,
                                   text=p.read_text(encoding="utf-8") if i == 2 else "other",
                                   visual_flag="GREEN") for p in files for i in (1, 2, 3)]}
        # This fixture simulates the text layer of three pages, not a renderable PDF.
        def screen(path, vol, rows):
            return [dict(logical_vol=vol,pdf_page=r["pdf_page"],elements=[],needs_review=False,
                         scan_status="checked") for r in rows]
        with patch("openlawyer.ocr_engine.extract_pages", side_effect=extract), \
                patch("openlawyer.page_review.screen_document",side_effect=screen):
            p = self.put("卷1.pdf", "%PDF-1.4 MONDAY")
            self.ingest()
            self.assertTrue(self.submit()["coverage"]["ok"])
            p.write_text("%PDF-1.4 FRIDAY", encoding="utf-8")
            self.ingest(ingest_mode="append")
            self.assertIn("FRIDAY", self.read()[0]["text_masked"])
            self.assertTrue(self.submit()["coverage"]["ok"])
            self.src = self.case / "batch2"
            self.src.mkdir()
            self.put("卷2.pdf", "%PDF-1.4 SATURDAY")
            self.ingest(ingest_mode="append", source_dir=str(self.src))
            self.assertEqual([t["pdf_page_end"] for t in self.plan["tasks"]], [3, 3])
            self.assertTrue(self.submit(1)["coverage"]["ok"])

    def test_append_retains_manual_review_and_checks_source_pages(self):
        self.put()
        self.ingest(visual_pages=[dict(logical_vol="卷1", pdf_page=1)])
        vid = self.plan["visual_units"][0]["visual_id"]
        review = dict(visual_id=vid, kind="印章", method="manual", location="页尾",
                      description="圆章", review="印文与落款相符")
        self.assertTrue(self.submit(visual_reviews=[review])["coverage"]["ok"])
        self.ingest(ingest_mode="append")
        self.assertEqual(self.res["reused_tasks"], ["DISTILL-卷1"])
        self.assertEqual(self.res["red_count"], 0)
        (self.case / "00_raw_masked" / "pages.json").write_text("{}", encoding="utf-8")
        self.assertFalse(assert_l2_complete(self.case)["ok"])
        with self.assertRaises(ToolError):
            self.ingest(ingest_mode="append")

    def test_approved_visual_lookup_and_separate_acceptance(self):
        self.put()
        intake = self.case / "intake.json"
        intake.write_text(intake.read_text(encoding="utf-8").replace(
            "MODE_A_ZERO_CLOUD_IMAGE","MODE_B_HYBRID"), encoding="utf-8")
        self.ingest(visual_pages=[dict(logical_vol="卷1", pdf_page=1)])
        args = dict(self.args, user_confirmed_vision=True)
        with self.assertRaises(ToolError):
            tool_inspect_visual_pages(args)
        with self.assertRaises(ToolError):
            tool_inspect_visual_pages(dict(args, pages=[dict(logical_vol="卷1",pdf_page=4)]))
        args.update(action="save_findings", pages=[dict(logical_vol="卷1",pdf_page=1)],
                    findings={"detail":"synthetic"})
        self.assertTrue(tool_inspect_visual_pages(args)["ok"])
        self.assertIn("synthetic", str(self.read()))
        self.assertFalse(self.submit()["ok"])
        with self.assertRaises(ToolError):
            tool_validate_and_reconcile_ledgers(dict(self.args, skip_l2_barrier=True))

    def test_masked_draft_no_home_path_in_submission(self):
        (self.case / "本地必脱敏名单.txt").write_text("王某某", encoding="utf-8")
        self.put(text="王某某")
        self.ingest()
        result = self.submit(markdown_content="[UNIT:U001 | 卷1 P1 | 证据]\n王某某提交。")
        self.assertTrue(result["ok"])
        self.assertNotIn(str(self.case), str(result))
        draft = next((self.db / "l2_distilled").glob("*.md"))
        self.assertNotIn("王某某", draft.read_text(encoding="utf-8"))

    def test_cursor_returns_every_chunk_even_after_second_batch(self):
        self.put(text="A"*24000+"LAST")
        self.ingest()
        for key, value in (("task_id", self.plan["tasks"][0]["task_id"]),
                           ("unit_id", self.plan["units"][0]["unit_id"])):
            args = dict(self.args, **{key: value})
            parts = []
            for _ in range(8):
                result = tool_read_l2_chunks(args)
                parts.extend(c["text_masked"] for c in result["chunks"])
                if result["next_cursor"] is None:
                    self.assertEqual(result["remaining_chunks"], 0)
                    break
                args["cursor"] = result["next_cursor"]
            self.assertEqual("".join(parts), "A"*24000+"LAST")

    def test_new_file_after_acceptance_needs_refresh(self):
        self.put()
        self.ingest(recursive=True)
        self.assertTrue(self.submit()["coverage"]["ok"])
        (self.src / "batch").mkdir()
        self.put("batch/卷2.txt", "NEW")
        self.assertFalse(assert_l2_complete(self.case)["ok"])
        self.ingest(ingest_mode="append", recursive=True)
        self.assertTrue(self.submit(1)["coverage"]["ok"])

    def test_text_intake_cannot_opt_out_of_coverage(self):
        self.put()
        self.ingest()
        with self.assertRaises(ToolError):
            tool_validate_and_reconcile_ledgers(dict(self.args, skip_l2_barrier=True))

    def test_confirmed_review_requires_same_page_finding(self):
        self.put()
        intake = self.case / "intake.json"
        intake.write_text(intake.read_text(encoding="utf-8").replace(
            "MODE_A_ZERO_CLOUD_IMAGE", "MODE_B_HYBRID"), encoding="utf-8")
        pages = [dict(logical_vol="卷1", pdf_page=1)]
        self.ingest(visual_pages=pages)
        r = dict(visual_id=self.plan["visual_units"][0]["visual_id"], kind="签字",
                 location="页尾", description="签字两处", review="见落款", method="confirmed_vision")
        with self.assertRaises(ToolError):
            self.submit(visual_reviews=[r])
        tool_inspect_visual_pages(dict(self.args, action="save_findings", pages=pages,
                                      user_confirmed_vision=True, findings={"signature":"synthetic"}))
        self.assertTrue(self.submit(visual_reviews=[r])["coverage"]["ok"])
