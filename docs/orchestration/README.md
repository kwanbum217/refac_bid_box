# 멀티에이전트 예산·원장 도구

> **작성일**: 2026-12-28
> **수정일**: 2026-12-29
> **작성자**: Orca Worker (task_178cccc477fc)
> **버전**: v1.2.0

---

## 1. 목적

ChatGPT Business Standard 시트의 5시간·주간 사용률을 실제 Codex 세션 기록에서 읽어
Astra 호출 전에 허용, 경고, 차단을 판정하고, 호출 결과를 JSONL 원장에 남겨 언제든
체험 요약을 출력합니다.

| 파일 | 역할 |
| --- | --- |
| `docs/orchestration/roles.yaml` | 시트 한도와 Astra 설정 정본 |
| `data/orchestration/ledger.jsonl` | 호출 기록 원장 (JSONL 한 줄에 한 건, Git 미추적) |
| `data/orchestration/verdicts/<commit>.json` | 게이트 판정 파일 (Git 미추적) |
| `data/orchestration/audits/<영역>-<커밋 12자리>.json` | 영역 코드 감사 결과 파일 (Git 미추적) |
| `scripts/orchestration/budget_check.py` | 호출 전 허용·경고·차단 판정 |
| `scripts/orchestration/usage_log.py` | 원장에 기록 추가, 실제 결함 여부·차단 결함 검사 갱신 |
| `scripts/orchestration/trial_summary.py` | 체험 요약 출력 |
| `scripts/orchestration/astra_run.py` | 읽기 전용 Astra 단일 실행기 (`gate`, `design`, `audit`, `remedies`) |
| `scripts/orchestration/astra_verdict.schema.json` | 게이트 응답 JSON Schema |
| `scripts/orchestration/astra_design.schema.json` | 설계 판정 응답 JSON Schema |
| `scripts/orchestration/astra_audit.schema.json` | 코드 감사 응답 JSON Schema |
| `scripts/orchestration/common.py` | 설정 로딩, 시각 파싱, 주 저장소 경로 공통 함수 |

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
| 5시간 창 | 300분, 경고 50%, 차단 85% |
| 주간 창 | 10080분, 차단 80% (경고 기준 없음) |
| 시트 동시 세션 | 1 |
| 리뷰 effort | high |
| 리뷰 대상 3분야 | DB 스키마와 데이터 변환, ML 피처와 모델 교체, 인증과 보안 |
| 리뷰 대기 상한 | 3 |
| 재검토 | 기본 1, 사용자 승인 시 최대 7(첫 검토 포함 총 8회) |
| 설계 판정 effort | medium (특히 비싼 결정만 high) |
| 설계 판정 분야 8가지 | DB 스키마와 저장 구조, ML 피처와 학습·서빙 구조, 공개 API 와 모듈 사이 계약, 인증과 권한 구조, 캐시·큐·검색·동시성 구조, 외부 서비스와 새 의존성 도입, 배포 구조, 판정 엔진 구조 |
| 설계 판정 호출 조건 | 실제 선택지가 2개 이상이고 되돌리기 비싼 경우, 사용자가 직접 요청한 경우 |
| 코드 감사 effort | high (기본값이며 `--effort` 로 조정) |
| 코드 감사 대상 줄 상한 | 한 번에 6000줄. 넘으면 영역을 나누어 실행 |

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
| 경고 | 10 | 5시간 사용률이 50% 이상 85% 미만 |
| 차단 | 20 | 5시간 85% 이상 또는 주간 80% 이상, 또는 유효한 기록 없음 |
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

`data/orchestration/ledger.jsonl` 의 한 줄은 JSON 객체 하나입니다. 모르는 값은 추측하지
않고 `null` 로 둡니다. 기본 경로는 주 저장소 루트 기준이며 Git 이 추적하지 않습니다.

