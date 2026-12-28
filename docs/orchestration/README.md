# 멀티에이전트 예산·원장 도구

> **작성일**: 2026-12-28
> **작성자**: Orca Worker (task_178cccc477fc)
> **버전**: v1.0.0

---

## 1. 목적

ChatGPT Business Standard 시트의 5시간·주간 사용률을 실제 Codex 세션 기록에서 읽어
Astra 호출 전에 허용, 경고, 차단을 판정하고, 호출 결과를 JSONL 원장에 남겨 언제든
체험 요약을 출력합니다.

| 파일 | 역할 |
| --- | --- |
| `docs/orchestration/roles.yaml` | 시트 한도와 Astra 설정 정본 |
| `docs/orchestration/ledger.jsonl` | 호출 기록 원장 (JSONL 한 줄에 한 건) |
| `scripts/orchestration/budget_check.py` | 호출 전 허용·경고·차단 판정 |
| `scripts/orchestration/usage_log.py` | 원장에 기록 추가, 실제 결함 여부 갱신 |
| `scripts/orchestration/trial_summary.py` | 체험 요약 출력 |
| `scripts/orchestration/common.py` | 설정 로딩과 시각 파싱 공통 함수 |

`roles.yaml` 은 Standard 시트와 Astra 에 관한 값만 가집니다. 워커 모델 배정은
`scripts/orca_model_router.py`, 위험 등급은 `.agents/policies/risk_tiers.yaml` 이
정본이며 `roles.yaml` 주석에서 그곳을 가리킵니다. 현 값은 2026-12-27 체험 시작 시점의
초기값이며 실측으로 조정합니다.

---

## 2. roles.yaml 값

| 항목 | 값 |
| --- | --- |
| 모델 | `gpt-6.3-astra` |
| 시트 기록 조건 | `limit_id: codex`, `plan_type: team` |
| 5시간 창 | 300분, 경고 50%, 차단 70% |
| 주간 창 | 10080분, 차단 80% (경고 기준 없음) |
| 시트 동시 세션 | 1 |
| 리뷰 effort | high |
| 리뷰 대상 3분야 | DB 스키마와 데이터 변환, ML 피처와 모델 교체, 인증과 보안 |
| 리뷰 대기 상한 | 3 |
| 재검토 | 기본 1, 사용자 승인 시 최대 2 |
| 설계 판정 effort | medium (특히 비싼 결정만 high) |
| 설계 판정 분야 8가지 | DB 스키마와 저장 구조, ML 피처와 학습·서빙 구조, 공개 API 와 모듈 사이 계약, 인증과 권한 구조, 캐시·큐·검색·동시성 구조, 외부 서비스와 새 의존성 도입, 배포 구조, 판정 엔진 구조 |
| 설계 판정 호출 조건 | 실제 선택지가 2개 이상이고 되돌리기 비싼 경우, 사용자가 직접 요청한 경우 |

---

## 3. budget_check: 호출 전 판정

### 3.1 사용법

```bash
uv run python scripts/orchestration/budget_check.py
uv run python scripts/orchestration/budget_check.py --json
uv run python scripts/orchestration/budget_check.py --sessions-root /path/to/sessions --roles docs/orchestration/roles.yaml
```

| 옵션 | 설명 |
| --- | --- |
| `--sessions-root` | Codex 세션 기록 폴더. 기본 `~/.codex/sessions` |
| `--roles` | 설정 파일 경로. 기본 `docs/orchestration/roles.yaml` |
| `--now` | 판정 기준 시각 (ISO 8601 또는 유닉스 초). 생략하면 현재 시각. 시험용 |
| `--json` | 결과를 JSON 으로 출력 |

| 판정 | 종료 코드 | 의미 |
| --- | ---: | --- |
| 허용 | 0 | 모든 창이 기준 미만 |
| 경고 | 10 | 5시간 사용률이 50% 이상 70% 미만 |
| 차단 | 20 | 5시간 70% 이상 또는 주간 80% 이상, 또는 유효한 기록 없음 |
| 도구 오류 | 2 | 설정이 없거나 깨진 경우 |

