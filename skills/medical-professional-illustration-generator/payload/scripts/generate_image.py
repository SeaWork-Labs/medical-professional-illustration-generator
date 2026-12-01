"""v4.0.x 兼容入口：保留旧 CLI 形状（--request / --size / --output）。

仅用于平台尚未切换到 v5.3.0 业务指令时的向后兼容；新流程请使用 diagram.py。
本入口不做证据检索——需要依据时用 diagram.py。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from baitong_client import BaitongImageClient, BaitongRequestError  # noqa: E402
from prompt_builder import build_medical_prompt  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="生成医学专业图示（v4.0.x 兼容入口，不做证据检索）")
    parser.add_argument("--request", required=True)
    parser.add_argument("--size", default="1024x1024")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--max-attempts", type=int, default=None)
    parser.add_argument("--no-retry-on-timeout", action="store_true")
    args = parser.parse_args()

    try:
        prompt = build_medical_prompt(args.request, "1:1")
        client = BaitongImageClient.from_platform_auth(
            timeout=args.timeout,
            max_attempts=args.max_attempts,
            retry_on_timeout=False if args.no_retry_on_timeout else None,
        )
        response = client.generate_image(prompt.optimized_prompt, size=args.size)
        if str(response.get("code")) in ("200", "0"):
            response = {
                **response,
                "optimizedPrompt": prompt.optimized_prompt,
                "illustrationType": prompt.illustration_type,
            }
    except (ValueError, BaitongRequestError) as exc:
        response = {"code": None, "msg": str(exc), "data": None}

    if args.output:
        args.output.write_text(json.dumps(response, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(response, ensure_ascii=False, indent=2))
    return 0 if str(response.get("code")) == "200" else 1


if __name__ == "__main__":
    raise SystemExit(main())
