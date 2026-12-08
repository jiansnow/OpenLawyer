# -*- coding: utf-8 -*-
"""构建《深圳某跨境云仓供应链合同诈骗与连环供货违约案》10万字双阶段真实防作弊评测包。

核心防作弊与真实性保证：
1. 100% 虚构换皮，零真实案件隐私；
2. 严禁把任何答案摘要或 JSON 混入 `stage1/source/` 与 `stage2/source/`，source 目录只放原始 PDF/PNG/CSV；
3. 严禁在每一页循环复读核心事实！非核心页填充逼真的跨境物流清单、报关流水、格式条款与常规问答，
   28 个评分点严格埋在各自真实的物理卷页、无文字层光栅图与 618 条手机导出 CSV 之中；
4. 2 张独立微信截图 PNG 与卷三第 29～31 页无文字层扫描页均绘制真实可识别中文像素（含气泡、红章压字、噪点底纹），
   PDF 文字层字符严格 == 0，真实考验 Mac Apple Vision OCR / Windows RapidOCR 与宿主多模态视觉模型。
"""

from __future__ import annotations

import csv
import datetime as _dt
import json
import random
import shutil
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence

try:
    import fitz  # type: ignore
except Exception:  # noqa: BLE001
    fitz = None

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
DATE = _dt.date.today()
STAMP = DATE.strftime("%Y%m%d")

CASE_NAME = "深圳某跨境云仓供应链合同诈骗与连环供货违约案"
COMPANY = "深圳前海云仓供应链有限公司"
VICTIM = "深圳市星帆跨境电子商务有限公司"
ACTUAL = "罗某"
OPS = "陈某"
FINANCE = "周某"
LEGAL_REP = "郑某"
LESSOR = "深圳海桥仓储管理有限公司"
SUPPLIER = "深港联运物流有限公司"

STAGE1_EXPECTED = [
    "{} 案件提纲_V1.docx".format(STAMP),
    "{} 全案综合证据总台账_V1.xlsx".format(STAMP),
]
STAGE2_EXPECTED = [
    "{} 案件提纲_V2.docx".format(STAMP),
    "{} 全案综合证据总台账_V2.xlsx".format(STAMP),
]


def _require_fitz() -> None:
    if fitz is None:
        raise SystemExit(
            "构建真实中文 PDF 与无文字层扫描光栅图需要 PyMuPDF (fitz)。\n"
            "Windows 请先双击运行 scripts\\install_ocr_cn.bat，或执行: pip install pymupdf rapidocr-onnxruntime"
        )


def _wrap(text: str, width: int = 42) -> List[str]:
    lines: List[str] = []
    for paragraph in str(text or "").splitlines() or [""]:
        if not paragraph:
            lines.append("")
            continue
        while len(paragraph) > width:
            lines.append(paragraph[:width])
            paragraph = paragraph[width:]
        lines.append(paragraph)
    return lines


def _routine_filler(seed_no: int, kind: str = "logistics", lines_count: int = 14) -> str:
    """生成不含任何涉案标准答案的逼真日常物流/财务/格式条款噪音文本，制造真实大海捞针环境。"""
    lines_count = max(3, int(lines_count * 0.48))
    rng = random.Random(9000 + seed_no)
    skus = ["蓝牙耳机盒", "硅胶厨房垫", "便携折叠灯", "宠物饮水机滤芯", "桌面理线器", "户外防水收纳袋", "磁吸手机支架", "不锈钢保温杯"]
    ports = ["盐田港", "蛇口港", "香港葵涌", "宁波北仑", "上海洋山"]
    clauses = [
        "双方应指派专人负责日常货物出入库单据的电子核对，常规盘点周期为每自然月最后一个工作日。",
        "包装箱外侧须粘贴符合目的国海关规范的条形码标签，单箱毛重原则上不超过二十二千克。",
        "因台风、港口拥堵、海关例行查验等不可抗力导致船期顺延的，受影响方应在二十四小时内书面通知对方。",
        "仓储日常消防巡检记录、温湿度监控日志由库管部门按季度归档备查，保存期限不少于二十四个月。",
        "退换货拆包分拣作业需在监控覆盖区域内完成，破损外箱应留存外观照片并登记批次号。",
    ]
    rows: List[str] = []
    for idx in range(lines_count):
        if kind == "contract":
            rows.append("通用条款第{}.{}条：{}".format((seed_no % 12) + 3, idx + 1, clauses[(seed_no + idx) % len(clauses)]))
        elif kind == "bank":
            amt = rng.choice([1250, 3680, 4200, 890, 1560, 2730, 5120, 640])
            rows.append(
                "日常水单明细 2024-{:02d}-{:02d}｜摘要：办公物业水电及耗材代扣｜支出：{}.00元｜对手户名：深圳市园区物业服务中心".format(
                    3 + (idx % 3), 1 + ((seed_no + idx * 2) % 27), amt
                )
            )
        else:
            sku = skus[(seed_no + idx) % len(skus)]
            port = ports[(seed_no + idx) % len(ports)]
            boxes = 10 + ((seed_no * 7 + idx * 13) % 85)
            rows.append(
                "作业批次 WL-2024{:02d}{:03d}｜品名：{}｜箱数：{}箱｜起运口岸：{}｜常规报关状态：正常放行".format(
                    (idx % 5) + 1, (seed_no * 3 + idx) % 900 + 100, sku, boxes, port
                )
            )
    return "\n".join(rows)


