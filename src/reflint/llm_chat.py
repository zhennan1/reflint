"""LLM 后端：OpenAI 兼容的 Chat Completions 接口（POST {base_url}/chat/completions）。只用 httpx，不需要额外依赖。

DeepSeek、通义千问、Kimi、智谱 BigModel、OpenAI 等服务，以及 Ollama、vLLM 等本机服务都提供这个接口。

环境变量（REFLINT_LLM=openai 时使用）：
  REFLINT_LLM_BASE_URL  必填，写到 /chat/completions 的上一级，例如 https://api.deepseek.com/v1
  REFLINT_LLM_MODEL     必填
  REFLINT_LLM_API_KEY   远程服务必填；本机服务（localhost、127.0.0.1）可以不设

只读这三个变量，不读 OPENAI_API_KEY 等其他工具的配置，避免把别处的 key 发给这里配置的服务。

出网限制与 Anthropic 后端相同：只访问配置的地址，不跟随重定向，每个请求都要通过
net.LLMEgressGuard。本机服务可以用 http，且不走代理。

请求只带 model 和 messages：temperature、max_tokens、response_format 在各家服务上支持不一，
有的会直接报错。输出格式由提示词约定，再由 parse_json_object 解析。
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, Mapping, Optional

import httpx

from .llm import LLMConfigError, LLMError
from .llm_tasks import PromptedLLM, parse_json_object
from .net import EgressDenied, LLMEgressGuard

ENDPOINT = "/chat/completions"
TIMEOUT_SECONDS = 60.0
# 这些状态码表示服务暂时不可用，等一会儿重试
RETRY_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})

logger = logging.getLogger(__name__)


class ChatCompletionsLLM(PromptedLLM):
    """线程安全，可以在 Checker 的线程池里共用一个实例。"""

    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: Optional[str] = None,
        *,
        transport: Optional[httpx.BaseTransport] = None,
        max_retries: int = 2,
        retry_delay: float = 1.0,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        if not model:
            raise LLMConfigError("REFLINT_LLM=openai 时必须设置 REFLINT_LLM_MODEL")
        try:
            self._guard = LLMEgressGuard(base_url, ENDPOINT)
        except EgressDenied as e:
            raise LLMConfigError(str(e)) from e
        if not api_key and not self._guard.loopback:
            raise LLMConfigError("远程模型服务需要设置 REFLINT_LLM_API_KEY")
        self.model = model
        self.host = self._guard.host
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self._url = base_url.rstrip("/") + ENDPOINT
        self._client = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"} if api_key else None,
            timeout=timeout,
            follow_redirects=False,  # 重定向可能跳出允许的地址，统一拒绝
            trust_env=not self._guard.loopback,  # 本机服务不走代理
            transport=transport,
            event_hooks={"request": [self._check_request]},
        )

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None, **options: Any) -> "ChatCompletionsLLM":
        env = os.environ if env is None else env
        base_url = env.get("REFLINT_LLM_BASE_URL") or ""
        if not base_url:
            raise LLMConfigError("REFLINT_LLM=openai 时必须设置 REFLINT_LLM_BASE_URL 和 REFLINT_LLM_MODEL")
        return cls(env.get("REFLINT_LLM_MODEL") or "", base_url, env.get("REFLINT_LLM_API_KEY") or None, **options)

    def close(self) -> None:
        self._client.close()

    def _check_request(self, request: httpx.Request) -> None:
        self._guard.check(request.method, str(request.url), request.read())

    def _ask(self, system: str, user: str, schema: Dict[str, Any]) -> Dict[str, Any]:
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        response = self._post(payload)
        try:
            choice = response.json()["choices"][0]
            message = choice["message"]
            finish = choice.get("finish_reason")
            content = message.get("content")
            refusal = message.get("refusal")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
            logger.debug("无法解析的响应：%s", response.text[:500])
            raise LLMError("模型服务的响应无法解析") from e
        if finish == "length":
            raise LLMError("模型输出达到长度上限，结果不完整")
        if finish == "content_filter" or refusal:
            raise LLMError("模型拒绝处理这条记录")
        if isinstance(content, list):  # 少数服务把正文拆成多段
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        if not isinstance(content, str) or not content.strip():
            raise LLMError("模型没有返回内容")
        return parse_json_object(content)

    def _post(self, payload: Dict[str, Any]) -> httpx.Response:
        attempt = 0
        while True:
            last = attempt >= self.max_retries
            try:
                response = self._client.post(self._url, json=payload)
            except httpx.TimeoutException as e:
                if last:
                    raise LLMError("模型服务响应超时") from e
            except httpx.RequestError as e:
                if last:
                    raise LLMError("无法连接模型服务") from e
            else:
                if response.is_success:
                    return response
                if last or response.status_code not in RETRY_STATUS:
                    logger.debug("模型服务返回 HTTP %s：%s", response.status_code, response.text[:500])
                    raise _status_error(response.status_code, self.model)
            time.sleep(min(self.retry_delay * 2**attempt, 8.0))
            attempt += 1


def _status_error(code: int, model: str) -> LLMError:
    if code == 401:
        return LLMError("模型服务认证失败，请检查凭据")
    if code == 404:
        return LLMError(f"模型服务找不到接口或模型 {model}")
    if code == 429:
        return LLMError("模型服务限流，重试后仍失败")
    return LLMError(f"模型服务返回 HTTP {code}")
