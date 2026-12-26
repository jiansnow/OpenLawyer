"""Volume planning, source changes and acceptance. No privacy or model policy."""
import datetime
import uuid
from typing import Any, Dict, List, Optional, Sequence
from .volume_scanner import vol_sort_key as _vol_sort_key
import hashlib
import json
import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path


def digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@contextmanager
def staged(case):
    """Stage the derived intake files together. Leave originals and user drafts alone."""
    db = case / "01_ledger_db"
    lock = db / ".intake-active"
    with tempfile.TemporaryDirectory(dir=case / ".mcp_work") as name:
        tmp = Path(name)
        out = tmp / "out"
        (out / db.name).mkdir(parents=True)
        try:
            lock.touch(exist_ok=False)
        except FileExistsError:
            raise ValueError("检测到未结束的入卷，先核实上次结果并恢复快照")
        try:
            for filename in ("electronic_records.sqlite", "open_clues.json"):
                if (db / filename).exists():
                    shutil.copy2(db / filename, out / db.name / filename)
            yield out
            moved = []
            try:
                for path in sorted(out.rglob("*")):
                    if not path.is_file():
                        continue
                    rel = path.relative_to(out)
                    live, backup = case / rel, tmp / "old" / rel
                    live.parent.mkdir(parents=True, exist_ok=True)
                    if live.exists():
                        backup.parent.mkdir(parents=True, exist_ok=True)
                        live.replace(backup)
                    moved.append((live, backup))
                    path.replace(live)
            except Exception:
                for live, backup in reversed(moved):
                    if backup.exists():
                        backup.replace(live)
                    elif live.exists():
                        live.unlink()
                raise
        finally:
            lock.unlink()


def source_files(root, recursive):
    """Use the same inclusion rules for intake and the final directory check."""
    paths = []
    for path in (root.rglob("*") if recursive else root.iterdir()):
        if any(part.startswith((".", "~$")) for part in path.relative_to(root).parts):
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("来源含链接，先核实原件范围")
        if path.is_file() and path.name not in ("本地必脱敏名单.txt", "local_entities.json",
                                                  "intake.json", "persons.json"):
            paths.append(path)
    return paths


def allocate_sources(root, paths, scanned, previous, append, confirmed):
    from .volume_scanner import full_sha256, normalize_volume_name
    from .electronic_records import ELECTRONIC_SUFFIXES, electronic_logical_volume
    from .ocr_engine import IMAGE_SUFFIXES

    old = previous.get("source_inventory", [])
    if append and not old and previous.get("volumes"):
        raise ValueError("旧案缺少完整文件指纹。保留旧库，在独立工作区全量入卷后再补卷")
    prior = {v["path"]: v for v in old}
    keep = [v for v in old if append and v["root"] != str(root)]
    incoming = {str(p) for p in paths}
    if any(v["path"] in incoming for v in keep):
        raise ValueError("来源目录嵌套，请按首次入卷的目录刷新")
    removed = [v for v in old if v not in keep and v["path"] not in incoming]
    if removed and not confirmed:
        raise ValueError("部分已登记文件移除或改名，请核对后传 confirm_removed=true。其他来源补卷请用 append")
    files = {v["path"]: v for v in scanned["volumes"]}
    if len({p.name for p in paths}) != len(paths):
        raise ValueError("同批存在同名文件，请分来源目录单独入卷")
    used = {v["logical_vol"] for v in keep}
    used.update(v["logical_vol"] for v in old if v["path"] in incoming)
    fresh = []
    for path in sorted(paths, key=lambda p: (str(p) not in files, str(p))):
        key = str(path)
        src = files.get(key, {})
        prev = prior.get(key)
        ext = path.suffix.lower()
        electronic = ext in ELECTRONIC_SUFFIXES
        if electronic and any(v["filename"] == path.name for v in keep):
            raise ValueError("电子表同名，请先为导入副本指定唯一文件名")
        if prev:
            vol = prev["logical_vol"]
        else:
            match = re.search(r"卷\s*([0-9]+|[零〇一二三四五六七八九十百两]+)", path.stem)
            base = normalize_volume_name(match[0]) if match else "卷1"
            if electronic:
                base = electronic_logical_volume(path.name).split("（")[0]
            elif ext in IMAGE_SUFFIXES:
                base = "图1"
            else:
                base = src.get("logical_vol") or base
            vol, i = base, 1
            while vol in used:
                i += 1
                vol = "{}（附{}）".format(base, i)
        used.add(vol)
        fresh.append(dict(path=key, root=str(root), filename=path.name, logical_vol=vol,
                          sha256=src.get("sha256") or full_sha256(path), electronic=electronic))
    return keep, fresh, removed


