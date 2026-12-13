# -*- coding: utf-8 -*-
"""模块 7 · 标准法律文书母版生成器（``docx_builder.py``）

能力
----
1. **标准叙述式文书**：全角标点、三级自动编号（一、／（一）／1.）、
   仿宋正文首行缩进 2 字符、固定 29 磅行距、A4 公文版式；
2. **具状人署当事人本人**：起诉状/答辩状/上诉状/申请书落款只写当事人，
   不写代理律师；辩护词/代理词才写辩护人/代理人；
3. **提交法院证据目录**：只列拟提交的有利证据，严格过滤
   ``internal_only`` / ``adverse`` / ``weakness`` 等内部不利备注；
4. **法院空白要素表原位填格**：解析传入 ``.docx`` 的表格单元格，
   保留原表行高列宽与字体，只在原 run 内替换文本。

仅用标准库 ``zipfile`` + OpenXML 生成合法 ``.docx``。
"""

from __future__ import annotations

import copy
import datetime as _dt
import os
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

from .delivery_naming import (
    DeliveryManifest,
    format_deliverable_filename,
    infer_delivery_category,
    normalize_title,
)

__all__ = [
    "DocxBuildError",
    "to_fullwidth_punctuation",
    "date_to_chinese",
    "build_document",
    "markdown_to_docx",
    "build_pleading",
    "build_evidence_catalog",
    "fill_docx_template",
    "patch_docx",
    "docx_text",
    "validate_docx",
    "sanitize_evidence_for_court",
    "DeliveryManifest",
    "format_deliverable_filename",
    "infer_delivery_category",
    "normalize_title",
]

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

BODY_FONT = "仿宋"
TITLE_FONT = "方正小标宋简体"
HEADING_FONT = "黑体"
LATIN_FONT = "Times New Roman"
BODY_SIZE = 32  # 三号 16pt = 32 half-points
TABLE_SIZE = 21  # 10.5pt
LINE_TWIPS = 580  # 29pt × 20


class DocxBuildError(RuntimeError):
    """DOCX 生成或解析失败。"""


# ---------------------------------------------------------------------------
# 标点与日期
# ---------------------------------------------------------------------------


def to_fullwidth_punctuation(text: str) -> str:
    """将文书正文、标题与表格中的所有半角标点符号统一转换为中文全角符号。

    同时保护小数点（如 82.50）、行首序号（1.）、URL/邮箱、文件扩展名（.pdf）及内联高亮/加粗语法标记。
    """
    if not text:
        return ""
    # 剥离 Markdown 行内代码反引号，避免半角 ` 出现在正式法律文书中
    text = text.replace("`", "")
    text = text.replace("...", "……").replace("---", "——").replace("--", "——").replace("~", "～")
    # 保护内联格式控制符（==、<mark>、</mark>、**）以及 URL/邮箱/文件扩展名
    protected: List[str] = []

    def protect_token(match: re.Match) -> str:
        protected.append(match.group(0))
        return "\uE100{}\uE101".format(len(protected) - 1)

    text = re.sub(r"</?mark>|==|\*\*", protect_token, text, flags=re.I)
    text = re.sub(r"(?:https?://|www\.)[^\s，。；、）)]+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", protect_token, text)
    text = re.sub(
        r"(?i)\.(?:pdf|docx|doc|xlsx|xls|pptx|ppt|txt|png|jpe?g|gif|zip|rar|7z|md|json|csv|mp4|mp3|wav)\b",
        protect_token,
        text,
    )
    # 仅保护行首三级阿拉伯数字序号的句点“1.”“2.”（半角括号如 1) 一律转为全角“1）”）
    markers: List[str] = []

    def protect_marker(match: re.Match) -> str:
        markers.append(match.group(2))
        return "{}\x00PM{}\x00".format(match.group(1), len(markers) - 1)

    text = "\n".join(
        re.sub(r"^(\s*\d+)(\.)", protect_marker, line) for line in text.split("\n")
    )
    chars: List[str] = []
    double_quote_open = True
    single_quote_open = True
    for index, char in enumerate(text):
        previous = text[index - 1] if index > 0 else ""
        following = text[index + 1] if index + 1 < len(text) else ""
        if char == ",":
            chars.append("，")
        elif char == ".":
            if previous.isdigit() and following.isdigit():
                chars.append(".")
            elif previous.isascii() and previous.isalpha() and following.isascii() and following.isalpha():
                chars.append(".")
            else:
                chars.append("。")
        elif char == ";":
            chars.append("；")
        elif char == ":":
            chars.append("：")
        elif char == "!":
            chars.append("！")
        elif char == "?":
            chars.append("？")
        elif char == "(":
            chars.append("（")
        elif char == ")":
            chars.append("）")
        elif char == "[":
            chars.append("【")
        elif char == "]":
            chars.append("】")
        elif char == "{":
            chars.append("｛")
        elif char == "}":
            chars.append("｝")
        elif char == '"':
            chars.append("“" if double_quote_open else "”")
            double_quote_open = not double_quote_open
        elif char == "'":
            if previous.isascii() and previous.isalpha() and following.isascii() and following.isalpha():
                chars.append("'")
            else:
                chars.append("‘" if single_quote_open else "’")
                single_quote_open = not single_quote_open
        else:
            chars.append(char)
    result = "".join(chars)

    def restore_marker(match: re.Match) -> str:
        index = int(match.group(1))
        return markers[index] if index < len(markers) else match.group(0)

    result = re.sub(r"\x00PM(\d+)\x00", restore_marker, result)

    def restore_url(match: re.Match) -> str:
        index = int(match.group(1))
        return protected[index] if index < len(protected) else match.group(0)

    return re.sub(r"\uE100(\d+)\uE101", restore_url, result)


def _chinese_number(number: int) -> str:
    digits = "零一二三四五六七八九"
    if number == 0:
        return "零"
    if number < 10:
        return digits[number]
    if number < 20:
        return "十" + (digits[number % 10] if number % 10 else "")
    if number < 100:
        return digits[number // 10] + "十" + (digits[number % 10] if number % 10 else "")
    if number < 1000:
        hundreds, remainder = divmod(number, 100)
        text = digits[hundreds] + "百"
        if remainder == 0:
            return text
        if remainder < 10:
            return text + "零" + digits[remainder]
        return text + _chinese_number(remainder)
    return str(number)


def date_to_chinese(value: Any) -> str:
    """2026-12-06 → 二〇二六年十二月六日；已含中文则原样返回。"""
    if value is None or value == "":
        return ""
    text = str(value).strip()
    if re.search(r"[〇零一二三四五六七八九十]", text):
        return text
    match = re.match(r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})", text)
    if not match:
        return text
    year, month, day = match.groups()
    year_text = "".join("〇一二三四五六七八九"[int(digit)] for digit in year)
    return "{0}年{1}月{2}日".format(year_text, _chinese_number(int(month)), _chinese_number(int(day)))


# ---------------------------------------------------------------------------
# 静态 XML
# ---------------------------------------------------------------------------

_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>
  <Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>
  <Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
  <Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>
</Types>
"""

_ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>
</Relationships>
"""

