# Orca Task Capsule v2 및 보고 계약 규약

> **작성일**: 2026-08-15
> **수정일**: 2026-12-23
> **버전**: v2.1.0
> **상태**: 확정 정본
> **대상**: Orca 코디네이터, 빌더 워커, 리뷰어 워커, 감사 에이전트
> **상위 설계**: [`orca_coordinator_token_optimization_v2.md`](orca_coordinator_token_optimization_v2.md)
> **관련 문서**: [`orca_orchestration_playbook.md`](orca_orchestration_playbook.md), [`agent_worker_launch_reference.md`](agent_worker_launch_reference.md), [`../../.agents/skills/orca-section-coordination/SKILL.md`](../../.agents/skills/orca-section-coordination/SKILL.md)

---

## 1. 개요 및 목적

Orca Task Capsule v2는 다중 에이전트 협업 환경에서 코디네이터의 컨텍스트 예산을 극대화하고 워커 모델의 불필요한 탐색을 제거하기 위해 정의된 **자족적 실행 계약(Self-Contained Execution Contract)**입니다.

과거 체계에서는 워커가 시작 시 저장소 전역 문서(`README.md`, `SKILLS.md`, `REFACTORING_DESIGN.md`)를 중복 정독하면서 토큰 낭비, TPM 초과, 오래된 baseline 수치로 인한 컨텍스트 오염이 발생했습니다. v2에서는 코디네이터가 작업에 필요한 모든 문맥을 사전에 압축하여 Task Capsule 형태로 워커에 주입하고, 워커는 좁은 실행 범위 내에서 작업을 완수합니다.

### 1.1 핵심 원칙

| 원칙 | 내용 |
| --- | --- |
| **자족적 캡슐 (Self-Contained)** | 워커는 Task Capsule과 지정된 `allowed_read_files`만으로 작업을 완수할 수 있어야 합니다. |
| **기본 거부 탐색 (Deny-by-Default Search)** | 저장소 전체 grep/탐색은 기본 금지되며, `search_scope`에 명시된 경로로 제한됩니다. |
| **컴팩트 보고 (Compact Outcome Index)** | `worker_done` 및 `review_done`은 수천 줄의 로그나 diff를 포함하지 않고 정형화된 JSON 요약만 전달합니다. |
| **수명주기 명령과 아티팩트 분리** | 상세 분석 문서는 파일 아티팩트로 보존하되, Orca 수명주기 완료 통보는 반드시 `orca orchestration send --type worker_done` 명령으로 수행합니다. |
| **3단계 검증 (3-Tier Verification)** | 기계적 결정론 검증 -> 리뷰어 워커 검증 -> 코디네이터 핵심 diff 검토 순으로 검증을 진행합니다. |

---

## 2. Task Capsule v2 스키마 사양

Task Capsule v2는 언어 중립적인 YAML 포맷을 사용하며, 코디네이터가 워커를 Dispatch할 때 전달합니다. 템플릿 파일은 [`.agents/templates/task_capsule_v2.yaml`](../../.agents/templates/task_capsule_v2.yaml)에 위치합니다.

### 2.1 표준 YAML 스키마

```yaml
schema: ORCA_TASK_CAPSULE_V2
version: "2.0.0"
mode: worker # worker | reviewer | investigator | benchmarker
run_id: "<run_id>"
task_id: "<task_id>"
role: "builder" # builder | investigator | reviewer | benchmarker | documenter
time_budget_minutes: 40 # 양의 정수. 생략 시 빌더·조사 40, 리뷰어 25

objective: >
  한 문단으로 명확하고 측정 가능한 작업 완료 상태를 정의합니다.

why_now: >
  현재 이 작업이 필요한 이유와 선행/후속 맥락을 1~3문장으로 기술합니다.

# 빌더 Intent 필수 칸입니다(2.12 절). 빠지거나 자리표시 문장뿐이면 create 가 거부합니다.
cause: >
  지금 동작이 잘못된 원인을 사실로 적습니다. 구현 방법은 적지 않습니다.

preserve_behavior:
  - "이번 변경으로 깨지면 안 되는 기존 동작을 적습니다."

constraints:
  - constraint: "지켜야 하는 제약을 적습니다."
    reason: "그 제약이 필요한 이유를 적습니다."

suggestions:
  - "참고 제안은 빌더가 따르지 않아도 됩니다. 다르게 구현하면 보고서 notes 에 이유를 적습니다."

tdd: unspecified # required | exempt(<사유>) | unspecified (2.3 절)
industry_scope: "core4" # core4 | all(<사유>) | other(<사용자 승인 근거>) (AGENTS.md 1장)

ground_truth:
  - fact: "확정된 운영 지표 또는 아키텍처 사실"
    evidence: "docs/context/CURRENT_STATE.md"
    recheck: false

# 공통 규칙 중 작성자가 이유와 함께 빼기로 밝힌 규칙만 옮겨집니다(2.12 절).
exclude_common_rules: []
  # - rule: main_merge
  #   reason: "이 브랜치는 리뷰 전용이라 main 에 합치지 않는다."

allowed_read_files:
  - "src/..."
  - "tests/..."

allowed_write_files:
  - "src/..."
  - "tests/..."

search_scope:
  mode: deny_by_default # deny_by_default | allowed_globs
  allowed_globs: []

forbidden:
  - "README.md 전체 재독 금지"
  - "SKILLS.md 전체 재독 금지"
  - "docs/design/REFACTORING_DESIGN.md 전체 재독 금지"
  - "DB 스키마 및 원본 데이터 변경 금지"
  - "main 브랜치 직접 수정 및 커밋 금지"
  - "Pull Request 생성 금지"
  - "패키지 관리자 교체 금지 (프런트엔드는 npm 을 쓴다. pnpm, yarn 실행 및 잠금 파일 생성 금지)"

shared_resources:
  - resource: docker # docker | db | serving_model_root | features_py | main_merge
    ownership: none # exclusive | read_only | none

required_change:
  - "요구되는 구체적 코드 또는 문서 변경 사항 1"
  - "요구되는 구체적 코드 또는 문서 변경 사항 2"

acceptance:
  - "구체적 완료 조건 및 기능/성능 만족 기준"

verification_commands:
  - "uv run pytest tests/ -q"
  - "python3 scripts/validate_agent_rules.py --quiet"

artifact_paths:
  - "docs/analysis/<task_name>.md"

escalate_when:
  - "allowed_write_files 범위를 벗어난 파일 수정이 필요한 경우"
  - "ground_truth와 실제 코드/동작이 충돌하는 경우"
  - "새로운 외부 패키지/의존성 추가가 필요한 경우"
  - "DB 스키마 변경 또는 데이터 삭제가 필요한 경우"
  - "공유 자원의 동시 점유 충돌이 발생한 경우"
  - "테스트 실패 원인이 Task 범위 밖의 레거시 결함인 경우"

return_contract: ORCA_WORKER_DONE_V2 # ORCA_WORKER_DONE_V2 | ORCA_REVIEW_DONE_V2
```

### 2.2 필드별 정의 및 제약 사항

