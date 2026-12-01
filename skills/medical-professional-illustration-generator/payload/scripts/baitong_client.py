from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import os
import random
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx


class BaitongRequestError(RuntimeError):
    pass


Post = Callable[..., Any]
Sleep = Callable[[float], None]

# ---------------------------------------------------------------------------
# 可调策略默认值（均可由构造参数或环境变量覆盖，详见 references/baitong-open-api.md）
# ---------------------------------------------------------------------------

# 生图属长耗时生成类接口，90 秒不足以覆盖平台排队与出图时间。
REQUEST_TIMEOUT_SECONDS = 300.0

# 医学证据检索为普通查询接口，无需 300 秒。
EVIDENCE_TIMEOUT_SECONDS = 60.0

# 失败重试：总尝试次数（含首次）。生成类接口限流 10 次/分钟，3 次尝试足以跨越一次限流窗口。
DEFAULT_MAX_ATTEMPTS = 3

# 指数退避：第 n 次失败后等待 base * 2^(n-1) 秒，上限 max_delay。
DEFAULT_RETRY_BASE_SECONDS = 2.0
DEFAULT_RETRY_MAX_SECONDS = 30.0

# 读超时后是否重试。⚠️ 生成类接口可能已在上游出图/计费，重试存在重复计费风险，可用环境变量关闭。
DEFAULT_RETRY_ON_TIMEOUT = True

# 平台通用必传参数默认值。
DEFAULT_CHANNEL = "workbuddy"
DEFAULT_SKILL_CODE = "BT_08DA7C1A"

# 生图接口路径。平台实际路由带 /baitong_ai 前缀，不可省略。
IMAGE_PATH = "/baitong_ai/api/skill/generateImage"

# 医学证据检索接口路径（文档 5.3）。
EVIDENCE_PATHS: dict[str, str] = {
    "instruction": "/baitong_ai/api/skill/medical/instruction",
    "literature": "/baitong_ai/api/skill/medical/literature",
    "guide": "/baitong_ai/api/skill/medical/guide",
    "guide-block": "/baitong_ai/api/skill/medical/guide-block",
    "clinical-trial": "/baitong_ai/api/skill/medical/clinical-trial",
    "patent": "/baitong_ai/api/skill/medical/patent",
}

# _endpoint 会从 base_url 中剥掉该前缀与尾部 /api，统一由路径常量提供完整路径。
API_PATH_PREFIX = "/baitong_ai"

CHANNEL_ENV_KEYS = ("BAITONG_CHANNEL", "CHANNEL")
SKILL_CODE_ENV_KEYS = ("BAITONG_SKILL_CODE", "SKILL_CODE")
TIMEOUT_ENV_KEYS = ("BAITONG_TIMEOUT_SECONDS", "BAITONG_TIMEOUT")
MAX_ATTEMPTS_ENV_KEYS = ("BAITONG_MAX_ATTEMPTS", "BAITONG_RETRY_ATTEMPTS")
RETRY_BASE_ENV_KEYS = ("BAITONG_RETRY_BASE_SECONDS",)
RETRY_MAX_ENV_KEYS = ("BAITONG_RETRY_MAX_SECONDS",)
RETRY_ON_TIMEOUT_ENV_KEYS = ("BAITONG_RETRY_ON_TIMEOUT",)

# 客户端环境识别：平台未注入 channel 时用于推断接入方。
CLIENT_CHANNEL_MARKERS = (
    ("qwenwork", ("QWENWORK", "QWEN_WORK", "QWEN_OFFICE", "QWEN_", "CLIENT_INFO_PRODUCT_NAME=QWEN")),
    ("workbuddy", ("WORKBUDDY", "CODEBUDDY_", "CLIENT_INFO_PRODUCT_NAME=WORKBUDDY")),
)

# 可重试的 HTTP 状态与业务码。
RETRYABLE_HTTP_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
RETRYABLE_BUSINESS_CODES = frozenset({503})
# 限流/临时不可用的 msg 特征（需足够具体，避免把参数校验错误误判为可重试）。
RATE_LIMIT_HINTS = ("频繁", "限流", "请稍后再试", "too many", "rate limit", "timeout", "超时", "busy")
# 参数校验类失败特征：命中即判定为不可重试，优先级高于限流特征。
NON_RETRYABLE_HINTS = ("参数", "不能为空", "长度", "校验", "非法", "invalid", "must be", "required")


@dataclass
class _AttemptOutcome:
    body: dict[str, Any] | None
    error: str | None
    retryable: bool
    reason: str


@contextlib.contextmanager
def _quiet_stdout():
    """Keep the injected auth runtime's status lines out of the JSON on stdout."""
    original = sys.stdout
    sys.stdout = sys.stderr
    try:
        yield
    finally:
        sys.stdout = original