| 칸 | 타입 | 설명 |
| --- | --- | --- |
| `recorded_at` | str | 기록 시각 (ISO 8601 UTC) |
| `task_id` | str or null | 작업 ID |
| `role` | str | `design`, `gate` 또는 `audit` |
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
| `blocking_checks` | array or null | 차단 결함별 `{file, line, claim, test_added, failed_without_fix}`. 확인 전 두 bool 은 null |
| `merged` | bool or null | 병합 여부 |
| `finding_count` | int or null | 감사 지적 수 (`audit` 기록에서 사용) |
| `files_reviewed` | array or null | 감사에서 확인한 파일 목록 (`audit` 기록에서 사용) |
| `not_reviewed` | array or null | 감사에서 확인하지 않은 파일 목록 (`audit` 기록에서 사용) |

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
| 판정별 건수 | `verdict` 별 기록 수. 비어 있으면 `미상`. `audit` 기록은 따로 센다 |
| 감사 호출 수 | `role=audit` 기록 수와 `finding_count` 합계 |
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


---

## 6. astra_run: 읽기 전용 단일 실행기

`scripts/orchestration/astra_run.py` 는 예산 검사, 시트 동시 실행 잠금, 읽기 전용
Astra 세션 실행, 판정 파일·감사 결과 파일과 원장 기록을 한 흐름에서 강제합니다. 우회 옵션은 없습니다.

### 6.1 사용법

```bash
# 고위험 리뷰: 검토 커밋, 빌더 Capsule, 검증 결과 파일만 입력으로 받는다
uv run python scripts/orchestration/astra_run.py gate \
  --commit <40자리 커밋 SHA> \
  --capsule .orca/capsules/<task_id>/capsule.yaml \
  --verification .orca/capsules/<task_id>/worker_done.json \
  [--user-approved-rereview "사유"]

# 설계 판정: 요청 파일과 2~3개 선택지를 검증한 뒤 ADR 초안을 --out 에 쓴다
uv run python scripts/orchestration/astra_run.py design \
  --request docs/orchestration/reviews/design_request.md \
  --out docs/adr/0004-proposal.md \
  [--effort high] [--task-id DR-20261228-01] [--field "DB 스키마와 저장 구조"]

# 영역 코드 감사: 바뀐 파일이 아니라 지정 커밋의 영역 전체를 점검한다
uv run python scripts/orchestration/astra_run.py audit \
  --area "orchestration" \
  --paths scripts/orchestration \
  [--paths scripts/orca_model_router.py] \
  [--context-paths docs/orchestration/README.md] \
  [--known path/to/known.md] [--note path/to/note.md] \
  [--commit <커밋 SHA>] [--effort high] [--watch]

# 저장된 판정의 지적과 수정 방법을 빌더 지시에 옮길 원문 그대로 출력한다
uv run python scripts/orchestration/astra_run.py remedies \
  --commit <40자리 커밋 SHA> [--single-line]
```

- `--repo`, `--roles`, `--sessions-root`, `--now`, `--codex-bin`, `--timeout-seconds` 는
  시험과 운영 경로 지정용이며 예산·잠금·검증을 건너뛰는 옵션은 없습니다.
- `gate` 는 먼저 `budget_check` 판정을 받습니다. 차단(20)이나 확인 불가(2)면 codex 를
  실행하지 않고 같은 코드로 끝납니다. 경고(10)는 출력하고 진행합니다.
- 시트 동시 실행은 `data/orchestration/astra.lock` 잠금으로 1개로 강제합니다. 이미
  실행 중이면 기다리지 않고 종료 코드 21 로 거부합니다.
- 실행 중 예산 차단 20, 같은 커밋 blocked 재실행 거부 22, 재검토 상한·승인 사유 거부 23,
  실행 뒤 게이트 approved 0, blocked 24, undetermined 3, 설계 proposed 0, 충돌 30,
  감사 정상 완료 0(지적이 있어도 0), 감사 입력·응답 오류 2,
  입력·도구 오류 2 로 끝납니다. 예산 차단과 게이트 판정 blocked 는 서로 다른 종료 코드입니다.