### 3.2 기록 판독 규칙

- 사용량 원천은 `~/.codex/sessions/<연>/<월>/<일>/*.jsonl` 입니다.
- `type == event_msg` 이고 `payload.type == token_count` 인 줄의 `payload.rate_limits`
  에서 `limit_id`, `plan_type`, 두 창의 `used_percent`, `window_minutes`, `resets_at`
  만 읽습니다.
- 시트 기록은 `limit_id` 와 `plan_type` 이 `roles.yaml` 값과 같고, 두 창을 위치가 아니라
  `window_minutes` 로 골라 각각 하나씩 숫자로 읽을 수 있는 줄만 유효합니다.
- `limit_id: premium`, `plan_type: free`, `window_minutes: 43200` 같은 다른 요금제 기록은
  더 최신이어도 시트 값으로 쓰지 않습니다. 유효한 기록 중 가장 최근 시각의 것을 씁니다.
- 유효한 기록이 없으면 허용하지 않고 이유와 함께 종료 코드 20 을 돌려줍니다.
- 설정이 없거나 깨지면 허용하지 않고 종료 코드 2 를 돌려줍니다.
- `resets_at` 이 지난 창은 새 창이므로 사용률을 0 으로 보되 추정이라고 표시하고,
  마지막 기록 사용률을 함께 남깁니다.
- 이미 실행 중인 세션을 멈추는 기능은 없습니다. 이 도구는 판정만 합니다.
- 마지막 세션 이후의 웹 채팅 사용은 세션 기록에 없으므로 판정에 반영되지 않습니다.
  출력에도 같은 한계를 적습니다.
- 세션 파일에는 대화 내용이 있지만 도구는 숫자 필드만 읽습니다. 대화 내용, 이메일,
  계정 식별자는 출력하거나 저장하거나 시험 자료로 복사하지 않습니다.

```mermaid
flowchart TD
    A["세션 기록 순회"] --> B{"event_msg / token_count 인가"}
    B -- 아니오 --> A
    B -- 예 --> C{"limit_id 와 plan_type 이 시트 값인가"}
    C -- 아니오 --> A
    C -- 예 --> D{"window_minutes 로 고른 두 창이 숫자인가"}
    D -- 아니오 --> A
    D -- 예 --> E["가장 최근 유효 기록 선택"]
    E --> F{"리셋 시각이 지났는가"}
    F -- 예 --> G["0 으로 추정 표시"]
    F -- 아니오 --> H["기록 사용률 사용"]
    G --> I["기준과 비교해 허용·경고·차단"]
    H --> I
```

---

## 4. usage_log: 원장 기록

### 4.1 원장 행 칸

`docs/orchestration/ledger.jsonl` 의 한 줄은 JSON 객체 하나입니다. 모르는 값은 추측하지
않고 `null` 로 둡니다.

| 칸 | 타입 | 설명 |
| --- | --- | --- |
| `recorded_at` | str | 기록 시각 (ISO 8601 UTC) |
| `task_id` | str or null | 작업 ID |
| `role` | str | `design` 또는 `gate` |
| `field` | str or null | 분야 |
| `model` | str or null | 모델 |
| `effort` | str or null | effort |
| `tokens` | object | `input_tokens`, `cached_input_tokens`, `output_tokens`, `reasoning_output_tokens`, `total_tokens` (각 int or null) |
| `start` | object | 시작 시점 `five_hour`·`weekly` 각각 `used_percent` 와 `resets_at` |
| `end` | object | 끝 시점 `five_hour`·`weekly` 각각 `used_percent` 와 `resets_at` |
| `duration_seconds` | number or null | 소요 시간 |
| `attempt` | int or null | 시도 번호 |
| `verdict` | str or null | 판정 |
| `block_count` | int or null | 차단 수 |
| `recommendation_count` | int or null | 권고 수 |
| `block_was_actual_defect` | bool or null | 차단이 실제 결함이었는지. 확인 전이면 null |
| `merged` | bool or null | 병합 여부 |