_DOCUMENT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings" Target="settings.xml"/>
</Relationships>
"""

_STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:docDefaults>
    <w:rPrDefault>
      <w:rPr>
        <w:rFonts w:ascii="Times New Roman" w:eastAsia="仿宋" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>
        <w:sz w:val="32"/><w:szCs w:val="32"/>
        <w:lang w:val="en-US" w:eastAsia="zh-CN"/>
      </w:rPr>
    </w:rPrDefault>
    <w:pPrDefault>
      <w:pPr><w:spacing w:line="580" w:lineRule="exact"/><w:jc w:val="both"/></w:pPr>
    </w:pPrDefault>
  </w:docDefaults>
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/><w:qFormat/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Title">
    <w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="BodyText"/><w:qFormat/>
    <w:pPr><w:jc w:val="center"/><w:spacing w:before="0" w:after="240" w:line="580" w:lineRule="exact"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="方正小标宋简体" w:hAnsi="Times New Roman"/><w:b/><w:sz w:val="44"/><w:szCs w:val="44"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Subtitle">
    <w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/><w:next w:val="BodyText"/>
    <w:pPr><w:jc w:val="center"/><w:spacing w:before="0" w:after="240" w:line="580" w:lineRule="exact"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="楷体" w:hAnsi="Times New Roman"/><w:sz w:val="32"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Court">
    <w:name w:val="Court"/><w:basedOn w:val="Normal"/><w:next w:val="Title"/>
    <w:pPr><w:jc w:val="center"/><w:spacing w:before="0" w:after="120" w:line="580" w:lineRule="exact"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体" w:hAnsi="Times New Roman"/><w:sz w:val="36"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="BodyText"/><w:qFormat/>
    <w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120" w:line="580" w:lineRule="exact"/><w:ind w:left="0" w:leftChars="0" w:firstLine="0" w:firstLineChars="0"/><w:jc w:val="left"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="黑体" w:hAnsi="Times New Roman"/><w:b/><w:sz w:val="32"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="BodyText"/><w:qFormat/>
    <w:pPr><w:keepNext/><w:spacing w:before="180" w:after="80" w:line="580" w:lineRule="exact"/><w:ind w:left="0" w:leftChars="0" w:firstLine="0" w:firstLineChars="0"/><w:jc w:val="left"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="楷体" w:hAnsi="Times New Roman"/><w:b/><w:sz w:val="32"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading3">
    <w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:next w:val="BodyText"/><w:qFormat/>
    <w:pPr><w:keepNext/><w:spacing w:before="120" w:after="60" w:line="580" w:lineRule="exact"/><w:ind w:left="0" w:leftChars="0" w:firstLine="0" w:firstLineChars="0"/><w:jc w:val="left"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="仿宋" w:hAnsi="Times New Roman"/><w:b/><w:sz w:val="32"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="BodyText">
    <w:name w:val="Body Text"/><w:basedOn w:val="Normal"/><w:qFormat/>
    <w:pPr><w:spacing w:line="580" w:lineRule="exact"/><w:ind w:firstLineChars="200" w:firstLine="640"/><w:jc w:val="both"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="仿宋" w:hAnsi="Times New Roman"/><w:sz w:val="32"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Party">
    <w:name w:val="Party"/><w:basedOn w:val="Normal"/><w:next w:val="BodyText"/>
    <w:pPr><w:spacing w:line="580" w:lineRule="exact"/><w:ind w:left="0" w:leftChars="0" w:firstLine="0" w:firstLineChars="0"/><w:jc w:val="left"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="仿宋" w:hAnsi="Times New Roman"/><w:sz w:val="32"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Signature">
    <w:name w:val="Signature"/><w:basedOn w:val="Normal"/>
    <w:pPr><w:spacing w:before="240" w:line="580" w:lineRule="exact"/><w:ind w:left="0" w:leftChars="0" w:firstLine="0" w:firstLineChars="0"/><w:jc w:val="right"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="仿宋" w:hAnsi="Times New Roman"/><w:sz w:val="32"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="TableText">
    <w:name w:val="Table Text"/><w:basedOn w:val="Normal"/>
    <w:pPr><w:spacing w:line="360" w:lineRule="exact"/><w:ind w:left="0" w:leftChars="0" w:firstLine="0" w:firstLineChars="0"/><w:jc w:val="left"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="仿宋" w:hAnsi="Times New Roman"/><w:sz w:val="21"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="TableHeader">
    <w:name w:val="Table Header"/><w:basedOn w:val="TableText"/>
    <w:pPr><w:spacing w:line="360" w:lineRule="exact"/><w:ind w:left="0" w:leftChars="0" w:firstLine="0" w:firstLineChars="0"/><w:jc w:val="center"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="黑体" w:hAnsi="Times New Roman"/><w:b/><w:sz w:val="21"/></w:rPr>
  </w:style>
  <w:style w:type="table" w:default="1" w:styleId="TableNormal">
    <w:name w:val="Normal Table"/><w:uiPriority w:val="99"/><w:semiHidden/><w:unhideWhenUsed/>
    <w:tblPr><w:tblInd w:w="0" w:type="dxa"/><w:tblCellMar>
      <w:top w:w="0" w:type="dxa"/><w:left w:w="108" w:type="dxa"/>
      <w:bottom w:w="0" w:type="dxa"/><w:right w:w="108" w:type="dxa"/>
    </w:tblCellMar></w:tblPr>
  </w:style>
  <w:style w:type="table" w:styleId="TableGrid">
    <w:name w:val="Table Grid"/><w:basedOn w:val="TableNormal"/><w:uiPriority w:val="59"/><w:qFormat/>
    <w:tblPr><w:tblBorders>
      <w:top w:val="single" w:sz="4" w:space="0" w:color="000000"/>
      <w:left w:val="single" w:sz="4" w:space="0" w:color="000000"/>
      <w:bottom w:val="single" w:sz="4" w:space="0" w:color="000000"/>
      <w:right w:val="single" w:sz="4" w:space="0" w:color="000000"/>
      <w:insideH w:val="single" w:sz="4" w:space="0" w:color="000000"/>
      <w:insideV w:val="single" w:sz="4" w:space="0" w:color="000000"/>
    </w:tblBorders></w:tblPr>
  </w:style>
</w:styles>
"""

_NUMBERING_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:abstractNum w:abstractNumId="0">
    <w:nsid w:val="1A2B3C4D"/><w:multiLevelType w:val="multilevel"/><w:tmpl w:val="1A2B3C4D"/>
    <w:lvl w:ilvl="0">
      <w:start w:val="1"/><w:numFmt w:val="chineseCounting"/><w:suff w:val="nothing"/><w:lvlText w:val="%1、"/>
      <w:lvlJc w:val="left"/><w:pPr><w:ind w:left="0" w:leftChars="0" w:firstLine="0" w:firstLineChars="0"/></w:pPr>
      <w:rPr><w:rFonts w:eastAsia="黑体"/><w:b/></w:rPr>
    </w:lvl>
    <w:lvl w:ilvl="1">
      <w:start w:val="1"/><w:numFmt w:val="chineseCounting"/><w:suff w:val="nothing"/><w:lvlText w:val="（%2）"/>
      <w:lvlJc w:val="left"/><w:pPr><w:ind w:left="0" w:leftChars="0" w:firstLine="0" w:firstLineChars="0"/></w:pPr>
      <w:rPr><w:rFonts w:eastAsia="楷体"/><w:b/></w:rPr>
    </w:lvl>
    <w:lvl w:ilvl="2">
      <w:start w:val="1"/><w:numFmt w:val="decimal"/><w:suff w:val="nothing"/><w:lvlText w:val="%3."/>
      <w:lvlJc w:val="left"/><w:pPr><w:ind w:left="0" w:leftChars="0" w:firstLine="0" w:firstLineChars="0"/></w:pPr>
      <w:rPr><w:rFonts w:eastAsia="仿宋"/><w:b/></w:rPr>
    </w:lvl>
  </w:abstractNum>
  <w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>
