# RAG 실사용 질문 회귀 명령 문서

> **목적**: 이미 있는 RAG 평가 자산을 재사용하는 실사용 질문 회귀 표준 진입점과 결과 JSON 최소 스키마를 정의한다.
> **최초 작성**: 2026-12-16
> **관련 파일**: `Makefile`, `scripts/rag_regression.py`, `tests/test_rag_regression_command_20261216.py`, `scripts/measure_chat_user_questions.py`, `scripts/check_chat_gold_measurer_split.py`

---

## 1. 표준 진입점

| 실행 | 목적 | 스택·Ollama 필요 |
| --- | --- | --- |
| `make rag-regression` | 질문 세트 스키마 검사와 dry-run 만 수행 | 불필요 |
| `make rag-regression ARGS="--measure --questions <질문 세트> --model-label <라벨> --out <결과 JSON>"` | 기존 측정기로 실측하고 결과 JSON 기록 | 필요 |
| `make check-chat-gold-split` | 한 브랜치가 챗봇 점검 정답 JSON 과 측정기를 함께 고치면 실패 | 불필요 |

- 기본 실행은 HTTP·DB·Ollama 를 호출하지 않고 `scripts/measure_chat_user_questions.py` 의 스키마 검사와 dry-run 만 재사용한다. 잘못된 질문 세트 경로나 깨진 스키마는 여기서 종료 코드 2 로 조기에 실패한다.
- 실측 모드는 `--questions`, `--model-label`, `--out` 세 인자를 모두 요구한다. 하나라도 빠지면 종료 코드 2 로 실패한다.
- 실측은 내부적으로 기존 측정기 `scripts/measure_chat_user_questions.py --fixture <질문 세트> --out <원시 결과 JSON>` 을 실행한다. 원시 결과는 `<결과 JSON>.raw.json` 으로 남는다.
- 비교 기준은 `--baseline <이전 결과 JSON>` 으로 지정할 수 있고, 생략하면 `--out` 경로에 이미 있는 이전 결과 JSON 을 기준으로 쓴다.

---

## 2. 결과 JSON 최소 스키마

스키마 이름은 `RAG_REGRESSION_V1` 이다.

| 필드 | 타입 | 의미 |
| --- | --- | --- |
| `schema` | string | 고정값 `RAG_REGRESSION_V1` |
| `mode` | string | 고정값 `measure` |
| `question_set` | string | 질문 세트 파일 경로 |
| `question_set_sha256` | string | 질문 세트 파일 SHA-256 |
| `model_label` | string | 측정 대상 모델 라벨 |
| `total` | integer | 측정 문항 수 |
| `passed` | integer | 통과 문항 수 |
| `failed` | integer | 실패 문항 수 |
| `pass_rate` | number | `passed / total` (소수 4자리 반올림) |
| `baseline` | object 또는 null | 비교 기준 요약. `path`, `question_set`, `model_label`, `total`, `passed`, `failed`, `pass_rate` |
| `regressed` | boolean | 기준 대비 하락 여부 |
| `generated_at` | string | UTC ISO 시각 |
| `raw_result_path` | string | 측정기 원시 결과 JSON 경로 |

### 2.1 기준 대비 하락 판정

- 기준 결과가 없으면 `regressed` 는 `false` 이고 `baseline` 은 `null` 이다.
- 기준 결과가 있으면 `passed / total` 을 교차 곱으로 비교해 현재 통과율이 더 낮을 때만 `regressed` 가 `true` 다.
- `regressed` 가 `true` 이면 명령 종료 코드는 1 이다. 그 밖의 성공은 0, 입력·스키마·측정기 실패는 0 이 아닌 코드다.

---

## 3. CI 와 병합 전 게이트

- `.github/workflows/ci.yml` 의 `lint-and-validate` 잡은 `scripts/rag_regression.py` 를 인자 없이 실행해 스키마 검사와 dry-run 만 수행한다. 실측은 CI 에 넣지 않고 수동·야간 실행으로 둔다.
- 같은 잡에서 `scripts/check_chat_gold_measurer_split.py` 로 기준 브랜치 대비 변경 경로를 검사한다. 한 브랜치가 `scripts/measure_chat_user_questions.py` 와 `data/benchmarks/chat_user_questions_*.json` 을 함께 바꾸면 실패한다.
- 로컬 `make check-all` 도 `check-chat-gold-split` 을 포함한다.

---

## 4. 검증 명령

```sh
make rag-regression
uv run python scripts/rag_regression.py --measure --questions data/benchmarks/chat_user_questions_v1.json --model-label gemma4:e2b --out .cache/rag_regression_result.json
make check-chat-gold-split
```
