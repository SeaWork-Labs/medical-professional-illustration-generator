from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# 比例 → 尺寸映射
#
# 实测事实（2026-11-02，平台 generateImage 接口）：
#   - 长边硬上限 2048，请求更大尺寸不报错但会被压到 2048。
#   - 输出对齐 64 像素网格：请求 1920x1080 实得 1920x1088。
#   - 返回的 data.model 为 null，无法从响应确认模型名。
#
# 因此 16:9 采用"原生 2048x1152 生成 → 高质量重采样到 1920x1080"，
# 保证交付尺寸为真 16:9 的 1920x1080；其余比例直接取实测可得的最大尺寸。
# ---------------------------------------------------------------------------

RATIOS: dict[str, dict[str, object]] = {
    "16:9": {
        "label": "16:9 横版（会议 PPT / 投影）",
        "request_size": "2048x1152",
        "deliver_width": 1920,
        "deliver_height": 1080,
        "resize": True,
        "orientation": "landscape 16:9",
    },
    "4:3": {
        "label": "4:3（文档 / 旧投影）",
        "request_size": "2048x1536",
        "deliver_width": 2048,
        "deliver_height": 1536,
        "resize": False,
        "orientation": "landscape 4:3",
    },
    "1:1": {
        "label": "1:1 方形（公众号方图 / 封面）",
        "request_size": "2048x2048",
        "deliver_width": 2048,
        "deliver_height": 2048,
        "resize": False,
        "orientation": "square 1:1",
    },
    "3:4": {
        "label": "3:4 竖版（手机阅读 / 竖版插图）",
        "request_size": "1536x2048",
        "deliver_width": 1536,
        "deliver_height": 2048,
        "resize": False,
        "orientation": "portrait 3:4",
    },
}

RATIO_ALIASES = {
    "16:9": "16:9",
    "16：9": "16:9",
    "169": "16:9",
    "1.78": "16:9",
    "横版": "16:9",
    "ppt": "16:9",
    "4:3": "4:3",
    "4：3": "4:3",
    "43": "4:3",
    "1.33": "4:3",
    "1:1": "1:1",
    "1：1": "1:1",
    "11": "1:1",
    "方图": "1:1",
    "方形": "1:1",
    "3:4": "3:4",
    "3：4": "3:4",
    "34": "3:4",
    "0.75": "3:4",
    "竖版": "3:4",
}

TYPE_RULES = (
    (
        "disease_mechanism",
        ("发病机制", "疾病机制", "病理", "病因"),
        "disease pathogenesis diagram with risk factors, pathophysiological cascade, and clinical consequences",
    ),
    (
        "drug_mechanism",
        ("作用机制", "药物", "受体", "靶点", "降糖", "机制"),
        "drug action mechanism with target, organ/cell pathway, directional arrows, and therapeutic effect",
    ),
    (
        "medical_comparison",
        ("区别", "对比", "比较", "vs", "VS"),
        "side-by-side comparison infographic with balanced columns, aligned dimensions, and contrasting visual encoding",
    ),
    (
        "medical_flowchart",
        ("流程", "路径", "诊疗", "筛查", "管理"),
        "clinical process flowchart with ordered steps, decision nodes, and directional arrows",
    ),
    (
        "anatomy_physiology",
        ("结构", "解剖", "生理", "器官"),
        "anatomy and physiology schematic with accurate relative spatial relationships and callout labels",
    ),
    (
        "patient_education",
        ("患者教育", "宣教", "科普", "自我管理", "注射步骤", "注射方法", "如何注射", "用药指导"),
        "patient education infographic with simple visual sequence, inclusive people, and non-alarming presentation",
    ),
)

NO_REFERENCE_CLAUSE = (
    "Do not include any reference list, citation markers, source names, footnotes, "
    "bibliography, or evidence labels inside the image; the evidence is delivered "
    "separately as a document, never rendered into the artwork."
)

