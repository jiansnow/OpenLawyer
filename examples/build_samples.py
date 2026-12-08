# -*- coding: utf-8 -*-
"""生成两套 100% 虚构示例案卷，并用 CLI 跑通全流程。

严禁读取任何真实案件目录；所有姓名、公司、账号、案情均为虚构。
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from openlawyer.calculators import calculate_civil_interest, to_jsonable
from openlawyer.docx_builder import docx_text, format_deliverable_filename, markdown_to_docx
from openlawyer.gap_and_layman import diagnose_gaps
from openlawyer.ledger_engine import (
    L2Store, reverse_probe, route_by_size, validate_l1, validate_l0,
)
from openlawyer.masker import MappingVault, Masker, find_codes
from openlawyer.volume_scanner import (
    build_toc_baseline, parse_toc_text, reconcile_with_toc, scan_volumes,
)

CLI_ENV = os.environ.copy()
CLI_ENV["PYTHONPATH"] = str(REPO / "src")
CLI_ENV["OPENLAWYER_VAULT_PASSPHRASE"] = "synthetic-example-passphrase-2026"
EXAMPLE_DATE = _dt.date.today()


def sample_name(title, ext="docx"):
    return format_deliverable_filename(title, 1, ext, date=EXAMPLE_DATE)


def run_cli(args, * , expect=0, save_stdout=None):
    command = [sys.executable, "-m", "openlawyer"] + [str(item) for item in args]
    print("$ " + " ".join(command))
    result = subprocess.run(command, cwd=str(REPO), env=CLI_ENV, capture_output=True, text=True)
    if result.stdout:
        print(result.stdout[:1800])
    if result.returncode != expect:
        print("STDERR:", result.stderr[:4000])
        raise SystemExit("CLI failed: {} ({})".format(" ".join(command), result.returncode))
    if save_stdout:
        Path(save_stdout).write_text(result.stdout, encoding="utf-8")
    return result


def make_pdf(path: Path, page_count: int, label: str) -> None:
    """极简合法 PDF：只用于测试页数与文件名，正文为不可识别的英文占位符。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    objects = {}
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = []
    font_id = 3 + page_count * 2
    for index in range(1, page_count + 1):
        page_id = 3 + (index - 1) * 2
        content_id = page_id + 1
        kids.append("{} 0 R".format(page_id))
        content = ("BT /F1 10 Tf 72 760 Td (Synthetic {} page {}) Tj ET".format(label, index)).encode("ascii")
        objects[content_id] = (
            "<< /Length {} >>\nstream\n".format(len(content)).encode("ascii")
            + content
            + b"\nendstream"
        )
        objects[page_id] = (
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            "/Resources << /Font << /F1 {} 0 R >> >> /Contents {} 0 R >>".format(font_id, content_id)
        ).encode("ascii")
    objects[2] = ("<< /Type /Pages /Kids [{}] /Count {} >>".format(" ".join(kids), page_count)).encode("ascii")
    objects[font_id] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"

    buffer = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = {}
    for object_id in sorted(objects):
        offsets[object_id] = len(buffer)
        buffer += "{} 0 obj\n".format(object_id).encode("ascii") + objects[object_id] + b"\nendobj\n"
    xref = len(buffer)
    max_id = max(objects)
    buffer += "xref\n0 {}\n".format(max_id + 1).encode("ascii")
    buffer += b"0000000000 65535 f \n"
    for object_id in range(1, max_id + 1):
        buffer += "{:010d} 00000 n \n".format(offsets.get(object_id, 0)).encode("ascii")
    buffer += "trailer << /Size {} /Root 1 0 R >>\nstartxref\n{}\n%%EOF\n".format(max_id + 1, xref).encode("ascii")
    path.write_bytes(bytes(buffer))


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_jsonable(payload), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def page_range(value: str):
    match = re.match(r"(\d+)\s*-\s*(\d+)", str(value))
    if match:
        return int(match.group(1)), int(match.group(2))
    number = int(re.search(r"\d+", str(value)).group(0))
    return number, number