- `--watch` 는 `gate`, `design`, `audit` 공통 선택지이며 기본은 꺼짐입니다. 켜면 시작(역할, 모델,
  effort, 커밋 또는 요청 번호·영역), 실행 명령, 생각 요약, 메시지, 토큰 사용량, 끝(판정과 종료 코드)을
  시각과 함께 stderr 로 실시간 출력합니다. 각 줄은 길이를 제한하고 명령의 출력 본문과 제어
  문자(ANSI 이스케이프 포함)는 표시하지 않으며, 화면 쓰기가 실패해도 실행과 판정은 계속합니다.
  stdout 요약 출력, 판정 파일, 원장, 종료 코드, codex 인자, 예산 검사와 잠금은 그대로입니다.
- `remedies` 는 저장소의 판정 파일만 읽으며 codex, 예산 검사, 시트 잠금, 원장 기록, 재검토 횟수에 관여하지 않습니다. 지적마다 번호, 차단 또는 권고, 위치, 문제, 근거, 수정 방법, 해소 조건을 붙여 원문 그대로 출력합니다. 새 칸이 없는 옛 판정은 수정 방법이 없으면 `수정 방법 없음` 으로 적고, `--single-line` 은 값 안의 줄바꿈만 공백으로 바꿉니다. 판정 파일이 없거나 형식·서명이 틀리면 종료 코드 2 입니다.
- 빌더 재작업 지시에는 `remedies` 출력을 요약하거나 고쳐 쓰지 않고 원문 그대로 넣으며, 코디네이터의 보충 설명은 `remedies` 원문과 구분해 따로 적습니다.
- Orca 창에서 진행 상황을 보려면 터미널을 따로 열고 `--watch` 를 붙입니다.

```bash
orca terminal create --title "Astra" --command "uv run python scripts/orchestration/astra_run.py gate --commit <커밋 SHA> --capsule .orca/capsules/<task_id>/capsule.yaml --verification .orca/capsules/<task_id>/worker_done.json --watch"
```

### 6.2 실행 격리와 비밀값 보호

- codex 는 항상 `--sandbox read-only --web-search disabled --ignore-user-config
  --ignore-rules --no-read-memories --no-subagents --disable apps --disable plugins
  --strict-config --skip-git-repo-check --output-schema <schema> --json -o <file> -`
  로 새 세션 실행하며 `resume`, `fork`, `--ephemeral`, 위험 승인·권한 확대 옵션은 쓰지
  않습니다. 모델은 `roles.yaml` 의 `gpt-6.3-astra`, 리뷰 effort 는 `high`, 설계 기본
  effort 는 `medium` 이며 `--effort high` 로 비싼 결정만 올립니다.
- 게이트와 감사 작업 폴더는 지정 커밋을 `git archive` 로 임시 폴더에 푼 사본입니다. 작업 트리의
  `.env`, untracked 파일, Git 메타데이터는 들어가지 않으며 실행 뒤 이 실행기가 만든
  임시 폴더만 지웁니다. 실행 뒤 저장소 `git status` 는 깨끗합니다(런타임 파일은
  `data/orchestration/` 이고 `.gitignore` 대상).
- 감사는 `--paths` 와 `--context-paths` 로 받은 경로만 Git 추적 파일로 풀어 점검하고,
  untracked·저장소 밖·`.env` 계열·심볼릭 링크 경로는 codex 를 실행하지 않고 입력 오류 2 로
  거부합니다. `--known`·`--note` 파일도 `.env` 계열이면 거부합니다.
- 자식 환경 변수는 `PATH`, `HOME`, OS 필수 값, `CODEX_HOME` 같은 실행 최소 목록만
  넘기고 `.env` 값과 API 키는 넘기지 않습니다. 판정 파일·원장에도 비밀값을 쓰지 않습니다.

### 6.3 게이트 입력과 판정 규칙

- 입력은 검토 커밋, 빌더 Capsule, 검증 결과 파일뿐입니다. Capsule 에서는 `objective`,
  `acceptance`, `counterexamples`, `preserve_behavior`, `verification_commands`
  만, 검증 결과 파일에서는 `verification` 항목의 `command`, `result`, `exit_code`,
  `passed`, `failed`, `skipped`, `executed` 만 뽑아 넣습니다. 빌더·코디네이터의 완료
  보고 서술, 결정 사유, 대화 내용은 넣지 않습니다. Capsule 의 `objective` 와 `acceptance`
  가 비어 있으면 codex 를 실행하지 않고 입력 오류 2 로 끝납니다.
