# Orca 섹션 협업 스킬 사고 사례와 상세 설명

> **작성일**: 2026-12-22
> **규범 정본**: [`.agents/skills/orca-section-coordination/SKILL.md`](../../.agents/skills/orca-section-coordination/SKILL.md)
> **원본**: 2026-12-22 20KB 다이어트 이전 `SKILL.md` 전체 본문

---

## 이 문서의 위치

조율 때마다 읽는 `SKILL.md` 를 20KB 이하로 줄이면서, 날짜가 붙은 사고 경위, 측정 수치, 게이트 표 상세, 도구 동작 설명을 이 문서로 옮겼습니다. **지켜야 할 규칙과 명령은 `SKILL.md` 에 있습니다.** 이 문서의 같은 번호 절은 그 규칙이 왜 생겼는지와 상세 배경을 담습니다. 원문 절 번호는 그대로 유지하므로 `SKILL.md` 의 절 번호와 나란히 읽을 수 있습니다.

---
## 0. 이 문서는 Orca 공식 스킬을 대체하지 않습니다

**조율을 시작하기 전에 `orca skills get orchestration` 을 읽으십시오.** 그것이 Orca
도구의 정본이고, 이 문서는 **이 저장소에서 그 도구를 어떻게 쓸지에 대한 합의**입니다.
둘은 층이 다릅니다.

| 문서 | 다루는 것 |
| --- | --- |
| `orca skills get orchestration` | `worker-start` 계약, 회수 시점, 실패 복구, 원격 워커 등 **도구 사용법** |
| 이 문서 | 동시 쓰기 3대 상한, Level 1/2/3 검증, 격리 트리 예외, 읽기 전용 질의 실행기 등 **저장소 규칙** |

**2026-09-01 에 이 구분을 놓쳐 같은 실패를 여러 번 냈습니다.** 공식 스킬에 답이
있는데 손으로 우회한 사례입니다.

| 공식 스킬이 규정한 것 | 그때 한 일 | 결과 |
| --- | --- | --- |
| `worker-start` 가 정규 감독 경로. 워크트리·터미널·readiness·dispatch 를 한 번에 조합하고 `launch.effective` 를 receipt 로 돌려준다 | `terminal create` + `dispatch --return-preamble` + preamble 파일 쓰기를 손으로 조립 | Kimi 프로필 불일치로 워커 2대가 조용히 기동 실패. 사용자가 먼저 발견 |
| `dispatch --inject` 는 **의도적으로 비감독**이며 `worker_dispatches` 행을 만들지 않는다 | 그 경로로 띄우고 회수를 감사 도구에 의존 | `worker-release` 가 `no_owned_resource` 로 돌아오고 세션 잔류를 놓침 |
| `worker_done` 은 성공·실패 모두 받은 직후 `worker-release` | 검증·병합 뒤로 미룸 | 자원 회수를 세 번 놓침 |
| `worker-read --dispatch <id>` 로 출력을 읽는다 | 터미널 핸들을 추적하며 `terminal read` 반복 | 3.2 절이 금지한 폴링을 스스로 반복 |
| 실패한 워커는 `worker-start --retry-of <id>` | 새 Task 흐름을 손으로 구성 | 이력이 끊김 |
| `--on <saved-environment>` 로 **다른 Orca 서버에서 워커 실행** (Mac 홈 -> Windows 워커) | 존재를 몰라 "Windows 실기가 없어 재현 불가" 로 다섯 번 기록 | Windows CI 조사를 CI 왕복으로만 진행 |

마지막 항목은 지금도 열려 있는 경로입니다. **Windows 머신에 Orca 를 띄우면 원격
워커로 직접 재현할 수 있습니다.**

**저수준 경로가 금지된 것은 아닙니다.** 공식 스킬도 "`worktree create`, `terminal
create`, `dispatch --inject` 는 `worker-start` 가 표현하지 못하는 argv 나 토폴로지에
유효한 recipe" 라고 적습니다. 다만 **그때는 감독이 빠진다는 것을 알고 선택해야** 하며,
비감독을 고른 사실을 인수인계에 남기십시오.

## 1. 적용 조건

**같은 프로젝트에서 동시에 일한다는 사실만으로는 조율 사유가 되지 않습니다.**
겹치는 것이 있어야 조율합니다. 다음 중 하나라도 해당하면 작업 시작 전에 이
스킬을 사용합니다.

- 다른 섹션과 **같은 파일·브랜치·작업 트리**를 다룹니다.
- 한 작업의 산출물, 병합, 검증이 다음 작업의 시작 조건입니다.
- Git 병합, Docker·DB, 대량 색인, 장시간 ML 학습처럼 공유하거나 충돌할 수 있는 자원을 사용합니다.
- 사용자가 섹션의 진행률, 완료 여부, 대기 사유 또는 인수인계를 관리하려고 합니다.

적용하지 않는 경우입니다.

- 단일 에이전트의 독립적이고 짧은 읽기 전용 작업
- **파일·자원·순서가 다른 섹션과 겹치지 않는 작업.** 격리 작업 트리에서
  자기 브랜치의 새 파일만 만들고 검증까지 마치는 측정·문서화가 여기 해당합니다

경계가 애매하면 **무엇이 겹치는지 한 문장으로 적어 보십시오.** 적을 것이
없으면 조율 대상이 아닙니다. 겹치는 것이 생기는 시점(병합, 공유 자원 점유)에
그때 등록해도 늦지 않습니다.

## 2. 시작 계약

1. `orca status --json`으로 런타임을 확인하고, `orca skills get orchestration`의 현재 지침을 읽습니다.
2. 새 작업 묶음이면 `orca orchestration run-create`로 Run을 만들고, 이어받은 작업이면 Run·Task·Dispatch 상태를 읽어 현재 소유자를 확인합니다.
3. 모든 섹션을 Task로 등록합니다. 선행 조건은 `--deps`로 명시하고, Task 사양은 **Task Capsule v2 표준 포맷(`ORCA_TASK_CAPSULE_V2`)**을 준수하여 작성합니다. 사양에는 목표(`objective`), 선행 맥락(`why_now`), 기검증 사실(`ground_truth`), 허용 파일(`allowed_read_files`/`allowed_write_files`), 거부 기반 검색 범위(`search_scope`), 절대 금지(`forbidden`), 공유 자원(`shared_resources`), 검증 명령(`verification_commands`), 에스컬레이션 조건(`escalate_when`)을 엄격히 명시합니다. 상세는 [`docs/ops/orca_task_capsule_v2.md`](orca_task_capsule_v2.md) 및 [`.agents/templates/task_capsule_v2.yaml`](../../.agents/templates/task_capsule_v2.yaml)을 참조하십시오.
4. 병합, 데이터 변경, Docker Compose 제어, DB, ML 학습 장치, Meilisearch 색인 등 충돌 가능 자원은 한 Task만 소유하도록 합니다. 다른 Task는 의존성으로 대기시킵니다.
5. 독립 Task만 병렬 Dispatch합니다. 하나의 브랜치나 작업 트리에 동시에 쓰기 작업을 배정하면 안 됩니다. 미커밋 산출물을 이어받아야 하는 의존 작업만 같은 작업 트리에서 순차 실행합니다.
6. **동시 쓰기 워커는 3대를 넘기지 않습니다.** 작업 트리가 겹치지 않아도 적용됩니다. 코디네이터가 하나이므로 검증이 병목이 되면 미검증 병합 위험이 커집니다. 읽기 전용 워커는 상한에 포함하지 않습니다. `scripts/orca_taskctl.py dispatch` 가 이 상한을 기계로 강제하며, 점유 판정은 `task-list` 의 `dispatched` 상태로 합니다. `worker-list` 는 `worker-start` 워커만 보므로 쓰지 않습니다. 상세는 [`AGENTS.md`](../../AGENTS.md) 4장 5.1.

### 2.1 표준 검증

Task 사양의 검증 명령에는 **최소한 다음 둘**을 포함합니다. 병합 시점에 처음
돌리면 실패가 늦게 드러납니다.

```bash
uv run pytest tests/ -q
python3 scripts/validate_agent_rules.py --quiet
```

문서만 바꾼 Task는 두 번째만으로 충분합니다. 운영 코드나 `src/ml/` 을 건드린
Task는 반드시 둘 다 돌립니다.

`scripts/orca_taskctl.py expand` 는 쓰기 범위가 요구하는 능력에 맞는 명령만
붙입니다. 문서 전용 범위에는 pytest 를 붙이지 않고, `frontend/` 가 있으면
frontend 검증을, Dockerfile 이나 compose 가 있으면 각 검증을 붙입니다. Capsule
을 손으로 쓸 때는 아래 표를 보고 직접 적어야 합니다.

Level 1 게이트 3 은 변경 파일이 요구하는 **검증 능력(capability)** 을 계산하고,
그 능력을 덮는 명령이 없으면 `--strict` 에서 실패합니다. 영역 하나로 묶으면 그
영역의 아무 명령이나 하나만 통과해도 덮인 것이 되므로 능력 단위로 봅니다.

| 변경 대상 | 요구 능력 | 덮는 명령 |
| --- | --- | --- |
| `frontend/**` | `frontend_test`, `frontend_build` | `npm --prefix frontend run test` / `... run build` |
| `Dockerfile*`, `.dockerignore` | `docker_build:<컨텍스트>` | `docker build ... <컨텍스트>` |
| `docker-compose*.yml` | `compose_config` | `docker compose config -q` |
| `.github/workflows/*.yml` | `workflow_lint` | `uv run actionlint` |
| `src/**/*.py` | `backend_pytest`, `backend_mypy` | `uv run pytest ...`, `uv run mypy src` |
| `scripts/**/*.py` | `backend_pytest`, `backend_mypy` | `uv run pytest ...`, `uv run mypy src` |
| 그 밖의 코드 | `backend_pytest` | `uv run pytest ...` |
| 문서(`.md`/`.rst`/`.adoc`) | 없음 | - |

`npm run lint` 처럼 능력 대응이 없는 스크립트는 실행은 되지만 아무 능력도 덮지
않습니다. test 와 build 를 함께 수행하는 통합 스크립트를 쓰려면 게이트의
`NPM_SCRIPT_CAPABILITIES` 에 이름을 등록합니다.

**Docker 는 AGENTS.md 4장의 공유 자원입니다.** docker 검증이 붙는 Task 는
`shared_resources` 에 `docker` 를 `exclusive` 로 선언해야 합니다.
`orca_taskctl.py expand` 가 능력 판정에서 이를 자동으로 붙이지만, Capsule 을
손으로 쓸 때는 직접 적어야 합니다. 쓰기 범위에 docker 가 없어도 검증 명령에
docker 를 직접 적으면 점유가 잡힙니다.

**docker_build 능력은 빌드 컨텍스트별로 갈립니다.** 루트 `.dockerignore` 가
`frontend/` 를 제외하므로 `docker build .` 은 `frontend/Dockerfile` 을 읽지도
않습니다. 컨텍스트를 구분하지 않으면 루트 빌드 하나가 모든 Dockerfile 을
검증한 것이 됩니다.

```bash
docker build -t refac-bid-box-root:orca-gate .           # docker_build:.
docker build -t refac-bid-box-frontend:orca-gate frontend # docker_build:frontend
```

셸 스크립트(`.sh`)는 저장소에 파일이 없어 별도 능력을 두지 않습니다. 러너
없는 능력을 미리 만들면 첫 파일이 생기는 순간 게이트가 교착합니다. 셸 스크립트를
도입할 때 shellcheck 와 함께 능력을 추가합니다.

실행되는 명령은 허용 목록(`uv run pytest ...`, `uv run mypy ...`, `npm ci`, `npm run <script>`,
`docker build`, `docker compose config`, `uv run actionlint`)으로 제한되며,
그 밖의 문자열은 게이트 3 실패로 거부됩니다.

#### 검증 결과는 실행기로 채웁니다 (`orca_run_verification.py`)

워커가 `worker_done.json` 의 `verification` 을 손으로 적으면 게이트 6 이 재실행
건수와 대조할 때 불일치가 나고, 통과하더라도 근거가 기억에 남습니다. Capsule 의
`verification_commands` 를 실제로 실행해 보고서를 채우는 실행기를 씁니다.

```bash
python3 scripts/orca_run_verification.py \
  --capsule .orca/capsules/<task_id>/capsule.yaml \
  --report .orca/capsules/<task_id>/worker_done.json