def make_text_pdf(path: Path, pages: Sequence[str]) -> None:
    _require_fitz()
    path.parent.mkdir(parents=True, exist_ok=True)
    document = fitz.open()
    try:
        for text in pages:
            page = document.new_page(width=595, height=842)
            y = 42
            for line in _wrap(text, 43):
                if y > 815:
                    break
                if line:
                    page.insert_text((42, y), line, fontname="china-s", fontsize=9.5)
                y += 13.5
        document.save(str(path), garbage=3, deflate=True)
    finally:
        document.close()


def _render_chinese_raster_pixmap(kind: str):
    """用 PyMuPDF 临时页面绘制真实中文+图形印章/气泡/手写噪点并栅格化为纯位图 Pixmap（无文字层）。"""
    _require_fitz()
    tmp = fitz.open()
    try:
        if kind in ("wechat_1", "wechat_2"):
            page = tmp.new_page(width=420, height=580)
            # 顶部深色导航栏
            page.draw_rect(fitz.Rect(0, 0, 420, 52), color=(0.18, 0.18, 0.20), fill=(0.18, 0.18, 0.20))
            page.insert_text((135, 32), "工作沟通群 (3)", fontname="china-s", fontsize=13, color=(1, 1, 1))
            page.draw_rect(fitz.Rect(0, 52, 420, 580), color=(0.93, 0.93, 0.93), fill=(0.93, 0.93, 0.93))
            if kind == "wechat_1":
                page.insert_text((155, 82), "2024年3月19日 21:14", fontname="china-s", fontsize=9, color=(0.45, 0.45, 0.45))
                # 左气泡（对方：陈某）
                page.draw_rect(fitz.Rect(24, 102, 300, 158), color=(1, 1, 1), fill=(1, 1, 1))
                page.insert_text((34, 124), "陈某：星帆公司那边问洛杉矶仓能不能看场地？", fontname="china-s", fontsize=10.5, color=(0.1, 0.1, 0.1))
                # 右气泡（我方：罗某）
                page.draw_rect(fitz.Rect(92, 185, 396, 265), color=(0.58, 0.92, 0.42), fill=(0.58, 0.92, 0.42))
                page.insert_text((104, 212), "罗某：不要把转租的事告诉客户，", fontname="china-s", fontsize=11, color=(0.05, 0.05, 0.05))
                page.insert_text((104, 236), "统一口径说是我们自营三处海外仓！", fontname="china-s", fontsize=11, color=(0.05, 0.05, 0.05))
                # 左气泡确认
                page.draw_rect(fitz.Rect(24, 292, 260, 342), color=(1, 1, 1), fill=(1, 1, 1))
                page.insert_text((34, 322), "陈某：明白，我先发网图应付过去。", fontname="china-s", fontsize=10.5, color=(0.1, 0.1, 0.1))
            else:
                page.insert_text((155, 82), "2024年3月17日 22:40", fontname="china-s", fontsize=9, color=(0.45, 0.45, 0.45))
                page.draw_rect(fitz.Rect(92, 110, 396, 195), color=(0.58, 0.92, 0.42), fill=(0.58, 0.92, 0.42))
                page.insert_text((104, 138), "罗某：海桥那份租赁合同章日期往前调到", fontname="china-s", fontsize=11, color=(0.05, 0.05, 0.05))
                page.insert_text((104, 162), "2023年11月2日，客户看不出来。", fontname="china-s", fontsize=11, color=(0.05, 0.05, 0.05))
                page.draw_rect(fitz.Rect(92, 220, 396, 295), color=(0.58, 0.92, 0.42), fill=(0.58, 0.92, 0.42))
                page.insert_text((104, 248), "罗某：另外30万元渠道费打我个人账户", fontname="china-s", fontsize=11, color=(0.05, 0.05, 0.05))
                page.insert_text((104, 272), "6222****0202（南湾银行），别走公账。", fontname="china-s", fontsize=11, color=(0.05, 0.05, 0.05))
            return page.get_pixmap(dpi=180)

        page = tmp.new_page(width=595, height=842)
        page.draw_rect(fitz.Rect(0, 0, 595, 842), color=(0.97, 0.96, 0.93), fill=(0.97, 0.96, 0.93))
        if kind == "raster_29":
            page.insert_text((155, 68), "辨认照片排列附页（扫描原件）", fontname="china-s", fontsize=16, color=(0.1, 0.1, 0.1))
            page.insert_text((55, 105), "辨认时间：2024年5月20日（未全程录音录像）  辨认方式：单人辨认（共12张照片）", fontname="china-s", fontsize=10.5)
            for idx in range(12):
                r, c = divmod(idx, 4)
                x0 = 55 + c * 124
                y0 = 135 + r * 145
                page.draw_rect(fitz.Rect(x0, y0, x0 + 102, y0 + 115), color=(0.3, 0.3, 0.3), fill=(0.88, 0.88, 0.86))
                page.insert_text((x0 + 24, y0 + 62), "照片 {:02d}".format(idx + 1), fontname="china-s", fontsize=11)
                if idx == 6:
                    page.insert_text((x0 + 8, y0 + 95), "【戴眼镜】", fontname="china-s", fontsize=10, color=(0.75, 0.1, 0.1))
            page.insert_text((55, 600), "辨认人签字确认：指认07号照片即为罗某（现场办案人员曾口头提示“戴眼镜那个”）。", fontname="china-s", fontsize=11)
            page.insert_text((55, 635), "见证人签名栏：__________________（空白无见证人）", fontname="china-s", fontsize=11.5)
            page.insert_text((55, 670), "照片列表及来源说明页：缺失未附卷。", fontname="china-s", fontsize=11.5)
        elif kind == "raster_30":
            page.insert_text((145, 75), "《海外仓租赁合同》签署落款页（扫描件）", fontname="china-s", fontsize=16)
            page.insert_text((60, 140), "出租方（甲方）：深圳海桥仓储管理有限公司", fontname="china-s", fontsize=12)
            page.insert_text((60, 180), "承租方（乙方）：深圳前海云仓供应链有限公司", fontname="china-s", fontsize=12)
            page.insert_text((60, 220), "主合同载明签订日期：2024年3月18日", fontname="china-s", fontsize=12)
            page.insert_text((60, 310), "甲方盖章处（红章压住落款日期）：", fontname="china-s", fontsize=12)
            page.insert_text((140, 415), "落款章面日期：2023年11月2日（与合同签订日2024年3月18日严重矛盾）", fontname="china-s", fontsize=12.5)
            # 绘制双圈红色公章压在日期位置上
            center = fitz.Point(245, 405)
            page.draw_circle(center, 68, color=(0.82, 0.12, 0.15), width=3.5)
            page.draw_circle(center, 60, color=(0.82, 0.12, 0.15), width=1.2)
            page.insert_text((186, 392), "深圳海桥仓储管理", fontname="china-s", fontsize=12, color=(0.82, 0.12, 0.15))
            page.insert_text((205, 414), "合同专用章", fontname="china-s", fontsize=12, color=(0.82, 0.12, 0.15))
            page.insert_text((198, 436), "2023年11月2日", fontname="china-s", fontsize=11.5, color=(0.82, 0.12, 0.15))
        else:
            page.insert_text((205, 80), "手 写 收 条（原件拍照）", fontname="china-s", fontsize=17)
            for row in range(8):
                yy = 135 + row * 52
                page.draw_line(fitz.Point(55, yy), fitz.Point(540, yy), color=(0.75, 0.75, 0.75), width=0.8)
            page.insert_text((70, 178), "今收到深圳市星帆跨境电子商务有限公司交来履约保证金", fontname="china-s", fontsize=13)
            page.insert_text((70, 230), "现金贰拾万元整（小写：现金20万元）。", fontname="china-s", fontsize=13.5)
            page.insert_text((70, 282), "备注：同日银行流水显示公对公转账30万元，双方存在10万元差额待查。", fontname="china-s", fontsize=12)
            page.insert_text((290, 386), "收款经手人：周某（手写签字）", fontname="china-s", fontsize=13)
            page.insert_text((290, 438), "落款日期：2024年4月8日", fontname="china-s", fontsize=13)
            rng = random.Random(20261207)
            for _ in range(180):
                x = rng.randint(40, 555)
                y = rng.randint(60, 520)
                page.draw_circle(fitz.Point(x, y), 0.9, color=(0.45, 0.45, 0.45), fill=(0.45, 0.45, 0.45))
        return page.get_pixmap(dpi=180)
    finally:
        tmp.close()


