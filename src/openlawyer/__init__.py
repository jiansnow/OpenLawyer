# -*- coding: utf-8 -*-
"""OpenLawyer · 数字律师

全案种（刑事 / 民商事 / 劳动 / 行政 / 非诉）本地脱敏与「总分账」防迷失法律办案引擎。

设计原则（与 docs/ARCHITECTURE.md 一致）：

* 零重型依赖：核心引擎仅使用 Python 3 标准库；
* 隐私优先：任何材料进入模型前必须先通过《重要隐私风险告知与免责声明》
  与三档视觉安全模式校验；
* 总分账防迷失：L0 全局总账（顶层摘要与争点）← L1 分类分账（中间索引）← L2 原文切片库（底层原文），
  配合反向探针与精准回溯；
* 法源可核验：四级渐进降级瀑布流，成稿法条必须命中单案 ``verified_laws.json``
  快照，严禁内置静态法条库。

本文件只暴露稳定的公共入口，子模块按需惰性导入，避免导入期副作用。
"""

from __future__ import annotations

import importlib
from typing import Any, Dict, Tuple

__title__ = "openlawyer"
__description__ = "全案种本地脱敏与总分账防迷失法律办案引擎"
__version__ = "0.7.1"
__license__ = "Apache-2.0"
__author__ = "OpenLawyer Contributors"