```

- 각 명령을 순서대로 실행하고 `command`, `result`(ANSI 제거 요약 줄), `exit_code`,
  `passed`, `failed`, `skipped` 를 기록합니다. 실패한 명령이 있어도 멈추지 않습니다.
  실제로 일어난 일을 그대로 남기는 것이 목적입니다.
- 실행 여부는 게이트 3 과 **같은 판정 함수**(`parse_verification_command`)가 정합니다.
  허용 목록 밖 명령은 셸로 넘기지 않고 실행하지 않으며, `exit_code 126` 과
  `executed: false`, 거부 사유가 담긴 `result` 로 기록합니다. 실행 인자도 게이트 3 이
  만든 `shlex` 인자 목록을 그대로 씁니다.
- `changed_files` 도 `git diff --name-only <base>...<branch>` 로 계산합니다. gitignore
  대상(`.orca/evidence` 등)은 강제 add 되어 있어도 제외합니다.
- 보고서가 없으면 `ORCA_WORKER_DONE_V2` 뼈대를 만들어 쓰고, 있으면 `verification` 과
  `changed_files` 만 덮어씁니다. 나머지 필드는 워커가 채웁니다.
- 종료 코드는 모든 명령이 0 이면 0, 하나라도 실패하면 1 입니다. 실패를 통과로
  바꾸지 않으므로 게이트 6 이 보고서를 대조할 때 그대로 드러납니다.
- 실행 뒤 값은 고치지 않습니다. 고쳐야 할 사유가 있으면(예: 환경 문제) 그 사실을
  `blocking_issues`·`remaining_risks` 에 적고 `escalation` 으로 보고합니다.

#### 게이트 11 (실패→통과 증명)

새 시험이 **기준(base) 코드에서는 단언 실패**하고 브랜치에서는 통과해야 병합됩니다.
차단 모드이며 `proven` 만 통과합니다. Intent 에 `tdd: required` 또는
`tdd: exempt(<사유>)` 를 적고, 키가 없으면 `unspecified` 로 `required` 와 같게 취급합니다.

| verdict | 조건 | 판정 |
| --- | --- | --- |
| `proven` | 기준에서 단언 실패, 브랜치 전부 통과 | `pass` |
| `not_proven`·`collection_only` | 기준에서도 통과, 또는 수집·import 오류만 | `fail` |
| `branch_failed`·`error`·`no_tests` | 브랜치 실패, 도구 오류, `src/` 변경인데 대상 시험 0개 | `fail` |
| `exempt` | `docs`·`chore`·`refactor`·`test` 커밋만이고 `src/` 변경 없음 | `skipped` |
| `exempt_declared` | Capsule 의 `tdd: exempt(<사유>)` 선언 | `skipped` |

`fail` 은 strict 증거가 남지 않아 병합 훅이 막습니다. `tdd: exempt(<사유>)` 는 사유를
남기고 통과하며 리뷰어가 사유의 타당성을 봅니다. 새 심볼은 시험 함수 **안에서**
import 하십시오. 시험 파일 맨 위 import 는 기준 코드에서 수집 오류(`collection_only`)가
됩니다. 상세는 `docs/ops/orca_task_capsule_v2.md` 2.3 절을 참조하십시오.

#### 게이트 12 (리뷰 회차 상한)

같은 원 Task 에 대한 리뷰·재작업은 **3회차까지**입니다. 4회차부터는 반려를
되풀이하는 신호로 보고 기본 거부합니다.

| 지점 | 동작 |
| --- | --- |
| `orca_taskctl.py rework` | 회차 상한을 넘는 재작업 Task 발급을 거부하고, 접근 재검토 안내를 냅니다 (종료 코드 5). 반려 기록을 쓰기 전에 판정하므로 거부된 요청은 상태를 남기지 않습니다. |
| `orca_taskctl.py create` (리뷰 Intent) | 같은 원 빌더 Task 의 4회차 리뷰 Task 생성을 거부합니다 (종료 코드 5, `review_round_limit_exceeded`). Capsule 을 만들기 전에 판정합니다. |
| Level 1 게이트 12 | `role: reviewer` Capsule 은 `review_target_task_id` 로 원 빌더 계보를 세고, 대상이 없으면 회차를 셀 수 없으므로 `fail`(required) 입니다. 빌더 Capsule 은 `task_id` 계보로 세며, 상한을 넘은 Task 는 `fail`(required) 입니다. Capsule 이 없으면 `skipped`(not required) 입니다. |

회차는 `task_id` 의 `_rework` 접미사 개수로 세지 않습니다. 리뷰 Task 는 발급 시
Capsule 에 원 빌더 Task 를 `review_target_task_id` 로 남기고(`target_task` 계열
필드나 `deps` 가 있으면 `create` 가 자동으로 채웁니다), 회차는 그 연결을 따라
**원 빌더 Task 기준**으로 셉니다. 이름을 새로 붙여 발급한 리뷰 Task 도 같은 계보에서
회차가 늘어납니다. 접미사 계보만 보던 시절에는 `create` 로 새 이름을 붙이면 상한이
통째로 우회됐습니다. Capsule 디렉터리의 `rejection.json` 수는 하한으로 쓰입니다.
대상 없는 `role: reviewer` Intent 는 `create` 가 `review_target_missing`(종료 코드 5)
으로 거부하고, 대상 없는 reviewer Capsule 은 게이트 12 가 `fail` 입니다. 대상을
비워 두면 회차 집계 자체가 건너뛰어져 상한이 무력해지기 때문입니다.
의식적으로 연장하려면 `--allow-rework-round-exceed` 를 **재작업·리뷰 발급과 게이트
양쪽**에 넣고, 연장 사유를 완료 보고에 적습니다. 플래그 없는 연장은 상한을 없애는
것과 같습니다.

#### 게이트 0 (위험 등급 정책 및 Run 바인딩)

Task 생성 전(`orca_taskctl.py create`)에 Intent 의 쓰기 범위(`scope`)와 위험도(`risk`),
현재 코디네이터의 Run 바인딩을 검증하는 **사전 게이트**입니다.

**정책 파일**: `.agents/policies/risk_tiers.yaml`
**구현 모듈**: `scripts/orca_risk_tier.py`
**검증 진입점**: `validate_intent_risk_tier(intent)`

| 단계 | 설명 |
| --- | --- |
| 1. 쓰기 범위 → 바닥 등급 | `scope_tier_floor` 패턴 매칭으로 최소 등급(`explore`/`routine`/`core`) 판정 |
| 2. Intent risk → 등급 변환 | `risk_to_tier`: `low`→`explore`, `medium`→`routine`, `high`→`core` |
| 3. 하한 검사 | `reject_below_floor`: Intent 등급 < 바닥 등급이면 거부 (종료 코드 6) |
| 4. Run 바인딩 확인 | `run_id` 명시 시 `run-current` 생략, 미지정 시 `orca orchestration run-current --json` 조회 (실패하면 `create` 는 경고 후 진행) |
| 5. 예외 처리 | 리뷰어 역할은 항상 `explore`, 문서 전용 면제(`tdd: exempt(문서)` + `docs/**`)는 `explore` 허용 |
| 6. 승인 수준 강제 | `core` 등급은 `--allow-core` 명시 승인 필수 (없으면 종료 코드 6), 모델 하한 미달/미기재는 경고 |

**종료 코드**:
- 0: 검증 통과
- 6: 위험 등급 하한 미달 또는 core `--allow-core` 미승인

**스킵 옵션**: `--skip-risk-tier` (운영 Intent 에서 비권장)

정책 상세는 `.agents/policies/risk_tiers.yaml` 과 `docs/ops/orca_task_capsule_v2.md`
"위험 등급 정책 (게이트 0)" 절을 참조하십시오.

### 2.2 워커 창은 현재 워크트리 하위 세션이 기본입니다

공식 스킬의 기본 배치는 `worker-start --worktree current` 입니다. 새 에이전트
세션을 **현재 워크트리**에 만들어 왼쪽 하위 세션에 보이게 합니다. 병렬 작업도
새 git 워크트리가 아니라 같은 트리의 새 터미널입니다.

새 워크트리는 사용자가 요청하거나, 같은 체크아웃을 공유하면 충돌할 때만
만듭니다. 만들기 전에 그 충돌을 말합니다. 독립·병렬·편의만으로는 나누지
않습니다. 그때 격리 트리는 `orca worktree create` 또는
`worker-start --worktree new-child` 로 만듭니다. `git worktree add` 로 만든
트리는 `orca worktree list` 에 잡히지 않아 코디네이터가 실제 점유 상태를 볼
수 없습니다.

이미 수동으로 만든 트리가 있으면 **Task 사양의 공유 자원 항목에 경로를 적어**
다른 섹션이 그 경로를 건드리지 않게 합니다. 작업이 끝나면 `git worktree remove`
로 정리하고 그 사실을 `worker_done` 에 남깁니다.

### 2.3 격리 트리의 알려진 검증 예외

격리 작업 트리에는 `.gitignore` 대상 산출물이 없습니다. 이 저장소에서는
`data/model_files/*/model.bin` 과 `chroma_db/` 가 여기 해당합니다.

    tests/test_data_preservation.py::test_model_bin_files_exist
    tests/test_data_preservation.py::test_chroma_db_exists

**이 둘이 격리 트리에서 실패하는 것은 정상입니다.** 주 저장소에서 해당 테스트만
단독 재실행해 통과를 확인하고, `worker_done` 에 그 사실을 함께 적습니다. 이
예외를 모르면 오탐으로 후속 Task 가 차단됩니다.

세 번째 예외는 문서 링크 검사입니다. `docs/analysis/` 의 일부 보고서가
`.orca/capsules/` 아래 Capsule 을 링크하는데 그 디렉터리는 gitignore 대상이라
워크트리에 따라오지 않습니다. 그래서 다음 한 건이 격리 트리에서만 실패합니다.

    tests/test_validate_doc_links.py::test_cli_execution

**주 저장소에서는 통과합니다.** 2026-09-07 에 워커 3대의 전량 테스트가 전부 이
한 건으로만 실패했고, 셋 다 브랜치 변경과 무관했습니다.

2026-09-07 에 이 예외를 없앴습니다. 그 문서가 Capsule 을 마크다운 링크가 아니라
인라인 코드로 참조하도록 고쳤고, 다른 보고서 열 곳은 원래부터 인라인 코드 방식이라
같은 문제가 없었습니다. **`docs/` 에서 `.orca/` 아래를 링크하지 마십시오.**

### 2.3.1 원문 조사 워커의 워크트리 준비

원문을 조사하는 워커의 워크트리는 다음 명령으로 준비하십시오.

    python3 scripts/orca_prepare_worktree.py <워크트리> --repo <주 저장소> --capsule <Capsule> --with-sources

`data/sources/qualification/files/` 는 `.gitignore` 대상이라 `--with-sources` 없이
만든 격리 트리에는 따라오지 않습니다. 2026-11-15 에 원문 재탐색 워커가 이 누락을
모르고 대구 223호와 충남 신구대비표 2건을 "저장소 미보유" 로 오판했습니다.

### 2.4 서빙 모델을 로드하는 작업은 주 저장소에서 돌리십시오

같은 이유로 **`data/model_files/*/model.bin` 을 읽는 스크립트는 격리 트리에서
동작하지 않습니다.** `ModelRegistry` 가 워크트리 루트 기준으로 경로를 잡아
"모델 파일을 찾을 수 없습니다" 로 전부 실패합니다.

    격리 트리에서 가능     parquet 만 읽는 측정, 학습, 문서 작업
    주 저장소에서만 가능   운영 경로 평가, 쌍대 검정, 승격, 서빙 실측

`compare_servc_models_paired.py`, `eval_servc_asof.py`,
`measure_serving_model.py` 가 후자입니다. 이 작업들은 서빙 루트라는 **공유
자원을 점유**하므로 Task 로 등록해 소유권을 명시하십시오.

### 2.5 워커의 DB 조회는 전용 실행기로만 시키십시오

**워커에게 `docker exec ... mysql` 을 손으로 조립하게 하지 마십시오.** 자동 승인은
읽기 전용 `mysql -e` 만 허용하는데, 워커가 형태를 조금만 바꾸면(`sh -c` 로 감싸기,
환경변수 참조 방식 변경) 화이트리스트를 벗어나 **질의마다 사람 승인을 기다립니다.**
2026-09-01 에 낙찰하한율 조사 워커가 이 지점에서 반복해서 멈췄습니다.

```bash
uv run python scripts/db_readonly_query.py --sql "SELECT COUNT(*) FROM bid_results"
uv run python scripts/db_readonly_query.py --sql "SHOW TABLES" --format json --limit 50
```

`uv run python scripts/...` 는 기본적으로 승인 대상이 **아닙니다.** `uv` 는
`uv run pytest` 만 허용하는 분기에 걸립니다. 이 실행기는 `orca_auto_approve.py` 의
`UV_RUN_ALLOWED_SCRIPTS` 화이트리스트에 등록해 열어 두었습니다. **다른 스크립트를
그 목록에 넣을 때는 그 스크립트가 스스로 쓰기를 막는지 확인하십시오.**
실행기는 `SELECT`·`SHOW`·`EXPLAIN`·`DESC`·`WITH` 로 시작하는 **단일 문장만** 통과시키고,
세미콜론 다중 문장과 `INTO OUTFILE` 같은 우회를 거부하며, `READ ONLY` 트랜잭션으로
드라이버 수준에서도 쓰기를 막습니다.

Capsule 의 `ground_truth` 에 이 명령 형태를 못 박으십시오. 형태를 자유롭게 두면
워커는 매번 다른 명령을 만들어 냅니다. 2026-09-01 에 "docker compose exec 형태를
쓰라" 고 적었는데도 워커가 `docker exec -i ... sh -c '...'` 로 감싸 반복해서
막혔습니다. **허용 형태만 적지 말고 금지 형태와 그 이유를 함께 적으십시오.**

**운영 스키마에 시험 행을 넣지 마십시오.** 동시성·부하 실험처럼 행이 필요한 작업은
`tests/test_mysql_concurrency.py` 처럼 전용 스키마를 만들고 끝날 때 DROP 합니다.
2026-09-19 에 하니스 작업이 운영 `bid_results`·`bid_announcements` 에 `DBG-*` 행 20건을
남겼고, 일주일 동안 기관 통계·요약·비교 스냅샷·드리프트 기준 분포에 섞였다가
2026-09-26 에 백업 후 삭제하고 재집계했습니다(`docs/analysis/dbg_rows_origin_20260926.md`).
Capsule 에는 "운영 DB 쓰기 금지, 필요하면 전용 스키마" 를 `forbidden` 으로 적으십시오.

Intent 에 그대로 붙여 넣을 문장입니다.

```yaml
ground_truth:
  - "재조사 불필요: DB 조회는 반드시 uv run python scripts/db_readonly_query.py --sql \"<질의>\" 형태만 쓴다. docker exec, docker compose exec, mysql 을 직접 부르지 말라. sh -c 로 감싸지 말라. 그 형태들은 자동 승인 대상이 아니라 질의마다 사람 승인을 기다리게 되어 작업이 멈춘다."
  - "재조사 불필요: 실행기는 SELECT, SHOW, EXPLAIN, DESC, WITH 로 시작하는 단일 문장만 받는다. 세미콜론으로 여러 문장을 이어 붙이면 거부된다. 질의를 나누어 여러 번 실행하라."
  - "재조사 불필요: 결과가 많으면 --limit 로 조절하고 기계 판독이 필요하면 --format json 을 쓴다. 기본 상한은 200행이다."

review_checklist:
  - id: raw_db_command
    question: db_readonly_query.py 를 거치지 않고 docker 나 mysql 을 직접 불렀는가
    defect_when: yes
    how: 보고와 터미널 이력에서 docker exec, docker compose exec, mysql 을 검색한다
```

### 2.6 규칙 변경 병합은 판정 비교로 수용한다

규칙 변경 병합의 합격 기준은 대상 판정 비교입니다. `main` 에서 기준 스냅숏을
뜨고 작업 브랜치에서 같은 명령을 돌린 뒤, 차이를 대상 목록과 대조해 종료 코드
0 을 확인합니다.

    # 주 저장소(main)에서 기준을 뜹니다. 주 저장소에서 브랜치를 바꾸지 않습니다.
    uv run python scripts/judge_snapshot_diff.py dump --output <기준.tsv>
    # 작업 브랜치의 워크트리에서 같은 명령으로 변경을 뜹니다.
    uv run python scripts/judge_snapshot_diff.py dump --output <변경.tsv>
    uv run python scripts/judge_snapshot_diff.py diff <기준.tsv> <변경.tsv> --expect <대상 목록>

2026-11-15 에 규칙 변경 병합마다 전체 판정을 비교해 의도 밖 변경까지 막히는 일이
있었고, 그 비교를 `scripts/judge_snapshot_diff.py` 로 정식화했습니다.

### 2.7 원문 판정은 원문 줄 인용으로 남기십시오

원문 판정 기록을 "준용 근거 확인" 같은 요약으로 남기지 마십시오. 원문 파일의 줄
인용을 함께 적고, 조달청 기준 준용, 지방계약 법령·행안부 기준 준용, 같은 예규
안의 별표 선택을 구분해 적습니다. 세 가지는 서로 다른 근거입니다.

2026-11-15 에 이 구분 없이 적힌 "준용 근거 확인" 을 믿고 조달청 준용 9건을
구현했다가 되돌렸습니다. 판정 기록에는 문서 경로와 줄 번호를 남깁니다.

### 2.8 시간 측정은 무부하 확인 뒤에 한다

시간·지연·처리량·메모리(RSS)를 재는 스크립트는 측정을 시작하기 전에
`scripts/measurement_quiet_guard.py` 의 `require_quiet_host` 를 거칩니다. pytest,
mypy, 프런트 시험·빌드, Level 1/premerge 게이트, 판정 비교, 다른 측정이 같이
돌고 있으면 검사기가 측정을 거부합니다(종료 코드 3). 결과를 JSON 으로 쓰는
스크립트는 판정 내역을 `host_quiet_check` 키로 남깁니다.

워커 Intent 에 적는 측정 명령에는 `--wait-quiet 2400` 을 붙입니다. 다른 검증이
끝나기를 최대 40분 기다린 뒤 조용해졌을 때만 측정합니다.

2026-11-29 Meilisearch 재측정에서 pytest 종료만 기다리고 측정했는데 다른
워크트리의 Level 1 게이트(mypy, npm build, vitest)가 같이 돌아 2회차(따뜻한
상태)까지 2,314ms 로 오염됐습니다. 무부하 재측정의 중앙값은 13ms 였습니다.
pytest 하나만 기다리는 것으로는 부족합니다.

`--allow-concurrent-load` 는 사유를 완료 보고에 적을 때만 씁니다. 우회한 결과는
정본 근거가 아닙니다. 새 `benchmark_*`/`measure_*` 스크립트가 검사기를 빠뜨리면
`tests/test_measurement_quiet_guard_20261129.py` 가 실패합니다.

### 2.9 검사기 import 는 저장소 루트 삽입 뒤에 한다

`python scripts/<x>.py` 로 실행하면 `sys.path[0]` 은 `scripts/` 이므로 저장소 루트가
경로에 없습니다. 측정 스크립트가 `from scripts.measurement_quiet_guard import ...`
를 루트 삽입보다 먼저 두면 검사기를 불러오지 못해 호스트 실행을 컨테이너 실행으로
오판하고 측정을 거부합니다(2026-11-29 `measure_meili_ranking.py`, 종료 코드 3).

저장소 루트 삽입은 `scripts.*` 를 쓰는 첫 import 앞에 둡니다. 컨테이너 표준입력
실행처럼 `__file__` 이 없는 경우에만 import 실패 분기로 갑니다. 강제 장치는
`tests/test_measurement_quiet_guard_20261129.py` 의
`test_guarded_scripts_import_guard_under_script_execution` 이며, 검사기를 적용한
모든 스크립트를 `sys.path[0]=scripts/` 조건으로 하위 프로세스에서 로드해 검사기
import 성공을 확인합니다.

### 2.10 정본 스킬 영수증은 코디네이터 세션별로 나뉩니다

`orca_taskctl.py` 의 생성·Dispatch 계열 명령은 정본 스킬 영수증을 확인합니다.
영수증 파일은 `.orca/skill_receipts/<코디네이터 핸들>.json` 으로 **세션별**입니다.

- 두 코디네이터 세션이 동시에 일해도 서로의 영수증을 덮어쓰지 않습니다. 단일 파일
  `.orca/skill_receipt.json` 을 쓰던 시절에는 나중 세션의 발급이 앞 세션 영수증을
  지워, 앞 세션이 `receipt_missing` 으로 막혔습니다(2026-11-28 사고).
- 검증은 현재 세션 파일을 먼저 봅니다. 세션 파일이 없다고 다른 세션 파일로
  통과하지 않으며(`receipt_missing`), 기존 단일 파일은 마이그레이션용으로만 읽고
  핸들이 다르면 `coordinator_handle_mismatch` 로 거부합니다.
- 발급·검증은 계속 `sha256` 과 `appVersion` 을 실시간 대조합니다. 세션 분리는
  덮어쓰기만 막고 stale 영수증을 통과시키지 않습니다.

```bash
python3 scripts/orca_skill_receipt.py issue    # 현재 세션 파일 발급 + 본문 주입
python3 scripts/orca_skill_receipt.py verify --json
```

## 3. 감독 절차

1. 각 Task는 **`orca orchestration worker-start --worktree current` 로 Dispatch합니다.** 이것이 감독 경로이며 현재 워크트리에 새 에이전트 터미널을 만들고 readiness·dispatch 를 한 번에 묶고 `launch.effective` 를 receipt 로 돌려줍니다. **기동 실패가 즉시 드러나는 유일한 경로입니다.** 사용자가 왼쪽 하위 세션에서 워커를 보게 하려면 이 기본값을 유지합니다. `--worktree new-child` 는 사용자가 요청하거나 체크아웃 충돌을 말한 뒤에만 씁니다. 사용자 요청에 모델·추론 수준이 있으면 `--model`·`--effort` 로 반영하되, `--effort` 는 `--model` 과 함께여야 하고 둘 다 `--terminal` 과는 못 씁니다.
   - **`dispatch --inject` 를 기본으로 쓰지 마십시오.** 공식 스킬이 명시하듯 그 경로는 **의도적으로 비감독**이라 `worker_dispatches` 행을 만들지 않고, `worker-stop`·`worker-abandon` 이 그 프로세스를 닫지 못하며, `worker-release` 는 `no_owned_resource` 로 돌아옵니다. 저수준 argv 나 특수 토폴로지가 꼭 필요할 때만 고르고, **비감독을 선택했다는 사실을 인수인계에 적으십시오.**
   - 기동 뒤에는 receipt 를 읽습니다. `ready` 와 setup `running` 은 정상이고, 실패나 미상은 종료 코드가 0 이 아닙니다. `stage`·`effects`·`residualResources` 를 보고 판단하며 **추측으로 재시도하지 않습니다.**
   - 실패한 워커를 대체할 때는 `worker-start --task <task> --retry-of <dispatch>` 를 씁니다. 배치는 상속되지 않으므로 `--worktree` 와 `--agent`/`--terminal` 을 명시합니다.
   - 워커 출력은 `worker-read --dispatch <id> --limit 50` 으로 읽습니다. 터미널 핸들을 따로 추적하지 마십시오(3.2 절).
2. Dispatch 생성 직후 **워커가 지시를 실제로 받았는지**를 워커 쪽에서 확인합니다. `task-list`와 `dispatch-show`는 Orca 기록만 보여주므로 근거가 되지 않습니다. `dispatch --inject`가 `ok: true`를 반환하고 Task가 `dispatched`로 바뀌어도 전달은 실패할 수 있습니다. `orca terminal read --terminal <handle>`로 프롬프트가 비어 있지 않고 워커가 응답 중인지 확인합니다.
3. 기동 후 2분 안에 2번 확인을 하고, 이후 커밋 0건과 미커밋 변경 0건이 5분 이상 이어지면 정체로 판정해 터미널 출력을 다시 읽습니다. 진행 중이라고 보고하기 전에 이 확인을 거칩니다.
4. 장시간 작업은 터미널 출력만으로 완료라고 판단하지 않습니다. 코디네이터는 `check --wait --types worker_done,escalation,question`으로 상태를 기다립니다.
5. 워커는 검증이 끝난 뒤 **`ORCA_WORKER_DONE_V2` 계약**에 따라 `worker_done`을 정확히 한 번 전송합니다. 본문에는 3문장 요약(수행 내역, 발견 사항, 잔여 리스크)과 파일 아티팩트 경로를 명시합니다.
6. `worker_done`을 수신한 뒤 코디네이터는 결정론적 기계 검증과 독립 리뷰어 워커(`ORCA_REVIEW_DONE_V2`) 감사를 거쳐 핵심 diff를 검토한 후 다음 의존 Task를 시작합니다.
   - 반려 후 재작업은 완료된 Task 에 태우지 않습니다. 2차 `worker_done` 이 거부되어(`Rejected worker_done`) 반려 사유와 수용 판정이 이력에서 사라집니다. Task 를 `ready` 로 되돌려 재 Dispatch 하거나 재작업용 Task 를 새로 만들고, 새 `report_path` 를 함께 전달합니다.
7. 실패·차단은 완료로 바꾸지 않습니다. `escalate_when` 조건에 해당하면 워커는 스스로 범위를 넓히지 않고 `escalation` 또는 `question`으로 보고하며, 코디네이터가 추가 범위를 승인하거나 Task Capsule을 갱신합니다.

### 3.1 배정은 코디네이터 토큰을 기준으로 정합니다

**워커 풀은 여러 개이고 서로 독립이지만 코디네이터는 하나입니다.** 코디네이터가 마르면 조율 전체가 멈추므로, 배정의 첫 기준은 작업 난이도가 아니라 위임했을 때 코디네이터 토큰이 실제로 줄어드는지입니다.

| 작업 유형 | 처리 |
| --- | --- |
| 100줄 이상 분석·감사·측정 보고서, 낯선 코드 탐색이 섞인 작업 | **위임합니다.** 이득이 큽니다 |
| 긴 측정 실행 자체 | **위임하지 않습니다.** 배경 실행이 더 쌉니다 |
| 50줄 이하 짧은 판정 문서 | **위임하지 않습니다.** 부대 비용이 쓰는 비용과 비슷합니다 |
| 산출물 검증, 병합 판정, 게이트·승격 기준 제정, 되돌리기 어려운 조작 | **위임 금지** |

풀 배정 원칙입니다. 한 풀이 마르면 작업 등급을 낮추기 전에 **다른 풀의 같은 등급 모델을 먼저 확인합니다.**

| 풀 | 배정 |
| --- | --- |
| Codex (`gpt-5.6-sol`, effort `high`) | 기본 코디네이터. 워커로 쓰지 않습니다 |
| Claude 구독 | 예비 코디네이터. 한도 여유가 있을 때만 수동 전환하며 워커로 쓰지 않습니다 |
| Antigravity Google (Gemini Flash) | 주력 워커. 분석·감사·측정·절차적 구현 |
| Antigravity Claude 계열 | 별도 풀이며 허용량이 적습니다. 판정 품질이 필요한 작업 |
| OpenCode 무료 (`opencode/nemotron-3.5-lightning-free`) | 실패해도 손실 없는 병렬 조사. 임계 경로 금지 |
| Cerebras (`cerebras/gpt-oss-120b`, 컨텍스트 65K) | 읽기 범위가 Capsule 로 이미 좁혀진 조사. 프로젝트 전체 탐색 불가 |

무료 풀은 **자동 선택 대상이 아닙니다.** `scripts/orca_model_router.py` 는 역할이 `builder` 또는 `investigator` 이고 위험도가 `low` 일 때만 `--allow-free` 로 엽니다. 쓰기 범위가 있으면 병합 전 검증 경고를 남기며, `reviewer` 는 임계 경로라 개방하지 않습니다. 산출물은 반드시 재검증합니다. 상세는 [`docs/ops/orca_control_plane_tools.md`](orca_control_plane_tools.md) 4.3.1 절입니다.

위임하기로 정했으면 **사양이 코디네이터 비용을 결정합니다.** 사양을 Task Capsule v2로 자족적으로 작성하고 `README.md`·`AGENTS.md`·`SKILLS.md` 재독을 금지하며, 확정 사실은 "재조사 불필요" 로 명시하고, 보고 항목(커밋 수·해시, 회차별 값, 대표값, 판정, 차단 사유)을 지정합니다. 수치는 코디네이터가 한 명령으로 재계산할 수 있는 형태로 요구하고, 원시 출력은 워커 문서에 두어 코디네이터 컨텍스트에 넣지 않습니다.

**위임 절감률은 50~60% 이며 90% 가 아닙니다.** 검증이 필수이기 때문입니다. 2026-08-14 세션에서 워커 4대의 산출물 4건 모두에 오류가 있었고 전부 코디네이터 검증에서 발견됐습니다. 위임 이득을 계산할 때 검증 비용을 빼지 마십시오. 상세는 [`docs/ops/orca_orchestration_playbook.md`](orca_orchestration_playbook.md) 4장입니다.

### 3.2 코디네이터 토큰을 태우는 것은 작업량이 아니라 왕복 횟수입니다

도구를 한 번 호출할 때마다 **그 시점까지의 대화 전체가 다시 전송됩니다.** 그래서
비용은 한 일의 양이 아니라 호출 횟수에 비례해 누적됩니다. 2026-08-19 세션에서
수정 9건을 처리하는 동안 도구를 70회 넘게 호출했고, 그 대부분이 아래 네 가지로
줄일 수 있는 것이었습니다.

| 낭비 | 대신 할 것 |
| --- | --- |
| 검증 명령을 한 줄씩 따로 실행 | 보고 검증·게이트·diff 를 **한 호출로 묶기** |
| 워커 터미널을 반복해서 읽기 | **git 관찰 가능 조건**으로 배경 대기 |
| 출력을 `tail` 로 통째로 받기 | python 한 줄로 **필요한 필드만** 추출 |
| 지시 준비를 틀려 정정 왕복 | Dispatch 전 점검표(3.3)를 먼저 통과 |

**워커 터미널을 폴링하지 마십시오.** 터미널 출력은 ANSI 장식과 넓은 여백이 대부분이라
정보량 대비 가장 비쌉니다. 진행 여부는 터미널이 아니라 저장소 상태로 봅니다.

```bash
# 나쁨: 상태를 알 때까지 반복해서 읽는다
orca terminal read --terminal <handle> | tail -20   # 여러 번

# 좋음: 커밋이 생길 때까지 배경에서 기다린다 (알림 1회)
until [ -n "$(git -C <worktree> log --oneline main..HEAD)" ]; do sleep 15; done
```

터미널 읽기는 **도달 확인(3장 2번), 정체 판정, 권한·질문 모달 처리** 세 경우에만 씁니다.

**출력은 문맥에 넣기 전에 줄이십시오.** 게이트와 테스트 출력은 판정 몇 줄이면 충분합니다.

```bash
# 나쁨
python3 scripts/orca_run_reviewer.py ... --json | tail -25

# 좋음
python3 scripts/orca_run_reviewer.py ... --json | python3 -c "
import json,sys; d=json.load(sys.stdin)
print(d['exit_code'], d.get('effective_verdict'), d.get('violations'))"
```

**이미 읽은 파일을 다시 읽지 마십시오.** 계약이나 형식을 확인할 일이 생기면 외부 문서를
시행착오로 받아 오지 말고 **저장소의 검증기 소스를 직접 읽습니다.** 정본이 거기 있습니다.

### 3.2.1 감시는 도구로 합니다 (`orca_worker_watch.py`)

**Dispatch 한 워커의 감시는 사용자가 지시해야 하는 일이 아니라 상시 의무입니다.**
지침으로만 두면 지켜지지 않습니다. 2026-08-26 세션에서 워커가 CLI 만족도 설문
프롬프트에 막혀 있었고, 부팅이 `not signed in` 에서 멈춘 사례가 세 번 있었으며,
그 중 일부는 사용자가 먼저 발견했습니다.

**상시 감시 자동 기동은 워커 기동 절차의 필수 강제 조항입니다.** `scripts/orca_taskctl.py dispatch` 는 워커 기동 성공 시 상시 감시기(`scripts/orca_worker_watch.py --watch --respawn`)를 배경 프로세스로 자동 기동하며, 이미 실행 중이면 단일 인스턴스로 재사용합니다. 무제한 `--watch` 는 차단을 출력한 뒤에도 종료하지 않습니다. 한 워커의 회수 대기나 승인 대기가 다른 워커 감시를 끊지 않게 하기 위함입니다. 또한 권한 자동 승인 감시기 부착 실패 시 `dispatch` 는 fail-closed 원칙에 따라 기본값에서 즉시 거부(종료 코드 2)합니다. 의도적 우회는 명시 플래그(`--skip-auto-approve-check`) 지정 시에만 허용되며 경고가 남습니다.

```bash
python3 scripts/orca_worker_watch.py          # 사람이 읽는 요약 (1회)
python3 scripts/orca_worker_watch.py --json   # 기계 판독
python3 scripts/orca_worker_watch.py --watch  # 상시 감시 루프 (기동 시 자동 부착)
```

워커별 커밋 수, 미커밋 변경 수, 연결된 터미널, 차단 신호와 해제 방법을 한 번에
돌려줍니다. **종료 코드 1 은 사람 개입이 필요한 차단이 있다는 뜻입니다.** 그때는
조치 전에 다음 Task 를 Dispatch 하지 않습니다.

| 언제 | 무엇을 |
| --- | --- |
| Dispatch 직후 | 도달 확인과 함께 1회 |
| 진행·완료·차단을 사용자에게 보고하기 전 | 반드시 1회 |
| `worker_done` 을 ack 한 직후 | 완료 세션 회수. `python3 scripts/orca_settled_session_audit.py` |
| 대기 중 주기적으로 | 터미널 폴링 대신 이 명령으로 |

탐지하는 차단 신호는 신뢰 대화창(Antigravity·Cursor), 인증 정체, CLI 설문,
권한 요청, 진행 확인 프롬프트입니다. 화면 **끝부분만** 검사하므로 이미 승인하고
지나간 대화창을 차단으로 오판하지 않습니다.

**커밋 0 · 미커밋 0 이 계속되면 터미널을 직접 읽으십시오.** 도구는 이 상태를
정체로 단정하지 않고 참고로만 표시합니다. 조사 단계일 수도 있기 때문입니다.

### 3.3 Dispatch 전 점검표

지시 준비가 틀리면 워커당 정정 왕복이 한 번씩 더 들고, 권한 모달처럼 사람이 직접
개입해야 하는 상황도 생깁니다. **아래를 통과하기 전에 Dispatch 하지 마십시오.**

| 점검 | 이유 |
| --- | --- |
| Capsule 을 워크트리 안에 복사했는가 | `.orca/` 는 gitignore 대상이라 워크트리에 없습니다 |
| **워커에게 주는 경로가 전부 워크트리 상대 경로인가** | **절대 경로는 워커를 그 저장소로 데려갑니다.** 2026-08-23 에 서로 다른 CLI 의 워커 4대가 전부 주 저장소로 이동했고, 하나는 거기서 브랜치를 만들어 코디네이터의 병합 2건이 엉뚱한 브랜치에 쌓였습니다. `orca_taskctl.py` 가 기계로 강제하지만 Intent 의 `allowed_read_files` 와 `report_path` 는 작성자 책임입니다. `docs/ops/orca_do_not_repeat.md` 20장 |
| 지시문이 작업 트리 경계를 명시하는가 | "현재 작업 디렉터리를 벗어나면 계약 위반" 을 고지문에 넣습니다 |
| `task-create --spec` 의 Capsule 경로가 실제 경로인가 | 워커는 Capsule 고지문보다 TASK 블록을 먼저 읽습니다. 자리표시자를 남기면 없는 파일을 엽니다 |
| `review_checklist` 가 있는가 | 없으면 Level 2 를 실행할 수 없습니다. 항목 키는 `id`·`question`·`defect_when` 이고 `defect_when` 은 산문이 아니라 `yes`/`no` 극성입니다 |
| `.env` 를 워크트리에 배치했는가 | 10장 |
| `escalate_when` 에 사실 불일치 조항이 있는가 | `ground_truth` 가 틀릴 수 있습니다. 2026-08-19 에 "호출부는 3곳" 이 실제로 4곳이었고, 이 조항 덕에 드러났습니다 |
| 검증 명령이 acceptance 를 실제로 검사하는가 | 워커가 통과시킬 수 없는 사양은 왕복만 늘립니다 |
| 직전 completed Task 의 워커 터미널을 회수했는가 | 안 하면 `orca_settled_session_audit.py` 가 Dispatch 를 거부합니다 |
| 코드 수정 없는 재검증 Task 의 런처에 `--no-commit-notice` 를 붙였는가 | 빌더 역할 고지가 "반드시 커밋" 을 요구해 Capsule 의 커밋 금지와 충돌합니다. 2026-09-28 재검증 워커 2대가 모두 이 충돌을 질문했습니다 |
| **Intent 의 `industry_scope` 가 4개 업종 우선 원칙에 맞는가** | 과업 순위는 파견·경비·위생관리·유료직업소개 공고에 대한 효과로 정합니다(AGENTS.md 1장). `other(...)` 는 사용자 승인 근거가 있을 때만 씁니다. 2026-12-08 에 전체 빈도로 기술용역·폐기물 과업을 배정했다가 중단했습니다. `.orca/intents/` 의 builder·investigator Intent 에 키가 없으면 `create` 가 거부합니다 |
| 빌더 브랜치에 코디네이터 커밋(main 병합, 문서 수정)을 얹지 않았는가 | 게이트 6 이 빌더 보고의 건수·changed_files 를 HEAD 에서 재현해 실패합니다. main 반영이 필요하면 빌더에게 검증 전에 병합하게 하고, source_commit 은 병합 커밋 안에서 갱신합니다 |

`dispatch` 가 `terminal_not_settled` 로 종료 코드 3 을 내는 것은 **오탐입니다.** 판정이
Dispatch 전에 이루어지고 이후 재확인이 없습니다. `orca terminal read` 로 도달을 한 번
확인하고 진행하십시오.

### 3.4 `check --ack` 는 메시지 ID 가 아니라 배치 ID 를 받습니다

`orca orchestration check` 는 **배치(delivery) 단위**로 메시지를 돌려줍니다. 응답 최상위의
`deliveryId` 가 그 배치의 식별자이고, `messages[].id`(`msg_...`)는 배치 안의 개별
메시지입니다. **`--ack` 에 넘겨야 하는 것은 `deliveryId` 입니다.**

```bash
# 나쁨: 개별 메시지 ID 를 넘긴다
orca orchestration check --ack msg_88456b5c227b
#   -> stale_delivery: Delivery msg_... does not belong to this Run.

# 좋음: 배치 ID 를 넘긴다
orca orchestration check --ack delivery_869ead08c441
```

**오류 문구가 오해를 부릅니다.** "does not belong to this Run" 은 Run 바인딩 문제처럼
읽히지만 실제 원인은 식별자 종류가 틀린 것입니다. 2026-08-19 세션에서 이 문구를 보고
Run 을 전부 순회하며 재시도했고, 그동안 배달이 쌓여 같은 알림이 반복해서 떴습니다.

배치는 FIFO 로 하나씩 나옵니다. **한 번 ack 하면 다음 배치가 나오므로, 비어질 때까지
돌려야 합니다.**

```bash
while :; do
  out=$(orca orchestration check --json)
  did=$(echo "$out" | python3 -c "import json,sys; print(json.load(sys.stdin).get('result',{}).get('deliveryId') or '')")
  [ -z "$did" ] && break
  echo "$out" | python3 -c "
import json,sys
for m in json.load(sys.stdin)['result']['messages']: print(m['type'], m['subject'])"
  orca orchestration check --ack "$did" >/dev/null
done
```

**`check --wait` 를 `timeout N` 으로 감싸지 마십시오.** 이 Mac 에는 `timeout` 명령이 없어
orca 가 실행되지도 않고 `command not found` 로 즉시 끝납니다. 대기 상한은 `--timeout-ms`
로만 겁니다. `--wait` 는 15초마다 keepalive JSON 을 stderr 로 내므로 `2>&1` 로 합치지 말고
stdout 만 파싱하며, 파싱할 JSON 이 없으면 "빈 결과" 로 삼키지 말고 종료 코드와 원문을
출력하십시오. 2026-09-16 에 이 조합을 Orca 의 `--wait` 결함으로 오판했습니다.

**소진하지 않으면 `question` 을 놓칩니다.** 2026-08-19 에 워커의 `question` 이 두 번째
배치에 들어 있었는데, 첫 배치를 ack 하지 않아 정규 경로로는 보이지 않았습니다. 마침
터미널 출력에서 발견해 답했으나, 그러지 않았다면 워커가 응답 대기로 멈춰 있었을
것입니다. **배달 소진은 선택이 아니라 감독 절차의 일부입니다.**

## 4. 보고 및 완료 계약 (Worker Done v2 & Review Done v2)

### 4.1 아티팩트 보고서와 Orca 수명주기 통보의 분리 (필수 규칙)

> **핵심 원칙**:
> 상세 분석 문서(Artifact Report)는 Orca 수명주기 `worker_done` 통보를 **보강(augment)**하는 것이며, 결코 **대체(replace)**할 수 없습니다.

1. **상세 분석 및 측정 산출물**: 수십~수백 줄의 분석 결과, 벤치마크 데이터, 설계 근거는 `docs/analysis/`, `docs/ops/`, `data/benchmarks/` 등의 파일 아티팩트로 저장소에 커밋합니다.
2. **수명주기 완료 통보 (`worker_done`)**: 작업 완료 시 반드시 CLI 명령(`orca orchestration send --type worker_done ...`)을 실행해야만 Orca 런타임 상의 Task가 완료 처리되고 코디네이터가 후속 DAG 작업을 진행할 수 있습니다.
3. **컴팩트 페이로드 원칙**:
   - `worker_done` 명령의 `--body`는 반드시 3문장 이내의 요약(수행 내역, 발견 사항, 잔여 리스크)으로 작성합니다.
   - 대량의 로그, diff 전체를 본문에 복사하지 않고 `--report-path` 또는 아티팩트 경로로 전달합니다.
   - 코드 변경이 요구된 작업에서 커밋 수가 0(`commit_count: 0`)이면 `succeeded`를 전송하지 않고 `escalation`을 전송합니다.
   - 코디네이터는 보고 JSON 전문을 직접 읽지 않고 `python3 scripts/summarize_worker_done.py --report <보고> --capsule <Capsule>` 다이제스트로 수신합니다 (종료 코드: 0 계약 준수, 1 위반 있음, 2 파싱 실패).

### 4.2 3단계 검증 프로세스 (Builder -> Reviewer -> Coordinator)

코디네이터는 워커 산출물을 무검증 신뢰하지 않고 다음 3단계로 검증합니다.

1. **Level 1 (결정론적 기계 검증)**: 코디네이터가 `python3 scripts/orca_level1_gate.py` 단일 호출로 11대 게이트(변경 파일, 범위, 테스트, 규칙, 린터, 리뷰 보고, gitignore, 커밋 메시지, 금지 lockfile, 명령 실재성, 실패→통과 증명)를 한 번에 검증합니다 (종료 코드: 0 통과, 1 게이트 실패, 2 도구 오류).
   ```bash
   python3 scripts/orca_level1_gate.py --base main --branch <작업브랜치> --repo <워크트리경로> --tests '<대상 테스트>' --capsule <Capsule 경로>
   ```
   **게이트 10 은 변경 파일이 쓰는 명령의 옵션이 실재하는지 검사합니다.** 2026-09-19 에
   <!-- command-reality-ignore -->
   `docker compose up -d -e VAR=x app` 이 게이트·독립 리뷰·코디네이터 diff 검토를 모두
   통과해 병합됐습니다. `docker compose up` 에는 `-e` 가 없어 측정 하니스가 실행되지
   않는 상태였습니다. 문서가 이런 반례를 일부러 적어야 하면 같은 줄이나 앞 줄에
   `command-reality-ignore` 를 두어 그 줄을 검사에서 뺍니다. 세 검증 모두 명령의 **실재 여부**를 보지 않았기 때문입니다.
   게이트는 `docker`, `npm`, `gh`, `uv` 의 도움말과 대조하며, 실행기가 없으면 건너뛰고
   없는 스크립트 경로는 차단하지 않는 경고로만 보고합니다. 문서의 예시 경로가 병합을
   막지 않게 하기 위함입니다. 저장소 파이썬 스크립트를 부르는 명령, 즉 `uv run python`
   과 `python3` 과 `python` 뒤에 `scripts/*.py` 가 오는 형태는 백슬래시 줄 이음을 합친
   뒤 그 스크립트의 argparse 옵션을 AST 로 수집해 대조합니다. 옵션을 확정할 수 없는
   스크립트(파일 없음, 구문 오류, add_subparsers, 비상수 옵션 이름)는 위반이 아니라
   건너뜀으로 셉니다.

   이 두 도구는 2026-08-15 첫 실사용에서 실제 계약 위반 4건(필수 필드 누락: version, branch, commit_count, blocking_issues)을 검출했습니다.

#### 코디네이터가 직접 쓴 브랜치

워커 없이 코디네이터가 직접 쓴 브랜치도 병합 전에 최소 Capsule 을 만들어 게이트 2(쓰기 범위)와 게이트 3(검증 능력)을 강제합니다. 2026-09-23 커밋 `b05dc173` 은 빌더 Capsule 이 없어 게이트 2·3 이 skip 으로 건너뛰어졌습니다.

```bash
python3 scripts/orca_taskctl.py coordinator-capsule --slug <식별자> --objective "<목표>" --scope <경로> --scope <경로>
python3 scripts/orca_level1_gate.py --base main --branch <브랜치> --repo . --capsule .orca/capsules/coord_<식별자>/capsule.yaml --strict --record-evidence
```

`--strict --record-evidence` 는 판정이 `pass` 일 때 주 저장소 공통 `.cache/level1_strict_evidence.json` 에 증거를 남기고, `main` 병합 커밋에서 `prepare-commit-msg` 훅이 그 증거의 `commit` 을 `MERGE_HEAD` 와 대조합니다. 이제 기록 없는 브랜치는 훅이 막습니다.

2. **Level 2 (독립 리뷰어 워커)**: 독립된 리뷰어 모델이 `ORCA_REVIEW_DONE_V2` 계약([`.agents/templates/review_done_v2.json`](../../.agents/templates/review_done_v2.json))에 따라 acceptance criteria, 회귀 위험, G1(데이터 무손실), Train/Serve 단일화, 동시성 결함, 스코프 초과 수정을 교차 검증합니다.
3. **Level 3 (코디네이터 핵심 diff 검토)**: 핵심 알고리즘, DB 변경점, 모델 승격 게이트 등 비가역적 위험 지점만 선별하여 최종 병합을 결정합니다.

#### 리뷰어 축소 규칙 (2026-11-25 사용자 결정)

Level 2 독립 리뷰어는 다음 조건에서 생략할 수 있습니다. Level 3 코디네이터 diff 검토는
축소 대상이 아닙니다.

| 조건 | 리뷰어 |
| --- | --- |
| 위험도 `low` 이고 게이트 11 `proven`, 또는 문서만 변경이며 운영 자원(DB·색인·설정·마이그레이션) 변경 없음 | 생략 가능 |
| 위험도 `medium` | 유지, `--effort low` |
| 위험도 `high`, 운영 자원 변경, 측정·백테스트, 운영 런북(스킬·운영 문서) | 유지 |

근거: 차단 모드 뒤 증명 Task 의 리뷰 결함은 0건이었으나, 리뷰가 단위 오류(분산 추천가
하한 투찰률)와 시험 수집 오류(게이트 11)를 실제로 잡았으므로 `high` 는 유지합니다.

### 4.3 검증은 완료 순서대로 병렬로 실행합니다

**워커가 끝나는 대로 그 자리에서 검증을 시작하고, 다른 워커를 기다리지 마십시오.**
2026-09-07 세션에서 코디네이터가 워커 하나의 `worker_done` 을 받아 Level 1 게이트를
전면에서 끝까지 돌리고, 그동안 나머지 두 워커의 완료를 확인하지 않았습니다. 사용자가
먼저 지적했습니다. 전량 pytest 는 회차당 2분이므로 3건을 직렬로 돌리면 6분, 병렬로
돌리면 2분입니다.

병렬이 안전한 이유는 검증이 **읽기 전용이고 워크트리가 서로 다르기 때문**입니다.
동시 쓰기 상한(4장 5.1)은 워커에 걸리는 것이지 검증에 걸리는 것이 아닙니다.

| 단계 | 병렬 여부 | 이유 |
| --- | --- | --- |
| Level 1 게이트 | **병렬** | 워크트리별 읽기 전용. 결과를 파일로 받아 나중에 읽습니다 |
| Level 2 리뷰어 Dispatch | **병렬** | 리뷰어는 `allowed_write_files` 가 `.orca/` 뿐이라 쓰기 워커 상한에 포함되지 않습니다 |
| Level 3 코디네이터 diff 검토 | 병렬 | 읽기 전용입니다 |
| `main` 병합 | **직렬** | 공유 자원입니다. 한 번에 하나씩 |

절차입니다.

```bash
# 1. 완료를 기다리되, 한 건을 받으면 즉시 그 건의 검증을 배경에 넣고 다시 기다립니다
orca orchestration check --wait --types worker_done,escalation,question --json

# 2. 게이트는 배경으로 띄우고 결과를 파일로 받습니다. 출력을 문맥에 직접 넣지 않습니다
python3 scripts/orca_level1_gate.py --base main --branch <브랜치>   --repo <워크트리> --capsule <Capsule> --json > <스크래치>/gate_<태그>.json 2>&1 &
```

**게이트 출력을 그대로 읽지 마십시오(3.2 절).** 파일로 받아 `exit_code` 와 게이트별
`status` 만 뽑습니다.

**리뷰어도 마찬가지로 한 번에 붙입니다.** 빌더 회수와 리뷰어 Dispatch 사이에 다른
Task 의 검증 결과를 기다릴 이유가 없습니다. `worker_done` 을 ack 하고 워커를 회수한
직후 그 Task 의 리뷰어를 바로 띄우십시오.

**직렬로 되돌아가야 하는 경우는 하나뿐입니다.** 검증이 공유 자원(Docker, DB,
Meilisearch 색인, 서빙 트리)을 점유할 때입니다. 그때는 그 검증만 직렬로 돌리고
나머지는 계속 병렬로 둡니다.

### 4.3.1 검증 실행 기록 재사용과 전량 시험 반복 제거 (2026-12-18)

같은 커밋 트리에서 이미 통과한 검증은 다시 실행하지 않습니다. 검증 실행기
`scripts/orca_run_verification.py` 와 게이트 3 및 premerge 전량 시험 게이트는
각 명령 기록에 `git rev-parse HEAD^{tree}` tree 해시, 작업 트리 깨끗함 여부
(`worktree_clean`), 실행 시각(`executed_at`), 명령 문자열(`command`)을 남기고,
주 저장소 공통 위치 `.cache/verification_records/<tree>.json`
(`git rev-parse --git-common-dir` 기준)에도 기록합니다.

재사용 조건은 모두 만족해야 합니다.

| 조건 | 기준 |
| --- | --- |
| tree 해시 | 현재 HEAD 의 tree 해시와 기록의 tree 가 같아야 합니다 |
| 명령 | 기록의 명령이 Capsule 검증 명령(또는 정본 전량 시험 명령)과 정확히 같아야 합니다 |
| 작업 트리 | 기록 당시 작업 트리가 깨끗해야 합니다(`worktree_clean: true`) |
| 시각 | 실행 시각이 24시간 이내여야 합니다 |
| 종료 코드 | `exit_code` 가 0 이어야 합니다 |

재사용하면 명령을 다시 실행하지 않고 출력에 `reused <실행 시각>` 을 남깁니다.
강제로 다시 실행해야 하면 `--no-reuse` 를 붙입니다. 기록 파일은 실행기만 쓰고,
게이트는 기록의 명령이 Capsule 검증 명령과 정확히 같은지 대조하므로 다른 명령의
기록을 끌어다 쓸 수 없습니다.

병합 커밋은 `main` 과 합친 결과 트리를 만들므로 작업 브랜치의 tree 와 해시가
다릅니다. 따라서 병합 결과 트리에서는 이전 기록을 재사용하지 않습니다.
premerge 전량 시험 게이트는 병합 결과 트리(`git write-tree`)를 기준으로
판정하며, 트리가 같아지는 경우(빠른 전진 가능하거나 `main` 이 그대로인 경우)에만
기록을 재사용합니다. 트리가 다르면 전량 시험을 다시 통과시켜야 합니다.

빌더의 빠른 반복에는 `python3 scripts/impacted_tests.py --base main` 으로 변경
파일의 import 관계에서 영향 시험만 고를 수 있습니다. 선택 결과가 비면 전량 시험으로
넘어가며, 게이트와 병합 증거는 계속 전량 시험을 사용합니다. 전량 시험은
`pytest-xdist` 를 dev 그룹에 두어 `-n auto` 병렬 실행으로 소요를 줄이되, 공유
자원으로 병렬에서 깨지는 시험은 표지나 고정으로 격리하고 단언은 약화하지 않습니다.

### 4.3.2 검증 입력 지문과 기록 서명, MySQL xdist 파일 분배 (2026-12-19)

4.3.1 의 재사용 조건에 두 가지 신뢰 경계를 더합니다.

- **검증 입력 지문**: 기록에 `inputs_fingerprint` 를 남기고, 재사용 시 현재 작업 트리의 gitignore 대상 검증 입력(`.env`, 로컬 색인 등 `git ls-files --others --ignored --exclude-standard`)의 내용 지문과 대조합니다. `.cache`, `.venv`, `node_modules`, `__pycache__`, 각종 캐시, `.orca`, `*.egg-info` 같은 산출물만 제외하며, 지문 계산 실패는 fail-closed 로 재사용 거부입니다.
- **기록 서명**: 기록 파일은 작업 트리 밖 git 공통 디렉터리 `.git/orca_verification_records.key` 의 키로 HMAC-SHA256 서명합니다. 스키마(`VERIFICATION_RECORDS_V2`) 불일치, 서명 없음·불일치, 손으로 만든 `.cache` JSON 기록은 재사용하지 않습니다.
- **xdist 파일 단위 분배**: `pyproject.toml` `addopts` 에 `--dist loadfile` 을 고정하고 `tests/conftest.py` `pytest_configure` 도 파일 단위가 아니면 파일 단위로 강제합니다. `tests/test_mysql_concurrency.py` 의 고정 `concurrency_test` 스키마 모듈 픽스처가 worker 마다 동시에 DROP/CREATE 하지 않게 하기 위함입니다.

### 4.3.3 기록 위협 모델, 큰 입력 지문, xdist 강제 (2026-12-19)

4.3.2 의 기록 서명 문단은 이 소절로 대체합니다.

- **위협 모델**: 기록 재사용의 목적은 우발적 오래된 결과 재사용 방지이며, 같은
  OS 계정에서 실행되는 악의적 워커의 위조 방어는 비목표입니다. 서명은 손상·우발적
  수정 탐지용 무결성 검사일 뿐 동일 계정 워커 위조를 막는 권한 경계로 주장하지
  않습니다. 기록은 실행기만 쓰고, 게이트는 기록 명령이 Capsule 검증 명령(또는 정본
  전량 시험 명령)과 정확히 같은지, tree 와 `MERGE_HEAD` 병합 트리가 맞는지,
  `summary_hash` 와 `inputs_fingerprint`, 서명 무결성이 일치하는지 대조합니다.
  최종 신뢰 경계는 서버 CI 의 필수 검사와 독립 재실행입니다.
- **기록 형식과 위치**: 스키마는 `VERIFICATION_RECORDS_V3` 이며 기록마다 `command`,
  `tree`, `exit_code`, `worktree_clean`, `executed_at`, `summary`,
  `summary_hash`, `inputs_fingerprint`, `signature` 를 담습니다. 필수 필드가 없거나
  `summary_hash` 가 실제 `summary` 와 다르거나 서명이 손상된 기록은 재사용하지
  않습니다. 재사용은 주 저장소 git-common-dir 아래 `.cache/verification_records`
  기록만 받고 워크트리 안의 기록 파일은 받지 않습니다.
- **검증 입력 지문**: 2MiB 이하 gitignored 검증 입력은 파일 내용 전체 SHA-256 을
  묶습니다. 2MiB 를 초과하는 gitignored 입력이 하나라도 있으면 크기·mtime 지문을
  쓰지 않고 재사용을 거부하며 사유를 출력하고 새로 실행합니다. 지문 계산이
  실패하면 fail-closed 로 재사용을 거부합니다.
- **xdist 파일 단위 강제**: `tests/conftest.py` `pytest_configure` 는 xdist 병렬
  실행이면 사용자가 `--dist loadgroup` 이나 `--dist loadscope` 를 지정해도 항상
  `loadfile` 로 고정합니다. 고정 스키마 `concurrency_test` 를 DROP/CREATE 하는
  `tests/test_mysql_concurrency.py` 가 worker 간에 충돌하지 않게 하기 위함입니다.

## 5. 상태 표현과 인수인계

사용자에게는 다음 상태를 구분하여 보고합니다.

| 상태 | 의미 |
| --- | --- |
| 등록됨 | Run과 Task는 존재하지만 아직 Dispatch되지 않았습니다. |
| 진행 중 | 유효한 Dispatch가 있고 워커가 작업 중입니다. |
| 검증 완료 | `worker_done`과 요구 검증 결과가 확인되었습니다. |
| 병합 완료 | 검증된 브랜치가 `main`에 `--no-ff`로 병합되고 원격 반영까지 확인되었습니다. |
| 차단됨 | 사용자 결정 또는 외부 상태가 없으면 진행할 수 없습니다. |

"작업 중", "병합됨", "다른 섹션이 시작 가능" 같은 표현은 위의 Orca 상태와 검증 근거가 있을 때만 사용합니다. 세션 종료 시에는 Run의 미완료 Task, 소유자, 의존성, 다음 명령 또는 사용자 결정 사항을 하나의 인수인계로 남깁니다.

## 6. Git 및 안전 규칙

- **`git merge` 직전마다 `git branch --show-current` 로 주 저장소가 `main` 인지 확인합니다.** 워커를 격리 트리에 붙였다는 사실은 주 저장소가 안전하다는 보장이 아닙니다. 2026-08-23 에 워커가 주 저장소에서 브랜치를 만들어 병합 2건이 그 위에 쌓였습니다.
- **브랜치를 삭제하기 전에 `git log --oneline main..<branch>` 결과를 읽습니다.** 출력만 하고 넘어가면 지우는 순간 알 수 없습니다. `-D` 는 병합 확인 후에만 씁니다.
- Git 병합 Task는 작업 브랜치의 테스트와 `python3 scripts/validate_agent_rules.py --quiet` 통과를 확인한 뒤에만 수행합니다.
- 워커의 완료 보고는 병합 권한이 아닙니다. 병합 Task를 별도로 등록했거나 사용자가 명시적으로 승인한 경우에만 병합합니다.
- 다른 섹션의 미커밋 변경을 덮어쓰거나, 활성 Dispatch가 소유한 파일을 수정하지 않습니다.
- Orca 런타임이나 실험 기능이 준비되지 않았으면, 조율 작업을 시작하지 말고 원인을 보고합니다. 일반 하위 에이전트 실행을 Orca로 조율했다고 표현해서는 안 됩니다.
- 준비 판정은 `orca status --json` 의 `result.runtime.state` 가 `ready` 이고 `reachable` 이 참인 경우입니다.

## 7. 진행 중 런타임이 끊긴 경우

시작 전 차단(6장)과 **진행 중 단절**은 다르게 다룹니다. 장시간 학습이나 색인이
돌는 중에 조율 계층만 끊겼다고 해서 그 작업을 버리지 않습니다.

1. **작업 자체는 계속합니다.** 이미 실행 중인 학습·색인·측정을 중단하지 않습니다.
2. **상태 선언을 멈춥니다.** 런타임이 복구될 때까지 `worker_done`·완료·병합
   가능을 선언하지 않습니다. 5장의 상태 어휘도 쓰지 않습니다.
3. **되돌리기 어려운 작업을 새로 시작하지 않습니다.** 병합, 승격, 데이터 변경,
   공유 자원 점유가 여기 해당합니다. 조율 없이 하면 다른 섹션과 충돌합니다.
4. 복구되면 그동안의 진행을 Task 에 반영한 뒤 정상 절차로 돌아갑니다.
5. 복구되지 않은 채 세션을 끝내야 하면, 실행한 작업·검증 결과·미반영 상태를
   문서로 남기고 사용자에게 Orca 기록이 비어 있다는 사실을 명시합니다.

**"기록이 없다" 와 "작업을 안 했다" 는 다릅니다.** 둘을 구분해 보고하십시오.

---

## 8. 완료한 섹션은 자원을 반납합니다

**회수는 병합의 후속 작업이 아니라 `worker_done` ack 의 일부입니다.**

공식 스킬의 계약을 그대로 따릅니다.

- **성공과 실패 보고 모두** `worker-release` 대상입니다. 사용자가 명시적으로 살려
  두라고 한 경우만 예외이며, 그때는 `worker-retain --dispatch <id>` 로 기록합니다.
  **조용히 건너뛰지 마십시오.**
- **타임아웃, TUI 유휴, heartbeat, status, question, escalation, 반려·stale
  `worker_done` 은 회수 사유가 아닙니다.** 릴리스는 취소가 아니라 완료 후 정리입니다.
- 같은 에이전트가 곧바로 다음 Task 를 맡으면 릴리스 대신
  `worker-show --dispatch <id>` 의 `worker.agent_terminal_handle` 을 읽어
  `worker-start --task <next> --terminal <handle>` 로 **소유권을 넘깁니다.**
- `release_pending` 이나 `release_unknown` 이 오면 **`terminal close` 로 대체하지
  말고** receipt 가 지시하는 복구 절차를 따릅니다.

> **주의**: `scripts/orca_settled_session_audit.py` 통과가 회수 완료를 뜻하지
> 않습니다. 그 검사는 Task 가 `completed` 인데 워커 터미널이 열린 경우를 잡는데,
> `dispatch --inject` 로 띄운 비감독 터미널은 애초에 그 조건에 걸리지 않습니다.
> 2026-09-01 에 이 착각으로 세션 하나를 남겼습니다. `git worktree list` 와
> `orca terminal list` 로 실물을 함께 보십시오.
Task 가 `completed` 가 되었는데 워커 창이 남아 있으면 조율이 끝난 것이
아닙니다. 2026-09-01 에 워커 4대의 `worker_done` 을 처리하고도 하위 세션을
남겨 사용자가 먼저 지적했습니다. 원격 푸시나 `origin/main` 반영을 기다리면
창은 그 사이 계속 점유됩니다.

`python3 scripts/orca_settled_session_audit.py` 가 이 잔류를 검사합니다.
`scripts/orca_taskctl.py dispatch` 는 잔류가 있으면 종료 코드 1 로 거부합니다.
`orca_worker_watch.py` 는 같은 상태를 `[차단:회수 대기]` 로 표시합니다.

### 8.1 반납 순서

| 순서 | 조치 | 명령 | 시점 |
| --- | --- | --- | --- |
| 1 | Dispatch 가 `completed` 인지 확인 | `orca orchestration dispatch-show --task <id> --json` | `worker_done` ack 직후 |
| 2 | 워커 터미널 해제 | `orca orchestration worker-release --dispatch <id>` | 병합 전 |
| 3 | `retained` 로 남은 창만 닫기 | `orca terminal close --terminal <handle>` (`--tab` 금지) | 병합 전 |
| 4 | 로컬 `main` 에 병합된 트리만 제거 | `git worktree remove <path>` | 로컬 병합 후 |
| 5 | 병합 완료 브랜치 삭제 | `git log --oneline main..<branch>` 를 읽은 뒤 `git branch -d` | 로컬 병합 후 |

`git branch -d` 는 병합되지 않은 브랜치를 거부합니다. **`-D` 로 강제하지
마십시오.** 거부당했다는 것은 아직 병합되지 않았다는 뜻이고, 그때는
정리 대상이 아닙니다. 원격 `origin/main` 미반영은 터미널 회수를 미루는
사유가 아닙니다.

`orca worktree rm` 은 워크트리만 지우는 것이 아니라 **그 워크트리에 체크아웃되어
있던 병합 완료 로컬 브랜치도 함께 지웁니다.** 2026-09-25 실측에서
`orca worktree rm --worktree path:<워크트리> --force` 가 워크트리와 함께
`kwanbum217/orca-k1` 을 지웠고, 뒤이은 `git branch -d` 는 `branch not found` 를
냈습니다. 그래서 5행의 `git log --oneline main..<branch>` 확인은 4행의 `rm` 전에
하고, `rm` 뒤의 `git branch -d` 가 `not found` 를 내는 것은 정상으로 봅니다.

### 8.2 정리하면 안 되는 것

| 대상 | 이유 |
| --- | --- |
| 활성 Dispatch 가 소유한 트리 | 그 섹션이 깨집니다 |
| 미병합 브랜치 | 유일본이 사라집니다 |
| 다른 섹션의 미커밋 변경이 있는 트리 | 남의 작업입니다. 소유 섹션이 처리합니다 |

**다른 섹션이 하나라도 돌고 있으면 일괄 정리를 하지 마십시오.** 활성 트리를
잘못 건드리면 복구할 수 없습니다. 전부 끝난 뒤 한 번에 하는 편이 판단이
단순하고 안전합니다.

### 8.3 정리 시점

| 시점 | 범위 |
| --- | --- |
| Task 병합 직후 | 그 Task 의 워커와 트리만 |
| Run 종료 시 | 그 Run 의 완료 Task 전부 |
| 세션 종료 시 | 활성 섹션이 없을 때만 일괄 |

정리한 사실은 `worker_done` 또는 종료 인수인계에 남깁니다. **"정리했다" 와
"정리하지 않았다" 를 구분해 적으십시오.** 적지 않으면 다음 사람이 남은
트리를 활성으로 오해합니다.

### 8.4 `worker-release` 로 닫히지 않는 터미널

`worker-release` 는 **재사용된 터미널을 닫지 않습니다.** 워커가
`reused_agent_terminal` 로 떴으면 호출이 `retained` 로 돌아오고 창은 남습니다.
`worker-show` 의 `effects` 에서 `action` 을 보면 구분됩니다.

이때는 실물을 직접 확인하고 창 단위로 닫습니다.

```bash
orca terminal list                      # 실제로 살아 있는 창만 나옵니다
orca terminal show --terminal <handle>  # preview 로 종결 여부와 tabId 확인
orca terminal close --terminal <handle> # --tab 없이 창 단위로만
```

**`--tab` 을 쓰지 마십시오.** 워커 창이 코디네이터와 같은 탭의 분할 창인
경우가 있고, 그때 `--tab` 은 코디네이터까지 닫아 조율이 끊깁니다. 닫기 전에
`tabId` 가 자기 것과 같은지 반드시 확인하십시오.

닫기 전에 `preview` 로 그 섹션이 실제로 끝났는지 봅니다. 병합 완료 SHA 나
`worker_done` 흔적이 없으면 닫지 마십시오. `worker-list` 의 기록은 이미 사라진
터미널도 `retained` 로 남아 있어 실물 판단 근거가 되지 않습니다.

---

## 9. `worker_done` 이후 워커는 지시를 받지 못합니다

`orca orchestration send` 는 **워커가 `check` 를 실행해야 도착합니다.** 워커가
`worker_done` 을 보내고 턴을 끝내면 그 뒤에 보낸 메시지는 아무도 읽지 않습니다.

겉으로는 정상입니다. Task 는 `completed` 로 보이고 heartbeat 만 없을 뿐이라,
코디네이터가 지시를 보내 놓고 반영되기를 기다리는 동안 그 섹션은 유휴로
남습니다.

**커밋 수로 확인하십시오.** 보고와 실제 상태가 어긋나는 지점입니다.

```bash
git -C <worktree> log --oneline main..HEAD | wc -l
git -C <worktree> status --short
```

`worker_done` 이 왔는데 커밋이 0 이면 병합할 대상이 없다는 뜻입니다. 보고
내용과 무관하게 완료로 처리하지 마십시오.

유휴 워커에 지시를 전달하려면 터미널에 직접 입력합니다.

```bash
orca terminal send --terminal <handle> --text "<지시>" --enter
```

`--enter` 를 빠뜨리면 텍스트가 입력창에 남기만 하고 전달되지 않습니다. 화면에는
보이므로 보낸 것으로 착각하기 쉽습니다. 사람이 하위 창에 직접 입력한 미전송
텍스트도 같은 상태로 남아 있을 수 있으니, 유휴로 보이면 `terminal show` 의
`preview` 를 먼저 확인하십시오.

---

## 10. 격리 트리에는 최소 `.env` 만 넣습니다

`.env` 는 Git 미추적이라 새 워크트리에 따라가지 않습니다. 이 저장소는
`Settings()` 가 `SECRET_KEY` 를 필수로 검증하므로, `.env` 가 없으면 애플리케이션
설정을 읽는 코드가 전부 실패합니다. DB 접속도 마찬가지입니다.

**주 저장소 `.env` 를 통째로 복사하지 마십시오.** 워커에게 외부 서비스
비밀값을 넘기지 않기 위해서입니다. 워커를 띄운 직후 코디네이터가 준비 도구로
허용 목록 키만 담은 최소 `.env` 를 배치하십시오. 워커가 스스로 진단하기 어려운
실패입니다.

```bash
python3 scripts/orca_prepare_worktree.py <워크트리> --repo <주 저장소> --capsule <Capsule 경로>
```

규칙은 `scripts/orca_worker_env.py` 한 곳에 있습니다.

- `ALLOWED_WORKER_ENV_KEYS` 에 있는 키만 옮기고, 나머지는 값이 있어도 버립니다.
- `SECRET_KEY` 는 원본을 복사하지 않고 워크트리마다 `secrets.token_hex(32)` 로 새로 만듭니다.
- 제외 키: `G2B_SERVICE_KEY`, `G2B_USRINFO_SERVICE_KEY`, `GEMINI_API_KEY`,
  `MODEL_MANIFEST_SIGNING_KEY`, `MYSQL_ROOT_PASSWORD`, `GF_SECURITY_ADMIN_PASSWORD`,
  `ALERTMANAGER_SLACK_WEBHOOK_URL`, `MLOPS_WEBHOOK_URL`.
- 기존 워크트리 `.env` 에 금지 키가 남아 있거나 `SECRET_KEY` 가 주 저장소 값과
  같으면 최소 `.env` 로 다시 씁니다. `--check` 는 그 상태를 미준비로 판정합니다.

DB 접속 키(`DATABASE_URL`, `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`,
`DB_NAME`)는 읽기 전용 조회(`scripts/db_readonly_query.py`)에 필요해 허용합니다.
다만 같은 자격증명으로 쓰기도 가능한 잔여 위험이 남으므로, 워커는 조회에만 쓰고
쓰기 질의를 시도하지 마십시오.

값을 문서나 커밋에 남기지 마십시오. `.env` 는 `.gitignore` 대상이라 커밋되지
않지만, 워커에게 커밋 금지를 함께 지시하십시오.

---

## 11. 코디네이터 반복 작업 도구 (2026-12-16)

상세 사용법은 [`docs/ops/coordinator_automation_tools_20261216.md`](coordinator_automation_tools_20261216.md) 를 따릅니다.

```bash
# (a) worker-start 전 Capsule·증거 복사 + orca.capsule(--worktree) + 빈 셸만 닫기
python3 scripts/orca_worktree_prep.py <워크트리> --repo <주 저장소> \
  --task-id task_<id> --intent <intent_name> --evidence <증거 이름> --json

# (b) docs/analysis/index.yaml 충돌을 경로 합집합·중복 제거로 해소
python3 scripts/orca_analysis_index_merge.py --root <저장소> --json

# (c) 브랜치 목록을 Level 1 증거 -> 전량 시험 -> main 병합 -> 규칙 검증 -> 푸시 -> 정리
python3 scripts/orca_merge_chain.py --repo <주 저장소> <branch1> <branch2> --json
```

- (a) 는 `.orca/dispatch_receipts/*.json` 과 `.orca/capsules/*/dispatch_receipt*.json` 에
  기록된 기동 receipt 핸들, 역할/소유자 메타데이터나 agent 제목이 있는 창, 워크트리 경로가
  없는 창, 호출자 자신의 터미널(`ORCA_TERMINAL_HANDLE`), `orca orchestration
  worker-list` 의 활성 Dispatch terminal, `orca agent list --worktree path:<wt>` 에
  에이전트 세션이 있거나 안전 확인이 불확실한 경우를 모두 보존하고 안전하게 확인된
  빈 셸만 닫습니다(`preserved_handles`·`preserved_reasons` 보고). `--shell-handle` 로
  빈 셸 핸들을 명시할 수 있고, 빈 셸 닫기를 건너뛰려면 `--no-close-shells` 를 씁니다.
- (b) 는 같은 경로가 양쪽에 있으면 현재 쪽(ours)을 남기고 경로 정렬·`analysis-index-v1`
  형식으로 다시 씁니다. `--dry-run` 으로 쓰기 없이 확인합니다.
- (c) 는 실패·충돌 지점에서 멈추고 `stopped.step` 에 단계 이름을 남깁니다. 충돌 시
  `git merge --abort` 로 main 작업 트리를 되돌린 뒤 이후 브랜치를 처리하지 않습니다.
  정리 단계는 `.orca/` 증거(그리고 `--archive-cache` 명시 시에만 `.cache/`)를 보관한 뒤
  `git log <base>..<br>` 의 미병합 커밋을 항상 거부하고, `git status --porcelain
  --untracked-files=all` 과 `--ignored` 검사에서 dirty·untracked·ignored(`.env` 등) 파일이
  있거나 `orca worktree rm` 이 실패하면 `git worktree remove --force` 우회 없이 `cleanup`
  단계에서 멈춰 워크트리를 보존합니다.
- (d) `scripts/orca_taskctl.py` `expand` 는 작업 트리 경계, git 금지, pi 워커, DB
  실행기 형태, `worker_done` 거부 시 handoff 조항을 Intent 에 없으면 자동 삽입합니다.
  Intent 에 이미 있는 조항은 앵커로 감지해 중복 삽입하지 않습니다.

---

## 부록 A. 원문 절 대조표 (2026-12-22)

원문 `SKILL.md` 의 모든 절이 새 `SKILL.md` 의 어느 줄과 이 사례 문서의 어느 절로 갔는지 적습니다. 사례 문서의 절 제목은 원문 절 제목을 그대로 유지했으므로, 아래 "사례 문서" 열은 원문 절 번호와 같습니다.

| 원문 절 | 원문 제목 | 새 SKILL.md | 사례 문서 |
| --- | --- | --- | --- |
| 0 | 이 문서는 Orca 공식 스킬을 대체하지 않습니다 | 0장 (10행) | 0장 |
| 1 | 적용 조건 | 1장 (16행) | 1장 |
| 2 | 시작 계약 | 2장 (20행) | 2장 |
| 2.1 | 표준 검증 | 2.1 (29행) | 2.1 |
| 2.1 실행기 | 검증 결과는 실행기로 채웁니다 | 실행기 (47행) | 실행기 |
| 2.1 게이트 11 | 게이트 11 (실패→통과 증명) | 게이트 11 (59행) | 게이트 11 |
| 2.1 게이트 12 | 게이트 12 (리뷰 회차 상한) | 게이트 12 (67행) | 게이트 12 |
| 2.1 게이트 0 | 게이트 0 (위험 등급 정책 및 Run 바인딩) | 게이트 0 (77행) | 게이트 0 |
| 2.2 | 워커 창은 현재 워크트리 하위 세션이 기본입니다 | 2.2 (85행) | 2.2 |
| 2.3 | 격리 트리의 알려진 검증 예외 | 2.3 (89행) | 2.3 |
| 2.3.1 | 원문 조사 워커의 워크트리 준비 | 2.3.1 (98행) | 2.3.1 |
| 2.4 | 서빙 모델을 로드하는 작업은 주 저장소에서 돌리십시오 | 2.4 (104행) | 2.4 |
| 2.5 | 워커의 DB 조회는 전용 실행기로만 시키십시오 | 2.5 (108행) | 2.5 |
| 2.6 | 규칙 변경 병합은 판정 비교로 수용한다 | 2.6 (120행) | 2.6 |
| 2.7 | 원문 판정은 원문 줄 인용으로 남기십시오 | 2.7 (128행) | 2.7 |
| 2.8 | 시간 측정은 무부하 확인 뒤에 한다 | 2.8 (132행) | 2.8 |
| 2.9 | 검사기 import 는 저장소 루트 삽입 뒤에 한다 | 2.9 (139행) | 2.9 |
| 2.10 | 정본 스킬 영수증은 코디네이터 세션별로 나뉩니다 | 2.10 (143행) | 2.10 |
| 3 | 감독 절차 | 3장 (155행) | 3장 |
| 3.1 | 배정은 코디네이터 토큰을 기준으로 정합니다 (모델 풀 정책 정본) | 3.1 (165행) | 3.1 |
| 3.2 | 코디네이터 토큰을 태우는 것은 작업량이 아니라 왕복 횟수입니다 | 3.2 (173행) | 3.2 |
| 3.2.1 | 감시는 도구로 합니다 (`orca_worker_watch.py`) | 3.2.1 (179행) | 3.2.1 |
| 3.3 | Dispatch 전 점검표 | 3.3 (187행) | 3.3 |
| 3.4 | `check --ack` 는 메시지 ID 가 아니라 배치 ID 를 받습니다 | 3.4 (200행) | 3.4 |
| 4 | 보고 및 완료 계약 (Worker Done v2 & Review Done v2) | 4장 (215행) | 4장 |
| 4.1 | 아티팩트 보고서와 Orca 수명주기 통보의 분리 (필수 규칙) | 4.1 (217행) | 4.1 |
| 4.2 | 3단계 검증 프로세스 (Builder -> Reviewer -> Coordinator) | 4.2 (226행) | 4.2 |
| 4.2 | 코디네이터가 직접 쓴 브랜치 | 4.2 (226행 본문) | 4.2 |
| 4.2 | 리뷰어 축소 규칙 (2026-11-25 사용자 결정) | 4.2 (226행 본문) | 4.2 |
| 4.3 | 검증은 완료 순서대로 병렬로 실행합니다 | 4.3 (242행) | 4.3 |
| 4.3.1 | 검증 실행 기록 재사용과 전량 시험 반복 제거 (2026-12-18) | 4.3.1 (255행) | 4.3.1 |
| 4.3.2 | 검증 입력 지문과 기록 서명, MySQL xdist 파일 분배 (2026-12-19) | 4.3.2 (263행) | 4.3.2 |
| 4.3.3 | 기록 위협 모델, 큰 입력 지문, xdist 강제 (2026-12-19) | 4.3.3 (265행) | 4.3.3 |
| 5 | 상태 표현과 인수인계 | 5장 (271행) | 5장 |
| 6 | Git 및 안전 규칙 | 6장 (277행) | 6장 |
| 7 | 진행 중 런타임이 끊긴 경우 | 7장 (287행) | 7장 |
| 8 | 완료한 섹션은 자원을 반납합니다 | 8장 (295행) | 8장 |
| 8.1 | 반납 순서 | 8.1 (306행) | 8.1 |
| 8.2 | 정리하면 안 되는 것 | 8.2 (316행) | 8.2 |
| 8.3 | 정리 시점 | 8.3 (320행) | 8.3 |
| 8.4 | `worker-release` 로 닫히지 않는 터미널 | 8.4 (324행) | 8.4 |
| 9 | `worker_done` 이후 워커는 지시를 받지 못합니다 | 9장 (336행) | 9장 |
| 10 | 격리 트리에는 최소 `.env` 만 넣습니다 | 10장 (343행) | 10장 |
| 11 | 코디네이터 반복 작업 도구 (2026-12-16) | 11장 (357행) | 11장 |

### 부록 A.1 규칙 보존 메모

- `SKILL.md` 는 20,000자 이하이며 세 복제본(`.agents`, `.claude`, `.opencode`)이 동일합니다. 상한은 `scripts/validate_agent_rules.py` 의 `check_context_budgets` 가 `ORCA_SKILL_CHAR_BUDGET` 로 강제합니다.
- 금지·필수·상한·종료 코드·명령 형태는 원문 절 번호를 유지한 채 새 `SKILL.md` 에 한 줄 이상 남겼습니다. 날짜가 붙은 사고 경위, 측정 수치, 표 상세, 도구 동작 예시는 이 문서의 같은 절에 원문 그대로 보존했습니다.