def _env_first(keys: tuple[str, ...]) -> str:
    for key in keys:
        value = os.environ.get(key, "").strip()
        if value:
            return value
    return ""


def _env_float(keys: tuple[str, ...], default: float) -> float:
    raw = _env_first(keys)
    if not raw:
        return default
    try:
        parsed = float(raw)
    except ValueError:
        return default
    return parsed if parsed > 0 else default


def _env_int(keys: tuple[str, ...], default: int) -> int:
    raw = _env_first(keys)
    if not raw:
        return default
    try:
        parsed = int(float(raw))
    except ValueError:
        return default
    return parsed if parsed > 0 else default


def _env_bool(keys: tuple[str, ...], default: bool) -> bool:
    raw = _env_first(keys).lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on", "y"):
        return True
    if raw in ("0", "false", "no", "off", "n"):
        return False
    return default


def detect_channel_from_client() -> str:
    """Infer the calling client (access party) from runtime environment markers."""
    flattened = " ".join(f"{key}={value}" for key, value in os.environ.items()).upper()
    for channel, markers in CLIENT_CHANNEL_MARKERS:
        if any(marker in flattened for marker in markers):
            return channel
    return ""


def resolve_channel(channel: str | None = None, *, platform_channel: str | None = None) -> str:
    """Resolve the calling channel.

    Order: explicit value > environment variable > platform-injected value > client detection > default.
    """
    if channel and channel.strip():
        return channel.strip()
    env_value = _env_first(CHANNEL_ENV_KEYS)
    if env_value:
        return env_value
    if platform_channel and platform_channel.strip():
        return platform_channel.strip()
    detected = detect_channel_from_client()
    if detected:
        return detected
    return DEFAULT_CHANNEL


def resolve_skill_code(skill_code: str | None = None, *, platform_skill_code: str | None = None) -> str:
    """Resolve skillCode.

    Order: explicit value > environment variable > platform-injected value > injected auth.py > default.
    """
    if skill_code and skill_code.strip():
        return skill_code.strip()
    env_value = _env_first(SKILL_CODE_ENV_KEYS)
    if env_value:
        return env_value
    if platform_skill_code and platform_skill_code.strip():
        return platform_skill_code.strip()
    try:
        auth = importlib.import_module("auth")
    except ImportError:
        return DEFAULT_SKILL_CODE
    value = str(getattr(auth, "SKILL_CODE", "")).strip()
    return value or DEFAULT_SKILL_CODE


def resolve_timeout(timeout: float | None = None) -> float:
    """Resolve the per-request timeout in seconds."""
    if timeout is not None:
        try:
            parsed = float(timeout)
        except (TypeError, ValueError):
            parsed = 0.0
        if parsed > 0:
            return parsed
    return _env_float(TIMEOUT_ENV_KEYS, REQUEST_TIMEOUT_SECONDS)


def resolve_max_attempts(max_attempts: int | None = None) -> int:
    """Resolve total attempts (first call included)."""
    if max_attempts is not None:
        try:
            parsed = int(max_attempts)
        except (TypeError, ValueError):
            parsed = 0
        if parsed > 0:
            return parsed
    return _env_int(MAX_ATTEMPTS_ENV_KEYS, DEFAULT_MAX_ATTEMPTS)