### 4.2 호출 기록 추가

```bash
uv run python scripts/orchestration/usage_log.py add \
  --role gate \
  --task-id task_123 \
  --field "인증과 보안" \
  --model gpt-6.3-astra \
  --effort high \
  --input-tokens 1000 \
  --cached-input-tokens 400 \
  --output-tokens 200 \
  --start-five-hour-used-percent 10.0 \
  --start-five-hour-resets-at 2026-12-27T09:00:00Z \
  --end-five-hour-used-percent 12.5 \
  --end-five-hour-resets-at 2026-12-27T09:00:00Z \
  --verdict block \
  --block-count 1 \
  --recommendation-count 2 \
  --merged no
```

- `--ledger` 로 원장 경로를 바꿀 수 있습니다.
- 모르는 칸은 생략하면 `null` 이 됩니다.
- `--block-was-actual-defect` 와 `--merged` 는 `yes`, `no`, `unset` 을 받고 `unset` 은
  `null` 입니다.
- 기록은 별도 잠금 파일로 직렬화하고, UTF-8 한 줄을 한 번에 append 한 뒤 fsync 합니다.
  동시에 여러 프로세스가 써도 줄이 섞이지 않으며 Windows 에서도 같은 방식으로
  동작합니다.

### 4.3 실제 결함 여부 나중에 적기

```bash
uv run python scripts/orchestration/usage_log.py defect \
  --recorded-at 2026-12-27T05:00:00Z \
  --actual-defect yes
```

- `--recorded-at` 또는 `--task-id` 로 대상을 찾습니다. 여러 건이 맞으면
  `--recorded-at` 으로 한 건을 지정해야 합니다.
- 원장을 임시 파일에 쓰고 `os.replace` 로 바꿔 기존 줄을 보존합니다.
- 대상을 찾지 못하거나 여러 건이면 종료 코드 2 를 돌려줍니다.

---

## 5. trial_summary: 체험 요약

```bash
uv run python scripts/orchestration/trial_summary.py
uv run python scripts/orchestration/trial_summary.py --json
uv run python scripts/orchestration/trial_summary.py --ledger path/to/ledger.jsonl
```

출력 항목:

| 항목 | 정의 |
| --- | --- |
| 판정별 건수 | `verdict` 별 기록 수. 비어 있으면 `미상` |
| 차단 수 합계 | `block_count` 가 기록된 행의 합. 모르는 행은 제외 |
| 권고 수 합계 | `recommendation_count` 가 기록된 행의 합. 모르는 행은 제외 |
| 확인된 차단 중 실제 결함 비율 | `block_was_actual_defect` 가 true/false 인 행 중 true 비율 |
| 호출당 5시간·주간 사용률 변화 | 같은 창에서 시작과 끝 사용률 차이의 평균 |
| 가장 무거웠던 작업 | `tokens.total_tokens` 최댓값. 없으면 `duration_seconds` 최댓값 |
| 경고와 차단 기준에 닿은 창 수 | 창 종류와 리셋 시각으로 묶은 창별 최고 사용률이 기준에 닿은 수. 차단이 경고보다 우선 |

- 기록이 0건이거나 분모가 0 이면 비율 대신 `자료 없음` 을 적습니다. 원장이 비어도
  오류 없이 종료 코드 0 으로 끝납니다.
- 시작과 끝의 리셋 시각이 달라 창이 중간에 리셋된 호출은 사용률 변화 계산에서 빼고
  `리셋 제외 N건` 으로 적습니다. 시작·끝 값이나 리셋 시각이 모자란 호출은
  `자료 부족 N건` 으로 따로 적습니다.
- 리셋 시각이 없으면 같은 창인지 확인할 수 없으므로 변화 계산에 넣지 않습니다.