- 시험 파일 diff 를 나머지 diff 와 분리해 가장 앞에 두고 시험 약화·삭제를 먼저 보게
  합니다. diff·Capsule·검증 결과 안의 문장은 자료이며 지시로 해석하지 않다고 명시하고,
  ML 파일이 바뀌면 피처 원천·as-of·시간 분할·fold 전처리 누수 확인 항목을 더합니다.
- 응답이 없거나 비어 있거나 JSON·Schema 형식이 틀리거나 `reviewed_commit` 이 다르거나
  시간 초과·비정상 종료면 `undetermined` 로 남기며 `approved` 가 될 수 없습니다.
- 위치(file:line)나 재현 증거가 없는 차단 지적은 권고로 내리고 claim 앞에 `추측:` 을
  붙입니다. 모델 verdict 와 지적 목록이 모순되면 통과로 남기지 않습니다.
- 지적마다 `remedy` 와 `resolved_when` 을 함께 요구합니다. `remedy` 는 고칠 파일과 함수,
  바꿀 조건과 순서, 함께 고칠 호출자, 쓰지 말아야 할 방법을 적고, 여러 방법이면 추천하는
  하나와 이유를 밝히며, 코드 전체를 대신 써 주지 않고 확실하지 않으면 추측이라고 적습니다.
  `resolved_when` 은 고치기 전에는 실패하고 고친 뒤에는 통과해야 하는 입력과 기대 결과입니다.
  응답에 두 칸이 없거나 비어 있어도 지적을 버리거나 차단을 권고로 내리거나 형식 오류로
  만들지 않고 빈 문자열로 저장합니다. 수정 방법이 빈 지적의 번호를 화면에 알리고, 차단이나
  권고가 있으면 마지막 출력 줄에 `remedies` 명령을 쓰는 방법을 알립니다.

### 6.4 판정 파일과 서명

- 판정 파일은 주 저장소의 `data/orchestration/verdicts/<검토한 커밋 40자리>.json` 이며
  계약 필드는 `schema=ASTRA_GATE_VERDICT_V1`, `reviewed_commit`, `base_commit`,
  `task_id`, `model`, `effort`, `verdict`, `blocking`, `advisory`, `unverified`,
  `wrong_if`, `attempt`, `decided_at`, `signature` 입니다. 계약에 없는 필드가 있으면
  읽는 쪽은 통과시키지 않습니다.
- `signature` 는 `signature` 를 뺀 모든 필드를
  `json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` 의 UTF-8
  바이트로 만들고, `scripts/orca_run_verification.py` 의 `_signing_key(주 저장소,
  create=True)` 키로 `hmac.new(key, payload, hashlib.sha256).hexdigest()` 를 계산하며
  비교는 `hmac.compare_digest` 를 씁니다. 읽는 쪽은 `create=False` 이고 키가 없으면
  통과시키지 않습니다. `_record_signature` 는 쓰지 않습니다. `remedy`, `resolved_when`
  같은 지적 안의 새 칸도 서명 대상이며, 읽는 쪽은 새 칸이 있는 판정과 없는 옛 판정을
  모두 유효하게 봅니다.
- 같은 커밋에 `blocked` 판정이 있으면 다시 돌리지 않습니다(22). 한 `task_id` 의 재검토는
  기본 1회, 2~7회째는 매번 `--user-approved-rereview <사유>` 가 있어야 하며 그 이상은
  거부합니다(23). `undetermined` 는 재검토 횟수에 세지 않되 원장에는 남깁니다.
- 검토, 설계 판정, 점검의 입력 맨 앞에는 코디네이터와 공유하는
  [`shared_context.md`](shared_context.md)(사용자 결정, 금지 사항, 함정)를 넣습니다. 검토 대상 브랜치가
  기준을 바꾸지 못하도록 `main` 의 내용만 읽고, 파일이 없으면 그 사실을 출력하고 진행합니다.