| 필드명 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `schema` | string | 예 | 반드시 `ORCA_TASK_CAPSULE_V2` |
| `version` | string | 예 | 스키마 버전 (`2.0.0`) |
| `mode` | enum | 예 | `worker`, `reviewer`, `investigator`, `benchmarker` |
| `run_id` | string | 예 | 바인딩된 Orca Run ID |
| `task_id` | string | 예 | 할당된 Orca Task ID |
| `role` | string | 예 | 담당 역할명 (예: `builder`, `reviewer`, `investigator`) |
| `time_budget_minutes` | int | 선택 | 과업 시간 예산(분). 양의 정수만 허용하며 잘못된 값은 `create` 가 거부합니다. 생략 시 빌더·조사 40, 리뷰어 25 입니다. 키가 없는 기존 Capsule 은 예산 없음으로 보고 그대로 동작합니다 |
| `review_target_task_id` | string | 조건부 | 리뷰 Capsule 에서 원 빌더 Task ID. `role: reviewer` Intent 의 `target_task` 계열 필드나 `deps` 로부터 `create`·`expand` 가 자동 기록합니다. 리뷰 회차 상한(게이트 12, `create` 거부 판정)의 기준입니다 (2.4 절) |
| `objective` | string | 예 | 작업의 최종 완료 상태를 기술한 단일 문단 |
| `why_now` | string | 예 | 작업 착수 이유 및 상위 의존성 맥락 (1~3문장) |
| `cause` | string | 예(빌더) | 지금 동작이 잘못된 원인. 구현 방법이 아니라 사실을 적습니다. 새 빌더 Intent 에서 비었거나 자리표시 문장뿐이면 `create` 가 종료 코드 2로 거부합니다 (2.12 절) |
| `preserve_behavior` | list[string] | 예(빌더) | 이번 변경으로 깨지면 안 되는 기존 동작. 새 빌더 Intent 에서 비었거나 자리표시 문장뿐이면 `create` 가 거부합니다 (2.12 절) |
| `counterexamples` | list[string] | 예(운영 빌더) | 하면 안 되는 결과나 경계 사례. 해당이 없으면 `none(<이유>)`. `.orca/intents/` 의 빌더 Intent 에서 비었거나 이유가 없으면 `create`·`expand` 가 종료 코드 2로 거부합니다 (2.12 절) |
| `design_decisions` | list[string] | 조건부 | `risk: high` 운영 빌더 Intent 필수. 착수 전에 사용자와 정한 설계 결정, 물을 것이 없었으면 `none(<이유>)` (2.12 절) |
| `constraints` | list[object] | 조건부 | `constraint` 와 `reason` 을 가진 제약 목록. 이유가 비었거나 자리표시 문장뿐인 제약은 `create` 가 거부합니다. 제약이 없으면 `constraints: []` 로 적습니다 (2.12 절) |
| `suggestions` | list[string] | 선택 | 구현 방법에 대한 참고 제안. 빌더는 따르지 않아도 되며 다르게 구현하면 보고서 `notes` 에 이유를 적습니다 (2.12 절) |
| `exclude_common_rules` | list[object] | 선택 | 작성자가 이유와 함께 뺄 공통 규칙 목록. 각 항목은 `rule`(규칙 id)과 비어 있지 않은 `reason` 을 가지며, 이유가 없거나 모르는 규칙이면 `create`·`expand` 가 종료 코드 2로 거부합니다. 명시한 규칙만 빠지고 자유 문장의 우연한 표현은 규칙을 빼지 않으며 경고만 냅니다. 빠진 규칙과 이유는 등록 출력과 Capsule 의 같은 이름 칸에 보입니다 (2.12 절) |
| `tdd` | enum | 선택 | TDD 증명 요구. `required`, `exempt(<사유>)`, `unspecified` (2.3 절) |
| `ground_truth` | list[object] | 예 | 이미 검증된 불변 사실 목록. `recheck: false` 명시로 재조사 방지 |
| `allowed_read_files` | list[string] | 예 | 워커가 읽을 수 있는 파일 또는 경로 glob 목록 |
| `allowed_write_files` | list[string] | 예 | 워커가 생성/수정할 수 있는 파일 목록 (최소 범위 격리) |
| `required_write_files` | list[string] | 선택 | Intent 의 scope 에서 도출되는 필수 쓰기 파일 목록. `allowed_write_files` 의 부분집합이어야 함 |
| `search_scope` | object | 예 | `mode: deny_by_default` 기본 적용. 허용 glob 외 전역 탐색 차단 |
| `forbidden` | list[string] | 예 | 절대 금지 항목 (전역 문서 재독, DB 변경, main 직접 수정 등) |
| `shared_resources` | list[object] | 예 | Docker, DB, 서빙 모델 루트 등 공유 자원의 소유권 수준 |
| `required_change` | list[string] | 예 | 구체적으로 수행해야 하는 변경 항목 목록 |
| `acceptance` | list[string] | 예 | 객관적으로 검증 가능한 완료 판정 기준 |
| `verification_commands` | list[string] | 예 | 워커가 로컬에서 실행하고 통과해야 하는 검증 명령어. Level 1 게이트 3 이 그대로 실행하므로 허용 목록(`uv run pytest ...`, `python3 scripts/impacted_tests.py --base main --run`, `npm ci`, `npm run <script>`, `docker build`, `docker compose config`, `uv run actionlint`)만 쓸 수 있고, 변경이 요구하는 검증 능력을 전부 덮어야 합니다. 빌더의 기본 pytest 검증은 변경 영향 시험 명령이며, `risk: high` 또는 쓰기 범위의 바닥 등급이 `core` 인 과업(DB 마이그레이션, `src/ml`, 판정 규칙)은 전량 pytest 를 기본으로 씁니다. 전량 시험은 병합 결과 트리에서 한 번만 실행합니다 |
| `artifact_paths` | list[string] | 선택 | 생성될 상세 보고서/벤치마크 데이터 파일 경로 |
| `escalate_when` | list[string] | 예 | 자의적 판단 대신 코디네이터에게 에스컬레이션해야 하는 조건 |
| `return_contract` | enum | 예 | 반환 보고 형식 (`ORCA_WORKER_DONE_V2` 또는 `ORCA_REVIEW_DONE_V2`) |

### 2.3 tdd 항목 (시험 증명 요구)

Intent 의 `tdd` 값은 Capsule 확장 시 `tdd` 필드로 옮겨집니다. 허용 값은 두 형태뿐이며
키를 쓰지 않으면 `unspecified` 로 남습니다.

| 값 | Capsule 결과 |
| --- | --- |
| `required` | `tdd: required`. 빌더 사실 1줄과 `review_checklist` 의 `test_proves_change` 항목을 자동으로 붙입니다 |
| `exempt(<사유>)` | `tdd: exempt(<사유>)`. 사유를 Capsule 에 그대로 기록하고 아무것도 붙이지 않습니다 |
| 키 없음 | `tdd: unspecified`. 아무것도 붙이지 않습니다 (하위 호환) |
| 그 밖의 값, 빈 사유 | `expand` 가 종료 코드 2 로 거부합니다 |

`tdd: required` 는 구현을 바꾸는 `builder` Task 의 요구입니다. `reviewer`, `investigator`
역할 Intent 에 `required` 가 오면 같은 방식으로 거부합니다.

#### 2.3.1 required 가 자동으로 붙이는 것

| 위치 | 내용 |
| --- | --- |
| `ground_truth` | 새·수정 시험은 기준(base) 코드에서 단언 실패로 떨어지고 브랜치 코드에서 통과해야 한다는 사실. 게이트 11 이 `git archive` 로 푼 기준 트리에서 확인한다는 점과, 시험 파일 맨 위의 새 심볼 직접 import 는 `collection_only` 가 되어 증명으로 세지 않는다는 점을 포함합니다 |
| `review_checklist` | `id: test_proves_change`, `defect_when: yes`, 게이트 11 `raw_data` 의 `verdict` 와 기준 `failed` 수를 보라는 `how`. 같은 `id` 가 이미 있으면 중복으로 붙이지 않습니다 |

리뷰 Capsule 의 체크리스트 `id` 가 빌더 Capsule 과 같아야 Level 1 게이트 5 가
통과하므로, 리뷰 Intent 작성자는 이 항목을 그대로 옮겨 적습니다.

#### 2.3.2 exempt 대상 (문서 서술, 코드로 강제하지 않음)

| 대상 | 면제 근거 |
| --- | --- |
| 리팩터링 | 동작 불변. 기준 코드에서 실패할 단언이 없습니다 |
| 문서 | 실행 코드가 없습니다 |
| CSS | 계산 스타일 대조로 검증합니다 |
| DB 마이그레이션 | G1 게이트가 스키마·행 수 보존을 판정합니다 |
| 성능 | 측정 보고서가 판정 근거입니다 |
| 조사 Task | 산출물이 코드가 아닙니다 |

게이트 11 의 `verdict` 8종(`proven`, `not_proven`, `collection_only`, `branch_failed`,
`no_tests`, `exempt`, `exempt_declared`, `error`)과 차단 판정표는
[`../analysis/tdd_gate11_baseline_20261124.md`](../analysis/tdd_gate11_baseline_20261124.md)
10 절에 있습니다. 게이트 11 은 차단 모드이며 `proven` 만 병합을 통과시킵니다.

#### 2.3.3 차단 판정표

| verdict | 조건 | status | required |
| --- | --- | --- | --- |
| `proven` | 기준 코드에서 단언 실패, 브랜치에서 전부 통과 | `pass` | `True` |
| `not_proven` | 기준 코드에서도 전부 통과 | `fail` | `True` |
| `collection_only` | 기준 코드에서 수집·import 오류만 발생 | `fail` | `True` |
| `branch_failed` | 브랜치에서 단언 실패 또는 오류 발생 | `fail` | `True` |
| `error` | git·pytest·junit 파싱 등 도구 오류 | `fail` | `True` |
| `no_tests` | `src/` 변경이 있는데 대상 시험 파일 0개 | `fail` | `True` |
| `exempt` | 면제 type 커밋만 있고 `src/` 변경 없음, 또는 `src/` 변경 없이 대상 시험 0개 | `skipped` | `False` |
| `exempt_declared` | Capsule 의 `tdd: exempt(<사유>)` 선언 | `skipped` | `False` |

