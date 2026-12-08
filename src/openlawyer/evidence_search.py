# -*- coding: utf-8 -*-
"""L2 证据检索：法律同义词扩展、BM25、实体图谱 4 跳寻路与 open_clues。

全部本地、零大模型 token；返回值由调用方（MCP）再做 3,000 字熔断。
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, deque
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .electronic_records import search_electronic_records
from .ledger_engine import L2Store, reverse_probe
from .open_clues import load_open_clues, merge_open_clues

__all__ = [
    "LEGAL_SYNONYM_GROUPS",
    "build_entity_graph",
    "entity_graph_path",
    "expand_query",
    "multi_hop_trace",
    "search_evidence",
]

LEGAL_SYNONYM_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("借款", "借贷", "民间借贷", "欠款", "借条", "借据"),
    ("转账", "支付", "付款", "流水", "银行流水", "汇款"),
    ("合同", "协议", "约定", "条款", "补充协议"),
    ("聊天", "微信", "短信", "通话", "语音", "聊天记录"),
    ("还款", "偿还", "清偿", "归还", "抵债"),
    ("利息", "利率", "砍头息", "逾期利息", "违约金"),
    ("担保", "保证", "抵押", "质押", "连带责任"),
    ("违约", "赔偿", "损失", "解除", "终止"),
    ("身份", "主体", "法定代表人", "股东", "实际控制人"),
    ("时间", "日期", "期限", "起算", "到期"),
    ("收条", "收据", "发票", "对账", "结算"),
    ("电子数据", "手机", "检材", "取证", "提取"),
)

_ENTITY_RE = re.compile(r"【[人单址证电账号车邮代][2-9A-HJ-NP-Z]{6}】")


def expand_query(query: str) -> List[str]:
    text = str(query or "").strip()
    if not text:
        return []
    values = {text}
    for group in LEGAL_SYNONYM_GROUPS:
        if any(word in text for word in group):
            values.update(group)
    return sorted(values, key=len, reverse=True)


def entity_graph_path(case_dir: Any) -> Path:
    return Path(case_dir).expanduser().resolve() / "01_ledger_db" / "entity_graph.json"


def build_entity_graph(chunks: Sequence[Dict[str, Any]], *, case_dir: Any = None) -> Dict[str, Any]:
    nodes: Dict[str, Dict[str, Any]] = {}
    edges: List[Dict[str, Any]] = []
    for chunk in chunks:
        chunk_id = str(chunk.get("chunk_id") or "")
        text = str(chunk.get("text_masked") or "")
        entities = sorted(set(_ENTITY_RE.findall(text)))
        for entity in entities:
            node = nodes.setdefault(entity, {
                "id": entity,
                "type": "entity_code",
                "chunk_ids": [],
                "volumes": [],
            })
            if chunk_id not in node["chunk_ids"]:
                node["chunk_ids"].append(chunk_id)
            volume = str(chunk.get("logical_vol") or "")
            if volume and volume not in node["volumes"]:
                node["volumes"].append(volume)
        for index, left in enumerate(entities):
            for right in entities[index + 1:]:
                edges.append({"source": left, "target": right, "chunk_id": chunk_id, "weight": 1})
    payload = {
        "schema": "openlawyer.entity_graph.v1",
        "nodes": nodes,
        "edges": edges,
        "node_count": len(nodes),
        "edge_count": len(edges),
        "note": "由 L2 脱敏代号在本地共现生成，不含真名，不调用大模型。",
    }
    if case_dir is not None:
        path = entity_graph_path(case_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def _load_graph(case_dir: Any) -> Dict[str, Any]:
    path = entity_graph_path(case_dir)
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                return payload
        except (OSError, json.JSONDecodeError):
            pass
    return {"nodes": {}, "edges": []}


def _adjacency(graph: Dict[str, Any]) -> Dict[str, List[Tuple[str, str]]]:
    adjacency: Dict[str, List[Tuple[str, str]]] = {}
    for edge in graph.get("edges") or []:
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        chunk_id = str(edge.get("chunk_id") or "")
        if not source or not target:
            continue
        adjacency.setdefault(source, []).append((target, chunk_id))
        adjacency.setdefault(target, []).append((source, chunk_id))
    return adjacency


def multi_hop_trace(
    graph: Dict[str, Any],
    seeds: Sequence[str],
    *,
    max_hops: int = 4,
) -> Dict[str, Any]:
    """在 0-Token 实体图上做最多 4 跳 BFS，返回最短证据链。"""
    adjacency = _adjacency(graph)
    nodes = graph.get("nodes") or {}
    starts = [str(item) for item in seeds if str(item) in nodes or str(item) in adjacency]
    paths: List[Dict[str, Any]] = []
    for start in starts:
        queue = deque([(start, [start], [])])
        visited = {start}
        while queue:
            current, node_path, chunk_path = queue.popleft()
            if len(node_path) - 1 >= max(0, int(max_hops)):
                continue
            for neighbour, chunk_id in adjacency.get(current, []):
                if neighbour in visited:
                    continue
                next_chunks = chunk_path + ([chunk_id] if chunk_id else [])
                next_path = node_path + [neighbour]
                visited.add(neighbour)
                paths.append({
                    "start": start,
                    "nodes": next_path,
                    "chunk_ids": list(dict.fromkeys(next_chunks)),
                    "hops": len(next_path) - 1,
                })
                queue.append((neighbour, next_path, next_chunks))
    paths.sort(key=lambda item: (int(item["hops"]), item["start"], item["nodes"]))
    return {
        "seed_count": len(starts),
        "max_hops": int(max_hops),
        "path_count": len(paths),
        "paths": paths[:80],
    }


def _tokenize(text: str) -> List[str]:
    return [token for token in re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{2,}", text or "") if token]


def _bm25(chunks: Sequence[Dict[str, Any]], query_terms: Sequence[str], *, limit: int = 20) -> List[Dict[str, Any]]:
    documents = []
    for chunk in chunks:
        tokens = _tokenize(str(chunk.get("text_masked") or ""))
        documents.append((chunk, tokens, Counter(tokens)))
    count = len(documents)
    if not count:
        return []
    average = sum(len(tokens) for _, tokens, _ in documents) / float(count)
    document_frequency = Counter()
    for _, _, freq in documents:
        for term in query_terms:
            if freq.get(term):
                document_frequency[term] += 1
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for chunk, tokens, freq in documents:
        score = 0.0
        length = len(tokens)
        for term in query_terms:
            tf = freq.get(term, 0)
            if not tf:
                continue
            df = document_frequency.get(term, 0)
            idf = math.log(1.0 + (count - df + 0.5) / (df + 0.5))
            score += idf * ((tf * 2.2) / (tf + 1.2 * (0.25 + 0.75 * length / max(1.0, average))))
        if score > 0:
            scored.append((score, chunk))
    scored.sort(key=lambda item: item[0], reverse=True)
    results: List[Dict[str, Any]] = []
    for score, chunk in scored[:limit]:
        results.append({
            "chunk_id": chunk.get("chunk_id"),
            "logical_vol": chunk.get("logical_vol"),
            "pdf_page_range": chunk.get("pdf_page_range"),
            "inner_page_range": chunk.get("inner_page_range"),
            "score": round(score, 4),
            "snippet": str(chunk.get("text_masked") or "")[:500],
            "source": "L2",
        })
    return results


def _read_l2(case_dir: Any) -> List[Dict[str, Any]]:
    path = Path(case_dir).expanduser().resolve() / "01_ledger_db" / "l2_chunks.jsonl"
    if not path.is_file():
        return []
    return L2Store.from_file(path).chunks


def search_evidence(
    case_dir: Any,
    query: str,
    *,
    limit: int = 20,
    max_hops: int = 4,
    include_electronic: bool = True,
) -> Dict[str, Any]:
    chunks = _read_l2(case_dir)
    terms = expand_query(query)
    bm25_hits = _bm25(chunks, terms, limit=limit)
    probe = reverse_probe(chunks, terms[:12], max_hits=limit) if chunks and terms else {"hits": []}
    graph = _load_graph(case_dir)
    seeds = [term for term in terms if term in (graph.get("nodes") or {})]
    hop = multi_hop_trace(graph, seeds, max_hops=max_hops) if seeds else {"path_count": 0, "paths": []}
    electronic = search_electronic_records(case_dir, query, limit=limit) if include_electronic else []
    clues = load_open_clues(case_dir)
    hits = bm25_hits
    if not hits:
        hits = probe.get("hits") or []
    result = {
        "query": query,
        "expanded_terms": terms,
        "hit_count": len(hits),
        "hits": hits,
        "reverse_probe": {
            "hit_count": int(probe.get("hit_count") or len(probe.get("hits") or [])),
            "hits": (probe.get("hits") or [])[:limit],
        },
        "multi_hop_trace": hop,
        "electronic_hits": electronic,
        "open_clues": clues,
        "note": "只返回 L2/电子数据底表的脱敏命中；单次调用由 MCP 层熔断到 3000 字。",
    }
    text = json.dumps(result, ensure_ascii=False)
    if len(text) > 3000:
        result["hits"] = result["hits"][:max(1, limit // 2)]
        result["reverse_probe"]["hits"] = result["reverse_probe"]["hits"][:max(1, limit // 2)]
        result["electronic_hits"] = result["electronic_hits"][:5]
        result["truncated"] = True
    return result