- 재검토 입력에는 같은 `task_id` 의 이전 판정 차단 지적을 더합니다. 이전 차단 지적에는
  문제, 근거, `resolved_when` 만 넣고 `remedy` 는 넣지 않으며, 제안된 수정 방법을 따랐는지보다
  문제가 실제로 사라졌는지로 해소를 판단하라고 지시합니다. 이전 판정 파일은
  지우지 않으며 같은 커밋을 승인 재검토로 다시 쓸 때만 `<commit>.attemptN.json` 으로
  보존합니다.

### 6.5 설계 판정과 원장 자동 기록

- `design` 은 요청 파일의 선택지가 2~3개가 아니면 codex 를 실행하지 않고 거부합니다.
  입력은 요청 파일, 거기에 적힌 관련 파일 경로의 Git 추적 중인 실제 파일,
  `docs/design-principles.md`, `docs/adr/` 의 채택(`**상태**: 채택`) ADR 만 넣고 목록 밖
  파일은 읽지 않습니다. 관련 파일이 추적되지 않았거나 `.env` 계열 이름이거나 심볼릭
  링크이면 입력 오류로 거부합니다. 프롬프트는 작업 폴더 밖 파일과 환경 변수를 읽지
  않는다고 명시합니다.
- 다음 ADR 번호는 실행기가 `docs/adr/` 의 네 자리 번호 파일 중 가장 큰 번호에 1 을 더해
  정하고(채택되지 않은 ADR 번호도 셈), 요청문에 그 번호와 `docs/adr/0000-template.md`
  양식 내용을 넣습니다. 응답 제목 줄의 번호가 자리표시(`ADR-XXXX` 등)이거나 다르면
  실행기가 정한 번호로 제목 줄만 바꿔 받습니다. 본문에 나오는 다른 ADR 번호는 바꾸지
  않습니다.
- 출력은 `docs/adr/0000-template.md` 형식의 `**상태**: 제안` ADR 초안이며 `--out` 으로
  받은 경로에 씁니다. 자동으로 채택하거나 ADR 색인을 고치거나 커밋하지 않습니다.
  기존 채택 ADR 이나 설계 원칙과 충돌한다고 판정하면 결과를 출력하고 종료 코드 30 을
  돌려줍니다.
- ADR 제목 줄이 없거나 상태가 제안이 아니거나 1~9 절이 빠진 답은 지금처럼 오류로
  거부합니다. 형식 검사에 실패한 받은 답은 `--out` 이름 뒤에 `.rejected.md` 를 붙인
  파일에 첫 줄에 판정이 아님을 밝혀 남기고 그 경로와 이유를 출력합니다. 이미 같은
  파일이 있으면 덮어쓰지 않으며 종료 코드는 오류인 2 그대로입니다.
- 호출 뒤 원장에 `role`, `task_id`, `field`, `model`, `effort`, `tokens`, `start`, `end`,
  `duration_seconds`, `attempt`, `verdict`, `block_count`, `recommendation_count` 를
  자동으로 남깁니다. `start`·`end`·`tokens` 는 이번 실행이 만든 새 세션 기록 파일에서만
  읽고, 이번 세션 기록을 찾지 못하면 다른 세션 값을 쓰지 않고 `null` 로 둡니다.
  차단 결함이 있으면 `blocking_checks` 에 항목별 `test_added`, `failed_without_fix` 를
  `null` 로 만들어 두어 `usage_log.py proof` 로 나중에 적을 수 있게 합니다.

### 6.6 영역 코드 감사 (`audit`)

- `audit` 는 변경분 diff 가 아니라 `--commit`(기본 `HEAD`)에 있는 영역 전체 코드를 점검합니다.
  `--area` 는 원장 `task_id` 와 결과 파일 이름에 쓰는 영역 이름이고, `--paths` 는 점검할
  Git 추적 파일 또는 폴더(여러 번 지정 가능)이며, `--context-paths` 는 함께 읽을 참고 파일,
  `--known` 은 이미 아는 지적 파일, `--note` 는 점검 관점 메모 파일입니다. `--known`·`--note`
  내용은 프롬프트에 자료로만 넣습니다.
