# -*- coding: utf-8 -*-
"""MCP 协议与隐私单向门的真实流端到端测试。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from openlawyer.excel_exporter import get_sheets  # noqa: E402


def _env(home: Path) -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    env["OPENLAWYER_HOME"] = str(home)
    env["PYTHONUNBUFFERED"] = "1"
    return env


class _McpStreamClient:
    """真实子进程 + stdin/stdout 管道，按 MCP 客户端方式逐条收发。"""

    def __init__(self, home: Path):
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "openlawyer.mcp_server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            cwd=str(ROOT),
            env=_env(home),
        )
        self.frames = []
        self._id = 0
        self.initialize()

    def _write(self, message):
        self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def request(self, method, params=None):
        self._id += 1
        message = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            message["params"] = params
        self._write(message)
        line = self.proc.stdout.readline()
        if not line:
            raise AssertionError("MCP server closed stdout before response")
        self.frames.append(line)
        response = json.loads(line)
        if response.get("jsonrpc") != "2.0":
            raise AssertionError("非 JSON-RPC 帧: {!r}".format(line[:200]))
        return response

    def notify(self, method, params=None):
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self._write(message)

    def initialize(self):
        response = self.request("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "stream-test", "version": "1.0"},
        })
        self.notify("notifications/initialized")
        return response

    def call_tool(self, name, arguments):
        response = self.request("tools/call", {"name": name, "arguments": arguments})
        result = response.get("result") or {}
        text = ""
        content = result.get("content") or []
        if content and isinstance(content[0], dict):
            text = str(content[0].get("text") or "")
        return response, result, text

    def close(self):
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        stderr = self.proc.stderr.read() if self.proc.stderr else ""
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        return stderr


def _run_static(payloads, framing="newline"):
    if framing == "newline":
        raw = ("\n".join(json.dumps(item, ensure_ascii=False) for item in payloads) + "\n").encode("utf-8")
    else:
        chunks = []
        for item in payloads:
            body = json.dumps(item, ensure_ascii=False).encode("utf-8")
            chunks.append(b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body)
        raw = b"".join(chunks)
    home = Path(tempfile.mkdtemp(prefix="ol-mcp-static-home-"))
    try:
        return subprocess.run(
            [sys.executable, "-m", "openlawyer.mcp_server"],
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(ROOT),
            env=_env(home),
            timeout=60,
        )
    finally:
        shutil.rmtree(home, ignore_errors=True)


class TestMcpFraming(unittest.TestCase):
    def test_newline_frames_are_json_rpc_only(self):
        proc = _run_static([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "unittest", "version": "1.0"},
            }},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "prompts/list"},
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        responses = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines() if line.strip()]
        self.assertEqual([item["id"] for item in responses], [1, 2, 3])
        tools = [item["name"] for item in responses[1]["result"]["tools"]]
        self.assertEqual(len(tools), 10)
        self.assertEqual([name for name in tools if name.startswith("openlawyer_read_")], ["openlawyer_read_l2_chunks"])
        self.assertEqual(responses[2]["result"]["prompts"][0]["name"], "openlawyer_workflow")
        self.assertFalse(proc.stderr)

    def test_content_length_frames(self):
        proc = _run_static([{
            "jsonrpc": "2.0", "id": 7, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "unittest", "version": "1.0"}},
        }], framing="content-length")
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        header_end = proc.stdout.find(b"\r\n\r\n")
        self.assertGreater(header_end, 0)
        header = proc.stdout[:header_end].decode("ascii")
        body_length = int([line.split(":", 1)[1] for line in header.splitlines()
                           if line.lower().startswith("content-length")][0])
        body = proc.stdout[header_end + 4:header_end + 4 + body_length]
        response = json.loads(body.decode("utf-8"))
        self.assertEqual(response["id"], 7)
        self.assertEqual(response["result"]["protocolVersion"], "2025-03-26")


class TestMcpEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ol-mcp-e2e-"))
        self.home = self.tmp / "home"
        self.case = self.tmp / "case"
        self.source = self.case / "source"
        self.home.mkdir()
        self.source.mkdir(parents=True)
        self.true_name = "王某某"
        self.true_name_2 = "李某某"
        self.id_card = "110101198801021234"
        self.door = "某小区3号楼201室"
        (self.case / "本地必脱敏名单.txt").write_text(
            "{}\n{}\n".format(self.true_name, self.true_name_2), encoding="utf-8"
        )
        (self.source / "王某某民间借贷卷一.txt").write_text(
            "民事起诉状\n"
            "原告：王某某，男，1988年1月2日出生，身份证号{}，"
            "住北京市朝阳区某街道{}。\n"
            "被告：李某某，住北京市海淀区另一小区。\n"
            "事实：王某某向李某某出借100000元。\n".format(self.id_card, self.door),
            encoding="utf-8",
        )
        self.client = None

    def tearDown(self):
        if self.client is not None:
            self.client.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _assert_no_true_data(self, value):
        raw = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
        self.assertEqual(raw.count(self.true_name), 0, raw[:500])
        self.assertEqual(raw.count(self.true_name_2), 0, raw[:500])
        self.assertEqual(raw.count(self.id_card), 0, raw[:500])
        self.assertEqual(raw.count(self.door), 0, raw[:500])

    def test_full_stream_privacy_delivery_and_stdout(self):
        self.client = _McpStreamClient(self.home)

        # 1) 未确认免责声明时，ingest 必须被硬拦截。
        init_false, result_false, _text_false = self.client.call_tool(
            "openlawyer_init_case", {"case_dir": str(self.case)}
        )
        self.assertFalse(result_false.get("isError"), result_false)
        payload_false = json.loads(_text_false)
        self.assertTrue(payload_false.get("awaiting_acknowledgement"))
        blocked, result_blocked, text_blocked = self.client.call_tool(
            "openlawyer_ingest_volumes", {"case_dir": str(self.case)}
        )
        self.assertTrue(result_blocked.get("isError"), result_blocked)
        self.assertIn("intake", text_blocked.lower())

        # 2) 确认免责后，真实流调用 init → ingest → read。
        ack, result_ack, text_ack = self.client.call_tool("openlawyer_init_case", {
            "case_dir": str(self.case),
            "acknowledge_disclaimer": True,
            "visual_privacy_mode": "MODE_A_ZERO_CLOUD_IMAGE",
            "case_type": "civil",
        })
        self.assertFalse(result_ack.get("isError"), result_ack)
        self._assert_no_true_data(text_ack)

        ingest, result_ingest, text_ingest = self.client.call_tool("openlawyer_ingest_volumes", {
            "case_dir": str(self.case),
            "toc_texts": {"卷1": "1 王某某供述 1 1"},
        })
        self.assertFalse(result_ingest.get("isError"), result_ingest)
        self._assert_no_true_data(text_ingest)
        ingest_payload = json.loads(text_ingest)
        self.assertTrue(ingest_payload.get("ok"), text_ingest[:1000])
        self.assertIn("【人", ingest_payload["volumes"][0]["display_filename"])
        self.assertTrue((self.case / "01_ledger_db" / "l2_chunks.jsonl").exists())

        read, result_read, text_read = self.client.call_tool("openlawyer_read_l2_chunks", {
            "case_dir": str(self.case),
            "batch_index": 0,
            "max_chars": 8000,
        })
        self.assertFalse(result_read.get("isError"), result_read)
        self._assert_no_true_data(text_read)
        read_payload = json.loads(text_read)
        self.assertGreaterEqual(read_payload["chunk_count"], 1)
        chunk = read_payload["chunks"][0]
        code_match = re.search(r"【人[2-9A-HJ-NP-Z]{6}】", chunk["text_masked"])
        self.assertIsNotNone(code_match, chunk["text_masked"][:500])
        person_code = code_match.group(0)

        # 3) 目录基准已由 ingest 落盘；读取本地基准（测试进程本地，不交给模型）。
        toc = json.loads((self.case / "01_ledger_db" / "toc_baseline.json").read_text(encoding="utf-8"))
        entries = [entry for volume in toc["volumes"].values() for entry in volume["entries"]]
        self.assertGreaterEqual(len(entries), 1)
        summary = entries[0]["name"]

        # Complete the registered task over the same public MCP connection.
        plan = ingest_payload["distillation_plan"]
        task = plan["tasks"][0]
        _, accepted, saved = self.client.call_tool("openlawyer_validate_and_reconcile_ledgers", {
            "case_dir": str(self.case), "stage": "l2_distill", "plan_id": plan["plan_id"],
            "task_id": task["task_id"], "logical_vol": task["logical_vol"],
            "page_start": 1, "page_end": 1,
            "markdown_content": "[UNIT:U001 | 卷1 P1 | 诉状]\n" + chunk["text_masked"],
        })
        self.assertFalse(accepted.get("isError"), saved)
        self._assert_no_true_data(saved)
        self.assertTrue(json.loads(saved)["coverage"]["ok"], saved)

        # 4) 写 L0 全局总账与 L1 分类分账，建立可交付的对账报告。
        l0 = (
            "# L0 全局总账\n\n"
            "## 案件事实时间线\n\n"
            "| 日期 | 事实 |\n|---|---|\n| 2024-01-01 | 借款交付 |\n\n"
            "## 诉讼/办案程序时间线\n\n"
            "| 日期 | 程序 |\n|---|---|\n| 2024-02-01 | 立案 |\n\n"
            "## 证据缺口\n\n- 无\n"
        )
        validate, result_validate, text_validate = self.client.call_tool(
            "openlawyer_validate_and_reconcile_ledgers", {
                "case_dir": str(self.case),
                "l1_entries": [{
                    "name": summary,
                    "summary": summary,
                    "chunk_ids": [chunk["chunk_id"]],
                    "evidence_type": "其他",
                }],
                "l0_markdown": l0,
                "excel_count": 1,
            }
        )
        self.assertFalse(result_validate.get("isError"), result_validate)
        self._assert_no_true_data(text_validate)
        validate_payload = json.loads(text_validate)
        self.assertTrue(validate_payload["l1"]["ok"], validate_payload["l1"])
        self.assertTrue(validate_payload["l0"]["ok"], validate_payload["l0"])
        self.assertTrue(validate_payload["reconcile"]["ok"], validate_payload["reconcile"])

        # 5) 代号版 Excel / DOCX 交付，本地还原真名。
        from openlawyer.mcp_server import _make_masker
        with mock.patch.dict(os.environ, {"OPENLAWYER_HOME": str(self.home)}):
            local_masker = _make_masker(self.case.resolve())
            li_code = local_masker.mask_text(self.true_name_2)
        sheets = {item["name"]: [] for item in get_sheets("civil")}
        excel_data = {
            "case_name": "测试案",
            "sheets": sheets,
        }
        documents = [
            {"filename": "民事起诉状.docx", "kind": "markdown",
             "markdown": "# 民事起诉状\n\n原告：" + person_code + "，被告：" + li_code + "。\n"},
            {"filename": "代理词.docx", "kind": "markdown",
             "markdown": "# 代理词\n\n请求支持原告" + person_code + "的诉讼请求。\n"},
            {"filename": "质证意见.docx", "kind": "markdown",
             "markdown": "# 质证意见\n\n对被告" + li_code + "提交的证据发表意见。\n"},
        ]
        catalog = {
            "entries": [
                {"seq": 1, "name": "借条", "purpose": "证明借款", "page": "卷1 P1"},
                {"seq": 2, "name": "银行流水", "purpose": "证明交付", "page": "卷1 P1"},
            ],
            "case_caption": "测试案证据目录",
        }
        deliver, result_deliver, text_deliver = self.client.call_tool("openlawyer_deliver_package", {
            "case_dir": str(self.case),
            "case_type": "civil",
            "excel_data": excel_data,
            "documents": documents,
            "evidence_catalog": catalog,
            "regenerate_pleadings": True,
        })
        self.assertFalse(result_deliver.get("isError"), result_deliver)
        self._assert_no_true_data(text_deliver)
        deliver_payload = json.loads(text_deliver)
        self.assertTrue(deliver_payload["ok"], deliver_payload)
        self.assertEqual(deliver_payload["residual_codes"], 0)
        delivered = self.case / "03_deliverables_restored"
        xlsx_files = list(delivered.glob("*.xlsx"))
        docx_files = list(delivered.glob("*.docx"))
        self.assertEqual(len(xlsx_files), 1)
        self.assertGreaterEqual(len(docx_files), 4)
        self.assertFalse(list(delivered.rglob("*.md")))
        from openlawyer.docx_builder import docx_text
        restored_text = "\n".join(docx_text(path) for path in docx_files)
        self.assertIn(self.true_name, restored_text)
        self.assertIn(self.true_name_2, restored_text)

        # 6) 独立复核；返回帧同样不得含真名。
        verify, result_verify, text_verify = self.client.call_tool("openlawyer_verify_delivery", {
            "case_dir": str(self.case),
        })
        self.assertFalse(result_verify.get("isError"), result_verify)
        self._assert_no_true_data(text_verify)
        verify_payload = json.loads(text_verify)
        self.assertEqual(verify_payload["residual_codes"], 0)

        # 7) 全部 stdout 帧合法 JSON-RPC，stderr 无杂散输出。
        for frame in self.client.frames:
            parsed = json.loads(frame)
            self.assertEqual(parsed["jsonrpc"], "2.0")
        stderr = self.client.close()
        self.client = None
        self.assertEqual(stderr, "", stderr[:1000])


if __name__ == "__main__":
    unittest.main()
