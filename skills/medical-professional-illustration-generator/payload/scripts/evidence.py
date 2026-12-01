from __future__ import annotations

import os
import re
import statistics
from datetime import datetime
from typing import Any

# 指南文本块带 rerankScore；实测相关命中 top1 约 0.7，噪声命中 0.23–0.31。
# 低于该阈值时判定为"形式上命中、实质无依据"，进入补证/联网分支。
DEFAULT_RELEVANCE_THRESHOLD = 0.40

# 去掉"生成/画一张"这类指令词，只保留医学检索语义。
# 注意：不删除"机制""对比""流程"等有检索价值的词。
NOISE_PHRASES = (
    "生成一张",
    "生成一幅",
    "生成",
    "绘制一张",
    "绘制",
    "画一张",
    "画一幅",
    "画",
    "帮我做",
    "帮我",
    "请帮",
    "请",
    "制作一张",
    "制作",
    "做一张",
    "做一幅",
    "一张",
    "一幅",
    "示意图",
    "图示",
    "机制图",
    "流程图",
    "对比图",
    "结构图",
    "解剖图",
    "配图",
    "图片",
)

SNIPPET_LIMIT = 260
GUIDE_SNIPPET_LIMIT = 600

# 数值 + 单位，用于提示"用户提到的剂量/比例未在依据中出现"。
NUMERIC_PATTERN = re.compile(
    r"\d+(?:\.\d+)?\s*(?:mg|g|μg|ug|ml|mL|%|次|天|周|月|年|mmol/L|mmHg|IU|U)",
    re.IGNORECASE,
)


def normalize_query(request: str, limit: int = 40) -> str:
    """Strip generation verbs and keep only a short, clean medical query.

    实测：把整段构图说明当检索式会得到 0.23–0.31 的无关命中，且在报告里显示成
    "…注射液作用 ，体现脂质体包裹…" 这种破碎文本。这里按标点截断并限长。
    """
    text = str(request or "")
    for phrase in sorted(NOISE_PHRASES, key=len, reverse=True):
        text = text.replace(phrase, " ")
    text = re.sub(r"\s+", " ", text).strip(" ，,。.;；、")
    head = re.split(r"[，。；、,;:：\n]", text)[0].strip()
    head = re.sub(r"\s+", " ", head)
    if not head:
        head = text
    return head[:limit].rstrip() or str(request or "").strip()[:limit]


def _truncate(text: Any, limit: int = SNIPPET_LIMIT) -> str:
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(raw) <= limit:
        return raw
    return raw[: limit - 1].rstrip() + "…"


def _query_ngrams(query: str, sizes: tuple[int, ...] = (5, 4, 3)) -> list[str]:
    """Candidate anchors for locating the relevant passage inside a long block."""
    compact = re.sub(r"[\s，。；：、·•（）()【】\[\]《》]+", "", str(query or ""))
    grams: list[str] = []
    for size in sizes:
        for start in range(0, max(0, len(compact) - size + 1)):
            gram = compact[start : start + size]
            if gram and gram not in grams:
                grams.append(gram)
    return grams


def _smart_snippet(text: Any, query: str, limit: int) -> str:
    """Return a window around the query terms instead of only the block head.

    Long guideline blocks often bury the mechanism sentence far past the first
    paragraph; a head-only snippet would silently drop the evidence.
    """
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(raw) <= limit:
        return raw
    anchor = -1
    for gram in _query_ngrams(query):
        pos = raw.find(gram)
        if pos != -1:
            anchor = pos
            break
    if anchor < 0:
        return raw[: limit - 1].rstrip() + "…"
    start = max(0, anchor - 300)
    end = min(len(raw), start + limit)
    start = max(0, end - limit)
    piece = raw[start:end].strip()
    if start > 0:
        piece = "…" + piece
    if end < len(raw):
        piece = piece.rstrip() + "…"
    return piece