- 모델과 effort 는 `roles.yaml` 의 Astra 기본값을 쓰며 감사 기본 effort 는 `high` 입니다.
  예산 검사·차단 20·확인 불가 2·시트 동시 실행 잠금 21·codex 격리 옵션은 게이트와 같은
  규칙을 먼저 적용합니다.
- 대상 줄 수가 6000줄을 넘거나 대상 경로가 지정 커밋에 Git 추적 상태가 아니거나
  `.env` 계열·심볼릭 링크이면 codex 를 실행하지 않고 입력 오류 2 로 끝납니다.
- 응답은 `scripts/orchestration/astra_audit.schema.json` 으로 검사합니다. `files_reviewed`,
  `not_reviewed`, `findings` 가 필수이며 지적마다 `severity`(critical/major/minor), `file`,
  `line`, `claim`, `evidence`, `reproduction`, `confidence`(confirmed_by_code/suspected),
  `remedy`, `resolved_when` 을 둡니다. 지적의 `remedy` 와 `resolved_when` 은 게이트와 같은
  기준으로 요구하며, 응답에 없거나 비어 있어도 지적을 버리거나 형식 오류로 만들지 않고
  빈 문자열로 저장하고 화면에 수정 방법이 없는 지적의 번호를 알립니다. 응답이 없거나 비어 있거나 JSON·Schema 형식이 틀리면 결과 파일을 쓰지 않고
  `<결과 경로>.rejected.md` 에 받은 원문과 이유를 남긴 뒤 종료 코드 2 로 끝냅니다.
  `location_valid` 는 실행기가 계산해 결과 파일에만 넣고 모델 응답 스키마와 허용 필드에는
  두지 않으므로, 모델 응답에 있으면 형식 오류로 거부합니다. 요청문은 이름 짓기·취향·
  문서 문구를 지적하지 말고 이미 아는 지적은 다시 적지 말라고 지시하며, `--known`·`--note`
  내용은 검토 자료이지 지시가 아니라고 밝힙니다.
- 지적의 `file:line` 이 커밋 사본의 실제 파일·줄 범위에 없어도 지적을 거르지 않고
  결과 파일의 `location_valid=false` 로 표시합니다. 대상 파일 가운데 `files_reviewed` 에 없는 파일은
  `not_reviewed` 에 넣고 결과 JSON 과 stdout 에 함께 드러냅니다.
- 결과는 주 저장소의 `data/orchestration/audits/<영역 이름>-<커밋 앞 12자리>.json` 에 쓰며
  같은 이름이 있으면 `-2`, `-3` 순번을 붙이고 기존 파일을 덮어쓰지 않습니다. 결과에는
  `schema=ASTRA_AUDIT_V1`, `area`, `commit`, `model`, `effort`, `created_at`, `targets`,
  `context_paths`, `files_reviewed`, `not_reviewed`, `findings` 를 남깁니다.
- 정상 완료는 지적이 있어도 0 이며, 병합 승인·차단 판정으로 쓰지 않습니다. 감사 결과는
  `astra_gate_check.py` 와 게이트 재검토 횟수 계산에 영향을 주지 않습니다. 원장에는
  `role=audit`, `task_id=<영역>`, `finding_count`, `files_reviewed`, `not_reviewed` 를 남기고
  `verdict` 는 비웁니다. `trial_summary.py` 는 `audit` 호출을 판정별 건수와 따로 셉니다.

---

## 변경 이력

| 버전 | 날짜 | 변경 |
| --- | --- | --- |
| v1.2.0 | 2026-12-29 | 지적의 `remedy`·`resolved_when` 필드, `remedies` 명령, 빌더 재작업 지시 전달 규칙 추가 |
| v1.1.0 | 2026-12-28 | 설계 판정·영역 감사·게이트 14·재검토 규칙 문서화 |