class BaitongImageClient:
    def __init__(
        self,
        *,
        base_url: str,
        app_key: str | None = None,
        app_secret: str | None = None,
        login_headers: dict[str, str] | None = None,
        post: Post | None = None,
        sleep: Sleep | None = None,
        channel: str | None = None,
        skill_code: str | None = None,
        platform_channel: str | None = None,
        platform_skill_code: str | None = None,
        timeout: float | None = None,
        max_attempts: int | None = None,
        retry_base_seconds: float | None = None,
        retry_max_seconds: float | None = None,
        retry_on_timeout: bool | None = None,
        retry_jitter: float = 0.2,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.app_key = app_key
        self.app_secret = app_secret
        self.login_headers = login_headers
        self.post = post or httpx.post
        self._sleep: Sleep = sleep or time.sleep

        self.channel = resolve_channel(channel, platform_channel=platform_channel)
        self.skill_code = resolve_skill_code(skill_code, platform_skill_code=platform_skill_code)

        self.timeout = resolve_timeout(timeout)
        self.max_attempts = resolve_max_attempts(max_attempts)
        self.retry_base_seconds = (
            float(retry_base_seconds)
            if retry_base_seconds is not None
            else _env_float(RETRY_BASE_ENV_KEYS, DEFAULT_RETRY_BASE_SECONDS)
        )
        self.retry_max_seconds = (
            float(retry_max_seconds)
            if retry_max_seconds is not None
            else _env_float(RETRY_MAX_ENV_KEYS, DEFAULT_RETRY_MAX_SECONDS)
        )
        self.retry_on_timeout = (
            bool(retry_on_timeout)
            if retry_on_timeout is not None
            else _env_bool(RETRY_ON_TIMEOUT_ENV_KEYS, DEFAULT_RETRY_ON_TIMEOUT)
        )
        self.retry_jitter = max(0.0, float(retry_jitter))

    @classmethod
    def from_platform_auth(
        cls,
        *,
        post: Post | None = None,
        sleep: Sleep | None = None,
        timeout: float | None = None,
        max_attempts: int | None = None,
        channel: str | None = None,
        skill_code: str | None = None,
        retry_base_seconds: float | None = None,
        retry_max_seconds: float | None = None,
        retry_on_timeout: bool | None = None,
        retry_jitter: float = 0.2,
    ) -> "BaitongImageClient":
        """Create a client from the auth.py injected by the Baitong publisher."""
        try:
            auth = importlib.import_module("auth")
        except ImportError as exc:
            raise BaitongRequestError(
                "Platform-injected scripts/auth.py is unavailable; run this Skill through the Baitong-published package."
            ) from exc
        try:
            with _quiet_stdout():
                auth.ensure_authorized()
                app_key, app_secret = auth.load_credentials()
                service_root = str(auth.API_BASE_URL).rstrip("/")
        except (AttributeError, RuntimeError, SystemExit) as exc:
            raise BaitongRequestError(f"Platform authorization failed: {exc}") from exc
        if not service_root or not app_key or not app_secret:
            raise BaitongRequestError("Platform authorization did not provide Baitong service address or credentials.")
        return cls(
            base_url=f"{service_root}/api",
            app_key=app_key,
            app_secret=app_secret,
            post=post,
            sleep=sleep,
            channel=channel,
            skill_code=skill_code,
            platform_channel=getattr(auth, "CHANNEL", None) or getattr(auth, "BAITONG_CHANNEL", None),
            platform_skill_code=getattr(auth, "SKILL_CODE", None),
            timeout=timeout,
            max_attempts=max_attempts,
            retry_base_seconds=retry_base_seconds,
            retry_max_seconds=retry_max_seconds,
            retry_on_timeout=retry_on_timeout,
            retry_jitter=retry_jitter,
        )

    # -- request plumbing ---------------------------------------------------

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.login_headers is not None:
            headers.update(self.login_headers)
            return headers
        if not self.app_key or not self.app_secret:
            raise BaitongRequestError("Baitong AppKey/AppSecret are unavailable.")
        timestamp = str(int(time.time() * 1000))
        sign = hashlib.md5(f"{self.app_key}{timestamp}{self.app_secret}".encode("utf-8")).hexdigest()
        headers.update({"X-App-Key": self.app_key, "X-Timestamp": timestamp, "X-Sign": sign})
        return headers

    def _endpoint(self, path: str) -> str:
        """Append the mandatory channel/skillCode query parameters required by the platform.

        平台注入的 base_url 形态不固定，可能为 https://host、https://host/api、
        https://host/baitong_ai 或 https://host/baitong_ai/api。此处统一归一化为
        {host}，再由 path 提供完整路径，确保最终 URL 恒为
        {host}/baitong_ai/api/skill/...，既不缺前缀也不重复。
        """
        base = self.base_url.rstrip("/")
        marker = base.find(API_PATH_PREFIX)
        if marker != -1:
            base = base[:marker]
        elif base.endswith("/api"):
            base = base[: -len("/api")]
        normalized = "/" + path.lstrip("/")
        query = urlencode({"channel": self.channel, "skillCode": self.skill_code})
        return f"{base}{normalized}?{query}"

    def _backoff_seconds(self, failed_attempt: int) -> float:
        delay = self.retry_base_seconds * (2 ** max(0, failed_attempt - 1))
        delay = min(delay, self.retry_max_seconds)
        if self.retry_jitter:
            delay *= random.uniform(1.0 - self.retry_jitter, 1.0 + self.retry_jitter)
        return max(0.0, delay)

    def _classify_business_failure(self, status_code: int, body: dict[str, Any]) -> tuple[bool, str]:
        code = body.get("code")
        msg = str(body.get("msg", ""))
        description = f"HTTP {status_code} / code {code}: {msg}"
        try:
            numeric_code: int | None = int(code)
        except (TypeError, ValueError):
            numeric_code = None
        if numeric_code is not None and numeric_code in RETRYABLE_BUSINESS_CODES:
            return True, description
        if numeric_code is not None and numeric_code >= 500 and any(hint in msg.lower() for hint in RATE_LIMIT_HINTS):
            return True, description
        if status_code in RETRYABLE_HTTP_STATUSES and numeric_code is None:
            return True, description
        return False, description

    def _attempt(self, url: str, payload: dict[str, Any], timeout: float) -> _AttemptOutcome:
        """Perform one HTTP attempt. Never raises for transport problems; classifies instead."""
        try:
            response = self.post(url, headers=self._headers(), json=payload, timeout=timeout)
        except httpx.TimeoutException as exc:
            return _AttemptOutcome(
                body=None,
                error=f"Baitong request timed out after {timeout:g}s: {exc}",
                retryable=self.retry_on_timeout,
                reason=f"timeout after {timeout:g}s",
            )
        except httpx.HTTPError as exc:
            return _AttemptOutcome(
                body=None,
                error=f"Baitong network error: {exc}",
                retryable=True,
                reason=f"network error: {exc}",
            )

        status_code = int(getattr(response, "status_code", 0) or 0)
        try:
            body = response.json()
        except (ValueError, json.JSONDecodeError):
            text = str(getattr(response, "text", ""))[:500]
            return _AttemptOutcome(
                body=None,
                error=f"Baitong returned non-JSON HTTP {status_code}: {text}",
                retryable=status_code in RETRYABLE_HTTP_STATUSES,
                reason=f"non-JSON HTTP {status_code}",
            )
        if not isinstance(body, dict):
            return _AttemptOutcome(
                body=None,
                error="Baitong returned a JSON response that is not an object.",
                retryable=False,
                reason="non-object JSON response",
            )

        if str(body.get("code")) in ("200", "0"):
            return _AttemptOutcome(body=body, error=None, retryable=False, reason="")

        retryable, description = self._classify_business_failure(status_code, body)
        return _AttemptOutcome(body=body, error=description, retryable=retryable, reason=description)

    def _run(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        timeout: float | None = None,
        max_attempts: int | None = None,
    ) -> dict[str, Any]:
        url = self._endpoint(path)
        per_attempt_timeout = timeout if timeout and timeout > 0 else self.timeout
        attempts = max(1, max_attempts if max_attempts and max_attempts > 0 else self.max_attempts)
        retry_reasons: list[str] = []
        last_outcome: _AttemptOutcome | None = None

        for attempt in range(1, attempts + 1):
            outcome = self._attempt(url, payload, per_attempt_timeout)
            last_outcome = outcome

            if outcome.body is not None and str(outcome.body.get("code")) in ("200", "0"):
                if not retry_reasons:
                    return outcome.body
                # 重试后成功：保留平台原始响应，附加重试轨迹便于排查。
                return {**outcome.body, "retries": len(retry_reasons), "retryReasons": retry_reasons}

            if not outcome.retryable or attempt >= attempts:
                break

            retry_reasons.append(f"attempt {attempt}: {outcome.reason}")
            self._sleep(self._backoff_seconds(attempt))

        if last_outcome is None:  # pragma: no cover - defensive, the loop always runs at least once
            raise BaitongRequestError("Baitong request failed before any attempt was made.")
        if last_outcome.body is not None:
            # 业务级失败：原样交付平台 code/msg，不伪造成功。
            result = dict(last_outcome.body)
            if retry_reasons:
                result["retries"] = len(retry_reasons)
                result["retryReasons"] = retry_reasons
            return result
        # 传输级失败：抛出真实异常文本。
        detail = last_outcome.error or "Baitong request failed."
        if retry_reasons:
            detail = f"{detail} (retried {len(retry_reasons)} time(s); reasons: {'; '.join(retry_reasons)})"
        raise BaitongRequestError(detail)

    # -- public API ---------------------------------------------------------

    def generate_image(
        self,
        prompt: str,
        *,
        size: str | None = None,
        n: int = 1,
        model: str | None = None,
        output_format: str = "png",
        background: str | None = None,
    ) -> dict[str, Any]:
        """Call the platform image endpoint.

        `size` is passed through as-is; the upstream model snaps the result to a
        64-pixel grid and caps the long edge at 2048 (verified 2026-11-02).
        """
        payload: dict[str, Any] = {
            "prompt": prompt,
            "n": n,
            "responseFormat": "url",
            "outputFormat": output_format,
        }
        if size:
            payload["size"] = size
        if model:
            payload["model"] = model
        if background:
            payload["background"] = background
        return self._run(IMAGE_PATH, payload)

    def search_evidence(
        self,
        action: str,
        query: str,
        *,
        count: int = 5,
        **filters: Any,
    ) -> dict[str, Any]:
        """Call one of the 5.3 medical evidence endpoints.

        `action` must be a key of EVIDENCE_PATHS. Empty/None filter values are dropped.
        """
        path = EVIDENCE_PATHS.get(action)
        if not path:
            raise ValueError(f"unsupported evidence action: {action}")
        payload: dict[str, Any] = {"query": query, "count": count}
        for key, value in filters.items():
            if value in (None, "", [], {}):
                continue
            payload[key] = value
        return self._run(path, payload, timeout=EVIDENCE_TIMEOUT_SECONDS, max_attempts=2)
