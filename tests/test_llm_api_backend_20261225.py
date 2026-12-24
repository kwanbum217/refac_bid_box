"""여러 회사 API 백엔드의 요청 본문, 재시도, 잘린 답 처리 시험. 실제 외부 호출은 없습니다."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

SCHEMA = {
    "type": "object",
    "properties": {
        "picks": {
            "type": "array",
            "items": {"type": "integer", "minimum": 1, "maximum": 5},
            "minItems": 3,
            "maxItems": 3,
        }
    },
    "required": ["picks"],
}
MESSAGES = [{"role": "user", "content": "고르세요"}]
KEY = "test-key-do-not-print"
OPENAI = "https://api.openai.com/v1"
DEEPSEEK = "https://api.deepseek.com"
GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai"


class _Server:
    """httpx 호출을 가로채 준비한 응답을 차례로 돌려주고 요청을 남깁니다."""

    def __init__(self, monkeypatch, *answers: Any):
        from src.rag import llm_api

        self.requests: list[httpx.Request] = []
        self.timeouts: list[float] = []
        self.waits: list[float] = []
        self._answers = list(answers)
        client = httpx.Client(transport=httpx.MockTransport(self._handle))

        def stream(method: str, url: str, **kwargs: Any) -> Any:
            self.timeouts.append(kwargs["timeout"])
            return client.stream(method, url, **kwargs)

        monkeypatch.setattr(llm_api.httpx, "stream", stream)
        monkeypatch.setattr(llm_api.time, "sleep", self.waits.append)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self._answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def body(self, index: int = 0) -> dict[str, Any]:
        return json.loads(self.requests[index].content)


def _chat(content: str = "2,5,9", finish: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"finish_reason": finish, "message": {"content": content}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7},
        },
    )


def _claude(text: str = '{"picks":[1,2,3]}', stop: str = "end_turn") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "content": [{"type": "thinking", "thinking": "x"}, {"type": "text", "text": text}],
            "stop_reason": stop,
            "usage": {"input_tokens": 21, "output_tokens": 9},
        },
    )


def _compatible(base_url: str, model: str, **kwargs: Any):
    from src.rag.llm_api import OpenAICompatibleBackend

    return OpenAICompatibleBackend(base_url=base_url, api_key=KEY, model=model, **kwargs)


def _anthropic(model: str = "claude-haiku-5-5"):
    from src.rag.llm_api import AnthropicBackend

    return AnthropicBackend(base_url="", api_key=KEY, model=model)


def test_openai_luna_는_생각을_끄고_새_길이_이름과_스키마를_쓴다(monkeypatch):
    server = _Server(monkeypatch, _chat('{"picks":[1,2,3]}'))
    backend = _compatible(OPENAI, "gpt-6-luna")
    assert backend.generate_structured("지시", MESSAGES, schema=SCHEMA, max_tokens=40)
    body = server.body()
    assert str(server.requests[0].url) == f"{OPENAI}/chat/completions"
    assert server.requests[0].headers["authorization"] == f"Bearer {KEY}"
    assert body["reasoning_effort"] == "none"
    assert body["max_completion_tokens"] == 40
    assert "max_tokens" not in body
    assert "temperature" not in body
    sent = body["response_format"]["json_schema"]
    assert sent["strict"] is True
    assert sent["schema"]["additionalProperties"] is False
    assert sent["schema"]["properties"]["picks"] == {"type": "array", "items": {"type": "integer"}}
    assert backend.last_usage == {"input_tokens": 11, "output_tokens": 7}


def test_openai_다른_모델은_생각_값을_보내지_않고_길이에_여유를_준다(monkeypatch):
    from src.rag.llm_api import THINKING_HEADROOM_TOKENS

    server = _Server(monkeypatch, _chat())
    _compatible(OPENAI, "gpt-6.2-sol").generate("지시", MESSAGES, max_tokens=40)
    assert "reasoning_effort" not in server.body()
    assert server.body()["max_completion_tokens"] == 40 + THINKING_HEADROOM_TOKENS


def test_deepseek_은_생각을_끄고_json_object_와_지시문을_쓴다(monkeypatch):
    server = _Server(monkeypatch, _chat('{"picks":[1,2,3]}'))
    _compatible(DEEPSEEK, "deepseek-flash").generate_structured(
        "지시", MESSAGES, schema=SCHEMA, max_tokens=40
    )
    body = server.body()
    assert body["thinking"] == {"type": "disabled"}
    assert body["max_tokens"] == 40
    assert body["temperature"] == 0
    assert body["response_format"] == {"type": "json_object"}
    assert "JSON" in body["messages"][0]["content"]
    assert "picks" in body["messages"][0]["content"]


def test_gemini_호환_주소는_가장_낮은_생각과_길이_여유를_쓴다(monkeypatch):
    from src.rag.llm_api import THINKING_HEADROOM_TOKENS

    server = _Server(monkeypatch, _chat('{"picks":[1,2,3]}'))
    _compatible(GEMINI, "gemini-3.5-flash-lite").generate_structured(
        "지시", MESSAGES, schema=SCHEMA, max_tokens=40
    )
    body = server.body()
    assert body["reasoning_effort"] == "minimal"
    assert body["max_tokens"] == 40 + THINKING_HEADROOM_TOKENS
    assert body["response_format"]["type"] == "json_schema"


def test_모르는_주소에는_회사_전용_값을_보내지_않는다(monkeypatch):
    server = _Server(monkeypatch, _chat())
    _compatible("https://llm.example.com/v1/", "some-model").generate("지시", MESSAGES)
    assert set(server.body()) == {"model", "messages", "max_tokens", "temperature"}


def test_anthropic_요청_본문과_답_읽기(monkeypatch):
    server = _Server(monkeypatch, _claude())
    backend = _anthropic()
    answer = backend.generate_structured("지시", MESSAGES, schema=SCHEMA, max_tokens=40)
    body = server.body()
    assert answer == '{"picks":[1,2,3]}'
    assert str(server.requests[0].url) == "https://api.anthropic.com/v1/messages"
    assert server.requests[0].headers["x-api-key"] == KEY
    assert body["system"] == "지시"
    assert body["messages"] == MESSAGES
    assert body["thinking"] == {"type": "disabled"}
    assert body["max_tokens"] == 40
    assert not {"temperature", "top_p", "top_k"} & set(body)
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "minItems" not in json.dumps(body)
    assert backend.last_usage == {"input_tokens": 21, "output_tokens": 9}


@pytest.mark.parametrize(
    ("make", "answer"),
    [
        (lambda: _compatible(OPENAI, "gpt-6-luna"), _chat("2,5", "length")),
        (lambda: _compatible(OPENAI, "gpt-6-luna"), _chat("")),
        (lambda: _compatible(OPENAI, "gpt-6-luna"), httpx.Response(200, json={"choices": []})),
        (lambda: _compatible(OPENAI, "gpt-6-luna"), httpx.Response(200, text="<html>")),
        (_anthropic, _claude("일부", "max_tokens")),
        (_anthropic, _claude("거절", "refusal")),
        (_anthropic, _claude("사유 없음", "")),
        (lambda: _compatible(OPENAI, "gpt-6-luna"), _chat("사유 없음", "")),
    ],
)
def test_잘리거나_비었거나_거절된_답은_오류다(monkeypatch, make, answer):
    from src.rag.llm_api import LLMAPIError

    server = _Server(monkeypatch, answer)
    with pytest.raises(LLMAPIError):
        make().generate("지시", MESSAGES, max_tokens=40)
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    "failure", [httpx.Response(429), httpx.Response(503), httpx.ConnectError("끊김")]
)
def test_일시_오류는_한_번만_다시_보낸다(monkeypatch, failure):
    server = _Server(monkeypatch, failure, _chat("좋음"))
    assert _compatible(OPENAI, "gpt-6-luna").generate("지시", MESSAGES) == "좋음"
    assert len(server.requests) == 2
    assert len(server.waits) == 1


def test_두_번_실패하면_키와_응답_본문_없이_알린다(monkeypatch):
    from src.rag.llm_api import LLMAPIError

    server = _Server(monkeypatch, *[httpx.Response(429, text=f"비밀 {KEY}") for _ in range(2)])
    with pytest.raises(LLMAPIError) as caught:
        _compatible(OPENAI, "gpt-6-luna").generate("지시", MESSAGES)
    assert "429" in str(caught.value)
    assert KEY not in str(caught.value)
    assert "비밀" not in str(caught.value)
    assert len(server.requests) == 2


@pytest.mark.parametrize("status", [400, 401, 403])
def test_설정_잘못은_다시_보내지_않는다(monkeypatch, status):
    from src.rag.llm_api import LLMAPIError

    server = _Server(monkeypatch, httpx.Response(status))
    with pytest.raises(LLMAPIError, match=str(status)):
        _compatible(OPENAI, "gpt-6-luna").generate("지시", MESSAGES)
    assert len(server.requests) == 1


def test_형식_고정_호출은_보고서_제한_시간_안에서만_기다린다(monkeypatch):
    from src.rag.llm_api import STRUCTURED_TIMEOUT_SECONDS

    server = _Server(monkeypatch, _chat('{"picks":[1,2,3]}'), _chat())
    backend = _compatible(OPENAI, "gpt-6-luna", timeout=120.0)
    backend.generate_structured("지시", MESSAGES, schema=SCHEMA, max_tokens=40)
    backend.generate("지시", MESSAGES)
    assert server.timeouts[0] <= STRUCTURED_TIMEOUT_SECONDS
    assert server.timeouts[1] > 100


@pytest.mark.parametrize("missing", ["base_url", "api_key", "model"])
def test_설정이_비면_외부로_요청하지_않는다(monkeypatch, missing):
    from src.rag.llm_api import LLMAPIError, OpenAICompatibleBackend

    server = _Server(monkeypatch)
    values = {"base_url": OPENAI, "api_key": KEY, "model": "gpt-6-luna", missing: ""}
    backend = OpenAICompatibleBackend(**values)
    assert backend.available() is False
    with pytest.raises(LLMAPIError):
        backend.generate("지시", MESSAGES)
    with pytest.raises(LLMAPIError):
        next(backend.stream_generate("지시", MESSAGES))
    assert server.requests == []


def _sse(*events: dict[str, Any], done: bool = False) -> httpx.Response:
    text = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    return httpx.Response(200, text=text + ("data: [DONE]\n\n" if done else ""))


def test_openai_스트리밍은_글과_사용량을_읽는다(monkeypatch):
    server = _Server(
        monkeypatch,
        _sse(
            {"choices": [{"delta": {"content": "안"}}]},
            {"choices": [{"delta": {"content": "녕"}, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
            done=True,
        ),
    )
    backend = _compatible(OPENAI, "gpt-6-luna")
    assert "".join(backend.stream_generate("지시", MESSAGES)) == "안녕"
    assert server.body()["stream_options"] == {"include_usage": True}
    assert backend.last_usage == {"input_tokens": 3, "output_tokens": 2}


def test_anthropic_스트리밍은_시작과_끝_이벤트의_사용량을_읽는다(monkeypatch):
    _Server(
        monkeypatch,
        _sse(
            {"type": "message_start", "message": {"usage": {"input_tokens": 5}}},
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "네"}},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 4},
            },
        ),
    )
    backend = _anthropic()
    assert list(backend.stream_generate("지시", MESSAGES)) == ["네"]
    assert backend.last_usage == {"input_tokens": 5, "output_tokens": 4}


_OPENAI_PART = {"choices": [{"delta": {"content": "일부"}}]}
_CLAUDE_PART = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "일부"}}


@pytest.mark.parametrize(
    ("make", "events"),
    [
        (
            lambda: _compatible(OPENAI, "gpt-6-luna"),
            [_OPENAI_PART, {"choices": [{"delta": {}, "finish_reason": "length"}]}],
        ),
        (lambda: _compatible(OPENAI, "gpt-6-luna"), [_OPENAI_PART]),
        (
            _anthropic,
            [_CLAUDE_PART, {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}}],
        ),
        (_anthropic, [_CLAUDE_PART]),
        (_anthropic, [_CLAUDE_PART, {"type": "error", "error": {}}]),
    ],
)
def test_스트리밍이_잘리거나_종료_표시_없이_끊기면_실패로_기록한다(monkeypatch, make, events):
    from src.rag import llm_api

    outcomes: list[str] = []
    monkeypatch.setattr(llm_api, "record_llm_request", lambda *_, outcome: outcomes.append(outcome))
    _Server(monkeypatch, _sse(*events))
    stream = make().stream_generate("지시", MESSAGES)
    assert next(stream) == "일부"
    with pytest.raises(llm_api.LLMAPIError):
        next(stream)
    assert outcomes == ["error"]


def test_스트리밍_오류와_빈_응답(monkeypatch):
    from src.rag.llm_api import LLMAPIError

    _Server(monkeypatch, _sse(), _sse({"type": "error", "error": {}}), httpx.Response(401))
    backend = _anthropic()
    for message in ("종료 표시 없음", "스트림 도중 오류", "401"):
        with pytest.raises(LLMAPIError, match=message):
            list(backend.stream_generate("지시", MESSAGES))


def test_본문이_조금씩_계속_와도_전체_시간_상한에서_끊는다(monkeypatch):
    from src.rag import llm_api

    clock = [0.0]
    sent = []
    closed = []

    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            for index in range(1000):
                clock[0] += 1.0
                sent.append(index)
                yield b" "

        def close(self):
            closed.append(True)

    server = _Server(monkeypatch, httpx.Response(200, stream=Trickle()))
    monkeypatch.setattr(llm_api.time, "monotonic", lambda: clock[0])
    with pytest.raises(llm_api.LLMAPIError, match="시간 상한"):
        _compatible(OPENAI, "gpt-6-luna").generate_structured("지시", MESSAGES, schema=SCHEMA)
    assert len(sent) <= llm_api.STRUCTURED_TIMEOUT_SECONDS + 1
    assert closed
    assert len(server.requests) == 1


@pytest.mark.parametrize("provider", ["openai_compatible", "anthropic"])
def test_설정만으로_백엔드가_바뀌고_비면_다른_회사로_넘어가지_않는다(monkeypatch, provider):
    from src.app.core.config import settings
    from src.rag.llm import build_backend

    monkeypatch.setattr(settings, "LLM_PROVIDER", provider)
    monkeypatch.setattr(settings, "LLM_API_BASE_URL", OPENAI)
    monkeypatch.setattr(settings, "LLM_API_MODEL", "some-model")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "other-company-key")
    monkeypatch.setattr(settings, "LLM_API_KEY", KEY)
    backend = build_backend()
    assert backend is not None
    assert backend.name == provider
    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    assert build_backend() is None


@pytest.mark.parametrize("status", [200, 401])
def test_설정된_API_로_보고서_요약을_만들고_실패하면_문장_틀을_쓴다(monkeypatch, status):
    from src.app.core.config import settings
    from src.app.services.report.report_text import llm_summary, template_summary
    from src.rag.llm import build_backend

    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai_compatible")
    monkeypatch.setattr(settings, "LLM_API_BASE_URL", OPENAI)
    monkeypatch.setattr(settings, "LLM_API_MODEL", "gpt-6-luna")
    monkeypatch.setattr(settings, "LLM_API_KEY", KEY)
    facts = {
        "prediction": {
            "ai_price": 88_000_000,
            "predicted_rate_percent": 88.0,
            "diff_amount": 500_000,
            "diff_percent_point": 0.5,
            "base_amount": 100_000_000,
        }
    }
    answer = _chat('{"picks":[4,3,1]}') if status == 200 else httpx.Response(status)
    server = _Server(monkeypatch, answer)
    result = llm_summary(facts, build_backend())
    assert len(server.requests) == 1
    if status == 200:
        assert result.source == "llm"
        assert "기초금액" in result.lines[0]
    else:
        assert result.source != "llm"
        assert result.lines == template_summary(facts)


def test_보고서_요약이_API_백엔드로_동작한다(monkeypatch):
    from src.app.services.report import report_text

    _Server(monkeypatch, _chat('{"picks":[2,1,3]}'))
    raw = report_text._generate_structured_with_timeout(
        _compatible(OPENAI, "gpt-6-luna"), "지시", MESSAGES, SCHEMA, 8.0, 40
    )
    assert report_text._parse_picks(raw) == [2, 1, 3]


@pytest.mark.parametrize(
    ("make", "events", "message"),
    [
        (
            lambda: _compatible(OPENAI, "gpt-6-luna"),
            [
                {"choices": [{"delta": {"refusal": "거절"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ],
            "refusal",
        ),
        (
            lambda: _compatible(OPENAI, "gpt-6-luna"),
            [{"choices": [{"delta": {}, "finish_reason": "stop"}]}],
            "비어",
        ),
        (
            _anthropic,
            [{"type": "message_delta", "delta": {"stop_reason": "end_turn"}}],
            "비어",
        ),
    ],
)
def test_스트리밍_거절과_빈_답은_실패다(monkeypatch, make, events, message):
    from src.rag.llm_api import LLMAPIError

    _Server(monkeypatch, _sse(*events))
    with pytest.raises(LLMAPIError, match=message):
        list(make().stream_generate("지시", MESSAGES))
