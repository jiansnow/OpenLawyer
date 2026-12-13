# -*- coding: utf-8 -*-
"""统一命令行入口（``cli.py``）

子命令
------
``disclaimer`` / ``intake`` / ``scan-volumes`` / ``mask`` / ``restore`` /
``build-l2`` / ``reconcile-toc`` / ``probe`` / ``fetch-law`` / ``register-laws`` /
``calc`` / ``export-excel`` / ``patch-excel`` / ``patch-docx`` / ``build-docx`` / ``check-gaps`` / ``verify-delivery``

所有命令只做编排：业务逻辑在各自模块中，CLI 不重复实现规则。
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import __version__
from .calculators import CalculationError, run_calculation, to_jsonable
from .docx_builder import (
    DocxBuildError,
    build_document,
    build_evidence_catalog,
    build_pleading,
    docx_text,
    markdown_to_docx,
    fill_docx_template,
    patch_docx,
    validate_docx,
)
from .excel_exporter import (
    ExcelExportError,
    export_blank_workbook,
    export_workbook,
    patch_workbook,
    validate_xlsx,
)
from .gap_and_layman import (
    GapDiagnosisError,
    diagnose_gaps,
    export_layman_package,
    gaps_to_markdown,
    validate_layman_document,
)
from .law_validator import LawGateError, LawWaterfall, LawValidatorError
from .ledger_engine import LedgerError, L2Store, build_l2_chunks, reverse_probe, surgical_fetch, validate_l1, validate_l0, write_l2
from .ocr_engine import OcrError, extract_pages, ocr_doctor
from .masker import (
    DISCLAIMER_TEXT,
    VISUAL_MODES,
    MappingVault,
    Masker,
    MaskingError,
    PrivacyGateError,
    assert_privacy_gate,
    find_codes,
)
from .volume_scanner import VolumeScanError, build_toc_baseline, reconcile_with_toc, scan_volumes


def _load_json(value: str, *, name: str = "JSON") -> Any:
    if value == "-":
        return json.load(sys.stdin)
    path = Path(value)
    if not path.exists():
        raise SystemExit("{} 文件不存在: {}".format(name, path))
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _dump(value: Any) -> str:
    return json.dumps(to_jsonable(value), ensure_ascii=False, indent=2)


def _print_result(value: Any, *, as_json: bool = True) -> None:
    if as_json:
        print(_dump(value))
    else:
        if isinstance(value, dict):
            for key, item in value.items():
                print("{}: {}".format(key, item))
        else:
            print(value)


def _resolve_intake(args: argparse.Namespace, input_path: Optional[str] = None) -> Path:
    """查找并返回开工记录；--intake 优先，其次同级/上级工作区 intake.json。"""
    explicit = getattr(args, "intake", None)
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise SystemExit("intake 文件不存在: {}（必须先完成免责声明确认）".format(path))
        return path
    candidates: List[Path] = []
    if input_path:
        base = Path(input_path).expanduser()
        if not base.is_dir():
            base = base.parent
        candidates.extend([base / "intake.json", base.parent / "intake.json"])
    candidates.append(Path.cwd() / "intake.json")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise SystemExit("未找到 intake.json：请先展示《重要隐私风险告知与免责声明》并运行 disclaimer --ack，或显式传 --intake")


def _vault_from_args(args: argparse.Namespace) -> MappingVault:
    passphrase = getattr(args, "passphrase", None) or os.environ.get("OPENLAWYER_VAULT_PASSPHRASE")
    if not passphrase:
        if sys.stdin.isatty():
            passphrase = getpass.getpass("映射库口令（不回显）：")
        else:
            raise SystemExit("请通过 --passphrase 或环境变量 OPENLAWYER_VAULT_PASSPHRASE 提供映射库口令")
    path = Path(args.vault)
    if path.exists():
        return MappingVault.open(path, passphrase)
    if getattr(args, "create", False):
        return MappingVault.create(path, passphrase)
    raise SystemExit("映射库不存在: {}（如首次使用请加 --create）".format(path))


# ---------------------------------------------------------------------------
# 子命令实现
# ---------------------------------------------------------------------------


def _cmd_disclaimer(args: argparse.Namespace) -> int:
    print(DISCLAIMER_TEXT)
    print()
    print("三档视觉安全模式：")
    for key, info in VISUAL_MODES.items():
        print("  {}  {}".format(key, info["label"]))
        print("      " + info["description"])
    if args.ack:
        if args.mode not in VISUAL_MODES:
            print("错误：--mode 必须是 {} 之一".format(" / ".join(VISUAL_MODES.keys())), file=sys.stderr)
            return 2
        intake_path = Path(args.intake or "intake.json")
        payload: Dict[str, Any] = {}
        if intake_path.exists():
            payload = json.loads(intake_path.read_text(encoding="utf-8"))
        payload.update(
            {
                "privacy_disclaimer_acknowledged": True,
                "privacy_disclaimer_acknowledged_at": __import__("datetime").datetime.now().astimezone().isoformat(timespec="seconds"),
                "visual_privacy_mode": args.mode,
                "user_type": args.user_type,
                "disclaimer_version": "2026-12-06",
            }
        )
        intake_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("\n已写入确认记录：{}".format(intake_path.resolve()))
    return 0


def _cmd_intake(args: argparse.Namespace) -> int:
    template = {
        "privacy_disclaimer_acknowledged": False,
        "visual_privacy_mode": args.mode,
        "user_type": "",
        "case_type": args.case_type,
        "stage": "",
        "side": "",
        "client": "",
        "goal": "",
        "split_volumes_confirmed": False,
        "mask_names": [],
        "deliverables": {"excel": True, "evidence_catalog": True, "pleading": True, "layman": False},
        "questions": [
            "1. 使用者身份：执业律师/法务，还是当事人/家属本人？",
            "2. 案件大类与阶段：刑事/民商事/劳动/行政/非诉，当前处于哪个阶段？",
            "3. 本方立场与具体代理对象：代表哪一方？同案多人时具体代理哪一位？",
            "4. 核心目标与卷外底牌（刑事：辩护方向/自首/排非/退赃；民事：诉请/保全/口头变更；行政：诉求或内部程序疏漏）？",
            "5. 拆分卷归组确认：卷1（上/中/下）↔ 原始文件名列表是否确认？加密 PDF 密码？",
            "6. 隐私与视觉安全档位：模式 A/B/C，并录入需强制脱敏的核心人名、公司名、绰号、微信备注名。",
            "7. 是否生成《全案综合证据总台账.xlsx》？需要哪些诉讼文书？是否提供法院空白要素表？",
            "8. 是否生成当事人大白话两件套（证据补正指引 + 庭审应对手册）？",
        ],
        "note": "本文件只记录开工确认，不含案情正文；privacy_disclaimer_acknowledged 必须由用户明确确认后置为 true。",
    }
    if args.answers:
        answers = _load_json(args.answers, name="answers")
        if isinstance(answers, dict):
            template.update(answers)
    target = Path(args.out or "intake.json")
    target.write_text(json.dumps(template, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("已生成开工记录模板：{}".format(target.resolve()))
    print("下一步：律师逐项填写后，先运行 `litigator disclaimer --ack --mode MODE_A_ZERO_CLOUD_IMAGE --intake {}`。".format(target))
    return 0


def _cmd_scan_volumes(args: argparse.Namespace) -> int:
    out_path = args.out or str(Path(args.input_dir) / "volume_map.json")
    result = scan_volumes(
        args.input_dir,
        out_path=out_path,
        recursive=args.recursive,
        default_front_offset=args.front_offset,
        case_id=args.case_id,
    )
    summary = {
        "file_count": result.get("file_count"),
        "primary_file_count": result.get("primary_file_count"),
        "auxiliary_file_count": result.get("auxiliary_file_count"),
        "volumes": [
            {
                "logical_vol": item.get("logical_vol"),
                "original_filename": item.get("original_filename"),
                "pdf_pages": item.get("pdf_pages"),
                "encrypted": item.get("encrypted"),
            }
            for item in result.get("volumes") or []
        ],
        "unresolved": result.get("unresolved"),
        "written_to": result.get("written_to"),
    }
    _print_result(summary)
    return 0


def _cmd_extract_pages(args: argparse.Namespace) -> int:
    result = extract_pages(
        args.input,
        volume_map=args.volume_map,
        intake=args.intake,
        out_path=args.out,
        cards_docx=args.cards_docx,
        dpi=args.dpi,
        force_backend=args.backend,
        force_ocr=args.force_ocr,
        chat_screenshot=True if args.chat else None,
    )
    _print_result(result)
    return 0


def _cmd_ocr_doctor(args: argparse.Namespace) -> int:
    _print_result(ocr_doctor())
    return 0


def _cmd_mask(args: argparse.Namespace) -> int:
    intake_path = _resolve_intake(args, args.input)
    assert_privacy_gate(intake_path)
    vault = _vault_from_args(args)
    persons = _load_json(args.persons, name="persons") if args.persons else None
    masker = Masker(vault, persons_table=persons, mask_generic_orgs=args.generic_orgs)
    source = Path(args.input)
    text = source.read_text(encoding="utf-8")
    if getattr(args, "restore", False):
        output = masker.restore_text(text)
        masker.assert_zero_residue(output)
        report = {"mode": "restore", "residue": len(masker.find_residual_codes(output))}
    else:
        output, report = masker.mask_with_report(text)
        report["mode"] = "mask"
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(output, encoding="utf-8")
    report["path"] = str(target.resolve())
    report["vault_stats"] = vault.stats()
    _print_result(report)
    return 0


def _cmd_build_l2(args: argparse.Namespace) -> int:
    intake_path = _resolve_intake(args, args.pages)
    assert_privacy_gate(intake_path)
    pages = _load_json(args.pages, name="pages")
    if not isinstance(pages, list):
        raise SystemExit("pages JSON 必须是数组")
    chunks = build_l2_chunks(pages, max_chars=args.max_chars, case_id=args.case_id)
    info = write_l2(args.out, chunks)
    store = L2Store(chunks)
    info["validation"] = store.validate()
    info["stats"] = store.stats()
    _print_result(info)
    return 0


def _cmd_reconcile_toc(args: argparse.Namespace) -> int:
    baseline = _load_json(args.baseline, name="toc_baseline")
    l1_entries = _load_json(args.l1, name="L1")
    persons = _load_json(args.persons, name="persons") if args.persons else None
    report = reconcile_with_toc(baseline, l1_entries, persons, excel_count=args.excel_count)
    if args.out:
        Path(args.out).write_text(json.dumps(to_jsonable(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _print_result(report)
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    store = L2Store.from_file(args.l2)
    if args.chunk_id:
        _print_result(surgical_fetch(store, chunk_id=args.chunk_id))
        return 0
    if args.pdf_page:
        _print_result(surgical_fetch(store, logical_vol=args.volume, pdf_page=args.pdf_page, keyword=args.keyword[0] if args.keyword else None))
        return 0
    if not args.keyword:
        raise SystemExit("请提供 --keyword 或 --chunk-id 或 --pdf-page")
    cited = set()
    if args.cited:
        cited_payload = _load_json(args.cited)
        if isinstance(cited_payload, dict):
            cited = set(cited_payload.get("chunk_ids") or cited_payload.get("cited") or [])
        elif isinstance(cited_payload, list):
            cited = set(cited_payload)
    _print_result(reverse_probe(store, args.keyword, cited_chunk_ids=cited, max_hits=args.max_hits))
    return 0


def _cmd_fetch_law(args: argparse.Namespace) -> int:
    waterfall = LawWaterfall(case_dir=args.case_dir, offline=args.offline)
    if args.dual or args.conduct_date:
        if not (args.conduct_date or args.as_of):
            raise SystemExit("--dual 必须同时提供 --conduct-date（行为作出日）")
        result = waterfall.fetch_dual(args.law, args.article, args.conduct_date or args.as_of, purpose=args.purpose)
    else:
        result = waterfall.fetch(args.law, args.article, as_of=args.as_of, purpose=args.purpose)
    _print_result(result)
    return 0


def _cmd_register_laws(args: argparse.Namespace) -> int:
    items = _load_json(args.input, name="laws")
    if not isinstance(items, list):
        raise SystemExit("laws JSON 必须是数组")
    waterfall = LawWaterfall(case_dir=args.case_dir, offline=args.offline)
    results = []
    errors = []
    for item in items:
        try:
            results.append(waterfall.fetch(item["law"], item["article"], as_of=item.get("as_of"), purpose=item.get("purpose", "")))
        except (LawValidatorError, KeyError) as exc:
            errors.append({"item": item, "error": str(exc)})
    _print_result({"registered": len(results), "errors": errors, "results": results})
    return 0 if not errors else 1


def _cmd_calc(args: argparse.Namespace) -> int:
    payload = _load_json(args.input, name="calc input")
    result = run_calculation(args.kind, payload)
    _print_result(result)
    return 0


def _cmd_patch_excel(args: argparse.Namespace) -> int:
    patches = _load_json(args.patches, name="patches")
    if not isinstance(patches, list):
        raise SystemExit("patches 必须是 JSON 数组")
    _print_result(patch_workbook(args.source, patches, args.out))
    return 0


def _cmd_patch_docx(args: argparse.Namespace) -> int:
    patches = _load_json(args.patches, name="patches")
    if not isinstance(patches, list):
        raise SystemExit("patches 必须是 JSON 数组")
    _print_result(patch_docx(args.source, patches, args.out))
    return 0


def _cmd_export_excel(args: argparse.Namespace) -> int:
    if args.blank:
        result = export_blank_workbook(args.case_type, args.out, include_calc_sheet=args.calc_sheet)
    else:
        if not args.data:
            raise SystemExit("非空白生成必须提供 --data")
        data = _load_json(args.data, name="excel data")
        result = export_workbook(args.case_type, data, args.out, include_calc_sheet=args.calc_sheet)
    result["validation"] = validate_xlsx(args.out, expected_style=args.case_type)
    _print_result(result)
    return 0 if result["validation"]["ok"] else 1


def _cmd_build_docx(args: argparse.Namespace) -> int:
    if args.kind == "pleading":
        if not args.spec:
            raise SystemExit("pleading 必须提供 --spec")
        spec = _load_json(args.spec, name="pleading spec")
        result = build_pleading(spec, args.out)
    elif args.kind == "document":
        if not args.spec:
            raise SystemExit("document 必须提供 --spec")
        spec = _load_json(args.spec, name="document spec")
        result = build_document(spec, args.out)
    elif args.kind == "evidence-catalog":
        if not args.entries:
            raise SystemExit("evidence-catalog 必须提供 --entries")
        payload = _load_json(args.entries, name="evidence entries")
        entries = payload.get("entries") if isinstance(payload, dict) else payload
        result = build_evidence_catalog(
            entries or [],
            args.out,
            case_caption=args.case_caption or "",
            court=args.court or "",
            submitter=args.submitter or "",
            date=args.date,
        )
    elif args.kind == "fill-template":
        if not args.template or not args.fields:
            raise SystemExit("fill-template 必须提供 --template 与 --fields")
        fields = _load_json(args.fields, name="fields")
        result = fill_docx_template(args.template, fields, args.out)
    elif args.kind == "markdown":
        if not args.input:
            raise SystemExit("markdown 必须提供 --input")
        result = markdown_to_docx(args.input, args.out, title=None)
    elif args.kind == "layman":
        if not args.spec:
            raise SystemExit("layman 必须提供 --spec")
        data = _load_json(args.spec, name="layman data")
        result = export_layman_package(data, args.out_dir or Path(args.out).parent)
    else:
        raise SystemExit("未知 --kind: {}".format(args.kind))
    if args.kind in ("pleading", "document", "markdown", "evidence-catalog", "fill-template"):
        result["validation"] = validate_docx(
            result["path"], require_standard=(args.kind != "fill-template")
        )
    _print_result(result)
    return 0 if result.get("validation", {"ok": True}).get("ok", True) else 1


def _cmd_check_gaps(args: argparse.Namespace) -> int:
    data = _load_json(args.data, name="case data")
    report = diagnose_gaps(data)
    if args.out:
        Path(args.out).write_text(json.dumps(to_jsonable(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.markdown:
        markdown = gaps_to_markdown(report)
        target = Path(args.markdown)
        target.write_text(markdown, encoding="utf-8")
        report["markdown_path"] = str(target.resolve())
    if args.docx:
        markdown = gaps_to_markdown(report)
        converted = markdown_to_docx(markdown, args.docx, title="证据补正诊断报告")
        report["docx_path"] = converted["path"]
    if args.layman_out:
        package = export_layman_package(data, args.layman_out)
        report["layman"] = {
            "guide": package["guide"]["path"],
            "manual": package["manual"]["path"],
            "guide_validation": package["guide_validation"],
            "manual_validation": package["manual_validation"],
        }
    _print_result(report)
    return 0


def _xlsx_all_text(path: Path) -> str:
    pieces: List[str] = []
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                root = ET.fromstring(archive.read(name))
                pieces.extend(node.text for node in root.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t") if node.text)
    return "\n".join(pieces)


def _sheet_cells(xml_bytes: bytes) -> List[List[str]]:
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    root = ET.fromstring(xml_bytes)
    rows: List[List[str]] = []
    for row in root.findall(".//{}row".format(ns)):
        values: List[str] = []
        for cell in row.findall("{}c".format(ns)):
            text = cell.find(".//{}t".format(ns))
            values.append(text.text if text is not None and text.text else "")
        rows.append(values)
    return rows


def _xlsx_page_rows(path: Path) -> List[Dict[str, Any]]:
    """抽出所有带 PDF页码 的工作表数据行；返回卷册/起止页。"""
    result: List[Dict[str, Any]] = []
    with zipfile.ZipFile(path) as archive:
        names = sorted(
            (name for name in archive.namelist() if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")),
            key=lambda name: int(re.search(r"(\d+)", name).group(1)) if re.search(r"(\d+)", name) else 0,
        )
        for name in names:
            rows = _sheet_cells(archive.read(name))
            header_index = None
            for index, row in enumerate(rows):
                if "PDF页码" in row:
                    header_index = index
                    break
            if header_index is None:
                continue
            headers = rows[header_index]
            col_vol = headers.index("卷册") if "卷册" in headers else None
            col_page = headers.index("PDF页码")
            for row in rows[header_index + 1:]:
                if col_page >= len(row):
                    continue
                page_text = row[col_page].strip()
                match = re.match(r"(\d+)(?:\s*[-—~至]\s*(\d+))?", page_text)
                if not match:
                    continue
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else start
                volume = row[col_vol].strip() if col_vol is not None and col_vol < len(row) else ""
                result.append({"sheet": name, "volume": volume, "start": start, "end": end})
    return result


def _volume_page_limits(volume_map_path: Path) -> Dict[str, int]:
    payload = json.loads(volume_map_path.read_text(encoding="utf-8"))
    limits: Dict[str, int] = {}
    for item in payload.get("volumes") or []:
        if not isinstance(item, dict):
            continue
        logical = str(item.get("logical_vol") or "")
        pages = item.get("pdf_pages")
        if logical and pages is not None:
            try:
                limits[logical] = int(pages)
            except (TypeError, ValueError):
                continue
    return limits


def _case_dir_gate(args: argparse.Namespace, xlsx_paths: List[Path], docx_paths: List[Path]) -> Dict[str, Any]:
    case_dir = Path(args.case_dir).expanduser()
    errors: List[str] = []
    verified = Path(args.verified_laws).expanduser() if args.verified_laws else case_dir / "01_ledger_db" / "verified_laws.json"
    toc_report = Path(args.toc_report).expanduser() if args.toc_report else case_dir / "01_ledger_db" / "toc_reconcile_report.json"
    volume_map = Path(args.volume_map).expanduser() if args.volume_map else case_dir / "volume_map.json"
    if not verified.is_file():
        errors.append("法源门禁：缺少 {}".format(verified))
    if not toc_report.is_file():
        errors.append("目录门禁：缺少 {}".format(toc_report))
    if not volume_map.is_file():
        errors.append("页码门禁：缺少 {}".format(volume_map))

    # 门禁 1：xlsx/docx 结构 + 全文代号
    residue_count = 0
    for path in xlsx_paths:
        text = _xlsx_all_text(path)
        residue_count += len(find_codes(text))
    for path in docx_paths:
        text = docx_text(path)
        residue_count += len(find_codes(text))
    if residue_count:
        errors.append("零代号门禁：交付文件残留 {} 个代号".format(residue_count))

    # 门禁 2：所有 docx 法条命中本案快照
    law_issues = 0
    if verified.is_file() and docx_paths:
        waterfall = LawWaterfall(case_dir=case_dir, registry_path=verified)
        for path in docx_paths:
            report = waterfall.gate(docx_text(path), strict=False)
            if not report.get("ok"):
                law_issues += len(report.get("issues") or [])
                errors.append("法源门禁：{} 有 {} 处未核验/废止".format(path.name, len(report.get("issues") or [])))
    elif not docx_paths:
        errors.append("法源门禁：没有可校验的 docx")

    # 门禁 3：toc ok + PDF 页码上限
    if toc_report.is_file():
        try:
            toc = json.loads(toc_report.read_text(encoding="utf-8"))
            if not toc.get("ok"):
                errors.append("目录门禁：toc_reconcile_report.ok 不为 true")
        except (OSError, json.JSONDecodeError) as exc:
            errors.append("目录门禁：报告无法读取 {}".format(exc))
    page_errors = 0
    if volume_map.is_file():
        limits = _volume_page_limits(volume_map)
        for path in xlsx_paths:
            for item in _xlsx_page_rows(path):
                volume = item["volume"]
                if not volume:
                    continue
                limit = limits.get(volume)
                if limit is None:
                    page_errors += 1
                    errors.append("页码门禁：{} 的卷册 {} 不在 volume_map".format(path.name, volume))
                elif item["end"] > limit:
                    page_errors += 1
                    errors.append("页码门禁：{} {} PDF页码 {} 超出 {} 页".format(path.name, volume, item["end"], limit))
    return {
        "ok": not errors,
        "errors": errors,
        "verified_laws": str(verified),
        "toc_report": str(toc_report),
        "volume_map": str(volume_map),
        "residue_count": residue_count,
        "law_issues": law_issues,
        "page_errors": page_errors,
        "xlsx": [str(path) for path in xlsx_paths],
        "docx": [str(path) for path in docx_paths],
    }


def _cmd_verify_delivery(args: argparse.Namespace) -> int:
    errors: List[str] = []
    results: Dict[str, Any] = {"xlsx": [], "docx": []}
    xlsx_paths = [Path(item) for item in (args.xlsx or [])]
    docx_paths = [Path(item) for item in (args.docx or [])]
    if args.case_dir:
        case_dir = Path(args.case_dir).expanduser()
        if not xlsx_paths:
            xlsx_paths = sorted(case_dir.rglob("*.xlsx"))
        if not docx_paths:
            docx_paths = sorted(case_dir.rglob("*.docx"))
    for path in xlsx_paths:
        try:
            info = validate_xlsx(path, expected_style=args.style)
        except Exception as exc:  # noqa: BLE001
            errors.append("{}: {}".format(path, exc))
            continue
        results["xlsx"].append(info)
        errors.extend("{}: {}".format(path, item) for item in info.get("errors") or [])
    for path in docx_paths:
        try:
            info = validate_docx(path)
            text = docx_text(path)
            codes = find_codes(text)
            if codes and not args.allow_codes:
                errors.append("{}: 残留代号 {}".format(path, ", ".join(item["raw"] for item in codes[:5])))
            info["residual_codes"] = len(codes)
        except Exception as exc:  # noqa: BLE001
            errors.append("{}: {}".format(path, exc))
            continue
        results["docx"].append(info)
        errors.extend("{}: {}".format(path, item) for item in info.get("errors") or [])
    result = {"ok": not errors, "errors": errors, "results": results}
    if args.case_dir:
        gate = _case_dir_gate(args, xlsx_paths, docx_paths)
        result["case_dir_gate"] = gate
        errors.extend(gate.get("errors") or [])
        result["ok"] = not errors
    _print_result(result)
    return 0 if not errors else 1


def _cmd_restore(args: argparse.Namespace) -> int:
    args.restore = True
    return _cmd_mask(args)


# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="litigator",
        description="OpenLawyer · 全案种本地脱敏与总分账法律办案引擎",
    )
    parser.add_argument("--version", action="version", version="%(prog)s {}".format(__version__))
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("disclaimer", help="展示前置隐私与视觉风险免责声明，并记录确认状态")
    p.add_argument("--intake", default="intake.json")
    p.add_argument("--ack", action="store_true", help="确认已阅读并同意声明")
    p.add_argument("--mode", default="MODE_A_ZERO_CLOUD_IMAGE", choices=list(VISUAL_MODES.keys()))
    p.add_argument("--user-type", default="执业律师/法务")
    p.set_defaults(func=_cmd_disclaimer)

    p = sub.add_parser("intake", help="生成开工 8 问记录模板")
    p.add_argument("--out", default="intake.json")
    p.add_argument("--case-type", default="civil")
    p.add_argument("--mode", default="MODE_A_ZERO_CLOUD_IMAGE", choices=list(VISUAL_MODES.keys()))
    p.add_argument("--answers", help="已填写答案的 JSON")
    p.set_defaults(func=_cmd_intake)

    p = sub.add_parser("scan-volumes", help="案卷预检、加密检测、拆分卷归组")
    p.add_argument("input_dir")
    p.add_argument("--out", default=None)
    p.add_argument("--recursive", action="store_true")
    p.add_argument("--front-offset", type=int, default=0)
    p.add_argument("--case-id", default=None)
    p.set_defaults(func=_cmd_scan_volumes)

    p = sub.add_parser("extract-pages", help="跨平台离线 OCR / 原生文字层逐页抽取")
    p.add_argument("input", nargs="+", help="PDF 文件或目录（可多个）")
    p.add_argument("--volume-map", default=None)
    p.add_argument("--intake", default=None, help="默认查找同级/工作区 intake.json；必须先确认免责声明")
    p.add_argument("--out", required=True)
    p.add_argument("--cards-docx", default=None, help="MODE_A RED 页人工核图卡片输出路径")
    p.add_argument("--dpi", type=int, default=200)
    p.add_argument("--backend", default=None, help="swiftpdf / mac_vision / rapidocr / windows_ocr")
    p.add_argument("--force-ocr", action="store_true", help="忽略原生文字层，强制 OCR")
    p.add_argument("--chat", action="store_true", help="按微信聊天气泡还原左右方向")
    p.set_defaults(func=_cmd_extract_pages)

    p = sub.add_parser("ocr-doctor", help="探测当前机器可用的最高优先级 OCR 后端")
    p.set_defaults(func=_cmd_ocr_doctor)

    p = sub.add_parser("mask", help="特征保留脱敏")
    p.add_argument("--vault", required=True)
    p.add_argument("--passphrase", default=None, help="不推荐在命令行明文传；优先用环境变量")
    p.add_argument("--create", action="store_true")
    p.add_argument("--input", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--persons", default=None)
    p.add_argument("--intake", default=None, help="默认查找同级/工作区 intake.json；必须先确认免责声明")
    p.add_argument("--generic-orgs", action="store_true")
    p.set_defaults(func=_cmd_mask)

    p = sub.add_parser("restore", help="代号还原并做零残留自检")
    p.add_argument("--vault", required=True)
    p.add_argument("--passphrase", default=None)
    p.add_argument("--input", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--persons", default=None)
    p.add_argument("--generic-orgs", action="store_true")
    p.set_defaults(func=_cmd_restore)

    p = sub.add_parser("build-l2", help="构建 L2 原文切片库")
    p.add_argument("--pages", required=True, help="逐页文本 JSON")
    p.add_argument("--out", required=True)
    p.add_argument("--intake", default=None, help="默认查找同级/工作区 intake.json；必须先确认免责声明")
    p.add_argument("--max-chars", type=int, default=8000)
    p.add_argument("--case-id", default=None)
    p.set_defaults(func=_cmd_build_l2)

    p = sub.add_parser("reconcile-toc", help="卷内目录 1:1 三方对账")
    p.add_argument("--baseline", required=True)
    p.add_argument("--l1", required=True)
    p.add_argument("--persons", default=None)
    p.add_argument("--excel-count", type=int, default=None)
    p.add_argument("--out", default=None)
    p.set_defaults(func=_cmd_reconcile_toc)

    p = sub.add_parser("probe", help="L2 反向探针 / 精准回溯")
    p.add_argument("--l2", required=True, help="L2 原文切片库路径，用于反向探针与精准回溯")
    p.add_argument("--keyword", action="append", default=[])
    p.add_argument("--cited", default=None)
    p.add_argument("--chunk-id", default=None)
    p.add_argument("--pdf-page", type=int, default=None)
    p.add_argument("--volume", default=None)
    p.add_argument("--max-hits", type=int, default=100)
    p.set_defaults(func=_cmd_probe)

    p = sub.add_parser("fetch-law", help="四级法源取回条文并登记快照")
    p.add_argument("--law", required=True)
    p.add_argument("--article", required=True)
    p.add_argument("--case-dir", default=None)
    p.add_argument("--as-of", default=None)
    p.add_argument("--conduct-date", default=None)
    p.add_argument("--dual", action="store_true")
    p.add_argument("--offline", action="store_true")
    p.add_argument("--purpose", default="")
    p.set_defaults(func=_cmd_fetch_law)

    p = sub.add_parser("register-laws", help="批量取回并登记法条")
    p.add_argument("--case-dir", required=True)
    p.add_argument("--input", required=True)
    p.add_argument("--offline", action="store_true")
    p.set_defaults(func=_cmd_register_laws)

    p = sub.add_parser("calc", help="确定性精算（民商事/劳动/刑事/行政）")
    p.add_argument("--kind", required=True)
    p.add_argument("--input", required=True)
    p.set_defaults(func=_cmd_calc)

    p = sub.add_parser("export-excel", help="生成双样式《全案综合证据总台账.xlsx》")
    p.add_argument("--case-type", required=True)
    p.add_argument("--data", default=None)
    p.add_argument("--out", required=True)
    p.add_argument("--blank", action="store_true")
    p.add_argument("--calc-sheet", action="store_true")
    p.set_defaults(func=_cmd_export_excel)

    p = sub.add_parser("patch-excel", help="以原 xlsx 为基底原位修补并输出新版本")
    p.add_argument("--source", required=True)
    p.add_argument("--patches", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=_cmd_patch_excel)

    p = sub.add_parser("patch-docx", help="以原 docx 为基底原位修补并输出新版本")
    p.add_argument("--source", required=True)
    p.add_argument("--patches", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=_cmd_patch_docx)

    p = sub.add_parser("build-docx", help="生成标准文书 / 证据目录 / 要素表填格 / 大白话两件套")
    p.add_argument("--kind", required=True, choices=["pleading", "document", "markdown", "evidence-catalog", "fill-template", "layman"])
    p.add_argument("--input", default=None, help="markdown 转换时的 .md 输入")
    p.add_argument("--spec", default=None)
    p.add_argument("--entries", default=None)
    p.add_argument("--fields", default=None)
    p.add_argument("--template", default=None)
    p.add_argument("--out", required=True)
    p.add_argument("--out-dir", default=None)
    p.add_argument("--court", default=None)
    p.add_argument("--case-caption", default=None)
    p.add_argument("--submitter", default=None)
    p.add_argument("--date", default=None)
    p.set_defaults(func=_cmd_build_docx)

    p = sub.add_parser("check-gaps", help="证据缺口诊断与大白话两件套")
    p.add_argument("--data", required=True)
    p.add_argument("--out", default=None)
    p.add_argument("--markdown", default=None)
    p.add_argument("--docx", default=None, help="生成《证据补正诊断报告.docx》")
    p.add_argument("--layman-out", default=None)
    p.set_defaults(func=_cmd_check_gaps)

    p = sub.add_parser("verify-delivery", help="交付前三重门禁")
    p.add_argument("--xlsx", action="append", default=[])
    p.add_argument("--docx", action="append", default=[])
    p.add_argument("--style", default=None)
    p.add_argument("--case-dir", default=None, help="完整三重门禁：零残留 + 法源快照 + 目录/页码")
    p.add_argument("--verified-laws", default=None)
    p.add_argument("--toc-report", default=None)
    p.add_argument("--volume-map", default=None)
    p.add_argument("--allow-codes", action="store_true")
    p.set_defaults(func=_cmd_verify_delivery)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (VolumeScanError, MaskingError, LedgerError, CalculationError, ExcelExportError, DocxBuildError,
            GapDiagnosisError, LawValidatorError, OcrError, OSError) as exc:
        print("错误：{}".format(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
