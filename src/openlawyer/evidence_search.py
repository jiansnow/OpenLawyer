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
        # 路径级防环：允许 A→B→C，也允许不同起点路径重复经过同一节点；
        # 严禁使用全局 visited 剪断合法 2 跳链路。
        queue = deque([(start, [start], [])])
        while queue and len(paths) < 400:
            current, node_path, chunk_path = queue.popleft()
            if len(node_path) - 1 >= max(0, int(max_hops)):
                continue
            for neighbour, chunk_id in adjacency.get(current, []):
                if neighbour in node_path:
                    continue
                next_chunks = chunk_path + ([chunk_id] if chunk_id else [])
                next_path = node_path + [neighbour]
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


_LEGAL_TERMS = tuple(sorted({
    word for group in LEGAL_SYNONYM_GROUPS for word in group
} | {
    "实际控制人", "非法占有", "合同诈骗", "职务侵占", "诈骗", "明知", "供述", "讯问",
    "询问", "辨认", "银行流水", "转账记录", "微信聊天", "收条", "收据", "对账",
    "抵销", "履约", "交付", "违约", "损失", "金额", "万元", "亿元", "货款", "保证金",
}, key=len, reverse=True))

_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_AMOUNT_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:亿元|万元|元|%|％|‰|个基点|万|亿)")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_\-]{1,}|\d+(?:\.\d+)?")


def _tokenize(text: str) -> List[str]:
    """纯标准库混合分词：代号/金额/英文 + 法律词表 + 2/3-gram。

    连续汉字不再作为一个 token；例如
    “谁向实际控制人转账30万元” → 实际控制人、转账、30、万元、2/3-gram。
    """
    raw = str(text or "")
    tokens: List[str] = []
    for match in _ENTITY_RE.finditer(raw):
        tokens.append(match.group(0))
    for match in _AMOUNT_RE.finditer(raw):
        full = re.sub(r"\s+", "", match.group(0))
        tokens.append(full)
        number = re.match(r"\d+(?:\.\d+)?", full)
        unit = re.search(r"(亿元|万元|元|%|％|‰|个基点|万|亿)$", full)
        if number:
            tokens.append(number.group(0))
        if unit:
            tokens.append(unit.group(1))
    cleaned = _ENTITY_RE.sub(" ", raw)
    for match in _WORD_RE.finditer(cleaned):
        tokens.append(match.group(0))
    for run in _CJK_RUN_RE.findall(cleaned):
        if not run:
            continue
        for term in _LEGAL_TERMS:
            if term in run:
                tokens.append(term)
        # 2/3-gram 兜底，覆盖词表未收录的人名、动作和口语表达。
        for size in (2, 3):
            if len(run) < size:
                continue
            for index in range(0, len(run) - size + 1):
                tokens.append(run[index:index + size])
    # 保持确定性；短 token 不会压掉完整法律词。
    result: List[str] = []
    for token in tokens:
        token = token.strip()
        if token and token not in result:
            result.append(token)
    return result


def _query_terms(query: str) -> List[str]:
    terms = set(expand_query(query))
    terms.update(_tokenize(query))
    for group in LEGAL_SYNONYM_GROUPS:
        if any(word in query for word in group):
            terms.update(group)
    return sorted((term for term in terms if term), key=lambda item: (-len(item), item))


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


def _chunk_hit(chunk: Dict[str, Any], *, source: str, score: float = 0.0, **extra: Any) -> Dict[str, Any]:
    item = {
        "chunk_id": chunk.get("chunk_id"),
        "logical_vol": chunk.get("logical_vol"),
        "original_filename": chunk.get("original_filename"),
        "pdf_page_range": chunk.get("pdf_page_range"),
        "inner_page_range": chunk.get("inner_page_range"),
        "source_seq": chunk.get("source_seq"),
        "evidence_type": chunk.get("evidence_type"),
        "score": round(float(score), 4),
        "snippet": str(chunk.get("text_masked") or "")[:500],
        "source": source,
    }
    item.update(extra)
    return item