DIRECTION_CLAUSE = (
    "Directional semantics are mandatory and are decided by the wording of each label: "
    "any label containing 抑制, 延缓, 减少, 降低, or 阻断 MUST terminate in an inhibitory connector "
    "(blunt-ended line or ⊣) onto its target organ, cell, or process, and MUST NOT use a plain arrowhead; "
    "any label containing 促进, 增加, 升高, or 改善 uses a plain arrowhead. "
    "Every inhibitory label needs its own visible inhibitory connector drawn to its own target; "
    "do not rely on the label text alone and do not omit the connector for 延缓胃排空 or 抑制食欲."
)

# 文字排版硬约束：实测出现过胶囊内多出一排残缺伪文字（原图 1920x1080 可见，
# 缩略图会糊掉），因此把"单行、字数上限、禁止副标题与重复渲染"写成硬规则。
TYPOGRAPHY_CLAUSE = (
    "Typography rules are mandatory: every Chinese label must be rendered as exactly one line, "
    "maximum 10 Chinese characters, with no second line, no subtitle, no explanatory sub-text, "
    "no decorative pseudo-characters, no strikethrough remnants, no watermark and no ghosted or "
    "duplicated text of any kind. Each label appears exactly once. Text must never overlap another "
    "label, an arrow, a connector, or the anatomical artwork; place labels in clear empty areas. "
    "A label must never wrap: if the wording does not fit on one line, shorten it to a shorter "
    "equivalent (for example 抑制DNA/RNA合成) instead of breaking it into two lines."
)

# 实测：模型会自行补充"降低手足综合征"这类不在清单内的标签，且语义可能是错的。
# 标签集必须闭合，图内文字只能是 Required elements 里的词。
CLOSED_LABEL_SET_CLAUSE = (
    "The label set is closed: the only text allowed inside the image is the terms listed in "
    "Required elements, plus the section headers explicitly given in Layout requirements. "
    "Do not add any other label, caption, annotation, arrow-side note, efficacy claim, or "
    "adverse-event claim that is not in that list. If a relationship is not in the list, do not draw it."
)

CONNECTOR_SCOPE_CLAUSE = (
    "Connector scope is closed as well: inside a section, only connect the elements that belong to "
    "that section; across sections, only draw the single main left-to-right progression arrow. "
    "Never draw a long curved connector that jumps from one section to another, and never link two "
    "labels that are not in a direct causal relation stated in Required elements."
)


@dataclass(frozen=True)
class MedicalPrompt:
    illustration_type: str
    optimized_prompt: str
    ratio: str
    request_size: str
    deliver_size: str
    elements: list[str] = field(default_factory=list)


def normalize_ratio(raw: str | None) -> str | None:
    """Map user-facing ratio text to a canonical key, or None when unknown."""
    if not raw:
        return None
    key = str(raw).strip().lower()
    if key in RATIOS:
        return key
    return RATIO_ALIASES.get(key)


def ratio_table() -> list[dict[str, object]]:
    """Return the ratio catalogue with the exact delivered pixel size."""
    table: list[dict[str, object]] = []
    for key, meta in RATIOS.items():
        table.append(
            {
                "ratio": key,
                "label": meta["label"],
                "delivered": f"{meta['deliver_width']}x{meta['deliver_height']}",
                "requested": meta["request_size"],
                "resize": meta["resize"],
            }
        )
    return table


def classify_illustration_type(request: str) -> tuple[str, str]:
    for illustration_type, keywords, guidance in TYPE_RULES:
        if any(keyword.lower() in request.lower() for keyword in keywords):
            return illustration_type, guidance
    return "disease_mechanism", "medical concept diagram with causal relationships, layered structure, and directional arrows"


# 证据来源按图示类型路由：正常每张图只发 1 次检索请求。
# 患教类更依赖适应症/禁忌/用法（说明书），其余类型更依赖机制与推荐表述（指南文本块）。
EVIDENCE_ROUTING: dict[str, str] = {
    "patient_education": "instruction",
    "drug_mechanism": "guide-block",
    "disease_mechanism": "guide-block",
    "medical_comparison": "guide-block",
    "medical_flowchart": "guide-block",
    "anatomy_physiology": "guide-block",
}