def change_set(old, fresh, removed):
    prev = {v["path"]: v for v in old}
    changes = {"added": [], "replaced": [], "removed": [], "renamed": [], "duplicates": []}
    for item in fresh:
        before = prev.get(item["path"])
        same = [v for v in removed if v["sha256"] == item["sha256"]]
        if before is None and len(same) == 1:
            changes["renamed"].append([same[0]["logical_vol"], item["logical_vol"]])
        elif before is None:
            changes["added"].append(item["logical_vol"])
        elif before["sha256"] != item["sha256"]:
            changes["replaced"].append(item["logical_vol"])
    changes["removed"] = [v["logical_vol"] for v in removed]
    return changes


def attach_plan(plan, old, records, inventory, pages, reusable, extra_visual):
    """Keep stable unit numbers and only carry forward independently verifiable task records."""
    by_vol = {v["logical_vol"]: v for v in inventory}
    plan["schema"] = "openlawyer.distillation_plan.v2"
    old_ids = {(u["logical_vol"], u["pdf_page_start"], u["pdf_page_end"], u["name"]): u["unit_id"]
               for u in old.get("units", [])}
    counter = max([int(uid[1:]) for uid in old_ids.values()] + [old.get("last_unit_no", 0)])
    mapping = {}
    for u in plan["units"]:
        key = (u["logical_vol"], u["pdf_page_start"], u["pdf_page_end"], u["name"])
        uid = old_ids.get(key)
        if not uid:
            counter += 1
            uid = "U{:03d}".format(counter)
        mapping[u["unit_id"]] = uid
        u["unit_id"] = uid
    plan["last_unit_no"] = counter
    extra = {(item["logical_vol"], int(item["pdf_page"])) for item in extra_visual}
    coords = {(p["logical_vol"], p["pdf_page"]) for p in pages}
    if extra - coords:
        raise ValueError("指定的视觉页不在本次全案清单中")
    visuals = []
    for p in pages:
        vol, num = p["logical_vol"], p["pdf_page"]
        identity = "V-" + digest([vol, num, by_vol[vol]["sha256"]])[:16].translate(str.maketrans("0123456789", "ghijklmnop"))
        if p["visual_flag"] == "RED" or p.get("is_chat_screenshot") or (vol, num) in extra or p.get("visual_review"):
            p["visual_review"] = True
            visuals.append(dict(visual_id=identity, logical_vol=vol, pdf_page=num,
                                risk_flags=p.get("risk_flags", []),
                                elements=(p.get("screen") or {}).get("elements",[])))
    plan["visual_units"] = visuals
    plan["visual_count"] = len(visuals)
    prior = {t["task_id"]: t for t in old.get("tasks", [])}
    carried = {}
    index = {u["unit_id"]: u for u in plan["units"]}
    for task in plan["tasks"]:
        key, vol = task["task_id"], task["logical_vol"]
        task["unit_ids"] = [mapping[x] for x in task["unit_ids"]]
        task["visual_ids"] = [v["visual_id"] for v in visuals if v["logical_vol"] == vol
                              and task["pdf_page_start"] <= v["pdf_page"] <= task["pdf_page_end"]]
        task["revision"] = digest([by_vol[vol]["sha256"], task, [index[x] for x in task["unit_ids"]]])
        rec = records.get(key, {})
        if (vol in reusable and prior.get(key, {}).get("revision") == task["revision"]
                and rec.get("plan_id") == old.get("plan_id") and rec.get("sha256")
                and rec.get("status") == "completed"):
            carried[key] = dict(rec, plan_id=plan["plan_id"])
            task["status"] = "completed"
    pending = {u for t in plan["tasks"] if t["status"] != "completed" for u in t["unit_ids"]}
    for u in index.values():
        if u["unit_id"] not in pending:
            u["status"] = "distilled"
    return carried


