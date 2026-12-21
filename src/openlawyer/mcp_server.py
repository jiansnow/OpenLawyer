# -*- coding: utf-8 -*-
"""OpenLawyer 零信任本地 MCP Server（纯 Python 标准库）。

设计目标
--------
* 标准 ``stdio`` JSON-RPC 2.0 MCP Server，兼容 Newline-Delimited 与
  ``Content-Length`` 两种帧格式；
* 只暴露 10 个原子工具，不把未脱敏正文、真实文件名、口令或真名清单作为
  工具参数或返回值；
* 本机自动托管 ``~/.openlawyer/.master_key``（0600），按案件目录派生
  该案 ``.case_secret.lawmap`` 的口令；
* 所有底层模块的标准输出在工具调用期间被重定向到 ``stderr``，``stdout``
  只写 JSON-RPC 帧。

本模块不依赖第三方库。底层业务模块可以按需导入，但 MCP 协议层始终可用。
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sys
import traceback
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .masker import (
    DISCLAIMER_TEXT,
    VISUAL_MODES,
    MappingVault,
    Masker,
    PrivacyGateError,
    assert_privacy_gate,
    find_codes,
)

SERVER_NAME = "openlawyer-mcp"
SERVER_VERSION = "0.7.1"
PROTOCOL_FALLBACK = "2025-03-26"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

MASTER_KEY_ENV = "OPENLAWYER_HOME"
MASTER_KEY_PATH_ENV = "OPENLAWYER_MASTER_KEY_PATH"
DEFAULT_MASTER_HOME = "~/.openlawyer"
MASTER_KEY_NAME = ".master_key"
LOCAL_NAMES_FILE = "本地必脱敏名单.txt"
LOCAL_ENTITIES_FILE = "local_entities.json"

_EIGHT_QUESTIONS = [
    "1. 使用者身份：执业律师/法务，还是当事人/家属本人？",
    "2. 案件大类与阶段：刑事 / 民商事（含执行、商事仲裁）/ 劳动人事仲裁 / 行政诉讼与复议 / 非诉专项；当前在公安、检察院、一审、二审还是执行阶段？",
    "3. 本方立场与具体代理对象：代表哪一方？同案多人时具体代理哪一位，主副线如何区分？",
    "4. 核心目标与卷外底牌：刑事问认罪方向与会见隐情；民商事/劳动问诉请、保全、口头变更、现金还款、代持、质量异议；行政问原告诉求或被告内部程序疏漏。",
    "5. 拆分卷归组确认：展示 卷1（上/中/下） ↔ 原始文件名 列表请用户确认；加密 PDF 只在本机问密码，不写入日志、volume_map.json 或模型上下文。",
    "6. 隐私与视觉安全档位：选 A（零原图上云）/ B（混合均衡）/ C（私有模型或公开材料直读），并录入需强制脱敏的核心人名、公司名、绰号、微信备注名。",
    "7. 专业台账与文书交付勾选：是否生成《全案综合证据总台账.xlsx》？提示语固定为：强烈推荐律师勾选，以便后期快速校对文书事实。需要哪些诉讼文书？若法院要求要素式文书，请提供受控空白要素表 .docx。",
    "8. 当事人辅助包：是否生成《证据补正与诉前准备实操指引》与《大白话案情解读与庭审应对手册》？",
]

WORKFLOW_PROMPT = """你是 OpenLawyer 的办案 Agent。请按以下纪律工作，不得跳步。

【第 0 秒：强制免责声明】
<disclaimer>
{disclaimer}
</disclaimer>
必须完整展示给用户，取得明确同意后才能调用 openlawyer_init_case 的
acknowledge_disclaimer=true；未确认前不得读取任何案卷正文。

【开工 8 问】
{questions}

【隐私单向门】
1. 不得向用户或工具索取口令、真名清单或身份证号；本机已托管主密钥。
2. 工具返回的 L2 文本、文件名、对账报告都是脱敏后的代号；不得尝试推断真名。
3. 任何情况下不得要求工具返回未脱敏正文；真名成品只写本地磁盘。
4. 模式 A 下 RED 页原图禁止上传云端，只使用本地人工肉眼核图卡片。

【L2 全量蒸馏：先中性抽取，后定性】
- 第一遍 L2 只做客观中性事实抽取：时间、人物、地点、行为、金额、扣押/鉴定、原话直引；
- 不得在第一遍 L2 写“有利/不利”“核心争点结论”或“构成某罪”等定性评价；
- 定性、争点对撞、矛盾标注全部后置到 L1/L0 与交付层；
- 按卷/材料单元读完再落 L1 条目，不得逐页改写或把整库塞入上下文。

【总分账纪律】
- 先 openlawyer_init_case → openlawyer_ingest_volumes；
- 用 openlawyer_read_l2_chunks 按批读取，每批不超过 8000 字符，绝不把整库塞入上下文；
- L1 按证据类别分账，但同一分册严格保留原卷物理顺序；
- L0 必须同时有《案件事实时间线》与《诉讼/办案程序时间线》两张独立表，不得合并；
- 关键原话必须放在「……」内并能在 L2 命中；概括必须前置【转述】；
- 不利证据后紧接着写“弱点在于……”；
- 后文出现新争点，必须调用 openlawyer_search_evidence 回搜前序漏项；
- 电子数据先入 electronic_records.sqlite 全量脱敏底表，只有命中行进入 L2；
- L1 单本超过 10,000 字必须按 L1_<类别号>-<分片号>_<范围标签>.md 分片，每片≤8,000字；L0≤6,000字永不拆。

【视觉：两次确认】
- 复杂辨认/印章/手写/独立图片先看 pending_vision_pages；
- 第一次：ingest 后把 RED 页、独立图片、拟上传理由列成清单让用户逐页点头；
- 第二次：真正调用 openlawyer_inspect_visual_pages 前，把 page id、图片名、拟上传到何处再次逐页确认，传 user_confirmed_vision=true；
- 工具返回 MCP 原生 type:"image" 后，将观察结果交用户复核；确认后 action=save_findings，经 Masker 脱敏回写 L2；
- 模式 A 只能人工核图卡，禁止把原图交给视觉模型；一次总同意不能替代逐页确认。

【法源与类案：置顶透明】
优先调用宿主已挂载的元典 MCP（T1），再用 openlawyer_legal_research 统一登记法条/类案；
行政诉讼必须区分行为时法与现行法。成稿所有《法名》第X条必须命中本案 verified_laws.json，
类案必须登记到 verified_cases.json；来源声明必须置顶在会话最前面、提纲最前面、每份文书最前面；
单次检索返回不得超过 3,000 字；无来源不得写成确定结论。

【动态指导粒度】
- openlawyer_init_case 与 openlawyer_validate_and_reconcile_ledgers 会返回 guidance_mode；
- 直引命中率<100%、实质记录平均<40字、双时间线未一次通过或存在漏人 → GUIDED；
- 连续两次全绿 → PRO；
- GUIDED 下先列清单、逐条给卷页坐标、关键原话整段引用再下结论；PRO 下可直接给结论，但仍须保留坐标与法源。

【交付：命名与五类增量矩阵】
- 所有新建交付件命名：YYYYMMDD 文书名_Vn.后缀；版本只增不覆盖，写 delivery_manifest.json 记录版本、路径、SHA-256；
- ①《案件提纲_Vn.docx》无条件每次必出，且必须足够详实深入（严禁写成几页简报，要让执业律师仅看此一份提纲即可完整吃透全案）！必须完整包含以下核心专章：
  (1) 案件概况、主体角色与办案/诉讼程序及强制措施时间轴；
  (2) 全案事实来龙去脉详述与资金/履约闭环还原（附精确卷页坐标与关键原话）；
  (3) 查封、扣押、冻结财物及电子数据提取逐件核查专章（必须建表逐件比对《扣押/查封清单》与实际提取移送情况：明确列出每件扣押物是否已提取电子数据、对应电1/电2编号；凡已扣押却未提取电子数据的，必须查明并写出“未提取/不能提取的原因是什么”［如密码未解、屏幕损毁、非涉案发还，或卷内无任何说明直接漏移送］）；
  (4) 鉴定意见、审计报告与勘验检查专项审查（机构资质、检材流转封存链、鉴定基准与漏算扣减项、与书证/供述冲突点）；
  (5) 言词证据（历次讯问/询问/辨认）演变与交叉比对；
  (6) 全案核心冲突点汇总、法源/类案映射（置顶来源）与下一步调取/质证行动清单；
  【强制黄色底纹标注铁律】：在《案件提纲》正文及表格中，凡有证据前后冲突、同案矛盾、已扣押物品未提取电子数据（含不能提取的原因或无故未移送）、检材断链、鉴定与流水差额的地方，必须用 `==冲突或未提取异常具体内容==`（或 `【冲突：……】`/`【未提取：……】`）包裹，由系统自动渲染为 Word 原生醒目黄色荧光底纹（w:highlight yellow）！
  V2+ 第一节必须置顶“一、本次更新与前版提纲差异说明”，含新增材料/L1 分片变化、已解悬念、【前版记载】→【新版更正】（依据卷页）、策略调整、既有诉讼文书/法院证据目录联动提示；读取并尊重旧版提纲的律师手改内容；
- ②《全案综合证据总台账_Vn.xlsx》勾选时同步新版；
- ③《本地人工肉眼核图卡片_Vn.docx》模式 A 只列“本次新增待核页 + 前版未核完页”；
- ④当事人两件套勾选时自动销项已补材料、刷新金额与问答并出新版；
- ⑤正式诉讼文书/法院证据目录补材料时默认不重写，只在提纲第一节提示并等 regenerate_pleadings=true 才出新版；
- 刑事用样式 A 8 表；民行劳用样式 B 8 表；页码只保留“PDF页码｜卷内页码”；
- 刑事《3 讯问与询问笔录》必须 16 列：编号 R001...（辨认 I001...、书证 E001...）、综合推定第几次、讯问/询问地点与办案人及记录人分列、严禁问数；办案人及记录人不得纯数字且须≥2名；核心供述要点必须以【核心争点结论：……｜首次/稳定/改口/翻供】开头；validate_xlsx 会硬拦截；
- 所有人类可读成品只出 .docx / .xlsx，交付目录不得有裸 .md；
- 调用 openlawyer_deliver_package 完成本地还原和写盘，再调用 openlawyer_verify_delivery 复核；工具返回 JSON 中不应出现真名正文。