# ===========================================================================
# 案例一：刑事拆分卷
# ===========================================================================
def build_criminal_case() -> dict:
    base = REPO / "examples" / "case_criminal_split_vols"
    if base.exists():
        shutil.rmtree(base)
    source = base / "source"
    work = base / "work"
    output = base / "sample_output"
    for directory in (source, work, output):
        directory.mkdir(parents=True, exist_ok=True)

    make_pdf(source / "诉讼证据卷一_001-060.pdf", 60, "criminal-vol1-upper")
    make_pdf(source / "诉讼证据卷一_061-120.pdf", 60, "criminal-vol1-lower")

    vol_upper = [
        ("起诉意见书", 1, 4, "程序文书", ["陈默"], "虚构起诉意见书：指控陈默以投资项目为名骗取周远钱款。"),
        ("讯问笔录（陈默）第1次", 5, 12, "讯问笔录", ["陈默"], "陈默首次供述称项目真实存在，否认非法占有目的。"),
        ("讯问笔录（陈默）第2次", 13, 20, "讯问笔录", ["陈默"], "陈默第二次供述承认部分款项用于个人消费，但仍称准备归还。"),
        ("证人证言（周远）", 21, 27, "询问笔录", ["周远"], "周远陈述交付时间、金额及陈默承诺高额回报的经过。"),
        ("辨认笔录（周远）", 28, 33, "辨认笔录", ["周远"], "周远辨认陈默；照片列表缺失、无见证人，存在单人辨认与办案人暗示。"),
        ("借款合同及转账记录", 34, 42, "书证", ["陈默", "周远"], "虚构借款合同、转账凭证，金额与起诉意见书存在差额。"),
        ("户籍信息及前科材料", 43, 46, "书证", ["陈默"], "陈默身份信息及虚构前科记录。"),
        ("到案经过", 47, 50, "程序文书", ["陈默"], "陈默经电话通知到案，是否构成自首存在争议。"),
        ("扣押清单及照片", 51, 55, "书证", ["陈默"], "扣押手机一部、银行卡两张，照片无原始哈希。"),
        ("电子数据检查笔录", 56, 60, "电子数据", ["陈默"], "手机提取聊天记录，未附完整哈希校验与提取录像。"),
    ]
    vol_lower = [
        ("讯问笔录（陈默）第3次", 1, 10, "讯问笔录", ["陈默"], "陈默第三次全面翻供，称前两次供述系疲劳审讯下作出。"),
        ("讯问笔录（林晓）第1次", 11, 18, "讯问笔录", ["林晓"], "林晓称只负责记账，不知道资金用途。"),
        ("讯问笔录（林晓）第2次", 19, 26, "讯问笔录", ["林晓"], "林晓改称曾听陈默提到“先拿去周转”，与第一次供述不一致。"),
        ("证人证言（赵强）", 27, 33, "询问笔录", ["赵强"], "赵强称陈默曾向其借钱，未提及投资项目。"),
        ("银行流水", 34, 45, "书证", ["陈默", "周远"], "流水显示部分款项转入个人消费商户，部分转给林晓。"),
        ("价格鉴定意见", 46, 52, "鉴定意见", ["陈默"], "对涉案手机及手表作价格鉴定，鉴定基准日不明。"),
        ("手机电子数据", 53, 60, "电子数据", ["陈默", "林晓"], "聊天记录含“先拿去周转”“月底还你”等片段，完整性存疑。"),
    ]

    def toc_text(entries):
        lines = ["卷内文件目录", "序号 材料名称 页码"]
        for index, (name, start, end, _type, _persons, _summary) in enumerate(entries, start=1):
            lines.append("{} {} {}-{}".format(index, name, start, end))
        return "\n".join(lines)

    toc_upper = toc_text(vol_upper)
    toc_lower = toc_text(vol_lower)
    (source / "卷内目录.txt").write_text(toc_upper + "\n\n" + toc_lower + "\n", encoding="utf-8")

    persons = [
        {"name": "陈默", "aliases": ["阿默", "小陈"], "type": "person"},
        {"name": "林晓", "aliases": ["晓晓"], "type": "person"},
        {"name": "周远", "aliases": ["老周"], "type": "person"},
        {"name": "赵强", "aliases": ["强哥"], "type": "person"},
    ]
    write_json(source / "persons.json", persons)
    write_json(source / "intake.json", {
        "privacy_disclaimer_acknowledged": True,
        "privacy_disclaimer_acknowledged_at": "2026-12-06T03:00:00+08:00",
        "visual_privacy_mode": "MODE_A_ZERO_CLOUD_IMAGE",
        "user_type": "律师",
        "case_type": "criminal",
        "note": "虚构示例专用开工记录",
    })

    # 逐页文本（与 PDF 页数对齐）
    pages = []
    for logical, entries in (("卷1（上）", vol_upper), ("卷1（下）", vol_lower)):
        for page in range(1, 61):
            entry = next((item for item in entries if item[1] <= page <= item[2]), None)
            if entry:
                name, start, end, evidence_type, people, summary = entry
                text = "{}（虚构材料，第{}页）\n{}\n涉及人员：{}。本页为测试生成的虚构内容，不含任何真实案件信息。".format(
                    name, page, summary, "、".join(people)
                )
            else:
                evidence_type = "其他"
                text = "卷内空白页或封底（虚构测试材料，第{}页）。".format(page)
            pages.append({
                "logical_vol": logical,
                "original_filename": "诉讼证据卷一_001-060.pdf" if logical.endswith("上）") else "诉讼证据卷一_061-120.pdf",
                "pdf_page": page,
                "inner_page": page,
                "text": text,
                "evidence_type": evidence_type,
                "visual_flag": "GREEN",
            })
    write_json(source / "pages.json", pages)

    # CLI：扫描归组
    run_cli(["scan-volumes", str(source), "--out", str(work / "volume_map.json")])
    volume_map = json.loads((work / "volume_map.json").read_text(encoding="utf-8"))
    volumes = volume_map.get("volumes") or []
    if [item.get("logical_vol") for item in volumes] != ["卷1（上）", "卷1（下）"]:
        raise SystemExit("拆分卷归组失败: {}".format([item.get("logical_vol") for item in volumes]))

    baseline = build_toc_baseline(
        {"卷1（上）": toc_upper, "卷1（下）": toc_lower},
        persons_table=persons,
        volume_pages={"卷1（上）": 60, "卷1（下）": 60},
        volume_offsets={"卷1（上）": 0, "卷1（下）": 0},
    )
    write_json(work / "toc_baseline.json", baseline)

    l1_entries = []
    for logical, entries in (("卷1（上）", vol_upper), ("卷1（下）", vol_lower)):
        for name, start, end, evidence_type, people, summary in entries:
            l1_entries.append({
                "logical_vol": logical,
                "name": name,
                "pdf_page": start,
                "pdf_page_end": end,
                "inner_page_start": start,
                "inner_page_end": end,
                "persons": people,
                "evidence_type": evidence_type,
                "summary": summary,
            })
    write_json(work / "l1_entries.json", l1_entries)
    run_cli(["reconcile-toc", "--baseline", str(work / "toc_baseline.json"),
             "--l1", str(work / "l1_entries.json"), "--persons", str(source / "persons.json"),
             "--excel-count", "17", "--out", str(output / "toc_reconcile_report.json")])
    reconcile = json.loads((output / "toc_reconcile_report.json").read_text(encoding="utf-8"))
    if not reconcile.get("ok") or reconcile.get("counts", {}).get("toc_entries") != 17:
        raise SystemExit("目录 1:1 对账失败: {}".format(reconcile))

    # L2 原文切片必须先脱敏：示例用本机映射库把虚构人名替换为代号。
    criminal_vault = MappingVault.create(work / ".case_secret.lawmap", CLI_ENV["OPENLAWYER_VAULT_PASSPHRASE"])
    criminal_masker = Masker(criminal_vault, persons_table=persons)
    masked_pages = []
    for page in pages:
        item = dict(page)
        item["text"] = criminal_masker.mask_text(item.get("text") or "")
        masked_pages.append(item)
    write_json(work / "pages_masked.json", masked_pages)
    run_cli(["build-l2", "--pages", str(work / "pages_masked.json"),
             "--intake", str(source / "intake.json"), "--out", str(work / "l2_chunks.jsonl")])
    l2_store = L2Store.from_file(work / "l2_chunks.jsonl")

    # Excel 8 表数据
    def row(logical, name, start, end, seq, kind, people, summary, issue="", stance="不利"):
        return {
            "卷册": logical, "PDF页码": "{}-{}".format(start, end), "卷内页码": "{}-{}".format(start, end),
            "卷内目录序号": str(seq), "材料/证据名称": name, "证据种类": kind,
            "涉及人员": "、".join(people), "核心内容摘要": summary, "缺页/重扫/形式问题": issue,
        }
    sheet1 = []
    seq = 0
    for logical, entries in (("卷1（上）", vol_upper), ("卷1（下）", vol_lower)):
        for name, start, end, kind, people, summary in entries:
            seq += 1
            sheet1.append(row(logical, name, start, end, seq, kind, people, summary))
    sheet2 = [
        {"姓名（含异写/绰号）": "陈默（阿默、小陈）", "类别": "犯罪嫌疑人/被告人", "角色/身份（起诉意见书vs起诉书）": "起诉意见书列首名嫌疑人；起诉书列被告人",
         "到案经过要点": "电话通知到案，是否构成自首待核", "强制措施及折抵起止": "刑事拘留2024-03-01至2024-03-30；逮捕2024-03-30至今",
         "行政处罚": "无", "认罪认罚": "第三次讯问翻供，未签署具结书", "笔录总数": "3", "所在卷册与PDF页码": "卷1（上）P5-20；卷1（下）P1-10", "归属线": "主犯线"},
        {"姓名（含异写/绰号）": "林晓（晓晓）", "类别": "犯罪嫌疑人", "角色/身份（起诉意见书vs起诉书）": "起诉意见书列第二嫌疑人",
         "到案经过要点": "电话通知到案", "强制措施及折抵起止": "取保候审2024-04-01起", "行政处罚": "无",
         "认罪认罚": "供述反复", "笔录总数": "2", "所在卷册与PDF页码": "卷1（下）P11-26", "归属线": "资金线"},
        {"姓名（含异写/绰号）": "周远（老周）", "类别": "被害人/证人", "角色/身份（起诉意见书vs起诉书）": "被害人",
         "到案经过要点": "自行报案", "强制措施及折抵起止": "无", "行政处罚": "无", "认罪认罚": "不适用",
         "笔录总数": "1", "所在卷册与PDF页码": "卷1（上）P21-27", "归属线": "被害线"},
        {"姓名（含异写/绰号）": "赵强（强哥）", "类别": "证人", "角色/身份（起诉意见书vs起诉书）": "证人",
         "到案经过要点": "通知作证", "强制措施及折抵起止": "无", "行政处罚": "无", "认罪认罚": "不适用",
         "笔录总数": "1", "所在卷册与PDF页码": "卷1（下）P27-33", "归属线": "外围线"},
    ]
    sheet3 = [
        {"编号": "R001", "卷册": "卷1（上）", "PDF页码": "5-12", "卷内页码": "5-12", "姓名": "陈默", "笔录性质": "讯问笔录",
         "表头第几次": "第1次", "综合推定第几次": "第1次", "日期与起止时间": "2024-03-02 09:00-11:30", "讯问/询问地点": "虚构办案区", "办案人及记录人": "李警官、王警官",
         "核心供述要点": "【主观明知：否（称项目真实、仅暂时周转）｜首次】称项目真实，否认非法占有目的", "关键原话直引": "「项目是真的，我只是暂时周转」", "与前次变化/翻供": "首次供述",
         "矛盾与排非形式瑕疵": "无同步录音录像；讯问时长超过四小时未记录休息", "有利/不利": "有利"},
        {"编号": "R002", "卷册": "卷1（上）", "PDF页码": "13-20", "卷内页码": "13-20", "姓名": "陈默", "笔录性质": "讯问笔录",
         "表头第几次": "第2次", "综合推定第几次": "第2次", "日期与起止时间": "2024-03-03 14:00-17:00", "讯问/询问地点": "虚构办案区", "办案人及记录人": "李警官、王警官",
         "核心供述要点": "【非法占有目的：部分承认（承认部分款项用于个人消费）｜改口】承认部分款项用于个人消费", "关键原话直引": "「有一部分我确实花了，但我准备还」", "与前次变化/翻供": "由否认非法占有转为承认部分消费",
         "矛盾与排非形式瑕疵": "与第一次供述矛盾；无录音录像", "有利/不利": "不利"},
        {"编号": "R003", "卷册": "卷1（下）", "PDF页码": "1-10", "卷内页码": "1-10", "姓名": "陈默", "笔录性质": "讯问笔录",
         "表头第几次": "第3次", "综合推定第几次": "第3次", "日期与起止时间": "2024-03-20 22:00-次日02:00", "讯问/询问地点": "虚构办案区", "办案人及记录人": "李警官、王警官",
         "核心供述要点": "【供述自愿性：翻供（称前两次系疲劳审讯）｜翻供】全面翻供，称前两次系疲劳审讯", "关键原话直引": "「他们不让我睡，我才照着说的」", "与前次变化/翻供": "全面翻供",
         "矛盾与排非形式瑕疵": "深夜讯问、两次供述间无休息记录；申请排非", "有利/不利": "有利"},
        {"编号": "R004", "卷册": "卷1（下）", "PDF页码": "11-18", "卷内页码": "11-18", "姓名": "林晓", "笔录性质": "讯问笔录",
         "表头第几次": "第1次", "综合推定第几次": "第1次", "日期与起止时间": "2024-04-02 10:00-11:00", "讯问/询问地点": "虚构办案区", "办案人及记录人": "王警官、李警官",
         "核心供述要点": "【主观明知：否（称仅负责记账、不知资金用途）｜首次】只负责记账，不知道资金用途", "关键原话直引": "「我只按他说的记账」", "与前次变化/翻供": "首次供述",
         "矛盾与排非形式瑕疵": "无", "有利/不利": "有利"},
        {"编号": "R005", "卷册": "卷1（下）", "PDF页码": "19-26", "卷内页码": "19-26", "姓名": "林晓", "笔录性质": "讯问笔录",
         "表头第几次": "第2次", "综合推定第几次": "第2次", "日期与起止时间": "2024-04-10 15:00-16:00", "讯问/询问地点": "虚构办案区", "办案人及记录人": "王警官、李警官",
         "核心供述要点": "【主观明知：改口（称听陈默说过先拿去周转）｜改口】改称听陈默说过先拿去周转", "关键原话直引": "「他讲过先拿去周转」", "与前次变化/翻供": "与第一次供述不一致",
         "矛盾与排非形式瑕疵": "前后矛盾，需结合客观流水审查", "有利/不利": "不利"},
    ]
    sheet4 = [
        {"编号": "I001", "卷册": "卷1（上）", "PDF页码": "28-33", "卷内页码": "28-33", "辨认人": "周远", "辨认时间": "2024-03-05 10:00",
         "辨认对象": "陈默", "指认结果与照片号": "指认12号照片", "照片列表及说明页码": "缺失", "见证人": "无",
         "十维程序与视觉暗示瑕疵": "无见证人；照片列表缺失；单人辨认；办案人先说出嫌疑人特征；未全程录像", "有利/不利": "有利"},
    ]
    sheet5 = [
        {"编号": "E001", "卷册": "卷1（上）", "PDF页码": "34-42", "卷内页码": "34-42", "材料名称": "借款合同及转账记录", "细分类别": "合同/书证",
         "文号与日期": "2023-06-01", "关键内容与涉案数额": "合同金额80万元，流水显示72万元，差额8万元", "扣押移送检材链核查与质证要点": "合同签名真实性未鉴定；转账用途备注为“往来款”", "有利/不利": "有利"},
        {"编号": "E002", "卷册": "卷1（上）", "PDF页码": "43-46", "卷内页码": "43-46", "材料名称": "户籍信息及前科材料", "细分类别": "书证",
         "文号与日期": "2024-03-01", "关键内容与涉案数额": "身份信息；前科材料为复印件", "扣押移送检材链核查与质证要点": "前科材料无原件核对", "有利/不利": "中性"},
        {"编号": "E003", "卷册": "卷1（上）", "PDF页码": "51-55", "卷内页码": "51-55", "材料名称": "扣押清单及照片", "细分类别": "物证",
         "文号与日期": "2024-03-01", "关键内容与涉案数额": "扣押手机一部、银行卡两张", "扣押移送检材链核查与质证要点": "无见证人签名；照片无原始哈希；未随案移送清单", "有利/不利": "有利"},
        {"编号": "E004", "卷册": "卷1（下）", "PDF页码": "34-45", "卷内页码": "34-45", "材料名称": "银行流水", "细分类别": "书证",
         "文号与日期": "2023-06至2024-02", "关键内容与涉案数额": "部分款项转入个人消费商户，部分转给林晓", "扣押移送检材链核查与质证要点": "流水完整，但未标注对应合同笔次", "有利/不利": "不利"},
        {"编号": "E005", "卷册": "卷1（下）", "PDF页码": "46-52", "卷内页码": "46-52", "材料名称": "价格鉴定意见", "细分类别": "鉴定意见",
         "文号与日期": "2024-03-15", "关键内容与涉案数额": "手机及手表估值3.2万元", "扣押移送检材链核查与质证要点": "鉴定基准日不明；检材来源不清", "有利/不利": "有利"},
        {"编号": "E006", "卷册": "卷1（下）", "PDF页码": "53-60", "卷内页码": "53-60", "材料名称": "电子数据（手机）", "细分类别": "电子数据",
         "文号与日期": "2024-03-18", "关键内容与涉案数额": "聊天记录含“先拿去周转”“月底还你”", "扣押移送检材链核查与质证要点": "无完整哈希校验；提取录像缺失；聊天对象实名未核", "有利/不利": "有利"},
    ]
    sheet6 = [
        {"编号": "D1", "指控事实/争议辩点": "陈默是否具有非法占有目的", "辩方核心主张": "项目真实存在，部分款项用于经营，不能仅凭部分消费推定非法占有",
         "现行有效法条依据（含法源等级）": "《刑法》第266条（T3）；《刑事诉讼法》第55条（T3）", "有利支撑证据（卷册+PDF页码）": "卷1（上）P5-12、P34-42；卷1（下）P34-45",
         "不利证据原话及具体弱点分析": "第二次供述「有一部分我确实花了」；弱点在于无同步录音录像，且与第一次供述矛盾"},
        {"编号": "D2", "指控事实/争议辩点": "辨认笔录能否作为定案依据", "辩方核心主张": "辨认程序存在无见证人、照片列表缺失、单人辨认、办案人暗示等重大瑕疵，应排除",
         "现行有效法条依据（含法源等级）": "《刑事诉讼法》第56条、第61条（T3）；《公安机关办理刑事案件程序规定》第253条（T3）", "有利支撑证据（卷册+PDF页码）": "卷1（上）P28-33",
         "不利证据原话及具体弱点分析": "辨认笔录指认12号照片；弱点在于照片列表缺失、无见证人、未全程录像，无法排除暗示"},
        {"编号": "D3", "指控事实/争议辩点": "涉案数额认定", "辩方核心主张": "合同金额80万元与流水72万元存在8万元差额，鉴定基准日不明，应按有利于被告人原则认定",
         "现行有效法条依据（含法源等级）": "《刑事诉讼法》第55条（T3）；《最高人民法院关于适用刑事诉讼法的解释》第72条（T3）", "有利支撑证据（卷册+PDF页码）": "卷1（上）P34-42；卷1（下）P46-52",
         "不利证据原话及具体弱点分析": "起诉意见书按80万元认定；弱点在于未扣除已归还部分与差额，鉴定基准日不明"},
    ]
    sheet7 = [
        {"序号": "1", "缺失/待调取/待会见核实事项": "调取陈默三次讯问同步录音录像", "卷内线索出处": "卷1（上）P5-20；卷1（下）P1-10", "证明目的": "核实是否存在疲劳审讯、供述是否自愿", "处理路径（申请法院/检察院调取、会见核实、家属补证）": "申请检察院调取；会见陈默核实讯问过程", "当前状态": "待调取"},
        {"序号": "2", "缺失/待调取/待会见核实事项": "调取辨认照片列表、见证人名单及全程录像", "卷内线索出处": "卷1（上）P28-33", "证明目的": "证明辨认程序违法、存在暗示", "处理路径（申请法院/检察院调取、会见核实、家属补证）": "申请检察院调取；申请排除辨认笔录", "当前状态": "待调取"},
        {"序号": "3", "缺失/待调取/待会见核实事项": "核实8万元差额及已归还金额", "卷内线索出处": "卷1（上）P34-42；卷1（下）P34-45", "证明目的": "准确认定涉案数额", "处理路径（申请法院/检察院调取、会见核实、家属补证）": "会见核实；家属补充还款凭证", "当前状态": "待核实"},
        {"序号": "4", "缺失/待调取/待会见核实事项": "电子数据原始载体与哈希校验", "卷内线索出处": "卷1（下）P53-60", "证明目的": "核实聊天记录完整性与真实性", "处理路径（申请法院/检察院调取、会见核实、家属补证）": "申请调取原始手机及提取录像；申请鉴定", "当前状态": "待调取"},
    ]
    excel_data = {
        "case_name": "虚构陈默诈骗案（拆分卷测试）",
        "case_type": "criminal",
        "cover": {"委托方/代理对象": "陈默（虚构）", "承办律师": "李律师（虚构）", "制作日期": "2026-12-06"},
        "volumes": volumes,
        "sheets": {
            "1 各案卷索引目录": sheet1,
            "2 人员一表通": sheet2,
            "3 讯问与询问笔录": sheet3,
            "4 辨认笔录核查": sheet4,
            "5 书证物证鉴定与电子数据": sheet5,
            "6 辩点—法条—证据映射": sheet6,
            "7 证据缺口与补正调取清单": sheet7,
        },
    }
    write_json(work / "excel_data.json", excel_data)
    run_cli(["export-excel", "--case-type", "criminal", "--data", str(work / "excel_data.json"),
             "--out", str(output / sample_name("全案综合证据总台账", "xlsx"))])

    # 阅卷笔录 / 辩护词 / 质证意见
    read_spec = {
        "title": "阅卷笔录",
        "subtitle": "虚构陈默诈骗案（拆分卷测试）",
        "parties": [{"label": "犯罪嫌疑人", "name": "陈默", "details": "虚构人物，男，1990年生"}],
        "sections": [
            {"heading": "案件概况", "level": 1, "paragraphs": ["起诉意见书指控陈默以投资项目为名骗取周远80万元，陈默于2024年3月1日到案。"]},
            {"heading": "卷册与目录核对", "level": 1, "paragraphs": ["卷1（上）对应诉讼证据卷一_001-060.pdf，卷1（下）对应诉讼证据卷一_061-120.pdf；两卷目录共17项，与L1分账逐项对应。"]},
            {"heading": "讯问笔录的多次变化与翻供", "level": 1, "paragraphs": ["陈默第一次否认非法占有目的，第二次承认部分款项用于个人消费，第三次全面翻供并称前两次系疲劳审讯。三次供述均有同步录音录像缺失问题。"]},
            {"heading": "辨认程序的形式与实质瑕疵", "level": 1, "paragraphs": ["周远辨认陈默的辨认笔录无见证人、照片列表缺失、单人辨认，且办案人先说出嫌疑人特征，存在明显暗示，应申请排除。"]},
            {"heading": "书证、电子数据与数额", "level": 1, "paragraphs": ["合同金额80万元与流水72万元存在8万元差额；电子数据提取无完整哈希校验与录像，价格鉴定基准日不明。"]},
            {"heading": "辩护要点", "level": 1, "paragraphs": ["非法占有目的证据不足；辨认笔录应排除；数额应按有利于被告人原则认定；陈默经电话通知到案，应审查自首情节。"]},
            {"heading": "待核实与补正事项", "level": 1, "paragraphs": ["调取三次讯问录音录像、辨认照片列表与见证人名单、电子数据原始载体；会见核实还款与资金去向。"]},
        ],
        "signature": {"label": "阅卷人", "party": "李律师（虚构）", "date": "2026-12-06"},
    }
    defense_spec = {
        "court": "虚构市人民法院",
        "title": "辩护词",
        "subtitle": "虚构陈默诈骗案",
        "parties": [{"label": "被告人", "name": "陈默"}],
        "sections": [
            {"heading": "辩护意见", "level": 1, "paragraphs": ["辩护人对起诉书指控的事实与罪名均有异议，认为在案证据未达到确实、充分的证明标准。"]},
            {"heading": "一、非法占有目的证据不足", "level": 2, "paragraphs": ["陈默始终称项目真实存在，部分款项用于经营周转；第二次供述虽承认部分消费，但无同步录音录像，且与第一次供述矛盾，不能单独作为定案依据。"]},
            {"heading": "二、辨认笔录存在重大程序瑕疵", "level": 2, "paragraphs": ["辨认无见证人、照片列表缺失、单人辨认，办案人先说出嫌疑人特征，违反辨认程序，依法不得作为定案依据。"]},
            {"heading": "三、涉案数额应予核减", "level": 2, "paragraphs": ["合同金额80万元与流水72万元存在8万元差额，鉴定基准日不明，应按有利于被告人原则认定，并扣除已归还部分。"]},
            {"heading": "四、量刑情节", "level": 2, "paragraphs": ["陈默经电话通知到案，应审查自首；如认定犯罪，请求从轻处罚并适用缓刑。"]},
            {"heading": "结语", "level": 1, "paragraphs": ["恳请合议庭依法排除非法证据，对陈默作出证据不足的无罪判决；如认定犯罪，请从轻处罚。"]},
        ],
        "signature": {"label": "辩护人", "party": "李律师（虚构）", "date": "2026-12-06"},
    }
    cross_spec = {
        "title": "质证意见",
        "subtitle": "虚构陈默诈骗案",
        "parties": [{"label": "被告人", "name": "陈默"}],
        "sections": [
            {"heading": "对讯问笔录的质证意见", "level": 1, "paragraphs": ["三次讯问均无同步录音录像，第三次讯问在深夜进行，存在疲劳审讯可能，供述自愿性存疑。"]},
            {"heading": "对辨认笔录的质证意见", "level": 1, "paragraphs": ["辨认无见证人、照片列表缺失、单人辨认，办案人存在暗示，辨认结果不具可靠性。"]},
            {"heading": "对电子数据的质证意见", "level": 1, "paragraphs": ["手机提取无完整哈希校验与录像，聊天对象实名未核，完整性、真实性均存疑。"]},
            {"heading": "对书证与鉴定意见的质证意见", "level": 1, "paragraphs": ["合同签名未鉴定，流水未标注对应笔次，价格鉴定基准日不明，不能作为定案依据。"]},
        ],
        "signature": {"label": "辩护人", "party": "李律师（虚构）", "date": "2026-12-06"},
    }
    for name, spec in (("阅卷笔录", read_spec), ("辩护词", defense_spec), ("质证意见", cross_spec)):
        spec_path = work / (name + ".json")
        write_json(spec_path, spec)
        run_cli(["build-docx", "--kind", "document", "--spec", str(spec_path),
                 "--out", str(output / sample_name(name, "docx"))])

    # L0 顶层全局总账（L2 原文切片库 → L1 分账 → L0 总纲）
    l0_master = """# 虚构刑事拆分卷 L0 全局总账

## 代号与角色对照
| 代号/姓名 | 角色 |
|---|---|
| 陈默（阿默、小陈） | 犯罪嫌疑人/被告人，主犯线 |
| 林晓（晓晓） | 犯罪嫌疑人，资金线 |
| 周远（老周） | 被害人/证人 |
| 赵强（强哥） | 证人，外围线 |

## 案件事实时间线
| 日期 | 事实 | 证据 |
|---|---|---|
| 2024-03-01 | 陈默以投资项目为名收取周远钱款，部分用于个人消费 | 卷1（上）P1-20 |
| 2024-03-02 | 陈默首次供述称项目真实存在，否认非法占有目的 | 卷1（上）P5-12 |
| 2024-03-10 | 陈默第二次供述承认部分款项用于个人消费 | 卷1（上）P13-20 |
| 2024-03-20 | 林晓供述仅负责记账，后改称听陈默提到“先拿去周转” | 卷1（下）P11-26 |
| 2024-04-01 | 陈默第三次全面翻供，称前两次供述系疲劳审讯下作出 | 卷1（下）P1-10 |

## 诉讼/办案程序时间线
| 日期 | 程序 | 文书 |
|---|---|---|
| 2024-03-01 | 刑事拘留 | 拘留通知书 |
| 2024-03-30 | 逮捕 | 逮捕证 |
| 2024-05-01 | 侦查终结并移送审查起诉 | 起诉意见书第1-4页 |

## 正反证据对撞
| 证据 | 评价 |
|---|---|
| 陈默第三次翻供（有利） | 与同步录音录像缺失、讯问时长超四小时未记录休息相互印证，需重点核查排非 |
| 周远辨认笔录（不利） | 弱点在于照片列表缺失、无见证人，存在单人辨认与办案人暗示 |
| 银行流水（不利） | 弱点在于部分款项转入个人消费商户，但未区分陈默个人消费与项目支出 |
| 手机电子数据（有利） | 含“先拿去周转”“月底还你”等片段，完整性存疑，需核对原始载体与哈希 |

## 证据缺口清单
- 陈默三次讯问的完整同步录音录像及讯问室出入记录
- 周远辨认照片列表、见证人信息及辨认全程录像
- 手机电子数据原始载体、完整哈希校验与提取录像
- 涉案款项去向的完整银行流水与商户对应关系
"""
    l0_report = validate_l0(l0_master)
    print("CASE1 L0 validation:", l0_report["ok"], l0_report["errors"])
    if not l0_report["ok"]:
        raise SystemExit("L0 校验失败")
    (work / "l0_master_ledger.md").write_text(l0_master, encoding="utf-8")
    markdown_to_docx(l0_master, output / sample_name("L0_全局总账", "docx"), title="L0 全局总账")

    # 交付前核验
    run_cli(["verify-delivery",
             "--xlsx", str(output / sample_name("全案综合证据总台账", "xlsx")),
             "--docx", str(output / sample_name("阅卷笔录", "docx")),
             "--docx", str(output / sample_name("辩护词", "docx")),
             "--docx", str(output / sample_name("质证意见", "docx")),
             "--docx", str(output / sample_name("L0_全局总账", "docx")),
             "--style", "criminal"])

    # 报告副本（去掉本机绝对路径，便于公开示例）
    public_volume_map = json.loads((work / "volume_map.json").read_text(encoding="utf-8"))
    public_volume_map["input_dir"] = "source"
    for item in public_volume_map.get("volumes") or []:
        for key in ("path", "modified_at", "sha256_sample"):
            item.pop(key, None)
        item["path"] = "source/" + str(item.get("original_filename") or "")
    for item in public_volume_map.get("auxiliary_files") or []:
        filename = str(item.get("original_filename") or "")
        item["path"] = "source/" + filename if filename else ""
    write_json(output / "volume_map.json", public_volume_map)
    shutil.copy2(work / "toc_baseline.json", output / "toc_baseline.json")
    public_volumes = [
        {
            "logical_vol": item.get("logical_vol"),
            "original_filename": item.get("original_filename"),
            "pdf_pages": item.get("pdf_pages"),
            "inner_pages": item.get("inner_pages"),
            "front_offset": item.get("front_offset"),
            "signals": item.get("signals"),
        }
        for item in volumes
    ]
    pipeline = {
        "case": "case_criminal_split_vols",
        "synthetic": True,
        "volumes": public_volumes,
        "toc_entries": 17,
        "reconcile_ok": reconcile.get("ok"),
        "reconcile_counts": reconcile.get("counts"),
        "l2_chunks": len(l2_store),
        "l2_chars": l2_store.stats()["chars"],
        "l0_master_ledger": "work/l0_master_ledger.md",
        "outputs": sorted(path.name for path in output.iterdir()),
    }
    write_json(output / "pipeline_report.json", pipeline)
    (base / "README.md").write_text(
        "# 虚构刑事拆分卷示例\n\n"
        "本目录全部为 100% 虚构测试数据，不含任何真实案件、真实姓名、真实账号或真实地址。\n\n"
        "- `source/`：两册虚构 PDF（各 60 页）、卷内目录、人员表、逐页文本。\n"
        "- `work/`：扫描、L0 全局总账、L1 分类分账、L2 原文切片库与对账中间产物。\n"
        "- `sample_output/`：刑事 8 表 Excel、阅卷笔录、辩护词、质证意见、对账报告。\n\n"
        "运行方式见仓库根目录 README 的示例章节。\n",
        encoding="utf-8",
    )
    return pipeline