def visual_errors(plan, task, reviews):
    ids = {v["visual_id"] for v in plan.get("visual_units", []) if v["logical_vol"] == task["logical_vol"]
           and task["pdf_page_start"] <= v["pdf_page"] <= task["pdf_page_end"]}
    errors = []
    if not isinstance(reviews, list) or not all(isinstance(v, dict) for v in reviews):
        return ["visual_reviews 应为逐项记录数组"]
    if (set(task.get("visual_ids", [])) != ids or len(ids) != len(reviews)
            or {str(r.get("visual_id")) for r in reviews} != ids):
        errors.append("视觉记录与本任务不符，应逐项核对 " + ", ".join(sorted(ids)))
    def present(value):
        return isinstance(value, str) and value.strip() not in ("", "待补", "TODO", "待核", "占位")
    from .page_review import review_errors
    visual_map = {v['visual_id']:v for v in plan.get('visual_units',[])}
    for item in reviews:
        unit = visual_map.get(item.get('visual_id'), {})
        errors.extend(review_errors(unit, item.get('elements', [])))
        if any(v.get('kind') == 'uninspected' for v in unit.get('elements',[])) and item.get('method')!='manual':
            errors.append("页面检查失败，须本地人工核查或重新入卷")
        if (not all(present(item.get(k)) for k in ("kind", "location", "description", "review"))
                or item.get("method") not in ("manual", "confirmed_vision")):
            errors.append("视觉记录缺类型、位置、客观描述、核对结论或核图方式")
        if "辨认" in str(item.get("kind")) or "candidates" in item:
            count, rows = item.get("expected"), item.get("candidates")
            if (type(count) is not int or count < 1 or not isinstance(rows, list) or len(rows) != count
                    or not all(isinstance(r, dict) and all(present(r.get(k)) for k in
                               ("group", "number", "person_code", "identity_check", "source")) for r in rows)
                    or len({(r["group"], r["number"]) for r in rows}) != count):
                errors.append("辨认候选名册缺项、组内重复或人数与应有数不符")
    return errors


VOLUME_SINGLE_TASK_MAX_PAGES = 50
VOLUME_SINGLE_TASK_MAX_CHARS = 35_000

def _volume_items(volume_map: Any) -> List[Dict[str, Any]]:
    if isinstance(volume_map, dict):
        values = volume_map.get("volumes") or volume_map.get("items") or []
    elif isinstance(volume_map, (list, tuple)):
        values = list(volume_map)
    else:
        values = []
    return [dict(item) for item in values if isinstance(item, dict)]


def _page_number(page: Dict[str, Any]) -> int:
    for key in ("pdf_page", "pdf_page_start", "pdf_start_page"):
        try:
            value = int(page.get(key))
            if value > 0:
                return value
        except (TypeError, ValueError):
            continue
    return 0


def _page_inner_number(page: Dict[str, Any]) -> int:
    for key in ("inner_page", "inner_page_start", "inner_start_page"):
        try:
            value = int(page.get(key))
            if value > 0:
                return value
        except (TypeError, ValueError):
            continue
    return _page_number(page)


def _page_chars(page: Dict[str, Any]) -> int:
    try:
        explicit = int(page.get("char_count"))
        if explicit >= 0:
            return explicit
    except (TypeError, ValueError):
        pass
    return len(str(page.get("text_masked") or page.get("text") or ""))