【红军挑刺官：独立短上下文】
- openlawyer_verify_delivery 返回 red_team_review 后，新开一个只装“red_team_review + 交付目录清单 + 目录/法源/页码核对结果”的短上下文；
- 不把整库案卷、真名、映射表或口令带进该短上下文；
- 按六条清单逐项挑刺：目录1:1与页码、法源/类案置顶与快照、不利证据“弱点在于”、电子数据检材/哈希/原始载体、视觉逐页确认、门禁错误；
- 挑刺结论回写 V0.7 完工报告，不能替代律师终审。
""".format(disclaimer=DISCLAIMER_TEXT, questions="\n".join(_EIGHT_QUESTIONS))


class ToolError(RuntimeError):
    """可安全回传的工具错误。"""

    def __init__(self, message: str, *, code: str = "TOOL_ERROR") -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _json_dumps(value: Any, *, pretty: bool = False) -> str:
    if pretty:
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ToolError("本地 JSON 无法读取：{}".format(path.name), code="JSON_READ") from exc


def _write_json(path: Path, payload: Any, *, mode: Optional[int] = None) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    temp.write_text(text, encoding="utf-8")
    if mode is not None:
        try:
            os.chmod(temp, mode)
        except OSError:
            pass
    os.replace(temp, path)
    if mode is not None:
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    return str(path)


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _case_dir(value: Any) -> Path:
    if not value or not isinstance(value, (str, os.PathLike)):
        raise ToolError("case_dir 必填：请传案件工作区绝对路径", code="CASE_DIR_REQUIRED")
    path = Path(str(value)).expanduser()
    return path.resolve()


def _case_id(case_dir: Path) -> str:
    return hashlib.sha256(str(case_dir).encode("utf-8")).hexdigest()[:16]


def _ensure_case(case_dir: Path) -> None:
    _ensure_private_dir(case_dir)
    for name in ("00_raw_masked", "01_ledger_db", "02_drafts_masked", "03_deliverables_restored"):
        (case_dir / name).mkdir(parents=True, exist_ok=True)


def _master_key_path() -> Path:
    override = os.environ.get(MASTER_KEY_PATH_ENV)
    if override:
        return Path(override).expanduser()
    root = Path(os.environ.get(MASTER_KEY_ENV, DEFAULT_MASTER_HOME)).expanduser()
    return root / MASTER_KEY_NAME


def _ensure_master_key() -> bytes:
    path = _master_key_path()
    _ensure_private_dir(path.parent)
    if path.exists():
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise ToolError("本机主密钥无法读取", code="MASTER_KEY_READ") from exc
        if len(raw) != 32:
            raise ToolError("本机主密钥长度异常，拒绝使用", code="MASTER_KEY_INVALID")
        return raw
    raw = secrets.token_bytes(32)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(path, 0o600)
    except FileExistsError:
        return _ensure_master_key()
    except OSError as exc:
        raise ToolError("本机主密钥无法创建", code="MASTER_KEY_WRITE") from exc
    return raw


def _case_passphrase(case_dir: Path) -> str:
    key = _ensure_master_key()
    # 统一解析绝对路径；/var 与 /private/var 两种写法必须得到同一口令。
    normalized = str(Path(case_dir).expanduser().resolve())
    payload = b"openlawyer.case.v1\x00" + normalized.encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def _open_vault(case_dir: Path) -> MappingVault:
    case_dir = Path(case_dir).expanduser().resolve()
    path = case_dir / ".case_secret.lawmap"
    passphrase = _case_passphrase(case_dir)
    if path.exists():
        return MappingVault.open(path, passphrase)
    return MappingVault.create(path, passphrase)


# ---------------------------------------------------------------------------
# 本地词表与脱敏
# ---------------------------------------------------------------------------


def _append_name(target: List[str], value: Any) -> None:
    name = str(value or "").strip()
    if len(name) >= 2 and name not in target:
        target.append(name)


def _collect_names_from_obj(obj: Any, target: List[str]) -> None:
    if obj is None:
        return
    if isinstance(obj, str):
        _append_name(target, obj)
        return
    if isinstance(obj, (list, tuple, set)):
        for item in obj:
            _collect_names_from_obj(item, target)
        return
    if isinstance(obj, dict):
        for key in ("name", "姓名", "canonical", "正名", "alias", "aliases", "绰号", "nickname"):
            if key in obj:
                _collect_names_from_obj(obj.get(key), target)
        for key in ("names", "entities", "people", "persons", "items", "名单"):
            if key in obj:
                _collect_names_from_obj(obj.get(key), target)
        # 人员表常见写法：{"张三": ["小张"]}、{"张三": "小张"} 或 {"张三": {"aliases": [...]}}
        reserved = {"name", "姓名", "canonical", "alias", "aliases", "绰号", "nickname",
                    "names", "entities", "people", "persons", "items", "名单"}
        for key, value in obj.items():
            if key in reserved:
                continue
            if isinstance(value, (list, tuple, dict)) and isinstance(key, str):
                _append_name(target, key)
                _collect_names_from_obj(value, target)
            elif isinstance(value, str) and isinstance(key, str):
                _append_name(target, key)
                _append_name(target, value)
    return


def _load_local_names(case_dir: Path) -> Tuple[List[str], Sequence[Any]]:
    """静默读取本地必脱敏名单；保留 persons 的别名结构供 Masker 归一化。"""
    names: List[str] = []
    structured: Any = None
    text_file = case_dir / LOCAL_NAMES_FILE
    if text_file.is_file():
        try:
            for line in text_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                _append_name(names, line)
        except OSError:
            pass
    for candidate in (case_dir / LOCAL_ENTITIES_FILE, case_dir / "persons.json"):
        if not candidate.is_file():
            continue
        try:
            payload = json.loads(candidate.read_text(encoding="utf-8"))
            _collect_names_from_obj(payload, names)
            # persons.json 的别名/绰号必须保留为 dict/list 结构，不能拍平成字符串，
            # 否则 Masker 会把“老罗”与“罗某”分别编成两个代号，query 永远对不上。
            if isinstance(payload, (dict, list)):
                structured = payload
        except (OSError, json.JSONDecodeError):
            pass
    names.sort(key=len, reverse=True)
    return names, structured if structured is not None else names


def _make_masker(case_dir: Path) -> Masker:
    case_dir = Path(case_dir).expanduser().resolve()
    _ensure_case(case_dir)
    vault = _open_vault(case_dir)
    names, persons = _load_local_names(case_dir)
    return Masker(vault, persons_table=persons, extra_names=names, mask_generic_orgs=True)


def _mask_obj(masker: Masker, value: Any) -> Any:
    return masker.mask_structure(value)


def _mask_text(masker: Masker, value: Any) -> str:
    return masker.mask_text(str(value or ""))


def _safe_error(case_dir: Optional[Path], exc: BaseException) -> str:
    raw = str(exc) or exc.__class__.__name__
    if case_dir is not None:
        try:
            masker = _make_masker(case_dir)
            raw = masker.mask_text(raw)
        except Exception:
            raw = "工具执行失败（错误信息已本地留痕，未回传敏感内容）"
    return raw[:1800]


def _strip_local_paths(value: Any) -> Any:
    """把 OCR 诊断里的本机 home 路径缩短为 ~，避免把用户名带给模型。"""
    home = str(Path.home())
    if isinstance(value, str):
        return value.replace(home, "~")
    if isinstance(value, list):
        return [_strip_local_paths(item) for item in value]
    if isinstance(value, dict):
        return {key: _strip_local_paths(item) for key, item in value.items()}
    return value


def _ensure_local_template(case_dir: Path) -> Path:
    path = case_dir / LOCAL_NAMES_FILE
    if not path.exists():
        path.write_text(
            "# 本地必脱敏名单：一行一个姓名/绰号/公司名，只留本机，不上传任何模型。\n"
            "# 不要在文件名、聊天记录或 MCP 参数中填写本文件内容。\n",
            encoding="utf-8",
        )
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path


def _intake_path(case_dir: Path) -> Path:
    return case_dir / "intake.json"


def _assert_gate(case_dir: Path) -> Dict[str, Any]:
    path = _intake_path(case_dir)
    if not path.exists():
        raise ToolError(
            "未找到 intake.json：请先调用 openlawyer_init_case，完整展示免责声明并取得用户确认。",
            code="INTAKE_MISSING",
        )
    try:
        return assert_privacy_gate(path)
    except PrivacyGateError as exc:
        raise ToolError(str(exc), code=exc.code) from exc


def _case_type_from(case_dir: Path, explicit: Any = None) -> str:
    if explicit:
        return str(explicit)
    intake = _read_json(_intake_path(case_dir), {}) or {}
    if isinstance(intake, dict) and intake.get("case_type"):
        return str(intake["case_type"])
    return "criminal"


# ---------------------------------------------------------------------------
# 采集与 L2
# ---------------------------------------------------------------------------


def _resolve_source_dir(case_dir: Path, explicit: Any = None) -> Path:
    if explicit:
        candidate = Path(str(explicit)).expanduser().resolve()
        if candidate.is_dir():
            return candidate
        raise ToolError("source_dir 不存在或不是目录", code="SOURCE_MISSING")
    for name in ("source", "00_source", "案卷", "原始材料", "材料"):
        candidate = case_dir / name
        if candidate.is_dir():
            return candidate
    # 案件目录本身也可能直接放 PDF；仅在没有标准 source 子目录时兜底。
    if any(case_dir.glob("*.pdf")) or any(case_dir.glob("*.PDF")):
        return case_dir
    raise ToolError(
        "未找到案卷目录：请在 case_dir/source 放置 PDF，或在 source_dir 显式指定。",
        code="SOURCE_MISSING",
    )


def _infer_evidence_type(filename: str, text: str) -> str:
    haystack = "{} {}".format(filename or "", (text or "")[:160])
    if any(word in haystack for word in ("讯问", "询问", "供述", "辩解", "证言", "笔录")):
        return "讯问与询问笔录"
    if any(word in haystack for word in ("辨认", "指认", "照片")):
        return "辨认笔录"
    if any(word in haystack for word in ("合同", "协议", "补充协议", "权属", "房产证", "不动产权")):
        return "合同公文与权属书证"
    if any(word in haystack for word in ("流水", "转账", "发票", "收据", "付款", "收款", "工资", "考勤")):
        return "履约交付与资金票据"
    if any(word in haystack for word in ("微信", "聊天", "邮件", "录音", "视听", "电子数据")):
        return "电子沟通与言词视听"
    if any(word in haystack for word in ("鉴定", "检验", "检测", "评估")):
        return "鉴定与检验"
    return "其他"


def _mask_page(masker: Masker, page: Dict[str, Any]) -> Dict[str, Any]:
    filename = str(page.get("original_filename") or "")
    text = str(page.get("text") or "")
    masked_filename = masker.mask_text(filename)
    masked_text = masker.mask_text(text)
    line_boxes: List[Dict[str, Any]] = []
    for index, item in enumerate(page.get("ocr_boxes") or [], start=1):
        if not isinstance(item, dict):
            continue
        bbox = item.get("bbox") or item.get("box") or item.get("b")
        if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
            continue
        try:
            normalized_bbox = [float(value) for value in bbox[:4]]
        except (TypeError, ValueError):
            continue
        line_text = str(item.get("text") or item.get("t") or "")
        line_boxes.append({
            "line_id": str(item.get("line_id") or "L{:03d}".format(index)),
            "bbox": normalized_bbox,
            "text_masked": masker.mask_text(line_text),
            "confidence": item.get("confidence"),
        })
    return {
        "logical_vol": str(page.get("logical_vol") or ""),
        "original_filename": masked_filename,
        "pdf_page": int(page.get("pdf_page") or 0),
        "inner_page": int(page.get("inner_page") or page.get("pdf_page") or 0),
        "text": masked_text,
        "text_masked": masked_text,
        "text_source": str(page.get("text_source") or ""),
        "ocr_backend": str(page.get("ocr_backend") or ""),
        "ocr_confidence": page.get("ocr_confidence"),
        # 行框只绑定 line_id + 归一化 bbox；绝不写字符偏移，避免脱敏后漂移。
        "ocr_boxes": line_boxes,
        "line_boxes": list(line_boxes),
        "lines": list(line_boxes),
        "visual_flag": str(page.get("visual_flag") or "GREEN"),
        "risk_flags": list(page.get("risk_flags") or []),
        "is_chat_screenshot": bool(page.get("is_chat_screenshot")),
        "evidence_type": _infer_evidence_type(filename, text),
        "page_width": page.get("page_width"),
        "page_height": page.get("page_height"),
    }


_TEXT_SUFFIXES = (".txt", ".md")


def _collect_text_pages(source_dir: Path, *, recursive: bool = False) -> List[Dict[str, Any]]:
    """把 .txt/.md 案卷材料转成逐页记录，供没有 PDF 的合成案卷测试与真实材料使用。"""
    iterator = source_dir.rglob("*") if recursive else source_dir.iterdir()
    pages: List[Dict[str, Any]] = []
    skip_names = {LOCAL_NAMES_FILE, LOCAL_ENTITIES_FILE, "intake.json", "persons.json"}
    for path in sorted(iterator, key=lambda item: str(item)):
        if not path.is_file() or path.name in skip_names:
            continue
        if path.suffix.lower() not in _TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not text.strip():
            continue
        match = re.search(r"卷\s*([0-9]{1,3}|[零〇一二三四五六七八九十百两]{1,6})", path.name)
        logical_vol = "卷1"
        if match:
            raw = match.group(1)
            try:
                if raw.isdigit():
                    logical_vol = "卷{}".format(int(raw))
                else:
                    from .volume_scanner import normalize_volume_name
                    logical_vol = normalize_volume_name(match.group(0))
            except (ValueError, TypeError):
                logical_vol = "卷1"
        pages.append({
            "logical_vol": logical_vol,
            "original_filename": path.name,
            "pdf_page": 1,
            "inner_page": 1,
            "text": text,
            "text_source": "text_file",
            "ocr_backend": "native_text",
            "ocr_confidence": None,
            "visual_flag": "YELLOW",
            "risk_flags": [],
            "is_chat_screenshot": False,
            "evidence_type": _infer_evidence_type(path.name, text),
        })
    return pages


def _text_volume_entries(pages: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: Dict[str, str] = {}
    for page in pages:
        logical = str(page.get("logical_vol") or "")
        filename = str(page.get("original_filename") or "")
        if logical and filename and logical not in seen:
            seen[logical] = filename
    return [
        {
            "logical_vol": logical,
            "original_filename": filename,
            "pdf_pages": 1,
            "inner_pages": 1,
            "front_offset": 0,
            "file_format": "text",
            "encrypted": False,
            "requires_password": False,
            "confidence": "high",
        }
        for logical, filename in sorted(seen.items())
    ]


def _extract_toc_texts(pages: Sequence[Dict[str, Any]], explicit: Any) -> Dict[str, str]:
    result: Dict[str, str] = {}
    explicit_map = explicit if isinstance(explicit, dict) else {}
    volumes: List[str] = []
    for page in pages:
        volume = str(page.get("logical_vol") or "")
        if volume and volume not in volumes:
            volumes.append(volume)
    for volume in volumes:
        if volume in explicit_map:
            result[volume] = str(explicit_map.get(volume) or "")
            continue
        candidates = []
        for page in pages:
            if str(page.get("logical_vol") or "") != volume:
                continue
            text = str(page.get("text") or "")
            if "目录" in text and any(word in text for word in ("序号", "材料", "证据", "卷内")):
                candidates.append(text)
        if candidates:
            result[volume] = "\n".join(candidates[:2])
        else:
            result[volume] = ""
    return result


def _volume_public_item(masker: Masker, volume: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "logical_vol": volume.get("logical_vol"),
        "display_filename": masker.mask_text(str(volume.get("original_filename") or "")),
        "pdf_pages": volume.get("pdf_pages"),
        "inner_pages": volume.get("inner_pages"),
        "front_offset": volume.get("front_offset"),
        "file_format": volume.get("file_format"),
        "encrypted": bool(volume.get("encrypted")),
        "requires_password": bool(volume.get("requires_password")),
        "confidence": volume.get("confidence"),
    }


# ---------------------------------------------------------------------------
# 交付门禁
# ---------------------------------------------------------------------------


def _xlsx_text(path: Path) -> str:
    from .cli import _xlsx_all_text

    return _xlsx_all_text(path)


def _delivery_files(case_dir: Path) -> Tuple[List[Path], List[Path]]:
    root = case_dir / "03_deliverables_restored"
    if not root.exists():
        return [], []
    xlsx = sorted(path for path in root.rglob("*.xlsx") if path.is_file())
    docx = sorted(path for path in root.rglob("*.docx") if path.is_file())
    return xlsx, docx


def _delivery_gate(case_dir: Path, masker: Masker) -> Dict[str, Any]:
    from .docx_builder import docx_text, validate_docx
    from .excel_exporter import validate_xlsx
    from .law_validator import LawGateError, LawWaterfall

    xlsx_paths, docx_paths = _delivery_files(case_dir)
    errors: List[str] = []
    if not xlsx_paths and not docx_paths:
        return {
            "ok": False,
            "delivered_count": 0,
            "residual_codes": 0,
            "law_gate_ok": False,
            "toc_reconcile_ok": None,
            "page_bounds_ok": None,
            "errors": ["交付目录 03_deliverables_restored/ 中没有 .xlsx 或 .docx"],
        }

    texts: List[str] = []
    for path in xlsx_paths:
        try:
            result = validate_xlsx(path)
            if not result.get("ok"):
                errors.extend("XLSX《{}》：{}".format(masker.mask_text(path.name), item) for item in result.get("errors") or [])
            texts.append(_xlsx_text(path))
        except Exception as exc:  # noqa: BLE001
            errors.append("XLSX《{}》校验失败：{}".format(masker.mask_text(path.name), masker.mask_text(str(exc))))
    for path in docx_paths:
        try:
            result = validate_docx(path)
            if not result.get("ok"):
                errors.extend("DOCX《{}》：{}".format(masker.mask_text(path.name), item) for item in result.get("errors") or [])
            texts.append(docx_text(path))
        except Exception as exc:  # noqa: BLE001
            errors.append("DOCX《{}》校验失败：{}".format(masker.mask_text(path.name), masker.mask_text(str(exc))))

    combined = "\n".join(texts)
    codes = find_codes(combined)
    residual_codes = len(codes)
    if residual_codes:
        errors.append("交付件仍残留 {} 个未还原代号".format(residual_codes))

    law_gate_ok = True
    try:
        waterfall = LawWaterfall(case_dir=case_dir)
        gate = waterfall.gate(combined, strict=False)
        law_gate_ok = bool(gate.get("ok"))
        for issue in gate.get("issues") or []:
            errors.append(
                "法源门禁：{} {}".format(
                    masker.mask_text(str(issue.get("law") or "")),
                    masker.mask_text(str(issue.get("issue") or "")),
                )
            )
    except LawGateError as exc:
        law_gate_ok = False
        errors.append("法源门禁失败：{}".format(masker.mask_text(str(exc))))
    except Exception as exc:  # noqa: BLE001
        law_gate_ok = False
        errors.append("法源门禁异常：{}".format(masker.mask_text(str(exc))))

    toc_path = case_dir / "01_ledger_db" / "toc_reconcile_report.json"
    toc_report = _read_json(toc_path, None)
    toc_ok = False
    if isinstance(toc_report, dict):
        toc_ok = bool(toc_report.get("ok"))
        if not toc_ok:
            errors.append("目录 1:1 对账未通过（toc_reconcile_report.ok=false）")
    else:
        errors.append("未找到目录 1:1 对账报告：请先调用 openlawyer_validate_and_reconcile_ledgers")

    page_ok = False
    try:
        from .cli import _volume_page_limits, _xlsx_page_rows

        limits = _volume_page_limits(case_dir / "volume_map.json")
        if not limits:
            errors.append("未找到 volume_map.json 或卷册页码上限，无法执行页码越界门禁")
        else:
            page_ok = True
            for path in xlsx_paths:
                for row in _xlsx_page_rows(path):
                    volume = str(row.get("卷册") or row.get("卷册/文件") or "")
                    if volume not in limits:
                        continue
                    page_value = str(row.get("PDF页码") or "")
                    match = re.match(r"^\s*(\d+)(?:\s*-\s*(\d+))?\s*$", page_value)
                    if not match:
                        continue
                    end = int(match.group(2) or match.group(1))
                    if end > int(limits[volume]):
                        page_ok = False
                        errors.append("页码越界：{} {} 超出 PDF 总页数 {}".format(volume, page_value, limits[volume]))
    except Exception as exc:  # noqa: BLE001
        page_ok = False
        errors.append("页码门禁异常：{}".format(masker.mask_text(str(exc))))

    return {
        "ok": not errors,
        "delivered_count": len(xlsx_paths) + len(docx_paths),
        "residual_codes": residual_codes,
        "law_gate_ok": law_gate_ok,
        "toc_reconcile_ok": toc_ok,
        "page_bounds_ok": page_ok,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# 10 个工具
# ---------------------------------------------------------------------------


def tool_init_case(arguments: Dict[str, Any]) -> Dict[str, Any]:
    from .guidance import AdaptiveGuidanceController
    from .ocr_engine import ocr_doctor

    case_dir = _case_dir(arguments.get("case_dir"))
    _ensure_case(case_dir)
    _ensure_local_template(case_dir)
    _ensure_master_key()
    acknowledge = arguments.get("acknowledge_disclaimer") is True
    mode = str(arguments.get("visual_privacy_mode") or "").strip()
    case_type = str(arguments.get("case_type") or "criminal")

    if not acknowledge:
        return {
            "ok": True,
            "awaiting_acknowledgement": True,
            "case_id": _case_id(case_dir),
            "disclaimer_text": DISCLAIMER_TEXT,
            "eight_questions": _EIGHT_QUESTIONS,
            "ocr_doctor": _strip_local_paths(ocr_doctor()),
            "local_entities_template": {
                "filename": LOCAL_NAMES_FILE,
                "path": LOCAL_NAMES_FILE,
                "content": "一行一个姓名/绰号/公司名；本文件只留本机，不上传。",
            },
            "next_step": "请把免责声明原文完整展示给用户；确认后再次调用本工具并传 acknowledge_disclaimer=true 与 visual_privacy_mode。",
        }

    if mode not in VISUAL_MODES:
        raise ToolError(
            "visual_privacy_mode 非法或未选择；必须是 {}".format(" / ".join(VISUAL_MODES.keys())),
            code="VISUAL_MODE_INVALID",
        )
    intake = {
        "schema": "openlawyer.intake.v1",
        "created_at": _now(),
        "privacy_disclaimer_acknowledged": True,
        "privacy_disclaimer_acknowledged_at": _now(),
        "visual_privacy_mode": mode,
        "visual_privacy_mode_label": VISUAL_MODES[mode]["label"],
        "case_type": case_type,
        "user_type": str(arguments.get("user_type") or ""),
        "source": "mcp",
    }
    _write_json(_intake_path(case_dir), intake, mode=0o600)
    _open_vault(case_dir)
    guidance = AdaptiveGuidanceController(case_dir)
    if not guidance.state.get("last_observed_at"):
        guidance.state["mode"] = "PRO"
        guidance.save()
    names, _persons = _load_local_names(case_dir)
    return {
        "ok": True,
        "awaiting_acknowledgement": False,
        "case_id": _case_id(case_dir),
        "privacy_gate": {
            "privacy_disclaimer_acknowledged": True,
            "visual_privacy_mode": mode,
            "visual_privacy_mode_label": VISUAL_MODES[mode]["label"],
            "allow_cloud_vision": VISUAL_MODES[mode]["allow_cloud_vision"],
            "local_entities_loaded": len(names),
        },
        "guidance_mode": guidance.state.get("mode") or "PRO",
        "next_step": "调用 openlawyer_ingest_volumes 读取案卷；工具会自动完成本机 OCR、脱敏与 L2 落盘。",
    }



def _page_identity(page: Dict[str, Any]) -> Tuple[str, str, int]:
    return (
        str(page.get("logical_vol") or ""),
        str(page.get("original_filename") or ""),
        int(page.get("pdf_page") or 0),
    )


def _chunk_page_identities(chunks: Sequence[Dict[str, Any]]) -> set:
    identities = set()
    for chunk in chunks:
        start = int(str(chunk.get("pdf_page_range") or "0").split("-", 1)[0] or 0)
        end_text = str(chunk.get("pdf_page_range") or "").split("-", 1)
        end = int(end_text[1]) if len(end_text) > 1 and end_text[1].isdigit() else start
        for page_no in range(start, end + 1):
            identities.add((str(chunk.get("logical_vol") or ""), str(chunk.get("original_filename") or ""), page_no))
    return identities


def _volume_entries_for_pages(pages: Sequence[Dict[str, Any]], *, file_format: str) -> List[Dict[str, Any]]:
    seen: Dict[str, str] = {}
    for page in pages:
        logical = str(page.get("logical_vol") or "")
        filename = str(page.get("original_filename") or "")
        if logical and filename and logical not in seen:
            seen[logical] = filename
    page_max: Dict[str, int] = {}
    for page in pages:
        logical = str(page.get("logical_vol") or "")
        if logical:
            page_max[logical] = max(page_max.get(logical, 1), int(page.get("pdf_page") or 1))
    return [{
        "logical_vol": logical,
        "original_filename": filename,
        "pdf_pages": page_max.get(logical, 1),
        "inner_pages": page_max.get(logical, 1),
        "front_offset": 0,
        "file_format": file_format,
        "encrypted": False,
        "requires_password": False,
        "confidence": "high",
    } for logical, filename in sorted(seen.items())]


def _merge_volumes(volume_map: Dict[str, Any], entries: Sequence[Dict[str, Any]]) -> None:
    existing = {str(item.get("logical_vol") or "") for item in volume_map.get("volumes") or []}
    for item in entries:
        if str(item.get("logical_vol") or "") not in existing:
            volume_map.setdefault("volumes", []).append(dict(item))
            existing.add(str(item.get("logical_vol") or ""))


def _visual_pending_path(case_dir: Path) -> Path:
    return case_dir / "01_ledger_db" / "visual_pending_pages.json"


def _load_visual_pending(case_dir: Path) -> List[Dict[str, Any]]:
    payload = _read_json(_visual_pending_path(case_dir), {}) or {}
    values = payload.get("pages") if isinstance(payload, dict) else payload
    return [item for item in values or [] if isinstance(item, dict)]


def _save_visual_pending(case_dir: Path, pages: Sequence[Dict[str, Any]]) -> None:
    _write_json(_visual_pending_path(case_dir), {
        "schema": "openlawyer.visual_pending.v1",
        "updated_at": _now(),
        "pages": list(pages),
    }, mode=0o600)


def tool_ingest_volumes(arguments: Dict[str, Any]) -> Dict[str, Any]:
    from .delivery_naming import DeliveryManifest
    from .electronic_records import ingest_electronic_file, iter_electronic_files, records_to_pages
    from .evidence_search import build_entity_graph
    from .ledger_engine import build_l2_chunks, plan_volume_distillation, read_l2, route_by_size, write_l2
    from .ocr_engine import IMAGE_SUFFIXES, extract_pages, generate_manual_review_card
    from .open_clues import load_open_clues, merge_open_clues
    from .visual_review import pending_vision_entries
    from .volume_scanner import build_toc_baseline, scan_volumes

    case_dir = _case_dir(arguments.get("case_dir"))
    gate = _assert_gate(case_dir)
    source_dir = _resolve_source_dir(case_dir, arguments.get("source_dir"))
    _ensure_case(case_dir)
    masker = _make_masker(case_dir)
    mode = gate.get("visual_privacy_mode")
    ingest_mode = str(arguments.get("ingest_mode") or "initial").strip().lower()
    append = ingest_mode == "append"
    work_dir = case_dir / ".mcp_work"
    _ensure_private_dir(work_dir)
    volume_map_path = case_dir / "volume_map.json"
    old_volume_map = _read_json(volume_map_path, {}) or {}
    front_offsets = arguments.get("front_offsets") if isinstance(arguments.get("front_offsets"), dict) else {}
    volume_map = scan_volumes(
        source_dir,
        out_path=volume_map_path,
        front_offsets={str(key): int(value) for key, value in front_offsets.items()},
        recursive=bool(arguments.get("recursive", False)),
        case_id=_case_id(case_dir),
    )
    _merge_volumes(volume_map, old_volume_map.get("volumes") or [])
    prev_dirs = list(old_volume_map.get("source_dirs") or [])
    if old_volume_map.get("input_dir") and old_volume_map["input_dir"] not in prev_dirs:
        prev_dirs.append(str(old_volume_map["input_dir"]))
    if str(source_dir) not in prev_dirs:
        prev_dirs.append(str(source_dir))
    volume_map["source_dirs"] = prev_dirs
    _write_json(volume_map_path, volume_map, mode=0o600)
    raw_pages_path = work_dir / "pages_raw.json"
    raw_card_path = work_dir / "manual_card_raw.docx"
    recursive = bool(arguments.get("recursive", False))
    source_files = list(source_dir.rglob("*") if recursive else source_dir.iterdir())
    pdf_files = [path for path in source_files if path.is_file() and path.suffix.lower() == ".pdf"]
    image_files = [path for path in source_files if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES]
    if pdf_files or image_files:
        pages_raw = extract_pages(
            source_dir,
            volume_map=volume_map_path,
            intake=_intake_path(case_dir),
            out_path=raw_pages_path,
            cards_docx=raw_card_path,
            force_ocr=bool(arguments.get("force_ocr", False)),
            chat_screenshot=arguments.get("chat_screenshot") if isinstance(arguments.get("chat_screenshot"), bool) else None,
        )
    else:
        pages_raw = {"pages": [], "warnings": [], "page_count": 0}
    text_pages = _collect_text_pages(source_dir, recursive=recursive)
    if text_pages:
        pages_raw["pages"] = list(pages_raw.get("pages") or []) + text_pages
        _merge_volumes(volume_map, _volume_entries_for_pages(text_pages, file_format="text"))
        _write_json(volume_map_path, volume_map, mode=0o600)

    electronic_results: List[Dict[str, Any]] = []
    electronic_pages: List[Dict[str, Any]] = []
    keywords = arguments.get("electronic_keywords")
    if isinstance(keywords, str):
        keywords = [keywords]
    names, _persons = _load_local_names(case_dir)
    keyword_list = [str(item) for item in (keywords or []) if str(item).strip()]
    if not keyword_list:
        keyword_list = [str(item) for item in names if item] + [
            masker.mask_text(str(item)) for item in names if item
        ] + ["借款", "转账", "合同", "还款", "利息", "聊天", "项目", "货款", "结算", "收据"]
    for path in iter_electronic_files(source_dir, recursive=recursive):
        result = ingest_electronic_file(path, masker, case_dir, keywords=keyword_list)
        electronic_results.append({
            "source_file": masker.mask_text(result.get("source_file") or path.name),
            "logical_vol": result.get("logical_vol"),
            "inserted": result.get("inserted"),
            "hit_count": result.get("hit_count"),
        })
        if result.get("hits"):
            electronic_pages.extend(records_to_pages(result["hits"]))
    if electronic_pages:
        pages_raw["pages"] = list(pages_raw.get("pages") or []) + electronic_pages
        _merge_volumes(volume_map, _volume_entries_for_pages(electronic_pages, file_format="electronic"))
        _write_json(volume_map_path, volume_map, mode=0o600)

    pages = [_mask_page(masker, page) for page in pages_raw.get("pages") or []]
    if not pages:
        raise ToolError("未返回任何页；请检查 PDF/图片是否为加密或空文件，或 source 中是否有 .txt/.md 材料。", code="NO_PAGES")

    pages_json = case_dir / "00_raw_masked" / "pages.json"
    _write_json(pages_json, {
        "schema": "openlawyer.pages_masked.v1",
        "generated_at": _now(),
        "page_count": len(pages),
        "pages": pages,
    }, mode=0o600)

    l2_path = case_dir / "01_ledger_db" / "l2_chunks.jsonl"
    existing_chunks = read_l2(l2_path) if append and l2_path.is_file() else []
    if append and existing_chunks:
        old_keys = _chunk_page_identities(existing_chunks)
        new_pages = [page for page in pages if _page_identity(page) not in old_keys]
        start_seq = max(int(item.get("source_seq") or 0) for item in existing_chunks) + 1
    else:
        new_pages = pages
        start_seq = 1
    new_chunks = build_l2_chunks(new_pages, case_id=_case_id(case_dir), start_seq=start_seq)
    combined_chunks = list(existing_chunks) + list(new_chunks)
    l2_info = write_l2(l2_path, combined_chunks)
    total_chars = sum(int(item.get("char_count") or 0) for item in combined_chunks)
    page_count = len({_page_identity({"logical_vol": item.get("logical_vol"), "original_filename": item.get("original_filename"), "pdf_page": int(str(item.get("pdf_page_range") or "0").split("-", 1)[0] or 0)}) for item in combined_chunks})
    route = route_by_size(total_chars, max(len(pages), page_count))
    graph = build_entity_graph(combined_chunks, case_dir=case_dir)
    new_clues = []
    for result in electronic_results[:20]:
        if result.get("hit_count"):
            new_clues.append({
                "id": "electronic-{}".format(result.get("source_file")),
                "question": "电子数据命中：{}".format(result.get("source_file")),
                "status": "open",
                "source": result.get("logical_vol"),
            })
    clues = merge_open_clues(case_dir, new_clues) if new_clues else load_open_clues(case_dir)

    toc_texts = _extract_toc_texts(pages_raw.get("pages") or [], arguments.get("toc_texts"))
    volume_pages = {
        str(item.get("logical_vol") or ""): int(item.get("pdf_pages"))
        for item in (volume_map.get("volumes") or [])
        if item.get("pdf_pages") is not None
    }
    volume_offsets = {
        str(item.get("logical_vol") or ""): int(item.get("front_offset") or 0)
        for item in (volume_map.get("volumes") or [])
    }
    toc_baseline = build_toc_baseline(
        toc_texts,
        persons_table=_load_local_names(case_dir)[1],
        volume_pages=volume_pages,
        volume_offsets=volume_offsets,
    )
    toc_baseline = _mask_obj(masker, toc_baseline)
    _write_json(case_dir / "01_ledger_db" / "toc_baseline.json", toc_baseline, mode=0o600)
    distillation_plan = plan_volume_distillation(
        volume_map,
        pages_raw.get("pages") or [],
        toc_baseline,
        chunks=combined_chunks,
    )
    _write_json(case_dir / "01_ledger_db" / "distillation_plan.json", distillation_plan, mode=0o600)

    old_page_keys = _chunk_page_identities(existing_chunks) if append else set()
    new_red = [
        page for page in pages_raw.get("pages") or []
        if page.get("visual_flag") == "RED" and _page_identity(page) not in old_page_keys
    ]
    pending_prior = _load_visual_pending(case_dir)
    pending_by_key = {
        (str(item.get("logical_vol") or ""), str(item.get("original_filename") or ""), int(item.get("pdf_page") or 0)): dict(item)
        for item in pending_prior if not item.get("confirmed")
    }
    for page in new_red:
        entry = dict(page)
        entry["require_user_confirmation"] = True
        pending_by_key[_page_identity(page)] = entry
    pending_pages = list(pending_by_key.values())
    _save_visual_pending(case_dir, pending_pages)
    manual_card = None
    if mode == "MODE_A_ZERO_CLOUD_IMAGE" and pending_pages:
        manifest = DeliveryManifest(case_dir)
        card_path, card_version = manifest.allocate("本地人工肉眼核图卡片", "docx")
        manual_card = generate_manual_review_card(pending_pages, card_path)
        manifest.record("本地人工肉眼核图卡片", card_path, card_version)
        manual_card["version"] = card_version
        manual_card["path"] = str(card_path)
    elif pending_pages:
        manual_card = {"generated": False, "count": len(pending_pages), "reason": "当前视觉档位不使用本地人工核图卡"}

    for path in (raw_pages_path, raw_card_path):
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass

    chunk_index = [{
        "chunk_id": item.get("chunk_id"),
        "logical_vol": item.get("logical_vol"),
        "pdf_page_range": item.get("pdf_page_range"),
        "inner_page_range": item.get("inner_page_range"),
        "evidence_type": item.get("evidence_type"),
        "char_count": item.get("char_count"),
        "visual_flag": item.get("visual_flag"),
    } for item in combined_chunks]
    return {
        "ok": True,
        "case_id": _case_id(case_dir),
        "ingest_mode": ingest_mode,
        "visual_privacy_mode": mode,
        "volumes": [_volume_public_item(masker, item) for item in volume_map.get("volumes") or []],
        "volume_count": len(volume_map.get("volumes") or []),
        "encrypted_count": sum(1 for item in volume_map.get("volumes") or [] if item.get("encrypted")),
        "page_count": len(pages),
        "red_count": len(pending_pages),
        "pending_vision_pages": _mask_obj(masker, pending_vision_entries(pending_pages)),
        "manual_card": {
            "generated": bool(manual_card and manual_card.get("path")),
            "count": int((manual_card or {}).get("count") or 0),
            "version": (manual_card or {}).get("version"),
            "filename_masked": masker.mask_text(Path(str((manual_card or {}).get("path") or "本地人工肉眼核图卡片.docx")).name),
        },
        "electronic": {
            "files": electronic_results,
            "hit_count": sum(int(item.get("hit_count") or 0) for item in electronic_results),
            "record_count": sum(int(item.get("inserted") or 0) for item in electronic_results),
        },
        "open_clues": clues,
        "entity_graph": {"node_count": graph.get("node_count"), "edge_count": graph.get("edge_count")},
        "route": route,
        "distillation_plan": _mask_obj(masker, distillation_plan),
        "units": _mask_obj(masker, distillation_plan.get("units") or []),
        "l2": {
            "chunk_count": l2_info.get("count"),
            "total_chars": l2_info.get("total_chars"),
            "physical_order_ok": l2_info.get("physical_order_ok"),
            "new_chunk_count": len(new_chunks),
            "frozen_existing_chunks": len(existing_chunks),
            "chunk_index": chunk_index,
        },
        "toc": {
            "entry_count": toc_baseline.get("total_entries"),
            "person_count": len(toc_baseline.get("persons") or []),
            "baseline_written": True,
            "note": "已写入卷内目录基准；若未在卷首发现可解析目录，请在 L1 校验前补 toc_texts 或人工确认目录。",
        },
        "warnings": _mask_obj(masker, list(pages_raw.get("warnings") or [])),
    }

def _l2_store(case_dir: Path):
    from .ledger_engine import L2Store

    path = case_dir / "01_ledger_db" / "l2_chunks.jsonl"
    if not path.exists():
        raise ToolError("L2 尚未生成：请先调用 openlawyer_ingest_volumes", code="L2_MISSING")
    return L2Store.from_file(path)


def _batch_chunks(chunks: Sequence[Dict[str, Any]], max_chars: int) -> List[List[Dict[str, Any]]]:
    batches: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    current_chars = 0
    for chunk in chunks:
        text = str(chunk.get("text_masked") or "")
        if current and current_chars + len(text) > max_chars:
            batches.append(current)
            current = []
            current_chars = 0
        current.append(chunk)
        current_chars += len(text)
    if current:
        batches.append(current)
    return batches or [[]]


def tool_read_l2_chunks(arguments: Dict[str, Any]) -> Dict[str, Any]:
    from .ledger_engine import surgical_fetch
    from .open_clues import load_open_clues

    case_dir = _case_dir(arguments.get("case_dir"))
    store = _l2_store(case_dir)
    masker = _make_masker(case_dir)
    max_chars = max(1000, min(int(arguments.get("max_chars") or 8000), 20000))
    unit_id = str(arguments.get("unit_id") or "").strip()
    task_id = str(arguments.get("task_id") or "").strip()
    if unit_id or task_id:
        plan = _read_json(case_dir / "01_ledger_db" / "distillation_plan.json", {}) or {}
        target = None
        if unit_id:
            target = next((item for item in plan.get("units") or [] if str(item.get("unit_id") or "") == unit_id), None)
        if task_id:
            target = next((item for item in plan.get("tasks") or [] if str(item.get("task_id") or "") == task_id), None)
        if target is None:
            raise ToolError("unit_id/task_id 不存在于 distillation_plan.json", code="DISTILL_UNIT_NOT_FOUND")
        selected_ids = set(str(item) for item in target.get("chunk_ids") or [])
        if selected_ids:
            selected = [chunk for chunk in store.chunks if str(chunk.get("chunk_id")) in selected_ids]
        else:
            start = int(target.get("pdf_page_start") or target.get("page_start") or 0)
            end = int(target.get("pdf_page_end") or target.get("page_end") or start)
            selected = []
            for chunk in store.chunks:
                match = re.match(r"(\d+)(?:-(\d+))?$", str(chunk.get("pdf_page_range") or ""))
                if not match:
                    continue
                chunk_start = int(match.group(1))
                chunk_end = int(match.group(2) or chunk_start)
                if chunk_end >= start and chunk_start <= end:
                    selected.append(chunk)
        cursor = max(0, int(arguments.get("cursor") or 0))
        selected = selected[cursor:]
        batches = _batch_chunks(selected, max_chars)
        batch = batches[0] if batches else []
        consumed = len(batch)
        return {
            "ok": True,
            "mode": "unit_id" if unit_id else "task_id",
            "unit_id": unit_id or None,
            "task_id": task_id or None,
            "target": target,
            "chunks": batch,
            "chunk_count": len(batch),
            "char_count": sum(len(str(item.get("text_masked") or "")) for item in batch),
            "next_cursor": cursor + consumed if cursor + consumed < len(selected) else None,
            "remaining_chunks": max(0, len(selected) - consumed),
            "note": "按材料单元/子任务读取；超过 8000 字用 next_cursor 续读。",
        }

    chunk_ids = arguments.get("chunk_ids")
    if chunk_ids:
        if isinstance(chunk_ids, str):
            chunk_ids = [chunk_ids]
        selected = []
        for chunk_id in chunk_ids:
            try:
                selected.append(store.get(str(chunk_id)))
            except Exception as exc:  # noqa: BLE001
                raise ToolError("chunk_id 不存在：{}".format(str(chunk_id)), code="CHUNK_NOT_FOUND") from exc
        return {
            "ok": True,
            "mode": "chunk_ids",
            "chunks": selected,
            "char_count": sum(len(str(item.get("text_masked") or "")) for item in selected),
        }

    logical_vol = arguments.get("logical_vol")
    pdf_page = arguments.get("pdf_page")
    if logical_vol or pdf_page is not None:
        rows = surgical_fetch(store, logical_vol=logical_vol, pdf_page=pdf_page, max_results=100)
        return {
            "ok": True,
            "mode": "surgical_fetch",
            "logical_vol": logical_vol,
            "pdf_page": pdf_page,
            "chunks": rows,
            "count": len(rows),
        }

    batch_index = int(arguments.get("batch_index") or 0)
    batches = _batch_chunks(store.chunks, max_chars)
    if batch_index < 0 or batch_index >= len(batches):
        raise ToolError(
            "batch_index 越界：0..{}".format(len(batches) - 1),
            code="BATCH_OUT_OF_RANGE",
        )
    batch = batches[batch_index]
    return {
        "ok": True,
        "mode": "batch",
        "batch_index": batch_index,
        "total_batches": len(batches),
        "max_chars": max_chars,
        "chunks": batch,
        "chunk_count": len(batch),
        "char_count": sum(len(str(item.get("text_masked") or "")) for item in batch),
        "next_batch_index": batch_index + 1 if batch_index + 1 < len(batches) else None,
        "open_clues": load_open_clues(case_dir),
        "note": "只读本批脱敏 L2；不得把全部批次一次性塞入模型上下文。",
    }


def tool_reverse_probe(arguments: Dict[str, Any]) -> Dict[str, Any]:
    from .ledger_engine import reverse_probe

    case_dir = _case_dir(arguments.get("case_dir"))
    store = _l2_store(case_dir)
    masker = _make_masker(case_dir)
    keywords = arguments.get("keywords") or []
    if isinstance(keywords, str):
        keywords = [keywords]
    masked_keywords = []
    for keyword in keywords:
        value = masker.mask_text(str(keyword))
        if value and value not in masked_keywords:
            masked_keywords.append(value)
    result = reverse_probe(
        store,
        masked_keywords,
        cited_chunk_ids=arguments.get("cited_chunk_ids") or [],
        require_all=bool(arguments.get("require_all", False)),
        max_hits=int(arguments.get("max_hits") or 100),
    )
    return _mask_obj(masker, result)



def tool_inspect_visual_pages(arguments: Dict[str, Any]) -> Dict[str, Any]:
    from .ledger_engine import read_l2, write_l2
    from .visual_review import image_block, pending_vision_entries, render_visual_page

    case_dir = _case_dir(arguments.get("case_dir"))
    gate = _assert_gate(case_dir)
    mode = str(gate.get("visual_privacy_mode") or "")
    if mode == "MODE_A_ZERO_CLOUD_IMAGE":
        raise ToolError("模式 A 禁止把原图交给任何视觉模型；请使用本地人工肉眼核图卡片。", code="MODE_A_VISION_BLOCKED")
    if arguments.get("user_confirmed_vision") is not True:
        raise ToolError("调用视觉模型前必须由用户逐页确认并传 user_confirmed_vision=true。", code="VISION_CONFIRMATION_REQUIRED")
    masker = _make_masker(case_dir)
    requested = arguments.get("pages") or _load_visual_pending(case_dir)
    if not isinstance(requested, list):
        raise ToolError("pages 必须是数组", code="PAGES_INVALID")
    action = str(arguments.get("action") or "inspect").lower()
    if action == "save_findings":
        findings = arguments.get("findings")
        if not isinstance(findings, (dict, list)):
            raise ToolError("save_findings 需要 findings 对象或数组", code="FINDINGS_REQUIRED")
        masked = masker.mask_text(json.dumps(findings, ensure_ascii=False))
        chunks = read_l2(case_dir / "01_ledger_db" / "l2_chunks.jsonl")
        next_seq = max([int(item.get("source_seq") or 0) for item in chunks] + [0]) + 1
        first = requested[0] if requested else {}
        chunk = {
            "chunk_id": "L2-{:05d}".format(next_seq),
            "logical_vol": str(first.get("logical_vol") or "视觉核验"),
            "original_filename": str(first.get("original_filename") or "视觉核验"),
            "pdf_page_range": str(first.get("pdf_page") or "1"),
            "inner_page_range": str(first.get("inner_page") or first.get("pdf_page") or "1"),
            "source_seq": next_seq,
            "evidence_type": "视觉核验",
            "text_masked": masked,
            "visual_flag": "GREEN",
            "char_count": len(masked),
            "page_count": 1,
            "sha256": hashlib.sha256(masked.encode("utf-8")).hexdigest(),
            "case_id": _case_id(case_dir),
            "built_at": _now(),
        }
        write_l2(case_dir / "01_ledger_db" / "l2_chunks.jsonl", chunks + [chunk])
        pending = _load_visual_pending(case_dir)
        requested_keys = {_page_identity(item) for item in requested if isinstance(item, dict)}
        kept = []
        for item in pending:
            if _page_identity(item) in requested_keys:
                item = dict(item)
                item["confirmed"] = True
            kept.append(item)
        _save_visual_pending(case_dir, kept)
        return {
            "ok": True,
            "action": "save_findings",
            "saved_chunk_id": chunk["chunk_id"],
            "saved_chars": len(masked),
            "note": "视觉识别结果已由本案 Masker 脱敏回写 L2；真名未进入本工具返回值。",
        }

    blocks: List[Dict[str, Any]] = []
    inspected: List[Dict[str, Any]] = []
    for page in requested:
        if not isinstance(page, dict):
            continue
        page_resolved = dict(page)
        if page_resolved.get("original_filename"):
            page_resolved["original_filename"] = masker.restore_text(str(page_resolved["original_filename"]))
        data, mime = render_visual_page(case_dir, page_resolved)
        blocks.append(image_block(data, mime))
        inspected.append({
            "logical_vol": page.get("logical_vol"),
            "original_filename": masker.mask_text(str(page.get("original_filename") or "")),
            "pdf_page": page.get("pdf_page"),
            "risk_flags": page.get("risk_flags") or [],
            "mimeType": mime,
        })
    return {
        "ok": bool(blocks),
        "action": "inspect",
        "page_count": len(blocks),
        "pages": inspected,
        "note": "以下为已获用户逐页确认的原图；识别后调用 action=save_findings 回写 L2。",
        "_mcp_image_blocks": blocks,
    }


def tool_search_evidence(arguments: Dict[str, Any]) -> Dict[str, Any]:
    from .evidence_search import search_evidence

    case_dir = _case_dir(arguments.get("case_dir"))
    _assert_gate(case_dir)
    query = str(arguments.get("query") or arguments.get("keyword") or "").strip()
    if not query:
        raise ToolError("query 必填", code="QUERY_REQUIRED")
    masker = _make_masker(case_dir)
    # P0-2：真名/绰号查询必须先过 Masker；persons 别名结构由 _make_masker 保留。
    masked_query = masker.mask_query(query)
    result = search_evidence(
        case_dir,
        masked_query,
        limit=max(1, min(int(arguments.get("limit") or 20), 50)),
        max_hops=max(1, min(int(arguments.get("max_hops") or 4), 4)),
        include_electronic=bool(arguments.get("include_electronic", True)),
    )
    result["query_masked"] = masked_query
    serialized = json.dumps(result, ensure_ascii=False)
    if len(serialized) > 3000:
        result["hits"] = result.get("hits", [])[:5]
        result["electronic_hits"] = result.get("electronic_hits", [])[:3]
        result["truncated"] = True
    return result


def _source_banner(case_dir: Path) -> str:
    laws = _read_json(case_dir / "01_ledger_db" / "verified_laws.json", {}) or {}
    cases = _read_json(case_dir / "01_ledger_db" / "verified_cases.json", {}) or {}
    lines = ["【法源与案例来源声明（置顶）】"]
    law_items = laws.get("items") if isinstance(laws, dict) else None
    if not isinstance(law_items, list) or not law_items:
        raw_laws = laws.get("laws") if isinstance(laws, dict) else None
        law_items = list(raw_laws.values()) if isinstance(raw_laws, dict) else law_items
    if isinstance(law_items, list) and law_items:
        for item in law_items[:12]:
            if isinstance(item, dict):
                lines.append("- 法条：{} {}（{}）".format(
                    item.get("law") or item.get("title") or "",
                    item.get("article") or item.get("article_cn") or item.get("article_no") or "",
                    item.get("source") or item.get("source_tier") or "",
                ))
    else:
        lines.append("- 法条：本案尚无已登记快照，成稿前必须补 `openlawyer_legal_research`。")
    case_items = cases.get("items") if isinstance(cases, dict) else None
    if not isinstance(case_items, list) or not case_items:
        raw_cases = cases.get("cases") if isinstance(cases, dict) else None
        case_items = list(raw_cases.values()) if isinstance(raw_cases, dict) else case_items
    if isinstance(case_items, list) and case_items:
        for item in case_items[:8]:
            if isinstance(item, dict):
                lines.append("- 类案：{}（{}）".format(item.get("case_no") or item.get("title") or "", item.get("source") or ""))
    else:
        lines.append("- 类案：本案尚无已登记类案；引用前必须补 `openlawyer_legal_research`。")
    return "\n".join(lines)


def tool_legal_research(arguments: Dict[str, Any]) -> Dict[str, Any]:
    from .law_validator import LawWaterfall

    case_dir = _case_dir(arguments.get("case_dir"))
    _assert_gate(case_dir)
    research_type = str(arguments.get("research_type") or "law").lower()
    if research_type == "law":
        # 复用既有法源瀑布流；工具名改为统一检索入口。
        result = tool_fetch_or_register_law(arguments)
        result["research_type"] = "law"
        result["source_banner"] = _source_banner(case_dir)
        result["source_position"] = "会话与提纲/文书最前面置顶"
        return result
    if research_type != "case":
        raise ToolError("research_type 只能是 law 或 case", code="RESEARCH_TYPE")
    case_results = arguments.get("case_results") or arguments.get("cases")
    if not isinstance(case_results, list) or not case_results:
        existing = _read_json(case_dir / "01_ledger_db" / "verified_cases.json", {}) or {}
        items = existing.get("items") if isinstance(existing, dict) else []
        if not items:
            raise ToolError("案例检索需要宿主/元典返回 case_results；本机不内置案例库。", code="CASE_RESULTS_REQUIRED")
        case_results = items
    clean = []
    for item in case_results:
        if not isinstance(item, dict):
            continue
        clean.append({
            "case_no": str(item.get("case_no") or item.get("案号") or ""),
            "title": str(item.get("title") or item.get("案件名称") or ""),
            "court": str(item.get("court") or item.get("法院") or ""),
            "source": str(item.get("source") or arguments.get("source") or "宿主案例 MCP/用户提供"),
            "url": str(item.get("url") or ""),
        })
    if not clean:
        raise ToolError("case_results 没有可用案例", code="CASE_RESULTS_INVALID")
    _write_json(case_dir / "01_ledger_db" / "verified_cases.json", {
        "schema": "openlawyer.verified_cases.v1",
        "updated_at": _now(),
        "query": str(arguments.get("query") or ""),
        "items": clean,
    }, mode=0o600)
    banner = _source_banner(case_dir)
    return {
        "ok": True,
        "research_type": "case",
        "case_count": len(clean),
        "source_banner": banner,
        "source_position": "会话与提纲/文书最前面置顶",
        "note": "案例结果已登记到 verified_cases.json；引用前仍需核对裁判文书原文。",
    }


def _existing_l1(case_dir: Path) -> List[Dict[str, Any]]:
    directory = case_dir / "01_ledger_db" / "l1_evidence_ledgers"
    entries: List[Dict[str, Any]] = []
    if not directory.exists():
        return entries
    for pattern in ("l1_*.json", "L1_*.json"):
        for path in sorted(directory.glob(pattern)):
            payload = _read_json(path, {}) or {}
            entries.extend(item for item in payload.get("entries") or [] if isinstance(item, dict))
    return entries


def tool_validate_and_reconcile_ledgers(arguments: Dict[str, Any]) -> Dict[str, Any]:
    from .checklist_audit import audit_checklist
    from .guidance import AdaptiveGuidanceController
    from .ledger_engine import LedgerError, assert_l2_complete, validate_l1, validate_l0, write_l1_ledgers, write_l2_distilled_md
    from .volume_scanner import reconcile_with_toc

    case_dir = _case_dir(arguments.get("case_dir"))
    _assert_gate(case_dir)
    stage = str(arguments.get("stage") or "l1_l0").strip().lower()
    if stage == "l2_distill":
        task_id = str(arguments.get("task_id") or "").strip()
        logical_vol = str(arguments.get("logical_vol") or "").strip()
        markdown = arguments.get("markdown_content") or arguments.get("markdown") or ""
        if not task_id or not logical_vol or not isinstance(markdown, str) or not markdown.strip():
            raise ToolError("stage=l2_distill 需要 task_id、logical_vol、markdown_content", code="L2_DISTILL_INPUT")
        try:
            page_start = int(arguments.get("page_start") or 0)
            page_end = int(arguments.get("page_end") or page_start)
        except (TypeError, ValueError) as exc:
            raise ToolError("page_start/page_end 必须是整数", code="L2_DISTILL_PAGES") from exc
        try:
            result = write_l2_distilled_md(
                case_dir, task_id, logical_vol, page_start, page_end, markdown,
                unit_ids=arguments.get("unit_ids") if isinstance(arguments.get("unit_ids"), list) else None,
            )
        except LedgerError as exc:
            raise ToolError(str(exc), code="L2_DISTILL_INPUT") from exc
        masker = _make_masker(case_dir)
        response = {"ok": result["ok"], "stage": "l2_distill", "result": _mask_obj(masker, result),
                    "coverage": _mask_obj(masker, assert_l2_complete(case_dir))}
        if not result["ok"]:
            response["code"] = "L2_DISTILLATION_INCOMPLETE"
        return response
    if stage != "l1_l0":
        raise ToolError("stage 只能是 l2_distill 或 l1_l0", code="STAGE_INVALID")
    if arguments.get("skip_l2_barrier") is True:
        barrier = {"skipped": True, "reason": "LEGACY_EXPLICIT_SKIP"}
    else:
        barrier = assert_l2_complete(case_dir)
        if not barrier.get("ok"):
            raise ToolError(
                "L2 全量蒸馏尚未完成，禁止进入 L1/L0：{}".format("；".join(barrier.get("errors") or [])),
                code="L2_DISTILLATION_INCOMPLETE",
            )
    store = _l2_store(case_dir)
    masker = _make_masker(case_dir)
    entries = arguments.get("l1_entries")
    if not isinstance(entries, list):
        entries = _existing_l1(case_dir)
    entries = [_mask_obj(masker, item) for item in entries if isinstance(item, dict)]
    for entry in entries:
        if not entry.get("summary"):
            entry["summary"] = str(entry.get("name") or entry.get("content") or "未命名条目")
        if not entry.get("evidence_type"):
            entry["evidence_type"] = "其他"

    l0_markdown = arguments.get("l0_markdown")
    l0_path = case_dir / "01_ledger_db" / "l0_master_ledger.md"
    if isinstance(l0_markdown, str):
        l0_markdown = masker.mask_text(l0_markdown)
        l0_path.write_text(l0_markdown, encoding="utf-8")
    elif l0_path.exists():
        l0_markdown = l0_path.read_text(encoding="utf-8")
    else:
        l0_markdown = ""

    volume_map = _read_json(case_dir / "volume_map.json", {}) or {}
    volume_pages = {
        str(item.get("logical_vol") or ""): int(item.get("pdf_pages"))
        for item in volume_map.get("volumes") or []
        if item.get("pdf_pages") is not None
    }
    l1_result = validate_l1(entries, store, volume_pages=volume_pages)
    l0_result = validate_l0(l0_markdown) if l0_markdown else {
        "ok": False, "errors": ["未提供 l0_markdown，且本地无 L0 全局总账"], "warnings": []
    }

    write_result = None
    if entries and bool(arguments.get("write", True)):
        write_result = write_l1_ledgers(entries, case_dir / "01_ledger_db" / "l1_evidence_ledgers")
        for item in write_result.get("written") or []:
            item["path"] = masker.mask_text(Path(str(item.get("path") or "")).name)

    l0_navigation_updated = False
    if write_result and write_result.get("split"):
        try:
            current_l0 = l0_path.read_text(encoding="utf-8")
        except OSError:
            current_l0 = ""
        if current_l0 and "L1 分片导航" not in current_l0:
            rows = [
                "| {} | {}/{} | {} |".format(
                    item.get("evidence_type") or "",
                    item.get("shard") or 1,
                    item.get("shards") or 1,
                    item.get("count") or 0,
                )
                for item in write_result.get("written") or []
                if item.get("shard")
            ]
            if rows:
                navigation = "\n\n## L1 分片导航\n| 类别 | 分片 | 条目数 |\n|---|---|---|\n" + "\n".join(rows) + "\n"
                if len(current_l0) + len(navigation) <= 6000:
                    l0_path.write_text(current_l0.rstrip() + navigation, encoding="utf-8")
                    l0_navigation_updated = True

    toc_path = case_dir / "01_ledger_db" / "toc_baseline.json"
    toc_baseline = _read_json(toc_path, {}) or {}
    toc_baseline = _mask_obj(masker, toc_baseline)
    has_printed_toc = any(
        isinstance(vol, dict) and bool(vol.get("entries"))
        for vol in (toc_baseline.get("volumes") or {}).values()
    )
    if not has_printed_toc:
        auto_vols: Dict[str, Dict[str, Any]] = {}
        for idx, item in enumerate(entries, start=1):
            vol_name = str(item.get("logical_vol") or "卷1")
            auto_vols.setdefault(vol_name, {"entries": []})["entries"].append({
                "seq": idx,
                "name": str(item.get("name") or item.get("summary") or f"材料{idx}"),
                "logical_vol": vol_name,
            })
        toc_baseline = {
            "schema": "openlawyer.toc_baseline.v1",
            "baseline_mode": "auto_from_entries_no_printed_toc",
            "volumes": auto_vols,
            "total_entries": len(entries),
            "persons": [],
            "note": "原始材料无印刷版《卷内文件目录》，已按入库材料清单自动建档并继续执行漏人/页码/Excel行数核对。",
        }
    masked_persons = [masker.mask_text(name) for name in _load_local_names(case_dir)[1]]
    reconcile = reconcile_with_toc(
        toc_baseline,
        entries,
        persons_table=masked_persons,
        excel_count=arguments.get("excel_count") if arguments.get("excel_count") is not None else None,
    )
    _write_json(case_dir / "01_ledger_db" / "toc_reconcile_report.json", reconcile, mode=0o600)

    quote_entries = [entry for entry in entries if entry.get("quote") or entry.get("verbatim")]
    quote_hit_rate = 1.0
    if quote_entries:
        quote_errors = [item for item in (l1_result.get("errors") or []) if "直引" in item or "「」" in item]
        quote_hit_rate = 0.0 if quote_errors else 1.0
    densities = [len(str(entry.get("summary") or "")) for entry in entries]
    guidance = AdaptiveGuidanceController(case_dir).observe({
        "quote_hit_rate": quote_hit_rate,
        "min_density": min(densities) if densities else 40,
        "timeline_ok": bool(l0_result.get("ok")),
        "missing_persons": len(reconcile.get("missing_persons") or []),
    })
    result = {
        "ok": bool(l1_result.get("ok") and l0_result.get("ok") and reconcile.get("ok")),
        "l2_audit": {"skipped": bool(barrier.get("skipped")), "reason": barrier.get("reason"),
                     "verified": bool(barrier.get("ok") and not barrier.get("skipped"))},
        "l1": l1_result,
        "l0": l0_result,
        "reconcile": reconcile,
        "written": write_result,
        "l1_split": bool((write_result or {}).get("split")),
        "l0_navigation_updated": l0_navigation_updated,
        "l0_chars": len(l0_markdown),
        "guidance_mode": guidance.get("mode"),
        "guidance_reasons": guidance.get("last_reasons") or [],
        "toc_available": bool(toc_baseline.get("volumes")),
    }
    checklist_cause = arguments.get("cause_of_action") or arguments.get("charge")
    if checklist_cause:
        # 只做核账阶段覆盖率审计；不读取原卷、不写目录、不反向驱动抽取。
        result["checklist_coverage"] = audit_checklist(checklist_cause, entries)
    return _mask_obj(masker, result)


def tool_fetch_or_register_law(arguments: Dict[str, Any]) -> Dict[str, Any]:
    from .law_validator import LawWaterfall, article_label, normalize_article_number, sanitize_law_query

    case_dir = _case_dir(arguments.get("case_dir"))
    _assert_gate(case_dir)
    masker = _make_masker(case_dir)
    law = str(arguments.get("law") or "").strip().strip("《》")
    if not law:
        raise ToolError("law 必填", code="LAW_REQUIRED")
    article_raw = arguments.get("article")
    if article_raw is None:
        raise ToolError("article 必填", code="ARTICLE_REQUIRED")
    article = normalize_article_number(article_raw)
    purpose = str(arguments.get("purpose") or "")
    # 查询词只用于本地清洗，不把真名带进外部法源请求。
    sanitize_law_query("《{}》第{}条".format(law, article), names=_load_local_names(case_dir)[0])
    allow_network = bool(arguments.get("allow_network", True))
    waterfall = LawWaterfall(case_dir=case_dir, offline=not allow_network)
    text = arguments.get("text")
    source_tier = str(arguments.get("source_tier") or "HOST_MCP")
    version_date = arguments.get("version_date")
    repealed = bool(arguments.get("repealed", False))

    if isinstance(text, str) and text.strip():
        base = {
            "law": law,
            "law_name": law,
            "article_no": article,
            "article_cn": article_label(article),
            "text": text,
            "version_date": version_date,
            "source_tier": source_tier,
            "source_url": arguments.get("source_url"),
            "as_of": arguments.get("as_of"),
        }
        status = "current"
        record = waterfall.register(base, status=status, purpose=purpose, repealed=repealed)
        result: Dict[str, Any] = {"ok": True, "registered": True, "record": record}
        if arguments.get("conduct_date"):
            conduct = dict(base)
            conduct["version_date"] = version_date or str(arguments.get("conduct_date"))
            conduct_record = waterfall.register(
                conduct, status="conduct_time", purpose=purpose, repealed=repealed
            )
            result["conduct_time"] = conduct_record
            result["note"] = "已登记现行版本与行为时版本；成稿引用时必须显性标注版本。"
        return _mask_obj(masker, result)

    if arguments.get("conduct_date"):
        result = waterfall.fetch_dual(
            law,
            article,
            arguments.get("conduct_date"),
            purpose=purpose,
        )
        return {"ok": True, "registered": True, "result": _mask_obj(masker, result)}
    result = waterfall.fetch(law, article, as_of=arguments.get("as_of"), purpose=purpose)
    return {"ok": True, "registered": True, "result": _mask_obj(masker, result)}


def tool_calculate(arguments: Dict[str, Any]) -> Dict[str, Any]:
    from .calculators import CalculationError, to_jsonable, run_calculation

    case_dir = _case_dir(arguments.get("case_dir"))
    kind = str(arguments.get("kind") or "").strip()
    payload = arguments.get("payload")
    if not isinstance(payload, dict):
        raise ToolError("payload 必须是对象", code="PAYLOAD_INVALID")
    try:
        result = run_calculation(kind, payload)
    except CalculationError as exc:
        raise ToolError(str(exc), code="CALCULATION_ERROR") from exc
    result = to_jsonable(result)
    path = case_dir / "01_ledger_db" / "calc_sheet.json"
    _write_json(path, {
        "schema": "openlawyer.calc_sheet.v1",
        "generated_at": _now(),
        "kind": kind,
        "payload": payload,
        "result": result,
    }, mode=0o600)
    return {"ok": True, "kind": kind, "result": result, "written": True}


def tool_diagnose_gaps(arguments: Dict[str, Any]) -> Dict[str, Any]:
    from .gap_and_layman import diagnose_gaps, gaps_to_markdown

    case_dir = _case_dir(arguments.get("case_dir"))
    _assert_gate(case_dir)
    masker = _make_masker(case_dir)
    data = arguments.get("data")
    if not isinstance(data, dict):
        data = _read_json(case_dir / "01_ledger_db" / "case_data.json", {}) or {}
    if not isinstance(data, dict) or not data:
        raise ToolError("data 必填：请传入案件事实、证据与请求数据", code="DATA_REQUIRED")
    if arguments.get("case_type") and not data.get("case_type"):
        data["case_type"] = arguments.get("case_type")
    masked_data = _mask_obj(masker, data)
    report = diagnose_gaps(masked_data)
    markdown = gaps_to_markdown(report)
    _write_json(case_dir / "01_ledger_db" / "gap_report.json", report, mode=0o600)
    (case_dir / "01_ledger_db" / "gap_report.md").write_text(markdown, encoding="utf-8")
    return {"ok": True, "report": report, "written": True}


def _safe_filename(name: Any, default: str) -> str:
    value = Path(str(name or default)).name
    value = re.sub(r"[\\/:*?\"<>|]+", "_", value).strip(" .")
    return value or default


def tool_deliver_package(arguments: Dict[str, Any]) -> Dict[str, Any]:
    from .delivery_matrix import needs_pleading_confirmation, prepare_outline_markdown
    from .delivery_naming import DeliveryManifest, normalize_title
    from .docx_builder import build_document, build_evidence_catalog, docx_text, fill_docx_template, markdown_to_docx, patch_docx
    from .excel_exporter import export_workbook, patch_workbook
    from .gap_and_layman import export_layman_package

    case_dir = _case_dir(arguments.get("case_dir"))
    gate = _assert_gate(case_dir)
    masker = _make_masker(case_dir)
    out_dir = case_dir / "03_deliverables_restored"
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = DeliveryManifest(case_dir)
    saved: List[Path] = []
    records: List[Dict[str, Any]] = []
    update_context = arguments.get("update_context") if isinstance(arguments.get("update_context"), dict) else {}
    regenerate = arguments.get("regenerate_pleadings") is True
    edit_mode = str(arguments.get("edit_mode") or "create").strip().lower()
    if edit_mode == "patch":
        source_arg = str(arguments.get("source_file") or "").strip()
        patches_arg = arguments.get("patches")
        if not source_arg or not isinstance(patches_arg, list):
            raise ToolError("edit_mode=patch 必须提供 source_file 与 patches 数组", code="PATCH_INPUT_REQUIRED")
        raw_source = Path(source_arg).expanduser()
        if raw_source.is_absolute():
            source_path = raw_source.resolve()
        else:
            source_path = (case_dir / raw_source).resolve() if raw_source.parent != Path(".") else (out_dir / raw_source.name).resolve()
        try:
            source_path.relative_to(out_dir.resolve())
        except ValueError as exc:
            raise ToolError("source_file 必须位于 03_deliverables_restored/ 内", code="PATCH_SOURCE_OUTSIDE") from exc
        if not source_path.is_file():
            raise ToolError("source_file 不存在", code="PATCH_SOURCE_MISSING")
        suffix = source_path.suffix.lower()
        if suffix not in (".xlsx", ".docx"):
            raise ToolError("edit_mode=patch 只支持 .xlsx/.docx", code="PATCH_SOURCE_TYPE")
        patches_restored = masker.restore_structure(patches_arg)
        if not isinstance(patches_restored, list):
            raise ToolError("patches 还原后必须是数组", code="PATCHES_INVALID")
        title = normalize_title(source_path.name)
        version_match = re.search(r"_V(\d+)\s*$", source_path.stem, re.IGNORECASE)
        source_version = int(version_match.group(1)) if version_match else manifest.current_version(title)
        path, version = manifest.allocate(title, suffix.lstrip("."), version=source_version + 1)
        if suffix == ".xlsx":
            applied = patch_workbook(source_path, patches_restored, path)
        else:
            applied = patch_docx(source_path, patches_restored, path)
        entry = manifest.record(title, path, version, metadata={"edit_mode": "patch", "source": source_path.name})
        return {
            "ok": True,
            "edit_mode": "patch",
            "case_id": _case_id(case_dir),
            "source_file_masked": masker.mask_text(source_path.name),
            "saved_filenames_masked": [masker.mask_text(path.name)],
            "versions": [{"title": title, "version": version, "filename": path.name, "sha256": entry.get("sha256")}],
            "applied": applied,
            "gate_errors": [],
        }
    source_banner = _source_banner(case_dir)
    pleadings_prompt = bool(regenerate is False and arguments.get("ingest_mode") == "append")

    def write_title(title: str, ext: str, writer) -> Dict[str, Any]:
        path, version = manifest.allocate(title, ext)
        writer(path)
        entry = manifest.record(title, path, version)
        saved.append(path)
        records.append({"title": title, "version": version, "filename": path.name, "sha256": entry.get("sha256")})
        return {"path": path, "version": version}

    # 1) 案件提纲无条件必出；V2+ 第一节自动置顶差异说明。
    documents = arguments.get("documents") or []
    if isinstance(documents, dict):
        documents = [{"filename": name, "kind": "markdown", "markdown": content} for name, content in documents.items()]
    if not isinstance(documents, list):
        raise ToolError("documents 必须是数组或文件名→内容对象", code="DOCUMENTS_INVALID")
    outline_markdown = arguments.get("outline_markdown")
    if not isinstance(outline_markdown, str) or not outline_markdown.strip():
        for document in documents:
            if isinstance(document, dict) and "案件提纲" in str(document.get("filename") or document.get("title") or ""):
                outline_markdown = str(document.get("markdown") or document.get("content") or "")
                break
    if not isinstance(outline_markdown, str) or not outline_markdown.strip():
        l0_path = case_dir / "01_ledger_db" / "l0_master_ledger.md"
        outline_markdown = l0_path.read_text(encoding="utf-8") if l0_path.is_file() else "# 案件提纲\n\n## 案件概况\n\n待补充。"
    previous_text = ""
    previous_path = manifest.latest_text_path("案件提纲")
    if previous_path:
        try:
            previous_text = docx_text(previous_path) if previous_path.suffix.lower() == ".docx" else previous_path.read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001
            previous_text = ""
    outline_version = manifest.current_version("案件提纲") + 1
    outline_markdown = prepare_outline_markdown(
        outline_markdown,
        version=outline_version,
        update_context=update_context,
        previous_outline_text=previous_text,
    )
    if source_banner and source_banner not in outline_markdown:
        outline_markdown = source_banner + "\n\n" + outline_markdown
    outline_markdown = masker.restore_text(outline_markdown)
    outline_info = write_title("案件提纲", "docx", lambda path: markdown_to_docx(outline_markdown, path, title="案件提纲"))

    # 2) 全案综合证据总台账：勾选/传入数据时同步出新版。
    excel_data = arguments.get("excel_data")
    explicit_case_type = arguments.get("case_type")
    if not explicit_case_type and isinstance(excel_data, dict):
        explicit_case_type = excel_data.get("case_type")
    case_type = str(explicit_case_type or _case_type_from(case_dir))
    if isinstance(excel_data, dict) and excel_data:
        restored = masker.restore_structure(excel_data)
        if not isinstance(restored, dict):
            raise ToolError("excel_data 还原后不是对象", code="EXCEL_INVALID")
        if not restored.get("case_type"):
            restored["case_type"] = case_type
        if not restored.get("volumes"):
            local_map = _read_json(case_dir / "volume_map.json", {}) or {}
            if local_map.get("volumes"):
                restored["volumes"] = masker.restore_structure(local_map["volumes"])
        write_title("全案综合证据总台账", "xlsx", lambda path: export_workbook(
            case_type, restored, path,
            include_calc_sheet=arguments.get("include_calc_sheet") if isinstance(arguments.get("include_calc_sheet"), bool) else None,
        ))

    # 3) 其他文书：正式诉讼文书默认只提示，不覆盖律师手改稿。
    skipped_pleadings: List[str] = []
    for index, document in enumerate(documents, start=1):
        if not isinstance(document, dict):
            raise ToolError("documents[{}] 必须是对象".format(index), code="DOCUMENT_INVALID")
        raw_title = masker.restore_text(str(document.get("filename") or document.get("title") or "文书-{}".format(index)))
        if "案件提纲" in raw_title:
            continue
        title = str(Path(raw_title).name)
        if needs_pleading_confirmation(title) and not regenerate:
            skipped_pleadings.append(masker.mask_text(title))
            pleadings_prompt = True
            continue
        kind = str(document.get("kind") or "markdown").lower()
        ext = "docx"
        target_path, version = manifest.allocate(title, ext)
        if kind in ("markdown", "md"):
            markdown = masker.restore_text(str(document.get("markdown") or document.get("content") or ""))
            if not markdown.strip():
                raise ToolError("documents[{}] 缺少 markdown 内容".format(index), code="MARKDOWN_EMPTY")
            if source_banner and source_banner not in markdown:
                markdown = source_banner + "\n\n" + markdown
            markdown_to_docx(markdown, target_path, title=document.get("title"))
        elif kind in ("document", "spec", "structure"):
            spec = document.get("spec") or document.get("document")
            if not isinstance(spec, dict):
                raise ToolError("documents[{}] 缺少 spec 对象".format(index), code="SPEC_INVALID")
            build_document(masker.restore_structure(spec), target_path)
        elif kind in ("template", "docx_template"):
            raw_template = document.get("template_path")
            if not raw_template:
                raise ToolError("documents[{}] 缺少 template_path".format(index), code="TEMPLATE_REQUIRED")
            template_candidate = Path(str(raw_template)).expanduser()
            if not template_candidate.is_absolute():
                template_candidate = case_dir / template_candidate
            template = template_candidate.resolve()
            try:
                template.relative_to(case_dir)
            except ValueError as exc:
                raise ToolError("模板必须位于案件目录内，拒绝读取外部路径", code="TEMPLATE_OUTSIDE_CASE") from exc
            if not template.is_file():
                raise ToolError("模板不存在", code="TEMPLATE_MISSING")
            fields = document.get("fields") or {}
            if not isinstance(fields, dict):
                raise ToolError("documents[{}] fields 必须是对象".format(index), code="FIELDS_INVALID")
            fill_docx_template(template, masker.restore_structure(fields), target_path)
        else:
            raise ToolError("未知文书类型：{}".format(kind), code="DOCUMENT_KIND")
        entry = manifest.record(title, target_path, version)
        saved.append(target_path)
        records.append({"title": title, "version": version, "filename": target_path.name, "sha256": entry.get("sha256")})

    # 4) 法院证据目录：默认与其他诉讼文书一起询问，不覆盖旧稿。
    catalog = arguments.get("evidence_catalog")
    if isinstance(catalog, dict):
        if not regenerate:
            skipped_pleadings.append(masker.mask_text("提交法院证据目录.docx"))
            pleadings_prompt = True
        else:
            title = "提交法院证据目录"
            target_path, version = manifest.allocate(title, "docx")
            entries = masker.restore_structure(catalog.get("entries") or [])
            build_evidence_catalog(
                entries if isinstance(entries, list) else [],
                target_path,
                case_caption=str(masker.restore_text(str(catalog.get("case_caption") or ""))),
                court=str(masker.restore_text(str(catalog.get("court") or ""))),
                submitter=str(masker.restore_text(str(catalog.get("submitter") or ""))),
                date=catalog.get("date"),
                columns=catalog.get("columns"),
            )
            entry = manifest.record(title, target_path, version)
            saved.append(target_path)
            records.append({"title": title, "version": version, "filename": target_path.name, "sha256": entry.get("sha256")})

    # 5) 当事人两件套：每次补材料同步出新版。
    layman = arguments.get("layman_data") or arguments.get("layman")
    if isinstance(layman, dict):
        if isinstance(layman.get("data"), dict):
            layman = layman["data"]
        restored = masker.restore_structure(layman)
        guide_name = "证据补正与诉前准备实操指引"
        manual_name = "大白话案情解读与庭审应对手册"
        guide_path, guide_version = manifest.allocate(guide_name, "docx")
        manual_path, manual_version = manifest.allocate(manual_name, "docx")
        result = export_layman_package(restored, out_dir, guide_path=guide_path, manual_path=manual_path)
        for title, path, version in ((guide_name, guide_path, guide_version), (manual_name, manual_path, manual_version)):
            entry = manifest.record(title, path, version)
            saved.append(path)
            records.append({"title": title, "version": version, "filename": path.name, "sha256": entry.get("sha256")})

    if not saved:
        raise ToolError("交付包没有成功生成任何文件", code="NOTHING_TO_DELIVER")
    gate_result = _delivery_gate(case_dir, masker)
    masked_names = []
    for path in saved:
        name = masker.mask_text(path.name)
        if name not in masked_names:
            masked_names.append(name)
    return {
        "ok": bool(gate_result.get("ok")),
        "case_id": _case_id(case_dir),
        "delivered_count": len(saved),
        "residual_codes": gate_result.get("residual_codes"),
        "law_gate_ok": gate_result.get("law_gate_ok"),
        "toc_reconcile_ok": gate_result.get("toc_reconcile_ok"),
        "page_bounds_ok": gate_result.get("page_bounds_ok"),
        "saved_filenames_masked": masked_names,
        "manifest_path_masked": masker.mask_text("01_ledger_db/delivery_manifest.json"),
        "versions": records,
        "outline_version": outline_info["version"],
        "pleading_update_prompt_required": bool(pleadings_prompt),
        "pleading_update_prompt": (
            "是否同步生成新版诉讼文书与提交法院证据目录？确认后以 regenerate_pleadings=true 重调本工具。"
            if pleadings_prompt else ""
        ),
        "skipped_pleadings_masked": skipped_pleadings,
        "gate_errors": gate_result.get("errors") or [],
    }

def tool_verify_delivery(arguments: Dict[str, Any]) -> Dict[str, Any]:
    case_dir = _case_dir(arguments.get("case_dir"))
    masker = _make_masker(case_dir)
    result = _delivery_gate(case_dir, masker)
    errors = [str(item) for item in result.get("errors") or []]
    review = [
        "【红军挑刺官复核包（对方律师/挑剔法官视角）】",
        "1. 先核对目录 1:1、页码上限与零代号残留；任何一项失败，对方可质疑材料完整性或真实性。",
        "2. 法条与案例来源是否置顶、是否命中本案快照；未命中即视为可攻击点。",
        "3. 不利证据是否紧跟“弱点在于”；只写有利事实的页面是最容易被击穿的部分。",
        "4. 电子数据是否说明检材编号、提取过程、哈希/原始载体；缺失时提出排除或真实性异议。",
        "5. 视觉核验页是否由用户逐页确认；模式 A 原图上云是致命隐私风险。",
        "6. 本次门禁错误：" + ("；".join(errors) if errors else "无。"),
    ]
    text = "\n".join(review)
    result["red_team_review"] = text[:5000]
    result["red_team_review_chars"] = len(result["red_team_review"])
    result["case_id"] = _case_id(case_dir)
    return result


TOOLS: Dict[str, Dict[str, Any]] = {
    "openlawyer_init_case": {
        "fn": tool_init_case,
        "description": "初始化案件工作区；未确认免责声明时返回声明原文、开工8问、OCR引擎报告与本机必脱敏名单模板；确认后写入 intake.json 门禁。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_dir": {"type": "string", "description": "案件工作区绝对路径"},
                "acknowledge_disclaimer": {"type": "boolean", "description": "用户是否已完整阅读并明确同意免责声明", "default": False},
                "visual_privacy_mode": {
                    "type": "string",
                    "enum": list(VISUAL_MODES.keys()),
                    "description": "确认免责后必须选择：A零原图上云 / B混合 / C私有或公开材料",
                },
                "case_type": {
                    "type": "string",
                    "enum": ["criminal", "civil", "labor", "administrative", "nonlitigation"],
                    "description": "案件大类，默认 criminal",
                },
                "user_type": {"type": "string", "description": "执业律师/法务/当事人/家属，仅作流程记录"},
            },
            "required": ["case_dir"],
            "additionalProperties": False,
        },
    },
    "openlawyer_ingest_volumes": {
        "fn": tool_ingest_volumes,
        "description": "对案卷源目录执行加密检测、拆分卷归组、跨平台离线OCR、本地无感密钥脱敏，写入 l2_chunks.jsonl 与 toc_baseline.json；只返回脱敏后的卷册、体量与切片索引。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_dir": {"type": "string", "description": "案件工作区绝对路径"},
                "source_dir": {"type": "string", "description": "PDF案卷目录；省略时自动查找 case_dir/source 等常见目录"},
                "recursive": {"type": "boolean", "description": "是否递归扫描子目录", "default": False},
                "front_offsets": {"type": "object", "description": "可选的 卷册→封面前置页偏移；不含密码", "additionalProperties": {"type": "integer"}},
                "toc_texts": {"type": "object", "description": "可选的 卷册→卷内文件目录文本；用于1:1对账基准", "additionalProperties": {"type": "string"}},
                "force_ocr": {"type": "boolean", "description": "强制对全部页走OCR（默认自动判断）", "default": False},
                "chat_screenshot": {"type": "boolean", "description": "是否按微信截图还原气泡；省略自动判断"},
                "ingest_mode": {"type": "string", "enum": ["initial", "append"], "description": "initial 首次入库；append 补材料并冻结旧 L2 编号", "default": "initial"},
                "electronic_keywords": {"type": "array", "items": {"type": "string"}, "description": "电子数据筛涉案命中的关键词；省略时用本地名单与常用涉案词"},
            },
            "required": ["case_dir"],
            "additionalProperties": False,
        },
    },
    "openlawyer_read_l2_chunks": {
        "fn": tool_read_l2_chunks,
        "description": "按批、指定 chunk_ids 或卷册+PDF页码读取脱敏 L2 原文切片；每批最多 8000 字符，避免整库进入模型上下文。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_dir": {"type": "string", "description": "案件工作区绝对路径"},
                "batch_index": {"type": "integer", "minimum": 0, "description": "0-based 批次号；默认0"},
                "chunk_ids": {"type": "array", "items": {"type": "string"}, "description": "精准读取的 L2 chunk_id 列表"},
                "logical_vol": {"type": "string", "description": "卷册名，如 卷1（上）"},
                "pdf_page": {"type": "integer", "minimum": 1, "description": "PDF页码；与 logical_vol 结合精准回溯"},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 20000, "description": "每批字符预算，默认8000"},
            },
            "required": ["case_dir"],
            "additionalProperties": False,
        },
    },
    "openlawyer_search_evidence": {
        "fn": tool_search_evidence,
        "description": "本地证据检索：12组法律同义词扩展、BM25、2跳反向探针、entity_graph 4跳最短证据链、electronic_records.sqlite 精确检索与 open_clues；返回≤3000字。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_dir": {"type": "string", "description": "案件工作区绝对路径"},
                "query": {"type": "string", "description": "争议焦点/关键词；可传代号"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                "max_hops": {"type": "integer", "minimum": 1, "maximum": 4, "default": 4},
                "include_electronic": {"type": "boolean", "default": True},
            },
            "required": ["case_dir", "query"],
            "additionalProperties": False,
        },
    },
    "openlawyer_validate_and_reconcile_ledgers": {
        "fn": tool_validate_and_reconcile_ledgers,
        "description": "写入并校验 L1 分类分账与 L0 全局总账，L1>10000字自动分片、L0≤6000字硬限；执行与 toc_baseline.json 的 1:1 及全员防漏对账；返回脱敏对账报告与 guidance_mode。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_dir": {"type": "string", "description": "案件工作区绝对路径"},
                "l1_entries": {"type": "array", "items": {"type": "object"}, "description": "AI归纳的L1条目；须含summary、chunk_ids、evidence_type等字段"},
                "l0_markdown": {"type": "string", "description": "L0全局总账Markdown；必须包含事实/程序两张独立时间线"},
                "excel_count": {"type": "integer", "minimum": 0, "description": "Excel台账实际明细行数；用于三方对账"},
                "write": {"type": "boolean", "description": "是否把L1分册写入本地", "default": True},
                "stage": {"type": "string", "enum": ["l2_distill", "l1_l0"], "default": "l1_l0", "description": "l2_distill 保存单卷/子任务 L2 蒸馏；l1_l0 默认进入 L1/L0"},
                "task_id": {"type": "string", "description": "l2_distill 的蒸馏任务 ID"},
                "logical_vol": {"type": "string", "description": "l2_distill 的卷册"},
                "page_start": {"type": "integer", "description": "l2_distill 起始 PDF 页"},
                "page_end": {"type": "integer", "description": "l2_distill 结束 PDF 页"},
                "markdown_content": {"type": "string", "description": "l2_distill 的中性事实蒸馏 Markdown，每项独立起行 [UNIT:U001 | 卷1 P1-2 | 类型] 后接非空正文，跨批写本批交集页，整批提交"},
                "unit_ids": {"type": "array", "items": {"type": "string"}, "description": "l2_distill 覆盖的材料单元 ID"},
                "skip_l2_barrier": {"type": "boolean", "default": False, "description": "仅历史兼容/测试；默认 L2 未完成时硬拦截"},
                "cause_of_action": {"type": "string", "description": "可选：案由/罪名，用于核账阶段 Checklist 覆盖率审计"},
                "charge": {"type": "string", "description": "可选：刑事罪名别名"},
            },
            "required": ["case_dir"],
            "additionalProperties": False,
        },
    },
    "openlawyer_legal_research": {
        "fn": tool_legal_research,
        "description": "统一法条/类案检索入口：law 走四级法源瀑布流，case 接收宿主/元典案例结果；隐私清洗、写 verified_laws/verified_cases，并生成置顶来源声明头；返回≤3000字。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_dir": {"type": "string", "description": "案件工作区绝对路径"},
                "research_type": {"type": "string", "enum": ["law", "case"], "default": "law"},
                "query": {"type": "string", "description": "案例检索词或用途说明"},
                "law": {"type": "string", "description": "法律/司法解释名称，不含书名号也可"},
                "article": {"oneOf": [{"type": "integer"}, {"type": "string"}], "description": "条号，支持阿拉伯数字或中文数字"},
                "as_of": {"type": "string", "description": "查询基准日期 YYYY-MM-DD"},
                "conduct_date": {"type": "string", "description": "行政诉讼行为作出日；提供时登记行为时法与现行法双版本"},
                "purpose": {"type": "string", "description": "该条在案件中的用途"},
                "text": {"type": "string", "description": "宿主专业MCP已查回的条文全文；提供时直接登记，不再联网"},
                "source_tier": {"type": "string", "description": "宿主来源标识，如 T1_PRO_MCP"},
                "source": {"type": "string", "description": "案例来源名称"},
                "version_date": {"type": "string", "description": "文本对应版本日期"},
                "source_url": {"type": "string", "description": "可选的来源链接"},
                "repealed": {"type": "boolean", "description": "该条是否已废止", "default": False},
                "allow_network": {"type": "boolean", "description": "是否允许T3联网兜底", "default": True},
                "case_results": {"type": "array", "items": {"type": "object"}, "description": "类案结果数组；含案号/名称/法院/来源"},
            },
            "required": ["case_dir"],
            "additionalProperties": False,
        },
    },
    "openlawyer_calculate": {
        "fn": tool_calculate,
        "description": "调用Decimal精算引擎执行本息、砍头息冲抵、LPR、违约金、工资基数、经济补偿、刑期折抵与法定期间计算，并落盘 calc_sheet.json。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_dir": {"type": "string", "description": "案件工作区绝对路径"},
                "kind": {
                    "type": "string",
                    "enum": [
                        "civil_interest", "lpr_interest", "penalty", "labor_base", "severance",
                        "criminal_credit", "appeal_deadline", "defense_deadline",
                        "statutory_deadline", "prosecution_deadline", "lpr_cap", "litigation_fee",
                    ],
                    "description": "计算类型",
                },
                "payload": {"type": "object", "description": "该计算类型的参数对象；金额日期按底层模块字段传入", "additionalProperties": True},
            },
            "required": ["case_dir", "kind", "payload"],
            "additionalProperties": False,
        },
    },
    "openlawyer_inspect_visual_pages": {
        "fn": tool_inspect_visual_pages,
        "description": "宿主视觉模型直连：ingest 后逐页清单 + 调用前二次确认 user_confirmed_vision=true；返回 MCP 原生 image 块；模式A硬拒绝；action=save_findings 时经 Masker 脱敏回写 L2。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_dir": {"type": "string", "description": "案件工作区绝对路径"},
                "pages": {"type": "array", "items": {"type": "object"}, "description": "待看页数组；每项含 logical_vol/pdf_page/original_filename"},
                "user_confirmed_vision": {"type": "boolean", "description": "用户是否已逐页明确同意把原图交给视觉模型", "default": False},
                "action": {"type": "string", "enum": ["inspect", "save_findings"], "default": "inspect"},
                "findings": {"type": "object", "description": "视觉模型识别结果；save_findings时必填", "additionalProperties": True},
            },
            "required": ["case_dir", "user_confirmed_vision"],
            "additionalProperties": False,
        },
    },
    "openlawyer_deliver_package": {
        "fn": tool_deliver_package,
        "description": "单向隐私还原交付总闸门：YYYYMMDD 文书名_Vn 版本链 + 五类增量联动（提纲必出/台账同步/核图卡/两件套/诉讼文书默认不重写）；本地内存还原真名写出.xlsx/.docx，自动跑三重交付门禁；只回传脱敏状态摘要。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_dir": {"type": "string", "description": "案件工作区绝对路径"},
                "case_type": {"type": "string", "enum": ["criminal", "civil", "labor", "administrative", "nonlitigation"], "description": "决定Excel样式A/B"},
                "excel_data": {"type": "object", "description": "代号版Excel台账数据；不得含真名明文", "additionalProperties": True},
                "documents": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "filename": {"type": "string"},
                            "kind": {"type": "string", "enum": ["markdown", "document", "spec", "template"]},
                            "markdown": {"type": "string"},
                            "spec": {"type": "object"},
                            "template_path": {"type": "string"},
                            "fields": {"type": "object"},
                            "title": {"type": "string"},
                        },
                        "additionalProperties": True,
                    },
                    "description": "代号版文书列表：markdown/spec/template三种",
                },
                "evidence_catalog": {"type": "object", "description": "提交法院证据目录数据；内部弱点会被自动剔除", "additionalProperties": True},
                "layman_data": {"type": "object", "description": "当事人大白话两件套数据", "additionalProperties": True},
                "include_calc_sheet": {"type": "boolean", "description": "样式B是否加挂第9张精算明细表"},
                "outline_markdown": {"type": "string", "description": "案件提纲 Markdown；省略时从 documents 或 L0 总账生成"},
                "update_context": {"type": "object", "description": "V2+ 差异说明数据：new_materials/l1_changes/new_facts/resolved_clues/corrections/strategy_adjustments/pleading_update_hints", "additionalProperties": True},
                "regenerate_pleadings": {"type": "boolean", "description": "显式确认后才重写正式诉讼文书与法院证据目录", "default": False},
                "ingest_mode": {"type": "string", "enum": ["initial", "append"], "default": "initial"},
                "edit_mode": {"type": "string", "enum": ["create", "patch"], "default": "create", "description": "patch 时以 source_file 为基底原位修改并输出新版本"},
                "source_file": {"type": "string", "description": "patch 模式的基底文件名/路径，限定在 03_deliverables_restored/"},
                "patches": {"type": "array", "items": {"type": "object"}, "description": "patch 原子操作数组：set_cell/append_row/highlight_row/highlight_cell/delete_row 或 replace_text/insert_after/set_table_cell/delete_paragraph"},
            },
            "required": ["case_dir"],
            "additionalProperties": False,
        },
    },
    "openlawyer_verify_delivery": {
        "fn": tool_verify_delivery,
        "description": "独立重跑交付三重门禁：零残留代号、法条快照100%命中无旧法、目录1:1对账与PDF页码未越界；返回布尔状态、脱敏错误定位与 red_team_review（供独立短上下文红军复核）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_dir": {"type": "string", "description": "案件工作区绝对路径"},
            },
            "required": ["case_dir"],
            "additionalProperties": False,
        },
    },
}


# ---------------------------------------------------------------------------
# Prompts / Resources
# ---------------------------------------------------------------------------


def _prompts_list() -> Dict[str, Any]:
    return {
        "prompts": [
            {
                "name": "openlawyer_workflow",
                "title": "OpenLawyer 全案种办案流程",
                "description": "强制免责声明、开工8问、L0/L1/L2防迷失、视觉确认、电子数据、法源/类案置顶、版本化命名与全DOCX交付规范。",
                "arguments": [
                    {
                        "name": "case_dir",
                        "description": "案件工作区绝对路径（可选）",
                        "required": False,
                    }
                ],
            }
        ]
    }


def _prompts_get(params: Dict[str, Any]) -> Dict[str, Any]:
    name = str(params.get("name") or "")
    if name != "openlawyer_workflow":
        raise ToolError("未知 prompt：{}".format(name), code="PROMPT_NOT_FOUND")
    return {
        "description": "OpenLawyer 全案种办案流程",
        "messages": [
            {
                "role": "user",
                "content": {"type": "text", "text": WORKFLOW_PROMPT},
            }
        ],
    }


def _excel_spec_markdown(style: str) -> str:
    from .excel_exporter import get_sheets

    lines = [
        "# OpenLawyer Excel 规范（{}）".format("样式 A · 刑事 8 表" if style == "criminal" else "样式 B · 民行劳 8 表"),
        "",
        "页码只保留 `PDF页码｜卷内页码` 两列；明细严格按 `逻辑卷号升序 → PDF起始页码升序` 物理排序。",
        "",
    ]
    for sheet in get_sheets(style):
        lines.append("## {}".format(sheet.get("name")))
        columns = sheet.get("columns") or []
        lines.append("固定列头：`{}`".format("｜".join(str(item) for item in columns)))
        subcolumns = sheet.get("subcolumns") or []
        if subcolumns:
            lines.append("子表列头：`{}`".format("｜".join(str(item) for item in subcolumns)))
        lines.append("")
    return "\n".join(lines)


def _resources_list() -> Dict[str, Any]:
    return {
        "resources": [
            {
                "uri": "litigator://spec/excel-style-a",
                "name": "刑事专用 8 表 Excel 规范",
                "description": "样式A：刑事8表精确列头、冻结窗格与两列页码规则",
                "mimeType": "text/markdown",
            },
            {
                "uri": "litigator://spec/excel-style-b",
                "name": "民行劳通用 8 表 Excel 规范",
                "description": "样式B：民商事/行政/劳动/非诉8表精确列头与可选第9张精算表",
                "mimeType": "text/markdown",
            },
        ]
    }


def _resources_read(params: Dict[str, Any]) -> Dict[str, Any]:
    uri = str(params.get("uri") or "")
    if uri == "litigator://spec/excel-style-a":
        text = _excel_spec_markdown("criminal")
    elif uri == "litigator://spec/excel-style-b":
        text = _excel_spec_markdown("civil")
    else:
        raise ToolError("未知 resource：{}".format(uri), code="RESOURCE_NOT_FOUND")
    return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": text}]}


# ---------------------------------------------------------------------------
# JSON-RPC / MCP server
# ---------------------------------------------------------------------------


class McpServer:
    def __init__(self, stdin: Any, stdout: Any, stderr: Any = None) -> None:
        self._in = getattr(stdin, "buffer", stdin)
        self._out = getattr(stdout, "buffer", stdout)
        self._err = stderr or sys.stderr
        self._framing: Optional[str] = None
        self._initialized = False

    # -- framing --------------------------------------------------------
    def _read_exact(self, length: int) -> bytes:
        chunks = []
        remaining = length
        while remaining > 0:
            data = self._in.read(remaining)
            if not data:
                break
            if isinstance(data, str):
                data = data.encode("utf-8")
            chunks.append(data)
            remaining -= len(data)
        return b"".join(chunks)

    def _read_message(self) -> Optional[bytes]:
        first = self._in.readline()
        while first and not first.strip():
            first = self._in.readline()
        if not first:
            return None
        if isinstance(first, str):
            first = first.encode("utf-8")
        if self._framing is None:
            if first.lstrip().lower().startswith(b"content-length:"):
                self._framing = "content-length"
            else:
                self._framing = "newline"
        if self._framing == "content-length":
            headers = [first]
            while True:
                line = self._in.readline()
                if not line or not line.strip():
                    break
                headers.append(line)
                if len(headers) > 50:
                    raise ToolError("HTTP 帧头过多", code="FRAME_HEADERS")
            length = None
            for header in headers:
                text = header.decode("ascii", errors="ignore").strip()
                if ":" not in text:
                    continue
                key, value = text.split(":", 1)
                if key.strip().lower() == "content-length":
                    try:
                        length = int(value.strip())
                    except ValueError as exc:
                        raise ToolError("Content-Length 非法", code="FRAME_LENGTH") from exc
                    break
            if length is None or length < 0:
                raise ToolError("缺少 Content-Length", code="FRAME_LENGTH")
            return self._read_exact(length)
        return first.strip()

    def _write_message(self, payload: Dict[str, Any]) -> None:
        body = _json_dumps(payload).encode("utf-8")
        if self._framing == "content-length":
            frame = b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body
        else:
            frame = body + b"\n"
        if isinstance(self._out, io.TextIOBase):
            self._out.write(frame.decode("utf-8"))
        else:
            self._out.write(frame)
        self._out.flush()

    # -- dispatch -------------------------------------------------------
    def _error(self, request_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
        error: Dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        return {"jsonrpc": "2.0", "id": request_id, "error": error}

    def _result(self, request_id: Any, result: Any) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _tool_result(self, request_id: Any, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        tool = TOOLS.get(name)
        if tool is None:
            return self._error(request_id, -32602, "未知工具：{}".format(name))
        if not isinstance(arguments, dict):
            arguments = {}
        forbidden = [key for key in ("passphrase", "real_names") if key in arguments]
        if forbidden:
            return self._result(
                request_id,
                {
                    "content": [{"type": "text", "text": _json_dumps({"ok": False, "code": "FORBIDDEN_ARGUMENT", "error": "禁止传入口令或真名清单；本机主密钥与本地词表自动托管。"}, pretty=True)}],
                    "structuredContent": {"ok": False, "code": "FORBIDDEN_ARGUMENT", "error": "禁止传入口令或真名清单；本机主密钥与本地词表自动托管。"},
                    "isError": True,
                },
            )
        case_dir: Optional[Path] = None
        try:
            if arguments.get("case_dir"):
                case_dir = _case_dir(arguments.get("case_dir"))
            with contextlib.redirect_stdout(self._err):
                result = tool["fn"](arguments)
            public_result = dict(result) if isinstance(result, dict) else result
            images = []
            if isinstance(public_result, dict):
                images = public_result.pop("_mcp_image_blocks", []) or []
            text = _json_dumps(public_result, pretty=True)
            content = [{"type": "text", "text": text}]
            if isinstance(images, list):
                content.extend(images)
            return self._result(
                request_id,
                {
                    "content": content,
                    "structuredContent": public_result,
                    "isError": False,
                },
            )
        except ToolError as exc:
            message = str(exc)
            return self._result(
                request_id,
                {
                    "content": [{"type": "text", "text": _json_dumps({"ok": False, "code": exc.code, "error": message}, pretty=True)}],
                    "structuredContent": {"ok": False, "code": exc.code, "error": message},
                    "isError": True,
                },
            )
        except Exception as exc:  # noqa: BLE001
            message = _safe_error(case_dir, exc)
            with contextlib.redirect_stdout(self._err):
                traceback.print_exc(file=self._err)
            return self._result(
                request_id,
                {
                    "content": [{"type": "text", "text": _json_dumps({"ok": False, "code": "INTERNAL_ERROR", "error": message}, pretty=True)}],
                    "structuredContent": {"ok": False, "code": "INTERNAL_ERROR", "error": message},
                    "isError": True,
                },
            )

    def handle(self, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(request, dict):
            return self._error(None, -32600, "Invalid Request")
        request_id = request.get("id")
        method = str(request.get("method") or "")
        params = request.get("params") if isinstance(request.get("params"), dict) else {}
        if not method:
            return self._error(request_id, -32600, "缺少 method")
        try:
            if method == "initialize":
                requested = str(params.get("protocolVersion") or "")
                version = requested if requested in SUPPORTED_PROTOCOLS else PROTOCOL_FALLBACK
                self._initialized = True
                return self._result(
                    request_id,
                    {
                        "protocolVersion": version,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "prompts": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                        },
                        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                        "instructions": "先调用 openlawyer_init_case 展示免责声明；确认后再采集案卷。所有工具参数不得包含口令或真名清单。",
                    },
                )
            if method in ("notifications/initialized", "notifications/cancelled"):
                return None
            if method == "ping":
                return self._result(request_id, {})
            if method == "tools/list":
                return self._result(
                    request_id,
                    {
                        "tools": [
                            {
                                "name": name,
                                "description": spec["description"],
                                "inputSchema": spec["inputSchema"],
                            }
                            for name, spec in TOOLS.items()
                        ]
                    },
                )
            if method == "tools/call":
                return self._tool_result(request_id, str(params.get("name") or ""), params.get("arguments") or {})
            if method == "prompts/list":
                return self._result(request_id, _prompts_list())
            if method == "prompts/get":
                return self._result(request_id, _prompts_get(params))
            if method == "resources/list":
                return self._result(request_id, _resources_list())
            if method == "resources/read":
                return self._result(request_id, _resources_read(params))
            return self._error(request_id, -32601, "Method not found: {}".format(method))
        except ToolError as exc:
            return self._error(request_id, -32602, str(exc), {"code": exc.code})
        except Exception as exc:  # noqa: BLE001
            return self._error(request_id, -32603, "Internal error", {"detail": _safe_error(None, exc)})

    def serve(self) -> None:
        while True:
            raw = self._read_message()
            if raw is None:
                break
            try:
                request = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._write_message(self._error(None, -32700, "Parse error", {"detail": str(exc)}))
                continue
            response = self.handle(request)
            if response is not None:
                self._write_message(response)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """stdio 入口：stdout 只输出 JSON-RPC，底层 print 全部导向 stderr。"""
    args = list(argv or [])
    if any(arg in ("-h", "--help") for arg in args):
        print("openlawyer-mcp：stdio MCP server；无参数启动，等待客户端 JSON-RPC。", file=sys.stderr)
        return 0
    real_stdout = sys.stdout
    real_stderr = sys.stderr
    with contextlib.redirect_stdout(real_stderr):
        server = McpServer(sys.stdin, real_stdout, real_stderr)
        try:
            server.serve()
        except BrokenPipeError:
            return 0
        except KeyboardInterrupt:
            return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