def preferred_evidence_action(illustration_type: str) -> str:
    return EVIDENCE_ROUTING.get(illustration_type, "guide-block")


TITLE_NOISE = (
    "生成一张", "生成一幅", "生成", "绘制一张", "绘制", "画一张", "画一幅", "画",
    "请帮我", "帮我", "请", "制作一张", "制作", "做一张", "做一幅", "一张", "一幅",
)


def derive_title(request: str, limit: int = 24) -> str:
    """Turn a long free-form request into a short, grammatical title."""
    text = str(request or "")
    for phrase in sorted(TITLE_NOISE, key=len, reverse=True):
        text = text.replace(phrase, " ")
    head = re.split(r"[，。；、,.;:：\n]", text)[0]
    head = re.sub(r"\s+", " ", head).strip(" 的，。、")
    if not head:
        return "医学图示"
    return head[:limit].rstrip()


def build_medical_prompt(
    request: str,
    ratio: str,
    *,
    elements: list[str] | None = None,
    layout: str | None = None,
) -> MedicalPrompt:
    request = request.strip()
    if not request:
        raise ValueError("医学图示需求不能为空。")
    canonical = normalize_ratio(ratio)
    if not canonical:
        raise ValueError(f"不支持的比例：{ratio}；可选 {', '.join(RATIOS)}。")
    meta = RATIOS[canonical]
    illustration_type, guidance = classify_illustration_type(request)
    cleaned_elements = [item.strip() for item in (elements or []) if item and item.strip()]
    cleaned_layout = (layout or "").strip()

    # 长需求会诱导模型堆叠标签，这里硬性收口，避免"整段构图说明"被当作 label 清单。
    subject = request if len(request) <= 300 else request[:299].rstrip() + "…"

    parts = [
        "Professional medical textbook illustration and medical infographic for a medical conference, training, or pharmaceutical PPT.",
        f"Illustration type: {illustration_type}.",
        f"Subject from user request: {subject}.",
        f"Composition: {guidance}.",
        f"Canvas: {meta['orientation']} layout, full-bleed composition with balanced margins, no letterboxing.",
        "Use a clean light background, restrained clinical blue and teal palette, clear hierarchy, precise directional arrows, publication-ready vector-like rendering, and generous space for legible Chinese labels.",
    ]
    if cleaned_layout:
        parts.append(f"Layout requirements: {cleaned_layout[:400]}")
    if cleaned_elements:
        joined = "; ".join(cleaned_elements)
        parts.append(
            "Required elements that must appear as legible Chinese labels, using exactly these terms: "
            f"{joined}. Keep the directional wording of each term (促进/抑制/升高/降低) unchanged."
        )
    parts.append(
        "Show only concepts explicitly supplied by the user or listed in Required elements; "
        "do not invent dosage, efficacy statistics, incidence numbers, clinical claims, or guideline recommendations."
    )
    parts.append(DIRECTION_CLAUSE)
    parts.append(TYPOGRAPHY_CLAUSE)
    parts.append(CLOSED_LABEL_SET_CLAUSE)
    parts.append(CONNECTOR_SCOPE_CLAUSE)
    parts.append(NO_REFERENCE_CLAUSE)

    prompt = " ".join(parts)
    if len(prompt) > 4000:
        raise ValueError("优化后的 Prompt 超过百通 4000 字符上限，请缩小图示范围或减少要素。")
    return MedicalPrompt(
        illustration_type=illustration_type,
        optimized_prompt=prompt,
        ratio=canonical,
        request_size=str(meta["request_size"]),
        deliver_size=f"{meta['deliver_width']}x{meta['deliver_height']}",
        elements=cleaned_elements,
    )
