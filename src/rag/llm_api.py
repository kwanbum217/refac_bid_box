"""여러 회사의 생성 모델 API 를 설정만으로 바꿔 쓰는 백엔드.

`LLM_PROVIDER=openai_compatible` 은 Chat Completions 규격(OpenAI, DeepSeek, Gemini 호환
주소 등)을, `LLM_PROVIDER=anthropic` 은 Messages API 를 씁니다. 회사마다 받는 값이
달라 요청 본문을 주소의 호스트로 구분합니다. 근거 문서는
docs/ops/llm_api_backend.md 에 있습니다.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

import httpx

from src.app.core.config import settings
from src.app.core.observability import (
    record_llm_generation_duration,
    record_llm_request,
    record_llm_tokens,
    record_llm_ttft,
)

DEFAULT_MAX_TOKENS = 4096
# 보고서 요약은 8초 안에 답이 없으면 문장 틀로 대체합니다. 버려질 요청에 요금이
# 더 나가지 않도록 형식 고정 호출의 시간 상한을 같은 값으로 묶습니다.
STRUCTURED_TIMEOUT_SECONDS = 8.0
# 생각하기를 끌 수 없는 모델은 생각에 쓴 토큰도 출력 상한에 들어갑니다. 상한이 작으면
# 답이 비므로 여유를 더합니다.
THINKING_HEADROOM_TOKENS = 2048
RETRY_WAIT_SECONDS = 0.5
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504, 529})
# 회사별 스키마 지원 범위가 달라 보내지 않는 제약입니다. 받은 값은 호출부가 검사합니다.
_UNSENT_SCHEMA_KEYS = frozenset({"minimum", "maximum", "minItems", "maxItems"})
_OPENAI_HOST = "api.openai.com"
_DEEPSEEK_HOST = "api.deepseek.com"
_GEMINI_HOST = "generativelanguage.googleapis.com"
_OPENAI_NO_REASONING_MODELS = ("gpt-6-luna",)
_ANTHROPIC_NO_THINKING_MODELS = ("claude-haiku-5-5",)


class LLMAPIError(RuntimeError):
    """외부 생성 모델 API 호출 실패. 응답 본문과 키는 문구에 넣지 않습니다."""


def portable_schema(schema: Any) -> Any:
    """회사마다 지원이 갈리는 제약을 빼고 객체에 추가 속성 금지를 넣습니다."""
    if isinstance(schema, list):
        return [portable_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    converted = {
        key: portable_schema(value)
        for key, value in schema.items()
        if key not in _UNSENT_SCHEMA_KEYS
    }
    if converted.get("type") == "object":
        converted["additionalProperties"] = False
    return converted


def _token_count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _sse_events(response: httpx.Response) -> Iterator[dict[str, Any]]:
    for line in response.iter_lines():
        if not line.startswith("data:"):
            continue
        data = line[len("data:") :].strip()
        if data == "[DONE]":
            return
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            yield event


class _HTTPBackend:
    """요청 전송, 한 번의 재시도, 지표 기록을 맡는 공통 부분입니다."""

    name = ""
    path = ""
    normal_stop = ""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
    ):
        self.base_url = (settings.LLM_API_BASE_URL if base_url is None else base_url).rstrip("/")
        self.api_key = (settings.LLM_API_KEY if api_key is None else api_key).strip()
        self.model = (settings.LLM_API_MODEL if model is None else model).strip()
        self.timeout = settings.LLM_API_TIMEOUT_SECONDS if timeout is None else timeout
        self.last_usage: dict[str, int | None] = {"input_tokens": None, "output_tokens": None}

    def available(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)

    def warmup(self) -> bool:
        """요금이 드는 시험 호출은 하지 않습니다."""
        return self.available()

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _payload(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        *,
        max_tokens: int | None,
        schema: dict[str, Any] | None = None,
        stream: bool = False,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def _read_answer(self, body: dict[str, Any]) -> tuple[str, str]:
        """(답, 종료 사유)를 돌려줍니다. 정상 종료면 사유는 빈 문자열입니다."""
        raise NotImplementedError

    def _read_usage(self, body: dict[str, Any]) -> tuple[int | None, int | None]:
        raise NotImplementedError

    def _read_stream_event(self, event: dict[str, Any]) -> tuple[str, str]:
        """(글 조각, 종료 사유)를 돌려줍니다. 아직 끝나지 않았으면 사유는 빈 문자열입니다."""
        raise NotImplementedError

    def _stop_problem(self, reason: str) -> str:
        """정상 종료면 빈 문자열, 아니면 문제를 돌려줍니다. 사유 누락도 중단으로 봅니다."""
        return "" if reason == self.normal_stop else reason or "종료 표시 없음"

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        *,
        max_tokens: int | None = None,
    ) -> str:
        payload = self._payload(system_prompt, messages, max_tokens=max_tokens)
        return self._post(payload, self.timeout)

    def generate_structured(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        *,
        schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> str:
        payload = self._payload(system_prompt, messages, max_tokens=max_tokens, schema=schema)
        return self._post(payload, min(self.timeout, STRUCTURED_TIMEOUT_SECONDS))

    def _require_ready(self) -> None:
        if not self.available():
            raise LLMAPIError(f"{self.name} 설정(주소, 모델, 키)이 비어 있어 요청하지 않습니다.")

    def _read_response(self, payload: dict[str, Any], deadline: float) -> tuple[int, bytes]:
        """(상태 번호, 본문)을 받습니다.

        httpx 의 시간 제한은 읽기 한 번마다 새로 셉니다. 본문이 조금씩 계속 오면
        끝나지 않을 수 있어 조각을 받을 때마다 전체 상한을 확인하고 연결을 닫습니다.
        """
        with httpx.stream(
            "POST",
            f"{self.base_url}{self.path}",
            headers=self._headers(),
            json=payload,
            timeout=max(0.1, deadline - time.monotonic()),
        ) as response:
            if response.status_code != 200:
                return response.status_code, b""
            chunks: list[bytes] = []
            for chunk in response.iter_bytes():
                if time.monotonic() > deadline:
                    raise LLMAPIError(f"{self.name} 답이 시간 상한 안에 끝나지 않았습니다.")
                chunks.append(chunk)
            return response.status_code, b"".join(chunks)

    def _send(self, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        for attempt in range(2):
            try:
                status, content = self._read_response(payload, deadline)
            except httpx.TransportError as exc:
                reason, retryable = type(exc).__name__, True
            else:
                if status == 200:
                    try:
                        body = json.loads(content)
                    except ValueError:
                        body = None
                    if isinstance(body, dict):
                        return body
                    raise LLMAPIError(f"{self.name} 응답이 JSON 객체가 아닙니다.")
                reason = f"HTTP {status}"
                retryable = status in _RETRY_STATUS
            has_time = deadline - time.monotonic() > RETRY_WAIT_SECONDS * 2
            if attempt == 0 and retryable and has_time:
                time.sleep(RETRY_WAIT_SECONDS)
                continue
            raise LLMAPIError(f"{self.name} 호출 실패: {reason}") from None
        raise LLMAPIError(f"{self.name} 호출 실패")

    def _post(self, payload: dict[str, Any], timeout_s: float) -> str:
        self._require_ready()
        self.last_usage = {"input_tokens": None, "output_tokens": None}
        t_start = time.perf_counter()
        outcome = "error"
        try:
            body = self._send(payload, timeout_s)
            self._record_usage(*self._read_usage(body))
            content, stop_problem = self._read_answer(body)
            if stop_problem:
                raise LLMAPIError(f"{self.name} 답이 정상 종료되지 않았습니다: {stop_problem}")
            if not content.strip():
                raise LLMAPIError(f"{self.name} 답이 비어 있습니다.")
            outcome = "success"
            return content
        finally:
            self._record_call(t_start, outcome)

    def stream_generate(self, system_prompt: str, messages: list[dict[str, str]]) -> Iterator[str]:
        """실시간 토큰을 돌려줍니다. 이미 보낸 글이 겹치지 않게 재시도하지 않습니다."""
        self._require_ready()
        payload = self._payload(system_prompt, messages, max_tokens=None, stream=True)
        self.last_usage = {"input_tokens": None, "output_tokens": None}
        t_start = time.perf_counter()
        outcome: str | None = "error"
        first = True
        stop_reason = ""
        try:
            with httpx.stream(
                "POST",
                f"{self.base_url}{self.path}",
                headers=self._headers(),
                json=payload,
                timeout=self.timeout,
            ) as response:
                if response.status_code != 200:
                    raise LLMAPIError(f"{self.name} 호출 실패: HTTP {response.status_code}")
                for event in _sse_events(response):
                    if event.get("type") == "error" or event.get("error"):
                        raise LLMAPIError(f"{self.name} 스트림 도중 오류가 왔습니다.")
                    text, event_stop = self._read_stream_event(event)
                    stop_reason = event_stop or stop_reason
                    if text:
                        if first:
                            record_llm_ttft(
                                self.name, self.model, (time.perf_counter() - t_start) * 1000.0
                            )
                            first = False
                        yield text
            self._record_usage(self.last_usage["input_tokens"], self.last_usage["output_tokens"])
            problem = self._stop_problem(stop_reason)
            if problem:
                raise LLMAPIError(f"{self.name} 답이 정상 종료되지 않았습니다: {problem}")
            if first:
                raise LLMAPIError(f"{self.name} 답이 비어 있습니다.")
            outcome = "success"
        except GeneratorExit:
            # 기존 백엔드와 같이 사용자가 중간에 끊은 호출은 성공도 실패도 아닙니다.
            outcome = None
            raise
        except httpx.TransportError as exc:
            raise LLMAPIError(f"{self.name} 호출 실패: {type(exc).__name__}") from None
        finally:
            if outcome is not None:
                self._record_call(t_start, outcome)

    def _record_usage(self, input_tokens: int | None, output_tokens: int | None) -> None:
        self.last_usage = {"input_tokens": input_tokens, "output_tokens": output_tokens}
        if input_tokens is not None or output_tokens is not None:
            record_llm_tokens(
                self.name, self.model, input_tokens=input_tokens, output_tokens=output_tokens
            )

    def _record_call(self, t_start: float, outcome: str) -> None:
        duration_ms = (time.perf_counter() - t_start) * 1000.0
        record_llm_generation_duration(self.name, self.model, duration_ms)
        record_llm_request(self.name, self.model, outcome=outcome)


class OpenAICompatibleBackend(_HTTPBackend):
    """Chat Completions 규격 백엔드. 기본 주소는 `/chat/completions` 앞부분까지입니다."""

    name = "openai_compatible"
    path = "/chat/completions"
    normal_stop = "stop"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _payload(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        *,
        max_tokens: int | None,
        schema: dict[str, Any] | None = None,
        stream: bool = False,
    ) -> dict[str, Any]:
        host = urlsplit(self.base_url).hostname or ""
        limit = max_tokens if max_tokens is not None and max_tokens > 0 else DEFAULT_MAX_TOKENS
        payload: dict[str, Any] = {"model": self.model}
        native_schema = host in (_OPENAI_HOST, _GEMINI_HOST)

        if host == _OPENAI_HOST:
            if self.model.startswith(_OPENAI_NO_REASONING_MODELS):
                payload["reasoning_effort"] = "none"
            else:
                limit += THINKING_HEADROOM_TOKENS
            payload["max_completion_tokens"] = limit
        elif host == _GEMINI_HOST:
            payload["reasoning_effort"] = "minimal"
            payload["max_tokens"] = limit + THINKING_HEADROOM_TOKENS
        else:
            if host == _DEEPSEEK_HOST:
                payload["thinking"] = {"type": "disabled"}
            payload["max_tokens"] = limit
            payload["temperature"] = 0 if schema is not None else settings.LLM_TEMPERATURE

        if schema is not None:
            sent = portable_schema(schema)
            if native_schema:
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "answer", "strict": True, "schema": sent},
                }
            else:
                payload["response_format"] = {"type": "json_object"}
                system_prompt = (
                    f"{system_prompt}\n\n다음 JSON 스키마에 맞는 JSON 객체 하나만 답하세요: "
                    f"{json.dumps(sent, ensure_ascii=False)}"
                )
        if stream:
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}
        payload["messages"] = [{"role": "system", "content": system_prompt}, *messages]
        return payload

    def _read_answer(self, body: dict[str, Any]) -> tuple[str, str]:
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return "", "답 후보 없음"
        choice = choices[0]
        message = choice.get("message") or {}
        if message.get("refusal"):
            return "", "refusal"
        reason = str(choice.get("finish_reason") or "")
        return str(message.get("content") or ""), self._stop_problem(reason)

    def _read_usage(self, body: dict[str, Any]) -> tuple[int | None, int | None]:
        usage = body.get("usage") or {}
        return _token_count(usage.get("prompt_tokens")), _token_count(
            usage.get("completion_tokens")
        )

    def _read_stream_event(self, event: dict[str, Any]) -> tuple[str, str]:
        if event.get("usage"):
            input_tokens, output_tokens = self._read_usage(event)
            self.last_usage = {"input_tokens": input_tokens, "output_tokens": output_tokens}
        choices = event.get("choices") or []
        if not choices:
            return "", ""
        delta = choices[0].get("delta") or {}
        if delta.get("refusal"):
            raise LLMAPIError(f"{self.name} 답이 정상 종료되지 않았습니다: refusal")
        text = str(delta.get("content") or "")
        return text, str(choices[0].get("finish_reason") or "")


class AnthropicBackend(_HTTPBackend):
    """Anthropic Messages API 백엔드."""

    name = "anthropic"
    path = "/v1/messages"
    normal_stop = "end_turn"
    default_base_url = "https://api.anthropic.com"

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
    ):
        super().__init__(base_url, api_key, model, timeout)
        self.base_url = (self.base_url or self.default_base_url).removesuffix("/v1")

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}

    def _payload(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        *,
        max_tokens: int | None,
        schema: dict[str, Any] | None = None,
        stream: bool = False,
    ) -> dict[str, Any]:
        limit = max_tokens if max_tokens is not None and max_tokens > 0 else DEFAULT_MAX_TOKENS
        payload: dict[str, Any] = {
            "model": self.model,
            "system": system_prompt,
            "messages": messages,
        }
        if self.model.startswith(_ANTHROPIC_NO_THINKING_MODELS):
            payload["thinking"] = {"type": "disabled"}
        else:
            limit += THINKING_HEADROOM_TOKENS
        payload["max_tokens"] = limit
        if schema is not None:
            payload["output_config"] = {
                "format": {"type": "json_schema", "schema": portable_schema(schema)}
            }
        if stream:
            payload["stream"] = True
        return payload

    def _read_answer(self, body: dict[str, Any]) -> tuple[str, str]:
        text = "".join(
            str(block.get("text") or "")
            for block in body.get("content") or []
            if isinstance(block, dict) and block.get("type") == "text"
        )
        reason = str(body.get("stop_reason") or "")
        return text, self._stop_problem(reason)

    def _read_usage(self, body: dict[str, Any]) -> tuple[int | None, int | None]:
        usage = body.get("usage") or {}
        return _token_count(usage.get("input_tokens")), _token_count(usage.get("output_tokens"))

    def _read_stream_event(self, event: dict[str, Any]) -> tuple[str, str]:
        kind = event.get("type")
        if kind == "message_start":
            input_tokens, _ = self._read_usage(event.get("message") or {})
            self.last_usage["input_tokens"] = input_tokens
        elif kind == "message_delta":
            _, output_tokens = self._read_usage(event)
            self.last_usage["output_tokens"] = output_tokens
            return "", str((event.get("delta") or {}).get("stop_reason") or "")
        elif kind == "content_block_delta":
            return str((event.get("delta") or {}).get("text") or ""), ""
        return "", ""