def _parse_instruction(data: Any, query: str = "") -> list[dict[str, Any]]:
    """5.3.1 返回 data 为 {来源: [条目]}。"""
    parsed: list[dict[str, Any]] = []
    if not isinstance(data, dict):
        return parsed
    for source, rows in data.items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            title = row.get("genericNames") or row.get("tradeNames") or row.get("englishName") or "未命名说明书"
            trade = row.get("tradeNames") or ""
            snippet_bits = []
            if row.get("indication"):
                snippet_bits.append(f"适应症：{row['indication']}")
            if row.get("contraindications"):
                snippet_bits.append(f"禁忌：{row['contraindications']}")
            if not snippet_bits and row.get("precautions"):
                snippet_bits.append(f"注意事项：{row['precautions']}")
            parsed.append(
                {
                    "kind": "instruction",
                    "source": str(source),
                    "title": str(title),
                    "subtitle": str(trade),
                    "publisher": str(row.get("enterpriseName") or ""),
                    "year": "",
                    "snippet": _truncate("；".join(snippet_bits)),
                    "url": str(row.get("url") or ""),
                }
            )
    return parsed


def _parse_guide_block(data: Any, query: str = "") -> list[dict[str, Any]]:
    """5.3.4 返回 data.guides[]，blocks 为精排后的最佳文本块。"""
    parsed: list[dict[str, Any]] = []
    if not isinstance(data, dict):
        return parsed
    guides = data.get("guides")
    if not isinstance(guides, list):
        return parsed
    for row in guides:
        if not isinstance(row, dict):
            continue
        blocks = row.get("blocks") or []
        snippet = ""
        if isinstance(blocks, list) and blocks:
            primary = _smart_snippet(blocks[0], query, GUIDE_SNIPPET_LIMIT)
            pieces = [primary] if primary else []
            if len(primary) < 200 and len(blocks) > 1 and blocks[1]:
                pieces.append(_smart_snippet(blocks[1], query, GUIDE_SNIPPET_LIMIT // 2))
            snippet = "；".join(piece for piece in pieces if piece)
        elif row.get("introduction"):
            snippet = _smart_snippet(row["introduction"], query, GUIDE_SNIPPET_LIMIT)
        parsed.append(
            {
                "kind": "guide-block",
                "source": "指南",
                "title": str(row.get("title") or "未命名指南"),
                "subtitle": "",
                "publisher": str(row.get("formulator") or ""),
                "year": str(row.get("year") or ""),
                "snippet": snippet,
                "url": str(row.get("url") or ""),
                "rerank_score": row.get("rerankScore"),
            }
        )
    return parsed


PARSERS = {
    "instruction": _parse_instruction,
    "guide-block": _parse_guide_block,
}


def _numeric_warnings(request: str, items: list[dict[str, Any]]) -> list[str]:
    """Flag numbers in the request that no evidence snippet supports."""
    requested = {re.sub(r"\s+", "", m.group(0)).lower() for m in NUMERIC_PATTERN.finditer(request or "")}
    if not requested:
        return []
    haystack = " ".join(
        f"{item.get('snippet', '')} {item.get('title', '')}" for item in items
    )
    haystack = re.sub(r"\s+", "", haystack).lower()
    missing = sorted(token for token in requested if token not in haystack)
    if not missing:
        return []
    return [f"需求中的数值「{token}」未在检索结果中出现，图中不应直接使用该数值。" for token in missing]


def _fingerprint(text: Any) -> str:
    """Normalise text so formatting-only differences collapse to one key."""
    raw = str(text or "")
    raw = re.sub(r"[\s，。；：、·•（）()【】\[\]《》\-—_/]+", "", raw)
    return raw[:60]


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop near-identical rows.

    Guide blocks are keyed by content fingerprint (same guideline can contribute
    several distinct blocks). Drug labels are keyed by title only, because the
    same product is often returned once per source register with identical text;
    their source registers are merged into one row.
    """
    seen: dict[tuple[str, ...], dict[str, Any]] = {}
    kept: list[dict[str, Any]] = []
    for item in items:
        kind = str(item.get("kind") or "")
        title_fp = _fingerprint(item.get("title"))
        key: tuple[str, ...]
        if kind == "instruction":
            key = (kind, title_fp)
        else:
            key = (kind, title_fp, _fingerprint(item.get("snippet")))
        if key in seen:
            existing = seen[key]
            source = str(item.get("source") or "")
            if source and source not in str(existing.get("source") or ""):
                existing["source"] = f"{existing.get('source') or ''}/{source}".strip("/")
            continue
        seen[key] = item
        kept.append(item)
    return kept


def collect_evidence(
    client: Any,
    request: str,
    *,
    count_guide: int = 5,
    count_instruction: int = 5,
    actions: tuple[str, ...] = ("guide-block",),
    fallback_action: str | None = None,
    query_override: str | None = None,
    relevance_threshold: float | None = None,
) -> dict[str, Any]:
    """Query the routed evidence endpoint and normalise the payload into a flat item list.

    Normal cost is one request per diagram. `fallback_action` is only attempted when
    the primary source returns zero items, which is cheaper than jumping to web search.
    """
    query = (query_override or "").strip() or normalize_query(request)
    items: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    raw_counts: dict[str, int] = {}
    fallback_used = False

    def run(action: str) -> int:
        parser = PARSERS.get(action)
        if parser is None:
            return 0
        count = count_guide if action == "guide-block" else count_instruction
        try:
            body = client.search_evidence(action, query, count=count)
        except Exception as exc:  # noqa: BLE001 - transport errors must not abort the whole run
            errors.append({"action": action, "error": f"{type(exc).__name__}: {exc}"})
            raw_counts[action] = 0
            return 0
        if str(body.get("code")) not in ("200", "0"):
            msg = str(body.get("msg"))[:300]
            errors.append(
                {
                    "action": action,
                    "code": body.get("code"),
                    "msg": msg,
                    "forbidden": "不允许调用" in msg or "无权限" in msg,
                }
            )
            raw_counts[action] = 0
            return 0
        parsed = parser(body.get("data"), query)
        raw_counts[action] = len(parsed)
        items.extend(parsed)
        return len(parsed)

    for action in actions:
        run(action)

    if not items and fallback_action and fallback_action not in actions:
        fallback_used = True
        run(fallback_action)

    items = _dedupe(items)
    for index, item in enumerate(items, start=1):
        item["id"] = index

    threshold = relevance_threshold
    if threshold is None:
        try:
            threshold = float(os.environ.get("BAITONG_RELEVANCE_THRESHOLD", DEFAULT_RELEVANCE_THRESHOLD))
        except ValueError:
            threshold = DEFAULT_RELEVANCE_THRESHOLD

    scores = [
        float(item["rerank_score"])
        for item in items
        if isinstance(item.get("rerank_score"), (int, float))
    ]
    top1 = max(scores) if scores else None
    median = round(statistics.median(scores), 4) if scores else None
    low_relevance = bool(scores) and top1 is not None and top1 < threshold

    if items and low_relevance:
        status = "low_relevance"
    elif items:
        status = "ok"
    elif errors and all(error.get("forbidden") for error in errors):
        status = "forbidden"
    elif errors:
        status = "error"
    else:
        status = "no_hit"

    return {
        "status": status,
        "query": query,
        "original_request": request,
        "fetched_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "actions": list(raw_counts),
        "fallback_used": fallback_used,
        "counts": raw_counts,
        "relevance": {
            "evaluated": bool(scores),
            "top1": round(top1, 4) if top1 is not None else None,
            "median": median,
            "threshold": threshold,
            "low_relevance": low_relevance,
        },
        "total": len(items),
        "items": items,
        "warnings": _numeric_warnings(request, items),
        "errors": errors,
    }