`fail` 은 `--strict` 병합 판정을 막고 통과 증거도 기록하지 않습니다. `src/` 변경이
없는 커밋은 대상 시험이 없어도 면제되지만, `src/` 변경이 있으면 커밋 type 과 무관하게
대상 시험이 필요합니다.

#### 2.3.4 exempt 선언 방법

시험 증명을 낼 수 없는 Task 는 Intent 의 `tdd` 에 사유를 적어 Capsule 에 남깁니다.

```yaml
tdd: exempt(동작 불변 리팩터링이라 기준 코드에서 실패할 단언이 없다)
```

게이트 11 은 사유를 summary 와 `raw_data["tdd_reason"]` 에 기록하고 병합을 막지
않습니다. 사유가 비었거나 형식이 다르면 `unspecified` 로 보아 `required` 와 같은
차단 판정을 받습니다.

#### 2.3.5 시험 작성 지침

| 지침 | 이유 |
| --- | --- |
| 공개 진입점(라우트, 기존 서비스 함수, CLI)으로 동작을 시험합니다 | 기준 코드에도 있는 경로라야 기준 트리에서 단언까지 도달합니다 |
| 새 함수·클래스를 시험 파일 맨 위에서 직접 import 하지 않습니다 | 기준 코드에 심볼이 없어 수집 단계에서 멈추고 `collection_only` 가 됩니다 |
| 새 심볼 import 는 시험 함수 안에서 합니다 | 수집은 통과하고 단언에서 실패하므로 증명으로 인정됩니다 |
| 시험은 바뀐 동작을 단언합니다 | 기준 코드에서도 통과하면 `not_proven` 입니다 |

---

### 2.2.1 시간 예산과 재작업 고정 문구

- Intent 와 Capsule 상단 메타의 `time_budget_minutes` 로 과업별 시간 예산을 정합니다. `exit code` 계산에는 쓰지 않습니다. 예산을 넘기면 워커는 현황을 보고하고 계속 진행하며, `scripts/orca_worker_watch.py` 는 워크트리별 Capsule 예산과 Dispatch 시작 시각을 읽어 경과 초과를 참고 표시합니다. 비감독 Dispatch 는 저장소 루트 `.orca` 의 Dispatch 영수증을, `orca orchestration worker-start` 로 띄운 감독 워커는 감시 대상 워크트리의 `.orca/capsules/<task_id>/capsule.yaml`(`task_` 뒤 12자리 16진수 폴더에 `time_budget_minutes` 키가 있는 Capsule)에서 과업 번호와 예산을 찾고 `orca orchestration dispatch-show --task <task_id> --json` 의 UTC `dispatched_at` 을 읽습니다. `worker-list --json` 의 진행 중 워커도 같은 워크트리에 있으면 과업 번호를 보태며, 같은 워크트리에 둘 다 있으면 더 최근 시작을 씁니다. Orca 조회 실패·시간 초과·형식 변화에서는 예산 표시만 생략하며 감시 결과와 종료 코드는 바꾸지 않습니다. 초과는 차단(`blocked`)이나 종료 코드 1의 조건이 아닙니다.
- `create_rework_capsule` 은 반려 사유로 표시하지 않은 요구가 그대로 남고 합격 기준 목록이 이전 시도와 동일하다는 고정 사실을 재작업 Capsule `ground_truth` 에 항상 한 번 붙입니다. 재작업은 `acceptance` 목록을 바꾸지 않습니다.

## 2.9 Capsule 배치 규약 (필수)

**Capsule 파일을 여러 Task 가 공유하는 디렉터리에 두지 마십시오.** 2026-08-15 T6
실행 검증에서 워커가 자기 Capsule 과 함께 **다른 Task 의 사양과 런처를 읽은** 사례가
확인됐습니다. 근거는
[`orca_v2_runtime_smoke_20260815.md`](orca_v2_runtime_smoke_20260815.md) V.3.1 입니다.

원인은 워커의 일탈이 아니라 코디네이터의 배치였습니다.

| 원인 | 내용 |
| --- | --- |
| Capsule 경로가 허용 목록에 없음 | 워커는 자기 계약을 읽기 위해 반드시 `allowed_read_files` 밖으로 나가야 했습니다 |
| 그 경로가 공유 디렉터리 | 다른 Task 의 사양·런처가 이웃에 있었고 막을 장치가 없었습니다 |
| `search_scope: deny_by_default` 의 사각 | 저장소 검색을 겨냥한 설정이며 외부 디렉터리를 덮지 않습니다 |

### 2.9.1 규칙

1. **Task 하나당 디렉터리 하나**를 씁니다. 다른 Task 의 파일이 같은 디렉터리에
   있으면 안 됩니다.

   ```text
   <scratch>/<task_id>/capsule.yaml       권장
   <worktree>/.orca/capsule.yaml          권장
   <scratch>/capsule_<이름>.yaml           금지 (이웃 노출)
   ```

2. **`allowed_read_files` 에 Capsule 자신의 경로를 반드시 넣습니다.** 넣지 않으면
   계약을 읽는 행위 자체가 위반이 되어 경계가 무의미해집니다.

3. 런처 스크립트도 같은 Task 디렉터리에 두고 허용 목록에 넣거나, 프롬프트를
   인자로 직접 전달해 파일을 만들지 않습니다.

### 2.9.2 `allowed_read_files` 를 보안 경계로 신뢰하지 마십시오

이 필드는 **워커에게 주는 지시이며 강제 장치가 아닙니다.** 파일 시스템 권한으로
막히지 않습니다. 따라서 다음이 따릅니다.

- 비밀값이 든 파일은 애초에 워커가 접근 가능한 경로에 두지 않습니다
- 다른 Task 의 산출물·사양은 물리적으로 분리합니다
- 준수 여부는 `worker_done` 의 `read_files` 로 **사후 확인**합니다

`ORCA_WORKER_DONE_V2` 에 `read_files` 를 요구하는 이유가 이것입니다. 코디네이터는
그 목록을 `allowed_read_files` 와 대조하고, 초과가 있으면 원인이 워커인지 배치인지
가려 기록합니다.

### 2.9.3 `report_path` 는 Dispatch 마다 다른 경로여야 합니다

같은 Task 에 후속 Dispatch 를 내리면 워커는 같은 `report_path` 에 새 보고를
**덮어씁니다.** 그러면 이전 Dispatch 의 보고가 사라져 반려·재작업 이력을 사후에
복원할 수 없습니다.

2026-08-15 에 실제로 발생했습니다. 후속 작업을 받은 워커가 자기 보고를
덮어써서, 첫 Dispatch 의 `report_chars` 와 `changed_files` 를 지표 원장에
기록할 수 없었습니다.

| 형태 | 판정 |
| --- | --- |
| `<scratch>/<task_id>/worker_done.json` | 단일 Dispatch 만 있을 때 허용 |
| `<scratch>/<task_id>/worker_done_<dispatch_id>.json` | 권장 |
| 후속 Dispatch 에 같은 경로 재사용 | 금지 |

반려 후 재작업을 지시할 때는 `report_path` 를 새 경로로 바꿔 함께 전달합니다.

### 2.10 리뷰 회차 상한과 `review_target_task_id`

같은 원 빌더 Task 에 대한 리뷰는 3회차까지입니다. 4회차는 발급 단계에서 거부되며,
거부는 두 곳에서 같은 기준으로 판정합니다.

| 지점 | 판정 |
| --- | --- |
| `orca_taskctl.py create` (리뷰 Intent) | 대상 빌더 Task 가 없으면 `review_target_missing` 으로 종료 코드 5 를 냅니다. 대상이 있으면 Capsule 을 쓰기 전에 원 빌더 기준 회차를 세고, 4회차면 `review_round_limit_exceeded` 로 종료 코드 5 를 냅니다 |
| Level 1 게이트 12 | `role: reviewer` Capsule 에 `review_target_task_id` 가 없으면 회차를 셀 수 없으므로 `fail`(required) 입니다. 대상이 있으면 회차를 다시 세고, 상한 초과면 `fail`(required) |

대상 없는 리뷰를 허용하면 회차 판정과 게이트 12 집계가 함께 건너뛰어져 상한이
무력해집니다. 그래서 두 지점 모두 대상을 필수로 봅니다.

이행 전 Capsule 은 회차 집계에서 제외하며, 게이트 12 는 fail-closed 로 처리합니다.