</w:numbering>
"""

_SETTINGS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:zoom w:percent="100"/>
  <w:defaultTabStop w:val="420"/>
  <w:characterSpacingControl w:val="compressPunctuation"/>
  <w:compat>
    <w:compatSetting w:name="compatibilityMode" w:uri="http://schemas.microsoft.com/office/word" w:val="15"/>
  </w:compat>
  <w:themeFontLang w:val="en-US" w:eastAsia="zh-CN"/>
</w:settings>
"""


def _core_xml(title: str) -> str:
    now = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<dc:title>{}</dc:title><dc:creator>OpenLawyer</dc:creator><cp:lastModifiedBy>OpenLawyer</cp:lastModifiedBy>"
        '<dcterms:created xsi:type="dcterms:W3CDTF">{}</dcterms:created>'
        '<dcterms:modified xsi:type="dcterms:W3CDTF">{}</dcterms:modified>'
        "</cp:coreProperties>"
    ).format(escape(title), now, now)


_APP_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
 xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">
  <Application>OpenLawyer</Application><DocSecurity>0</DocSecurity><ScaleCrop>false</ScaleCrop>
  <Company></Company><LinksUpToDate>false</LinksUpToDate><SharedDoc>false</SharedDoc>
  <HyperlinksChanged>false</HyperlinksChanged><AppVersion>16.0300</AppVersion>