def _merge_hits(bm25_hits: Sequence[Dict[str, Any]], probe_hits: Sequence[Dict[str, Any]],
                hop: Dict[str, Any], chunk_map: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    merged: Dict[str, Dict[str, Any]] = {}
    for hit in list(bm25_hits) + list(probe_hits):
        chunk_id = str(hit.get("chunk_id") or "")
        if not chunk_id:
            continue
        candidate = dict(hit)
        candidate.setdefault("source", "bm25" if hit in bm25_hits else "reverse_probe")
        if chunk_id not in merged or float(candidate.get("score") or 0) > float(merged[chunk_id].get("score") or 0):
            merged[chunk_id] = candidate
    for path in hop.get("paths") or []:
        for chunk_id in path.get("chunk_ids") or []:
            if chunk_id in chunk_map:
                candidate = _chunk_hit(
                    chunk_map[chunk_id],
                    source="multi_hop",
                    score=0.35 + 0.05 * int(path.get("hops") or 1),
                    hop_path=path.get("nodes") or [],
                    hop_start=path.get("start"),
                )
                if chunk_id not in merged:
                    merged[chunk_id] = candidate
    return sorted(merged.values(), key=lambda item: (-float(item.get("score") or 0), str(item.get("chunk_id") or "")))


def _search_electronic_terms(case_dir: Any, query: str, terms: Sequence[str], *, limit: int) -> List[Dict[str, Any]]:
    candidates = [query]
    for term in terms:
        if term and term not in candidates and (len(term) >= 2 or term.isdigit()):
            candidates.append(term)
        if len(candidates) >= 20:
            break
    found: Dict[Tuple[str, Any, str], Dict[str, Any]] = {}
    for term in candidates:
        for hit in search_electronic_records(case_dir, term, limit=limit):
            key = (str(hit.get("logical_vol") or ""), hit.get("row_no"), str(hit.get("text_masked") or ""))
            if key not in found:
                item = dict(hit)
                item["source"] = "electronic"
                item["chunk_id"] = "ELECTRONIC:{}:{}".format(item.get("logical_vol") or "", item.get("row_no") or "")
                item["snippet"] = str(item.get("text_masked") or "")[:500]
                found[key] = item
    return list(found.values())


def search_evidence(
    case_dir: Any,
    query: str,
    *,
    limit: int = 20,
    max_hops: int = 4,
    include_electronic: bool = True,
) -> Dict[str, Any]:
    """四路融合检索：BM25＋反向探针＋实体图多跳＋SQLite 电子数据。

    query 由 MCP 层先做 Masker 脱敏；本函数仍接受已脱敏 query，保证 CLI/测试
    可直接调用。四路结果统一去重；图路径的 chunk_ids 必须并入主结果。
    """
    chunks = _read_l2(case_dir)
    chunk_map = {str(chunk.get("chunk_id")): chunk for chunk in chunks}
    terms = _query_terms(query)
    bm25_hits = _bm25(chunks, terms, limit=limit)
    probe = reverse_probe(chunks, terms[:20], max_hits=limit) if chunks and terms else {"hits": []}
    graph = _load_graph(case_dir)
    nodes = graph.get("nodes") or {}
    seed_candidates: List[str] = [term for term in terms if term in nodes]
    for hit in list(bm25_hits) + list(probe.get("hits") or []):
        for entity in _ENTITY_RE.findall(str(hit.get("snippet") or "")):
            if entity not in seed_candidates:
                seed_candidates.append(entity)
    hop = multi_hop_trace(graph, seed_candidates, max_hops=max_hops) if seed_candidates else {
        "seed_count": 0, "max_hops": max_hops, "path_count": 0, "paths": []
    }
    hop["seed_count"] = len(seed_candidates)
    hop["seeds"] = seed_candidates[:20]
    electronic = _search_electronic_terms(case_dir, query, terms, limit=limit) if include_electronic else []
    hits = _merge_hits(bm25_hits, probe.get("hits") or [], hop, chunk_map)
    for item in electronic:
        hits.append(dict(item))
    hits = hits[:max(1, int(limit))]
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
        "open_clues": load_open_clues(case_dir),
        "note": "四路融合：BM25＋反向探针＋实体图路径＋电子数据；只返回脱敏命中。",
    }
    text_dump = json.dumps(result, ensure_ascii=False)
    if len(text_dump) > 3000:
        result["hits"] = result["hits"][:max(1, limit // 2)]
        result["reverse_probe"]["hits"] = result["reverse_probe"]["hits"][:max(1, limit // 2)]
        result["electronic_hits"] = result["electronic_hits"][:5]
        result["truncated"] = True
    return result
