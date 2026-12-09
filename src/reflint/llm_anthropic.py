"""LLM 后端：Anthropic Messages API（Claude）。需要 Python 3.10+ 和可选依赖：uv sync --extra llm

环境变量（REFLINT_LLM 不设或设为 anthropic 时使用）：
  REFLINT_LLM_MODEL     模型，默认 claude-opus-5-5
  REFLINT_LLM_API_KEY   API key。不设时按 Anthropic SDK 的默认方式取凭据和服务地址
                        （ant auth login、ANTHROPIC_API_KEY、ANTHROPIC_BASE_URL 等）
  REFLINT_LLM_BASE_URL  改用兼容 Messages API 的其他服务，需同时设置上面两项

出网限制：HTTP 客户端不跟随重定向，经它发出的每个请求都要通过 net.LLMEgressGuard；
条目超过 llm.MAX_REFERENCE_CHARS 时不发送。用 ant auth login 登录时，SDK 会用自己的
HTTP 客户端向同一服务的 /v1/oauth/token 刷新令牌，这类请求只带凭据，不经过这道检查。
"""

from __future__ import annotations

import os
from typing import Any, Dict, Mapping, Optional

import anthropic
import httpx2

from .llm import LLMConfigError, LLMError
from .llm_tasks import PromptedLLM, parse_json_object
from .net import EgressDenied, LLMEgressGuard

DEFAULT_MODEL = "claude-opus-5-5"
ANTHROPIC_BASE_URL = "https://api.anthropic.com"
# 模型因安全策略拒答时，API 在同一次调用里换用默认的备用模型；只对 Anthropic 官方接口开启
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# 两项任务都是从短文本里摘录字段或三选一判断
EFFORT = "low"
MAX_TOKENS = 16000
TIMEOUT_SECONDS = 60.0


class AnthropicLLM(PromptedLLM):
    """线程安全，可以在 Checker 的线程池里共用一个实例。"""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        *,
        transport: Optional[httpx2.BaseTransport] = None,
        max_retries: int = 2,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        self.model = model
        self._guard: Optional[LLMEgressGuard] = None
        http_options: Dict[str, Any] = {
            "follow_redirects": False,  # 重定向可能跳出允许的域名，统一拒绝
            "event_hooks": {"request": [self._check_request]},
        }
        if transport is not None:
            http_options["transport"] = transport
        sdk_options: Dict[str, Any] = {}
        if api_key:
            sdk_options["api_key"] = api_key  # 显式传入后，SDK 不再读取 ANTHROPIC_* 凭据
        if base_url:
            sdk_options["base_url"] = base_url
        http_client = anthropic.DefaultHttpxClient(**http_options)
        try:
            self._client = anthropic.Anthropic(
                max_retries=max_retries, timeout=timeout, http_client=http_client, **sdk_options
            )
        except anthropic.AnthropicError as e:
            # 例如设置了 ANTHROPIC_PROFILE 或 ANTHROPIC_CONFIG_DIR，但读不到对应的配置
            http_client.close()
            raise LLMConfigError(f"Anthropic 凭据配置有误：{e}") from e
        try:
            self._guard = self._make_guard()
        except Exception:
            self._client.close()
            raise
        self.host = self._guard.host
        self._fallbacks = str(self._client.base_url).rstrip("/") == ANTHROPIC_BASE_URL

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None, **options: Any) -> "AnthropicLLM":
        env = os.environ if env is None else env
        model = env.get("REFLINT_LLM_MODEL") or None
        api_key = env.get("REFLINT_LLM_API_KEY") or None
        base_url = env.get("REFLINT_LLM_BASE_URL") or None
        if base_url and not (api_key and model):
            # 不能把按 ANTHROPIC_* 取到的凭据发给其他服务；其他服务的模型名也不同
            raise LLMConfigError("设置 REFLINT_LLM_BASE_URL 时，必须同时设置 REFLINT_LLM_API_KEY 和 REFLINT_LLM_MODEL")
        if api_key and not base_url:
            base_url = ANTHROPIC_BASE_URL  # REFLINT_LLM_API_KEY 只发给官方接口，不跟随 ANTHROPIC_BASE_URL
        return cls(model or DEFAULT_MODEL, api_key, base_url, **options)

    def close(self) -> None:
        self._client.close()

    def _make_guard(self) -> LLMEgressGuard:
        client = self._client
        if not (client.api_key or client.auth_token or client.credentials):
            raise LLMConfigError(
                "没有找到 Anthropic 凭据：运行 ant auth login，或设置 ANTHROPIC_API_KEY / REFLINT_LLM_API_KEY"
            )
        try:
            return LLMEgressGuard(str(client.base_url))
        except EgressDenied as e:
            raise LLMConfigError(str(e)) from e

    def _check_request(self, request: httpx2.Request) -> None:
        if self._guard is None:
            raise EgressDenied("模型服务地址还没有通过检查")
        self._guard.check(request.method, str(request.url), request.read())

    def _ask(self, system: str, user: str, schema: Dict[str, Any]) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"effort": EFFORT, "format": {"type": "json_schema", "schema": schema}},
        }
        try:
            if self._fallbacks:
                response = self._client.beta.messages.create(**params, betas=[FALLBACK_BETA], fallbacks="default")
            else:
                response = self._client.messages.create(**params)
        except anthropic.APITimeoutError as e:
            raise LLMError("模型服务响应超时") from e
        except anthropic.APIConnectionError as e:
            denied = _find_cause(e, EgressDenied)
            if denied is not None:
                raise denied from e
            raise LLMError("无法连接模型服务") from e
        except anthropic.AuthenticationError as e:
            raise LLMError("模型服务认证失败，请检查凭据") from e
        except anthropic.NotFoundError as e:
            raise LLMError(f"模型服务找不到模型 {self.model}") from e
        except anthropic.RateLimitError as e:
            raise LLMError("模型服务限流，重试后仍失败") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"模型服务返回 HTTP {e.status_code}") from e
        except anthropic.APIError as e:
            raise LLMError("模型服务的响应无法解析") from e
        except anthropic.CredentialsError as e:
            raise LLMError("模型服务凭据无法使用，请重新登录或检查凭据") from e
        except anthropic.AnthropicError as e:
            raise LLMError("模型服务调用失败") from e

        if response.stop_reason == "refusal":
            raise LLMError("模型拒绝处理这条记录")
        if response.stop_reason == "max_tokens":
            raise LLMError("模型输出达到长度上限，结果不完整")
        text = next((block.text for block in response.content if block.type == "text"), "")
        return parse_json_object(text)


def _find_cause(err: Optional[BaseException], kind: type) -> Optional[BaseException]:
    seen = set()
    while err is not None and id(err) not in seen:
        if isinstance(err, kind):
            return err
        seen.add(id(err))
        err = err.__cause__ or err.__context__
    return None