</Properties>
"""


# ---------------------------------------------------------------------------
# WordprocessingML 片段
# ---------------------------------------------------------------------------


_AUTO_HIGHLIGHT_BRACKET_RE = re.compile(
    r"(【(?:冲突|矛盾|异常|未提取|不能提取|断链|高亮|差额|疑点)[：:][^】]+】)"
)
_INLINE_TOKEN_RE = re.compile(
    r"(==.+?==|<mark>.+?</mark>|\*\*.+?\*\*|【(?:冲突|矛盾|异常|未提取|不能提取|断链|高亮|差额|疑点)[：:][^】]+】)"
)


def _run_xml(
    text: str,
    *,
    bold: bool = False,
    highlight: Optional[str] = None,
    font: Optional[str] = None,
    size: Optional[int] = None,
) -> str:
    props = [
        '<w:rFonts w:ascii="Times New Roman" w:eastAsia="{}" w:hAnsi="Times New Roman"/>'.format(
            escape(font or BODY_FONT, {'"': "&quot;"})
        )
    ]
    if bold:
        props.append("<w:b/>")
    props.append('<w:sz w:val="{}"/>'.format(size or BODY_SIZE))
    props.append('<w:szCs w:val="{}"/>'.format(size or BODY_SIZE))
    if highlight:
        props.append('<w:highlight w:val="{}"/>'.format(escape(highlight, {'"': "&quot;"})))
    return (
        "<w:r><w:rPr>{}</w:rPr><w:t xml:space=\"preserve\">{}</w:t></w:r>".format(
            "".join(props), escape(text)
        )
    )


def _runs_from_text(
    text: str,
    *,
    bold: bool = False,
    highlight: Optional[str] = None,
    font: Optional[str] = None,
    size: Optional[int] = None,
) -> str:
    if not text:
        return ""
    text = to_fullwidth_punctuation(text)
    pieces = _INLINE_TOKEN_RE.split(text)
    runs: List[str] = []
    for piece in pieces:
        if not piece:
            continue
        if piece.startswith("==") and piece.endswith("==") and len(piece) > 4:
            inner = piece[2:-2]
            if inner.startswith("**") and inner.endswith("**") and len(inner) > 4:
                runs.append(_run_xml(inner[2:-2], bold=True, highlight="yellow", font=font, size=size))
            else:
                runs.append(_runs_from_text(inner, bold=bold, highlight="yellow", font=font, size=size))
        elif piece.lower().startswith("<mark>") and piece.lower().endswith("</mark>") and len(piece) > 13:
            inner = piece[6:-7]
            runs.append(_runs_from_text(inner, bold=bold, highlight="yellow", font=font, size=size))
        elif piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
            inner = piece[2:-2]
            if inner.startswith("==") and inner.endswith("==") and len(inner) > 4:
                runs.append(_run_xml(inner[2:-2], bold=True, highlight="yellow", font=font, size=size))
            else:
                runs.append(_runs_from_text(inner, bold=True, highlight=highlight, font=font, size=size))
        elif _AUTO_HIGHLIGHT_BRACKET_RE.fullmatch(piece):
            runs.append(_run_xml(piece, bold=True, highlight="yellow", font=font, size=size))
        else:
            runs.append(_run_xml(piece, bold=bold, highlight=highlight, font=font, size=size))
    return "".join(runs)


def _paragraph_xml(
    text: str = "",
    *,
    style: str = "BodyText",
    bold: bool = False,
    align: Optional[str] = None,
    indent: bool = True,
    num_level: Optional[int] = None,
    size: Optional[int] = None,
    font: Optional[str] = None,
    space_before: Optional[int] = None,
    space_after: Optional[int] = None,
    runs_xml: Optional[str] = None,
) -> str:
    props = ['<w:pStyle w:val="{}"/>'.format(style)]
    if num_level is not None:
        props.append(
            '<w:numPr><w:ilvl w:val="{}"/><w:numId w:val="1"/></w:numPr>'.format(num_level)
        )
    if space_before is not None or space_after is not None:
        props.append(
            '<w:spacing w:before="{}" w:after="{}" w:line="{}" w:lineRule="exact"/>'.format(
                space_before or 0, space_after or 0, LINE_TWIPS
            )
        )
    else:
        props.append('<w:spacing w:line="{}" w:lineRule="exact"/>'.format(LINE_TWIPS))
    if indent:
        props.append('<w:ind w:firstLineChars="200" w:firstLine="640"/>')
    else:
        props.append('<w:ind w:left="0" w:leftChars="0" w:firstLine="0" w:firstLineChars="0"/>')
    if align:
        props.append('<w:jc w:val="{}"/>'.format(align))
    body = runs_xml if runs_xml is not None else _runs_from_text(text, bold=bold, font=font, size=size)
    return "<w:p><w:pPr>{}</w:pPr>{}</w:p>".format("".join(props), body)


def _empty_paragraph() -> str:
    return '<w:p><w:pPr><w:spacing w:line="580" w:lineRule="exact"/></w:pPr></w:p>'


def _table_cell(text: str, width: int, *, header: bool = False) -> str:
    style = "TableHeader" if header else "TableText"
    shade = '<w:shd w:val="clear" w:color="auto" w:fill="D9D9D9"/>' if header else ""
    return (
        "<w:tc><w:tcPr><w:tcW w:w=\"{width}\" w:type=\"dxa\"/>{shade}"
        "<w:vAlign w:val=\"center\"/></w:tcPr>"
        "<w:p><w:pPr><w:pStyle w:val=\"{style}\"/><w:spacing w:line=\"360\" w:lineRule=\"exact\"/>"
        "<w:ind w:left=\"0\" w:firstLine=\"0\"/><w:jc w:val=\"{align}\"/></w:pPr>"
        "{runs}</w:p></w:tc>"
    ).format(
        width=width,
        shade=shade,
        style=style,
        align="center" if header else "left",
        runs=_runs_from_text(text, bold=header, font=HEADING_FONT if header else BODY_FONT, size=TABLE_SIZE),
    )


def _table_xml(headers: Sequence[str], rows: Sequence[Sequence[str]], widths: Sequence[int]) -> str:
    grid = "".join('<w:gridCol w:w="{}"/>'.format(width) for width in widths)
    header_cells = "".join(_table_cell(str(cell), widths[index], header=True) for index, cell in enumerate(headers))
    body_rows = []
    for row in rows:
        cells = "".join(
            _table_cell(str(value), widths[index] if index < len(widths) else widths[-1])
            for index, value in enumerate(row)
        )
        body_rows.append("<w:tr>{}</w:tr>".format(cells))
    borders = (
        "<w:tblBorders>"
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
        '<w:left w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
        '<w:right w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
        "</w:tblBorders>"
    )
    return (
        "<w:tbl><w:tblPr><w:tblStyle w:val=\"TableGrid\"/><w:tblW w:w=\"0\" w:type=\"auto\"/>"
        "<w:tblLayout w:type=\"fixed\"/>{borders}<w:jc w:val=\"center\"/></w:tblPr>"
        "<w:tblGrid>{grid}</w:tblGrid>"
        "<w:tr><w:trPr><w:tblHeader/></w:trPr>{header}</w:tr>{rows}</w:tbl>"
        "<w:p><w:pPr><w:spacing w:line=\"120\" w:lineRule=\"exact\"/></w:pPr></w:p>"
    ).format(borders=borders, grid=grid, header=header_cells, rows="".join(body_rows))


def _sect_pr() -> str:
    return (
        "<w:sectPr><w:pgSz w:w=\"11906\" w:h=\"16838\"/>"
        "<w:pgMar w:top=\"1440\" w:right=\"1800\" w:bottom=\"1440\" w:left=\"1800\" "
        "w:header=\"851\" w:footer=\"992\" w:gutter=\"0\"/>"
        "<w:cols w:space=\"425\"/><w:docGrid w:type=\"lines\" w:linePitch=\"580\"/></w:sectPr>"
    )


# ---------------------------------------------------------------------------
# 标准文书生成
# ---------------------------------------------------------------------------


def _party_lines(parties: Sequence[Any]) -> List[str]:
    lines: List[str] = []
    for party in parties or []:
        if isinstance(party, str):
            lines.append(to_fullwidth_punctuation(party))
            continue
        if isinstance(party, dict):
            label = party.get("label") or party.get("角色") or ""
            name = party.get("name") or party.get("姓名") or party.get("名称") or ""
            details = party.get("details") or party.get("信息") or ""
            line = "{}：{}{}".format(label, name, "，" + details if details else "")
            lines.append(to_fullwidth_punctuation(line))
    return lines


def _signature_party(spec: Dict[str, Any]) -> Tuple[str, str]:
    signature = spec.get("signature") or {}
    label = signature.get("label") or "具状人"
    parties = spec.get("parties") or []
    first_name = ""
    if parties:
        first = parties[0]
        first_name = first if isinstance(first, str) else (first.get("name") or first.get("姓名") or "")
    if label in ("具状人", "申请人", "上诉人", "原告"):
        party = signature.get("party") or first_name
        return label, party
    agent = signature.get("agent") or spec.get("lawyer") or ""
    return label, signature.get("party") or agent or first_name


def build_document(spec: Dict[str, Any], out_path: Any) -> Dict[str, Any]:
    """标准叙述式法律文书生成。

    ``spec`` 字段：``title``、``subtitle``、``court``、``parties``、
    ``sections``（``[{heading, level, paragraphs}]``）、``signature``、
    ``attachments``、``auto_number``。
    """
    body: List[str] = []
    court = spec.get("court") or spec.get("court_name") or ""
    if court:
        body.append(
            _paragraph_xml(
                to_fullwidth_punctuation(court),
                style="Court",
                align="center",
                indent=False,
                size=36,
                font="宋体",
                space_before=0,
                space_after=120,
            )
        )
    title = spec.get("title") or "法律文书"
    body.append(
        _paragraph_xml(
            to_fullwidth_punctuation(title),
            style="Title",
            align="center",
            indent=False,
            bold=True,
            size=44,
            font=TITLE_FONT,
            space_before=0,
            space_after=240,
        )
    )
    subtitle = spec.get("subtitle") or spec.get("case_no") or ""
    if subtitle:
        body.append(
            _paragraph_xml(
                to_fullwidth_punctuation(subtitle),
                style="Subtitle",
                align="center",
                indent=False,
                size=32,
                font="楷体",
                space_before=0,
                space_after=240,
            )
        )
    for line in _party_lines(spec.get("parties") or []):
        body.append(_paragraph_xml(line, style="Party", indent=False))

    auto_number = bool(spec.get("auto_number", True))
    sections = spec.get("sections") or []
    if not sections and spec.get("paragraphs"):
        sections = [{"heading": "", "level": 1, "paragraphs": spec["paragraphs"]}]
    for section in sections:
        heading = section.get("heading") or ""
        level = int(section.get("level") or 1)
        if heading:
            already_numbered = bool(
                re.match(r"^\s*(?:[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）|\d+[.、])", heading)
            )
            body.append(
                _paragraph_xml(
                    to_fullwidth_punctuation(heading),
                    style="Heading{}".format(min(max(level, 1), 3)),
                    indent=False,
                    bold=True,
                    num_level=(min(max(level, 1), 3) - 1) if (auto_number and not already_numbered) else None,
                    space_before=240,
                    space_after=120,
                )
            )
        for paragraph in section.get("paragraphs") or []:
            if isinstance(paragraph, dict):
                text = paragraph.get("text") or ""
                if paragraph.get("type") == "table":
                    body.append(
                        _table_xml(
                            paragraph.get("headers") or [],
                            paragraph.get("rows") or [],
                            paragraph.get("widths") or [1600] * len(paragraph.get("headers") or []),
                        )
                    )
                    continue
                body.append(
                    _paragraph_xml(
                        to_fullwidth_punctuation(text),
                        style=paragraph.get("style", "BodyText"),
                        indent=bool(paragraph.get("indent", True)),
                        bold=bool(paragraph.get("bold", False)),
                        align=paragraph.get("align"),
                    )
                )
            else:
                body.append(_paragraph_xml(to_fullwidth_punctuation(str(paragraph)), style="BodyText"))

    signature = spec.get("signature") or {}
    if signature or spec.get("signature_required", True):
        label, party = _signature_party(spec)
        if party:
            body.append(
                _paragraph_xml(
                    "{}：{}".format(label, to_fullwidth_punctuation(party)),
                    style="Signature",
                    align="right",
                    indent=False,
                    space_before=240,
                )
            )
        date_value = signature.get("date") or spec.get("date") or _dt.date.today()
        body.append(
            _paragraph_xml(
                date_to_chinese(date_value),
                style="Signature",
                align="right",
                indent=False,
            )
        )

    attachments = spec.get("attachments") or []
    if attachments:
        body.append(_paragraph_xml("附：", style="BodyText", indent=False))
        for index, item in enumerate(attachments, start=1):
            body.append(
                _paragraph_xml(
                    "{}. {}".format(index, to_fullwidth_punctuation(str(item))),
                    style="BodyText",
                )
            )

    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="{}" xmlns:r="{}">'
        "<w:body>{}{}</w:body></w:document>"
    ).format(W_NS, R_NS, "".join(body), _sect_pr())
    _write_docx(out_path, document, title)
    return {
        "path": str(Path(out_path).resolve()),
        "title": title,
        "paragraphs": len(body),
        "auto_number": auto_number,
    }


def _markdown_table(lines: Sequence[str]) -> Optional[Dict[str, Any]]:
    """把连续的 Markdown 管道表格行转成 build_document 的 table 段落。"""
    rows: List[List[str]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if not cells:
            continue
        if all(re.match(r"^:?-{3,}:?$", cell) for cell in cells if cell):
            continue
        rows.append(cells)
    if len(rows) < 2:
        return None
    width = max(len(row) for row in rows)
    normalized = [row + [""] * (width - len(row)) for row in rows]
    headers = [to_fullwidth_punctuation(cell) for cell in normalized[0]]
    body = [[to_fullwidth_punctuation(cell) for cell in row] for row in normalized[1:]]
    return {
        "type": "table",
        "headers": headers,
        "rows": body,
        "widths": [max(900, int(7800 / max(1, width)))] * width,
    }


def markdown_to_docx(
    md_text_or_path: Any,
    out_path: Any,
    *,
    title: Optional[str] = None,
) -> Dict[str, Any]:
    """把 Markdown 转成标准公文母版 DOCX。

    支持 ``#`` / ``##`` / ``###`` 标题、普通段落、无序列表、Markdown
    ``| 表格 |``（含分隔行）。表格使用灰底加粗表头与边框；正文由
    :func:`build_document` 统一做全角标点、仿宋缩进与 29 磅行距。
    """
    source: Optional[Path] = None
    text = ""
    if isinstance(md_text_or_path, (str, os.PathLike)):
        raw_value = str(md_text_or_path)
        if "\n" not in raw_value and len(raw_value) < 4096:
            try:
                candidate = Path(raw_value).expanduser()
                if candidate.is_file():
                    source = candidate
                    text = candidate.read_text(encoding="utf-8")
            except OSError:
                source = None
    if not text and source is None:
        text = str(md_text_or_path or "")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    sections: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    pending: List[str] = []
    heading_count = 0
    table_count = 0
    title_text = title or ""

    def ensure_section(heading: str = "", level: int = 1) -> Dict[str, Any]:
        nonlocal current
        current = {"heading": heading, "level": level, "paragraphs": []}
        sections.append(current)
        return current

    def flush_paragraph() -> None:
        nonlocal pending
        if not pending:
            return
        joined = "".join(part.strip() for part in pending).strip()
        pending = []
        if not joined:
            return
        if current is None:
            ensure_section("", 1)
        current["paragraphs"].append(joined)

    index = 0
    while index < len(lines):
        raw = lines[index]
        line = raw.strip()
        if not line:
            flush_paragraph()
            index += 1
            continue
        heading_match = re.match(r"^(#{1,3})\s+(.+?)\s*$", line)
        if heading_match:
            flush_paragraph()
            level = len(heading_match.group(1))
            heading = heading_match.group(2).strip()
            heading_count += 1
            if level == 1 and not title_text and not sections:
                title_text = heading
            else:
                ensure_section(heading, min(level, 3))
            index += 1
            continue
        if line.startswith("|") and index + 1 < len(lines):
            lookahead = lines[index + 1].strip()
            if lookahead.startswith("|") and any(re.match(r"^:?-{3,}:?$", cell.strip()) for cell in lookahead.strip("|").split("|")):
                flush_paragraph()
                table_lines = []
                while index < len(lines) and lines[index].strip().startswith("|"):
                    table_lines.append(lines[index])
                    index += 1
                table = _markdown_table(table_lines)
                if table:
                    if current is None:
                        ensure_section("", 1)
                    current["paragraphs"].append(table)
                    table_count += 1
                continue
        list_match = re.match(r"^[-*+]\s+(.+)$", line)
        if list_match:
            flush_paragraph()
            if current is None:
                ensure_section("", 1)
            current["paragraphs"].append("· " + list_match.group(1).strip())
            index += 1
            continue
        if re.match(r"^\d+[.)]\s+", line):
            flush_paragraph()
            if current is None:
                ensure_section("", 1)
            current["paragraphs"].append(line)
            index += 1
            continue
        pending.append(line)
        index += 1
    flush_paragraph()
    if not sections:
        ensure_section("", 1)
    spec = {
        "title": title_text or "文档",
        "sections": sections,
        "auto_number": False,
        "signature_required": False,
    }
    result = build_document(spec, out_path)
    result.update({"headings": heading_count, "tables": table_count, "source": str(source) if source is not None and source.is_file() else None})
    return result


def build_pleading(spec: Dict[str, Any], out_path: Any) -> Dict[str, Any]:
    """起诉状/答辩状/上诉状等诉讼文书（具状人自动署当事人本人）。"""
    payload = dict(spec)
    if payload.get("signature_required", True):
        payload.setdefault("signature", {})
        if "label" not in payload["signature"]:
            payload["signature"]["label"] = "具状人"
    return build_document(payload, out_path)


def _write_docx(out_path: Any, document_xml: str, title: str) -> None:
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".tmp")
    with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _CONTENT_TYPES)
        archive.writestr("_rels/.rels", _ROOT_RELS)
        archive.writestr("docProps/core.xml", _core_xml(title))
        archive.writestr("docProps/app.xml", _APP_XML)
        archive.writestr("word/document.xml", document_xml)
        archive.writestr("word/styles.xml", _STYLES_XML)
        archive.writestr("word/numbering.xml", _NUMBERING_XML)
        archive.writestr("word/settings.xml", _SETTINGS_XML)
        archive.writestr("word/_rels/document.xml.rels", _DOCUMENT_RELS)
    os.replace(temp, target)


# ---------------------------------------------------------------------------
# 提交法院证据目录
# ---------------------------------------------------------------------------

_INTERNAL_KEYS = ("weakness", "internal_note", "internal_only", "adverse", "risk", "弱点", "内部", "不利")


def _entry_is_submittable(entry: Dict[str, Any]) -> bool:
    if entry.get("use_in_court") is False or entry.get("submit") is False:
        return False
    if entry.get("internal_only") or entry.get("adverse"):
        return False
    for key in ("weakness", "internal_note", "弱点", "内部备注", "不利分析"):
        value = entry.get(key)
        if value is not None and str(value).strip() not in ("", "无", "none", "None", "NULL"):
            return False
    return True


def sanitize_evidence_for_court(entries: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """过滤内部不利备注，只保留可提交法院的证据条目。"""
    result: List[Dict[str, Any]] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        if not _entry_is_submittable(entry):
            continue
        clean = {}
        for key, value in entry.items():
            if any(marker in str(key) for marker in _INTERNAL_KEYS):
                continue
            if isinstance(value, str):
                value = re.sub(r"【内部[^】]*】", "", value)
                value = re.sub(r"弱点在于[^；。]*[；。]?", "", value)
            clean[key] = value
        result.append(clean)
    return result


def build_evidence_catalog(
    entries: Sequence[Dict[str, Any]],
    out_path: Any,
    *,
    case_caption: str = "",
    court: str = "",
    submitter: str = "",
    date: Any = None,
    columns: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """生成《提交法院证据目录》，严格隔离内部弱点分析。"""
    headers = list(columns or ["序号", "证据名称", "证明目的", "页码/来源", "备注"])
    widths = [700, 2300, 3000, 1500, 806]
    clean_entries = sanitize_evidence_for_court(entries)
    rows: List[List[str]] = []
    for index, entry in enumerate(clean_entries, start=1):
        name = entry.get("name") or entry.get("证据名称") or entry.get("title") or ""
        purpose = entry.get("purpose") or entry.get("证明目的") or entry.get("proves") or ""
        page = entry.get("page") or entry.get("pages") or entry.get("pdf_page_range") or ""
        note = entry.get("note") or entry.get("备注") or entry.get("original_status") or ""
        if isinstance(page, (list, tuple)):
            page = "{}-{}".format(page[0], page[1])
        rows.append(
            [
                str(entry.get("seq") or index),
                to_fullwidth_punctuation(str(name)),
                to_fullwidth_punctuation(str(purpose)),
                str(page),
                to_fullwidth_punctuation(str(note)),
            ]
        )
    body: List[str] = []
    if court:
        body.append(_paragraph_xml(to_fullwidth_punctuation(court), style="Court", align="center", indent=False, size=36, font="宋体", space_before=0, space_after=120))
    body.append(
        _paragraph_xml(
            "证据目录",
            style="Title",
            align="center",
            indent=False,
            bold=True,
            size=44,
            font=TITLE_FONT,
            space_before=0,
            space_after=240,
        )
    )
    if case_caption:
        body.append(_paragraph_xml(to_fullwidth_punctuation(case_caption), style="Subtitle", align="center", indent=False))
    body.append(_paragraph_xml("", style="BodyText", indent=False))
    body.append(_table_xml(headers, rows, widths))
    if submitter:
        body.append(
            _paragraph_xml(
                "提交人：{}".format(to_fullwidth_punctuation(submitter)),
                style="Signature",
                align="right",
                indent=False,
                space_before=240,
            )
        )
    body.append(
        _paragraph_xml(
            date_to_chinese(date or _dt.date.today()),
            style="Signature",
            align="right",
            indent=False,
        )
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="{}" xmlns:r="{}"><w:body>{}{}</w:body></w:document>'
    ).format(W_NS, R_NS, "".join(body), _sect_pr())
    _write_docx(out_path, document, "证据目录")
    return {
        "path": str(Path(out_path).resolve()),
        "submitted": len(rows),
        "filtered": len(entries or []) - len(rows),
        "headers": headers,
    }


# ---------------------------------------------------------------------------
# 法院空白要素表原位填格
# ---------------------------------------------------------------------------


def _local_name(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _normalize_label(text: str) -> str:
    return re.sub(r"[\s：:＊*（）()]|必填|选填", "", text or "")


def _set_cell_text(cell: Any, text: str, w_ns: str) -> None:
    import xml.etree.ElementTree as ET

    w = "{{{}}}".format(w_ns)
    paragraphs = cell.findall(w + "p")
    if not paragraphs:
        paragraph = ET.SubElement(cell, w + "p")
        paragraphs = [paragraph]
    paragraph = paragraphs[0]
    for extra in paragraphs[1:]:
        cell.remove(extra)
    runs = paragraph.findall(w + "r")
    run_props = None
    if runs:
        props = runs[0].find(w + "rPr")
        if props is not None:
            run_props = copy.deepcopy(props)
    for run in runs:
        paragraph.remove(run)
    run = ET.SubElement(paragraph, w + "r")
    if run_props is not None:
        run.append(run_props)
    else:
        props = ET.SubElement(run, w + "rPr")
        fonts = ET.SubElement(props, w + "rFonts")
        fonts.set(w + "eastAsia", BODY_FONT)
        size = ET.SubElement(props, w + "sz")
        size.set(w + "val", str(TABLE_SIZE))
    text_node = ET.SubElement(run, w + "t")
    text_node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    text_node.text = to_fullwidth_punctuation(text)


def _cell_text(cell: Any, w_ns: str) -> str:
    w = "{{{}}}".format(w_ns)
    return "".join(node.text or "" for node in cell.iter(w + "t")).strip()


def fill_docx_template(template_path: Any, fields: Dict[str, Any], out_path: Any) -> Dict[str, Any]:
    """把字段原位填入法院空白要素表，保留原表格行高列宽与字体。"""
    import xml.etree.ElementTree as ET

    source = Path(template_path)
    if not source.exists():
        raise DocxBuildError("模板不存在: {}".format(source))
    for prefix, uri in (
        ("w", W_NS),
        ("r", R_NS),
        ("wp", "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"),
        ("a", "http://schemas.openxmlformats.org/drawingml/2006/main"),
        ("pic", "http://schemas.openxmlformats.org/drawingml/2006/picture"),
        ("mc", "http://schemas.openxmlformats.org/markup-compatibility/2006"),
        ("wps", "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"),
        ("w14", "http://schemas.microsoft.com/office/word/2010/wordml"),
    ):
        try:
            ET.register_namespace(prefix, uri)
        except ValueError:
            pass

    try:
        with zipfile.ZipFile(source) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        if "word/document.xml" not in entries:
            raise DocxBuildError("不是合法的 .docx：缺少 word/document.xml")
        root = ET.fromstring(entries["word/document.xml"])
    except (zipfile.BadZipFile, ET.ParseError, KeyError) as exc:
        raise DocxBuildError("模板无法解析: {}".format(exc)) from exc
    ns = {"w": W_NS}
    fields_norm = {
        _normalize_label(str(key)): ("" if value is None else str(value))
        for key, value in (fields or {}).items()
    }
    filled: List[str] = []

    for table in root.findall(".//w:tbl", ns):
        for row in table.findall("w:tr", ns):
            cells = row.findall("w:tc", ns)
            for index, cell in enumerate(cells):
                label = _cell_text(cell, W_NS)
                key = _normalize_label(label)
                if key not in fields_norm:
                    continue
                value = fields_norm[key]
                target = None
                if index + 1 < len(cells):
                    next_text = _cell_text(cells[index + 1], W_NS)
                    if not next_text or re.fullmatch(r"[_＿\s]*", next_text) or "{{" in next_text:
                        target = cells[index + 1]
                if target is None:
                    target = cell
                    if "：" in label or ":" in label:
                        prefix = re.split(r"[：:]", label, maxsplit=1)[0]
                        value = "{}：{}".format(prefix, value)
                _set_cell_text(target, value, W_NS)
                filled.append(key)

    # 段落中的 {{key}} 占位符
    for text_node in root.iter("{{{}}}t".format(W_NS)):
        if not text_node.text:
            continue
        updated = text_node.text
        for key, value in fields_norm.items():
            for placeholder in ("{{" + key + "}}", "【" + key + "】", "____" + key + "____"):
                if placeholder in updated:
                    updated = updated.replace(placeholder, value)
        if updated != text_node.text:
            text_node.text = updated

    new_xml = ET.tostring(root, encoding="UTF-8", xml_declaration=True)
    entries["word/document.xml"] = new_xml
    target_path = Path(out_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    temp = target_path.with_suffix(target_path.suffix + ".tmp")
    with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    os.replace(temp, target_path)
    return {
        "path": str(target_path.resolve()),
        "filled_fields": sorted(set(filled)),
        "filled_count": len(set(filled)),
        "missing_fields": sorted(set(fields_norm) - set(filled)),
    }



# ---------------------------------------------------------------------------
# 原位修补（P0-1）：仅改目标 run/段落/表格单元格，完整保留其它 ZIP 成员
# ---------------------------------------------------------------------------

_W_QN = "{{{}}}".format(W_NS)


def _docx_text(paragraph: Any) -> str:
    return "".join(node.text or "" for node in paragraph.iter(_W_QN + "t"))


def _docx_first_rpr(paragraph: Any) -> Any:
    run = paragraph.find(_W_QN + "r")
    if run is None:
        return None
    props = run.find(_W_QN + "rPr")
    return copy.deepcopy(props) if props is not None else None


def _docx_new_run(paragraph: Any, text: str, rpr: Any = None, highlight: bool = False) -> Any:
    run = ET.SubElement(paragraph, _W_QN + "r")
    if rpr is not None:
        run.append(copy.deepcopy(rpr))
    props = run.find(_W_QN + "rPr")
    if props is None:
        props = ET.SubElement(run, _W_QN + "rPr")
    if highlight:
        for old in props.findall(_W_QN + "highlight"):
            props.remove(old)
        node = ET.SubElement(props, _W_QN + "highlight")
        node.set(_W_QN + "val", "yellow")
    node = ET.SubElement(run, _W_QN + "t")
    node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    node.text = text
    return run


def _docx_set_paragraph(paragraph: Any, text: str, *, highlight: bool = False) -> None:
    props = _docx_first_rpr(paragraph)
    ppr = paragraph.find(_W_QN + "pPr")
    for child in list(paragraph):
        if child is ppr:
            continue
        paragraph.remove(child)
    _docx_new_run(paragraph, text, props, highlight)


def _docx_marker_text(text: str, highlight: bool = False) -> Tuple[str, bool]:
    highlight = highlight or "==" in text or "【冲突" in text or "【未提取" in text
    clean = re.sub(r"==([^=]+)==", r"\1", str(text or ""))
    return to_fullwidth_punctuation(clean), highlight


def _docx_heading_scope(paragraphs: Sequence[Any], scope: str) -> List[Any]:
    if not scope:
        return list(paragraphs)
    start = None
    for index, paragraph in enumerate(paragraphs):
        if scope in _docx_text(paragraph):
            start = index
            break
    if start is None:
        raise DocxBuildError("找不到 heading_scope: {!r}".format(scope))
    result = []
    for paragraph in paragraphs[start + 1:]:
        style = paragraph.find(_W_QN + "pPr/" + _W_QN + "pStyle")
        if style is not None and str(style.get(_W_QN + "val") or "").lower().startswith("heading"):
            break
        result.append(paragraph)
    return result


def _docx_pick(items: Sequence[Any], index: Any, *, default: int = 0) -> Any:
    if not items:
        raise DocxBuildError("目标集合为空")
    if index is None:
        return items[default]
    value = int(index)
    if 0 <= value < len(items):
        return items[value]
    if 1 <= value <= len(items):
        return items[value - 1]
    raise DocxBuildError("索引越界: {}".format(index))


def _docx_table_cell(table: Any, row_match: Optional[Dict[str, Any]], row_index: Any, col_index: Any, col_name: Any) -> Any:
    rows = table.findall(_W_QN + "tr")
    if not rows:
        raise DocxBuildError("Word 表格没有行")
    headers = [_docx_text(cell).strip() for cell in rows[0].findall(_W_QN + "tc")]
    target_row = None
    if row_match:
        for row in rows[1:]:
            cells = row.findall(_W_QN + "tc")
            ok = True
            for key, value in row_match.items():
                if key not in headers:
                    ok = False
                    break
                position = headers.index(key)
                if position >= len(cells) or _docx_text(cells[position]).strip() != str(value).strip():
                    ok = False
                    break
            if ok:
                target_row = row
                break
    else:
        target_row = _docx_pick(rows, row_index)
    if target_row is None:
        raise DocxBuildError("找不到 Word 表格目标行")
    cells = target_row.findall(_W_QN + "tc")
    if col_name is not None:
        for index, header in enumerate(headers):
            if header == str(col_name):
                return _docx_pick(cells, index)
        raise DocxBuildError("找不到 Word 表格列名: {}".format(col_name))
    return _docx_pick(cells, col_index)


def _docx_set_table_cell(cell: Any, text: str, *, highlight: bool = False) -> None:
    paragraphs = cell.findall(_W_QN + "p")
    if not paragraphs:
        paragraphs = [ET.SubElement(cell, _W_QN + "p")]
    paragraph = paragraphs[0]
    for extra in paragraphs[1:]:
        cell.remove(extra)
    _docx_set_paragraph(paragraph, text, highlight=highlight)


def patch_docx(source_docx: Any, patches: Sequence[Dict[str, Any]], out_docx: Any) -> Dict[str, Any]:
    """以原 docx 为基底原位修改，保留页边距、页眉页脚、批注、图片与未改段落。"""
    import xml.etree.ElementTree as ET

    source = Path(source_docx).expanduser().resolve()
    target = Path(out_docx).expanduser().resolve()
    if not source.is_file():
        raise DocxBuildError("源 DOCX 不存在: {}".format(source))
    if source == target:
        raise DocxBuildError("patch_docx 禁止覆盖源文件，请输出 _V(n+1) 新文件")
    if not isinstance(patches, Sequence) or isinstance(patches, (str, bytes, dict)):
        raise DocxBuildError("patches 必须是数组")
    for prefix, uri in (("w", W_NS), ("r", R_NS)):
        try:
            ET.register_namespace(prefix, uri)
        except ValueError:
            pass
    try:
        with zipfile.ZipFile(source) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        if "word/document.xml" not in entries:
            raise DocxBuildError("不是合法 .docx：缺少 word/document.xml")
        root = ET.fromstring(entries["word/document.xml"])
    except (zipfile.BadZipFile, ET.ParseError) as exc:
        raise DocxBuildError("源 DOCX 无法解析: {}".format(exc)) from exc
    body = root.find(_W_QN + "body")
    if body is None:
        raise DocxBuildError("文档缺少 w:body")
    applied = 0
    for index, patch in enumerate(patches, start=1):
        if not isinstance(patch, dict):
            raise DocxBuildError("patches[{}] 必须是对象".format(index))
        operation = str(patch.get("op") or "replace_text").lower()
        if operation == "replace_text":
            find = str(patch.get("find") or "")
            if not find:
                raise DocxBuildError("replace_text 缺少 find")
            paragraphs = body.findall(".//" + _W_QN + "p")
            scope = str(patch.get("heading_scope") or "")
            if scope:
                paragraphs = _docx_heading_scope(paragraphs, scope)
            target_paragraph = None
            if patch.get("paragraph_index") is not None:
                target_paragraph = _docx_pick(paragraphs, patch.get("paragraph_index"))
                if find not in _docx_text(target_paragraph):
                    target_paragraph = None
            if target_paragraph is None:
                for paragraph in paragraphs:
                    if find in _docx_text(paragraph):
                        target_paragraph = paragraph
                        break
            if target_paragraph is None:
                raise DocxBuildError("找不到 replace_text 目标: {!r}".format(find))
            text, highlight = _docx_marker_text(str(patch.get("replace") or ""), patch.get("highlight") == "yellow")
            _docx_set_paragraph(target_paragraph, text, highlight=highlight)
            applied += 1
        elif operation == "insert_after":
            anchor_text = str(patch.get("anchor_text") or "")
            paragraphs = body.findall(".//" + _W_QN + "p")
            if patch.get("paragraph_index") is not None:
                anchor = _docx_pick(paragraphs, patch.get("paragraph_index"))
            else:
                anchor = None
                for paragraph in paragraphs:
                    if anchor_text and anchor_text in _docx_text(paragraph):
                        anchor = paragraph
                        break
            if anchor is None:
                raise DocxBuildError("找不到 insert_after 锚点: {!r}".format(anchor_text))
            text, highlight = _docx_marker_text(str(patch.get("text") or ""), patch.get("highlight") == "yellow")
            new_paragraph = ET.Element(_W_QN + "p")
            ppr = anchor.find(_W_QN + "pPr")
            if ppr is not None:
                new_paragraph.append(copy.deepcopy(ppr))
            _docx_new_run(new_paragraph, text, _docx_first_rpr(anchor), highlight)
            children = list(body)
            position = children.index(anchor)
            body.insert(position + 1, new_paragraph)
            applied += 1
        elif operation == "set_table_cell":
            tables = body.findall(".//" + _W_QN + "tbl")
            table = _docx_pick(tables, patch.get("table_index"))
            cell = _docx_table_cell(
                table,
                patch.get("row_match") if isinstance(patch.get("row_match"), dict) else None,
                patch.get("row_index"),
                patch.get("col_index"),
                patch.get("col_name"),
            )
            text, highlight = _docx_marker_text(str(patch.get("value") or ""), patch.get("highlight") == "yellow")
            _docx_set_table_cell(cell, text, highlight=highlight)
            applied += 1
        elif operation == "delete_paragraph":
            paragraphs = body.findall(".//" + _W_QN + "p")
            target_paragraph = None
            if patch.get("paragraph_index") is not None:
                target_paragraph = _docx_pick(paragraphs, patch.get("paragraph_index"))
            else:
                match_text = str(patch.get("match_text") or patch.get("find") or "")
                for paragraph in paragraphs:
                    if match_text and match_text in _docx_text(paragraph):
                        target_paragraph = paragraph
                        break
            if target_paragraph is None:
                raise DocxBuildError("找不到待删除段落")
            parent = None
            for candidate in body.iter():
                if target_paragraph in list(candidate):
                    parent = candidate
                    break
            if parent is None:
                raise DocxBuildError("待删除段落没有父节点")
            parent.remove(target_paragraph)
            applied += 1
        else:
            raise DocxBuildError("未知 patch op: {}".format(operation))
    entries["word/document.xml"] = ET.tostring(root, encoding="UTF-8", xml_declaration=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    os.replace(temp, target)
    return {"ok": True, "source": str(source), "out": str(target), "applied": applied}


# ---------------------------------------------------------------------------
# 读取与校验
# ---------------------------------------------------------------------------


def docx_text(path: Any) -> str:
    """提取 docx 全部文本（段落与表格按文档顺序）。"""
    import xml.etree.ElementTree as ET

    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    namespace = {"w": W_NS}
    parts: List[str] = []
    for paragraph in root.findall(".//w:body//w:p", namespace):
        text = "".join(node.text or "" for node in paragraph.iter("{{{}}}t".format(W_NS)))
        if text:
            parts.append(text)
    return "\n".join(parts)


def validate_docx(path: Any, *, require_standard: bool = True) -> Dict[str, Any]:
    """校验 docx 可解压、XML 合法；``require_standard`` 时再查母版字体/行距/编号。"""
    import xml.etree.ElementTree as ET

    target = Path(path)
    errors: List[str] = []
    info: Dict[str, Any] = {"ok": False, "errors": errors}
    if not target.exists():
        errors.append("文件不存在")
        return info
    try:
        with zipfile.ZipFile(target) as archive:
            names = set(archive.namelist())
            required = {"[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/styles.xml"}
            missing = required - names
            if missing:
                errors.append("缺少部件: {}".format(", ".join(sorted(missing))))
            document = ET.fromstring(archive.read("word/document.xml"))
            styles = archive.read("word/styles.xml").decode("utf-8") if "word/styles.xml" in names else ""
            numbering = archive.read("word/numbering.xml").decode("utf-8") if "word/numbering.xml" in names else ""
            text = docx_text(target)
    except (zipfile.BadZipFile, ET.ParseError, KeyError) as exc:
        errors.append("无法解析 docx: {}".format(exc))
        return info

    if require_standard:
        if BODY_FONT not in styles:
            errors.append("styles.xml 未使用仿宋字体")
        if 'w:line="580"' not in styles:
            errors.append("styles.xml 未设置 29 磅固定行距（580 twips）")
        if "firstLineChars" not in styles:
            errors.append("styles.xml 未设置首行缩进 2 字符")
        if root_has_heading(document) and "chineseCounting" not in numbering:
            errors.append("存在标题但 numbering.xml 未配置中文自动编号")
    info.update(
        {
            "ok": not errors,
            "paragraphs": len(document.findall(".//{{{}}}p".format(W_NS))),
            "tables": len(document.findall(".//{{{}}}tbl".format(W_NS))),
            "text_length": len(text),
            "yellow_highlights": len(document.findall(".//{{{}}}highlight".format(W_NS))),
            "has_signature": "具状人" in text or "提交人" in text or "辩护人" in text,
        }
    )
    return info


def root_has_heading(document: Any) -> bool:
    for paragraph in document.iter("{{{}}}p".format(W_NS)):
        style = paragraph.find(".//{{{}}}pStyle".format(W_NS))
        if style is not None and (style.get("{{{}}}val".format(W_NS)) or "").startswith("Heading"):
            return True
    return False
