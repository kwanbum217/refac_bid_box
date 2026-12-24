# 외부 생성 모델 API 연결

> **작성일**: 2026-12-25
> **대상**: 운영 서버에서 Ollama 대신 외부 API 모델을 쓰려는 담당자
> **코드**: `src/rag/llm_api.py`, 선택은 `src/rag/llm.py` 의 `build_backend()`

---

## 1. 설정

회사를 바꿀 때 코드는 고치지 않고 환경 변수 네 개만 바꿉니다. 바꾼 뒤에는 `app`, `worker` 컨테이너를 다시 만들어야 적용됩니다.

| 회사 | `LLM_PROVIDER` | `LLM_API_BASE_URL` | `LLM_API_MODEL` 예 |
| --- | --- | --- | --- |
| OpenAI | `openai_compatible` | `https://api.openai.com/v1` | `gpt-6-luna` |
| DeepSeek | `openai_compatible` | `https://api.deepseek.com` | `deepseek-flash` |
| Google | `openai_compatible` | `https://generativelanguage.googleapis.com/v1beta/openai` | 콘솔에서 확인한 이름 |
| Anthropic | `anthropic` | 비워 두면 `https://api.anthropic.com` | `claude-haiku-5-5` |

`LLM_API_KEY` 는 서버의 비밀 값으로만 넣고 저장소, 문서, 이미지에 적지 않습니다.

주소, 모델, 키 중 하나라도 비면 외부로 요청하지 않습니다. 보고서 요약은 정해진 문장 틀로 표시되며, Ollama 나 Gemini 로 자동으로 넘어가지 않습니다.

---

## 2. 회사별로 다르게 보내는 값

| 주소 | 생각하기 | 출력 길이 | 답 형식 고정 | 온도 |
| --- | --- | --- | --- | --- |
| OpenAI `gpt-6-luna` | `reasoning_effort: none` | `max_completion_tokens` | JSON 스키마 | 보내지 않음 |
| OpenAI 그 밖의 모델 | 모델 기본값 | `max_completion_tokens` + 여유 2,048 | JSON 스키마 | 보내지 않음 |
| DeepSeek | `thinking: disabled` | `max_tokens` | `json_object` + 지시문 | 보냄 |
| Google | `reasoning_effort: minimal` | `max_tokens` + 여유 2,048 | JSON 스키마 | 보내지 않음 |
| Anthropic `claude-haiku-5-5` | `thinking: disabled` | `max_tokens` | JSON 스키마 | 보내지 않음 |
| Anthropic 그 밖의 모델 | 모델 기본값 | `max_tokens` + 여유 2,048 | JSON 스키마 | 보내지 않음 |
| 모르는 주소 | 보내지 않음 | `max_tokens` | `json_object` + 지시문 | 보냄 |

생각하기를 끌 수 없는 모델은 생각에 쓴 토큰도 요금과 출력 길이에 들어갑니다. 여유 2,048 은 답이 비는 것을 막는 상한이며 매번 다 쓰는 값이 아닙니다.

스키마의 최소·최대 개수와 범위는 회사마다 지원이 달라 보내지 않습니다. 받은 번호가 후보 안에 있는지는 보고서 코드가 검사합니다.

---

## 3. 실패했을 때

| 상황 | 동작 |
| --- | --- |
| 429, 500, 502, 503, 504, 529, 연결 끊김 | 0.5초 뒤 한 번만 다시 보냄 |
| 400, 401, 403 등 설정 문제 | 다시 보내지 않고 바로 실패 |
| 답이 중간에 잘림, 거절됨, 비어 있음, 종료 표시가 없음 | 실패로 처리(실시간 답도 같음) |
| 보고서 요약 | 두 번을 합쳐 8초가 지나면 연결을 끊으며, 실패하면 문장 틀로 대체 |

오류 문구에는 상태 번호만 남기고 키와 응답 본문은 남기지 않습니다.

---

## 4. 확인하지 못한 것

- 실제 키로 호출한 적이 없습니다. 요청 형식은 2026-12-25 에 읽은 각 회사 공식 문서를 기준으로 했고, 시험은 가짜 응답으로 했습니다.
- 키를 받은 뒤 회사마다 보고서 요약 한 건을 실제로 만들어 답과 토큰 사용량을 확인해야 합니다.
- 상태 확인 화면의 LLM 항목은 설정이 채워졌는지만 봅니다. 확인할 때마다 요금이 드는 호출은 하지 않습니다.
