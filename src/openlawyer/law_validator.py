# -*- coding: utf-8 -*-
"""模块 4 · 四级渐进降级法源瀑布流（``law_validator.py``）

铁律
----
* **严禁在源码内置任何静态法条库**：本文件不含任何一条法律条文正文；
* **严禁直连已失效的 ``flk.npc.gov.cn/api/``**，也不连接 ``vercel.app``；
* 所有外部查询词必须经 :func:`sanitize_law_query` 剥离代号与真名；
* 成稿中出现的每个法条引注必须命中本案 ``verified_laws.json`` 快照，
  行政案件可显性登记"行为时有效"与"现行有效"双版本。

四级瀑布流
----------
1. ``T1_PRO_MCP``：宿主已配置的专业法律 MCP（如华宇元典），由调用方注入
   ``mcp_client`` 可调用对象；
2. ``T2_OFFICIAL_NPC``：国家法律法规数据库官方源（本地 MIT 开源国家库服务
   ``CHINA_LAW_API_URL``，或调用方注入 ``official_client``）；
3. ``T3_LAWREFBOOK_FALLBACK``：``LawRefBook/Laws`` GitHub 仓库按需拉取
   **最新日期版本**，中文路径用 ``urllib.parse.quote`` 编码，阿拉伯数字条号
   自动转中文条号精准抽取；
4. ``T4_LOCAL_CACHE``：``~/.cache/openlawyer/laws/`` 离线缓存与本案快照。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import sqlite3
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

__all__ = [
    "LawSourceTier",
    "LawValidatorError",
    "LawSourceUnavailable",
    "LawNotFound",
    "LawArticleNotFound",
    "LawVersionNotFound",
    "LawGateError",
    "LawRefBookClient",
    "LawWaterfall",
    "sanitize_law_query",
    "normalize_law_name",
    "int_to_chinese",
    "chinese_to_int",
    "article_label",
    "normalize_article_number",
    "assert_endpoint_allowed",
    "FORBIDDEN_ENDPOINTS",
    "DEFAULT_CACHE_DIR",
]

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

GITHUB_OWNER = "LawRefBook"
GITHUB_REPO = "Laws"
GITHUB_BRANCH = "master"
GITHUB_RAW_BASE = "https://raw.githubusercontent.com/{}/{}/{}".format(GITHUB_OWNER, GITHUB_REPO, GITHUB_BRANCH)
GITHUB_API_BASE = "https://api.github.com/repos/{}/{}".format(GITHUB_OWNER, GITHUB_REPO)

DEFAULT_CACHE_DIR = Path.home() / ".cache" / "openlawyer" / "laws"
DB_FILENAME = "db.sqlite3"

FORBIDDEN_ENDPOINTS = ("flk.npc.gov.cn/api", "vercel.app")

_EXCLUDED_TOP_DIRS = {"DLC", "案例", "scripts", ".github", ".git"}
_INDEX_TTL_DAYS = 7

_CN_DIGITS = "零一二三四五六七八九"
_CN_DIGIT_MAP = {char: index for index, char in enumerate(_CN_DIGITS)}
_CN_DIGIT_MAP.update({"〇": 0, "两": 2})
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_CN_NUM_CHARS = set("零〇一二三四五六七八九十百千万两")

_ARTICLE_HEAD_RE = re.compile(
    r"(?m)^[ \t>*#]*第([零〇一二三四五六七八九十百千两]+)条(?:之([一二三四五六七八九十]+))?"
)
_DATE_RE = re.compile(r"[（(]\s*(\d{4})[-年](\d{1,2})[-月](\d{1,2})\s*[）)]\s*$")
_CITATION_RE = re.compile(
    r"《([^》]{2,60})》\s*第([零〇一二三四五六七八九十百千两0-9]{1,8})条(?:之([一二三四五六七八九十]+))?"
)

_LAW_ALIASES = {
    "刑诉法": "刑事诉讼法",
    "民诉法": "民事诉讼法",
    "行诉法": "行政诉讼法",
    "行政处罚法": "行政处罚法",
    "劳动法": "劳动法",
    "劳合法": "劳动合同法",
    "民法典合同编": "民法典",
    "民法典侵权责任编": "民法典",
    "民法典婚姻家庭编": "民法典",
}

_MULTIPART_LAWS = {"民法典"}

# 同名法规在不同分类下重复时，优先取国家法律层级更高的版本
_CATEGORY_PREFERENCE = (
    "宪法",
    "宪法相关法",
    "刑法",
    "民法典",
    "民法商法",
    "经济法",
    "行政法",
    "社会法",
    "生态环境法",
    "诉讼与非诉讼程序法",
    "法律解释",
    "司法解释",
    "有关法律问题和重大问题的决定",
    "行政法规",
    "部门规章",
    "其他",
    "DLC",
)

_DEFAULT_HEADERS = {
    "User-Agent": "OpenLawyer/0.1 (+https://github.com/LawRefBook/Laws; local legal research tool)",
    "Accept": "application/vnd.github+json",
}


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class LawValidatorError(RuntimeError):
    """法源校验的可预期错误基类。"""


class LawSourceUnavailable(LawValidatorError):
    """某一层级法源不可用（网络、配置或接口变化）。"""


class LawNotFound(LawValidatorError):
    """法规名称在 LawRefBook 索引中不存在。"""


class LawArticleNotFound(LawValidatorError):
    """条文号在该版本正文中未找到。"""


class LawVersionNotFound(LawValidatorError):
    """指定日期之前没有可用版本（行为时法缺失）。"""


class LawGateError(LawValidatorError):
    """成稿法条引注未通过 ``verified_laws.json`` 门禁。"""

    def __init__(self, message: str, *, issues: Optional[List[Dict[str, Any]]] = None):
        super().__init__(message)
        self.issues = issues or []


class LawSourceTier:
    T1_PRO_MCP = "T1_PRO_MCP"
    T2_OFFICIAL_NPC = "T2_OFFICIAL_NPC"
    T3_LAWREFBOOK_FALLBACK = "T3_LAWREFBOOK_FALLBACK"
    T4_LOCAL_CACHE = "T4_LOCAL_CACHE"

    ORDER = (T1_PRO_MCP, T2_OFFICIAL_NPC, T3_LAWREFBOOK_FALLBACK, T4_LOCAL_CACHE)


# ---------------------------------------------------------------------------
# 中文条号
# ---------------------------------------------------------------------------


def _section_to_chinese(number: int) -> str:
    """0–9999 转中文（不带"万"）。"""
    if number == 0:
        return ""
    pieces: List[str] = []
    zero_pending = False
    units = ("千", "百", "十", "")
    for index, unit in enumerate(units):
        digit = (number // (10 ** (3 - index))) % 10
        if digit == 0:
            if pieces:
                zero_pending = True
            continue
        if zero_pending:
            pieces.append("零")
            zero_pending = False
        pieces.append(_CN_DIGITS[digit] + unit)
    return "".join(pieces)


def int_to_chinese(number: int) -> str:
    """整数转中文数字（法条口径：10→十，11→十一，110→一百一十，1010→一千零一十）。"""
    if not isinstance(number, int):
        raise TypeError("int_to_chinese 需要 int")
    if number < 0:
        raise ValueError("条号不能为负")
    if number == 0:
        return "零"
    if number < 10_000:
        text = _section_to_chinese(number)
    elif number < 100_000_000:
        high, low = divmod(number, 10_000)
        text = _section_to_chinese(high) + "万"
        if low:
            if low < 1000:
                text += "零"
            text += _section_to_chinese(low)
    else:
        raise ValueError("条号过大，超出支持范围")
    if text.startswith("一十"):
        text = text[1:]
    return text


def chinese_to_int(text: str) -> int:
    """中文数字转整数，支持 1–99999999。"""
    raw = unicodedata.normalize("NFKC", text or "").strip()
    if not raw:
        raise ValueError("空的中文数字")
    if raw.isdigit():
        return int(raw)
    raw = raw.replace("第", "").replace("条", "")
    total = 0
    section = 0
    number = 0
    for char in raw:
        if char in _CN_DIGIT_MAP:
            number = _CN_DIGIT_MAP[char]
        elif char in _CN_UNITS:
            unit = _CN_UNITS[char]
            if number == 0:
                number = 1
            section += number * unit
            number = 0
        elif char == "万":
            section += number
            total += section * 10_000
            section = 0
            number = 0
        else:
            raise ValueError("无法识别的中文数字字符: {!r}".format(char))
    return total + section + number


def article_label(number: int) -> str:
    """返回"第二百六十四条"形式的条号标签。"""
    return "第{}条".format(int_to_chinese(int(number)))


def normalize_article_number(value: Union[int, str]) -> int:
    """接受 ``264``、``"264"``、``"第264条"``、``"第二百六十四条"``，统一返回整数。"""
    if isinstance(value, int):
        number = value
    elif isinstance(value, str):
        text = unicodedata.normalize("NFKC", value).strip()
        text = text.replace("《", "").replace("》", "").replace("第", "").replace("条", "")
        text = text.split("之")[0].strip()
        if not text:
            raise ValueError("空的条号")
        number = int(text) if text.isdigit() else chinese_to_int(text)
    else:
        raise TypeError("条号必须是 int 或 str")
    if not (1 <= number <= 99_999):
        raise ValueError("条号超出合理范围: {}".format(number))
    return number


# ---------------------------------------------------------------------------
# 查询词脱敏与端点守门
# ---------------------------------------------------------------------------


def assert_endpoint_allowed(url: str) -> None:
    """硬拦截已失效/不合规的法源端点。"""
    lowered = (url or "").lower()
    for forbidden in FORBIDDEN_ENDPOINTS:
        if forbidden in lowered:
            raise LawSourceUnavailable(
                "禁止连接 {}：该端点已失效或不合规，请使用 T1 专业 MCP、"
                "本地国家库服务或 LawRefBook 兜底。".format(forbidden)
            )


def sanitize_law_query(query: str, names: Optional[Sequence[str]] = None) -> str:
    """剥离代号、真名、证件号、手机号与多余标点，只保留法规检索所需字符。

    >>> sanitize_law_query("《刑法》第264条 【人ABC234】张三 13800138000")
    '刑法第264条'
    """
    text = unicodedata.normalize("NFKC", query or "")
    text = re.sub(r"【[^】]{0,24}】", " ", text)
    for name in names or []:
        name = (name or "").strip()
        if len(name) >= 2:
            text = text.replace(name, "某")
    text = re.sub(r"(?<!\d)\d{17}[\dXx](?!\d)", " ", text)
    text = re.sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", " ", text)
    text = re.sub(r"[（(][^)）]{0,20}[)）]", " ", text)
    text = text.replace("某", "").replace("《", "").replace("》", "")
    text = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9第条之]", "", text)
    text = re.sub(r"\s+", "", text)
    return text.strip()


def normalize_law_name(name: str) -> str:
    """法规名归一：去书名号、去"中华人民共和国"、去空格、展开常用简称。"""
    text = unicodedata.normalize("NFKC", name or "").strip()
    text = text.replace("《", "").replace("》", "")
    text = re.sub(r"\s+", "", text)
    text = text.replace("中华人民共和国", "")
    text = _LAW_ALIASES.get(text, text)
    return text


# ---------------------------------------------------------------------------
# LawRefBook 客户端
# ---------------------------------------------------------------------------


class LawRefBookClient:
    """``LawRefBook/Laws`` 在线最新版拉取客户端（T3）。

    * 通过 GitHub Trees API 建立法规索引（磁盘缓存 7 天），再按需拉取 raw 文件；
    * 中文路径严格 ``urllib.parse.quote(path, safe="/")``；
    * 同名法规按文件名 ``(YYYY-MM-DD)`` 选**最新日期版**；传 ``as_of`` 时选
      该日期前最新版本（行政诉讼"行为时法"）；
    * 阿拉伯数字条号自动转中文条号抽取；
    * 支持 ``民法典`` 这类按编拆分的多文件法规。
    """

    def __init__(
        self,
        cache_dir: Optional[Union[str, Path]] = None,
        *,
        timeout: int = 25,
        token: Optional[str] = None,
        tree_ttl_days: int = _INDEX_TTL_DAYS,
        allow_network: bool = True,
        use_db: bool = True,
    ):
        self.cache_dir = Path(cache_dir) if cache_dir else DEFAULT_CACHE_DIR
        self.raw_dir = self.cache_dir / "raw"
        self.index_file = self.cache_dir / "tree_index.json"
        self.db_file = self.cache_dir / DB_FILENAME
        self.timeout = int(timeout)
        self.token = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        self.tree_ttl_days = int(tree_ttl_days)
        self.allow_network = bool(allow_network)
        self.use_db = bool(use_db)
        self._index: Optional[Dict[str, List[Dict[str, Any]]]] = None
        self._index_meta: Dict[str, Any] = {}
        self.last_error: Optional[str] = None
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.raw_dir.mkdir(parents=True, exist_ok=True)

    # -- HTTP -------------------------------------------------------------
    def _headers(self, url: str) -> Dict[str, str]:
        headers = dict(_DEFAULT_HEADERS)
        if self.token and "api.github.com" in url:
            headers["Authorization"] = "Bearer {}".format(self.token)
        return headers

    def _request(self, url: str, *, retries: int = 3) -> bytes:
        assert_endpoint_allowed(url)
        if not self.allow_network:
            raise LawSourceUnavailable("网络已禁用（allow_network=False）")
        last_exc: Optional[BaseException] = None
        for attempt in range(retries):
            try:
                request = urllib.request.Request(url, headers=self._headers(url))
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return response.read()
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    raise LawSourceUnavailable("资源不存在: {}".format(url)) from exc
                if exc.code in (403, 429):
                    raise LawSourceUnavailable(
                        "GitHub API 限流（HTTP {}）；可设置 GITHUB_TOKEN 或稍后重试。".format(exc.code)
                    ) from exc
                last_exc = exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_exc = exc
            time.sleep(1.5 * (attempt + 1))
        raise LawSourceUnavailable("请求失败: {}（{}）".format(url, last_exc))

    # -- 索引 -------------------------------------------------------------
    def _db_cache_fresh(self) -> bool:
        if not self.db_file.exists():
            return False
        age = time.time() - self.db_file.stat().st_mtime
        return age < self.tree_ttl_days * 86400

    def _ensure_db(self, *, force: bool = False) -> Optional[Path]:
        """下载/复用 ``db.sqlite3`` 索引库（3.5MB，走 raw 不计 GitHub API 配额）。"""
        if not self.use_db:
            return None
        if self.db_file.exists() and not force and self._db_cache_fresh():
            return self.db_file
        if not self.allow_network:
            return self.db_file if self.db_file.exists() else None
        url = "{}/{}".format(GITHUB_RAW_BASE, DB_FILENAME)
        try:
            raw = self._request(url)
        except LawSourceUnavailable as exc:
            self.last_error = str(exc)
            return self.db_file if self.db_file.exists() else None
        if len(raw) < 100_000:
            self.last_error = "db.sqlite3 下载内容异常（{} bytes）".format(len(raw))
            return self.db_file if self.db_file.exists() else None
        temp = self.db_file.with_suffix(".tmp")
        temp.write_bytes(raw)
        os.replace(temp, self.db_file)
        return self.db_file

    def _build_db_index(self, db_path: Path) -> Dict[str, List[Dict[str, Any]]]:
        """从 LawRefBook 官方 SQLite 目录构建索引，含生效/失效日期。"""
        connection = sqlite3.connect(str(db_path))
        try:
            connection.execute("PRAGMA query_only = ON")
            rows = connection.execute(
                """
                SELECT l.name AS name, l.publish AS publish, l.valid_from AS valid_from,
                       l.valid_to AS valid_to, c.folder AS folder
                FROM law l
                JOIN category c ON l.category_id = c.id
                WHERE (l.publish IS NOT NULL OR l.valid_from IS NOT NULL OR l.name LIKE '民法典 %')
                  AND c.folder NOT LIKE '案例%'
                """
            ).fetchall()
        finally:
            connection.close()

        index: Dict[str, List[Dict[str, Any]]] = {}
        seen_paths: set = set()
        for name_raw, publish_raw, valid_from_raw, valid_to_raw, folder_raw in rows:
            name = str(name_raw or "").strip()
            folder = str(folder_raw or "").strip()
            publish = str(publish_raw or "")[:10]
            valid_from = str(valid_from_raw or "")[:10]
            if not name or not folder:
                continue
            if not publish:
                if name.startswith("民法典 ") and folder == "民法典":
                    publish = valid_from or "2021-01-01"
                else:
                    publish = valid_from
            if not publish:
                continue
            valid_from = valid_from or publish
            valid_to = str(valid_to_raw or "")[:10] or "2099-12-31"
            if name.startswith("民法典 ") and folder == "民法典":
                law_name = "民法典"
                part = name.split(" ", 1)[1].strip()
                path = "{}/{}.md".format(folder, part)
            else:
                law_name = name
                part = None
                path = "{}/{}({}).md".format(folder, name, publish)
            if path in seen_paths:
                continue
            seen_paths.add(path)
            entry = {
                "path": path,
                "filename": path.rsplit("/", 1)[-1],
                "law": law_name,
                "category": folder.split("/")[0],
                "folder": folder,
                "part": part,
                "date": publish,
                "sort_date": publish,
                "valid_from": valid_from,
                "valid_to": valid_to,
                "url": "{}/{}".format(GITHUB_RAW_BASE, urllib.parse.quote(path, safe="/")),
            }
            index.setdefault(normalize_law_name(law_name), []).append(entry)
        for entries in index.values():
            entries.sort(key=lambda item: (item.get("valid_from") or item["sort_date"], item["path"]))
        return index

    def ensure_index(self, *, force: bool = False) -> Dict[str, List[Dict[str, Any]]]:
        if self._index is not None and not force:
            return self._index

        db_path = self._ensure_db(force=force)
        if db_path is not None:
            try:
                self._index = self._build_db_index(db_path)
                stamp = _dt.datetime.fromtimestamp(db_path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
                self._index_meta = {
                    "source": "db.sqlite3",
                    "fetched_at": stamp,
                    "db_path": str(db_path),
                    "laws": len(self._index),
                }
                return self._index
            except (sqlite3.Error, OSError, ValueError) as exc:
                self.last_error = "db.sqlite3 索引失败: {}".format(exc)

        cached = self._read_index_cache()
        if cached and not force and self._cache_fresh(cached):
            self._index = self._build_index(cached["tree"])
            self._index_meta = {"source": "cache", "fetched_at": cached.get("fetched_at"), "truncated": cached.get("truncated")}
            return self._index
        if not self.allow_network:
            if cached:
                self._index = self._build_index(cached["tree"])
                self._index_meta = {"source": "stale_cache", "fetched_at": cached.get("fetched_at")}
                return self._index
            raise LawSourceUnavailable("无网络且没有本地法规索引缓存")

        try:
            payload = self._fetch_tree()
        except LawSourceUnavailable as exc:
            self.last_error = str(exc)
            if cached:
                self._index = self._build_index(cached["tree"])
                self._index_meta = {"source": "stale_cache", "fetched_at": cached.get("fetched_at"), "error": str(exc)}
                return self._index
            raise

        self._index = self._build_index(payload["tree"])
        self._index_meta = {
            "source": "github_tree",
            "fetched_at": payload["fetched_at"],
            "truncated": payload.get("truncated", False),
        }
        return self._index

    def _read_index_cache(self) -> Optional[Dict[str, Any]]:
        if not self.index_file.exists():
            return None
        try:
            return json.loads(self.index_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def _cache_fresh(self, payload: Dict[str, Any]) -> bool:
        fetched = payload.get("fetched_at") or ""
        try:
            stamp = _dt.datetime.fromisoformat(fetched)
        except ValueError:
            return False
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=_dt.timezone.utc)
        age = _dt.datetime.now(_dt.timezone.utc) - stamp
        return age.days < self.tree_ttl_days

    def _fetch_tree(self) -> Dict[str, Any]:
        url = "{}/git/trees/{}?recursive=1".format(GITHUB_API_BASE, GITHUB_BRANCH)
        raw = self._request(url)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LawSourceUnavailable("GitHub Trees API 返回非 JSON") from exc
        tree = [
            {"path": item.get("path"), "type": item.get("type")}
            for item in payload.get("tree", [])
            if item.get("type") == "blob" and str(item.get("path", "")).endswith(".md")
        ]
        record = {
            "fetched_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
            "truncated": bool(payload.get("truncated")),
            "tree": tree,
        }
        temp = self.index_file.with_suffix(".tmp")
        temp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.index_file)
        return record

    def _build_index(self, tree: Sequence[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
        index: Dict[str, List[Dict[str, Any]]] = {}
        for item in tree:
            path = str(item.get("path") or "")
            parts = path.split("/")
            if len(parts) < 2:
                continue
            top = parts[0]
            if top in _EXCLUDED_TOP_DIRS:
                continue
            filename = parts[-1]
            if filename.startswith("_"):
                continue
            stem = filename[:-3]
            base, date_text = self._split_date(stem)
            if not base:
                continue
            if len(parts) == 2:
                law_name = base
                part = None
                if top in _MULTIPART_LAWS:
                    law_name = top
                    part = base
            elif len(parts) == 3 and top in _MULTIPART_LAWS:
                law_name = top
                part = base
            else:
                continue
            entry = {
                "path": path,
                "filename": filename,
                "law": law_name,
                "category": top,
                "part": part,
                "date": date_text,
                "sort_date": date_text or "",
                "url": "{}/{}".format(GITHUB_RAW_BASE, urllib.parse.quote(path, safe="/")),
            }
            index.setdefault(normalize_law_name(law_name), []).append(entry)
        for entries in index.values():
            entries.sort(key=lambda item: (item["sort_date"], item["path"]))
        return index

    @staticmethod
    def _split_date(stem: str) -> Tuple[str, Optional[str]]:
        match = _DATE_RE.search(stem)
        if not match:
            return stem.strip(), None
        year, month, day = match.groups()
        date_text = "{}-{:02d}-{:02d}".format(year, int(month), int(day))
        return stem[: match.start()].strip(), date_text

    # -- 版本选择 ---------------------------------------------------------
    def list_versions(self, law_name: str) -> List[Dict[str, Any]]:
        index = self.ensure_index()
        key = normalize_law_name(law_name)
        entries = index.get(key)
        if not entries:
            raise LawNotFound("LawRefBook 索引中没有法规：{}（归一后 {}）".format(law_name, key))
        return [dict(item) for item in entries]

    def resolve(
        self,
        law_name: str,
        as_of: Optional[Union[str, _dt.date]] = None,
        *,
        allow_repealed: bool = False,
    ) -> Dict[str, Any]:
        """按生效日期（valid_from/valid_to）选择版本。

        * ``as_of`` 给出时，严格取"该日处于有效期内"的版本——行政诉讼行为时法
          必须按**施行日**而非公布日判断；
        * 不传 ``as_of`` 时取现行有效版本；全部失效则抛
          :class:`LawVersionNotFound`（除非 ``allow_repealed=True``）。
        """
        entries = self.list_versions(law_name)
        as_of_date = self._parse_date(as_of)

        def effective_from(item: Dict[str, Any]) -> _dt.date:
            return (
                self._parse_date(item.get("valid_from"))
                or self._parse_date(item.get("date"))
                or _dt.date.min
            )

        def effective_to(item: Dict[str, Any]) -> _dt.date:
            return self._parse_date(item.get("valid_to")) or _dt.date.max

        if as_of_date is not None:
            eligible = [
                item for item in entries
                if effective_from(item) <= as_of_date < effective_to(item)
            ]
            if not eligible:
                ranges = [
                    "{} ~ {}".format(item.get("valid_from") or item.get("date"),
                                     item.get("valid_to") or "开放")
                    for item in sorted(entries, key=effective_from)[:6]
                ]
                raise LawVersionNotFound(
                    "{} 在 {} 没有生效版本（可用区间：{}）。请确认行为时法是否存在，"
                    "或改用 T1 专业 MCP / T2 官方历史库。".format(
                        law_name, as_of_date.isoformat(), "；".join(ranges)
                    )
                )
            chosen_from = max(effective_from(item) for item in eligible)
            candidates = [item for item in eligible if effective_from(item) == chosen_from]
        else:
            today = _dt.date.today()
            current = [item for item in entries if effective_to(item) > today]
            if not current and not allow_repealed:
                last = max(entries, key=effective_from)
                raise LawVersionNotFound(
                    "{} 已失效（最后有效期至 {}）。T3 不提供已废止版本作为现行法，"
                    "如需历史版本请传 as_of 或 allow_repealed=True。".format(
                        law_name, last.get("valid_to")
                    )
                )
            pool = current or entries
            chosen_from = max(effective_from(item) for item in pool)
            candidates = [item for item in pool if effective_from(item) == chosen_from]

        # 同名法规命中多个分类时，只保留权威层级最高的一类，避免把两部法规拼在一起
        by_category: Dict[str, List[Dict[str, Any]]] = {}
        for item in candidates:
            by_category.setdefault(item["category"], []).append(item)
        if len(by_category) > 1:
            best_category = min(
                by_category.keys(),
                key=lambda name: (
                    _CATEGORY_PREFERENCE.index(name) if name in _CATEGORY_PREFERENCE else len(_CATEGORY_PREFERENCE),
                    name,
                ),
            )
            chosen = by_category[best_category]
        else:
            chosen = candidates

        # 多编法规（民法典）：同一目录下所有分编一并返回
        if any(item.get("part") for item in chosen):
            category = chosen[0]["category"]
            chosen = [item for item in entries if item["category"] == category and item.get("part")]
            chosen.sort(key=lambda item: item["path"])

        chosen = sorted(chosen, key=lambda item: item["path"])
        publish_dates = sorted({item["date"] for item in chosen if item.get("date")})
        return {
            "law_name": law_name,
            "law_normalized": normalize_law_name(law_name),
            "version_date": publish_dates[-1] if publish_dates else None,
            "effective_from": chosen[0].get("valid_from") or (publish_dates[0] if publish_dates else None),
            "effective_to": chosen[0].get("valid_to"),
            "multi_part": len(chosen) > 1,
            "files": chosen,
            "categories": sorted({item["category"] for item in chosen}),
            "source": "LawRefBook/Laws",
        }

    @staticmethod
    def _parse_date(value: Optional[Union[str, _dt.date]]) -> Optional[_dt.date]:
        if value is None or value == "":
            return None
        if isinstance(value, _dt.datetime):
            return value.date()
        if isinstance(value, _dt.date):
            return value
        text = unicodedata.normalize("NFKC", str(value)).strip()
        for pattern in ("%Y-%m-%d", "%Y/%m/%d", "%Y年%m月%d日", "%Y.%m.%d"):
            try:
                return _dt.datetime.strptime(text, pattern).date()
            except ValueError:
                continue
        raise ValueError("无法解析日期: {!r}".format(value))

    # -- 原文拉取 ---------------------------------------------------------
    def _raw_cache_path(self, path: str) -> Path:
        digest = hashlib.sha1(path.encode("utf-8")).hexdigest()
        return self.raw_dir / digest[:2] / "{}.md".format(digest)

    def _get_raw(self, entry: Dict[str, Any], *, offline: bool = False) -> str:
        cache_path = self._raw_cache_path(entry["path"])
        if cache_path.exists():
            return cache_path.read_text(encoding="utf-8")
        if offline:
            raise LawSourceUnavailable("离线缓存缺少文件: {}".format(entry["path"]))
        try:
            raw = self._request(entry["url"])
        except LawSourceUnavailable as exc:
            if "资源不存在" not in str(exc):
                raise
            # 少数文件（如部分刑法修正案）文件名不带日期，退回无日期文件名再试一次
            alt_path = re.sub(r"\(\d{4}-\d{2}-\d{2}\)\.md$", ".md", entry["path"])
            if alt_path == entry["path"]:
                raise
            alt_url = "{}/{}".format(GITHUB_RAW_BASE, urllib.parse.quote(alt_path, safe="/"))
            raw = self._request(alt_url)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise LawSourceUnavailable("文件不是 UTF-8: {}".format(entry["path"])) from exc
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(text, encoding="utf-8")
        return text

    def fetch_law_text(
        self,
        law_name: str,
        *,
        as_of: Optional[Union[str, _dt.date]] = None,
        offline: bool = False,
    ) -> Dict[str, Any]:
        resolved = self.resolve(law_name, as_of=as_of)
        parts: List[Dict[str, Any]] = []
        texts: List[str] = []
        for entry in resolved["files"]:
            text = self._get_raw(entry, offline=offline)
            texts.append(text)
            parts.append(
                {
                    "path": entry["path"],
                    "part": entry.get("part"),
                    "date": entry.get("date"),
                    "chars": len(text),
                    "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                }
            )
        combined = "\n\n".join(texts)
        return {
            "law_name": resolved["law_name"],
            "law_normalized": resolved["law_normalized"],
            "version_date": resolved["version_date"],
            "effective_from": resolved.get("effective_from"),
            "effective_to": resolved.get("effective_to"),
            "multi_part": resolved["multi_part"],
            "text": combined,
            "parts": parts,
            "source_tier": LawSourceTier.T3_LAWREFBOOK_FALLBACK,
            "source": "LawRefBook/Laws",
        }

    def fetch_article(
        self,
        law_name: str,
        article: Union[int, str],
        *,
        as_of: Optional[Union[str, _dt.date]] = None,
        offline: bool = False,
    ) -> Dict[str, Any]:
        number = normalize_article_number(article)
        resolved = self.resolve(law_name, as_of=as_of)
        for entry in resolved["files"]:
            text = self._get_raw(entry, offline=offline)
            block = self._extract_article(text, number)
            if block:
                return {
                    "law": resolved["law_name"],
                    "law_normalized": resolved["law_normalized"],
                    "article_no": number,
                    "article_cn": article_label(number),
                    "text": block,
                    "version_date": resolved["version_date"],
                    "effective_from": resolved.get("effective_from"),
                    "effective_to": resolved.get("effective_to"),
                    "source_tier": LawSourceTier.T3_LAWREFBOOK_FALLBACK,
                    "source_url": entry["url"],
                    "file_path": entry["path"],
                    "part": entry.get("part"),
                    "category": entry.get("category"),
                    "as_of": str(as_of) if as_of else None,
                    "retrieved_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "sha256": hashlib.sha256(block.encode("utf-8")).hexdigest(),
                    "multi_part": resolved["multi_part"],
                }
        raise LawArticleNotFound(
            "{}（版本 {}）中未找到 {}。可能该版本尚未规定该条，或条号写法不一致。".format(
                law_name, resolved.get("version_date") or "未知", article_label(number)
            )
        )

    def fetch_articles(
        self,
        law_name: str,
        articles: Sequence[Union[int, str]],
        *,
        as_of: Optional[Union[str, _dt.date]] = None,
        offline: bool = False,
    ) -> Dict[str, Any]:
        results: List[Dict[str, Any]] = []
        errors: List[Dict[str, Any]] = []
        for article in articles:
            try:
                results.append(self.fetch_article(law_name, article, as_of=as_of, offline=offline))
            except (LawArticleNotFound, LawNotFound, LawVersionNotFound) as exc:
                errors.append({"article": str(article), "error": str(exc)})
        return {"law": law_name, "articles": results, "errors": errors}

    @staticmethod
    def _extract_article(text: str, number: int) -> Optional[str]:
        matches = list(_ARTICLE_HEAD_RE.finditer(text))
        for index, match in enumerate(matches):
            try:
                current = chinese_to_int(match.group(1))
            except ValueError:
                continue
            if current != number:
                continue
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            block = text[match.start():end].strip()
            block = re.sub(r"\n-{3,}\s*$", "", block).strip()
            block = re.sub(r"\n<!--.*?-->\s*$", "", block, flags=re.S).strip()
            return block
        return None

    def cache_stats(self) -> Dict[str, Any]:
        files = list(self.raw_dir.rglob("*.md")) if self.raw_dir.exists() else []
        return {
            "cache_dir": str(self.cache_dir),
            "index_cached": self.index_file.exists(),
            "db_cached": self.db_file.exists(),
            "db_bytes": self.db_file.stat().st_size if self.db_file.exists() else 0,
            "raw_files": len(files),
            "raw_bytes": sum(path.stat().st_size for path in files),
            "index_meta": self._index_meta,
        }

    def search_laws(self, keyword: str, limit: int = 30) -> List[Dict[str, Any]]:
        """按名称关键词检索法规（本地索引内匹配，不产生额外网络请求）。"""
        index = self.ensure_index()
        keyword = normalize_law_name(keyword)
        hits: List[Dict[str, Any]] = []
        for name, entries in index.items():
            if keyword and keyword not in name:
                continue
            dates = sorted({item["date"] for item in entries if item["date"]})
            cats = sorted({item["category"] for item in entries})
            hits.append(
                {
                    "law": name,
                    "versions": dates,
                    "latest": dates[-1] if dates else None,
                    "categories": cats,
                    "parts": len(entries),
                }
            )
        hits.sort(
            key=lambda item: (
                0 if item["law"] == keyword else (1 if item["law"].startswith(keyword) else 2),
                len(item["law"]),
                item["law"],
            )
        )
        return hits[:limit]


# ---------------------------------------------------------------------------
# 四级瀑布流
# ---------------------------------------------------------------------------


class LawWaterfall:
    """四级法源瀑布流 + 单案快照门禁。

    :param case_dir: 案件工作区；``verified_laws.json`` 写到其 ``01_ledger_db/``
    :param mcp_client: ``callable(law, article, as_of) -> dict|str``；T1 专业 MCP 适配器
    :param official_client: ``callable(law, article, as_of) -> dict|str``；T2 官方源适配器
    :param client: 自定义 :class:`LawRefBookClient`（测试可注入）
    """

    def __init__(
        self,
        case_dir: Optional[Union[str, Path]] = None,
        *,
        mcp_client: Optional[Callable[..., Any]] = None,
        official_client: Optional[Callable[..., Any]] = None,
        client: Optional[LawRefBookClient] = None,
        cache_dir: Optional[Union[str, Path]] = None,
        offline: bool = False,
        allow_network: bool = True,
        registry_path: Optional[Union[str, Path]] = None,
    ):
        self.case_dir = Path(case_dir) if case_dir else None
        self.mcp_client = mcp_client
        self.official_client = official_client
        self.client = client or LawRefBookClient(cache_dir=cache_dir, allow_network=allow_network and not offline)
        self.offline = bool(offline)
        self.registry_path = Path(registry_path) if registry_path else self._default_registry_path()
        self._registry: Optional[Dict[str, Any]] = None
        self.attempts: List[Dict[str, Any]] = []

    def _default_registry_path(self) -> Path:
        if self.case_dir:
            return self.case_dir / "01_ledger_db" / "verified_laws.json"
        return self.client.cache_dir / "verified_laws.json"

    # -- 注册表 -----------------------------------------------------------
    def load_registry(self) -> Dict[str, Any]:
        if self._registry is not None:
            return self._registry
        if self.registry_path.exists():
            try:
                payload = json.loads(self.registry_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                payload = None
        else:
            payload = None
        if not payload:
            payload = {
                "schema": "openlawyer.verified_laws.v1",
                "created": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "updated": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "case_id": None,
                "laws": {},
            }
        payload.setdefault("laws", {})
        self._registry = payload
        return payload

    def save_registry(self) -> Path:
        registry = self.load_registry()
        registry["updated"] = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.registry_path.with_suffix(".tmp")
        temp.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, self.registry_path)
        return self.registry_path

    @staticmethod
    def _registry_key(law: str, article_no: int, status: str) -> str:
        return "{}|{}|{}".format(normalize_law_name(law), article_no, status)

    def register(
        self,
        result: Dict[str, Any],
        *,
        status: str = "current",
        purpose: str = "",
        repealed: bool = False,
    ) -> Dict[str, Any]:
        registry = self.load_registry()
        article_no = int(result["article_no"])
        key = self._registry_key(result.get("law") or result.get("law_name") or "", article_no, status)
        record = {
            "law": result.get("law") or result.get("law_name"),
            "law_normalized": normalize_law_name(result.get("law") or result.get("law_name") or ""),
            "article_no": article_no,
            "article_cn": result.get("article_cn") or article_label(article_no),
            "text": result.get("text") or "",
            "version_date": result.get("version_date"),
            "effective_from": result.get("effective_from"),
            "effective_to": result.get("effective_to"),
            "status": status,
            "repealed": bool(repealed),
            "source_tier": result.get("source_tier"),
            "source_url": result.get("source_url"),
            "file_path": result.get("file_path"),
            "as_of": result.get("as_of"),
            "purpose": purpose,
            "verified_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "sha256": hashlib.sha256((result.get("text") or "").encode("utf-8")).hexdigest(),
        }
        registry["laws"][key] = record
        self.save_registry()
        return record

    def get_registered(self, law: str, article: Union[int, str], *, status: str = "current") -> Optional[Dict[str, Any]]:
        registry = self.load_registry()
        article_no = normalize_article_number(article)
        return registry["laws"].get(self._registry_key(law, article_no, status))

    def list_registered(self) -> List[Dict[str, Any]]:
        return list(self.load_registry()["laws"].values())

    def mark_repealed(self, law: str, article: Union[int, str], reason: str, *, status: str = "current") -> Dict[str, Any]:
        registry = self.load_registry()
        key = self._registry_key(law, normalize_article_number(article), status)
        record = registry["laws"].get(key)
        if record is None:
            raise LawValidatorError("未登记的条文无法标记废止: {} {}".format(law, article))
        record["repealed"] = True
        record["repeal_reason"] = reason
        record["repealed_at"] = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
        self.save_registry()
        return record

    # -- 查询 -------------------------------------------------------------
    @staticmethod
    def _call_lookup(fn: Callable[..., Any], law: str, article: Union[int, str], as_of: Any) -> Any:
        try:
            return fn(law, article, as_of)
        except TypeError:
            return fn(law, article)

    def _normalize_external(
        self,
        payload: Any,
        *,
        tier: str,
        law: str,
        article: Union[int, str],
        source_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        number = normalize_article_number(article)
        meta: Dict[str, Any] = {}
        if isinstance(payload, dict):
            meta = dict(payload)
            if isinstance(payload.get("data"), dict):
                merged = dict(payload["data"])
                merged.update({key: value for key, value in payload.items() if key != "data"})
                meta = merged

        def pick_text(value: Any) -> str:
            if isinstance(value, str):
                return value
            if isinstance(value, list):
                parts: List[str] = []
                for item in value:
                    if isinstance(item, str):
                        parts.append(item)
                    elif isinstance(item, dict):
                        parts.append(str(item.get("text") or item.get("content") or ""))
                return "\n".join(part for part in parts if part)
            if isinstance(value, dict):
                for key in ("text", "article_text", "full_text", "content", "result", "data", "message"):
                    if key in value:
                        candidate = pick_text(value[key])
                        if candidate.strip():
                            return candidate
            return ""

        text = pick_text(payload)
        if not text.strip():
            raise LawSourceUnavailable("{} 返回空文本或无法识别的结构".format(tier))
        return {
            "law": meta.get("law") or meta.get("law_name") or law,
            "law_normalized": normalize_law_name(law),
            "article_no": number,
            "article_cn": meta.get("article_cn") or article_label(number),
            "text": str(text),
            "version_date": meta.get("version_date") or meta.get("version"),
            "source_tier": tier,
            "source_url": source_url or meta.get("url") or meta.get("source_url"),
            "file_path": meta.get("file_path"),
            "as_of": meta.get("as_of"),
            "retrieved_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "sha256": hashlib.sha256(str(text).encode("utf-8")).hexdigest(),
        }

    def _try_t1(self, law: str, article: Union[int, str], as_of: Any) -> Dict[str, Any]:
        if not self.mcp_client:
            raise LawSourceUnavailable("未配置 T1 专业 MCP 适配器")
        payload = self._call_lookup(self.mcp_client, law, article, as_of)
        return self._normalize_external(payload, tier=LawSourceTier.T1_PRO_MCP, law=law, article=article)

    def _try_t2(self, law: str, article: Union[int, str], as_of: Any) -> Dict[str, Any]:
        if self.official_client:
            payload = self._call_lookup(self.official_client, law, article, as_of)
            return self._normalize_external(payload, tier=LawSourceTier.T2_OFFICIAL_NPC, law=law, article=article)
        base = os.environ.get("CHINA_LAW_API_URL")
        if not base:
            raise LawSourceUnavailable("未配置官方国家库服务（CHINA_LAW_API_URL）")
        assert_endpoint_allowed(base)
        params = {"name": law, "article": str(article)}
        if as_of:
            params["as_of"] = str(as_of)
        url = "{}/api/law?{}".format(base.rstrip("/"), urllib.parse.urlencode(params))
        raw = self.client._request(url)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LawSourceUnavailable("官方库服务返回非 JSON") from exc
        return self._normalize_external(payload, tier=LawSourceTier.T2_OFFICIAL_NPC, law=law, article=article, source_url=url)

    def _try_t3(self, law: str, article: Union[int, str], as_of: Any) -> Dict[str, Any]:
        if self.offline:
            raise LawSourceUnavailable("离线模式跳过 T3")
        return self.client.fetch_article(law, article, as_of=as_of)

    def _try_t4(self, law: str, article: Union[int, str], as_of: Any, status: str) -> Dict[str, Any]:
        recorded = self.get_registered(law, article, status=status)
        if recorded and recorded.get("text"):
            if recorded.get("repealed"):
                raise LawSourceUnavailable(
                    "T4 命中已废止快照（{}），不得作为现行法使用".format(recorded.get("repeal_reason") or "已标记废止")
                )
            return {
                "law": recorded["law"],
                "law_normalized": recorded["law_normalized"],
                "article_no": recorded["article_no"],
                "article_cn": recorded["article_cn"],
                "text": recorded["text"],
                "version_date": recorded.get("version_date"),
                "effective_from": recorded.get("effective_from"),
                "effective_to": recorded.get("effective_to"),
                "source_tier": LawSourceTier.T4_LOCAL_CACHE,
                "source_url": recorded.get("source_url"),
                "file_path": recorded.get("file_path"),
                "as_of": recorded.get("as_of"),
                "retrieved_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "sha256": recorded.get("sha256"),
                "from_registry": True,
            }
        try:
            cached = self.client.fetch_article(law, article, as_of=as_of, offline=True)
            cached["source_tier"] = LawSourceTier.T4_LOCAL_CACHE
            return cached
        except (LawSourceUnavailable, LawArticleNotFound, LawNotFound, LawVersionNotFound) as exc:
            raise LawSourceUnavailable("T4 离线缓存无命中: {}".format(exc)) from exc

    def fetch(
        self,
        law: str,
        article: Union[int, str],
        *,
        as_of: Optional[Union[str, _dt.date]] = None,
        status: str = "current",
        purpose: str = "",
        register: bool = True,
    ) -> Dict[str, Any]:
        """按 T1→T2→T3→T4 顺序取回条文；成功即写入 ``verified_laws.json``。"""
        self.attempts = []
        errors: List[str] = []
        for tier in LawSourceTier.ORDER:
            if self.offline and tier != LawSourceTier.T4_LOCAL_CACHE:
                continue
            try:
                if tier == LawSourceTier.T1_PRO_MCP:
                    result = self._try_t1(law, article, as_of)
                elif tier == LawSourceTier.T2_OFFICIAL_NPC:
                    result = self._try_t2(law, article, as_of)
                elif tier == LawSourceTier.T3_LAWREFBOOK_FALLBACK:
                    result = self._try_t3(law, article, as_of)
                else:
                    result = self._try_t4(law, article, as_of, status)
            except (LawSourceUnavailable, LawNotFound, LawArticleNotFound, LawVersionNotFound) as exc:
                self.attempts.append({"tier": tier, "ok": False, "error": str(exc)})
                errors.append("{}: {}".format(tier, exc))
                continue
            except Exception as exc:  # 适配器自身异常不应吞掉其他层级
                self.attempts.append({"tier": tier, "ok": False, "error": "{}: {}".format(type(exc).__name__, exc)})
                errors.append("{}: {}: {}".format(tier, type(exc).__name__, exc))
                continue
            self.attempts.append({"tier": tier, "ok": True, "error": None})
            result.setdefault("as_of", str(as_of) if as_of else None)
            result["attempts"] = list(self.attempts)
            if register:
                self.register(result, status=status, purpose=purpose)
            return result
        raise LawSourceUnavailable(
            "四级法源全部失败（{}）：{}".format(law, "；".join(errors) or "无可用层级")
        )

    def fetch_dual(
        self,
        law: str,
        article: Union[int, str],
        conduct_date: Union[str, _dt.date],
        *,
        purpose: str = "",
    ) -> Dict[str, Any]:
        """行政诉讼双版本：行为作出时有效版本 + 现行有效版本。"""
        conduct = self.fetch(law, article, as_of=conduct_date, status="conduct_time", purpose=purpose)
        current = self.fetch(law, article, status="current", purpose=purpose)
        return {
            "law": law,
            "article_no": normalize_article_number(article),
            "article_cn": article_label(normalize_article_number(article)),
            "conduct_time": conduct,
            "current": current,
            "identical": conduct.get("text") == current.get("text"),
            "note": "行政诉讼必须同时登记行为时法与现行法；成稿引用应显性标注版本。",
        }

    # -- 门禁 -------------------------------------------------------------
    def gate(
        self,
        text: str,
        *,
        strict: bool = True,
        law_names: Optional[Sequence[str]] = None,
        allow_statuses: Sequence[str] = ("current", "conduct_time"),
    ) -> Dict[str, Any]:
        """扫描成稿中的《法名》第X条，逐一核对本案快照。"""
        registry = self.load_registry()
        issues: List[Dict[str, Any]] = []
        citations: List[Dict[str, Any]] = []
        seen: set = set()

        for match in _CITATION_RE.finditer(text or ""):
            law = match.group(1)
            article_text = match.group(2)
            sub = match.group(3)
            try:
                article_no = normalize_article_number(article_text)
            except (ValueError, TypeError):
                issues.append({"law": law, "article": article_text, "issue": "条号无法解析", "raw": match.group(0)})
                continue
            key_base = (normalize_law_name(law), article_no)
            if (key_base, sub) in seen:
                continue
            seen.add((key_base, sub))
            found = None
            for status in allow_statuses:
                candidate = registry["laws"].get(self._registry_key(law, article_no, status))
                if candidate:
                    found = candidate
                    break
            citation = {
                "raw": match.group(0),
                "law": law,
                "law_normalized": key_base[0],
                "article_no": article_no,
                "article_cn": article_label(article_no),
                "status": found.get("status") if found else None,
                "source_tier": found.get("source_tier") if found else None,
            }
            citations.append(citation)
            if found is None:
                issues.append(dict(citation, issue="未核验：本案 verified_laws.json 无此条快照"))
                continue
            if found.get("repealed"):
                issues.append(
                    dict(citation, issue="已废止：{}".format(found.get("repeal_reason") or "快照标记为废止"))
                )
            if not found.get("text"):
                issues.append(dict(citation, issue="快照文本为空"))
            if found.get("version_date") and str(found["version_date"]) < "1949":
                issues.append(dict(citation, issue="版本日期异常"))

        if law_names:
            for law in law_names:
                pattern = re.compile(r"{}\s*第([零〇一二三四五六七八九十百千两0-9]{{1,8}})条".format(re.escape(law)))
                for match in pattern.finditer(text or ""):
                    try:
                        article_no = normalize_article_number(match.group(1))
                    except (ValueError, TypeError):
                        continue
                    key = (normalize_law_name(law), article_no)
                    if (key, None) in seen:
                        continue
                    seen.add((key, None))
                    found = None
                    for status in allow_statuses:
                        found = registry["laws"].get(self._registry_key(law, article_no, status)) or found
                    if not found:
                        issues.append(
                            {
                                "raw": match.group(0),
                                "law": law,
                                "law_normalized": key[0],
                                "article_no": article_no,
                                "issue": "未核验：无本案快照",
                                "status": None,
                                "source_tier": None,
                            }
                        )
                    elif found.get("repealed"):
                        issues.append(
                            {
                                "raw": match.group(0),
                                "law": law,
                                "law_normalized": key[0],
                                "article_no": article_no,
                                "issue": "已废止",
                                "status": found.get("status"),
                                "source_tier": found.get("source_tier"),
                            }
                        )

        report = {
            "ok": not issues,
            "issues": issues,
            "citations": citations,
            "checked": len(citations),
            "registry": str(self.registry_path),
            "note": "成稿所有《法名》第X条必须命中本案现行快照；行政案行为时法须显性标注版本。",
        }
        if strict and issues:
            raise LawGateError(
                "法条门禁未通过：{} 处引注未核验或已废止（{}）".format(
                    len(issues), "；".join(item.get("issue", "") for item in issues[:5])
                ),
                issues=issues,
            )
        return report

    def snapshot_age_warnings(self, max_days: int = 180) -> List[Dict[str, Any]]:
        warnings: List[Dict[str, Any]] = []
        now = _dt.datetime.now(_dt.timezone.utc)
        for record in self.list_registered():
            stamp = record.get("verified_at") or ""
            try:
                parsed = _dt.datetime.fromisoformat(stamp)
            except ValueError:
                continue
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=_dt.timezone.utc)
            if (now - parsed).days > max_days:
                warnings.append(
                    {
                        "law": record.get("law"),
                        "article_no": record.get("article_no"),
                        "verified_at": stamp,
                        "age_days": (now - parsed).days,
                    }
                )
        return warnings