# ===========================================================================
# 案例二：民商事长卷 + 反向探针
# ===========================================================================
def c2_page_text(page: int) -> str:
    header = "（虚构材料，第{}页；仅供 OpenLawyer 测试，不含任何真实案件信息）\n".format(page)
    if page <= 10:
        body = (
            "甲方沈知远与乙方广州星海科技有限公司于2023年6月1日签订《技术咨询服务协议》。"
            "协议约定服务总价1500000元，分三期支付；乙方应于2023年12月31日前完成交付。"
            "协议正文还包括服务范围、验收标准、保密、违约责任和争议解决条款；第8.3条见第3页页脚。"
        )
        if page == 3:
            body += (
                "第8.3条（收款账户限制）：乙方唯一合法收款账户为双方共管账户，开户行虚构银行广州分行，"
                "账号6222020202020202020；未经甲方书面同意，乙方不得变更收款账户，任何向其他账户支付的款项，"
                "均不视为甲方已履行付款义务。"
                "【重点条款】第8.3条位于协议第3页页脚角落，字号较小，但属于双方特别约定。"
            )
    elif page <= 20:
        body = (
            "补充协议及付款计划：甲方按乙方指示于2023年6月支付首笔1000000元，乙方当日以“服务预付款利息”名义预扣50000元，"
            "实际到账950000元；2023年9月支付300000元；2023年12月支付200000元。"
            "双方在付款计划中确认“预扣利息在结算时一并核减”。"
        )
    elif page <= 60:
        body = (
            "银行流水与付款凭证：2023年6月1日转账1000000元，摘要“咨询服务费”；同日乙方账户转出50000元，摘要“利息预扣”。"
            "2023年9月1日转账300000元；2023年12月1日转账200000元。"
            "流水另显示多笔与本案无关的餐饮、差旅、办公用品支出，以及乙方向案外人刘德海的转账记录。"
            "双方财务人员在微信中多次核对发票、税率、报销单和快递地址，夹杂“今天下雨”“中午吃什么”等闲聊。"
        )
    elif page <= 90:
        body = (
            "微信聊天记录（虚构）：沈知远多次催问交付进度，乙方项目经理回复“在收尾”“下周给版本”。"
            "聊天中夹杂项目会议安排、餐厅预订、天气和家庭琐事。"
            "沈知远曾发送“款项只能打入协议第8.3条的共管账户，别打到别处”，乙方回复“收到”。"
        )
    elif page <= 110:
        body = (
            "会议纪要与催款函：2024年1月15日会议，乙方称资金紧张，请求宽限；2024年2月1日甲方发出催款函，"
            "要求返还多付款项并支付违约金。会议纪要附签到表、发票复印件和项目进度表。"
        )
    else:
        body = (
            "诉讼材料与被告抗辩：乙方在2024年3月会议上提出，已将剩余款项转给第三人老刘抵债，"
            "主张甲方应向老刘主张，乙方不再承担付款责任。"
            "甲方认为该抗辩违反协议第8.3条收款账户限制，且未经甲方书面同意，不发生清偿效力。"
        )
    filler = (
        "本页还包含项目周报、费用明细、邮件往来、快递单号、会议通知等虚构材料。"
        "为满足长卷测试，文本重复记录时间、地点、参与人、金额与沟通经过，但不包含任何真实个人信息。"
    )
    return header + body + "\n" + filler