회차는 `task_id` 의 `_rework` 접미사 개수로 세지 않습니다. 리뷰 Capsule 은 원 빌더
Task 를 `review_target_task_id` 로 남기고, 회차는 그 연결을 따라 원 빌더 기준으로
셉니다. 그래서 리뷰 Task 에 새 이름을 붙여도 회차가 늘어납니다. Capsule 디렉터리에
`rejection.json` 이 남아 있으면 하한으로 함께 씁니다.

```yaml
task_id: "task_review_4"
role: "reviewer"
review_target_task_id: "task_builder"
```

의식적으로 연장할 때는 `create`·`rework` 와 게이트 12 에
`--allow-rework-round-exceed` 를 함께 넣고, 연장 사유를 완료 보고에 적습니다.
플래그 없이 상한을 넘기면 `worker_done` 검증에서 막힙니다.

### 2.11 위험 등급 정책 (게이트 0)

Task 생성 전(`orca_taskctl.py create`)에 Intent 의 쓰기 범위(`scope`)와 위험도(`risk`),
현재 코디네이터의 Run 바인딩을 검증하는 **사전 게이트**입니다.

#### 2.11.1 정책 파일 및 구현

| 항목 | 경로 |
| --- | --- |
| 정책 정의 | `.agents/policies/risk_tiers.yaml` |
| 구현 모듈 | `scripts/orca_risk_tier.py` |
| 검증 함수 | `validate_intent_risk_tier(intent, run_id=None)` |
| CLI 진입점 | `python3 scripts/orca_risk_tier.py <intent_path> [--json]` |

#### 2.11.2 위험 등급 체계

| 등급명 | 레이블 | 승인 수준 | 최소 모델 티어 | 최대 동시 워커 |
| --- | --- | --- | --- | --- |
| `explore` | 탐색 | 자동 (auto) | 1 (gemini-flash-low) | 10 |
| `routine` | 일상 | 코디네이터 승인 | 2 (gemini-flash-medium) | 3 |
| `core` | 핵심 | 명시적 사용자 승인 | 4 (claude-sonnet-4-6) | 1 |

#### 2.11.3 쓰기 범위(scope) 패턴별 최소 등급 매핑

정책의 `scope_tier_floor` 배열을 순서대로 평가하여 첫 번째로 매칭되는 패턴의 tier를 바닥 등급(floor)으로 채택합니다. 여러 경로가 주어지면 가장 높은 등급(가장 큰 숫자)을 적용합니다. 구체적인 `core` 패턴(`scripts/judge_*.py`, `scripts/sync_model_files.py` 등)은 일반 `scripts/**` 패턴보다 먼저 평가됩니다.

| 패턴 | 최소 등급 | 사유 |
| --- | --- | --- |
| (비어 있음) | `explore` | 읽기 전용 작업 |
| `docs/**` | `explore` | 문서만 수정 |
| `.github/**` | `core` | CI/CD 워크플로우 변경 |
| `tests/**` | `routine` | 테스트 코드만 수정 |
| `docker-compose*.yml` | `core` | 도커 컴포즈 설정 변경 |
| `Dockerfile*`, `**/Dockerfile*` | `core` | 도커 이미지 정의 변경 |
| `.env*` | `core` | 환경 변수 파일 변경 |
| `pyproject.toml` | `core` | 의존성/빌드 설정 변경 |
| `Makefile` | `core` | 빌드 진입점 변경 |
| `alembic/**` | `core` | DB 스키마 마이그레이션 변경 |
| `data/model_files/**` | `core` | 모델 가중치/레지스트리 변경 |
| `scripts/sync_model_files.py` | `core` | 모델 파일 동기화 스크립트 |
| `scripts/judge_*.py` | `core` | 판정 자동 고리 스크립트 |
| `scripts/check_vulnerability_allowlist.py` | `core` | 공급망 allowlist 검사 |
| `scripts/backup_*.py`, `scripts/restore_*.py` | `core` | 운영 DB 백업/복구 스크립트 |
| `scripts/orca_taskctl.py` | `core` | Orca Task 조율 강제 게이트 변경 |
| `scripts/orca_risk_tier.py` | `core` | 위험 등급 정책 게이트 변경 |
| `scripts/orca_scope_guard.py` | `core` | 쓰기 범위·시험 무결성 가드 변경 |
| `scripts/test_integrity_check.py` | `core` | 시험 무결성 CI 검사 변경 |
| `scripts/**` | `routine` | 운영 스크립트 수정 |
| `.agents/skills/**` | `routine` | 스킬 문서 수정 |
| `src/app/**/auth*`, `src/app/auth*` | `core` | 인증/권한 코드 변경 |
| `src/app/services/method_reclass_rules.py` | `core` | 판정 규칙 변경 |
| `src/app/services/judge/**`, `src/tasks/judge*.py` | `core` | 판정 엔진/일일 작업 변경 |
| `src/ml/**` | `core` | ML 파이프라인/모델 코드 변경 |
| `src/db/**` | `core` | DB 스키마/마이그레이션 변경 |
| `**/migrations/**` | `core` | 마이그레이션 파일 변경 |
| `src/api/**` | `core` | 공개 API 인터페이스 변경 |
| `.orca/**` | `core` | Orca 설정/캡슐 템플릿 변경 |
| `src/**` | `routine` | 소스 코드 수정 (일반 기능) |
| `**` | `routine` | 목록에 없는 기타 경로 기본값 (명시된 핵심 패턴만 core) |

#### 2.11.4 검증 로직

1. **쓰기 범위 → 바닥 등급**: `tier_floor_from_scope(scope)` 로 최소 등급 판정
2. **Intent risk → 등급 변환**: `risk_to_tier(risk)` 로 `low/medium/high` → `explore/routine/core` 변환
3. **하한 검사**: `reject_below_floor(intent_risk, floor_tier)` 로 Intent 등급이 바닥보다 낮으면 거부. `risk` 를 생략한 Intent 는 core 경로가 걸리면 `high` 로 간주해 `--allow-core` 명시 승인을 요구하고, 그 외 경로는 기본 `medium` 으로 둡니다.
4. **Run 바인딩 확인**: `run_id` 가 명시되어 있고 `run_auto` 가 아니면 `orca orchestration run-current --json` 을 호출하지 않고 그 값을 바인딩으로 인정합니다. 미지정 시 `check_run_binding()` 으로 현재 Run 을 조회하며, `orca_taskctl.py create` 는 Run 바인딩을 확인하지 못하면 경고를 남기고 계속 진행해 시험·비-Orca 환경을 격리합니다.
5. **예외 처리**:
   - 리뷰어 역할(`role: reviewer`) → 항상 `explore`
   - 문서 전용 면제(`tdd: exempt(문서)` + `scope` 가 `docs/**` 만 포함) → `explore` 허용 (`scripts/orca_risk_tier.py` CLI 포함)
6. **등급별 승인 수준 강제**: `orca_taskctl.py create` 는 최종 등급의 `approval_level` 이 `explicit`(core) 이면 `--allow-core` 플래그를 요구하고, 없으면 종료 코드 6 으로 거부합니다. Intent 에 모델 정보가 없거나 `min_model_tier` 보다 낮으면 경고만 남깁니다.

#### 2.11.5 종료 코드 및 출력

| 코드 | 의미 |
| --- | --- |
| 0 | 검증 통과 |
| 1 | `orca_risk_tier.py` CLI 검증 실패 (하한 미달 또는 Run 바인딩 없음) |
| 2 | 파일 없음/파싱 오류 |
| 6 | `orca_taskctl.py create` 통합 거부 코드 (하한 미달, core `--allow-core` 미승인) |

JSON 출력(`--json`) 예시:

```json
{
  "ok": false,
  "message": "Intent risk=low (explore) 가 쓰기 범위 기준 최소 등급 core 보다 낮습니다...",
  "detail": {
    "floor_tier": "core",
    "intent_tier": "explore",
    "intent_risk": "low",
    "scope": ["src/ml/features.py"],
    "run_binding": "not_checked",
    "exceptions_applied": []
  }
}
```

#### 2.11.6 `orca_taskctl.py create` 통합

`create` 명령에 `--skip-risk-tier` 로 검증을 건너뛸 수 있고(운영 Intent 에서 비권장), core 등급은 `--allow-core` 로 명시 승인합니다.

```bash
# 정상 실행 (게이트 0 포함)
python3 scripts/orca_taskctl.py create --intent intent.yaml --run-id run_xxx

# core 등급 명시 승인
python3 scripts/orca_taskctl.py create --intent core_intent.yaml --run-id run_xxx --allow-core

# 검증 건너뛰기 (경고 출력)
python3 scripts/orca_taskctl.py create --intent intent.yaml --skip-risk-tier
```