def _toc_units(toc_baseline: Any, volume_map: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    if isinstance(toc_baseline, dict):
        volumes = toc_baseline.get("volumes")
        if isinstance(volumes, dict):
            for volume_name, payload in volumes.items():
                for entry in (payload or {}).get("entries") or []:
                    copied = dict(entry)
                    copied.setdefault("logical_vol", volume_name)
                    entries.append(copied)
        elif isinstance(volumes, list):
            entries.extend(item for item in volumes if isinstance(item, dict))
        if not entries and isinstance(toc_baseline.get("entries"), list):
            entries.extend(item for item in toc_baseline["entries"] if isinstance(item, dict))
    offsets = {
        str(item.get("logical_vol") or ""): int(item.get("front_offset") or 0)
        for item in volume_map
    }
    result: List[Dict[str, Any]] = []
    for entry in entries:
        volume = str(entry.get("logical_vol") or entry.get("volume") or "")
        if not volume:
            continue
        start = entry.get("pdf_page_start", entry.get("pdf_start_page"))
        end = entry.get("pdf_page_end", entry.get("pdf_end_page"))
        inner_start = entry.get("inner_page_start", entry.get("inner_page") or entry.get("inner_start_page"))
        inner_end = entry.get("inner_page_end", entry.get("inner_page") or entry.get("inner_end_page"))
        try:
            if start is None and inner_start is not None:
                start = int(inner_start) + offsets.get(volume, 0)
            if end is None and inner_end is not None:
                end = int(inner_end) + offsets.get(volume, 0)
            start_i = int(start) if start not in (None, "") else 0
            end_i = int(end) if end not in (None, "") else start_i
        except (TypeError, ValueError):
            start_i, end_i = 0, 0
        if end_i < start_i:
            start_i, end_i = end_i, start_i
        result.append({
            "name": str(entry.get("name") or entry.get("material_name") or entry.get("title") or "材料"),
            "evidence_type": str(entry.get("evidence_type") or entry.get("证据种类") or "其他"),
            "logical_vol": volume,
            "pdf_page_start": start_i,
            "pdf_page_end": end_i,
            "inner_page_start": int(inner_start) if str(inner_start or "").isdigit() else start_i,
            "inner_page_end": int(inner_end) if str(inner_end or "").isdigit() else end_i,
            "char_count": 0,
            "chunk_ids": [],
            "status": "pending",
        })
    return result


def plan_volume_distillation(
    volume_map: Any,
    pages: Sequence[Dict[str, Any]],
    toc_baseline: Any = None,
    *,
    chunks: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """按卷页数与字符预算生成全量 L2 蒸馏任务和材料单元清单。

    单卷 <=50 页且 <=35,000 字生成 1 个整卷任务；超限按连续、无重叠的
    50 页窗口切分。``units[]`` 尽量从卷内目录生成，目录缺失时以整卷为
    一个材料单元。该函数只做规划，不读取模型、不调用网络。
    """
    volumes = _volume_items(volume_map)
    page_rows = [dict(item) for item in pages or [] if isinstance(item, dict)]
    by_volume: Dict[str, List[Dict[str, Any]]] = {}
    for page in page_rows:
        volume = str(page.get("logical_vol") or page.get("volume") or "卷1")
        by_volume.setdefault(volume, []).append(page)
    for volume in volumes:
        name = str(volume.get("logical_vol") or "")
        if name:
            by_volume.setdefault(name, [])
    units = _toc_units(toc_baseline, volumes)
    units_by_volume: Dict[str, List[Dict[str, Any]]] = {}
    for unit in units:
        units_by_volume.setdefault(unit["logical_vol"], []).append(unit)
    tasks: List[Dict[str, Any]] = []
    volume_payloads: List[Dict[str, Any]] = []
    for volume in sorted(by_volume, key=_vol_sort_key):
        rows = sorted(by_volume[volume], key=lambda item: _page_number(item))
        chars = sum(_page_chars(item) for item in rows)
        declared_pages = next(
            (item.get("pdf_pages") for item in volumes if str(item.get("logical_vol") or "") == volume),
            None,
        )
        try:
            total_pages = max(len(rows), int(declared_pages or 0))
        except (TypeError, ValueError):
            total_pages = len(rows)
        # 没有逐页记录时仍可按卷页数生成一个空任务，供真实材料后续读取。
        if not rows:
            rows = [{"pdf_page": 1, "inner_page": 1, "text": "", "char_count": 0}]
        volume_units = units_by_volume.setdefault(volume, [])
        if not volume_units:
            fallback_unit = {
                "name": volume,
                "evidence_type": "其他",
                "logical_vol": volume,
                "pdf_page_start": _page_number(rows[0]),
                "pdf_page_end": max(_page_number(rows[-1]), total_pages),
                "inner_page_start": _page_inner_number(rows[0]),
                "inner_page_end": _page_inner_number(rows[-1]),
                "char_count": chars,
                "chunk_ids": [],
                "status": "pending",
            }
            volume_units.append(fallback_unit)
            units.append(fallback_unit)
        # 封面、未列入目录的附页等也要有可提交的编号，保留原有目录编号。
        listed = set()
        for u in volume_units:
            listed.update(range(max(1, u["pdf_page_start"]), min(total_pages, u["pdf_page_end"]) + 1))
        for page_no in range(1, total_pages + 1):
            if page_no in listed:
                continue
            extra = dict(logical_vol=volume, name="未编目页 P{}".format(page_no),
                         evidence_type="未编目", pdf_page_start=page_no, pdf_page_end=page_no,
                         inner_page_start=None, inner_page_end=None, chunk_ids=[], status="pending")
            units.append(extra)
            volume_units.append(extra)
        # 把字符数分配到目录单元；落在单元内的页字符数累加。
        for unit in volume_units:
            start, end = int(unit.get("pdf_page_start") or 0), int(unit.get("pdf_page_end") or 0)
            unit["char_count"] = sum(
                _page_chars(page) for page in by_volume[volume]
                if start <= _page_number(page) <= end
            ) if end >= start else int(unit.get("char_count") or 0)
        groups: List[List[Dict[str, Any]]] = []
        current: List[Dict[str, Any]] = []
        current_chars = 0
        for page in rows:
            size = _page_chars(page)
            if current and (
                len(current) >= VOLUME_SINGLE_TASK_MAX_PAGES
                or current_chars + size > VOLUME_SINGLE_TASK_MAX_CHARS
            ):
                groups.append(current)
                current, current_chars = [], 0
            current.append(page)
            current_chars += size
        if current:
            groups.append(current)
        if not groups:
            groups = [rows]
        for index, group in enumerate(groups, start=1):
            page_start = _page_number(group[0])
            page_end = _page_number(group[-1])
            if len(groups) == 1:
                task_id = "DISTILL-{}".format(volume)
            else:
                task_id = "DISTILL-{}-{} [P{}-{}]".format(volume, index, page_start, page_end)
            unit_ids = [
                unit["unit_id"] for unit in volume_units
                if int(unit.get("pdf_page_end") or 0) >= page_start
                and int(unit.get("pdf_page_start") or 0) <= page_end
            ] if any(unit.get("unit_id") for unit in volume_units) else []
            tasks.append({
                "task_id": task_id,
                "logical_vol": volume,
                "pdf_page_start": page_start,
                "pdf_page_end": page_end,
                "inner_page_start": _page_inner_number(group[0]),
                "inner_page_end": _page_inner_number(group[-1]),
                "char_count": sum(_page_chars(item) for item in group),
                "page_count": len(group),
                "unit_ids": unit_ids,
                "status": "pending",
            })
        volume_payloads.append({
            "logical_vol": volume,
            "pdf_pages": total_pages,
            "char_count": chars,
            "task_count": len([item for item in tasks if item["logical_vol"] == volume]),
        })
    # 统一编号 U001...；保留目录顺序（卷内顺序）。
    for index, unit in enumerate(units, start=1):
        unit.setdefault("unit_id", "U{:03d}".format(index))
        unit["status"] = unit.get("status") or "pending"
    # 给任务补 unit_ids（目录单元已编号之后）。
    for task in tasks:
        task["unit_ids"] = [
            unit["unit_id"] for unit in units
            if unit["logical_vol"] == task["logical_vol"]
            and int(unit.get("pdf_page_end") or 0) >= int(task["pdf_page_start"])
            and int(unit.get("pdf_page_start") or 0) <= int(task["pdf_page_end"])
        ]
    # 若调用方已有 L2 chunks，按卷页范围把 chunk_id 挂到材料单元。
    if chunks:
        for unit in units + tasks:
            unit["chunk_ids"] = [
                str(chunk.get("chunk_id")) for chunk in chunks
                if str(chunk.get("logical_vol") or "") == unit["logical_vol"]
                and int(str(chunk.get("pdf_page_range") or "0").split("-", 1)[0] or 0) <= int(unit.get("pdf_page_end") or 0)
                and int(str(chunk.get("pdf_page_range") or "0").split("-", 1)[-1] or 0) >= int(unit.get("pdf_page_start") or 0)
            ]
    return {
        "schema": "openlawyer.distillation_plan.v1",
        "plan_id": uuid.uuid4().hex,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "limits": {
            "single_task_max_pages": VOLUME_SINGLE_TASK_MAX_PAGES,
            "single_task_max_chars": VOLUME_SINGLE_TASK_MAX_CHARS,
        },
        "volumes": volume_payloads,
        "tasks": tasks,
        "task_count": len(tasks),
        "units": units,
        "unit_count": len(units),
        "note": "按卷页/字符连续切分；unit 为材料单元，L2 蒸馏完成后须 100% 覆盖。",
    }


_UNIT_CARD = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]+|[-*][ \t]+)?(?:\*\*)?\[UNIT:(U\d{3,})(?:[ \t]*\|([^\]\r\n]*))?\](?:\*\*)?",
    re.MULTILINE,
)
_CARD_RANGE = re.compile(r"(?<![A-Za-z])P(?:DF)?\s*(\d+)(?:\s*[-–—~至]\s*P?(\d+))?\s*$", re.I)