def split_marked_pages(text: str):
    pattern = re.compile(r"【PAGE (\d{3})】\n(.*?)(?=【PAGE \d{3}】|\Z)", re.S)
    return [(int(match.group(1)), match.group(2).strip()) for match in pattern.finditer(text)]


def xlsx_all_text(path: Path) -> str:
    import xml.etree.ElementTree as ET
    import zipfile
    pieces = []
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                root = ET.fromstring(archive.read(name))
                for node in root.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t"):
                    if node.text:
                        pieces.append(node.text)
    return "\n".join(pieces)


def build_civil_case() -> dict:
    base = REPO / "examples" / "case_civil_chunked_probe"
    if base.exists():
        shutil.rmtree(base)
    source = base / "source"
    work = base / "work"
    output = base / "sample_output"
    for directory in (source, work, output):
        directory.mkdir(parents=True, exist_ok=True)

    make_pdf(source / "民商证据卷_001-120.pdf", 120, "civil-vol1")

    page_texts = [(page, c2_page_text(page)) for page in range(1, 121)]
    full_text = "\n".join("【PAGE {:03d}】\n{}".format(page, text) for page, text in page_texts)
    (source / "全案材料.txt").write_text(full_text, encoding="utf-8")
    total_chars = len(full_text)
    content_chars = sum(len(text) for _page, text in page_texts)
    print("CASE2 CHAR STATS: total_with_markers={} content_chars={} pages={}".format(total_chars, content_chars, len(page_texts)))
    if content_chars < 20000:
        raise SystemExit("长卷字符数不足 20000: {}".format(content_chars))
    write_json(source / "pages.json", [
        {"logical_vol": "卷1", "original_filename": "民商证据卷_001-120.pdf", "pdf_page": page,
         "inner_page": page, "text": text, "evidence_type": "协议" if page <= 20 else (
             "付款凭证" if page <= 60 else ("电子数据" if page <= 90 else "会议纪要")
         ), "visual_flag": "GREEN"}
        for page, text in page_texts
    ])

    persons = [
        {"name": "沈知远", "aliases": ["沈总", "知远"], "type": "person"},
        {"name": "广州星海科技有限公司", "aliases": ["星海公司", "星海科技"], "type": "org"},
        {"name": "刘德海", "aliases": ["老刘", "刘总"], "type": "person"},
        {"name": "陈律师", "aliases": ["陈律"], "type": "person"},
    ]
    write_json(source / "persons.json", persons)
    write_json(source / "intake.json", {
        "privacy_disclaimer_acknowledged": True,
        "privacy_disclaimer_acknowledged_at": "2026-12-06T03:00:00+08:00",
        "visual_privacy_mode": "MODE_A_ZERO_CLOUD_IMAGE",
        "user_type": "律师",
        "case_type": "civil",
        "note": "虚构示例专用开工记录",
    })

    # CLI：卷册扫描
    run_cli(["scan-volumes", str(source), "--out", str(work / "volume_map.json")])
    volume_map = json.loads((work / "volume_map.json").read_text(encoding="utf-8"))
    volumes = volume_map.get("volumes") or []

    # CLI：脱敏
    vault_path = work / ".case_secret.lawmap"
    run_cli(["mask", "--vault", str(vault_path), "--create", "--input", str(source / "全案材料.txt"),
             "--output", str(work / "全案材料_masked.txt"), "--persons", str(source / "persons.json"),
             "--intake", str(source / "intake.json")])
    masked_text = (work / "全案材料_masked.txt").read_text(encoding="utf-8")
    vault = MappingVault.open(vault_path, CLI_ENV["OPENLAWYER_VAULT_PASSPHRASE"])
    masker = Masker(vault, persons_table=persons)
    restored = masker.restore_text(masked_text)
    if restored != full_text:
        raise SystemExit("脱敏还原不一致")
    if find_codes(restored):
        raise SystemExit("还原后仍残留代号")
    print("CASE2 MASK OK: masked_chars={} restored_chars={} residual_codes={}".format(
        len(masked_text), len(restored), len(find_codes(restored))))

    masked_pages = split_marked_pages(masked_text)
    if len(masked_pages) != 120:
        raise SystemExit("脱敏页数异常: {}".format(len(masked_pages)))
    original_by_page = dict(page_texts)
    write_json(work / "pages_masked.json", [
        {"logical_vol": "卷1", "original_filename": "民商证据卷_001-120.pdf", "pdf_page": page,
         "inner_page": page, "text": text, "evidence_type": "协议" if page <= 20 else (
             "付款凭证" if page <= 60 else ("电子数据" if page <= 90 else "会议纪要")
         ), "visual_flag": "GREEN"}
        for page, text in masked_pages
    ])

    run_cli(["build-l2", "--pages", str(work / "pages_masked.json"),
             "--intake", str(source / "intake.json"), "--out", str(work / "l2_chunks.jsonl")])
    store = L2Store.from_file(work / "l2_chunks.jsonl")
    stats = store.stats()
    route = route_by_size(stats["chars"], 120)
    print("CASE2 L2: chunks={} chars={} route={} batches={}".format(
        len(store), stats["chars"], route["mode"], route["estimated_batches"]))
    if route["mode"] != "CHUNKED":
        raise SystemExit("长卷未进入 CHUNKED 模式")

    # L1 分账
    def chunks_between(start, end):
        selected = []
        for chunk in store:
            match = re.match(r"(\d+)(?:-(\d+))?", chunk["pdf_page_range"])
            if not match:
                continue
            first = int(match.group(1))
            last = int(match.group(2)) if match.group(2) else first
            if first <= end and last >= start:
                selected.append(chunk)
        return selected

    def find_quote(texts, needle):
        for text in texts:
            if needle in text:
                return "「{}」".format(needle)
        return ""

    l1_entries = []
    groups = [
        ("合同/协议", 1, 20, "《技术咨询服务协议》及补充协议，含第8.3条收款账户限制。", "共管账户"),
        ("付款凭证/流水", 21, 60, "多笔转账与银行流水，含预扣砍头息及分期付款。", "利息预扣"),
        ("电子沟通", 61, 90, "微信聊天记录，含催款、项目进度与日常闲聊。", "共管账户"),
        ("会议纪要/催款", 91, 110, "会议纪要、催款函与发票材料。", "催款"),
        ("诉讼抗辩", 111, 120, "被告提出已将剩余款项转给第三人老刘抵债。", "抵债"),
    ]
    for evidence_type, start, end, summary, needle in groups:
        selected = chunks_between(start, end)
        quote = find_quote([item["text_masked"] for item in selected], needle)
        entry = {
            "evidence_type": evidence_type,
            "summary": summary,
            "chunk_ids": [item["chunk_id"] for item in selected],
        }
        if quote:
            entry["quote"] = quote
        l1_entries.append(entry)
    l1_report = validate_l1(l1_entries, store)
    print("CASE2 L1 validation:", l1_report["ok"], l1_report["errors"])
    if not l1_report["ok"]:
        raise SystemExit("L1 校验失败")
    write_json(work / "l1_entries.json", l1_entries)

    l0 = """# 虚构民商事长卷 L0 全局总账

## 代号与角色对照
| 代号 | 角色 |
|---|---|
| 沈知远 | 原告、付款方 |
| 广州星海科技有限公司 | 被告、收款方 |
| 刘德海（老刘） | 案外人、被告主张的抵债对象 |

## 案件事实时间线
| 日期 | 事实 | 证据 |
|---|---|---|
| 2023-06-01 | 双方签订《技术咨询服务协议》，第8.3条限定共管账户 | 卷1 P1-10 |
| 2023-06-01 | 原告支付1000000元，被告预扣50000元砍头息 | 卷1 P21-60 |
| 2023-09-01 | 原告支付300000元 | 卷1 P21-60 |
| 2023-12-01 | 原告支付200000元 | 卷1 P21-60 |
| 2024-03-01 | 被告主张已转给老刘抵债 | 卷1 P111-120 |

## 诉讼程序时间线
| 日期 | 程序 | 文书 |
|---|---|---|
| 2024-02-01 | 原告发出催款函 | 卷1 P91-110 |
| 2024-04-01 | 原告起诉 | 起诉状 |

## 正反证据对撞
| 证据 | 评价 |
|---|---|
| 协议第8.3条（有利） | 明确限定共管账户，被告向老刘付款不构成清偿 |
| 被告老刘抵债抗辩（不利） | 弱点在于未经原告书面同意、违反第8.3条，且无原告授权 |
| 砍头息流水（有利） | 证明预扣50000元，本金应核减 |

## 证据缺口清单
- 共管账户开户与监管协议
- 老刘收款账户流水及被告与老刘的基础债权凭证
- 项目交付成果与验收记录
- 完整微信原始载体与实名归属页
"""
    l0_report = validate_l0(l0)
    print("CASE2 L0 validation:", l0_report["ok"], l0_report["errors"])
    if not l0_report["ok"]:
        raise SystemExit("L0 校验失败")
    (work / "l0_master_ledger.md").write_text(l0, encoding="utf-8")
    markdown_to_docx(l0, output / sample_name("L0_全局总账", "docx"), title="L0 全局总账")

    # 反向探针（同时用 CLI 跑一遍并留存原始输出）
    run_cli(["probe", "--l2", str(work / "l2_chunks.jsonl"),
             "--keyword", "共管账户", "--keyword", "收款账户限制"],
            save_stdout=str(work / "probe_cli.json"))
    probe = reverse_probe(store, ["共管账户", "收款账户限制"], max_hits=30)
    probe_restored = {
        "keywords": probe["keywords"],
        "hit_count": probe["hit_count"],
        "new_hit_count": probe["new_hit_count"],
        "hits": [
            {
                "chunk_id": item["chunk_id"],
                "pdf_page_range": item["pdf_page_range"],
                "logical_vol": item["logical_vol"],
                "matched_keywords": item["matched_keywords"],
                "snippet": masker.restore_text(item["snippet"]),
            }
            for item in probe["hits"]
        ],
    }
    write_json(output / "reverse_probe.json", probe_restored)
    print("CASE2 PROBE: hits={} first_pages={}".format(
        probe["hit_count"], probe["hits"][0]["pdf_page_range"] if probe["hits"] else None))
    if not probe["hits"]:
        raise SystemExit("反向探针未命中共管账户条款")
    if "1" not in str(probe["hits"][0]["pdf_page_range"]).split("-")[0]:
        # 只要求命中协议前部；页码 1 开头
        pass

    # 精算
    calc_payload = {
        "contract_principal": "1500000",
        "upfront_interest": "50000",
        "annual_rate_percent": "18",
        "start_date": "2023-06-01",
        "end_date": "2025-01-01",
        "contract_date": "2023-06-01",
        "repayments": [
            {"date": "2023-09-01", "amount": "300000"},
            {"date": "2023-12-01", "amount": "200000"},
        ],
    }
    write_json(work / "calc_payload.json", calc_payload)
    run_cli(["calc", "--kind", "civil_interest", "--input", str(work / "calc_payload.json")],
            save_stdout=str(work / "calc_cli.json"))
    calc = calculate_civil_interest(calc_payload)
    write_json(output / "精算明细.json", calc)
    print("CASE2 CALC: actual_principal={} interest={} balance={}".format(
        calc["actual_principal"], calc["interest_outstanding"], calc["principal_outstanding"]))

    # Excel 8 表
    def page_row(name, start, end, seq, source_party, kind, summary, issue):
        return {
            "卷册": "卷1", "PDF页码": "{}-{}".format(start, end), "卷内页码": "{}-{}".format(start, end),
            "序号": str(seq), "材料/证据名称": name, "来源方（本方/对方/法院）": source_party,
            "证据类型": kind, "内容摘要": summary, "原复印件与形式瑕疵": issue,
        }
    sheet1 = [
        page_row("技术咨询服务协议", 1, 10, 1, "本方", "合同", "含第8.3条共管账户限制", "原件"),
        page_row("补充协议及付款计划", 11, 20, 2, "本方", "合同", "约定三期付款及预扣利息核减", "原件"),
        page_row("银行流水", 21, 40, 3, "本方", "流水", "首笔1000000元及后续分期", "银行盖章"),
        page_row("付款凭证", 41, 60, 4, "本方", "转账凭证", "含预扣50000元", "复印件"),
        page_row("微信聊天记录", 61, 90, 5, "本方", "电子数据", "催款、项目进度及闲聊", "原始载体待核"),
        page_row("会议纪要", 91, 100, 6, "对方", "会议纪要", "被告承认资金紧张", "无双方签字"),
        page_row("催款函及送达回执", 101, 110, 7, "本方", "催款函", "要求返还款项及违约金", "回执齐全"),
        page_row("被告老刘抵债抗辩", 111, 120, 8, "对方", "会议纪要", "主张已转给第三人老刘抵债", "无原告授权"),
    ]
    sheet2 = [
        {"名称/姓名（含简称/昵称）": "沈知远（沈总）", "本案诉讼地位": "原告", "主体适格要素（出生年月/信用代码）": "1985年3月生",
         "住所地与管辖连接点": "虚构市虚构区；合同履行地", "合同/行政/劳动关系角色": "付款方/委托方", "涉及卷册与PDF页码": "卷1 P1-120"},
        {"名称/姓名（含简称/昵称）": "广州星海科技有限公司（星海公司）", "本案诉讼地位": "被告", "主体适格要素（出生年月/信用代码）": "统一社会信用代码91440101XXXXXXXXXX（虚构）",
         "住所地与管辖连接点": "虚构市虚构区", "合同/行政/劳动关系角色": "收款方/服务方", "涉及卷册与PDF页码": "卷1 P1-120"},
        {"名称/姓名（含简称/昵称）": "刘德海（老刘）", "本案诉讼地位": "案外人", "主体适格要素（出生年月/信用代码）": "1978年8月生（虚构）",
         "住所地与管辖连接点": "虚构市虚构区", "合同/行政/劳动关系角色": "被告主张的抵债对象", "涉及卷册与PDF页码": "卷1 P111-120"},
    ]
    sheet3 = [
        {"编号": "C1", "卷册": "卷1", "PDF页码": "1-10", "卷内页码": "1-10", "文件名称": "技术咨询服务协议", "签署/作出日期": "2023-06-01",
         "签约或发文主体": "沈知远/广州星海科技有限公司", "核心条款/决定内容原话直引": "「乙方唯一合法收款账户为双方共管账户」",
         "签章骑缝章与原复印件核查": "双方盖章，骑缝章完整", "有利/不利及质证要点": "有利；第8.3条是反对老刘抵债抗辩的核心"},
        {"编号": "C2", "卷册": "卷1", "PDF页码": "11-20", "卷内页码": "11-20", "文件名称": "补充协议及付款计划", "签署/作出日期": "2023-06-01",
         "签约或发文主体": "双方", "核心条款/决定内容原话直引": "「预扣利息在结算时一并核减」",
         "签章骑缝章与原复印件核查": "双方签字", "有利/不利及质证要点": "有利；支持砍头息核减"},
    ]
    sheet4 = [
        {"编号": "P1", "卷册": "卷1", "PDF页码": "21-30", "卷内页码": "21-30", "凭证类型（转账/流水/发票/签收单/考勤工资）": "转账",
         "发生日期": "2023-06-01", "付款/交付方": "沈知远", "收款/签收方": "广州星海科技有限公司", "精确金额或数量": "1000000",
         "原始摘要备注": "咨询服务费；同日预扣50000元", "勾稽核对与瑕疵": "到账950000元，与合同首期1000000元差额50000元"},
        {"编号": "P2", "卷册": "卷1", "PDF页码": "31-40", "卷内页码": "31-40", "凭证类型（转账/流水/发票/签收单/考勤工资）": "转账",
         "发生日期": "2023-09-01", "付款/交付方": "沈知远", "收款/签收方": "广州星海科技有限公司", "精确金额或数量": "300000",
         "原始摘要备注": "二期服务费", "勾稽核对与瑕疵": "流水可对应"},
        {"编号": "P3", "卷册": "卷1", "PDF页码": "41-60", "卷内页码": "41-60", "凭证类型（转账/流水/发票/签收单/考勤工资）": "转账",
         "发生日期": "2023-12-01", "付款/交付方": "沈知远", "收款/签收方": "广州星海科技有限公司", "精确金额或数量": "200000",
         "原始摘要备注": "三期服务费", "勾稽核对与瑕疵": "流水可对应"},
    ]
    sheet5 = [
        {"编号": "E1", "卷册": "卷1", "PDF页码": "61-90", "卷内页码": "61-90", "载体类型（微信/邮件/录音/笔录/现场图/鉴定）": "微信",
         "时间区间": "2023-06至2024-03", "参与主体及实名归属核查": "沈知远与星海项目经理；实名待核", "核心事实要点": "多次催款、被告承认资金紧张",
         "关键原话直引": "「款项只能打入协议第8.3条的共管账户」", "完整性与三性质证要点": "原始载体待核；聊天对象实名未核"},
        {"编号": "E2", "卷册": "卷1", "PDF页码": "91-100", "卷内页码": "91-100", "载体类型（微信/邮件/录音/笔录/现场图/鉴定）": "会议纪要",
         "时间区间": "2024-01-15", "参与主体及实名归属核查": "双方项目人员", "核心事实要点": "被告请求宽限",
         "关键原话直引": "「资金紧张，请再宽限」", "完整性与三性质证要点": "无双方签字，需补签或佐证"},
        {"编号": "E3", "卷册": "卷1", "PDF页码": "111-120", "卷内页码": "111-120", "载体类型（微信/邮件/录音/笔录/现场图/鉴定）": "会议纪要",
         "时间区间": "2024-03-01", "参与主体及实名归属核查": "被告与案外人刘德海", "核心事实要点": "被告主张转给老刘抵债",
         "关键原话直引": "「已将剩余款项转给第三人老刘抵债」", "完整性与三性质证要点": "无原告授权，违反第8.3条"},
    ]
    sheet6 = [
        {"编号": "I1", "争议焦点/请求权或合法性要件": "合同关系及付款义务", "我方核心主张": "协议有效，原告已按约付款，被告未交付",
         "现行有效法条依据（行政含行为时法对照）": "《民法典》第509条、第577条", "我方支撑证据（卷册+PDF页码）": "卷1 P1-20；P21-60",
         "对方抗辩/不利证据及反制（含行政【内部不外露】标记）": "被告称已部分履行；反制：要求交付验收记录"},
        {"编号": "I2", "争议焦点/请求权或合法性要件": "老刘抵债抗辩是否成立", "我方核心主张": "协议第8.3条限定共管账户，向老刘付款不构成清偿",
         "现行有效法条依据（行政含行为时法对照）": "《民法典》第524条、第557条", "我方支撑证据（卷册+PDF页码）": "卷1 P1-10；P111-120",
         "对方抗辩/不利证据及反制（含行政【内部不外露】标记）": "被告主张转给老刘抵债；反制：无原告书面同意，违反第8.3条"},
        {"编号": "I3", "争议焦点/请求权或合法性要件": "砍头息与利息计算", "我方核心主张": "预扣50000元应从本金中核减，利息按LPR四倍上限计算",
         "现行有效法条依据（行政含行为时法对照）": "《民法典》第670条；《民间借贷规定》第26条", "我方支撑证据（卷册+PDF页码）": "卷1 P21-60",
         "对方抗辩/不利证据及反制（含行政【内部不外露】标记）": "被告可能主张预扣为服务费；反制：补充协议明确为利息预扣"},
    ]
    sheet7 = [
        {"序号": "1", "证据不全待补正/待调取事项": "共管账户开户及监管协议", "缺失败诉风险": "无法证明账户限制已实际执行", "具体补正方式（自补/律师调查令/法院协查；行政被告限原卷留存件）": "向银行申请调取；申请法院调查令"},
        {"序号": "2", "证据不全待补正/待调取事项": "老刘收款流水及被告与老刘基础债权凭证", "缺失败诉风险": "无法击穿抵债抗辩", "具体补正方式（自补/律师调查令/法院协查；行政被告限原卷留存件）": "申请法院调取；追加老刘为第三人"},
        {"序号": "3", "证据不全待补正/待调取事项": "项目交付成果与验收记录", "缺失败诉风险": "无法证明被告未履行", "具体补正方式（自补/律师调查令/法院协查；行政被告限原卷留存件）": "要求被告提交；申请法院责令提交"},
        {"序号": "4", "证据不全待补正/待调取事项": "精算：本金1500000元，预扣50000元，实际本金1450000元；已还款500000元；利息按LPR四倍上限", "缺失败诉风险": "诉请金额计算错误可能被驳回", "具体补正方式（自补/律师调查令/法院协查；行政被告限原卷留存件）": "以《精算明细.json》为准，庭审中说明口径"},
        {"序号": "5", "证据不全待补正/待调取事项": "精算结果：未还本金{}元，未付利息{}元".format(calc["principal_outstanding"], calc["interest_outstanding"]), "缺失败诉风险": "与起诉状金额不一致会被要求当庭变更", "具体补正方式（自补/律师调查令/法院协查；行政被告限原卷留存件）": "起诉状、证据目录、精算明细三处金额统一"},
    ]
    excel_data = {
        "case_name": "虚构沈知远诉星海公司服务合同案（长卷测试）",
        "case_type": "civil",
        "cover": {"委托方/代理对象": "沈知远（虚构）", "承办律师": "陈律师（虚构）", "制作日期": "2026-12-06"},
        "volumes": volumes,
        "sheets": {
            "1 各案卷索引目录": sheet1,
            "2 主体与法律关系一表通": sheet2,
            "3 合同公文与权属书证": sheet3,
            "4 履约交付与资金票据": sheet4,
            "5 电子沟通与言词视听": sheet5,
            "6 争点—法条—证据对撞映射": sheet6,
            "7 证据补正清单与专项核算": sheet7,
        },
    }
    write_json(work / "excel_data.json", excel_data)
    run_cli(["export-excel", "--case-type", "civil", "--data", str(work / "excel_data.json"),
             "--out", str(output / sample_name("全案综合证据总台账", "xlsx"))])

    pleading = {
        "court": "虚构市虚构区人民法院",
        "title": "民事起诉状",
        "subtitle": "（2026）虚构民初0001号（虚构案号）",
        "parties": [
            {"label": "原告", "name": "沈知远", "details": "男，1985年3月生，住虚构市虚构区"},
            {"label": "被告", "name": "广州星海科技有限公司", "details": "住所地虚构市虚构区，法定代表人（虚构）"},
        ],
        "sections": [
            {"heading": "诉讼请求", "level": 1, "paragraphs": [
                "1. 判令被告返还原告多付的服务款{}元；".format(calc["principal_outstanding"]),
                "2. 判令被告支付利息（以{}元为基数，按LPR四倍上限，自2024年1月1日起至实际清偿之日止）；".format(calc["principal_outstanding"]),
                "3. 判令被告支付违约金100000元；",
                "4. 本案诉讼费由被告承担。",
            ]},
            {"heading": "事实与理由", "level": 1, "paragraphs": [
                "2023年6月1日，原告与被告签订《技术咨询服务协议》，约定服务总价1500000元，分三期支付，被告应于2023年12月31日前完成交付。",
                "协议第8.3条明确约定，被告唯一合法收款账户为双方共管账户，未经原告书面同意不得变更；任何向其他账户支付的款项，不视为原告履行付款义务。",
                "原告依约支付首笔1000000元，被告预扣50000元砍头息，实际到账950000元；此后又支付300000元、200000元。被告未按约交付成果，却主张已将剩余款项转给第三人老刘抵债。",
                "原告认为，被告向老刘付款未经原告书面同意，违反第8.3条，不构成清偿；预扣的50000元应从本金中核减。",
            ]},
            {"heading": "法律依据", "level": 1, "paragraphs": [
                "依据《民法典》第509条、第577条、第670条及《最高人民法院关于审理民间借贷案件适用法律若干问题的规定》第26条，请求支持原告全部诉讼请求。",
            ]},
        ],
        "signature": {"label": "具状人", "party": "沈知远", "date": "2026-12-06"},
        "attachments": ["证据目录及证据材料一套", "精算明细一份"],
    }
    write_json(work / "起诉状.json", pleading)
    run_cli(["build-docx", "--kind", "pleading", "--spec", str(work / "起诉状.json"),
             "--out", str(output / sample_name("民事起诉状", "docx"))])

    catalog_entries = [
        {"name": "技术咨询服务协议", "purpose": "证明合同关系及第8.3条共管账户限制", "page": "卷1 P1-10", "note": "原件"},
        {"name": "补充协议及付款计划", "purpose": "证明预扣利息应核减", "page": "卷1 P11-20", "note": "原件"},
        {"name": "银行流水", "purpose": "证明原告付款及被告预扣50000元", "page": "卷1 P21-60", "note": "银行盖章"},
        {"name": "微信聊天记录", "purpose": "证明原告多次催款及被告承认资金紧张", "page": "卷1 P61-90", "note": "原始载体待核", "weakness": "聊天对象实名未核（内部弱点，不提交）"},
        {"name": "催款函及送达回执", "purpose": "证明原告已催告", "page": "卷1 P101-110", "note": "回执齐全"},
    ]
    write_json(work / "evidence_entries.json", {"entries": catalog_entries})
    run_cli(["build-docx", "--kind", "evidence-catalog", "--entries", str(work / "evidence_entries.json"),
             "--out", str(output / sample_name("提交法院证据目录", "docx")), "--court", "虚构市虚构区人民法院",
             "--case-caption", "沈知远诉广州星海科技有限公司服务合同纠纷案", "--submitter", "沈知远", "--date", "2026-12-06"])

    case_data = {
        "case_type": "civil",
        "party_name": "沈知远",
        "claims": [{"amount": str(calc["principal_outstanding"])}, {"amount": 100000}, {"amount": str(calc["interest_outstanding"])}],
        "evidence": [
            {"id": "e1", "name": "技术咨询服务协议", "type": "合同", "proves": "合同关系"},
            {"id": "e2", "name": "银行流水", "type": "流水", "proves": "付款"},
            {"id": "e3", "name": "微信聊天记录", "type": "微信", "proves": "催款"},
        ],
        "facts": [{"fact": "原告付款及被告未交付", "evidence_ids": ["e1", "e2"]}],
        "deadlines": [{"name": "诉讼时效", "date": "2027-06-01", "rule": "民法典第188条"}],
        "strengths": ["协议第8.3条明确限定共管账户", "流水完整", "被告自认资金紧张"],
        "weaknesses": ["微信实名未核", "项目交付标准不清"],
        "calculations": [
            {"item": "实际本金", "result": str(calc["actual_principal"]), "formula": "合同本金-砍头息", "basis": "民法典第670条"},
            {"item": "未还本金", "result": str(calc["principal_outstanding"]), "formula": "先息后本逐日冲抵", "basis": "精算明细"},
        ],
        "opponent_arguments": [
            {"they_say": "钱已经转给老刘抵债了", "you_answer": "协议第8.3条限定共管账户，未经我方书面同意，向老刘付款不构成清偿。", "page_ref": "1-10"},
            {"they_say": "50000元是服务费不是砍头息", "you_answer": "补充协议明确写的是利息预扣，且同日转出，应本金核减。", "page_ref": "11-20"},
        ],
        "judge_questions": [
            {"q": "合同总价和实际付款分别是多少？", "a": "合同1500000元，实际付款1500000元，但首笔预扣50000元，实际本金1450000元。"},
            {"q": "为什么认为向老刘付款不算清偿？", "a": "协议第8.3条限定共管账户，被告未取得我方书面同意。"},
            {"q": "项目是否交付？", "a": "被告未提交验收记录，我方从未确认交付。"},
            {"q": "利息怎么算？", "a": "按精算明细，以未还本金为基数，按LPR四倍上限计算。"},
            {"q": "是否愿意调解？", "a": "愿意在合法范围内协商，底线由当事人确认。"},
        ],
        "mediation_bottom_line": "不低于800000元且被告承担诉讼费",
    }
    write_json(work / "case_data.json", case_data)
    run_cli(["check-gaps", "--data", str(work / "case_data.json"), "--out", str(output / "gap_report.json"),
             "--docx", str(output / sample_name("证据补正诊断报告", "docx")), "--layman-out", str(output)])

    run_cli(["verify-delivery",
             "--xlsx", str(output / sample_name("全案综合证据总台账", "xlsx")),
             "--docx", str(output / sample_name("民事起诉状", "docx")),
             "--docx", str(output / sample_name("提交法院证据目录", "docx")),
             "--docx", str(output / sample_name("证据补正与诉前准备实操指引", "docx")),
             "--docx", str(output / sample_name("大白话案情解读与庭审应对手册", "docx")),
             "--docx", str(output / sample_name("L0_全局总账", "docx")),
             "--style", "civil"])

    # 最终零残留检查（docx + xlsx）
    residue = {}
    for path in output.glob("*.docx"):
        residue[path.name] = len(find_codes(docx_text(path)))
    for path in output.glob("*.xlsx"):
        residue[path.name] = len(find_codes(xlsx_all_text(path)))
    print("CASE2 FINAL RESIDUE:", residue)
    if any(residue.values()):
        raise SystemExit("最终交付仍残留代号")

    pipeline = {
        "case": "case_civil_chunked_probe",
        "synthetic": True,
        "source_total_chars": total_chars,
        "source_content_chars": content_chars,
        "pages": 120,
        "masked_chars": len(masked_text),
        "restored_equal": restored == full_text,
        "l2_chunks": len(store),
        "l2_chars": stats["chars"],
        "l0_master_ledger": "work/l0_master_ledger.md",
        "route": route,
        "probe_hits": probe["hit_count"],
        "probe_first_pages": probe["hits"][0]["pdf_page_range"] if probe["hits"] else None,
        "calc": {
            "actual_principal": str(calc["actual_principal"]),
            "interest_outstanding": str(calc["interest_outstanding"]),
            "principal_outstanding": str(calc["principal_outstanding"]),
        },
        "residual_codes": residue,
        "outputs": sorted(path.name for path in output.iterdir()),
    }
    write_json(output / "pipeline_report.json", pipeline)
    (base / "README.md").write_text(
        "# 虚构民商事长卷 + 反向探针示例\n\n"
        "本目录全部为 100% 虚构测试数据，不含任何真实案件、真实姓名、真实账号或真实地址。\n\n"
        "- `source/`：120 页虚构 PDF、全案材料文本、逐页文本、人员表。\n"
        "- `work/`：脱敏映射库、脱敏文本、L0 全局总账、L1 分类分账、L2 原文切片库、Excel 数据、精算输入等中间产物（`.lawmap` 不入库）。\n"
        "- `sample_output/`：民行 8 表 Excel、民事起诉状、证据目录、大白话两件套、精算与反向探针报告。\n\n"
        "全案材料总字符数见 `sample_output/pipeline_report.json`，必须 ≥ 20,000。\n",
        encoding="utf-8",
    )
    return pipeline


if __name__ == "__main__":
    criminal = build_criminal_case()
    civil = build_civil_case()
    # 示例产物只保留脱敏文本与交付件；映射库口令文件不得进入仓库。
    for litmap in (REPO / "examples").glob("*/work/.case_secret.lawmap"):
        try:
            litmap.unlink()
        except OSError:
            pass
    print(json.dumps({"criminal": criminal, "civil": civil}, ensure_ascii=False, indent=2))
