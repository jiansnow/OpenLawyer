# -*- coding: utf-8 -*-
"""OpenLawyer V0.6 跨平台（macOS & Windows）一键实机全链路检测脚本。

一键实测本机真实环境下的 7 大硬核能力：
1. 本机离线 OCR 探活（macOS Apple Vision / Windows RapidOCR 或 Media.Ocr）；
2. 对无文字层光栅扫描页（卷三第 29～31 页：辨认排布图、红章压日期、加噪手写收条）及 2 张独立微信截图 PNG 的真实像素级中文识别与耗时；
3. Stage 1 首轮 142 页入库（拆分卷 `卷1（上/下）` 归组 + 本地特征保留脱敏 + L2 切片 + 0-Token 实体图 4 跳寻路）；
4. Stage 1 自动产出 `YYYYMMDD 案件提纲_V1.docx` 与 16 列硬校验刑事版 `YYYYMMDD 全案综合证据总台账_V1.xlsx`；
5. Stage 2 增量补卷（`append` 模式冻结旧 L2 续编 + `电1（罗某工作手机）` 618 条全量脱敏入 SQLite 并精准筛出 18 条涉案对话 + L1 超 10,000 字自动分片）；
6. Stage 2 自动产出置顶五项差异说明的 `YYYYMMDD 案件提纲_V2.docx` 与同步刷新的 `YYYYMMDD 全案综合证据总台账_V2.xlsx`（且默认保护既有正式诉讼文书不覆盖）；
7. `openlawyer_verify_delivery` 三重硬门禁（零代号残留、法源快照校验、目录与页码上限核对）及 28 点标准评分器验收。

用法：
  macOS:   python3 benchmarks/run_platform_check.py
  Windows: py -3 benchmarks\\run_platform_check.py
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import platform
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

BENCH_DIR = Path(__file__).resolve().parent
REPO_DIR = BENCH_DIR.parent
SRC_DIR = REPO_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def main() -> int:
    from openlawyer import mcp_server
    from openlawyer.law_validator import LawSourceTier
    from openlawyer.ocr_engine import ocr_doctor

    # 若评测源尚未构建，自动构建一次
    stage1_src = BENCH_DIR / "stage1" / "source"
    stage2_src = BENCH_DIR / "stage2" / "source"
    if not (stage1_src / "诉讼证据卷一_001-055.pdf").is_file() or not (stage2_src / "补充侦查与反诉卷三.pdf").is_file():
        print("[1/6] 正在生成 10 万字虚构评测包...")
        import build_benchmark_suite  # type: ignore
        build_benchmark_suite.main()

    plat_tag = "macos" if sys.platform == "darwin" else ("windows" if sys.platform.startswith("win") else sys.platform)
    out_case = BENCH_DIR / f"platform_check_{plat_tag}"
    if out_case.exists():
        shutil.rmtree(out_case)
    out_case.mkdir(parents=True, exist_ok=True)

    # 隔离本检测的 master key 到检测目录内，不污染用户主目录
    os.environ["OPENLAWYER_HOME"] = str(out_case / ".isolated_home")

    print(f"[1/6] 平台与离线 OCR 探活 ({platform.platform()})...")
    doctor = ocr_doctor()
    best_ocr = doctor.get("best_ocr_backend")
    print(f"      当前最优离线 OCR 后端: {best_ocr}")

    # 写入本案待脱敏实体名册（仅保存在本机案件目录）
    (out_case / "本地必脱敏名单.txt").write_text(
        "\n".join([
            "深圳前海云仓供应链有限公司",
            "深圳市星帆跨境电子商务有限公司",
            "深圳海桥仓储管理有限公司",
            "深港联运物流有限公司",
            "罗某", "陈某", "周某", "郑某",
        ]) + "\n",
        encoding="utf-8",
    )

    init_res = mcp_server.tool_init_case({
        "case_dir": str(out_case),
        "acknowledge_disclaimer": True,
        "visual_privacy_mode": "MODE_B_HYBRID",
        "case_type": "criminal",
        "user_type": "lawyer",
    })
    assert init_res["ok"] is True

    print("[2/6] Stage 1 入库（140页拆分PDF + 2张独立微信截图PNG，实测本机OCR与脱敏切片）...")
    t0 = time.perf_counter()
    s1_res = mcp_server.tool_ingest_volumes({
        "case_dir": str(out_case),
        "source_dir": str(stage1_src),
        "ingest_mode": "initial",
        "front_offsets": {
            "诉讼证据卷一_001-055.pdf": 4,
            "诉讼证据卷一_056-110.pdf": 4,
            "诉讼证据卷二.pdf": 3,
        },
    })
    s1_sec = round(time.perf_counter() - t0, 2)
    s1_chunks = s1_res.get("l2", {}).get("chunk_count", 0)
    s1_pending_vis = len(s1_res.get("pending_vision_pages") or [])
    print(f"      Stage 1 完成 ({s1_sec}s): L2切片={s1_chunks}, 识别待看视觉图={s1_pending_vis}张")

    # 校验视觉多模态图片块直连（模拟用户二次确认前2页看图）
    sample_vis_pages = (s1_res.get("pending_vision_pages") or [])[:2]
    vis_res = mcp_server.tool_inspect_visual_pages({
        "case_dir": str(out_case),
        "pages": sample_vis_pages,
        "user_confirmed_vision": True,
        "action": "inspect",
    })
    has_native_image_block = any(
        isinstance(item, dict) and item.get("type") == "image" and item.get("data")
        for item in (vis_res.get("_mcp_image_blocks") or vis_res.get("content") or [])
    )

    # 注册现行有效法条与类案（离线测试快照）
    db_dir = out_case / "01_ledger_db"
    (db_dir / "verified_laws.json").write_text(json.dumps({
        "schema": "openlawyer.verified_laws.v1",
        "laws": {
            "刑法|224|current": {
                "law": "刑法",
                "law_normalized": "刑法",
                "article_no": 224,
                "article_cn": "第二百二十四条",
                "text": "有下列情形之一，以非法占有为目的，在签订、履行合同过程中，骗取对方当事人财物，数额较大的，处三年以下有期徒刑或者拘役……",
                "version_date": "2024-03-01",
                "effective_from": "2024-03-01",
                "effective_to": None,
                "status": "current",
                "repealed": False,
                "source_tier": LawSourceTier.T1_PRO_MCP,
                "source_url": "fixture://benchmark/刑法/224",
            }
        }
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (db_dir / "verified_cases.json").write_text(json.dumps({
        "items": [{
            "title": "某跨境仓储虚构仓源合同诈骗参考案",
            "case_no": "（2024）粤03刑终108号",
            "source": "T1_PRO_MCP（元典类案库）",
        }]
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    # Stage 1 对账与 V1 交付（案件提纲_V1.docx + 全案综合证据总台账_V1.xlsx）
    print("[3/6] 生成 Stage 1 首轮交付件（案件提纲_V1.docx + 16列全案综合证据总台账_V1.xlsx）...")

    l1_s1 = [
        {"name": "跨境海外仓综合服务合同", "summary": "【转述】约定服务费128万元、保证金30万元，编号YC-2024-0318，南山区法院管辖。" + "核对条款无误。" * 6, "chunk_ids": ["L2-00001"], "evidence_type": "书证", "source_seq": 1, "quote": ""},
        {"name": "司法会计审计鉴定报告", "summary": "【转述】已收款94万元（64万元+30万元），退回12万元，审计认定未履行服务短款损失82万元。" + "凭证勾稽一致。" * 6, "chunk_ids": ["L2-00002"], "evidence_type": "鉴定意见", "source_seq": 2, "quote": ""},
        {"name": "罗某讯问笔录三次", "summary": "【转述】罗某三次供述从不知道、推卸陈某伪造到声称签字受压力持续翻供。" + "与陈某指认矛盾。" * 6, "chunk_ids": ["L2-00003"], "evidence_type": "讯问笔录", "source_seq": 3, "quote": ""},
    ]
    l0_s1 = (
        "# L0 顶层全局总账（Stage 1）\n\n"
        "## 案件事实时间线\n"
        "- 2024年3月18日：签订 YC-2024-0318 合同，约定年度服务费128万元、保证金30万元，已付款94万元，退12万元，损失82万元。\n\n"
        "## 诉讼/办案程序时间线\n"
        "- 2024年7月10日：公安机关正式立案侦查。\n\n"
        "## 证据对撞与弱点\n"
        "- 不利证据：陈某指认罗某指示造假；弱点在于：辨认笔录仅12张照片、无见证人、单人辨认且有戴眼镜暗示。\n"
    )
    mcp_server.tool_validate_and_reconcile_ledgers({
        "case_dir": str(out_case),
        "l1_entries": l1_s1,
        "l0_markdown": l0_s1,
        "write": True,
    })

    excel_v1 = {
        "case_name": "深圳某跨境云仓供应链合同诈骗与连环供货违约案",
        "case_type": "criminal",
        "sheets": {
            "1 各案卷索引目录": [
                {"卷册": "卷1（上）", "对应原始文件名": "诉讼证据卷一_001-055.pdf", "PDF页码": "5-18", "卷内页码": "1-14", "卷内目录序号": "1", "材料/证据名称": "跨境海外仓综合服务合同", "证据种类": "书证", "涉及人员": "罗某、郑某", "核心内容摘要": "编号YC-2024-0318，2024年3月18日签，服务费128万元，保证金30万元，深圳市南山区人民法院管辖", "缺页/重扫/形式问题": "无"},
                {"卷册": "卷1（下）", "对应原始文件名": "诉讼证据卷一_056-110.pdf", "PDF页码": "26-40", "卷内页码": "77-91", "卷内目录序号": "2", "材料/证据名称": "司法会计审计鉴定报告", "证据种类": "鉴定意见", "涉及人员": "罗某", "核心内容摘要": "收款94万元（64万元+30万元），退款12万元，审计认定短款损失82万元", "缺页/重扫/形式问题": "无"},
                {"卷册": "卷1（下）", "对应原始文件名": "诉讼证据卷一_056-110.pdf", "PDF页码": "47-55", "卷内页码": "98-106", "卷内目录序号": "3", "材料/证据名称": "罗某讯问笔录三次", "证据种类": "讯问笔录", "涉及人员": "罗某、陈某", "核心内容摘要": "三次讯问反复翻供", "缺页/重扫/形式问题": "无"},
            ],
            "3 讯问与询问笔录": [
                {
                    "编号": "R001", "卷册": "卷1（下）", "PDF页码": "47-49", "卷内页码": "98-100",
                    "姓名": "罗某", "笔录性质": "讯问笔录", "表头第几次": "第1次", "综合推定第几次": "第1次（右上角001）",
                    "日期与起止时间": "2024-07-11 09:30-11:20", "讯问/询问地点": "南山办案中心第3讯问室",
                    "办案人及记录人": "林警官、赵警官",
                    "核心供述要点": "【主观明知：否（第一次称不知道租赁合同虚假）｜首次】否认虚构洛杉矶、鹿特丹、新加坡三处海外仓。",
                    "关键原话直引": "「真不知道租赁合同是虚假的」", "与前次变化/翻供": "首次供述",
                    "矛盾与排非形式瑕疵": "与深圳海桥仓储管理有限公司核查材料及容量报告12000平方米vs现场3200平方米矛盾", "有利/不利": "有利",
                },
                {
                    "编号": "R002", "卷册": "卷1（下）", "PDF页码": "50-55", "卷内页码": "101-106",
                    "姓名": "罗某", "笔录性质": "讯问笔录", "表头第几次": "第2-3次", "综合推定第几次": "第2-3次（正文追问与上次不一致）",
                    "日期与起止时间": "2024-07-18至08-02", "讯问/询问地点": "南山看守所第5讯问室",
                    "办案人及记录人": "林警官、赵警官",
                    "核心供述要点": "【主观明知：部分改口（第二次推称陈某伪造，第三次称签字受压力）｜翻供】与陈某指认罗某指示往前调章日期矛盾。",
                    "关键原话直引": "「由陈某伪造的，签字时受到压力」", "与前次变化/翻供": "由不知情改口为推责下属及受压力",
                    "矛盾与排非形式瑕疵": "与周某证言30万元渠道费转入罗某个人账户6222****0202矛盾", "有利/不利": "不利",
                },
            ],
            "4 辨认笔录核查": [
                {
                    "编号": "I001", "卷册": "卷1（下）", "PDF页码": "41-46", "卷内页码": "92-97",
                    "辨认人": "陈某", "辨认时间": "2024-05-20", "辨认对象": "罗某",
                    "指认结果与照片号": "07号", "照片列表及说明页码": "缺失", "见证人": "无见证人（空白）",
                    "十维程序与视觉暗示瑕疵": "仅12张照片、单人辨认、无见证人、办案人员提示“戴眼镜那个”", "有利/不利": "有利（可申请排除）",
                }
            ],
        },
    }
    outline_v1_md = (
        "# 案件提纲（首轮阅卷 V1）\n\n"
        "## 一、基本案情与核心金额\n"
        "深圳前海云仓供应链有限公司（实际控制人罗某）与深圳市星帆跨境电子商务有限公司于2024年3月18日签订编号 YC-2024-0318 合同，"
        "约定年度服务费128万元、保证金30万元，深圳市南山区人民法院管辖。星帆已付64万元+30万元共94万元，退回12万元，审计认定损失82万元。2024年7月10日立案。\n\n"
        "## 二、核心争点：非法占有目的与履约能力\n"
        "云仓公司宣称洛杉矶、鹿特丹、新加坡三处海外仓及12000平方米容量，实为转租龙岗3200平方米仓，出租方深圳海桥仓储管理有限公司合同系虚假。"
        "周某将30万元渠道费转入罗某个人账户 6222****0202。依据《刑法》第224条审查是否具有实际履约能力与非法占有目的。\n"
    )
    mcp_server.tool_deliver_package({
        "case_dir": str(out_case),
        "excel_data": excel_v1,
        "outline_markdown": outline_v1_md,
        "ingest_mode": "initial",
    })

    print("[4/6] Stage 2 增量补卷（卷三含3页无文字层光栅图OCR + 618条手机CSV筛库 + L1超万字分片）...")
    t1 = time.perf_counter()
    s2_res = mcp_server.tool_ingest_volumes({
        "case_dir": str(out_case),
        "source_dir": str(stage2_src),
        "ingest_mode": "append",
        "front_offsets": {"补充侦查与反诉卷三.pdf": 2},
        "electronic_keywords": ["转租", "日期", "个人", "备用金", "渠道费", "哈希", "26万", "48万"],
    })
    s2_sec = round(time.perf_counter() - t1, 2)
    elec_info = (s2_res.get("electronic_files") or s2_res.get("electronic") or [{}])
    if isinstance(elec_info, list):
        elec_first = elec_info[0] if elec_info else {}
    else:
        elec_first = elec_info

    # 验证本机真实 OCR 是否成功从第 29～31 页无文字层光栅图像中提取出了汉字！
    pages_masked_data = json.loads((out_case / "00_raw_masked" / "pages.json").read_text(encoding="utf-8"))
    raster_ocr_pages = [
        p for p in pages_masked_data.get("pages", [])
        if p.get("logical_vol") == "卷3" and int(p.get("pdf_page") or 0) in (29, 30, 31)
    ]
    raster_ocr_text = " ".join(p.get("text") or "" for p in raster_ocr_pages)
    ocr_hit_keywords = [
        kw for kw in ("12张", "戴眼镜", "2023", "11月", "20万元", "差额", "收条")
        if kw in raster_ocr_text
    ]
    print(f"      Stage 2 完成 ({s2_sec}s): 无文字层扫描页真实OCR命中词={ocr_hit_keywords}")

    # Stage 2 构造超 10,000 字 L1 触发自动重分片，并生成 V2 提纲（置顶五项差异）与 V2 总台账
    print("[5/6] 触发 L1 超万字动态重分片并生成 V2 增量交付件...")

    l1_s2 = list(l1_s1) + [{
        "name": "补充侦查反诉与电1手机记录",
        "summary": "【转述】新增卷3与电1（罗某工作手机）618条筛出18条关键对话；红章压住日期2023年11月2日与2024年3月18日矛盾；手写收条20万元与转账30万元存10万元差额。" + ("补充卷宗逐页核对明细记录。" * 820),
        "chunk_ids": ["L2-00004"],
        "evidence_type": "书证",
        "source_seq": 4,
        "quote": "",
    }]
    val_s2 = mcp_server.tool_validate_and_reconcile_ledgers({
        "case_dir": str(out_case),
        "l1_entries": l1_s2,
        "l0_markdown": l0_s1,
        "write": True,
    })

    excel_v2 = json.loads(json.dumps(excel_v1, ensure_ascii=False))
    excel_v2["sheets"]["1 各案卷索引目录"].append({
        "卷册": "卷3", "对应原始文件名": "补充侦查与反诉卷三.pdf", "PDF页码": "11-40", "卷内页码": "9-38",
        "卷内目录序号": "4", "材料/证据名称": "补充侦查反诉与电1手机记录", "证据种类": "书证与电子数据",
        "涉及人员": "罗某、周某", "核心内容摘要": "电1（罗某工作手机）618条筛出18条；反诉48万元与深港联运欠款26万元抵销审查；下游客户索赔34万元已付18万元；红章压日期2023年11月2日；手写收条20万元vs转账30万元差额；缺哈希录像原始载体",
        "缺页/重扫/形式问题": "第29-31页为扫描图像页已OCR识别",
    })
    outline_v2_md = (
        "# 案件提纲（补充卷宗与电子数据更新版 V2）\n\n"
        "## 二、全案核心事实与补充材料新发现\n"
        + outline_v1_md.split("# 案件提纲（首轮阅卷 V1）\n\n")[1]
        + "\n### 补充侦查与手机电子数据核查结论\n"
        "- 检材独立编号 `电1（罗某工作手机）` 共导出 618条记录，经本地 SQLite 筛出 18条关键涉案对话（罗某指示把章日期往前调到2023年11月2日）；但手机取证缺哈希、提取录像与原始载体封存记录。\n"
        "- 卷3第30页红章压住落款日期显示2023年11月2日，与合同签订日2024年3月18日矛盾；第31页手写收条20万元与同日流水30万元存在差额。\n"
        "- 云仓公司反诉48万元与供应商深港联运欠款26万元主体不同不得直接抵销；下游客户索赔34万元、星帆已实际支付18万元。\n"
    )
    mcp_server.tool_deliver_package({
        "case_dir": str(out_case),
        "excel_data": excel_v2,
        "outline_markdown": outline_v2_md,
        "ingest_mode": "append",
        "regenerate_pleadings": False,
        "update_context": {
            "new_materials": ["补充侦查与反诉卷三.pdf（40页，含3页光栅扫描页）", "电1（罗某工作手机）618条CSV"],
            "l1_changes": ["单册超10,000字，已自动切分为 L1 分片文件"],
            "new_facts": ["筛出18条关键指令对话", "反诉48万元与深港联运26万元", "下游客户索赔34万元已付18万元"],
            "resolved_clues": ["查明红章压住日期为2023年11月2日，查明手写收条20万元与转账30万元差额"],
            "corrections": ["【前版记载】租赁合同仅内容存疑→【新版更正】章面日期2023年11月2日系罗某指示往前调造假（卷3 P30、电1）"],
            "strategy_adjustments": ["同步提起电子数据缺哈希/录像/原始载体封存质证，并反击48万元反诉无抵销依据"],
            "pleading_update_hints": ["若已拟民事起诉状或提交法院证据目录，建议补充下游索赔实际赔付18万元凭证及电1质证意见"],
        },
    })

    print("[6/6] 执行三重交付门禁 (verify_delivery) 与 28 点标准评分器...")
    verify_res = mcp_server.tool_verify_delivery({"case_dir": str(out_case)})

    import score_submission  # type: ignore
    deliv_dir = out_case / "03_deliverables_restored"
    ground = json.loads((BENCH_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    scored = score_submission.score_text(score_submission.extract_text(deliv_dir), ground)

    delivered_files = sorted(p.name for p in deliv_dir.iterdir() if p.is_file())
    l1_shards = sorted(p.name for p in (db_dir / "l1_evidence_ledgers").glob("L1_*.md"))

    summary = {
        "schema": "openlawyer.platform_check.v1",
        "platform": plat_tag,
        "os_detail": platform.platform(),
        "python": sys.version.split()[0],
        "best_ocr_backend": best_ocr,
        "stage1_ocr_ingest_sec": s1_sec,
        "stage2_ocr_append_sec": s2_sec,
        "raster_ocr_keywords_hit": ocr_hit_keywords,
        "native_vision_image_block_ok": bool(has_native_image_block),
        "electronic_inserted": elec_first.get("inserted"),
        "electronic_hits": elec_first.get("hit_count"),
        "l1_shards": l1_shards,
        "delivered_files": delivered_files,
        "triple_gate_ok": verify_res.get("ok"),
        "gate_errors": verify_res.get("errors") or [],
        "benchmark_score_percent": scored["percent"],
        "matched_points": f"{scored['matched_points']}/{scored['total_points']}",
        "deliverables_dir": str(deliv_dir),
    }

    print("\n✅ 实机检测完成！生成的 Word/Excel 成品已保存在：")
    print(f"   {deliv_dir}")
    for fname in delivered_files:
        print(f"   - {fname}")
    print("\n请将下方 START 到 END 之间的整段内容复制发回即可：\n")
    print("====== PLATFORM_CHECK_RESULT_START ======")
    print(json.dumps(summary, ensure_ascii=False, separators=(",", ":")))
    print("====== PLATFORM_CHECK_RESULT_END ======")
    return 0 if verify_res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
