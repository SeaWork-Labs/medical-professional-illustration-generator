from __future__ import annotations

from datetime import datetime
from typing import Any


def _cell(value: Any, limit: int = 120) -> str:
    """Make a value safe for a markdown table cell."""
    text = str(value or "").replace("\r", " ").replace("\n", " ").replace("|", "／").strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text or "—"


def _link(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return "—"
    if raw.startswith("http://") or raw.startswith("https://"):
        return f"[打开]({raw})"
    return _cell(raw)


def _group(items: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [item for item in items if item.get("kind") == kind]


def build_report(
    *,
    title: str,
    image_rel_path: str,
    ratio: str,
    deliver_size: str,
    file_bytes: int,
    request: str,
    evidence: dict[str, Any],
    selected: list[dict[str, Any]],
    elements: list[str],
    note: str = "",
) -> str:
    now = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    lines: list[str] = []
    lines.append(f"# {title}")
    lines.append("")
    lines.append(f"> 生成时间：{now}　|　检索式：`{evidence.get('query', '')}`")
    lines.append("")
    lines.append("## 一、图示")
    lines.append("")
    lines.append(f"![{title}]({image_rel_path})")
    lines.append("")
    lines.append("| 项目 | 值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 比例 | {ratio} |")
    lines.append(f"| 交付尺寸 | {deliver_size} px |")
    lines.append(f"| 格式 | PNG |")
    lines.append(f"| 文件大小 | {file_bytes / 1024:.0f} KB |")
    lines.append(f"| 文件 | `{image_rel_path}` |")
    if elements:
        lines.append(f"| 图内要素 | {'；'.join(elements)} |")
    lines.append("")

    lines.append("## 二、依据")
    lines.append("")
    if not selected:
        lines.append("未检出可支撑图内要素的依据。**本图不可作为临床证据使用。**")
        lines.append("")
    else:
        lines.append(f"以下 {len(selected)} 条依据用于校验图内要素，**未渲染进图片**。")
        lines.append("")

        instructions = _group(selected, "instruction")
        if instructions:
            lines.append(f"### 药品说明书（{len(instructions)} 条）")
            lines.append("")
            lines.append("| # | 名称 | 来源 | 关键内容 | 链接 |")
            lines.append("| --- | --- | --- | --- | --- |")
            for item in instructions:
                name = item.get("title", "")
                if item.get("subtitle"):
                    name = f"{name}（{item['subtitle']}）"
                lines.append(
                    f"| {item.get('id', '')} | {_cell(name, 40)} | {_cell(item.get('source'), 12)} "
                    f"| {_cell(item.get('snippet'), 160)} | {_link(item.get('url', ''))} |"
                )
            lines.append("")

        guides = _group(selected, "guide-block")
        if guides:
            lines.append(f"### 指南文本块（{len(guides)} 条）")
            lines.append("")
            lines.append("| # | 指南 | 年份 | 机构 | 关键结论 | 链接 |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for item in guides:
                lines.append(
                    f"| {item.get('id', '')} | {_cell(item.get('title'), 40)} | {_cell(item.get('year'), 8)} "
                    f"| {_cell(item.get('publisher'), 20)} | {_cell(item.get('snippet'), 380)} "
                    f"| {_link(item.get('url', ''))} |"
                )
            lines.append("")

        web = _group(selected, "web")
        if web:
            lines.append(f"### 联网检索补充（{len(web)} 条，灵犀未命中）")
            lines.append("")
            lines.append("| # | 标题 | 来源 | 年份 | 关键内容 | 链接 |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for item in web:
                lines.append(
                    f"| {item.get('id', '')} | {_cell(item.get('title'), 40)} | {_cell(item.get('publisher'), 24)} "
                    f"| {_cell(item.get('year'), 8)} | {_cell(item.get('snippet'), 160)} "
                    f"| {_link(item.get('url', ''))} |"
                )
            lines.append("")

    selected_ids = {item.get("id") for item in selected}
    excluded = [item for item in (evidence.get("items") or []) if item.get("id") not in selected_ids]
    if excluded:
        lines.append(f"### 已剔除条目（{len(excluded)} 条，未纳入依据）")
        lines.append("")
        lines.append("以下条目未通过相关性筛选或经人工判定不支撑图内要素，**不作为依据引用**。")
        lines.append("")
        for item in excluded[:12]:
            score = item.get("rerank_score")
            score_text = f"，相关性 {score}" if isinstance(score, (int, float)) else ""
            lines.append(f"- [{item.get('id', '')}] {_cell(item.get('title'), 60)}{score_text}")
        if len(excluded) > 12:
            lines.append(f"- …另有 {len(excluded) - 12} 条，略")
        lines.append("")

    lines.append("## 三、检索与校验说明")
    lines.append("")
    counts = evidence.get("counts") or {}
    lines.append(f"- 需求原文：{request}")
    lines.append(f"- 检索式：`{evidence.get('query', '')}`")
    if counts:
        pairs = "、".join(f"{key} {value} 条" for key, value in counts.items())
        lines.append(f"- 接口命中：{pairs}")
    else:
        lines.append("- 接口命中：无")

    relevance = evidence.get("relevance") or {}
    if relevance.get("evaluated"):
        lines.append(
            f"- 相关性：top1={relevance.get('top1')}，中位数={relevance.get('median')}，"
            f"阈值={relevance.get('threshold')}"
        )

    status = evidence.get("status")
    if status == "no_hit":
        lines.append("- 灵犀检索状态：**无命中**，已按流程改用联网检索补充。")
    elif status == "low_relevance":
        lines.append(
            "- 灵犀检索状态：**有命中但相关性不足**（低于阈值），判定为无有效依据，已改用联网检索补充。"
        )
    elif status == "error":
        lines.append("- 灵犀检索状态：**接口失败**，详见下方错误信息。")
    else:
        lines.append("- 灵犀检索状态：有命中。")
    if note:
        lines.append(f"- 冲突与裁决：{note}")
    for warning in evidence.get("warnings") or []:
        lines.append(f"- ⚠️ {warning}")
    for error in evidence.get("errors") or []:
        detail = error.get("msg") or error.get("error") or ""
        lines.append(f"- ❌ {error.get('action')}：{detail}")
    lines.append("")
    lines.append("> 依据仅覆盖图中标注的要素，不构成诊疗建议；用药与临床决策请以正式说明书及现行指南为准。")
    lines.append("")
    return "\n".join(lines)
