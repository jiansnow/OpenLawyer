"""Privacy boundary used by the public adapters. No raw mode or identity fallback."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple, Optional

from .masker import MappingVault, Masker, PrivacyGateError, assert_privacy_gate

MASTER_KEY_ENV = "OPENLAWYER_HOME"
MASTER_KEY_PATH_ENV = "OPENLAWYER_MASTER_KEY_PATH"
DEFAULT_MASTER_HOME = "~/.openlawyer"
MASTER_KEY_NAME = ".master_key"
LOCAL_NAMES_FILE = "本地必脱敏名单.txt"
LOCAL_ENTITIES_FILE = "local_entities.json"

class ToolError(RuntimeError):
    """可安全回传的工具错误。"""

    def __init__(self, message: str, *, code: str = "TOOL_ERROR") -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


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
        except OSError as exc:
            raise ToolError("本地名单不可读，停止处理") from exc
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
        except (OSError, json.JSONDecodeError) as exc:
            raise ToolError("本地名单格式异常，停止处理") from exc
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
        "risk_flags": masker.mask_structure(list(page.get("risk_flags") or [])),
        "is_chat_screenshot": bool(page.get("is_chat_screenshot")),
        "screen": page.get("screen"),
        "evidence_type": _infer_evidence_type(filename, text),
        "page_width": page.get("page_width"),
        "page_height": page.get("page_height"),
    }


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


def _public_plan(masker, plan):
    public = _mask_obj(masker, plan)
    public["plan_id"] = plan["plan_id"]
    for key in ("chunks_digest", "inventory_digest"):
        public.pop(key, None)
    for task, raw in zip(public["tasks"], plan["tasks"]):
        task.pop("revision", None)
        task.pop("path", None)
        task["visual_ids"] = raw["visual_ids"]
    for page, raw in zip(public["visual_units"], plan["visual_units"]):
        page["visual_id"] = raw["visual_id"]
    return public


def check_visual_request(mode, arguments):
    if mode == "MODE_A_ZERO_CLOUD_IMAGE":
        raise ToolError("模式 A 禁止把原图交给任何视觉模型；请使用本地人工肉眼核图卡片。", code="MODE_A_VISION_BLOCKED")
    if arguments.get("user_confirmed_vision") is not True:
        raise ToolError("调用视觉模型前必须由用户逐页确认并传 user_confirmed_vision=true。", code="VISION_CONFIRMATION_REQUIRED")


def check_submission(case_dir, reviews, plan, pending, chunks):
    ensure_text_review(reviews)
    if _assert_gate(case_dir)["visual_privacy_mode"] == "MODE_A_ZERO_CLOUD_IMAGE" and (
            not isinstance(reviews, list) or any(not isinstance(r, dict) or r.get("method") != "manual" for r in reviews)):
        raise ToolError("模式 A 仅接受本地人工核图", code="MODE_A_VISION_BLOCKED")
    if not isinstance(reviews,list) or any(not isinstance(r,dict) or
            not isinstance(r.get('visual_id'),str) for r in reviews):
        raise ToolError("核图记录缺逐页编号",code="PAGES_INVALID")
    if plan.get("inventory_digest") and reviews and any(r.get("method")=="confirmed_vision" for r in reviews):
        confirmed = {(r["logical_vol"], r["pdf_page"]) for r in pending
                     if r.get("confirmed") is True}
        # Accept a re-submission for a page whose result was already saved.
        confirmed.update((c["logical_vol"], int(c["pdf_page_range"])) for c in
                         chunks() if c.get("evidence_type") == "视觉核验"
                         and str(c["pdf_page_range"]).isdigit())
        allowed = {v["visual_id"] for v in plan.get("visual_units", [])
                   if (v["logical_vol"], v["pdf_page"]) in confirmed}
        if any(isinstance(r, dict) and r.get("method") == "confirmed_vision"
               and r.get("visual_id") not in allowed for r in reviews):
            raise ToolError("须先取得逐页授权并保存该页核图结果", code="VISION_CONFIRMATION_REQUIRED")


def protect_cells(masker, row, headers):
    """Each cell and header must pass the same case mapping before indexing."""
    from .electronic_records import _row_text
    values = [masker.mask_text(str(v)) for v in row]
    safe_headers = [masker.mask_text(str(v)) for v in headers] if headers else None
    return values, masker.mask_text(_row_text(values, safe_headers))


def model_mode(intake):
    return assert_privacy_gate(intake).get("visual_privacy_mode")


def ensure_text_review(value):
    """Keep transport payloads out of ledgers, including nested inline images."""
    import re
    if isinstance(value,dict):
        for k,v in value.items():
            if str(k).lower() in {"image","base64","image_url","image_bytes","image_data","source_path","file_path"}:
                raise ToolError("仅提交文字观察及坐标", code="TEXT_REVIEW_ONLY")
            ensure_text_review(v)
    elif isinstance(value,list):
        for item in value:
            ensure_text_review(item)
    elif isinstance(value,str) and ("data:image/" in value.lower() or re.search(r"[A-Za-z0-9+/]{256,}",value)):
        raise ToolError("核图记录不得嵌入图像", code="TEXT_REVIEW_ONLY")
