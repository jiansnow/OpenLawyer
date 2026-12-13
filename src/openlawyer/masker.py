# -*- coding: utf-8 -*-
"""模块 2 · 前置隐私防线与特征保留脱敏（``masker.py``）

职责
----
1. **开工第 0 秒强制免责声明**：``assert_privacy_gate()`` 校验
   ``intake.json`` 已明确确认《重要隐私风险告知与免责声明》，并记录三档视觉
   安全模式（A 零原图上云 / B 混合 / C 私有模型直读）；
2. **PBKDF2 加密映射库**：``MappingVault`` 用 ``PBKDF2-HMAC-SHA256`` 派生密钥，
   以 HMAC-SHA256 计数器模式加密整份映射表，落盘 ``.case_secret.lawmap``
   （权限 0600），支持跨批次同实体复用同 6 位代号；
3. **特征保留脱敏**：
   * 身份证 → ``【证7K3M2Q｜男,1988年05月生】``（保留性别与出生年月）；
   * 地址 → ``广东省深圳市南山区【址98D3WQ】``（保留省/市/区县三级管辖要素）；
   * 金额、利率、日期、法条条号一律 **NO_MASK**，严禁打码；
   * 人员、单位、电话、银行账号、车牌与口语昵称（老X/小X/阿X/X哥…）统一代号化；
4. **零残留还原自检**：``restore_text()`` 后必须无任何代号残留，
   ``assert_zero_residue()`` 与 ``roundtrip_check()`` 双重复核，未通过即拒绝交付。

安全约定
--------
* 映射表明文（真名）**绝不出现在日志、异常消息、LLM 上下文或同步盘**；
* 本模块不依赖任何第三方加密库（标准库 ``hmac`` / ``hashlib`` / ``secrets``）；
* 代号字符表为 ``23456789ABCDEFGHJKLMNPQRSTUVWXYZ``（32 进制，剔除易混字符）。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

__all__ = [
    "DISCLAIMER_TEXT",
    "VISUAL_MODES",
    "PrivacyGateError",
    "MaskingError",
    "ResidueError",
    "VaultError",
    "assert_privacy_gate",
    "MappingVault",
    "Masker",
    "CODE_ALPHABET",
    "TYPE_CHARS",
    "TYPE_PERSON",
    "TYPE_ORG",
    "TYPE_ADDRESS",
    "TYPE_ID_CARD",
    "TYPE_PHONE",
    "TYPE_BANK_ACCOUNT",
    "TYPE_DOC_NO",
    "TYPE_EMAIL",
    "TYPE_PLATE",
    "TYPE_OTHER",
    "find_codes",
]

# ---------------------------------------------------------------------------
# 免责声明与三档视觉模式（原文照录，不得改写）
# ---------------------------------------------------------------------------

DISCLAIMER_TEXT = """【重要隐私风险告知与免责声明】
1. 视觉模型直读原图风险：若本案包含微信原始截图、辨认笔录照片页、手写签名捺印、公章骑缝章或现场照片等需调用云端多模态视觉模型识别的材料，云端视觉模型将直接看到未经脱敏的原始图像（包含真实人脸、姓名、证件号、账号、印章全称及案卷原文）。
2. 本地文本脱敏客观局限：本地脱敏虽可替换绝大部分常规实体，但受限于生僻姓名、未提前报备的绰号/简称及扫描件 OCR 形近字误差，仍可能存在少量敏感信息未能 100% 拦截。
3. 高敏与刑事案卷建议：依法不公开审理案件、未成年人案件、商业秘密及涉密材料严禁将原图上传公有云；处理敏感刑事卷宗强烈建议选择「模式 A：零原图上云（本机离线 OCR + 本地人工核图卡片）」。
4. 非执业代理与命名合规声明：「OpenLawyer · 数字律师」仅为开源法律文档整理与证据总账 AI 辅助引擎的技术项目代号，并非律师事务所或持有律师执业证书的执业律师，绝不以律师名义对外承接业务或提供收费法律服务；本工具产出仅供执业律师快速校对案件事实或供当事人本人自助梳理参考，提交司法机关前请务必人工逐项复核。"""

VISUAL_MODES: Dict[str, Dict[str, Any]] = {
    "MODE_A_ZERO_CLOUD_IMAGE": {
        "key": "MODE_A_ZERO_CLOUD_IMAGE",
        "label": "模式 A：零原图上云",
        "short": "A",
        "allow_cloud_vision": False,
        "allow_original_image_upload": False,
        "require_local_ocr": True,
        "require_manual_visual_card": True,
        "description": "严禁上传任何原图；扫描件与微信流水一律走本机离线 OCR + 本地文本脱敏；"
                       "辨认照片同质性、公章压字、手写涂改等纯视觉核验点，生成《本地人工肉眼核图卡片》"
                       "请用户勾选回复，原图 100% 不出本机。刑事案卷与高敏材料默认推荐。",
    },
    "MODE_B_HYBRID": {
        "key": "MODE_B_HYBRID",
        "label": "模式 B：混合均衡",
        "short": "B",
        "allow_cloud_vision": True,
        "allow_original_image_upload": True,
        "require_local_ocr": True,
        "require_manual_visual_card": False,
        "description": "常规页走本地离线 OCR 脱敏；仅疑难截图/手写签章单页在用户逐页知情同意下送视觉模型。",
    },
    "MODE_C_PRIVATE_DIRECT": {
        "key": "MODE_C_PRIVATE_DIRECT",
        "label": "模式 C：私有模型/公开材料直读",
        "short": "C",
        "allow_cloud_vision": True,
        "allow_original_image_upload": True,
        "require_local_ocr": False,
        "require_manual_visual_card": False,
        "description": "仅限内网私有化模型或已公开裁判文书；严禁用于公有云上的未公开案卷。",
    },
}

CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # 32 进制，无 0/1/I/O
CODE_LENGTH = 6

TYPE_PERSON = "person"
TYPE_ORG = "org"
TYPE_ADDRESS = "address"
TYPE_ID_CARD = "id_card"
TYPE_PHONE = "phone"
TYPE_BANK_ACCOUNT = "bank_account"       # 银行卡/支付账号/微信号
TYPE_DOC_NO = "doc_no"                   # 案号/文号
TYPE_EMAIL = "email"                     # 电子邮箱
TYPE_ACCOUNT = TYPE_BANK_ACCOUNT         # 兼容旧调用名，类型字已改为「账」
TYPE_PLATE = "plate"
TYPE_OTHER = "other"

TYPE_CHARS: Dict[str, str] = {
    TYPE_PERSON: "人",
    TYPE_ORG: "单",
    TYPE_ADDRESS: "址",
    TYPE_ID_CARD: "证",
    TYPE_PHONE: "电",
    TYPE_BANK_ACCOUNT: "账",
    TYPE_DOC_NO: "号",
    TYPE_EMAIL: "邮",
    TYPE_PLATE: "车",
    TYPE_OTHER: "代",
}
CHAR_TYPES: Dict[str, str] = {value: key for key, value in TYPE_CHARS.items()}

_CODE_RE = re.compile(r"【([人单址证电账号车邮代])([2-9A-HJ-NP-Z]{6})(?:｜([^】]*))?】")

_VAULT_MAGIC = b"OLITMAP1\n"
_VAULT_VERSION = 1
PBKDF2_ITERATIONS = 200_000
SALT_BYTES = 16
NONCE_BYTES = 16
TAG_BYTES = 32


class MaskingError(RuntimeError):
    """脱敏流程的可预期错误。"""


class VaultError(MaskingError):
    """映射库打开/解密/保存失败。"""


class PrivacyGateError(MaskingError):
    """未确认前置免责声明或视觉模式非法。"""

    def __init__(self, message: str, *, code: str = "PRIVACY_GATE", details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


class ResidueError(MaskingError):
    """还原后仍发现代号残留。"""


# ---------------------------------------------------------------------------
# 前置门禁
# ---------------------------------------------------------------------------


def assert_privacy_gate(intake: Any) -> Dict[str, Any]:
    """校验开工前置条件并返回规范化门禁记录。

    ``intake`` 可以是 ``intake.json`` 的路径，也可以是已加载的字典。必须满足：

    * ``privacy_disclaimer_acknowledged is True``（布尔真值，字符串 "true" 不算）；
    * ``visual_privacy_mode`` 属于三档枚举之一。

    任一不满足即抛 :class:`PrivacyGateError`，CLI 必须在读取任何案卷前调用。
    """
    if isinstance(intake, (str, os.PathLike)):
        path = Path(intake)
        if not path.exists():
            raise PrivacyGateError(
                "找不到开工记录 {}：必须先展示《重要隐私风险告知与免责声明》并取得用户确认。".format(path),
                code="INTAKE_MISSING",
            )
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise PrivacyGateError("开工记录无法读取: {}".format(exc), code="INTAKE_UNREADABLE") from exc
    elif isinstance(intake, dict):
        payload = intake
    else:
        raise PrivacyGateError("intake 必须是 dict 或 intake.json 路径", code="INTAKE_TYPE")

    acknowledged = payload.get("privacy_disclaimer_acknowledged")
    if acknowledged is not True:
        raise PrivacyGateError(
            "未确认《重要隐私风险告知与免责声明》。无论是否脱敏、是否使用视觉模型，"
            "都必须先向用户完整展示声明并取得明确确认（privacy_disclaimer_acknowledged=true）。",
            code="DISCLAIMER_NOT_ACKNOWLEDGED",
            details={"received": acknowledged},
        )

    mode = payload.get("visual_privacy_mode")
    if mode not in VISUAL_MODES:
        raise PrivacyGateError(
            "视觉安全模式非法或未选择：{}。必须是 {} 之一。".format(
                mode, " / ".join(VISUAL_MODES.keys())
            ),
            code="VISUAL_MODE_INVALID",
            details={"received": mode, "allowed": list(VISUAL_MODES.keys())},
        )

    mode_info = VISUAL_MODES[mode]
    return {
        "schema": "openlawyer.privacy_gate.v1",
        "checked_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "privacy_disclaimer_acknowledged": True,
        "acknowledged_at": payload.get("privacy_disclaimer_acknowledged_at"),
        "visual_privacy_mode": mode,
        "visual_privacy_mode_label": mode_info["label"],
        "allow_cloud_vision": mode_info["allow_cloud_vision"],
        "allow_original_image_upload": mode_info["allow_original_image_upload"],
        "require_local_ocr": mode_info["require_local_ocr"],
        "require_manual_visual_card": mode_info["require_manual_visual_card"],
        "disclaimer_text": DISCLAIMER_TEXT,
        "note": "门禁记录只证明用户已确认，不改变此后每次上传前的逐页知情同意要求。",
    }


# ---------------------------------------------------------------------------
# 加密映射库
# ---------------------------------------------------------------------------


def _random_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def _derive_key(passphrase: str, salt: bytes, iterations: int = PBKDF2_ITERATIONS) -> bytes:
    if not passphrase:
        raise VaultError("映射库密码不能为空")
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, iterations, dklen=32)


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    chunks = bytearray()
    counter = 0
    while len(chunks) < length:
        block = hmac.new(key, nonce + counter.to_bytes(8, "big") + b"/stream", hashlib.sha256).digest()
        chunks.extend(block)
        counter += 1
    return bytes(chunks[:length])


def _seal(key: bytes, plaintext: bytes) -> Tuple[bytes, bytes, bytes]:
    nonce = secrets.token_bytes(NONCE_BYTES)
    stream = _keystream(key, nonce, len(plaintext))
    ciphertext = bytes(left ^ right for left, right in zip(plaintext, stream))
    tag = hmac.new(key, nonce + ciphertext + b"/tag", hashlib.sha256).digest()
    return nonce, ciphertext, tag


def _open(key: bytes, nonce: bytes, ciphertext: bytes, tag: bytes) -> bytes:
    expected = hmac.new(key, nonce + ciphertext + b"/tag", hashlib.sha256).digest()
    if not hmac.compare_digest(expected, tag):
        raise VaultError("映射库校验失败：密码错误或文件被篡改")
    stream = _keystream(key, nonce, len(ciphertext))
    return bytes(left ^ right for left, right in zip(ciphertext, stream))


class MappingVault:
    """本地加密代号映射库（``.case_secret.lawmap``）。

    典型用法::

        vault = MappingVault.create("case/.case_secret.lawmap", "本机口令")
        code = vault.code_for("张三", "person")
        plain = vault.plain_for(code)
        vault.save()

    * 密码只存在于内存；文件头含随机 salt，PBKDF2 每次新派生密钥；
    * 同一 ``(类型, 明文)`` 永远得到同一代号，跨批次稳定；
    * 每次新增实体后自动保存（``auto_save=True``），避免中途崩溃丢映射。
    """

    def __init__(
        self,
        path: os.PathLike,
        *,
        passphrase: Optional[str] = None,
        auto_save: bool = True,
        iterations: int = PBKDF2_ITERATIONS,
    ):
        self.path = Path(path)
        self.auto_save = auto_save
        self.iterations = int(iterations)
        if self.iterations < 1_000:
            raise VaultError("PBKDF2 迭代次数过低（{}），至少 1000".format(self.iterations))
        self._passphrase: Optional[str] = None
        self._key: Optional[bytes] = None
        self._salt: Optional[bytes] = None
        self._data: Dict[str, Any] = self._empty_payload()
        self._index: Dict[str, str] = {}
        self._unlocked = False
        if passphrase is not None:
            if self.path.exists():
                self.unlock(passphrase)
            else:
                self.create(passphrase)

    # -- 构造 -------------------------------------------------------------
    @staticmethod
    def _empty_payload() -> Dict[str, Any]:
        now = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
        return {
            "schema": "openlawyer.lawmap.v1",
            "version": _VAULT_VERSION,
            "created": now,
            "updated": now,
            "entries": {},
            "index": {},
        }

    @classmethod
    def create(
        cls,
        path: os.PathLike,
        passphrase: str,
        *,
        iterations: int = PBKDF2_ITERATIONS,
        auto_save: bool = True,
    ) -> "MappingVault":
        target = Path(path)
        if target.exists():
            raise VaultError("映射库已存在，拒绝覆盖：{}（如需换密码请用 change_passphrase）".format(target))
        vault = cls(target, auto_save=auto_save, iterations=iterations)
        vault._passphrase = passphrase
        vault._salt = secrets.token_bytes(SALT_BYTES)
        vault._key = _derive_key(passphrase, vault._salt, iterations)
        vault._data = cls._empty_payload()
        vault._index = {}
        vault._unlocked = True
        vault.save()
        return vault

    @classmethod
    def open(cls, path: os.PathLike, passphrase: str, *, auto_save: bool = True) -> "MappingVault":
        vault = cls(path, auto_save=auto_save)
        vault.unlock(passphrase)
        return vault

    # -- 解锁 / 保存 -------------------------------------------------------
    def unlock(self, passphrase: str) -> None:
        if not self.path.exists():
            raise VaultError("映射库不存在: {}".format(self.path))
        raw = self.path.read_bytes()
        if not raw.startswith(_VAULT_MAGIC):
            raise VaultError("不是合法的 .lawmap 映射库文件")
        offset = len(_VAULT_MAGIC)
        stored_iterations = struct.unpack(">I", raw[offset:offset + 4])[0] if len(raw) >= offset + 4 else 0
        if 1_000 <= stored_iterations <= 5_000_000:
            iterations = stored_iterations
            offset += 4
        else:  # 兼容旧版无迭代次数字段的文件
            iterations = self.iterations
        if len(raw) < offset + SALT_BYTES + NONCE_BYTES + TAG_BYTES:
            raise VaultError("映射库文件过短，疑似损坏")
        salt = raw[offset:offset + SALT_BYTES]
        offset += SALT_BYTES
        nonce = raw[offset:offset + NONCE_BYTES]
        offset += NONCE_BYTES
        tag = raw[offset:offset + TAG_BYTES]
        offset += TAG_BYTES
        key = _derive_key(passphrase, salt, iterations)
        plaintext = _open(key, nonce, raw[offset:], tag)
        try:
            payload = json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VaultError("映射库解密后不是合法 JSON") from exc
        self.iterations = iterations
        self._passphrase = passphrase
        self._key = key
        self._salt = salt
        self._data = payload
        self._index = dict(payload.get("index") or {})
        self._unlocked = True

    def lock(self) -> None:
        self._passphrase = None
        self._key = None
        self._unlocked = False
        self._data = self._empty_payload()
        self._index = {}

    @property
    def unlocked(self) -> bool:
        return self._unlocked

    def _require_unlocked(self) -> None:
        if not self._unlocked or self._key is None:
            raise VaultError("映射库尚未解锁：请先提供密码")

    def save(self) -> None:
        self._require_unlocked()
        self._data["updated"] = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
        payload = dict(self._data)
        payload["index"] = self._index
        plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        nonce, ciphertext, tag = _seal(self._key, plaintext)
        blob = _VAULT_MAGIC + struct.pack(">I", int(self.iterations)) + self._salt + nonce + tag + ciphertext
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        temp_path.write_bytes(blob)
        try:
            os.chmod(temp_path, 0o600)
        except OSError:
            pass
        os.replace(temp_path, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def change_passphrase(self, new_passphrase: str) -> None:
        self._require_unlocked()
        self._passphrase = new_passphrase
        self._salt = secrets.token_bytes(SALT_BYTES)
        self._key = _derive_key(new_passphrase, self._salt, self.iterations)
        self.save()

    # -- 查询与创建 -------------------------------------------------------
    @staticmethod
    def _index_key(type_: str, plain: str) -> str:
        return "{}\u0000{}".format(type_, plain)

    def code_for(self, plain: str, type_: str = TYPE_PERSON, meta: Optional[Dict[str, Any]] = None) -> str:
        """取得（或创建）实体代号；同实体跨批次稳定。"""
        self._require_unlocked()
        plain = str(plain)
        if type_ not in TYPE_CHARS:
            raise MaskingError("未知实体类型: {}".format(type_))
        if not plain:
            raise MaskingError("不能为空实体创建代号")
        key = self._index_key(type_, plain)
        existing = self._index.get(key) or self._find_code_by_plain(plain, type_)
        if existing:
            entry = self._data["entries"].get(existing)
            if entry is not None and meta:
                current_meta = dict(entry.get("meta") or {})
                merged = dict(current_meta)
                merged.update({k: v for k, v in meta.items() if v is not None})
                if merged != current_meta:
                    entry["meta"] = merged
                    if self.auto_save:
                        self.save()
            return existing
        code = _random_code()
        while code in self._data["entries"]:
            code = _random_code()
        now = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
        self._data["entries"][code] = {
            "t": type_,
            "p": plain,
            "m": dict(meta or {}),
            "created": now,
        }
        self._index[key] = code
        if self.auto_save:
            self.save()
        return code

    def _find_code_by_plain(self, plain: str, type_: str) -> Optional[str]:
        for code, entry in self._data["entries"].items():
            if entry.get("t") == type_ and entry.get("p") == plain:
                self._index[self._index_key(type_, plain)] = code
                return code
        return None

    def has_plain(self, plain: str, type_: Optional[str] = None) -> bool:
        self._require_unlocked()
        for entry in self._data["entries"].values():
            if entry.get("p") != plain:
                continue
            if type_ is None or entry.get("t") == type_:
                return True
        return False

    def plain_for(self, code: str) -> str:
        self._require_unlocked()
        entry = self._data["entries"].get(code)
        if entry is None:
            raise VaultError("映射库中没有代号 {}".format(code))
        return str(entry.get("p") or "")

    def meta_for(self, code: str) -> Dict[str, Any]:
        self._require_unlocked()
        entry = self._data["entries"].get(code) or {}
        return dict(entry.get("m") or {})

    def entry_for(self, code: str) -> Dict[str, Any]:
        self._require_unlocked()
        entry = self._data["entries"].get(code)
        if entry is None:
            raise VaultError("映射库中没有代号 {}".format(code))
        return {
            "code": code,
            "type": entry.get("t"),
            "type_char": TYPE_CHARS.get(entry.get("t"), "代"),
            "plain": entry.get("p"),
            "meta": dict(entry.get("m") or {}),
            "created": entry.get("created"),
        }

    def iter_entries(self) -> Iterable[Dict[str, Any]]:
        self._require_unlocked()
        for code in sorted(self._data["entries"].keys()):
            yield self.entry_for(code)

    def stats(self) -> Dict[str, Any]:
        self._require_unlocked()
        counts: Dict[str, int] = {}
        for entry in self._data["entries"].values():
            counts[entry.get("t", "other")] = counts.get(entry.get("t", "other"), 0) + 1
        return {
            "total": len(self._data["entries"]),
            "by_type": counts,
            "created": self._data.get("created"),
            "updated": self._data.get("updated"),
            "path": str(self.path),
        }

    def merge_from(self, other: "MappingVault") -> int:
        """把另一个已解锁映射库的条目并入本库（同实体复用代号）。"""
        self._require_unlocked()
        other._require_unlocked()
        added = 0
        for entry in other.iter_entries():
            plain, type_ = entry["plain"], entry["type"]
            if self.has_plain(plain, type_):
                continue
            code = self.code_for(plain, type_, entry.get("meta"))
            added += 1 if code else 0
        if self.auto_save and added:
            self.save()
        return added


# ---------------------------------------------------------------------------
# 脱敏正则与词表
# ---------------------------------------------------------------------------

# NO_MASK：金额/利率/日期/条号/案号/比例不得打码
_NO_MASK_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r"(?<!\d)\d{4}\s*[-/年.]\s*\d{1,2}\s*[-/月.]\s*\d{1,2}\s*日?"),
    re.compile(r"(?<!\d)\d+(?:,\d{3})*(?:\.\d+)?\s*(?:亿元|万元|元|亿|万|%|％|‰|个基点)"),
    re.compile(r"(?<!\d)\d+(?:\.\d+)?\s*(?:倍|成)"),
    re.compile(r"第[零〇一二三四五六七八九十百千两0-9]+条(?:之[一二三四五六七八九十])?"),
    re.compile(r"(?<!\d)\d+(?:\.\d+)?\s*个?月"),
)

_ID18_RE = re.compile(r"(?<!\d)([1-9]\d{5})(\d{4})(\d{2})(\d{2})(\d{3})([\dXx])(?!\d)")
_ID15_RE = re.compile(r"(?<!\d)([1-9]\d{5})(\d{2})(\d{2})(\d{2})(\d{3})(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
_EMAIL_RE = re.compile(r"(?<![\w.+-])([\w.+-]+@[\w-]+(?:\.[\w-]+)+)(?![\w.-])")
_DOC_NO_RE = re.compile(
    r"(?:[（(]\d{4}[）)]|[\u4e00-\u9fa5]{1,16}[〔\[\u3014]\d{4}[〕\]\u3015])"
    r"\s*[\u4e00-\u9fa5A-Za-z0-9]{1,24}号"
    r"|[\u4e00-\u9fa5]{1,16}\d{4}年第\d{1,8}号"
)
_MOBILE_WITH_SEP_RE = re.compile(r"(?<!\d)(1[3-9]\d)[\s-]?(\d{4})[\s-]?(\d{4})(?!\d)")
_ACCOUNT_RE = re.compile(r"(?<!\d)(\d{16,19})(?!\d)")
_PLATE_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"([京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼使领][A-Z][A-Z0-9]{5,6})"
    r"(?![A-Za-z0-9])"
)

_ADDRESS_RE = re.compile(
    r"(?:(?P<prov>[\u4e00-\u9fa5]{2,8}?(?:省|自治区|特别行政区)))?"
    r"(?:(?P<city>[\u4e00-\u9fa5]{2,8}?(?:市|自治州|地区|盟)))?"
    r"(?:(?P<dist>[\u4e00-\u9fa5]{1,8}?(?:区|县|旗)))?"
    r"(?P<detail>[\u4e00-\u9fa50-9A-Za-z\-]{2,30}?(?:小区|单元|大道|路|街|巷|弄|村|庄|组|镇|乡|号|栋|幢|室|楼|苑|园)"
    r"[\u4e00-\u9fa50-9A-Za-z\-]{0,20})"
)

_GENERIC_ORG_RE = re.compile(
    r"[\u4e00-\u9fa5]{2,20}?(?:股份有限公司|有限责任公司|有限公司|集团|银行|支行|分行|信用社|"
    r"律师事务所|法律服务所|会计师事务所|医院|卫生院|学校|幼儿园|工厂|合作社|研究院|协会|商会)"
)

# 口语昵称词表：前缀（老/小/阿/大/二）+ 姓氏，或 姓氏 + 后缀（哥/姐/叔/姨/总/老板…）
COLLOQUIAL_PREFIXES = ("老", "小", "阿", "大", "二")
COLLOQUIAL_SUFFIXES = ("哥", "姐", "叔", "姨", "爷", "奶", "总", "老板", "师傅", "师父", "主任", "局长", "所长", "队长")

_PLACEHOLDER_RE = re.compile(r"\x00OLM(\d+)\x00")


def _plausible_birth(year: str, month: str, day: str) -> bool:
    """身份证出生段合理性校验，避免把 18 位银行账号误判为身份证。"""
    try:
        year_i, month_i, day_i = int(year), int(month), int(day)
    except (TypeError, ValueError):
        return False
    if not (1900 <= year_i <= 2100):
        return False
    if not (1 <= month_i <= 12):
        return False
    if not (1 <= day_i <= 31):
        return False
    return True


def find_codes(text: str) -> List[Dict[str, Any]]:
    """扫描文本中的代号模式，返回 ``{raw, code, type_char, type, note}`` 列表。"""
    found: List[Dict[str, Any]] = []
    if not text:
        return found
    for match in _CODE_RE.finditer(text):
        type_char, code, note = match.group(1), match.group(2), match.group(3)
        found.append(
            {
                "raw": match.group(0),
                "code": code,
                "type_char": type_char,
                "type": CHAR_TYPES.get(type_char, "other"),
                "note": note or "",
                "position": match.start(),
            }
        )
    return found


# ---------------------------------------------------------------------------
# 脱敏器
# ---------------------------------------------------------------------------


class Masker:
    """特征保留型脱敏器。

    :param vault: 已解锁的 :class:`MappingVault`
    :param persons_table: 《人员一表通》，用于人员/单位/口语昵称的精确替换
    :param extra_names: 额外需脱敏的人名/单位名（例如微信备注名、绰号）
    :param mask_generic_orgs: 是否对未登记但带"有限公司/银行/医院"等后缀的单位做泛化脱敏
    """

    def __init__(
        self,
        vault: MappingVault,
        *,
        persons_table: Optional[Sequence[Any]] = None,
        extra_names: Optional[Sequence[str]] = None,
        mask_generic_orgs: bool = False,
    ):
        if not isinstance(vault, MappingVault):
            raise MaskingError("Masker 需要已解锁的 MappingVault")
        if not vault.unlocked:
            raise MaskingError("映射库尚未解锁")
        self.vault = vault
        self.persons_table = persons_table
        self.extra_names = [name for name in (extra_names or []) if name]
        self.mask_generic_orgs = mask_generic_orgs
        self._person_names, self._org_names, self._surnames, self._alias_map = self._collect_names(
            persons_table, self.extra_names
        )
        self._person_re = self._build_alternation(self._person_names)
        self._org_re = self._build_alternation(self._org_names)
        self.stats: Dict[str, int] = {
            "persons": 0,
            "orgs": 0,
            "addresses": 0,
            "id_cards": 0,
            "phones": 0,
            "accounts": 0,
            "doc_nos": 0,
            "emails": 0,
            "plates": 0,
            "colloquial": 0,
        }

    # -- 词表 -------------------------------------------------------------
    @staticmethod
    def _collect_names(
        persons_table: Optional[Sequence[Any]], extra_names: Sequence[str]
    ) -> Tuple[List[str], List[str], set, Dict[str, str]]:
        persons: List[str] = []
        orgs: List[str] = []
        surnames: set = set()
        alias_map: Dict[str, str] = {}

        def add_person(name: str, canonical: Optional[str] = None) -> None:
            name = (name or "").strip()
            if len(name) >= 2 and name not in persons:
                persons.append(name)
                if canonical is None:
                    surnames.add(name[0])
            if canonical and name and name != canonical:
                alias_map[name] = canonical

        def add_org(name: str) -> None:
            name = (name or "").strip()
            if len(name) >= 3 and name not in orgs:
                orgs.append(name)

        if isinstance(persons_table, dict):
            for name, value in persons_table.items():
                if isinstance(value, dict):
                    kind = value.get("type") or value.get("类别") or "person"
                    aliases = value.get("aliases") or value.get("alias") or value.get("绰号") or []
                    if isinstance(aliases, str):
                        aliases = [aliases]
                    if kind in ("org", "company", "单位", "公司"):
                        add_org(str(name))
                        for alias in aliases:
                            add_org(str(alias))
                    else:
                        add_person(str(name))
                        for alias in aliases:
                            add_person(str(alias), str(name))
                else:
                    add_person(str(name))
                    if isinstance(value, (list, tuple, set)):
                        for alias in value:
                            add_person(str(alias), str(name))
        elif persons_table:
            for item in persons_table:
                if isinstance(item, str):
                    add_person(item)
                elif isinstance(item, dict):
                    name = item.get("name") or item.get("姓名") or ""
                    kind = item.get("type") or item.get("类别") or "person"
                    aliases = item.get("aliases") or item.get("alias") or item.get("绰号") or []
                    if isinstance(aliases, str):
                        aliases = [aliases]
                    if kind in ("org", "company", "单位", "公司"):
                        add_org(str(name))
                        for alias in aliases:
                            add_org(str(alias))
                    else:
                        add_person(str(name))
                        for alias in aliases:
                            add_person(str(alias), str(name))

        for name in extra_names:
            add_person(name)
        persons.sort(key=len, reverse=True)
        orgs.sort(key=len, reverse=True)
        return persons, orgs, surnames, alias_map

    @staticmethod
    def _build_alternation(names: Sequence[str]) -> Optional[re.Pattern]:
        if not names:
            return None
        escaped = [re.escape(name) for name in sorted(set(names), key=len, reverse=True)]
        return re.compile("|".join(escaped))

    # -- 代号格式 ---------------------------------------------------------
    @staticmethod
    def format_code(code: str, type_: str, note: str = "") -> str:
        char = TYPE_CHARS.get(type_, "代")
        if note:
            return "【{}{}｜{}】".format(char, code, note)
        return "【{}{}】".format(char, code)

    # -- 主流程 -----------------------------------------------------------
    def mask_text(self, text: str) -> str:
        """脱敏整段文本；金额/日期/利率/条号保持不变。"""
        if not text:
            return ""
        placeholders: List[str] = []

        def protect_span(value: str) -> str:
            placeholders.append(value)
            return "\x00OLM{}\x00".format(len(placeholders) - 1)

        def protect(match: re.Match) -> str:
            return protect_span(match.group(0))

        working = text
        for pattern in _NO_MASK_PATTERNS:
            working = pattern.sub(protect, working)

        working = self._mask_id_cards(working)
        working = self._mask_phones(working)
        working = self._mask_emails(working)
        working = self._mask_doc_numbers(working)
        working = self._mask_accounts(working)
        working = self._mask_addresses(working, protect_span)
        working = self._mask_plates(working)
        working = self._mask_orgs(working)
        working = self._mask_persons(working)
        working = self._mask_colloquial(working)

        def unprotect(match: re.Match) -> str:
            index = int(match.group(1))
            return placeholders[index] if index < len(placeholders) else match.group(0)

        return _PLACEHOLDER_RE.sub(unprotect, working)

    def mask_structure(self, obj: Any) -> Any:
        """递归脱敏 dict / list / tuple / str 中的字符串值（不脱敏键名）。"""
        if isinstance(obj, str):
            return self.mask_text(obj)
        if isinstance(obj, dict):
            return {key: self.mask_structure(value) for key, value in obj.items()}
        if isinstance(obj, list):
            return [self.mask_structure(item) for item in obj]
        if isinstance(obj, tuple):
            return tuple(self.mask_structure(item) for item in obj)
        return obj

    # -- 分类脱敏 ---------------------------------------------------------
    def _mask_id_cards(self, text: str) -> str:
        def replace18(match: re.Match) -> str:
            region, year, month, day, seq, check_digit = match.groups()
            full = match.group(0)
            if not _plausible_birth(year, month, day):
                return full
            gender = "男" if int(seq[-1]) % 2 == 1 else "女"
            note = "{},{}年{}月生".format(gender, year, month)
            code = self.vault.code_for(full, TYPE_ID_CARD, {"gender": gender, "birth": "{}-{}-{}".format(year, month, day)})
            self.stats["id_cards"] += 1
            return self.format_code(code, TYPE_ID_CARD, note)

        def replace15(match: re.Match) -> str:
            region, year2, month, day, _seq = match.groups()
            full = match.group(0)
            year = "19" + year2
            if not _plausible_birth(year, month, day):
                return full
            seq = full[-1]
            gender = "男" if int(seq) % 2 == 1 else "女"
            note = "{},{}年{}月生".format(gender, year, month)
            code = self.vault.code_for(full, TYPE_ID_CARD, {"gender": gender, "birth": "{}-{}-{}".format(year, month, day)})
            self.stats["id_cards"] += 1
            return self.format_code(code, TYPE_ID_CARD, note)

        text = _ID18_RE.sub(replace18, text)
        text = _ID15_RE.sub(replace15, text)
        return text

    def _mask_phones(self, text: str) -> str:
        def replace(match: re.Match) -> str:
            full = match.group(0)
            digits = re.sub(r"\D", "", full)
            code = self.vault.code_for(digits, TYPE_PHONE)
            self.stats["phones"] += 1
            return self.format_code(code, TYPE_PHONE)

        text = _MOBILE_WITH_SEP_RE.sub(replace, text)
        text = _PHONE_RE.sub(replace, text)
        return text

    def _mask_accounts(self, text: str) -> str:
        def replace(match: re.Match) -> str:
            digits = match.group(1)
            if digits.startswith("1") and len(digits) == 11:
                return match.group(0)
            code = self.vault.code_for(digits, TYPE_BANK_ACCOUNT)
            self.stats["accounts"] += 1
            return self.format_code(code, TYPE_BANK_ACCOUNT)

        return _ACCOUNT_RE.sub(replace, text)

    def _mask_emails(self, text: str) -> str:
        def replace(match: re.Match) -> str:
            email = match.group(1)
            code = self.vault.code_for(email, TYPE_EMAIL)
            self.stats["emails"] += 1
            return self.format_code(code, TYPE_EMAIL)

        return _EMAIL_RE.sub(replace, text)

    def _mask_doc_numbers(self, text: str) -> str:
        def replace(match: re.Match) -> str:
            doc_no = match.group(0)
            code = self.vault.code_for(doc_no, TYPE_DOC_NO)
            self.stats["doc_nos"] += 1
            return self.format_code(code, TYPE_DOC_NO)

        return _DOC_NO_RE.sub(replace, text)

    def _mask_plates(self, text: str) -> str:
        def replace(match: re.Match) -> str:
            plate = match.group(0)
            code = self.vault.code_for(plate, TYPE_PLATE)
            self.stats["plates"] += 1
            return self.format_code(code, TYPE_PLATE)

        return _PLATE_RE.sub(replace, text)

    def _mask_addresses(self, text: str, protect_span: Optional[Any] = None) -> str:
        def replace(match: re.Match) -> str:
            prov = match.group("prov") or ""
            city = match.group("city") or ""
            dist = match.group("dist") or ""
            detail = match.group("detail") or ""
            if not (prov or city or dist):
                return match.group(0)
            if not detail or len(detail) < 2:
                return match.group(0)
            if not re.search(
                r"[0-9]|小区|单元|大道|路|街|巷|弄|村|庄|组|镇|乡|号|栋|幢|室|楼|苑|园", detail
            ):
                return match.group(0)
            code = self.vault.code_for(detail, TYPE_ADDRESS, {"province": prov, "city": city, "district": dist})
            self.stats["addresses"] += 1
            admin = "{}{}{}".format(prov, city, dist)
            if protect_span is not None:
                admin = protect_span(admin)
            return "{}{}".format(admin, self.format_code(code, TYPE_ADDRESS))

        return _ADDRESS_RE.sub(replace, text)

    def _mask_orgs(self, text: str) -> str:
        def replace_registered(match: re.Match) -> str:
            name = match.group(0)
            self.stats["orgs"] += 1
            return self.format_code(self.vault.code_for(name, TYPE_ORG), TYPE_ORG)

        if self._org_re is not None:
            text = self._org_re.sub(replace_registered, text)
        if self.mask_generic_orgs:
            def generic(match: re.Match) -> str:
                name = match.group(0)
                if find_codes(name):
                    return name
                self.stats["orgs"] += 1
                return self.format_code(self.vault.code_for(name, TYPE_ORG), TYPE_ORG)
            text = _GENERIC_ORG_RE.sub(generic, text)
        return text

    def _mask_persons(self, text: str) -> str:
        if self._person_re is None:
            return text

        def replace(match: re.Match) -> str:
            name = match.group(0)
            meta = {"alias_of": self._alias_map[name]} if name in self._alias_map else None
            code = self.vault.code_for(name, TYPE_PERSON, meta)
            self.stats["persons"] += 1
            return self.format_code(code, TYPE_PERSON)

        return self._person_re.sub(replace, text)

    def _mask_colloquial(self, text: str) -> str:
        if not self._surnames:
            return text
        surnames = "".join(sorted(self._surnames))

        prefix_re = re.compile(r"(?:{})([{}])".format("".join(COLLOQUIAL_PREFIXES), re.escape(surnames)))
        suffix_re = re.compile(r"([{}])(?:{})".format(re.escape(surnames), "|".join(sorted(COLLOQUIAL_SUFFIXES, key=len, reverse=True))))

        def replace_prefix(match: re.Match) -> str:
            term = match.group(0)
            code = self.vault.code_for(term, TYPE_PERSON, {"colloquial": True})
            self.stats["colloquial"] += 1
            return self.format_code(code, TYPE_PERSON)

        def replace_suffix(match: re.Match) -> str:
            term = match.group(0)
            code = self.vault.code_for(term, TYPE_PERSON, {"colloquial": True})
            self.stats["colloquial"] += 1
            return self.format_code(code, TYPE_PERSON)

        text = prefix_re.sub(replace_prefix, text)
        text = suffix_re.sub(replace_suffix, text)
        return text

    # -- 还原 -------------------------------------------------------------
    def canonicalize_query(self, text: str) -> str:
        """把查询里的绰号/别名替换为正名，再交给 mask_text。

        仅用于查询侧；正常正文脱敏仍保留别名独立代号，保证 restore(mask(x)) == x。
        """
        value = str(text or "")
        for alias, canonical in sorted(self._alias_map.items(), key=lambda item: len(item[0]), reverse=True):
            if alias and alias in value:
                value = value.replace(alias, canonical)
        return value

    def mask_query(self, text: str) -> str:
        """查询专用脱敏：先别名归一化，再走统一 Masker。"""
        return self.mask_text(self.canonicalize_query(text))

    def restore_text(self, text: str) -> str:
        """把代号还原为真名；未知代号原样保留（由残留自检拦截）。"""
        if not text:
            return ""
        return _CODE_RE.sub(self._restore_match, text)

    def _restore_match(self, match: re.Match) -> str:
        code = match.group(2)
        try:
            return self.vault.plain_for(code)
        except VaultError:
            return match.group(0)

    def restore_structure(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self.restore_text(obj)
        if isinstance(obj, dict):
            return {key: self.restore_structure(value) for key, value in obj.items()}
        if isinstance(obj, list):
            return [self.restore_structure(item) for item in obj]
        if isinstance(obj, tuple):
            return tuple(self.restore_structure(item) for item in obj)
        return obj

    # -- 自检 -------------------------------------------------------------
    def find_residual_codes(self, text: str) -> List[Dict[str, Any]]:
        """返回文本中仍存在的代号（含未知代号）。"""
        return find_codes(text)

    def assert_zero_residue(self, text: str) -> None:
        """交付前硬门禁：还原后的文本不得出现任何代号。"""
        codes = self.find_residual_codes(text)
        if codes:
            raise ResidueError(
                "还原后仍残留 {} 个代号：{}。禁止交付，请先补全映射或修正生成内容。".format(
                    len(codes), ", ".join(item["raw"] for item in codes[:10])
                )
            )

    def risk_scan(self, text: str) -> Dict[str, Any]:
        """对脱敏后的中间文本做二次漏网扫描（真实证件号/手机号/长数字），防止未替换的敏感信息进入模型。"""
        issues: List[Dict[str, Any]] = []
        for match in _ID18_RE.finditer(text or ""):
            issues.append({"kind": "id_card_like", "value": match.group(0)[:6] + "********", "position": match.start()})
        for match in _PHONE_RE.finditer(text or ""):
            issues.append({"kind": "phone_like", "value": match.group(0)[:3] + "****" + match.group(0)[-2:], "position": match.start()})
        for match in _ACCOUNT_RE.finditer(text or ""):
            issues.append({"kind": "long_digits", "value": match.group(0)[:4] + "…", "position": match.start()})
        return {"count": len(issues), "issues": issues[:50], "truncated": len(issues) > 50}

    def roundtrip_check(self, original: str) -> Dict[str, Any]:
        """验证 ``restore(mask(x)) == x``，并检查还原后零残留。"""
        masked = self.mask_text(original)
        restored = self.restore_text(masked)
        residue = self.find_residual_codes(restored)
        return {
            "ok": (restored == original) and not residue,
            "exact_match": restored == original,
            "residue_count": len(residue),
            "masked_length": len(masked),
            "original_length": len(original),
        }

    def mask_with_report(self, text: str) -> Tuple[str, Dict[str, Any]]:
        before = dict(self.stats)
        masked = self.mask_text(text)
        after = dict(self.stats)
        delta = {key: after[key] - before.get(key, 0) for key in after}
        return masked, {
            "replacements": delta,
            "codes_in_output": len(find_codes(masked)),
            "char_delta": len(masked) - len(text),
        }


# ---------------------------------------------------------------------------
# 便捷函数
# ---------------------------------------------------------------------------


def mask_text(text: str, vault: MappingVault, **kwargs: Any) -> str:
    """一次性脱敏（内部构造 Masker，适合脚本与测试）。"""
    return Masker(vault, **kwargs).mask_text(text)


def restore_text(text: str, vault: MappingVault, **kwargs: Any) -> str:
    """一次性还原（内部构造 Masker，适合脚本与测试）。"""
    return Masker(vault, **kwargs).restore_text(text)
