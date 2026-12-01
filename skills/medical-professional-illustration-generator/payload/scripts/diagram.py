from __future__ import annotations

import argparse
import base64
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:  # 依赖预检：缺包时给出可执行指令，而不是抛出 traceback
    from baitong_client import BaitongImageClient, BaitongRequestError  # noqa: E402
    from evidence import collect_evidence  # noqa: E402
    from prompt_builder import (  # noqa: E402
        RATIOS,
        build_medical_prompt,
        classify_illustration_type,
        derive_title,
        normalize_ratio,
        preferred_evidence_action,
        ratio_table,
    )
    from report import build_report  # noqa: E402
except ModuleNotFoundError as exc:  # pragma: no cover - 环境相关
    _missing = exc.name or "unknown"
    print(
        json.dumps(
            {
                "status": "missing_dependency",
                "missing": _missing,
                "message": f"缺少 Python 依赖 {_missing}。请先执行：python -m pip install -r requirements.txt",
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    raise SystemExit(1)

DEFAULT_OUT_DIR = Path.cwd() / "medical-diagram-output"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NEED_RATIO = 2
EXIT_NEED_EVIDENCE = 3
EXIT_NO_HIT = 4
EXIT_EVIDENCE_FAILED = 5
EXIT_NO_EVIDENCE_AT_ALL = 6
EXIT_EVIDENCE_FORBIDDEN = 7
EXIT_LOW_RELEVANCE = 8
EXIT_NEED_SELECTION = 9


def _dump(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _slug(text: str, limit: int = 24) -> str:
    cleaned = re.sub(r"[\\/:*?\"<>|\s]+", "", str(text or ""))
    cleaned = re.sub(r"[，。；、,.;!！?？()（）\[\]【】]+", "", cleaned)
    return (cleaned or "medical-diagram")[:limit]


def _need_ratio_payload() -> dict[str, Any]:
    return {
        "status": "need_ratio",
        "message": "尚未确定出图比例。请先向用户确认比例，再继续检索与生成；禁止默认填值。",
        "options": ratio_table(),
        "next": "python scripts/diagram.py evidence --request \"<需求>\" --ratio <比例>",
    }


# ---------------------------------------------------------------------------
# ratios
# ---------------------------------------------------------------------------


def cmd_ratios(_: argparse.Namespace) -> int:
    _dump({"status": "ok", "options": ratio_table()})
    return EXIT_OK


# ---------------------------------------------------------------------------
# evidence
# ---------------------------------------------------------------------------


def cmd_evidence(args: argparse.Namespace) -> int:
    if not normalize_ratio(args.ratio):
        _dump(_need_ratio_payload())
        return EXIT_NEED_RATIO

    client = BaitongImageClient.from_platform_auth(timeout=None, max_attempts=2)
    illustration_type, _ = classify_illustration_type(args.request)
    primary = preferred_evidence_action(illustration_type)
    fallback = "instruction" if primary == "guide-block" else "guide-block"
    result = collect_evidence(
        client,
        args.request,
        count_guide=args.count_guide,
        count_instruction=args.count_instruction,
        actions=(primary,),
        fallback_action=fallback,
        query_override=args.query,
    )

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    target = Path(args.json_out).expanduser().resolve() if args.json_out else out_dir / "evidence.json"
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    payload = {
        "status": result["status"],
        "query": result["query"],
        "illustration_type": illustration_type,
        "primary_action": primary,
        "actions": result["actions"],
        "fallback_used": result["fallback_used"],
        "request_count": len(result["actions"]),
        "counts": result["counts"],
        "relevance": result["relevance"],
        "total": result["total"],
        "warnings": result["warnings"],
        "errors": result["errors"],
        "evidence_file": str(target),
        "items": result["items"],
    }
    if result["status"] == "low_relevance":
        payload["message"] = (
            f"检索有命中但相关性不足（top1={result['relevance']['top1']} < 阈值 "
            f"{result['relevance']['threshold']}），视为无有效依据。请联网补证并整理 web_evidence.json，"
            "或调整 --query 重新检索；不得把低相关条目写入依据表。"
        )
    if result["status"] == "forbidden":
        payload["message"] = (
            "当前技能编码未开通医学证据接口权限（平台返回「该技能不允许调用此接口」）。"
            "请改用「百通医学证据检索」技能检索并整理成 evidence JSON，或请平台为本技能开通 5.3 权限；"
            "不得跳过依据直接出图。"
        )
    _dump(payload)

    if result["status"] == "no_hit":
        return EXIT_NO_HIT
    if result["status"] == "low_relevance":
        return EXIT_LOW_RELEVANCE
    if result["status"] == "forbidden":
        return EXIT_EVIDENCE_FORBIDDEN
    if result["status"] == "error":
        return EXIT_EVIDENCE_FAILED
    return EXIT_OK


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------


def cmd_doctor(args: argparse.Namespace) -> int:
    """Verify that the current skill code may call the 5.3 evidence endpoints."""
    client = BaitongImageClient.from_platform_auth(timeout=30.0, max_attempts=1)
    checks: list[dict[str, Any]] = []
    for action in ("guide-block", "instruction"):
        try:
            body = client.search_evidence(action, args.query, count=1)
        except Exception as exc:  # noqa: BLE001
            checks.append({"action": action, "status": "error", "detail": f"{type(exc).__name__}: {exc}"})
            continue
        code = str(body.get("code"))
        msg = str(body.get("msg") or "")[:200]
        if code in ("200", "0"):
            total = 0
            data = body.get("data")
            if isinstance(data, dict):
                if isinstance(data.get("guides"), list):
                    total = len(data["guides"])
                else:
                    total = sum(len(rows) for rows in data.values() if isinstance(rows, list))
            checks.append({"action": action, "status": "ok", "code": code, "hits": total})
        elif "不允许调用" in msg or "无权限" in msg:
            checks.append({"action": action, "status": "forbidden", "code": code, "detail": msg})
        else:
            checks.append({"action": action, "status": "error", "code": code, "detail": msg})

    ok = all(check["status"] == "ok" for check in checks)
    _dump(
        {
            "status": "ok" if ok else "degraded",
            "query": args.query,
            "evidence": checks,
            "next": "权限已开通，可直接运行 evidence 子命令。" if ok else "仍有接口被拒，请确认平台已为本技能编码开通 5.3 权限。",
        }
    )
    return EXIT_OK if ok else EXIT_EVIDENCE_FORBIDDEN


def cmd_inspect(args: argparse.Namespace) -> int:
    """Produce upscaled crops so text quality is judged on the real pixels, not a preview."""
    from PIL import Image

    image = Path(args.image).expanduser().resolve()
    if not image.exists():
        _dump({"status": "error", "message": f"图片不存在：{image}"})
        return EXIT_ERROR

    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else image.parent / "inspect"
    out_dir.mkdir(parents=True, exist_ok=True)

    with Image.open(image) as im:
        width, height = im.size
        regions = {
            "01_topleft": (0, 0, width // 2, height // 2),
            "02_topright": (width // 2, 0, width, height // 2),
            "03_bottomleft": (0, height // 2, width // 2, height),
            "04_bottomright": (width // 2, height // 2, width, height),
            "05_center": (width // 4, height // 4, width * 3 // 4, height * 3 // 4),
        }
        saved = []
        for name, box in regions.items():
            crop = im.crop(box)
            crop = crop.resize((crop.width * 2, crop.height * 2), Image.LANCZOS)
            path = out_dir / f"{image.stem}_{name}.png"
            crop.save(path, format="PNG")
            saved.append(str(path))

    _dump(
        {
            "status": "ok",
            "image": str(image),
            "width": width,
            "height": height,
            "crops": saved,
            "message": "必须逐张查看这 5 张裁切图核对文字；不要用链接预览或缩略图判断文字质量。",
        }
    )
    return EXIT_OK


# ---------------------------------------------------------------------------
# generate
# ---------------------------------------------------------------------------


def _load_evidence(path: str) -> dict[str, Any]:
    data = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("证据文件必须是 JSON 对象（由 evidence 子命令生成）。")
    data.setdefault("items", [])
    data.setdefault("status", "ok" if data["items"] else "no_hit")
    data.setdefault("counts", {})
    data.setdefault("errors", [])
    data.setdefault("warnings", [])
    data.setdefault("query", "")
    return data


def _merge_web(evidence: dict[str, Any], web_path: str | None) -> list[dict[str, Any]]:
    items = list(evidence.get("items") or [])
    if not web_path:
        return items
    raw = json.loads(Path(web_path).expanduser().read_text(encoding="utf-8"))
    rows = raw.get("items") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        raise ValueError("联网证据文件必须是数组，或含 items 数组的对象。")
    start = len(items)
    for offset, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        items.append(
            {
                "id": start + offset,
                "kind": "web",
                "source": str(row.get("source") or "联网检索"),
                "title": str(row.get("title") or "未命名来源"),
                "subtitle": "",
                "publisher": str(row.get("publisher") or row.get("site") or ""),
                "year": str(row.get("year") or ""),
                "snippet": str(row.get("snippet") or row.get("summary") or ""),
                "url": str(row.get("url") or ""),
            }
        )
    return items


def _select(items: list[dict[str, Any]], raw: str | None) -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    if not raw:
        warnings.append("未指定 --selected，报告将列出全部命中条目；建议只保留支撑图内要素的条目。")
        return items, warnings
    wanted: list[int] = []
    for token in re.split(r"[,，\s]+", raw.strip()):
        if not token:
            continue
        try:
            wanted.append(int(token))
        except ValueError:
            warnings.append(f"忽略无法解析的依据编号：{token}")
    selected = [item for item in items if item.get("id") in wanted]
    missing = sorted(set(wanted) - {item.get("id") for item in selected})
    if missing:
        warnings.append(f"以下依据编号不存在：{', '.join(str(m) for m in missing)}")
    return selected, warnings


def _download_image(url: str, target: Path) -> int:
    import httpx

    with httpx.stream("GET", url, timeout=120.0, follow_redirects=True) as response:
        response.raise_for_status()
        with target.open("wb") as handle:
            for chunk in response.iter_bytes():
                handle.write(chunk)
    return target.stat().st_size


def _save_b64(b64_json: str, target: Path) -> int:
    target.write_bytes(base64.b64decode(b64_json))
    return target.stat().st_size


def _resize_to(path: Path, width: int, height: int) -> tuple[int, int]:
    from PIL import Image

    with Image.open(path) as img:
        source = img.convert("RGB") if img.mode not in ("RGB", "L") else img
        if source.size == (width, height):
            return source.size
        resampling = getattr(Image, "Resampling", Image).LANCZOS
        resized = source.resize((width, height), resampling)
        resized.save(path, format="PNG", optimize=True)
        return resized.size


def _image_size(path: Path) -> tuple[int, int]:
    from PIL import Image

    with Image.open(path) as img:
        return img.size


def cmd_generate(args: argparse.Namespace) -> int:
    canonical = normalize_ratio(args.ratio)
    if not canonical:
        _dump({**_need_ratio_payload(), "invalid_ratio": args.ratio})
        return EXIT_NEED_RATIO

    if not args.evidence:
        _dump(
            {
                "status": "need_evidence",
                "message": "必须先完成证据检索。请先运行 evidence 子命令，并把生成的 JSON 通过 --evidence 传入。",
            }
        )
        return EXIT_NEED_EVIDENCE

    evidence = _load_evidence(args.evidence)
    items = _merge_web(evidence, args.web_evidence)
    if not items:
        _dump(
            {
                "status": "no_evidence",
                "message": "灵犀检索无命中，且未提供联网替补（--web-evidence）。请先联网检索并补入依据，禁止无依据出图。",
                "evidence_status": evidence.get("status"),
            }
        )
        return EXIT_NO_EVIDENCE_AT_ALL

    evidence = {**evidence, "items": items}

    # --selected 强制：不指定就拒绝出图，避免把噪声条目写进依据表。
    if args.selected is None:
        candidates = [
            {
                "id": item.get("id"),
                "kind": item.get("kind"),
                "title": str(item.get("title") or "")[:40],
                "rerank_score": item.get("rerank_score"),
            }
            for item in items
        ]
        _dump(
            {
                "status": "need_selection",
                "message": "必须显式指定 --selected。只放支撑图内要素的编号；若全部条目均无支撑力，用 --selected none。",
                "evidence_status": evidence.get("status"),
                "relevance": evidence.get("relevance"),
                "candidates": candidates,
            }
        )
        return EXIT_NEED_SELECTION

    if str(args.selected).strip().lower() in ("none", "无", "空", "0"):
        selected, warnings = [], ["已显式声明不采纳任何检索条目（--selected none）。"]
    else:
        selected, warnings = _select(items, args.selected)

    elements = [part.strip() for part in re.split(r"[;；,，]+", args.elements or "") if part.strip()]
    if not elements:
        warnings.append("未提供 --elements，图内要素仅由需求原文决定，建议补充锚点术语。")

    title = (args.title or "").strip() or derive_title(args.request)
    prompt = build_medical_prompt(args.request, canonical, elements=elements, layout=args.layout)
    client = BaitongImageClient.from_platform_auth(
        timeout=args.timeout,
        max_attempts=args.max_attempts,
        retry_on_timeout=False if args.no_retry_on_timeout else None,
    )
    response = client.generate_image(
        prompt.optimized_prompt,
        size=prompt.request_size,
        model=args.model,
        output_format="png",
    )
    if str(response.get("code")) not in ("200", "0"):
        _dump(
            {
                "status": "api_error",
                "code": response.get("code"),
                "msg": response.get("msg"),
                "data": response.get("data"),
                "retries": response.get("retries"),
                "retryReasons": response.get("retryReasons"),
                "optimizedPrompt": prompt.optimized_prompt,
            }
        )
        return EXIT_ERROR

    images = ((response.get("data") or {}).get("images") or [])
    if not images:
        _dump({"status": "api_error", "msg": "平台返回成功但 images 为空。", "data": response.get("data")})
        return EXIT_ERROR
    first = images[0]

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    width, height = int(RATIOS[canonical]["deliver_width"]), int(RATIOS[canonical]["deliver_height"])
    base = _slug(title, 24)
    filename = f"{base}_{canonical.replace(':', 'x')}_{width}x{height}.png"
    image_path = out_dir / filename

    if first.get("url"):
        _download_image(str(first["url"]), image_path)
    elif first.get("b64Json"):
        _save_b64(str(first["b64Json"]), image_path)
    else:
        _dump({"status": "api_error", "msg": "平台未返回 url 或 b64Json。"})
        return EXIT_ERROR

    # 图已计费落盘，后续任何探测失败都不允许中断报告产出。
    try:
        raw_size: tuple[int, int] | None = _image_size(image_path)
    except Exception as exc:  # noqa: BLE001
        raw_size = None
        warnings.append(f"无法读取图片尺寸（{type(exc).__name__}: {exc}），按目标尺寸记录，原文件未受影响。")

    if canonical == "16:9" and raw_size and raw_size != (width, height):
        try:
            final_size = _resize_to(image_path, width, height)
        except Exception as exc:  # noqa: BLE001
            final_size = raw_size
            warnings.append(f"16:9 重采样失败（{type(exc).__name__}: {exc}），交付原生尺寸 {raw_size[0]}x{raw_size[1]}。")
    elif raw_size:
        final_size = raw_size
    else:
        final_size = (width, height)

    report_text = build_report(
        title=title,
        image_rel_path=filename,
        ratio=canonical,
        deliver_size=f"{final_size[0]}x{final_size[1]}",
        file_bytes=image_path.stat().st_size,
        request=args.request,
        evidence=evidence,
        selected=selected,
        elements=elements,
        note=args.note or "",
    )
    report_path = out_dir / f"{base}_{canonical.replace(':', 'x')}_依据.md"
    report_path.write_text(report_text, encoding="utf-8")

    if final_size != (width, height):
        warnings.append(f"交付尺寸 {final_size[0]}x{final_size[1]} 与预期 {width}x{height} 不一致。")

    _dump(
        {
            "status": "ok",
            "image": {
                "path": str(image_path),
                "filename": filename,
                "width": final_size[0],
                "height": final_size[1],
                "bytes": image_path.stat().st_size,
                "format": "PNG",
                "requested_size": prompt.request_size,
                "model_field": (response.get("data") or {}).get("model"),
            },
            "report": {"path": str(report_path), "bytes": report_path.stat().st_size},
            "evidence": {
                "status": evidence.get("status"),
                "total": len(items),
                "selected": [item.get("id") for item in selected],
            },
            "illustration_type": prompt.illustration_type,
            "prompt_chars": len(prompt.optimized_prompt),
            "warnings": warnings,
            "retries": response.get("retries"),
        }
    )
    return EXIT_OK


# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="医学专业图示生成：比例门禁 → 证据检索 → 出图 → 依据交付")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ratios = sub.add_parser("ratios", help="列出可选比例及其交付像素")
    p_ratios.set_defaults(func=cmd_ratios)

    p_evidence = sub.add_parser("evidence", help="检索灵犀量子医学证据")
    p_evidence.add_argument("--request", required=True)
    p_evidence.add_argument("--ratio", required=True, help="比例，如 16:9 / 4:3 / 1:1 / 3:4")
    p_evidence.add_argument("--query", default=None, help="覆盖自动生成的检索式（建议只给药名/疾病名+机制）")
    p_evidence.add_argument("--count-guide", type=int, default=5, help="指南文本块条数，默认 5")
    p_evidence.add_argument("--count-instruction", type=int, default=5, help="每来源说明书条数，默认 5")
    p_evidence.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    p_evidence.add_argument("--json-out", default=None)
    p_evidence.set_defaults(func=cmd_evidence)

    p_doctor = sub.add_parser("doctor", help="自检：当前技能编码是否有权调用 5.3 医学证据接口")
    p_doctor.add_argument("--query", default="阿司匹林", help="用于探测的检索词")
    p_doctor.set_defaults(func=cmd_doctor)

    p_inspect = sub.add_parser("inspect", help="输出 5 张放大裁切图，用于核对图内文字")
    p_inspect.add_argument("--image", required=True, help="待检查的 PNG 路径")
    p_inspect.add_argument("--out-dir", default=None, help="裁切图输出目录，默认与原图同级 inspect/")
    p_inspect.set_defaults(func=cmd_inspect)

    p_generate = sub.add_parser("generate", help="注入证据要素并出图，同时输出 Markdown 依据表")
    p_generate.add_argument("--request", required=True)
    p_generate.add_argument("--ratio", default=None, help="比例，如 16:9 / 4:3 / 1:1 / 3:4；缺失时报 need_ratio")
    p_generate.add_argument("--evidence", default=None, help="evidence 子命令输出的 JSON；缺失时拒绝出图")
    p_generate.add_argument("--web-evidence", default=None, help="灵犀无命中时由宿主联网检索整理的 JSON")
    p_generate.add_argument("--selected", default=None, help="必填：支撑图内要素的编号，如 1,3,5；全部无支撑力时写 none")
    p_generate.add_argument("--elements", default=None, help="图内必须出现的中文锚点术语，分号分隔，每条≤12字")
    p_generate.add_argument("--layout", default=None, help="构图说明（分区、左右顺序等）；不要再塞进 --request")
    p_generate.add_argument("--title", default=None, help="交付标题；缺省时从需求中抽取药名/疾病名")
    p_generate.add_argument("--note", default=None, help="冲突说明或用户裁决，写入报告")
    p_generate.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    p_generate.add_argument("--model", default=None, help="可选，覆盖平台默认模型")
    p_generate.add_argument("--timeout", type=float, default=None)
    p_generate.add_argument("--max-attempts", type=int, default=None)
    p_generate.add_argument("--no-retry-on-timeout", action="store_true")
    p_generate.set_defaults(func=cmd_generate)

    args = parser.parse_args()
    try:
        return int(args.func(args))
    except (ValueError, BaitongRequestError, OSError, json.JSONDecodeError) as exc:
        _dump({"status": "error", "message": f"{type(exc).__name__}: {exc}"})
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
