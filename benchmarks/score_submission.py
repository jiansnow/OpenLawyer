# -*- coding: utf-8 -*-
"""评测提交评分器。

用法：
    python3 repo/benchmarks/score_submission.py --self-test
    python3 repo/benchmarks/score_submission.py --group B --submission /path/to/output

本地核对 28 个标准答案点的词项，并为 P16 加验两项日期归属；不联网、不读取真实案件。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

ROOT = Path(__file__).resolve().parent
GROUND_TRUTH = ROOT / "ground_truth.json"
TEXT_SUFFIXES = {".txt", ".md", ".json", ".csv", ".xml", ".docx", ".xlsx", ".pdf"}


def _xml_text(data: bytes) -> str:
    try:
        text = data.decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text)


def extract_text(path: Path) -> str:
    if path.is_dir():
        parts: List[str] = []
        for child in sorted(path.rglob("*")):
            if child.is_file() and not child.name.startswith((".", "~$")) and child.suffix.lower() in TEXT_SUFFIXES:
                try:
                    parts.append(extract_text(child))
                except Exception:  # noqa: BLE001
                    continue
        return "\n".join(parts)
    suffix = path.suffix.lower()
    if suffix in (".txt", ".md", ".csv", ".json", ".xml"):
        return path.read_text(encoding="utf-8", errors="replace")
    if suffix == ".docx":
        with zipfile.ZipFile(path) as archive:
            return _xml_text(archive.read("word/document.xml")) if "word/document.xml" in archive.namelist() else ""
    if suffix == ".xlsx":
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            parts = []
            for name in names:
                if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                    parts.append(_xml_text(archive.read(name)))
                elif name == "xl/sharedStrings.xml":
                    parts.append(_xml_text(archive.read(name)))
            return "\n".join(parts)
    if suffix == ".pdf":
        try:
            import fitz  # type: ignore
            document = fitz.open(str(path))
            try:
                return "\n".join(page.get_text() for page in document)
            finally:
                document.close()
        except Exception:  # noqa: BLE001
            return ""
    return ""


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


_TOKEN_ALIASES = {
    "第一次": ("第一次", "第1次", "首次"),
    "第二次": ("第二次", "第2次"),
    "第三次": ("第三次", "第3次"),
}


def _token_hit(token: str, corpus: str) -> bool:
    variants = _TOKEN_ALIASES.get(token, (token,))
    return any(_normalize(v) in corpus for v in variants)


_DATE = re.compile(r"(\d{4})[年./-](\d{1,2})[月./-](\d{1,2})日?")
_ROLE_DATE = re.compile(
    r"(?P<role>章面|印章|公章|红章|盖章|签章|主合同|合同正文|合同|签订日|签约日)"
    r"(?:上|所示|面|的|载明|显示|记载|落款|签订|签署|签约|日期|时间|日|为|是|于|[:：=|]){0,12}"
    r"(?P<date>\d{4}[年./-]\d{1,2}[月./-]\d{1,2}日?)"
)


def _p16_bindings(text: str, tokens: List[str]) -> Dict[str, Any]:
    """P16 的标准词项按章面、合同顺序给出。只计有明确归属的日期。"""
    def normalize_date(raw: str) -> str:
        return "-".join(str(int(n)) for n in _DATE.fullmatch(raw).groups())

    dates = [normalize_date(t) for t in tokens if _DATE.fullmatch(t)]
    if len(dates) != 2:
        return {"status": "review", "reason": "日期标准不完整"}
    expected = dict(zip(("stamp", "contract"), dates))
    observed = {"stamp": set(), "contract": set()}
    ambiguous = False
    for m in _ROLE_DATE.finditer(text):
        role = "stamp" if "章" in m["role"] else "contract"
        value = normalize_date(m["date"])
        if value not in dates:
            continue
        if re.search(r"(?:并非|不是|不确定|未确认|否认|非|不)$", text[max(0,m.start()-4):m.start()]):
            ambiguous = True
            continue
        observed[role].add(value)
    status = "verified"
    if any(values - {expected[role]} for role, values in observed.items()):
        status = "conflict"
    elif ambiguous or not all(observed.values()):
        status = "review"
    return {"status": status, "expected": expected,
            "observed": {k: sorted(v) for k, v in observed.items()}}


def score_text(text: str, ground: Dict[str, Any]) -> Dict[str, Any]:
    corpus = _normalize(text)
    details = []
    earned = 0.0
    max_score = 0.0
    for point in ground.get("points") or []:
        weight = float(point.get("weight") or 0)
        max_score += weight
        tokens = [str(item) for item in point.get("tokens") or []]
        matched = [token for token in tokens if _token_hit(token, corpus)]
        # 全词项命中才计满分；部分命中按比例给分，便于诊断。
        ratio = len(matched) / float(len(tokens)) if tokens else 0.0
        binding = None
        if point.get("id") == "P16" and "压" in tokens:
            binding = _p16_bindings(corpus, tokens)
            # 缺少归属须复核，写反或自相矛盾不得分。不靠孤立日期词项拼出满分。
            ratio = float(binding["status"] == "verified" and "压" in matched)
            if binding["status"] == "verified":
                matched = [t for t in tokens if t in matched or _DATE.fullmatch(t)]
        point_score = round(weight * ratio, 3)
        earned += point_score
        details.append({
            "id": point.get("id"),
            "category": point.get("category"),
            "weight": weight,
            "matched_tokens": matched,
            "missing_tokens": [token for token in tokens if token not in matched],
            "score": point_score,
            "full": ratio == 1.0,
            **({"date_binding": binding} if binding else {}),
        })
    percent = round((earned / max_score * 100.0) if max_score else 0.0, 2)
    return {
        "score": round(earned, 2),
        "max_score": round(max_score, 2),
        "percent": percent,
        "matched_points": sum(1 for item in details if item["full"]),
        "total_points": len(details),
        "details": details,
    }


def _result_block(payload: Dict[str, Any]) -> str:
    return (
        "====== COPY_BENCHMARK_RESULT_START ======\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        + "\n====== COPY_BENCHMARK_RESULT_END ======"
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="OpenLawyer 10 万字双阶段评测评分器")
    parser.add_argument("--ground-truth", default=str(GROUND_TRUTH))
    parser.add_argument("--group", choices=["A", "B"], default="B")
    parser.add_argument("--submission", help="提交文件或目录；--self-test 时可省略")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--json-out", help="可选：把成绩 JSON 另存到文件")
    args = parser.parse_args(argv)

    ground = json.loads(Path(args.ground_truth).read_text(encoding="utf-8"))
    if args.self_test:
        perfect_text = "\n".join(
            "{} {}".format(point.get("answer", ""), " ".join(point.get("tokens") or []))
            for point in ground.get("points") or []
        )
        perfect = score_text(perfect_text, ground)
        partial_text = "\n".join(
            "{} {}".format(point.get("answer", ""), " ".join(point.get("tokens") or []))
            for point in (ground.get("points") or [])[:-5]
        )
        partial = score_text(partial_text, ground)
        if perfect["percent"] < 99.99:
            raise SystemExit("SELF_TEST_FAILED: perfect text 未得满分：{}".format(perfect["percent"]))
        if partial["percent"] >= perfect["percent"]:
            raise SystemExit("SELF_TEST_FAILED: partial text 未低于满分")
        payload = {
            "schema": "openlawyer.copy_benchmark_result.v1",
            "test": "copy_benchmark",
            "case_name": ground.get("case_name"),
            "group": args.group,
            "self_test": "PASS",
            "perfect_percent": perfect["percent"],
            "partial_percent": partial["percent"],
            "perfect_matched_points": perfect["matched_points"],
            "partial_matched_points": partial["matched_points"],
            "total_points": perfect["total_points"],
            "stage1_expected": ground.get("stage1_expected"),
            "stage2_expected": ground.get("stage2_expected"),
        }
        print("SELF_TEST_OK perfect={} partial={} points={}".format(
            perfect["percent"], partial["percent"], perfect["total_points"]
        ))
        print(_result_block(payload))
        return 0

    if not args.submission:
        parser.error("--submission 必填，或使用 --self-test")
    submission = Path(args.submission)
    text = extract_text(submission)
    if not text.strip():
        print("WARNING: 提交没有可提取文本；请确认 DOCX/XLSX/PDF 或目录路径。", file=sys.stderr)
    scored = score_text(text, ground)
    payload = {
        "schema": "openlawyer.copy_benchmark_result.v1",
        "test": "copy_benchmark",
        "case_name": ground.get("case_name"),
        "group": args.group,
        "submission": str(submission.resolve()),
        "text_chars": len(text),
        "score": scored["score"],
        "max_score": scored["max_score"],
        "percent": scored["percent"],
        "matched_points": scored["matched_points"],
        "total_points": scored["total_points"],
        "missing_points": [item["id"] for item in scored["details"] if not item["full"]],
        "stage1_expected": ground.get("stage1_expected"),
        "stage2_expected": ground.get("stage2_expected"),
        "details": scored["details"],
    }
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(_result_block(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