검증 실패 시 종료 코드 6 반환, JSON 모드 시 `error: "risk_tier_rejected"` 또는 `error: "core_approval_required"` 구조 출력. `--run-id` 를 명시하면 `run-current` 를 호출하지 않아 시험에서 orca CLI 없이도 동작합니다.

### 2.12 빌더 Intent 새 양식과 필수 칸

빌더 지시서는 **원인(`cause`)**, **지켜야 할 동작(`preserve_behavior`)**, **합격 기준(`acceptance`)**, **이유가 붙은 제약(`constraints`)** 을 서로 구분해 전달합니다. 구현 방법은 적지 않고 빌더가 제약 안에서 스스로 고르게 둡니다. `suggestions` 는 참고 제안일 뿐이며 빌더가 따르지 않아도 되고, 다르게 구현하면 보고서 `notes` 에 이유를 적습니다.

- 새 빌더 Intent 에서 `cause`, `preserve_behavior`, `acceptance` 중 하나라도 없거나 `TODO`·`작성 예정`·`테스트 통과` 같은 뜻 없는 자리표시 문장뿐이면 `create` 가 어느 칸이 문제인지 알리고 종료 코드 2로 등록을 거부합니다.
- `.orca/intents/` 의 빌더 Intent 는 `create` 와 `expand` 가 `acceptance` 와 `counterexamples` 를 추가로 요구하며, `risk: high` 이면 `design_decisions` 도 요구합니다. 반례와 설계 결정은 해당이 없으면 `none(<이유>)` 를 적고, 이유가 비면 거부합니다. `acceptance` 에는 `none` 을 쓸 수 없습니다. 그 밖의 폴더, 리뷰어, `coordinator-capsule`, `rework` 는 이 요구를 받지 않습니다. 값이 있으면 폴더와 관계없이 Capsule 의 같은 이름 목록에 싣습니다.
- `constraints` 항목에 이유(`reason`)가 없거나 자리표시 문장뿐이면 같은 방식으로 거부합니다. 제약이 없으면 빈 목록(`constraints: []`)을 씁니다.
- Intent 에 적은 `escalate_when` 항목은 기본 에스컬레이션 조건과 합쳐져 빠짐없이 Capsule 에 들어갑니다.
- 기존에 등록된 과업, 이미 만들어진 Capsule, `rework`, 리뷰어 지시서, 조사(investigator) 지시서는 이 검사 대상이 아니며 계속 등록되고 동작합니다.
- 모든 빌더 Capsule 에는 구현 전에 합격 기준이 제약 아래에서 달성 가능한지 먼저 확인하고 불가능하면 바로 질문하라는 지시, 참고 제안 안내, 작업 트리 경계, 커밋 형식, 보고서 작성·전송, `main` 병합 시점 규칙이 자동으로 들어갑니다. 작성자가 이미 같은 규칙을 적었으면 중복해 넣지 않습니다.
- 공통 규칙은 자유 문장에 우연히 스친 표현만으로 빼지 않습니다. 예를 들어 `ground_truth` 의 "비교 스크립트는 .cache/exp/ 에 두고 커밋하지 않는다", "보고서와 챗봇이 각자 다시 계산하지 않는다", "값은 보고서 어디에도 남기지 않는다", "시험은 실제 main 병합을 하지 않는다" 같은 사실은 커밋 형식·보고서 선언·`main` 병합 규칙을 그대로 둡니다. 도구는 충돌이 의심되는 표현을 발견하면 규칙을 넣은 채 stderr 경고로 알립니다.
- 규칙을 실제로 빼는 방법은 작성자가 Intent 의 `exclude_common_rules` 에 `rule`(규칙 id)과 `reason`(제외 이유)을 함께 적는 것뿐입니다. `reason` 이 없거나 자리표시 문장뿐이거나 모르는 규칙 id 이면 `create` 와 `expand` 가 종료 코드 2로 거부합니다. 명시한 규칙만 빠지며 빠진 규칙과 이유는 등록·확장 출력과 Capsule 의 `exclude_common_rules` 칸에 그대로 보입니다.
- 역할별 주입 범위: `commit_format`, `report_declaration`, `main_merge` 와 빌더 사전 확인·참고 제안 안내는 `builder` Capsule 에만 들어가고 `reviewer`·`investigator` Capsule 에는 들어가지 않습니다. 작업 트리 경계, 위험 git 명령 금지, pi 워커 실행 규칙, DB 읽기, 신원 오류 handoff 규칙은 모든 역할에 들어갑니다.
- 제외할 수 있는 공통 규칙 id: `worktree_boundary`(작업 트리 경계), `git_safety`(위험한 git 명령 금지), `worker_behavior`(pi 워커 실행 규칙), `commit_format`(커밋 형식), `report_declaration`(보고서 작성·전송), `main_merge`(`main` 병합 시점), `db_read`(DB 읽기 전용 조회), `worker_done_handoff`(신원 오류 handoff), `builder_precondition_check`(합격 기준 사전 확인), `builder_suggestion_guidance`(참고 제안 안내).
- 작성자가 `ground_truth` 에 적은 사실 문장은 어느 역할에서도 도구가 지우거나 바꾸지 않습니다. 도구가 붙인 공통 규칙 중 제외된 규칙만 빠지며, 작성자가 적은 문장은 남습니다.

#### 2.12.2 공통 규칙 제외 예시

```yaml
exclude_common_rules:
  - rule: main_merge
    reason: "이 브랜치는 리뷰 전용이라 main 에 합치지 않는다."
```

위 Intent 를 확장하면 `main_merge` 규칙만 빠지고, 등록 출력과 Capsule 에
`exclude_common_rules` 항목으로 `rule: "main_merge"` 와 이유가 보입니다.
다른 공통 규칙은 그대로 들어갑니다. 이유가 없거나 알 수 없는 `rule` 이면 등록이 거부됩니다.

#### 2.12.1 새 빌더 Intent 예시

```yaml
schema: ORCA_TASK_INTENT_V1
role: builder
industry_scope: "core4"
risk: high
objective: >
  빌더 지시서가 원인, 지켜야 할 동작, 합격 기준, 이유가 붙은 제약을 구분해
  전달하도록 등록 도구와 양식을 바꾼다.
why_now: >
  구현 방법을 지시하면 빌더가 대안을 검토하지 못하므로 지금 바꾼다.
cause: >
  기존 등록 도구는 원인과 지켜야 할 동작을 구분하지 못하고 구현 방법만 나열했다.
preserve_behavior:
  - "기존 등록 거부 조건과 종료 코드의 의미는 그대로 유지한다."
  - "이미 등록된 과업과 이미 만들어진 Capsule 은 계속 동작한다."
acceptance:
  - "빠진 칸이 있는 새 빌더 Intent 는 어느 칸이 빠졌는지 알리고 종료 코드 2로 거부된다."
  - "새 빌더 Intent 가 원인, 지켜야 할 동작, 이유 있는 제약을 구분해 Capsule 에 담는다."
counterexamples:
  - "이미 만들어진 Capsule 이 새 규칙 때문에 거부되면 안 된다."
design_decisions:
  - "none(기존 양식에 목록 칸만 더하므로 사용자에게 물을 설계 선택이 없었다)"
constraints:
  - constraint: "기존 DB 스키마는 바꾸지 않는다."
    reason: "데이터 무손실 원칙(G1) 때문이다."
  - constraint: "허용 쓰기 범위 밖 파일은 고치지 않는다."
    reason: "쓰기 범위 계약을 지키기 위해서다."
suggestions:
  - "파서를 작은 함수로 나누는 방법을 참고할 수 있다."
required_change:
  - "새 빌더 Intent 필수 칸이 빠지면 등록을 거부한다."
escalate_when:
  - "기존 공개 API 응답 형식을 바꿔야 하는 경우"
scope:
  - "scripts/orca_taskctl.py"
  - "tests/test_intent_spec_format_20261223.py"
required_write_files:
  - "scripts/orca_taskctl.py"
  - "tests/test_intent_spec_format_20261223.py"
verification_commands:
  - "uv run pytest tests/test_intent_spec_format_20261223.py -q"
```

---

## 3. Worker Done v2 계약 (`ORCA_WORKER_DONE_V2`)

빌더/조사 워커가 작업을 마쳤을 때 코디네이터에게 반환하는 구조화 계약입니다. 템플릿 파일은 [`.agents/templates/worker_done_v2.json`](../../.agents/templates/worker_done_v2.json)에 위치합니다.