# 惰性导出表：公开名 -> (子模块, 属性名)
_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    # 模块 1：案卷预检
    "VolumeScanner": ("volume_scanner", "VolumeScanner"),
    "scan_volumes": ("volume_scanner", "scan_volumes"),
    "reconcile_with_toc": ("volume_scanner", "reconcile_with_toc"),
    "build_toc_baseline": ("volume_scanner", "build_toc_baseline"),
    "parse_toc_text": ("volume_scanner", "parse_toc_text"),
    "detect_file_encryption": ("volume_scanner", "detect_file_encryption"),
    "VolumeScanError": ("volume_scanner", "VolumeScanError"),
    # 模块 2：脱敏
    "Masker": ("masker", "Masker"),
    "MappingVault": ("masker", "MappingVault"),
    "DISCLAIMER_TEXT": ("masker", "DISCLAIMER_TEXT"),
    "VISUAL_MODES": ("masker", "VISUAL_MODES"),
    "assert_privacy_gate": ("masker", "assert_privacy_gate"),
    "PrivacyGateError": ("masker", "PrivacyGateError"),
    "MaskingError": ("masker", "MaskingError"),
    "ResidueError": ("masker", "ResidueError"),
    "TYPE_BANK_ACCOUNT": ("masker", "TYPE_BANK_ACCOUNT"),
    "TYPE_DOC_NO": ("masker", "TYPE_DOC_NO"),
    "TYPE_EMAIL": ("masker", "TYPE_EMAIL"),
    # OCR：跨平台离线引擎
    "OcrEngine": ("ocr_engine", "OcrEngine"),
    "OcrError": ("ocr_engine", "OcrError"),
    "OcrBackendUnavailable": ("ocr_engine", "OcrBackendUnavailable"),
    "extract_pages": ("ocr_engine", "extract_pages"),
    "ocr_doctor": ("ocr_engine", "ocr_doctor"),
    "reconstruct_chat_bubbles": ("ocr_engine", "reconstruct_chat_bubbles"),
    "generate_manual_review_card": ("ocr_engine", "generate_manual_review_card"),
    # 模块 3：总分账
    "LedgerEngine": ("ledger_engine", "LedgerEngine"),
    "L2Store": ("ledger_engine", "L2Store"),
    "build_l2_chunks": ("ledger_engine", "build_l2_chunks"),
    "route_by_size": ("ledger_engine", "route_by_size"),
    "reverse_probe": ("ledger_engine", "reverse_probe"),
    "surgical_fetch": ("ledger_engine", "surgical_fetch"),
    "validate_l1": ("ledger_engine", "validate_l1"),
    "validate_l0": ("ledger_engine", "validate_l0"),
    "plan_volume_distillation": ("ledger_engine", "plan_volume_distillation"),
    "write_l2_distilled_md": ("ledger_engine", "write_l2_distilled_md"),
    "assert_l2_complete": ("ledger_engine", "assert_l2_complete"),
    "plan_l1_dispute_mapreduce": ("ledger_engine", "plan_l1_dispute_mapreduce"),
    "vol_sort_key": ("ledger_engine", "vol_sort_key"),
    "LedgerError": ("ledger_engine", "LedgerError"),
    "DeliveryManifest": ("delivery_naming", "DeliveryManifest"),
    "format_deliverable_filename": ("delivery_naming", "format_deliverable_filename"),
    "infer_delivery_category": ("delivery_naming", "infer_delivery_category"),
    "AdaptiveGuidanceController": ("guidance", "AdaptiveGuidanceController"),
    "detect_ocr_chaos": ("ocr_engine", "detect_ocr_chaos"),
    "detect_prior_visual": ("ocr_engine", "detect_prior_visual"),
    "probe_page": ("page_probe", "probe_page"),
    "probe_pdf": ("page_probe", "probe_pdf"),
    "ingest_electronic_file": ("electronic_records", "ingest_electronic_file"),
    "records_to_pages": ("electronic_records", "records_to_pages"),
    "build_entity_graph": ("evidence_search", "build_entity_graph"),
    "multi_hop_trace": ("evidence_search", "multi_hop_trace"),
    "search_evidence": ("evidence_search", "search_evidence"),
    "audit_checklist": ("checklist_audit", "audit_checklist"),
    "list_checklists": ("checklist_audit", "list_checklists"),
    "CHECKLISTS": ("checklist_audit", "CHECKLISTS"),
    # 模块 4：法源
    "LawWaterfall": ("law_validator", "LawWaterfall"),
    "LawRefBookClient": ("law_validator", "LawRefBookClient"),
    "sanitize_law_query": ("law_validator", "sanitize_law_query"),
    "LawGateError": ("law_validator", "LawGateError"),
    "LawSourceTier": ("law_validator", "LawSourceTier"),
    "int_to_chinese": ("law_validator", "int_to_chinese"),
    # 模块 5：精算
    "CalculationError": ("calculators", "CalculationError"),
    "LPRTable": ("calculators", "LPRTable"),
    "load_lpr_table": ("calculators", "load_lpr_table"),
    "calculate_civil_interest": ("calculators", "calculate_civil_interest"),
    "calculate_labor_base": ("calculators", "calculate_labor_base"),
    "calculate_criminal_credit": ("calculators", "calculate_criminal_credit"),
    "statutory_deadline": ("calculators", "statutory_deadline"),
    "run_calculation": ("calculators", "run_calculation"),
    "calculate_litigation_fee": ("calculators", "calculate_litigation_fee"),
    # 模块 6：Excel
    "ExcelExportError": ("excel_exporter", "ExcelExportError"),
    "export_workbook": ("excel_exporter", "export_workbook"),
    "export_blank_workbook": ("excel_exporter", "export_blank_workbook"),
    "patch_workbook": ("excel_exporter", "patch_workbook"),
    "validate_xlsx": ("excel_exporter", "validate_xlsx"),
    "STYLE_A_SHEETS": ("excel_exporter", "STYLE_A_SHEETS"),
    "STYLE_B_SHEETS": ("excel_exporter", "STYLE_B_SHEETS"),
    # 模块 7：DOCX
    "DocxBuildError": ("docx_builder", "DocxBuildError"),
    "build_document": ("docx_builder", "build_document"),
    "markdown_to_docx": ("docx_builder", "markdown_to_docx"),
    "build_pleading": ("docx_builder", "build_pleading"),
    "build_evidence_catalog": ("docx_builder", "build_evidence_catalog"),
    "fill_docx_template": ("docx_builder", "fill_docx_template"),
    "patch_docx": ("docx_builder", "patch_docx"),
    "validate_docx": ("docx_builder", "validate_docx"),
    "to_fullwidth_punctuation": ("docx_builder", "to_fullwidth_punctuation"),
    # 模块 8：缺口与大白话
    "GapDiagnosisError": ("gap_and_layman", "GapDiagnosisError"),
    "diagnose_gaps": ("gap_and_layman", "diagnose_gaps"),
    "build_evidence_guide": ("gap_and_layman", "build_evidence_guide"),
    "build_layman_manual": ("gap_and_layman", "build_layman_manual"),
    "validate_layman_document": ("gap_and_layman", "validate_layman_document"),
    "export_layman_package": ("gap_and_layman", "export_layman_package"),
}

# 修正 LawWaterfall 的真实位置（保持表结构简单而不用重复键）
_LAZY_EXPORTS["LawWaterfall"] = ("law_validator", "LawWaterfall")

__all__ = [
    "__title__",
    "__description__",
    "__version__",
    "__license__",
    "__author__",
] + sorted(_LAZY_EXPORTS)


def __getattr__(name: str) -> Any:
    """PEP 562 惰性属性：``from openlawyer import Masker`` 无需预先导入全部模块。"""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError("module {!r} has no attribute {!r}".format(__name__, name))
    module_name, attr_name = target
    module = importlib.import_module("{}.{}".format(__name__, module_name))
    value = getattr(module, attr_name)
    globals()[name] = value
    return value


def __dir__() -> list:
    return sorted(set(list(globals().keys()) + list(_LAZY_EXPORTS.keys())))


def get_version() -> str:
    """返回包版本号（供 CLI ``--version`` 使用）。"""
    return __version__