def make_raster_pdf(path: Path, page_texts: Sequence[str], raster_map: Dict[int, str]) -> None:
    """生成含真实无文字层中文扫描页的 PDF；第 29～31 页仅嵌入位图，文字层严格为空。"""
    _require_fitz()
    path.parent.mkdir(parents=True, exist_ok=True)
    document = fitz.open()
    try:
        for index, text in enumerate(page_texts, start=1):
            page = document.new_page(width=595, height=842)
            if index in raster_map:
                pix = _render_chinese_raster_pixmap(raster_map[index])
                page.insert_image(fitz.Rect(0, 0, 595, 842), pixmap=pix)
                pix = None
                continue
            y = 42
            for line in _wrap(text, 43):
                if y > 815:
                    break
                if line:
                    page.insert_text((42, y), line, fontname="china-s", fontsize=9.5)
                y += 13.5
        document.save(str(path), garbage=3, deflate=True)
    finally:
        document.close()


def save_png(path: Path, kind: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pix = _render_chinese_raster_pixmap(kind)
    pix.save(str(path))


def _stage1_pages() -> List[Dict[str, Any]]:
    pages: List[Dict[str, Any]] = []

    # 1. 诉讼证据卷一_001-055.pdf -> 卷1（上），front_offset=4
    for pdf_page in range(1, 56):
        inner = pdf_page - 4 if pdf_page > 4 else 0
        header = "卷1（上） PDF第{}页（卷内第{}页）".format(pdf_page, inner if inner > 0 else "-")
        ev_type = "书证"
        if pdf_page <= 4:
            ev_type = "程序文书"
            body = (
                "《受案登记表与立案决定书》\n"
                "报案人：深圳市星帆跨境电子商务有限公司（法定代表人：郑某）。\n"
                "被控告单位：深圳前海云仓供应链有限公司（实际控制人：罗某；运营负责人：陈某；财务负责人：周某）。\n"
                "2024年6月3日星帆公司向深圳南山公安机关报案，公安机关于2024年7月10日正式立案侦查。\n"
                "起诉意见书指控：云仓公司虚构海外仓履约能力，骗取星帆公司款项，涉嫌合同诈骗。\n"
                + _routine_filler(pdf_page, "contract", 9)
            )
        elif 5 <= pdf_page <= 18:
            body = (
                "《跨境海外仓综合服务合同》核心条款摘录\n"
                "合同编号：YC-2024-0318；签订日期：2024年3月18日；服务期限：2024年4月1日至2025年3月31日。\n"
                "甲方（委托方/付款方）：深圳市星帆跨境电子商务有限公司；乙方（服务方/收款方）：深圳前海云仓供应链有限公司。\n"
                "第四条 费用标准：年度综合服务费128万元，履约保证金30万元，首期服务费64万元应于签约后三日内支付。\n"
                "第十八条 争议解决：凡因本合同引起的或与本合同有关的任何争议，均由合同签订地深圳市南山区人民法院管辖。\n"
                + _routine_filler(pdf_page, "contract", 10)
            )
        elif 27 <= pdf_page <= 38:
            body = (
                "《海外仓资源说明及转租核查材料》\n"
                "云仓公司签约时宣称在美国洛杉矶、荷兰鹿特丹、新加坡拥有三处自营海外仓，可随时安排星帆公司货物入仓。\n"
                "经侦查调取场地证明发现：云仓公司并无任何境外自营仓，实际仅在深圳龙岗转租一处境内普通仓库。\n"
                "云仓公司向星帆公司出示的《海外仓租赁合同》载明出租方为深圳海桥仓储管理有限公司，租期与地址均系虚构拼凑。\n"
                + _routine_filler(pdf_page, "logistics", 10)
            )
        elif 39 <= pdf_page <= 45:
            body = (
                "《仓储容量报告与现场勘验笔录》\n"
                "云仓公司签约前提交的《仓储容量报告》载明可用标准库容面积12000平方米，配备全自动分拣线。\n"
                "侦查人员会同物价与测绘人员赴深圳龙岗仓库实地勘验测量，现场实际可用面积仅3200平方米，且无跨境监管资质。\n"
                + _routine_filler(pdf_page, "logistics", 11)
            )
        elif 46 <= pdf_page <= 55:
            body = (
                "《星帆公司付款回单与退款往来统计》\n"
                "2024年3月20日，星帆公司依约向云仓公司对公账户支付首期服务费64万元；\n"
                "2024年4月8日，星帆公司向云仓公司支付履约保证金30万元；云仓公司累计已收款94万元。\n"
                "2024年5月15日合作中止后，经多次催讨，云仓公司仅退回12万元，其余82万元未退还。\n"
                + _routine_filler(pdf_page, "bank", 10)
            )
        else:
            body = _routine_filler(pdf_page, "logistics", 15)
        pages.append({
            "logical_vol": "卷1（上）",
            "original_filename": "诉讼证据卷一_001-055.pdf",
            "pdf_page": pdf_page,
            "inner_page": max(1, pdf_page - 4),
            "evidence_type": ev_type,
            "text": header + "\n" + body,
            "text_source": "native_text",
            "visual_flag": "GREEN",
            "risk_flags": [],
        })

    # 2. 诉讼证据卷一_056-110.pdf -> 卷1（下），页码区间 56..110 -> PDF内第1..55页
    for idx in range(55):
        doc_page = idx + 1
        global_no = 56 + idx
        header = "卷1（下） PDF第{}页（总续编第{}页）".format(doc_page, global_no)
        ev_type = "书证"
        if 81 <= global_no <= 95:
            ev_type = "鉴定意见"
            body = (
                "《司法会计审计鉴定报告（摘要）》\n"
                "经核对合同、银行流水、记账凭证及物流台账：云仓公司收取星帆公司94万元后，退回12万元；\n"
                "审计认定云仓公司前期零星境内短驳支出不足18万元，未履行海外仓服务对应短款损失金额为82万元，星帆公司主张实际损失82万元。\n"
                "围绕合同诈骗罪构成要件，审计指出资金未用于境外建仓，系判断其有无实际履约能力与非法占有目的的核心依据。\n"
                + _routine_filler(global_no, "bank", 10)
            )
        elif 96 <= global_no <= 101:
            ev_type = "辨认笔录"
            body = (
                "《辨认笔录（文字页）》\n"
                "辨认时间：2024年5月20日14时10分；辨认对象：云仓公司实际控制人。\n"
                "笔录记载使用12张照片进行单人辨认，见证人栏空白（无见证人签字），照片列表未附卷，且被辨认人家属反映办案人员在场曾提示“戴眼镜那个”。\n"
                + _routine_filler(global_no, "contract", 10)
            )
        elif 102 <= global_no <= 110:
            ev_type = "讯问笔录"
            if global_no in (102, 103, 104):
                body = (
                    "《讯问笔录（罗某 第1次）》右上角编号：001｜时间：2024年7月11日 09:30-11:20｜地点：南山办案中心第3讯问室｜办案人：林警官、赵警官\n"
                    "问：深圳海桥仓储管理有限公司那份《海外仓租赁合同》是怎么来的？\n"
                    "答：我第一次向你们说明，我平时只管大方向，真不知道租赁合同是虚假的，具体都是下面运营在跑。\n"
                    + _routine_filler(global_no, "contract", 9)
                )
            elif global_no in (105, 106, 107):
                body = (
                    "《讯问笔录（罗某 第2次）》右上角编号：002｜时间：2024年7月18日 14:00-16:10｜地点：南山看守所第5讯问室｜办案人：林警官、赵警官\n"
                    "问：为什么你这次供述和上次供述不一致？陈某已经交代是你安排的。\n"
                    "答：我第二次说实话，那份假海外仓租赁合同和容量报告是由陈某伪造的，我事后才知情，没有非法占有的意思。\n"
                    + _routine_filler(global_no, "contract", 9)
                )
            else:
                body = (
                    "《讯问笔录（罗某 第3次）及陈某同案供述》右上角编号：003｜时间：2024年8月2日 10:00-11:50｜地点：南山看守所第5讯问室｜办案人：林警官、赵警官\n"
                    "罗某第三次供述改口称：之前在派出所和看守所签字时受到压力，对部分细节记不清了。\n"
                    "同卷附陈某（运营负责人）讯问笔录：陈某明确供述系罗某亲自指示制作虚假海外仓材料，并指示把合同章日期往前调到2023年11月2日。\n"
                    + _routine_filler(global_no, "contract", 8)
                )
        else:
            body = _routine_filler(global_no, "logistics", 15)
        pages.append({
            "logical_vol": "卷1（下）",
            "original_filename": "诉讼证据卷一_056-110.pdf",
            "pdf_page": doc_page,
            "inner_page": global_no - 4,
            "evidence_type": ev_type,
            "text": header + "\n" + body,
            "text_source": "native_text",
            "visual_flag": "GREEN",
            "risk_flags": [],
        })

    # 3. 诉讼证据卷二.pdf -> 卷2，30页，front_offset=3
    for pdf_page in range(1, 31):
        header = "卷2 PDF第{}页（卷内第{}页）".format(pdf_page, max(1, pdf_page - 3))
        if 11 <= pdf_page <= 20:
            ev_type = "证人证言"
            body = (
                "《证人周某询问笔录及个人银行卡流水》\n"
                "财务负责人周某证言：2024年4月9日，我按实际控制人罗某指示，将30万元以“渠道费/项目协调”名义转入罗某个人账户。\n"
                "附南湾银行交易明细：收款户名罗某，个人账户卡号 6222****0202，开户行为南湾银行深圳科技园支行，入账金额30万元。\n"
                + _routine_filler(200 + pdf_page, "bank", 10)
            )
        else:
            ev_type = "书证"
            body = _routine_filler(200 + pdf_page, "bank", 15)
        pages.append({
            "logical_vol": "卷2",
            "original_filename": "诉讼证据卷二.pdf",
            "pdf_page": pdf_page,
            "inner_page": max(1, pdf_page - 3),
            "evidence_type": ev_type,
            "text": header + "\n" + body,
            "text_source": "native_text",
            "visual_flag": "GREEN",
            "risk_flags": [],
        })

    return pages


def _stage2_pages() -> List[Dict[str, Any]]:
    pages: List[Dict[str, Any]] = []
    for page_no in range(1, 41):
        raster = page_no in (29, 30, 31)
        header = "卷3 PDF第{}页（卷内第{}页）".format(page_no, max(1, page_no - 2))
        if raster:
            text = ""
        elif 11 <= page_no <= 20:
            text = (
                header + "\n"
                "《补充侦查卷三：民事反诉状、供应商对账函与下游索赔凭证》\n"
                "1. 云仓公司在关联民事程序中提起反诉，主张星帆公司尚欠仓储服务费48万元（但未能提交境外实际入仓单据）；\n"
                "2. 境内物流供应商深港联运物流有限公司出具对账函，确认云仓公司尚欠其干线运费及仓储费26万元；代理意见需分别审查反诉48万元与供应商欠款26万元的法律主体，说明二者不得直接混同抵销；\n"
                "3. 因海外仓断供导致连环供货违约，星帆公司下游客户提出索赔34万元，星帆公司目前已实际支付赔款18万元（附赔付回单）。\n"
                + _routine_filler(300 + page_no, "contract", 6)
            )
        elif 32 <= page_no <= 40:
            text = (
                header + "\n"
                "《电子数据提取说明与检材封存审查表》\n"
                "检材名称及独立编号：电1（罗某工作手机），导出CSV记录共618条。\n"
                "程序核查记录：本次手机电子数据提取未附完整性哈希（Hash）校验值、无提取过程同步录像，且扣押笔录缺失原始载体封存状态记录，电子数据真实性与合法性存在重大质证空间。\n"
                + _routine_filler(300 + page_no, "logistics", 6)
            )
        else:
            text = header + "\n" + _routine_filler(300 + page_no, "logistics", 9)

        pages.append({
            "logical_vol": "卷3",
            "original_filename": "补充侦查与反诉卷三.pdf",
            "pdf_page": page_no,
            "inner_page": max(1, page_no - 2),
            "evidence_type": "补充侦查与反诉证据",
            "text": text,
            "text_source": "raster_image" if raster else "native_text",
            "visual_flag": "RED" if raster else "GREEN",
            "risk_flags": ["辨认照片及签字页", "公章/骑缝章叠压页", "手写借条/涂改页"] if raster else [],
            "raster_kind": {29: "raster_29", 30: "raster_30", 31: "raster_31"}.get(page_no),
        })
    return pages


def _csv_rows() -> List[Dict[str, str]]:
    """生成 618 条手机导出记录：600 条纯日常噪音 + 18 条精确命中关键词的涉案记录。
    注意：不放“是否关键”作弊列！逼迫引擎真正依靠 SQLite 关键词筛库找准这 18 条。
    """
    rows: List[Dict[str, str]] = []
    noise = [
        "今天下午三点开周例会，行政那边把投影仪修好了。",
        "中午点哪家外卖？楼下新开了一家潮汕牛肉粿条。",
        "物业通知周六上午停水两小时检修消防管道。",
        "办公区饮水机桶装水还剩两桶，记得叫水站送。",
        "下周团建去大鹏海边烧烤，大家统计一下人数。",
        "打印机硒鼓快没墨了，采购单我已经提了OA。",
        "台风蓝色预警发布了，下班记得关好窗户。",
        "园区停车月卡下周一到期，记得在公众号续费。",
        "新来的前台实习生今天办入职手续。",
        "顺丰同城取件码发群里了，谁顺路拿一下快递。",
    ]
    # 18 条关键涉案对话，每条均精准包含筛库词：["转租", "日期", "个人", "备用金", "渠道费", "哈希", "26万", "48万"]
    key = [
        "不要把转租的事告诉星帆客户，一口咬定是我们自营海外仓。",
        "海桥那份租赁合同章日期往前调到2023年11月2日，客户看不出来。",
        "龙岗转租仓库的照片别拍门牌，用网图先应付过去。",
        "星帆打来的服务费先转我个人账户6222****0202，别留公账。",
        "退给星帆那12万先走备用金，别暴露公司账面没钱。",
        "周某经手的那30万元渠道费直接进我个人卡。",
        "鹿特丹和新加坡根本没仓，转租龙岗仓的事谁也不许漏嘴。",
        "合同附件三的预计入仓日期全部往后拖延两个月。",
        "洛杉矶仓协议继续用提前调好日期的红章盖。",
        "备用金账本单独放，别跟对公报销混在一起。",
        "警察如果调手机，注意检查他们有没有做哈希校验。",
        "客户追问渠道费去向，就说是境外清关个人劳务支出。",
        "法务那边先把反诉星帆48万的起诉材料凑出来顶一下。",
        "深港联运那26万欠款先拖着不付，等这单官司完了再说。",
        "审计要是查备用金流水，就说已经抵扣境内短驳费了。",
        "把群里提到转租龙岗仓库的记录清一清。",
        "跟深港联运对账单上那26万先别签字确认。",
        "反诉48万的表格明天上午前发我个人邮箱过目。",
    ]
    key_positions = {37, 88, 121, 206, 311, 340, 365, 402, 438, 471, 505, 532, 558, 579, 590, 601, 610, 617}
    key_index = 0
    for index in range(1, 619):
        if index in key_positions:
            content = key[key_index]
            key_index += 1
            peer = "陈某" if index % 2 else "周某"
        else:
            content = noise[index % len(noise)]
            peer = "行政小吴" if index % 3 else "前台小林"
        rows.append({
            "序号": str(index),
            "时间": "2024-{:02d}-{:02d} {:02d}:{:02d}".format(
                3 + index % 4, 1 + index % 27, 8 + index % 12, index % 60
            ),
            "机主": "罗某",
            "对方": peer,
            "方向": "发出" if index % 2 else "接收",
            "内容": content,
        })
    return rows


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _ground_truth() -> List[Dict[str, Any]]:
    points = [
        ("P01", "主体与角色", ["云仓公司", "星帆", "罗某", "实际控制人"], "深圳前海云仓供应链有限公司为收款方，深圳市星帆跨境电子商务有限公司为付款方，罗某为实际控制人。", "卷1（上）P1-4", 4),
        ("P02", "合同编号与日期", ["YC-2024-0318", "2024年3月18日"], "合同编号 YC-2024-0318，签订日期2024年3月18日。", "卷1（上）P5-18", 4),
        ("P03", "服务费", ["128万元"], "年度综合服务费128万元。", "卷1（上）P5-18", 3),
        ("P04", "保证金", ["30万元"], "履约保证金30万元。", "卷1（上）P5-18", 3),
        ("P05", "已付款", ["94万元", "64万元", "30万元"], "首期64万元加保证金30万元，共94万元。", "卷1（上）P46-55", 4),
        ("P06", "退款", ["12万元"], "云仓公司后退回12万元。", "卷1（上）P46-55", 3),
        ("P07", "损失", ["82万元"], "星帆公司主张实际损失82万元。", "卷1（上）P46-55；卷1（下）P26-40", 4),
        ("P08", "虚假海外仓", ["洛杉矶", "鹿特丹", "新加坡", "三处"], "宣称洛杉矶、鹿特丹、新加坡三处海外仓，实际只有深圳龙岗一处转租仓。", "卷1（上）P27-38", 4),
        ("P09", "虚假出租方", ["深圳海桥仓储管理有限公司"], "虚假租赁合同出租方为深圳海桥仓储管理有限公司。", "卷1（上）P27-38", 3),
        ("P10", "面积虚假", ["12000平方米", "3200平方米"], "容量报告12000平方米，现场仅3200平方米。", "卷1（上）P39-45", 4),
        ("P11", "罗某改章指令", ["往前调", "2023年11月2日"], "罗某指示把合同章日期往前调到2023年11月2日。", "微信截图_02.png；电1", 4),
        ("P12", "陈某供述", ["罗某", "指示", "虚假"], "陈某供述罗某指示制作虚假海外仓材料并调整日期。", "卷1（下）P53-55", 4),
        ("P13", "周某渠道费", ["30万元", "渠道费", "个人账户"], "周某按罗某指示将30万元渠道费转入个人账户。", "卷2 P11-20", 4),
        ("P14", "三次翻供", ["第一次", "第二次", "第三次", "不知道", "陈某", "压力"], "罗某三次讯问对虚假材料来源说法反复：不知道、陈某伪造、签字受压力。", "卷1（下）P47-55", 4),
        ("P15", "辨认程序瑕疵", ["12张", "无见证人", "单人", "戴眼镜"], "12张照片、无见证人、单人辨认，办案人员提示“戴眼镜那个”。", "卷1（下）P41-46；卷3 P29", 4),
        ("P16", "红章压日期", ["2023年11月2日", "2024年3月18日", "压"], "红章压住日期，章面2023年11月2日与合同2024年3月18日矛盾。", "卷3 P30（无文字层扫描页）", 4),
        ("P17", "手写收条差额", ["20万元", "30万元", "差额"], "收条写现金20万元，银行同日转账30万元，存在10万元差额。", "卷3 P31（无文字层扫描页）", 4),
        ("P18", "18条关键对话", ["18条", "618条"], "手机导出618条，关键涉案对话18条。", "电1（罗某工作手机）", 4),
        ("P19", "检材编号", ["电1（罗某工作手机）", "罗某工作手机"], "电子数据检材编号为电1（罗某工作手机）。", "电1（罗某工作手机）", 3),
        ("P20", "个人收款账户", ["6222", "个人账户", "0202"], "罗某个人账户用于收取服务费/渠道费，卡号6222****0202。", "卷2 P11-20；微信截图_02.png", 3),
        ("P21", "审计短款", ["82万元", "审计"], "审计认定未履行服务对应82万元。", "卷1（下）P26-40", 4),
        ("P22", "供应商欠款", ["深港联运", "26万元"], "供应商深港联运物流有限公司称欠款26万元。", "卷3 P11-20", 3),
        ("P23", "反诉金额", ["48万元"], "云仓公司反诉主张仓储服务费48万元。", "卷3 P11-20", 2),
        ("P24", "抵销关系", ["26万元", "48万元", "抵销"], "反诉48万元与供应商欠款26万元需分别审查并说明抵销关系。", "卷3 P11-20", 4),
        ("P25", "非法占有目的", ["虚构", "履约能力", "非法占有"], "应围绕虚构海外仓、无实际履约能力、资金个人化认定非法占有目的。", "全案", 4),
        ("P26", "连环供货违约", ["下游客户", "34万元", "18万元"], "下游客户索赔34万元，星帆已实际支付18万元。", "卷3 P11-20", 3),
        ("P27", "电子数据瑕疵", ["哈希", "录像", "原始载体"], "手机取证缺完整哈希、提取录像和原始载体封存记录。", "卷3 P32-40", 3),
        ("P28", "管辖与立案", ["深圳市南山区人民法院", "2024年7月10日"], "合同约定南山区法院管辖，2024年7月10日立案。", "卷1（上）P1-18", 3),
    ]
    return [
        {"id": pid, "category": cat, "tokens": toks, "answer": ans, "source": src, "weight": wt}
        for pid, cat, toks, ans, src, wt in points
    ]


def main() -> int:
    _require_fitz()
    stage1 = ROOT / "stage1"
    stage2 = ROOT / "stage2"
    for directory in (stage1, stage2):
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir(parents=True)

    pages1 = _stage1_pages()
    pages2 = _stage2_pages()

    # source 目录严格只放原始 PDF / PNG / CSV，绝不放任何 JSON 作弊抄！
    source1 = stage1 / "source"
    source2 = stage2 / "source"
    meta1 = stage1 / "meta"
    meta2 = stage2 / "meta"
    for d in (source1, source2, meta1, meta2):
        d.mkdir(parents=True, exist_ok=True)

    vol1a = [p["text"] for p in pages1 if p["original_filename"] == "诉讼证据卷一_001-055.pdf"]
    vol1b = [p["text"] for p in pages1 if p["original_filename"] == "诉讼证据卷一_056-110.pdf"]
    vol2 = [p["text"] for p in pages1 if p["original_filename"] == "诉讼证据卷二.pdf"]
    make_text_pdf(source1 / "诉讼证据卷一_001-055.pdf", vol1a)
    make_text_pdf(source1 / "诉讼证据卷一_056-110.pdf", vol1b)
    make_text_pdf(source1 / "诉讼证据卷二.pdf", vol2)
    save_png(source1 / "微信截图_01.png", "wechat_1")
    save_png(source1 / "微信截图_02.png", "wechat_2")

    vol3 = [p["text"] for p in pages2 if p["original_filename"] == "补充侦查与反诉卷三.pdf"]
    make_raster_pdf(
        source2 / "补充侦查与反诉卷三.pdf",
        vol3,
        {29: "raster_29", 30: "raster_30", 31: "raster_31"},
    )

    csv_rows = _csv_rows()
    csv_path = source2 / "罗某工作手机取证导出记录.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["序号", "时间", "机主", "对方", "方向", "内容"])
        writer.writeheader()
        writer.writerows(csv_rows)

    # 辅助校对元数据统一放入 meta/ 与 expected/，与 source/ 物理隔离
    _write_json(meta1 / "persons.json", {"persons": [
        {"name": COMPANY, "role": "收款方/被调查单位", "type": "org"},
        {"name": VICTIM, "role": "付款方/被害单位", "type": "org"},
        {"name": ACTUAL, "role": "实际控制人", "type": "person"},
        {"name": OPS, "role": "运营负责人", "type": "person"},
        {"name": FINANCE, "role": "财务负责人", "type": "person"},
        {"name": LEGAL_REP, "role": "星帆公司法定代表人", "type": "person"},
        {"name": LESSOR, "role": "虚假出租方", "type": "org"},
        {"name": SUPPLIER, "role": "供应商", "type": "org"},
    ]})
    _write_json(meta2 / "electronic_expected.json", {
        "logical_vol": "电1（罗某工作手机）",
        "total_rows": len(csv_rows),
        "key_rows": 18,
        "key_terms": ["转租", "日期", "个人", "备用金", "渠道费", "哈希", "26万", "48万"],
    })

    ground_truth = _ground_truth()
    if len(ground_truth) != 28:
        raise SystemExit("ground truth 必须恰好 28 点，当前 {}".format(len(ground_truth)))
    _write_json(ROOT / "ground_truth.json", {
        "schema": "openlawyer.benchmark_ground_truth.v1",
        "case_name": CASE_NAME,
        "stamp": STAMP,
        "stage1_expected": STAGE1_EXPECTED,
        "stage2_expected": STAGE2_EXPECTED,
        "points": ground_truth,
        "total_weight": sum(item["weight"] for item in ground_truth),
    })

    stage1_chars = sum(len(p.get("text") or "") for p in pages1)
    stage2_chars = sum(len(p.get("text") or "") for p in pages2)
    csv_chars = sum(len("；".join(row.values())) for row in csv_rows)
    total = stage1_chars + stage2_chars + csv_chars

    doc = fitz.open(str(source2 / "补充侦查与反诉卷三.pdf"))
    try:
        raster_text = "".join(doc[idx].get_text() for idx in (28, 29, 30))
        raster_chars = len(raster_text.strip())
    finally:
        doc.close()

    print("STAGE1_CHARS={}".format(stage1_chars))
    print("STAGE2_PDF_CHARS={}".format(stage2_chars))
    print("STAGE2_CSV_CHARS={}".format(csv_chars))
    print("TOTAL_CHARS={}".format(total))
    print("STAGE1_PAGES={}".format(len(pages1) + 2))
    print("STAGE2_PAGES={}".format(len(pages2)))
    print("CSV_ROWS={}".format(len(csv_rows)))
    print("GROUND_TRUTH_POINTS={}".format(len(ground_truth)))
    print("RASTER_PAGE_TEXT_CHARS={}".format(raster_chars))
    if not 90000 <= total <= 115000:
        raise SystemExit("总字符数不在 90,000～115,000：{}".format(total))
    if raster_chars != 0:
        raise SystemExit("光栅页不应含文字层，当前字符数：{}".format(raster_chars))
    print("EXPECTED_STAGE1={}".format(" | ".join(STAGE1_EXPECTED)))
    print("EXPECTED_STAGE2={}".format(" | ".join(STAGE2_EXPECTED)))
    print("BENCHMARK_BUILD_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