### 3.1 JSON 스키마

```json
{
  "schema": "ORCA_WORKER_DONE_V2",
  "version": "2.0.0",
  "task_id": "<task_id>",
  "dispatch_id": "<dispatch_id>",
  "status": "succeeded",
  "branch": "kwanbum217/feat-example",
  "commit": "<commit_sha>",
  "commit_count": 1,
  "changed_files": [
    "src/example.py",
    "tests/test_example.py"
  ],
  "read_files": [
    "scripts/orca_contract.py",
    "docs/ops/orca_task_capsule_v2.md"
  ],
  "verification": [
    {
      "command": "uv run pytest tests/test_example.py -q",
      "result": "5 passed",
      "exit_code": 0,
      "passed": 5,
      "failed": 0,
      "skipped": 0
    },
    {
      "command": "python3 scripts/validate_agent_rules.py --quiet",
      "result": "PASS (6/6)"
    }
  ],
  "metrics": {
    "before": null,
    "after": null
  },
  "verdict": "candidate",
  "blocking_issues": [],
  "decisions_made": [],
  "irreversible_changes": [],
  "missing_access": [],
  "remaining_risks": [],
  "artifacts": [
    "docs/analysis/example_report.md"
  ],
  "reproduce": [
    "uv run pytest tests/test_example.py -q"
  ]
}
```

`decisions_made`(지시에 없어 스스로 정한 것과 이유), `irreversible_changes`(되돌리기 어려운 변경과 되돌리는 방법), `missing_access`(더 나은 결과에 필요했지만 없던 자료나 권한)는 문자열 배열이며 없으면 빈 배열을 적습니다. 정본은 `scripts/orca_contract.py` 의 `WORKER_DONE_SCHEMA_SPEC` 입니다. Capsule 의 `report_schema` 에 적힌 경우에만 누락을 위반으로 보므로 옛 Capsule 의 보고는 그대로 통과하며, 요약에는 비어 있지 않은 값만 보입니다.

### 3.1.1 verification 배열 항목의 선택 필드와 건수 대조 규칙

`verification` 배열의 각 항목은 `command`와 `result` 외에 아래 선택 필드를 추가할 수 있습니다. 선택 필드를 적으면 게이트가 결과 문자열 파싱보다 선택 필드를 우선하여 실제 재실행 결과와 대조합니다.

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `exit_code` | integer (선택) | 실제 실행 종료 코드. 기재 시 재실행 종료 코드와 일치해야 합니다. |
| `passed` | integer (선택) | 통과 테스트 건수. 기재 시 재실행 출력에서 파싱한 건수와 일치해야 합니다. |
| `failed` | integer (선택) | 실패 테스트 건수. 기재 시 재실행 출력에서 파싱한 건수와 일치해야 합니다. |
| `skipped` | integer (선택) | 건너뜀 테스트 건수. 기재 시 재실행 출력에서 파싱한 건수와 일치해야 합니다. |
| `executed` | boolean (선택) | `false` 면 실행기가 허용 목록 밖 명령으로 판정해 **실행하지 않고 거부로 기록**한 항목입니다. 이때 `exit_code` 는 `126` 입니다. |

**건수 대조 규칙:**

1. `passed`, `failed`, `skipped` 중 하나라도 기재하면 게이트가 재실행 출력과 건수를 대조합니다. 실제와 다르면 Level 1 게이트를 실패시킵니다.
2. 위 선택 필드를 하나도 적지 않으면 `result` 문자열에서 건수를 파싱합니다. `result` 문자열에서도 건수를 파싱하지 못하면 대조를 건너뜁니다(하위 호환).
3. `exit_code`를 기재하면 실제 종료 코드와 대조합니다. 불일치 시 건수 대조 전에 먼저 실패 처리합니다.
4. `result` 문자열만 있고 건수가 없는 기존 형식 보고서는 건수 대조를 건너뛰고 `pass/fail` 진위 판정만 적용합니다.

**예시 — 건수 불일치가 게이트 실패를 유발하는 경우:**

```json
{
  "command": "uv run pytest tests/ -q",
  "result": "500 passed in 9.9s"
}
```

실제 재실행이 `43 passed in 1.0s` 를 출력하면 보고된 `500 passed` 와 실제 `43 passed` 가 다르므로 Level 1 게이트가 실패합니다.

**예시 — 건수를 적지 않은 기존 형식 보고서(통과):**

```json
{
  "command": "uv run pytest tests/ -q",
  "result": "all tests passed"
}
```

`result` 에서 건수를 파싱할 수 없으므로 건수 대조를 건너뛰고 기존 `pass/fail` 진위 판정만 적용합니다.


### 3.1.2 verification 재실행 타임아웃 규칙

Level 1 게이트 6 및 `summarize_worker_report`는 `verification` 항목 중 화이트리스트 명령을 저장소 환경에서 재실행하여 진실성을 대조합니다. 이때 명령의 특성에 따라 서로 다른 타임아웃을 적용합니다.

| 명령 종류 | 판별 기준 | 기본 타임아웃 | 설정 근거 |
| --- | --- | --- | --- |
| `pytest` 계열 | `pytest ...`, `uv run pytest ...`, `python -m pytest ...` | 900초 (15분) | 저장소 전량 pytest 실행 실측이 63~117초 소요되며, 단일 고정 30초 적용 시 정상 실행이 잘리는 형식 실패를 방지 |
| `validate_agent_rules` 계열 | `validate_agent_rules.py`, `python3 scripts/validate_agent_rules.py` | 30초 | 규칙 정적 검사 스크립트로 수 초 이내에 완료 |
| 기타 화이트리스트 외 명령 | 화이트리스트 외 명령 | 재실행하지 않음 (`unverified` 기록) | 게이트 재실행 대상이 아니며 비검증 상태로 다이제스트에 표기 |

**타임아웃 처리 원칙:**

1. **명령별 차등 적용**: `verify_verification_truth`는 명령 종류를 자동으로 판별하여 위 기본값을 적용합니다. 호출자가 `timeout` 인자를 명시적으로 전달한 경우 해당 값이 최우선 적용됩니다.
2. **Fail-Closed 유지**: 재실행 중 타임아웃이 발생하면 게이트는 실패(fail-closed)로 처리되며 실효 verdict는 `blocked`로 격하됩니다.
3. **타임아웃과 실행 실패의 구분**: 타임아웃 발생 시 결과 상세(`detailed_results`)에 `timed_out: true` 및 적용된 `timeout_seconds`, `command_type`이 기록되며 위반 메시지에 `재실행 타임아웃 ({command_type}, {timeout_seconds}초)` 형태로 명시됩니다.

**전량 시험 기록 재사용:**

`verify_verification_truth` 와 Level 1 게이트 6 은 `verification` 의 명령이 전량
pytest 명령이면 게이트 3 과 같은 조건(현재 HEAD tree 일치, 작업 트리 깨끗함, 명령
정확 일치, 24시간 이내, exit 0, `inputs_fingerprint`·서명·`summary_hash` 검증)의
`orca_run_verification` 실행 기록을 찾아 재사용합니다. 재사용 시 pytest 를 다시
실행하지 않고 보고된 결과 건수를 기록의 summary 와 대조하며, 상세에 `reused: true`,
`reused_at`, `reused_tree` 를 남깁니다. 게이트 3 과 마찬가지로 워크트리 안
`.cache/verification_records` 기록 파일은 신뢰하지 않으며, gitignore 대상 검증 입력이
바뀌어 지문이 무효화되면 재사용하지 않고 다시 실행합니다. Level 1 게이트 CLI 의
`--no-reuse` 는 게이트 3 뿐 아니라 게이트 6 에도 전달되어 재사용을 끄고 실제
재실행 경로로 갑니다.

`read_files`는 작업 중 실제로 읽은 파일 목록을 담는 필수 필드입니다 (규약 2.9.2 참조).

### 3.2 아티팩트 보고서와 Orca 수명주기 완료 통보의 관계 (중요)

> **규약 핵심 원칙**:
> 상세 분석 문서(Artifact Report)는 Orca 수명주기 `worker_done` 통보를 **보강(augment)**하는 것이며, 결코 **대체(replace)**할 수 없습니다.

1. **파일 아티팩트의 역할**:
   - 수십~수백 줄의 상세 분석 결과, 벤치마크 표, 로그 분석, 설계 판단 근거는 `docs/analysis/`, `docs/ops/`, `data/benchmarks/` 등의 파일 아티팩트로 저장소에 커밋합니다.