def _check_cards(task: Dict[str, Any], units: Dict[str, Any], content: str,
                 declared: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """以独立的材料单元清单核对实际头卡、卷页及正文。跨任务材料每段均须有记录。"""
    start, end = task["pdf_page_start"], task["pdf_page_end"]
    volume = task["logical_vol"]
    ranges = {uid: (max(start, u["pdf_page_start"]), min(end, u["pdf_page_end"]))
              for uid, u in units.items() if u["logical_vol"] == volume
              and u["pdf_page_end"] >= start and u["pdf_page_start"] <= end}
    errors = []
    if not ranges:
        errors.append("此任务没有可核对的材料单元，请检查目录与页码")
    cards = list(_UNIT_CARD.finditer(content))
    if len(cards) != len(re.findall(r"\[UNIT:", content)):
        errors.append("存在格式错误的 UNIT 头卡")
    seen, valid, pages = set(), set(), set()
    for i, card in enumerate(cards):
        uid = card[1]
        if uid in seen:
            errors.append("重复编号 " + uid)
            continue
        seen.add(uid)
        if uid not in ranges:
            errors.append("本任务以外的编号 " + uid)
            continue
        body = content[card.end():cards[i+1].start() if i+1 < len(cards) else len(content)]
        body = re.sub(r"<!--.*?-->", "", body, flags=re.S).strip()
        if not re.search(r"[^\W_]", body) or body in ("待填", "待补充", "TODO"):
            errors.append(uid + " 缺少正文")
            continue
        coords = (card[2] or "").split("|", 1)[0].strip()
        match = _CARD_RANGE.search(coords)
        if not match or coords[:match.start()].strip() not in ("", volume):
            errors.append(uid + " 卷页格式应为 " + volume + " P起-止")
            continue
        lo, hi = ranges[uid]
        if (int(match[1]), int(match[2] or match[1])) != (lo, hi):
            errors.append("{} 应为 {} P{}-{}".format(uid, volume, lo, hi))
            continue
        valid.add(uid)
        pages.update(range(lo, hi + 1))
    if set(range(start, end + 1)) != pages:
        errors.append("单元未覆盖完整任务页范围，请检查缺项和目录")
    missing = sorted(set(ranges) - valid)
    for uid in missing:
        errors.append("缺失 {} {} P{}-{}".format(uid, volume, *ranges[uid]))
    if declared is not None and (not all(isinstance(x, str) for x in declared)
                                 or len(declared) != len(valid) or set(declared) != valid):
        errors.append("unit_ids 与实际有效头卡不符")
    return {"ok": not errors, "errors": errors, "unit_ids": sorted(valid),
            "missing_units": missing, "covered_pages": sorted(pages),
            "missing_pages": sorted(set(range(start, end + 1)) - pages),
            "header_card_count": len(cards), "header_card_ok": not errors}
