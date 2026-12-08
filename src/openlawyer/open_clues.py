# -*- coding: utf-8 -*-
"""open_clues.json 悬念池：追加材料后保留未闭合问题，禁止静默丢失。"""

from __future__ import annotations

import datetime as _dt
import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

__all__ = ["clues_path", "load_open_clues", "merge_open_clues", "upsert_clue"]


def clues_path(case_dir: Any) -> Path:
    return Path(case_dir).expanduser().resolve() / "01_ledger_db" / "open_clues.json"


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def load_open_clues(case_dir: Any) -> List[Dict[str, Any]]:
    path = clues_path(case_dir)
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(payload, dict):
        payload = payload.get("clues") or []
    return [item for item in payload if isinstance(item, dict)] if isinstance(payload, list) else []


def _write(case_dir: Any, clues: Iterable[Dict[str, Any]]) -> Path:
    path = clues_path(case_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    values = sorted(list(clues), key=lambda item: str(item.get("id") or ""))
    payload = {
        "schema": "openlawyer.open_clues.v1",
        "updated_at": _now(),
        "clues": values,
    }
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(temp, 0o600)
    except OSError:
        pass
    os.replace(temp, path)
    return path


def merge_open_clues(case_dir: Any, new_clues: Optional[Iterable[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    existing = load_open_clues(case_dir)
    by_id = {str(item.get("id") or ""): dict(item) for item in existing if item.get("id")}
    for index, item in enumerate(new_clues or []):
        if not isinstance(item, dict):
            continue
        clue = dict(item)
        clue_id = str(clue.get("id") or "clue-{:03d}".format(len(by_id) + index + 1))
        clue["id"] = clue_id
        clue.setdefault("status", "open")
        clue.setdefault("created_at", _now())
        if clue_id in by_id:
            old = by_id[clue_id]
            old.update({key: value for key, value in clue.items() if value not in (None, "")})
        else:
            by_id[clue_id] = clue
    values = list(by_id.values())
    _write(case_dir, values)
    return values


def upsert_clue(case_dir: Any, clue: Dict[str, Any]) -> List[Dict[str, Any]]:
    return merge_open_clues(case_dir, [clue])