2. **Orca 수명주기 명령의 역할**:
   - 작업 완료 시 반드시 CLI 명령(`orca orchestration send --type worker_done ...`)을 실행해야만 Orca 런타임 상의 Task 상태가 `completed`로 전환되고 코디네이터가 후속 DAG 작업을 디스패치할 수 있습니다.
   - CLI의 `--body`에는 3문장 이내의 핵심 요약(수행 내역, 발견 사항, 잔여 리스크)을 기재하고, payload에 `reportPath` 또는 `artifacts`를 명시하여 코디네이터가 필요한 경우에만 아티팩트를 열어보도록 합니다.
3. **금지 사항**:
   - 아티팩트 파일만 작성하고 `orca orchestration send --type worker_done`을 호출하지 않은 채 세션을 종료하는 행위 금지.
   - 반대로 CLI 명령의 `--body`에 수백 줄의 마크다운 보고서나 diff 전체를 붙여넣어 코디네이터 컨텍스트를 오염시키는 행위 금지.

### 3.3 Worker Done 작성 금지 규칙

- 터미널 원시 출력(stdout/stderr) 전체를 본문에 복사하지 않습니다.
- `git diff` 전체 텍스트를 본문에 복사하지 않습니다.
- 테스트 통과를 객관적 수치 없이 자연어 주장으로만 표현하지 않습니다.
- 코드 변경이 요구된 작업에서 `commit_count: 0`인 상태로 `status: "succeeded"`를 전송하지 않습니다.
- 워커 스스로 `main` 병합 권한을 행사하거나 완료를 확정하지 않습니다.

---

## 4. Review Done v2 계약 (`ORCA_REVIEW_DONE_V2`)

독립된 리뷰어 워커가 빌더의 산출물을 검토한 후 코디네이터에게 보고하는 구조화 계약입니다. 템플릿 파일은 [`.agents/templates/review_done_v2.json`](../../.agents/templates/review_done_v2.json)에 위치합니다.

### 4.1 JSON 스키마

```json
{
  "schema": "ORCA_REVIEW_DONE_V2",
  "version": "2.0.0",
  "task_id": "<task_id>",
  "dispatch_id": "<dispatch_id>",
  "verdict": "pass",
  "blocking_issues": [],
  "unverified_claims": [],
  "missing_tests": [],
  "requested_context": [],
  "commands_to_verify": [
    "git diff --stat main...HEAD",
    "uv run pytest tests/ -q",
    "python3 scripts/validate_agent_rules.py --quiet"
  ]
}
```

### 4.1.1 `review_checklist` 와 `checklist_results` (v2.1 필수)

**2026-08-15 첫 실사용에서 Reviewer 2대가 실재 결함 3건을 놓치고 `pass` 를
냈습니다.** 원인 분석은
[`orca_v2_reviewer_plane_20260815.md`](orca_v2_reviewer_plane_20260815.md) 입니다.
서술형 우선순위(4.2)만 주면 검토가 얕아지므로 **예/아니오로 답할 수 있는
체크리스트를 Capsule 이 지정**하고 Reviewer 가 항목별로 답하게 합니다.

#### Capsule 측 (코디네이터가 작성)

```yaml
review_checklist:
  - id: "C1"
    question: "모든 subprocess.run 호출에 timeout 인자가 있는가"
    how: "grep -c 'subprocess.run(' 과 grep -c 'timeout=' 를 비교"
    defect_when: "no"
  - id: "C2"
    question: "정규식이 여러 줄을 넘어 매칭될 수 있는가"
    how: "\\D, \\s, . 이 줄바꿈을 포함하는지 확인하고 반례 입력으로 재현"
    defect_when: "yes"
  - id: "C3"
    question: "검사 대상 파일이 없을 때 통과로 처리되는 경로가 있는가"
    how: "빈 임시 디렉터리로 함수를 직접 호출"
    defect_when: "yes"
```

**`defect_when` 은 필수입니다.** 질문의 극성이 항목마다 다르기 때문입니다.
"timeout 이 있는가" 는 `no` 가 결함이고 "줄을 넘는가" 는 `yes` 가 결함입니다.
이 필드가 없으면 아래 4.1.2 조건 3 을 기계로 판정할 수 없습니다.

**질문은 서술이 아니라 판정 가능한 형태로 씁니다.** "예외 처리를 확인한다" 가
아니라 "모든 `subprocess.run` 에 `timeout` 이 있는가" 로 씁니다.

#### 보고 측 (Reviewer 가 채움)

```json
{
  "schema": "ORCA_REVIEW_DONE_V2",
  "version": "2.1.0",
  "verdict": "pass",
  "reviewed_branch": "feat/review-target",
  "reviewed_commit": "0123456789abcdef0123456789abcdef01234567",
  "checklist_results": [
    {
      "id": "C1",
      "answer": "no",
      "evidence": "scripts/x.py:123 subprocess.run 2회 중 timeout 0회",
      "command": "grep -c 'subprocess.run(' scripts/x.py"
    }
  ],
  "blocking_issues": [],
  "unverified_claims": [],
  "missing_tests": [],
  "requested_context": [],
  "commands_to_verify": []
}
```

### 4.1.2 `verdict: pass` 의 성립 조건

**근거 없는 `pass` 는 판정으로 받지 않습니다.** 다음을 모두 만족해야 유효합니다.

| 조건 | 내용 |
| --- | --- |
| 1 | `review_checklist` 의 모든 `id` 에 대응하는 `checklist_results` 항목이 있다 |
| 2 | 각 항목이 `answer` 와 **`evidence`(file:line 또는 명령 출력)** 를 가진다 |
| 3 | 결함을 시사하는 `answer` 가 있으면 대응하는 `blocking_issues` 항목이 있고, **그 항목이 체크리스트 `id` 를 포함한다** |
| 4 | `verdict` 가 `pass` 인데 `checklist_results` 가 비어 있으면 **`insufficient_context` 로 간주한다** |
| 5 | `reviewed_branch` 가 리뷰 대상 브랜치 이름이고 `reviewed_commit` 이 리뷰 대상 커밋의 40자리(또는 64자리) 소문자 전체 해시다 |

다섯 조건은 손으로 대조하지 않고 **기계로 판정합니다.**

```bash
uv run python scripts/validate_review_report.py \
  --capsule <capsule.yaml> --report <review_report.json>
```

조건을 어기면 종료 코드가 0 이 아니며, `verdict: pass` 인데 조건 4 에 걸리면
**실효 판정을 `insufficient_context` 로 바꿔 출력**합니다. 코디네이터는 그 경우
리뷰를 받지 않고 재실행합니다.

조건 3 이 **`blocking_issues` 항목에 체크리스트 `id` 를 넣으라고 요구하는 이유**는
대응 관계를 기계로 확인할 수 있게 하기 위함입니다. `file:line` 만 적으면 어느
체크리스트 항목에 대한 것인지 자동으로 이을 수 없습니다.

조건 5 는 리뷰 보고를 실제 검토한 브랜치와 커밋 해시에 묶어, 다른 브랜치나
나중에 바뀐 커밋에 대한 `pass` 가 재사용되지 않게 합니다.

2026-08-15 감도 시험에서 Reviewer 한 대가 조건 3 을 어겼고(체크리스트에서 결함을
확인했으나 `blocking_issues` 로 옮기지 않음) **코디네이터가 손으로 대조해 겨우
발견했습니다.** 다른 한 대는 옮겼으나 `id` 를 넣지 않아 기계 확인이 불가능했습니다.
조항이 있어도 강제 수단이 없으면 놓칩니다.

**보고를 `--body` 에 인라인 JSON 으로 넣지 마십시오.** 같은 시험에서 한 대의 보고가
정규식 문자열의 `\D` 때문에 **유효한 JSON 이 아니었습니다.** 4.1.3 의 `report_path`
를 쓰면 이 문제가 생기지 않습니다.

**이 조항의 목적은 Reviewer 를 신뢰하는 것이 아니라 빈 검토를 드러내는
것입니다.** 첫 실사용에서 `blocking_issues: []` 만으로는 "결함이 없다" 와
"찾지 않았다" 가 구분되지 않았습니다.
### 4.1.3 `report_path` — 상세는 파일로, `--body` 는 최소로

**중첩 JSON 을 `--body` 로 보내면 셸 이스케이프에서 실패합니다.** 2026-08-15 감도
시험에서 Reviewer 가 `blocking_issues` 의 dict 배열을 `orca orchestration send
--body` 로 전달하려다 실패해 파일 우회를 택했습니다
([`orca_v2_reviewer_sensitivity_20260815.md`](../archive/ops/orca_v2_reviewer_sensitivity_20260815.md) 5장).

설계 8.1 의 "worker_done 은 인덱스이고 긴 내용은 artifact 로" 원칙을 **리뷰 보고
자체에도 적용합니다.**

| 위치 | 내용 |
| --- | --- |
| `report_path` 가 가리키는 파일 | 전체 `ORCA_REVIEW_DONE_V2` JSON. `checklist_results`, `blocking_issues` 상세 |
| `--body` | `schema`, `task_id`, `verdict`, `report_path`, 그리고 개수만 |

```bash
# 1. 상세를 파일로 씁니다 (인용 부호 문제가 없습니다)
cat > <capsule 디렉터리>/review_report.json <<'JSON'
{ "schema": "ORCA_REVIEW_DONE_V2", "version": "2.1.0", ... }
JSON

# 2. 인덱스만 보냅니다
orca orchestration send --to run:<run_id> --type worker_done \
  --task-id <task_id> --outcome succeeded \
  --body '{"schema":"ORCA_REVIEW_DONE_V2","verdict":"fail","report_path":"<경로>","blocking_count":5}'
```

**Capsule 을 쓰는 코디네이터는 `report_path` 를 `artifact_paths` 에 미리
지정하십시오.** 지정하지 않으면 워커가 임의 경로를 골라 코디네이터가 찾지 못합니다.

### 4.2 리뷰어의 7대 핵심 감사 기준

리뷰어는 코드 스타일이나 사소한 선호도가 아닌 다음 7대 위험 요소를 우선적으로 검증합니다.

1. **Acceptance Criteria 미충족**: Task Capsule의 완료 조건이 실제 코드/테스트에 구현되었는지 여부.
2. **기능 및 성능 회귀 (Regression)**: 기존 동작을 깨뜨리거나 레이턴시 게이트를 위반하는지 여부.
3. **데이터 무손실 원칙 (G1)**: DB 스키마 변형, 컬럼 삭제, 모델 체크섬/ChromaDB 무결성 훼손 여부.
4. **Train/Serve Skew**: ML 특징 생성 로직이 `src/ml/features.py` 단일 함수를 벗어났는지 여부.
5. **동시성 및 비동기 (Async/Concurrency) 결함**: 이벤트 루프 블로킹, 레이스 컨디션, 연결 풀 누수 여부.
6. **주장과 테스트의 불일치**: 워커가 보고서에 주장한 성능/통과 건수가 실제 테스트와 부합하는지 여부.
7. **스코프 초과 수정 (Out-of-Scope Modifications)**: `allowed_write_files` 외의 파일이나 무관한 모듈을 수정했는지 여부.

---

## 5. 3단계 검증 프로세스 (3-Tier Verification)

```mermaid
flowchart TD
    W["빌더 워커 산출물 (Commit + Artifact)"] --> L1["Level 1: 결정론적 기계 검증 (Deterministic)"]
    L1 -->|실패| RJ1["즉시 반려 (Reject)"]
    L1 -->|통과| L2["Level 2: 리뷰어 워커 감사 (Reviewer Worker)"]
    L2 -->|결함 발견| RJ2["반려 및 수정 요구"]
    L2 -->|Pass| L3["Level 3: 코디네이터 핵심 검토 (Critical Diff)"]
    L3 -->|최종 승인| M["main 병합 (--no-ff)"]
    L3 -->|보류/거부| ESC["에스컬레이션 / 재작업"]
```

### Level 1: 결정론적 기계 검증 (Deterministic Verification)

코디네이터는 diff를 정독하기 전에 최소 검증 명령을 먼저 실행합니다.

```bash
git diff --stat main...HEAD
git diff --name-only main...HEAD
uv run pytest <targeted-tests> -q
python3 scripts/validate_agent_rules.py --quiet
```

하나라도 실패하면 즉시 워커에 작업을 반려합니다.

### Level 2: 리뷰어 워커 감사 (Reviewer Worker)

독립된 리뷰어 모델이 Task Capsule, `git diff`, 테스트 결과를 교차 검증하여 `ORCA_REVIEW_DONE_V2`를 작성합니다.

### Level 3: 코디네이터 핵심 검토 (Coordinator Critical Review)

코디네이터는 전체 코드가 아닌 다음 핵심 변경 지점만 선별하여 검토합니다.

- 새로운 분기 조건문 및 알고리즘
- DB 쿼리, 데이터 변환/삭제 경로
- 모델 레지스트리 및 승격 게이트 코드
- 공유 자원 동기화 및 비동기 루프
- 리뷰어가 지적한 `blocking_issues` 및 경계값

---

## 6. 에스컬레이션 및 실시간 통신 규약

### 6.1 에스컬레이션 (`escalation`)

워커는 `escalate_when` 조건에 해당할 경우 작업을 자의적으로 확장하지 않고 즉시 에스컬레이션합니다.

```bash
orca orchestration send --from <worker_handle> --dispatch-capability <dcap> \
  --type escalation --subject "Blocked: <사유>" \
  --body "<상세 차단 내역 및 필요한 추가 스코프>" \
  --task-id <task_id>
```

### 6.2 블로킹 질문 (`ask`)

워커는 코디네이터의 결정이 필요한 항목에 대해 `orca orchestration ask`를 사용하며 응답이 올 때까지 블로킹 대기합니다.

```bash
orca orchestration ask --from <worker_handle> --dispatch-capability <dcap> \
  --question "<질문 내용>" \
  --options "<선택지1,선택지2>" \
  --timeout-ms 600000
```

> **주의**: `AskUserQuestion` 도구는 로컬 UI에 갇히므로 절대 호출하지 않고 CLI `orca orchestration ask`를 사용합니다.

### 6.3 상태 하트비트 (`status`)

워커는 5분 이상 소요되는 활성 작업 중에 정기적으로 하트비트를 전송하여 생존 상태를 코디네이터에 알립니다.

```bash
orca orchestration send --from <worker_handle> --dispatch-capability <dcap> \
  --type status --subject "alive" \
  --task-id <task_id> --dispatch-id <dispatch_id> \
  --phase "implementing"
```

---

## 7. 정합성 검증 기준

본 규약의 정합성은 다음 기준을 통해 기계적으로 검증됩니다.

1. **템플릿 정합성**: `.agents/templates/` 아래의 3개 템플릿(`task_capsule_v2.yaml`, `worker_done_v2.json`, `review_done_v2.json`)이 본 규약 스키마와 완벽히 일치해야 합니다.
2. **스킬 미러 3종 일치**: `.agents/skills/orca-section-coordination/SKILL.md`, `.claude/skills/orca-section-coordination/SKILL.md`, `.opencode/skills/orca-section-coordination/SKILL.md` 파일이 상호 100% 바이트 단위로 동일해야 합니다 (`cmp -s`).
3. **규칙 검증 통과**: `python3 scripts/validate_agent_rules.py --quiet` 검사에서 6/6 항목이 모두 PASS해야 합니다.
4. **Git 체크 통과**: `git diff --check` 검사에서 후행 공백 및 포맷 위반이 없어야 합니다.

---

## 8. Fail-Closed 계약 강제 및 보호 장치

사람의 주의에 의존하지 않고 계약 위반을 실행 단계에서 기계적으로 fail-closed 차단합니다.

| 보호 단계 | 도구 / 장치 | 차단 대상 및 불변식 |
| --- | --- | --- |
| **Capsule 생성 / Dispatch** | `scripts/orca_taskctl.py` | `required_write_files` 가 `allowed_write_files` 의 부분집합이 아니면 create/dispatch 차단. 동일 Task 의 복수 사본(spec vs actual) 간 drift 발생 시 `capsule_spec_error` 로 dispatch 차단. |
| **Git 커밋 단계 (Pre-commit)** | `scripts/orca_scope_guard.py` | 워크트리 설정 `orca.capsule` 을 읽고, staged 파일이 `allowed_write_files` 밖이면 커밋 거부 (`worker_scope_violation`). 읽기 전용 Task 는 모든 staged 커밋 거부. |
| **완료 보고 전송 단계** | `scripts/orca_worker_done_guard.py` | 단일 완료 진입점. Capsule/Report 실존, 필수 필드, `task_id` 일치, `commit` 실존, `changed_files` 와 실제 git diff 일치, 쓰기 범위 준수 검증 통과 시에만 `orca orchestration send` 허용. |
| **상시 감시 단계** | `scripts/orca_worker_watch.py` | `worker_done` 메시지에 `reportPath` 가 없거나 보고 파일이 실존하지 않으면 완료가 아닌 `[차단:failure]` 로 분류. |
