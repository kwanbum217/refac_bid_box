# Orca 제어 평면 도구 사용 규약 (Control Plane Tools)

> **작성일**: 2026-08-16
> **상태**: 확정 정본
> **버전**: v1.0.0
> **대상**: Orca 코디네이터, 자동화 스크립트 작성자, 워커 에이전트
> **상위 규약**: [`AGENTS.md`](../../AGENTS.md) 4장, [`orca_task_capsule_v2.md`](orca_task_capsule_v2.md)
> **관련 문서**: [`orca_orchestration_playbook.md`](orca_orchestration_playbook.md)

---

## 1. 개요 및 구성

본 문서는 Orca 다중 에이전트 환경에서 코디네이터의 제어 평면 자동화를 담당하는 핵심 CLI 도구들의 인터페이스 규약과 동작 원칙을 정의합니다.

| 도구 | 스크립트 경로 | 핵심 역할 |
| --- | --- | --- |
| **`orca_taskctl`** | `scripts/orca_taskctl.py` | Task Intent 파싱, Capsule 자동 확장, 워커 기동(Dispatch), 완료 검증(Finalize) 파이프라인 |
| **`orca_model_router`** | `scripts/orca_model_router.py` | 작업 위험도 분류, 모델 풀 선택·Probe, 역할별 rolling reliability 기록 |
| **`orca_skill_receipt`** | `scripts/orca_skill_receipt.py` | Orca 정본 스킬(`orca skills get orchestration`) 영수증 발급 및 2층 fail-closed 게이트 검증 |
| **`orca_run_verification`** | `scripts/orca_run_verification.py` | Capsule 의 `verification_commands` 를 실제로 실행해 `worker_done` 보고서의 `verification`·`changed_files`, `branch`, `commit`, `commit_count` 를 채웁니다. 실행 여부는 게이트 3 과 같은 판정 함수(`parse_verification_command`)가 정하고, 허용 목록 밖 명령은 실행하지 않고 거부로 기록합니다 (`exit_code 126`, `executed: false`). |

---

## 2. Task Intent 스키마 (`ORCA_TASK_INTENT_V1`)

코디네이터가 수작업으로 전체 Capsule을 작성하는 대신, 5~10줄의 컴팩트한 YAML로 의도를 선언하면 `orca_taskctl`이 이를 정형화된 `ORCA_TASK_CAPSULE_V2`로 확장합니다.

### 2.1 필드 정의

| 필드 | 타입 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- | --- |
| `schema` | string | 필수 | `ORCA_TASK_INTENT_V1` | 스키마 식별자 |
| `role` | string | 선택 | `builder` | 워커 역할 (`builder`, `reviewer`, `investigator`, `benchmarker`, `documenter`) |
| `objective` | string | 선택 | `""` | 작업의 최종 완료 상태 요약 |
| `scope` | list[string] | 선택 | `[]` | 수정 대상 파일/디렉터리 목록 (`allowed_write_files`의 근거) |
| `acceptance` | list[string] | 선택 | `[]` | 기계적 완료 검증 단정 목록 |
| `risk` | string | 선택 | `medium` | 작업 위험도 등급 (`low`, `medium`, `high`) |
| `context` | string | 선택 | `""` | 작업 배경 및 선후행 맥락 (`why_now` 생성에 사용) |
| `task_id` | string | 선택 | 자동생성 | 고유 Task ID (미지정 시 `task_<uuid>` 또는 파일명 기반) |
| `mode` | string | 선택 | `worker` | 실행 모드 (`worker`, `reviewer`, `investigator`, `benchmarker`) |
| `report_path` | string | 선택 | 자동생성 | 결과 보고 JSON 경로 (`.orca/capsules/{task_id}/worker_done.json` 등) |
| `review_checklist` | list[object] | 조건부 | `[]` | **`role: reviewer`인 경우 1개 이상 필수**. `{id, question, defect_when, how}` 구조 |

> [!IMPORTANT]
> `role: reviewer`로 지정된 Intent에 `review_checklist`가 없거나 비어 있으면 `expand` 및 `dispatch` 단계에서 종료 코드 2로 즉시 거부됩니다.

---

## 3. `orca_taskctl` 도구 규약

`scripts/orca_taskctl.py`는 4개의 서브커맨드를 제공합니다.

### 3.1 서브커맨드 목록 및 인자

| 서브커맨드 | 주요 인자 | 필수 여부 | 설명 |
| --- | --- | --- | --- |
| **`expand`** | `--intent <path>`<br>`--out <path>`<br>`--task-id <id>`<br>`--run-id <id>`<br>`--json` | `--intent` (필수)<br>`--out` (필수) | Task Intent YAML을 읽어 유효한 `ORCA_TASK_CAPSULE_V2` 파일로 확장합니다. |
| **`coordinator-capsule`** | `--slug <id>`<br>`--objective <text>`<br>`--scope <path>` (반복)<br>`--out <path>`<br>`--json` | `--slug` (필수)<br>`--objective` (필수)<br>`--scope` (필수, 1개 이상) | 워커 없이 코디네이터가 직접 쓴 브랜치용 최소 `ORCA_TASK_CAPSULE_V2` 를 만듭니다. **Orca Task 를 만들지 않고 `orca` CLI 를 호출하지 않습니다.** `--out` 기본값은 `.orca/capsules/coord_<slug>/capsule.yaml` 이며 이미 있으면 덮어쓰지 않고 종료 코드 2 로 거부합니다. |
| **`create`** | `--intent <path>`<br>`--run-id <id>`<br>`--task-id <id>`<br>`--capsule-dir <dir>`<br>`--task-title <text>`<br>`--display-name <text>`<br>`--deps <json>`<br>`--skip-skill-receipt`<br>`--allow-rework-round-exceed`<br>`--json` | `--intent` (필수) | Intent를 Capsule로 확장하고 **Capsule 절대 경로를 담은 spec** 으로 Orca Task를 만듭니다. 정본 영수증 게이트를 기본 검증합니다. **리뷰 Intent(`role: reviewer`)는 대상 빌더 Task 가 없으면 `review_target_missing`, 원 빌더 Task 기준 4회차 생성 시 `review_round_limit_exceeded`(둘 다 종료 코드 5)로 거부**하며, Capsule 에 `review_target_task_id` 를 자동으로 기록합니다. Dispatch 전에 이 명령을 씁니다. |
| **`rework`** | `--task-id <id>`<br>`--reason <text>`<br>`--capsule <path>`<br>`--report <path>`<br>`--new-task-id <id>`<br>`--worktree <path>`<br>`--deps <json>`<br>`--run-id <id>`<br>`--allow-rework-round-exceed`<br>`--json` | `--task-id` (필수)<br>`--reason` (필수) | 반려 후 재작업 Task를 생성합니다. spec 경로와 새 Task ID 경로 양쪽에 Capsule 사본을 동기화하여 작성하며, `--worktree` 지정 시 워크트리에도 Capsule을 자동 배치합니다. 원본 Task를 `--deps`로 자동 연결합니다. 원 Task 기준 4회차는 `--allow-rework-round-exceed` 없이 거부합니다. |
| **`dispatch`** | `--intent <path>`<br>`--repo <path>`<br>`--model <id>`<br>`--effort <level>`<br>`--task-id <id>`<br>`--run-id <id>`<br>`--capsule-dir <dir>`<br>`--capsule <path>`<br>`--agent <id>`<br>`--terminal <handle>`<br>`--worktree <sel>`<br>`--worktree-name <name>`<br>`--no-probe`<br>`--no-capsule-notice`<br>`--skip-skill-receipt`<br>`--skip-dispatch-receipt`<br>`--dry-run`<br>`--json` | `--intent` (필수)<br>`--agent` 또는 `--terminal` 중 하나 | Intent를 Capsule로 확장하거나 `--capsule`을 확인한 뒤 워커를 기동합니다. 기동 전 Capsule 실존 검증(부재 시 종료 코드 2), 워크트리 내 Capsule 자동 배치, 비감독 영수증 fail-closed(실패 시 종료 코드 2) 검증을 거치며 **Capsule 정본 경로 고지문을 자동 투입**합니다. 의존성 연결은 create/rework 전용이므로 `--deps`는 지원하지 않습니다. |
| **`finalize`** | `--report <path>`<br>`--capsule <path>`<br>`--repo <path>`<br>`--worktree <path>`<br>`--base <ref>`<br>`--branch <ref>`<br>`--reviewer`<br>`--reviewer-model <id>`<br>`--json` | `--report` (필수)<br>`--capsule` (필수) | `worker_done` 보고 요약 -> Level 1 게이트 -> Level 2 리뷰어 검증을 일괄 실행하고 최종 판정합니다. |
| **`status`** | `--run-id <id>`<br>`--task-id <id>`<br>`--json` | 선택 | `orca orchestration task-list`를 호출하여 현재 Run/Task 상태를 조회합니다. |

### 3.2 Capsule 자동 확장 (`expand`) 규칙

`expand`는 규약 준수에 필요한 다음 필드들을 결정론적으로 채웁니다:

1. **반환 계약 및 보고 경로**: 일반 워커는 `ORCA_WORKER_DONE_V2` / `worker_done.json`, 리뷰어는 `ORCA_REVIEW_DONE_V2` / `review_done.json` 자동 설정.
2. **읽기/쓰기 범위 격리**: `allowed_write_files`는 `scope` 항목으로 구성되며, `allowed_read_files`는 Capsule 자기 경로 + `docs/context/CURRENT_STATE.md` + `allowed_write_files`를 합친 **진상위집합(superset)**으로 자동 구성됩니다.
3. **검색 범위 변환**: `scope`의 경로 패턴을 `search_scope.allowed_globs` 포맷으로 자동 변환합니다.
4. **예산 검증**: `char_len` 기준으로 Capsule 크기를 검사하여 일반 위험도는 8,000자, high 위험도는 12,000자 초과 시 경고를 출력합니다.
5. **리뷰 대상 연결**: `role: reviewer` Intent 의 `target_task`·`target_task_id`·`builder_task`·`builder_task_id`·`target_tasks`·`deps` 또는 CLI `--deps` JSON 배열의 첫 항목을 `review_target_task_id` 로 Capsule 에 기록합니다. 본문과 CLI 가 모두 대상을 지정했는데 서로 다르면 `review_target_mismatch` 로 거부합니다. 리뷰 회차 상한(게이트 12)과 `create` 거부 판정이 이 연결을 기준으로 동작합니다. 대상이 하나도 없으면 `create` 가 `review_target_missing` 으로 거부하고, 게이트 12 는 해당 reviewer Capsule 을 `fail`(required) 로 봅니다.

기존 회귀 시험의 `--deps` 우선 처리 단언은 본문 `target_task` 와 CLI 대상이 충돌하면 생성하지 않는 새 계약에 맞춰 거부 단언으로 바꿨습니다.

### 3.3 검증 및 판정 (`finalize`) 종료 코드 산출 규칙

`finalize`는 검증 파이프라인의 각 단계 결과를 취합하여 표준 종료 코드를 반환합니다.

| 단계 | 실행 도구 | 검증 내용 |
| --- | --- | --- |
| **1단계: 보고 요약** | `scripts/summarize_worker_done.py` | 보고서 JSON 파싱, 기본 계약 위반 검사, 다이제스트 생성 |
| **2단계: Level 1 게이트** | `scripts/orca_level1_gate.py` | Git diff 크기, 허용 파일 초과(scope excess), ruff, pytest 무결성 검증 |
| **3단계: Level 2 리뷰어** | `scripts/orca_run_reviewer.py` | `--reviewer` 플래그 지정 시 실행. 체크리스트 기반 독립 판정 |

**종료 코드 결정 규칙**:
- **`0` (통과)**: 모든 도구가 정상 실행되고, 계약 위반이나 게이트 실패가 0건인 경우.
- **`1` (검증 실패)**: 도구는 정상 실행되었으나 계약 위반, 게이트 반려, 리뷰어 defect가 확인된 경우.
- **`2` (도구/파싱 오류)**: 대상 파일 누락, JSON 파싱 실패, 하위 검증 도구 자체 비정상 종료 시.

**Level 1 strict 증거**: 병합 판정 호출은 `--record-evidence` 로 `--strict` 판정이 `pass` 일 때만 통과 증거를 주 저장소 공통 `.cache/level1_strict_evidence.json` 에 남깁니다. `main` 병합 커밋은 `prepare-commit-msg` 훅 `scripts/premerge_level1_gate.py` 가 그 증거의 `commit` 을 `MERGE_HEAD` 와 대조해 없거나 다르면 거부합니다.

### 3.4 Capsule 경로 전달 (2026-08-17 신설)

**`orca orchestration dispatch --inject` 는 Orca Task 의 `spec` 만 워커에게 전달합니다.** Capsule 경로도 내용도 들어가지 않습니다. 2026-08-17 첫 실사용에서 워커 3대 전부가 Capsule 을 읽지 못한 채 요약만 보고 작업해 파일명과 보고 계약을 위반했습니다. 근거: [`orca_do_not_repeat.md`](orca_do_not_repeat.md) 4.7

경로는 **두 층으로** 전달합니다.

| 층 | 수단 | 시점 |
| --- | --- | --- |
| 1차 (구조적) | `create` 가 Capsule 절대 경로를 Task `spec` 에 넣습니다 | Task 생성 시. `--inject` 프리앰블에 함께 실립니다 |
| 2차 (보강) | `dispatch` 가 기동 직후 `terminal send` 로 고지문을 투입합니다 | 부착 성공 직후 |

권장 순서입니다.

```bash
python3 scripts/orca_taskctl.py create --intent <intent> --run-id <run> \
  --capsule-dir /Users/kwanbum/orca/capsules/<run> --task-title "<제목>" --json

python3 scripts/orca_taskctl.py dispatch --intent <intent> --run-id <run> \
  --task-id <create 가 돌려준 id> --capsule <create 가 돌려준 capsule 경로> \
  --terminal <handle> --json
```

**`--capsule` 을 반드시 넘기십시오.** Orca 는 Task ID 를 스스로 발급하므로 `create` 가 쓴 Capsule 디렉터리 이름과 실제 Task ID 가 다릅니다. `--capsule` 없이 Dispatch 하면 `dispatch` 가 Task ID 기준으로 Capsule 을 새로 만들어 **같은 Task 에 Capsule 이 두 벌 생기고 Task `spec` 이 가리키는 쪽과 어긋납니다.** `--capsule` 을 주면 재확장하지 않고 그 파일을 그대로 쓰며, 파일이 없으면 기동하지 않고 종료 코드 2 로 거부합니다.

고지문에는 Capsule 절대 경로, `allowed_write_files` 준수, 허용 목록 밖 파일명 생성 금지, `commit_count: 0` 이면 `escalation`, 보고 경로, **그리고 `dispatch-show` 로 조회한 유효 `dispatchId`** 가 들어갑니다. 마지막 항목이 재 Dispatch 후 `capability is revoked` 거부를 막습니다.

Capsule 경로는 항상 `resolve()` 로 절대화됩니다. 워커는 다른 워크트리에서 돌기 때문에 상대 경로로는 파일을 찾지 못합니다.

전송이 실패하면 `capsule_notice.status` 가 `failed` 가 되고 **종료 코드 3** 을 돌려줍니다. **조용히 넘어가지 않습니다.** `--no-capsule-notice` 는 습관적으로 쓰지 않습니다.

**`dispatch` 및 `create` 종료 코드**입니다. 3 은 "워커는 떴지만 정본 지시가 도달했는지 확인하지 못했다" 는 뜻이며, 4 는 "정본 스킬 영수증이 없거나 만료되어 조율 작업을 시작할 수 없다"는 뜻입니다.

| 코드 | 의미 |
| :---: | --- |
| 0 | 기동 성공 + 지시 도달 확인 |
| 1 | 워커 기동 실패, 또는 동시 쓰기 워커 상한 초과로 거부 |
| 2 | 인자·파일·계약 오류 (Capsule 없음, `review_checklist` 누락 등) |
| 3 | 기동은 성공했으나 지시 도달 미확인 (신뢰 대화창 판정 불가, 터미널 미정착, 고지 전송 실패) |
| 4 | 정본 스킬(`orca skills get orchestration`) 영수증 부재·불일치·만료로 거부 |

3 을 받으면 워커 터미널을 직접 확인한 뒤 진행합니다. 확인 없이 넘어가려면 `--allow-unverified-delivery` 를 명시해야 합니다. 4 를 받으면 `python3 scripts/orca_skill_receipt.py issue` 로 영수증을 갱신하거나 의도적 우회 시 `--skip-skill-receipt` 를 지정합니다.

### 3.5 Grok 워커 기동 및 터미널 부착 절차

Grok 워커는 `orca terminal create --worktree path:<워크트리> --command grok` 으로 TUI 대화형 세션을 먼저 띄운 뒤, `orca_taskctl dispatch --terminal <handle>` 로 붙입니다.

```bash
# 1. Grok TUI 터미널 생성 (대화형 TUI 기동)
orca terminal create --worktree path:<워크트리> --title "<섹션명>" --command grok

# 2. (선택) 워커 터미널 사전 준비
python3 scripts/orca_taskctl.py prepare-worker --terminal <handle> --cli-type grok

# 3. Task 생성 및 터미널 부착 Dispatch
python3 scripts/orca_taskctl.py create --intent <intent> --run-id <run> --capsule-dir .orca/capsules --json
python3 scripts/orca_taskctl.py dispatch --intent <intent> --terminal <handle> --capsule <capsule_path> --model grok-4.6 --json
```

`orca_taskctl` 은 `prepare-worker --cli-type grok` 및 `dispatch --terminal` 시 메타데이터, `--model` 또는 `orca terminal show` 명령을 통해 CLI 종류를 `grok` 으로 자동 식별하여 파일 편집 모드 전환 오동작 없이 안전하게 작업을 투입합니다.

### 3.6 Cline(ClinePass) 워커 기동 절차

OpenCode Go 월간 한도 소진 뒤 워커 경로로 Cline CLI 3.0.76(ClinePass 구독)을 씁니다.
런처는 `scripts/orca_cline_launch.py` 이며 `scripts/orca_opencode_launch.py` 와 같은 계약입니다
(preamble 대기 -> 역할별 고지문 -> `os.execvpe` 로 TUI 인계).

```bash
# 1. Cline TUI 터미널 생성 (런처가 preamble 을 기다렸다가 cline -i 로 기동)
orca terminal create --worktree path:<워크트리> --title "<섹션명>" \
  --command "uv run python scripts/orca_cline_launch.py \
    --model cline-pass/deepseek-v4.1-flash-1017 --role builder"

# 2. Task 생성 및 터미널 부착 Dispatch
python3 scripts/orca_taskctl.py dispatch --intent <intent> --run-id <run> \
  --task-id <task_id> --capsule <capsule_path> --terminal <handle> --json
```

기동 argv 는 `cline -i -P cline-pass -m <model> --thinking <level> -c <워크트리> "<지시문>"` 입니다.
프롬프트를 위치 인자로 주면 TUI 가 뜨면서 첫 지시로 실행되고, 상태줄에
`ClinePass: DeepSeek V4.1 Flash 1017 (high)` 가 표시됩니다.

| 인자 | 기본값 | 동작 |
| --- | --- | --- |
| `--model` | (필수) | 아래 허용 목록만 받습니다. 목록 밖 값은 기동 전에 종료 코드 2 로 거부합니다 |
| `--thinking` | `high` | `none\|low\|medium\|high\|xhigh` 중 그 모델이 실제로 지원하는 값만 통과합니다 |
| `--role` | `auto` | `builder` 면 커밋 고지, `reviewer` 면 커밋 금지 고지, `auto` 면 지시문 표지로 판정 |
| `--preamble` | `.orca/preamble.txt` | 고유 `preamble_*.txt` 를 기다렸다가 읽고 삭제합니다 |
| `--timeout-sec` | `300` | preamble 대기 한도 |
| `--no-commit-notice` | 꺼짐 | 어떤 고지문도 붙이지 않습니다 |
| `--no-keep-open` | 꺼짐 | cline 기동 실패 시 셸로 이어받지 않고 127 을 반환합니다 |

**허용 모델 목록**(cline 3.0.76 패키지의 cline-pass 카탈로그에서 확인):

| 모델 ID | 허용 추론 등급 |
| --- | --- |
| `cline-pass/deepseek-v4.1-flash-1017` | none, low, high |
| `cline-pass/deepseek-v4-pro` | none, high, xhigh |
| `cline-pass/glm-5.3` | low, high |
| `cline-pass/glm-5.3-flash` | low, high |
| `cline-pass/kimi-k3` | none, low, high |
| `cline-pass/kimi-k3.1-pro` | none, low, high |
| `cline-pass/qwen3.8-max` | low, medium, xhigh |
| `cline-pass/minimax-m3.1-flash` | low, medium, high, xhigh |
| `cline-pass/muse-spark-1.3-contributor` | low, medium, high, xhigh |

**워크트리 밖 실행은 거부합니다.** 런처는 current working directory 가 연결 워크트리
(`git worktree add`) 안에 있는지 확인하고, 주 작업 트리이거나 git 저장소 밖이면 preamble 을
소비하지 않고 종료 코드 2 로 끝납니다. Cline 에는 `-c` 로 워크트리 루트를 넘겨 하위
디렉터리에서 시작해도 작업 범위가 흔들리지 않게 합니다.

Cline TUI 는 승인 대화창을 자체적으로 처리하고(`--auto-approve` 기본값 true), shift+tab 으로
파일 편집 모드를 바꾸는 CLI 가 아니므로 `orca_taskctl` 의 승인 준비 4단계는 예약하지 않습니다.

### 3.6.1 감시기 Cline 차단 신호

`scripts/orca_worker_watch.py` 는 기존 차단 신호 표에 Cline TUI 신호를 더했습니다.
문구는 cline 3.0.76 패키지의 TUI 렌더 코드에서 확인했고 근거는
`docs/ops/orca_cline_tui_strings_20261213.md` 에 남겼습니다.
기존 원칙대로 화면 끝부분만 검사하므로 지나간 대화창은 차단으로 오판하지 않습니다.

| 화면 문구 | 분류 | 사유와 조치 |
| --- | --- | --- |
| `ClinePass limit reached` | failure | 구독 한도 소진. 모델 변경 또는 사용량 기반 과금 전환 후 재기동 |
| `No access to ClinePass subscription models yet` | failure | 구독 없음. 구독 확인 또는 다른 공급자로 재기동 |
| `Cline account requires re-authentication` | failure | 인증 만료. `cline auth` 재인증 후 같은 Task 재전송 |
| `Cline needs permission` | prompt | 도구 승인 대화창. 화면을 읽고 `[y]` 승인 또는 `[n]` 거부 |
| `Approve tool call?` | prompt | 도구 승인 대화창 (본문 표지) |

---

## 4. `orca_model_router` 도구 규약

`scripts/orca_model_router.py`는 위험도 판정, 모델 풀 매핑, 가용성 검증과 실행 신뢰도 기록을 수행합니다.

### 4.1 서브커맨드 목록

| 서브커맨드 | 주요 인자 | 설명 |
| --- | --- | --- |
| **`classify`** | `--capsule <path>` 또는 `--objective <txt>` + `--why-now <txt>`<br>`--role <role>`<br>`--json` | 텍스트/Capsule을 분석해 위험도 등급(`high`, `medium`, `low`)과 권장 모델을 분류합니다. |
| **`probe`** | `--model <id>` (필수)<br>`--timeout <sec>`<br>`--json` | 대상 모델의 실제 호출 가용성을 테스트합니다. |
| **`route`** | `--capsule <path>` 또는 `--objective <txt>`<br>`--risk <level>`<br>`--role <role>`<br>`--model <id>`<br>`--no-probe`<br>`--json` | 위험도 분류와 probe 검증을 통합 수행하여 최종 모델 및 fallback 모델을 결정합니다. |
| **`list`** | 없음 | 등록된 모델 풀, 티어, 자동 선택 대상 여부를 출력합니다. |
| **`reliability-record`** | `--pool <name>`<br>`--role <role>`<br>`--status <succeeded\|failed>`<br>`--failure <kind>`<br>`--elapsed-sec <sec>`<br>`--observation-id <id>`<br>`--state <path>`<br>`--json` | 무료 풀 실행 결과를 역할별 최근 이력에 기록합니다. |

### 4.2 위험도 분류 (`classify_risk`) 규칙

- **대소문자 무관 (`re.IGNORECASE`)**: `DROP`, `drop`, `DB`, `db` 등 모든 케이스를 원문에서 검사합니다.
- **우선순위**: high 키워드가 1개라도 있으면 `high` -> medium 키워드가 있으면 `medium` -> 미매칭 시 `low`.
- **판정 근거 기록**: 매칭된 키워드 목록(`reasons`)을 함께 반환하여 판정 투명성을 제공합니다.

| 위험도 등급 | 대표 키워드 (정규식 단어 경계 매칭) |
| --- | --- |
| **`high`** | `merge`, `병합`, `deploy`, `배포`, `DB`, `database`, `schema`, `스키마`, `migration`, `마이그레이션`, `DROP`, `DELETE`, `promotion`, `승격`, `cutover`, `컷오버`, `production`, `운영`, `retrain`, `재학습`, `security`, `보안`, `secret`, `시크릿` |
| **`medium`** | `refactor`, `리팩토링`, `optimize`, `최적화`, `performance`, `성능`, `model`, `모델`, `API`, `endpoint`, `엔드포인트`, `config`, `설정`, `cache`, `캐시` |
| **`low`** | `doc`, `문서`, `test`, `테스트`, `lint`, `format`, `포맷`, `typo`, `comment`, `주석`, `rename`, `chore` |

### 4.3 모델 풀 정책 (`MODEL_POOL`)

| 풀 이름 | 모델 ID | 프로바이더 | 티어 | 자동 선택 (`auto_selectable`) | 적합 역할 | 비고 |
| --- | --- | --- | --- | --- | --- | --- |
| `gemini-flash-high` | `gemini-3.8-flash-high` | gemini | primary | **대상 (True)** | builder, reviewer, investigator, benchmarker, documenter | 주력 워커. 분석·감사·구현 |
| `gemini-flash-medium` | `gemini-3.8-flash-medium` | gemini | primary | **대상 (True)** | builder, reviewer, investigator, benchmarker, documenter | medium 이하 주력 워커 |
| `gemini-flash-low` | `gemini-3.8-flash-low` | gemini | primary | **대상 (True)** | investigator, benchmarker, documenter | 지연 우선 조사·계측·문서화 |
| `gemini-3.7-flash-high` | `gemini-3.7-flash-high` | gemini | secondary | **비대상 (False)** | builder, reviewer, investigator, benchmarker, documenter | Gemini 3.7 Flash 수동 지정 전용 (3.8 롤백 및 비교 검증용) |
| `gemini-3.7-flash-medium` | `gemini-3.7-flash-medium` | gemini | secondary | **비대상 (False)** | builder, reviewer, investigator, benchmarker, documenter | Gemini 3.7 Flash 수동 지정 전용 (3.8 롤백 및 비교 검증용) |
| `gemini-3.7-flash-low` | `gemini-3.7-flash-low` | gemini | secondary | **비대상 (False)** | investigator, benchmarker, documenter | Gemini 3.7 Flash 수동 지정 전용 (3.8 롤백 및 비교 검증용) |
| `claude-sonnet` | `claude-sonnet-5` | claude | secondary | **대상 (True)** | reviewer, builder | 로컬 Claude Pro 전용 풀 (/opt/homebrew/bin/claude). contextWindow 1M, effort medium. WORKER_MODEL_NOTICE 후 명시 배정하는 수동 보조 워커. probe 전송은 claude-cli 경로 분리 |
| `grok-4.6` | `grok-4.6` | grok | secondary | **비대상 (False)** | reviewer, builder, investigator | SuperGrok 로컬 Grok CLI (/opt/homebrew/bin/grok). effort high 는 코디네이터 등급으로 워커 자동 배정 제외, 워커 등급은 medium/low. WORKER_MODEL_NOTICE 후 명시 배정 |
| `grok-4.5` | `grok-4.5` | grok | secondary | **비대상 (False)** | reviewer, builder, investigator | SuperGrok 로컬 Grok CLI (/opt/homebrew/bin/grok). grok-4.5 워커 모델. WORKER_MODEL_NOTICE 후 명시 배정 |
| `claude-opus` | `claude-opus-5` | claude | coordinator_reserve | **비대상 (False)** | (워커 사용 불가) | 예비 코디네이터. 워커 지정 시 거부 |
| `codex` | `gpt-5.6-terra` | codex | coordinator | **비대상 (False)** | (워커 사용 불가) | **기본 코디네이터 (medium). 기본값 변경 전 `MODEL_CHANGE_NOTICE`, Sol High는 사용자 승인 후 고위험 최종 판정에만 수동 사용하며 워커 지정 시 거부(오류)** |
| `opencode-free` | `opencode/nemotron-3.5-lightning-free` | opencode | free | **비대상 (False)** | (격리) | 장문 지시 붕괴 실측으로 재시험 전 배정 중단 |
| `cerebras-oss` | `cerebras/gpt-oss-120b` | cerebras | free | **비대상 (False)** | investigator | 컨텍스트 65,536 / 출력 8,192. Capsule 범위 작업 전용 |

> **모델 ID 는 반드시 실측으로 확인한 값만 적습니다.** 2026-08-16 까지 `opencode-free` 의 ID 가
> 자리표시자 `opencode-free` 였고 실제 호출 시 `Model not found` 였습니다. `opencode` 는
> `provider/model` 형식을 요구하며 실재 모델 목록은 `opencode models` 로 확인합니다.
> `codex` 의 프로바이더도 `opencode` 로 잘못돼 있었습니다. 자리표시자 ID 는 probe 가
> 항상 실패하므로 그 풀을 조용히 사용 불가로 만듭니다.

### 4.3.1 저가·무료 풀 조건부 개방 (`--allow-free`)

무료 풀은 기본적으로 자동 선택 대상이 아닙니다(`auto_selectable: False`). 다음 **세 조건을
모두** 만족할 때만 `--allow-free` 로 주 모델이 될 수 있습니다.

| 조건 | 값 | 근거 |
| --- | --- | --- |
| 역할 | `builder`, `investigator` | 실측한 두 역할만 개방. `reviewer` 는 임계 경로 |
| 위험도 | `low` | `medium` 이상은 재작업 비용이 개방 이득을 넘음 |
| 쓰기 범위 | 허용하되 병합 전 검증 경고 | Level 1·테스트·코디네이터 검토를 생략할 수 없음 |

조건 판정은 `free_pool_eligibility()` 가 담당하고, Capsule 을 읽을 수 없으면 fail-closed 로
쓰기 있음으로 봅니다. 무료 풀이 실제로 선택되면 두 경고가 반드시 발행됩니다.

1. 산출물 재검증 필수 및 임계 경로 금지
2. 컨텍스트 한도 경고. `max_tokens` 가 200,000 미만이면 그 수치를, 미확인이면 미확인 사실을 알립니다

`codex` 는 코디네이터 풀이므로 `FREE_POOL_ORDER` 에 넣지 않습니다.

### 4.3.2 역할별 rolling reliability

`data/model_reliability_history.json`은 Git 미추적 운영 상태입니다. 풀·역할별 최근
10회 결과를 보며, 3회 미만은 순위를 바꾸지 않습니다. 최근 성공률이 50% 미만이면
강등하고 3회 연속 실패하면 해당 역할 후보에서 제외합니다. builder 결과는
investigator 순서에 영향을 주지 않습니다.

`orca_taskctl dispatch`가 무료 풀의 모델·역할·시작 시각을 Capsule 옆
`routing.json`에 기록하고, `finalize`가 검증 종료 코드 0·1을 성공·실패로 한 번만
반영합니다. 도구 오류인 종료 코드 2는 모델 결과로 단정하지 않습니다. 벤치마크
러너는 종료 코드·커밋 유무·시한 초과를 직접 기록합니다. 실행 식별자로 중복
Finalize나 재수집도 한 번만 반영합니다.

### 4.4 모델 가용성 Probe 판정 기준

`probe_model`은 프로바이더별 실제 CLI 명령을 실행하여 가용성을 판정합니다:
- **`gemini` / `claude`**: `agy --model {model} --print ping --print-timeout 15s`
- **`opencode` / `cerebras`**: `opencode run --model {model} ping`
- **`codex`**: `codex exec ping`

`stdin` 은 `subprocess.DEVNULL` 로 닫습니다. `codex` 는 stdin 이 열려 있으면 추가 입력을
기다려 타임아웃을 소진할 수 있습니다.

`cerebras` 프로바이더는 `opencode.json` 에 `apiKey` 필드가 없고(2026-10-05 에
`{env:CEREBRAS_API_KEY}` 참조 제거) **프로세스 환경변수 `CEREBRAS_API_KEY`** 로
인증합니다. 저장소 `.env` 는 셸로 export 되지 않으므로 probe 가 `.env` 에서
키를 읽어 subprocess `env` 로만 전달합니다. **키 값은 로그·예외·경고·문서 어디에도
출력하지 않으며**, 없을 때는 값 대신 `CEREBRAS_API_KEY 미설정` 사실만 알립니다.

**가용 판정 조건**:
1. 하위 프로세스 종료 코드가 `0`이어야 합니다.
2. **실제 응답 본문(`stdout.strip()`)이 비어 있지 않아야 합니다** (응답 없는 거짓 양성 차단).
3. `stderr`에 치명적인 디렉터리 오류(`Error:`, `Failed to`)가 없어야 합니다 (단순 경고나 버전 안내는 허용).

비정상 종료 시 원인을 분류하여 상세 내용(`detail`)에 기록합니다:
- 할당량 초과: `quota`, `resource_exhausted`, `429`
- 인증 실패: `unauthorized`, `forbidden`, `auth`, `api_key`, `401`, `403`
- 명령어/모델 없음: `not found`, `no such file`
- 타임아웃: 지정된 제한 시간 초과

---

## 5. `orca_skill_receipt` 도구 및 정본 영수증 게이트

`scripts/orca_skill_receipt.py`는 코디네이터가 Orca 정본 스킬(`orca skills get orchestration`)을 확인하지 않고 워커를 띄우는 것을 기계적으로 방지하는 **2층 방어 체계**의 핵심 도구입니다.

### 5.1 2층 방어 체계 아키텍처

| 계층 | 구성 요소 | 동작 방식 | 실패 시 영향 |
| --- | --- | --- | --- |
| **1층 (자동 주입)** | `.claude/settings.json` `SessionStart` 훅 | 세션 시작 시 `python3 scripts/orca_skill_receipt.py issue \|\| true` 자동 실행 | 실패해도 세션 시작을 차단하지 않음 (fail-open) |
| **2층 (엄격 게이트)** | `scripts/orca_taskctl.py` `create` / `dispatch` | 정본 영수증의 실시간 유효성(`sha256`, `appVersion`, 세션 핸들) 대조 | 영수증 부재 또는 불일치 시 종료 코드 `4`로 즉시 거부 (fail-closed) |

### 5.2 영수증 데이터 스키마 (`ORCA_SKILL_RECEIPT_V1`)

새 영수증은 세션별 `.orca/skill_receipts/<핸들>.json` 경로에 우선 저장하며, 세션 파일이 없으면 레거시 `.orca/skill_receipt.json` 경로도 호환을 위해 읽습니다. 두 경로 모두 Git 미추적입니다.

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `schema` | string | `ORCA_SKILL_RECEIPT_V1` |
| `skill_name` | string | 대상 스킬 식별자 (`orchestration`) |
| `canonical_command` | string | 정본 조회 명령 (`orca skills get orchestration`) |
| `sha256` | string | 발급 시점의 정본 스킬 본문 SHA-256 다이제스트 |
| `app_version` | string | 발급 시점의 Orca 런타임 버전 (`result.runtime.appVersion`) |
| `coordinator_handle` | string \| null | 발급한 코디네이터 터미널 핸들 |
| `receipt_scope` | string | 영수증 경로 범위 (`session`, `legacy`, `explicit`) |
| `issued_at` | number | 발급 시각 Unix 타임스탬프 |
| `issued_at_iso` | string | 발급 시각 ISO 8601 문자열 |

### 5.3 실시간 검증 (`verify`) 및 거부 기준

게이트 검증(`verify_skill_receipt`)은 단순히 영수증 파일 존재 여부만 보지 않고, **그 자리에서 정본과 런타임 상태를 실시간 재조회**하여 대조합니다:

1. **파일 존재 및 스키마 검증**: 영수증 파일이 없거나 JSON 파싱에 실패하면 즉시 거부.
2. **런타임 버전 대조**: 실시간 `orca status --json` 의 `appVersion` 과 영수증의 `app_version` 이 다르면 거부 (Orca 업데이트 후 낡은 스킬 지침 방지).
3. **정본 내용 SHA-256 대조**: 실시간 `orca skills get orchestration` 의 해시와 영수증의 `sha256` 이 다르면 거부 (정본 문서 갱신 후 낡은 지침 재사용 방지).
4. **코디네이터 세션 대조**: 영수증의 `coordinator_handle` 과 현재 세션 핸들이 상이하면 타 세션 영수증 재사용으로 간주하여 거부. (핸들 조회가 불가한 환경에서는 해당 항목만 건너뛰고 나머지 검사 유지).

### 5.4 CLI 서브커맨드 및 해소 명령

- **발급 (단일 명령)**:
  ```bash
  python3 scripts/orca_skill_receipt.py issue
  ```
- **검증**:
  ```bash
  python3 scripts/orca_skill_receipt.py verify
  ```
- **단일 우회 플래그 (`--skip-skill-receipt`)**:
  게이트를 의도적으로 우회해야 하는 긴급 상황에서는 `create` 및 `dispatch` 서브커맨드에 `--skip-skill-receipt` 를 지정합니다. 사용 시 stderr 에 경고가 출력되고 Dispatch 기록에 보존됩니다. 환경변수를 통한 추가 우회는 엄격히 금지됩니다.

---

## 6. 통제면 무결성 보장 규약 (O-04, O-05, O-06 및 신규 D/E/F)

### 6.1 DAG 의존성 자동 연결 (O-04, 신규 E)

- **리뷰 Task 자동 의존성**: `role: reviewer` Intent에 명시된 `target_task` (또는 `target_task_id`, `builder_task`)는 `create` 시 `--deps` 인자가 명시되지 않으면 자동으로 `["<target_task>"]` JSON 배열로 변환되어 `orca orchestration task-create --deps` 에 연결됩니다. 의존성 연결은 Task 생성 시점(create/rework)의 고유 책임이며, 이미 생성된 Task에 워커를 배정하는 `dispatch` 단계에서는 `--deps`를 지원하지 않습니다 (과장된 옵션 및 도움말 제거).
- **재작업(rework) Task DAG 이력 보존**: `rework` 하위 명령은 반려된 원본 Task ID를 새 재작업 Task의 `--deps` 로 기본 연결합니다. 이를 통해 반려 후 재작업 흐름이 Orca Orchestration DAG에 명시적으로 연결되어 보존됩니다.

### 6.2 완료 보고 스키마 단일 진실 원천 (O-05)

- **단일 정본 (`WORKER_DONE_SCHEMA_SPEC`)**: `scripts/orca_contract.py` 에 모든 필드의 필수 여부, 고지문 설명, 템플릿 기본값을 단일 사전으로 정의합니다.
- **파생 규약**:
  1. `scripts/summarize_worker_done.py` 의 `REQUIRED_FIELDS` 는 정본에서 직접 import 됩니다.
  2. `scripts/orca_taskctl.py` 의 `WORKER_REPORT_SCHEMA` 및 Capsule 고지문은 `render_worker_report_schema()` 로 정본에서 동적 생성됩니다.
  3. `.agents/templates/worker_done_v2.json` 은 `render_worker_done_template()` 출력과 100% 완전 일치하도록 강제되며, `sync_worker_done_template()` 으로 정본에서 직접 동기화됩니다.
- **`dispatch_id` 선택 필드 유지 (optional)**: Orca 수명주기 메시지의 `dispatchId`와 보고 JSON의 `dispatch_id`는 계층이 다릅니다. 보고 JSON에서 이를 필수화하면 기존 검증 게이트 및 과거 완료 보고서와의 하위 호환성이 깨지므로 `required: False` 인 선택 필드로 정의하여 유연성과 하위 호환성을 유지하되, 템플릿(`worker_done_v2.json`)에는 일관되게 제공합니다.

### 6.3 비감독 Dispatch 수명주기 영수증 및 잔류 검사 (O-06, 신규 F)

- **비감독 영수증 발급 및 fail-closed 검증**: 터미널 부착(`--terminal`) 또는 `--inject` 기반 비감독 기동 시, Orca DB에 `worker_dispatches` 행이 남지 않는 문제를 해결하기 위해 `.orca/dispatch_receipts/<task_id>.json` 에 기계 판독 가능한 영수증을 기록합니다.
  - 필수 필드: `schema`, `task_id`, `dispatch_id`, `terminal`, `handle`, `worktree_path`, `started_at`, `supervised: false`
  - **기동 전 사전 기록 (fail-closed)**: 비감독 기동 직전 preflight 단계에서 영수증 작성을 검증하며, 기록 실패 시 워커를 기동하지 않고 **종료 코드 2**로 거부합니다. 영수증이 없으면 잔류 감사가 불가능해지기 때문입니다. 오직 명시 플래그인 `--skip-dispatch-receipt` 로만 우회할 수 있으며 우회 시 경고가 출력됩니다. 기동 성공 후 최종 dispatch_id로 갱신되며, 기동 실패 시 사전 작성된 영수증 파일은 즉시 정리(삭제)됩니다.
- **완료 세션 잔류 감사 연동**: `scripts/orca_settled_session_audit.py` 가 해당 영수증 디렉터리를 스캔하여, 비감독 경로로 기동된 세션이 완료(`completed`) 상태임에도 터미널이 열려 있는 경우 잔류 세션으로 검출하고 후속 Dispatch 를 차단합니다.

### 6.4 Capsule 경로 정합성 및 워크트리 자동 배치 (신규 D)

- **Task spec 경로와 실제 Task ID 경로의 완전 동기화**: `rework` 명령은 Task spec이 생성 시점에 가리킨 잠정 경로(`.orca/capsules/<task_id>_rework/capsule.yaml`)와 Orca가 발급한 실제 새 Task ID 경로(`.orca/capsules/<actual_task_id>/capsule.yaml`) 양쪽 모두에 Capsule 파일을 작성하며, 두 사본의 내용이 100% 동일함을 보장합니다.
- **`--worktree` 자동 배치 지원**: `rework --worktree <path>` 를 지정하면 지정된 워크트리 디렉터리 내 `.orca/capsules/...` 에도 새 Capsule 사본이 자동으로 배치되어, 코디네이터가 수동으로 `cp` 할 필요가 없습니다.
- **기동 전 Capsule 실존 검증 및 워크트리 자동 배치 (fail-closed)**: `dispatch` 실행 시 Capsule 정본 파일 실존 여부를 검증하며, 파일이 없으면 **종료 코드 2**로 기동을 거부합니다. 격리 워크트리가 지정되었거나 터미널에서 워크트리가 확인된 경우, 워크트리 내 Capsule 파일을 자동으로 배치하고 최종 부재 시 종료 코드 2로 거부하여 워커가 엉뚱한 Capsule을 열거나 실패하는 문제를 원천 차단합니다.

### 6.5 Level 1 검증 게이트의 backend_mypy 능력 검증 (신규 B)

- **`src/` 파이썬 변경 시 mypy 필수화**: `scripts/orca_level1_gate.py` 의 `_path_capabilities` 는 `src/` 하위 `.py` 파일(또는 와일드카드) 변경에 대해 기존 `CAP_BACKEND_PYTEST` 뿐 아니라 신규 `CAP_BACKEND_MYPY` (`backend_mypy`) 능력을 필수로 부과합니다.
- **허용 실행 러너 추가**: `parse_verification_command` 의 명령 허용 목록에 `uv run mypy ...` 가 등록되어 정규 검증 명령으로 파싱 및 실행됩니다.
- **`--strict` 모드 fail-closed 강제**: 변경 범위에 `backend_mypy` 가 요구되는데 Capsule 의 검증 명령에 `uv run mypy` 가 누락되어 해당 능력이 미검증(`uncovered_capabilities`)으로 남으면, 게이트 3 은 `skipped` 로 판정되고 `--strict` 실행 시 최종 실패(`verdict: fail`, 종료 코드 1)로 병합이 차단됩니다.

### 6.6 게이트 6 다중 worker_done 보고서 합집합 검증 (신규 C)

- **재작업 브랜치 검증 지원**: 재작업 등으로 둘 이상의 `worker_done` 보고서가 존재하는 브랜치에 대해 `--report` 인자를 반복 지정하거나 쉼표(`,`)로 구분하여 전달할 수 있습니다.
- **합집합 diff 대조 및 개별 계약 검증**:
  - `changed_files` 는 모든 보고서의 합집합(`union_changed_files`)을 구해 실제 브랜치 diff(`git diff base...branch`)와 1:1 대조합니다.
  - 나머지 진실성 검사(필수 계약 필드, 커밋/브랜치 실존성, 검증 명령 건수 일치, verdict)는 각 보고서별로 독립 수행하며, 어느 하나라도 위반이 있으면 게이트 6 은 `fail` 로 판정됩니다.
- **단일 보고서 100% 하위 호환**: 단일 보고서 지정 시 기존과 동일한 단일 요약 `raw_data` 및 digest 출력을 유지합니다.

### 6.7 Intent 선언 보존 및 Capsule 자동 확장 병합 (신규 G)

- **`expand` 의 Intent 선언 보존**: `scripts/orca_taskctl.py` 의 `parse_intent` 는 Intent YAML 내 `verification_commands` 및 `shared_resources` 블록을 정식 파싱하여 보존합니다.
- **공유 자원 안전 병합**: `resolve_shared_resources` 는 파일 경로에서 자동 감지된 공유 자원(`features_py`, `docker`)과 Intent 에 명시된 자원(`redis`, `docker` 등)을 누락 없이 병합합니다.
- **미선언 시 mypy 자동 부착**: Intent 에 `verification_commands` 가 명시되지 않은 경우, `src/` 하위 변경에 대해 `CAPABILITY_COMMANDS` 에 따라 `uv run mypy src` 가 자동으로 부착되어 Capsule 이 생성됩니다.

### 6.8 워커 워크트리 최소 `.env` 준비 (신규 H)

- **주 저장소 `.env` 전체 복사 제거**: 워커 워크트리에 주 저장소 `.env` 를 통째로 복사하지 않습니다. `scripts/orca_prepare_worktree.py` 가 `scripts/orca_worker_env.py` 의 허용 목록 `ALLOWED_WORKER_ENV_KEYS` 키만 담은 최소 `.env` 를 씁니다.
- **외부 서비스 비밀값 비전달**: `G2B_SERVICE_KEY`, `G2B_USRINFO_SERVICE_KEY`, `GEMINI_API_KEY`, `MODEL_MANIFEST_SIGNING_KEY`, `MYSQL_ROOT_PASSWORD`, `GF_SECURITY_ADMIN_PASSWORD`, `ALERTMANAGER_SLACK_WEBHOOK_URL`, `MLOPS_WEBHOOK_URL` 는 워커에게 넘기지 않습니다.
- **SECRET_KEY 재생성**: 원본 값을 복사하지 않고 워크트리마다 `secrets.token_hex(32)` 로 새로 만듭니다.
- **기존 .env 정리**: 기존 워크트리 `.env` 에 금지 키가 남아 있거나 `SECRET_KEY` 가 주 저장소 값과 같으면 최소 `.env` 로 다시 씁니다. `--check` 는 그 상태를 미준비로 판정합니다.
- **잔여 위험**: 허용 목록의 DB 접속 키(`DATABASE_URL`, `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`)는 읽기 전용 조회(`scripts/db_readonly_query.py`)에 필요해 허용합니다. 같은 자격증명으로 쓰기도 가능한 잔여 위험이 남으므로 워커는 조회에만 사용합니다.

### 6.9 검증 실행 기록 재사용과 전량 시험 반복 제거 (신규 I)

- **공용 실행 기록 위치**: `scripts/orca_run_verification.py` 가 명령마다 `git rev-parse HEAD^{tree}`, 작업 트리 깨끗함 여부, 실행 시각, 명령 문자열, gitignore 대상 검증 입력 지문(`inputs_fingerprint`), 출력 요약 해시(`summary_hash`)를 기록하고 주 저장소 공통 위치 `.cache/verification_records/<tree>.json` (`git rev-parse --git-common-dir` 기준)에 저장합니다. Level 1 게이트 3 과 `scripts/premerge_full_suite_gate.py` 도 같은 형식으로 기록하고 읽습니다.
- **재사용 조건**: 같은 tree 해시, 같은 명령(기록 명령이 Capsule 검증 명령과 정확히 일치), 깨끗한 작업 트리(`worktree_clean: true`), 24시간 이내 `executed_at`, `exit_code: 0`, 현재 작업 트리의 gitignore 대상 검증 입력 지문(`inputs_fingerprint`) 일치, 필수 필드와 `summary_hash` 가 실제 `summary` 와 일치하는 기록 무결성, 유효한 서명, 지원 스키마(`VERIFICATION_RECORDS_V3`)를 모두 만족할 때만 명령을 재실행하지 않고 결과를 재사용하며 출력에 `reused <시각>` 을 남깁니다. `--no-reuse` 는 기록이 있어도 강제로 다시 실행합니다.
- **검증 입력 지문**: 지문은 추적 파일은 tree 해시로 이미 다루므로 gitignore 로 숨은 검증 영향 입력(`git ls-files --others --ignored --exclude-standard -z`, 예: `.env`, 로컬 색인)을 내용 해시로 묶습니다. 2MiB 이하 입력은 파일 내용 전체의 SHA-256 을 쓰고, 2MiB 를 초과하는 gitignored 입력이 하나라도 있으면 크기·mtime 지문을 쓰지 않고 재사용을 거부하며 사유를 출력하고 새로 실행합니다. `.cache`, `.venv`, `node_modules`, `__pycache__`, 각종 pytest/linter 캐시, `.orca`, `*.egg-info` 같은 캐시·빌드·런타임 산출물만 제외합니다. 지문 계산이 실패하면 빈 지문으로 두고 게이트 판정은 fail-closed 로 재사용을 거부합니다.
- **위협 모델**: 기록 재사용의 목적은 우발적 오래된 결과 재사용 방지이며, 같은 OS 계정에서 실행되는 악의적 워커의 위조 방어는 비목표입니다. 서명은 손상·우발적 수정 탐지용 무결성 검사일 뿐 동일 계정 워커 위조를 막는 권한 경계로 주장하지 않습니다. 기록 파일은 실행기만 쓰고, 게이트는 기록의 명령이 Capsule 검증 명령(또는 정본 전량 시험 명령)과 정확히 같은지, tree 와 `MERGE_HEAD` 병합 트리가 맞는지, `summary_hash` 와 지문, 서명 무결성이 일치하는지 대조합니다. 재사용은 주 저장소 git-common-dir 아래 `.cache/verification_records` 기록만 받고 워크트리 안의 기록 파일은 받지 않습니다. 최종 신뢰 경계는 서버 CI 의 필수 검사와 독립 재실행입니다.
- **병합 트리 기준**: 병합 커밋은 `main` 과 합친 결과 트리가 작업 브랜치 tree 와 다르므로 이전 기록이 재사용되지 않습니다. premerge 전량 시험 게이트는 병합 결과 트리(`git write-tree`) 기준으로 판정하며 트리가 같은 경우(빠른 전진 가능한 트리 동일)에만 재사용합니다.
- **빠른 루프**: `scripts/impacted_tests.py --base main` 은 `git diff --name-only <base>` 의 변경 파일에서 import 관계로 영향 시험을 고르고, 선택 결과가 비면 전량 시험 명령으로 넘어갑니다. 게이트와 병합 증거는 계속 전량 시험을 사용합니다. 전량 시험은 `pytest-xdist` 로 `-n auto` 병렬 실행이 가능하며 병렬에서 깨지는 시험은 표지나 고정으로 격리합니다. 고정 스키마(`concurrency_test`)를 모듈 픽스처에서 DROP/CREATE 하는 `tests/test_mysql_concurrency.py` 처럼 모듈 단위 고정 자원을 쓰는 시험이 worker 간에 충돌하지 않도록, `pyproject.toml` `addopts` 에 `--dist loadfile` 을 두고 `tests/conftest.py` 의 `pytest_configure` 는 xdist 병렬 실행이면 사용자가 `--dist loadgroup` 등을 지정해도 항상 파일 단위 분배(`loadfile`)로 고정합니다.

### 6.10 병합 전 bandit 보안 게이트 (2026-12-23)

- **검증 명령 허용 목록**: `scripts/orca_level1_gate.py` 의 `parse_verification_command` 가 `uv run bandit [-q] -c pyproject.toml -r src/ scripts/` 형태 하나만 허용하며, 다른 경로·설정·제외·심각도 완화 옵션은 거부합니다. bandit 은 기존 Capsule 에 강제 능력으로 추가하지 않아 발급된 Capsule 의 기존 판정을 깨지 않습니다.
- **푸시 전 자체 보안 검사**: `scripts/orca_merge_chain.py` 는 순차(`run_chain_single`)·묶음(`run_batch_chain`) 모두 병합 결과 트리에서 `src/` 또는 `scripts/` 의 `.py` 파일이 바뀌었으면 `uv run bandit -c pyproject.toml -r src/ scripts/` 를 직접 실행합니다. 실패·실행 불가·제한 시간 초과이면 커밋을 되돌리고 푸시하지 않고 `stopped.step = "bandit"` 과 사유를 결과에 남깁니다. 문서만 바뀐 병합은 검사를 건너뜁니다.
- **pre-commit 훅이 놓친 이유**: `.pre-commit-config.yaml` 에 bandit 훅이 있어도 2026-12-23 작업 커밋 `7631c14f` 는 `git commit --no-verify` 로 커밋되어 pre-commit 단계 훅이 실행되지 않았고, 이어 병합 커밋 `00c4d2c9` 에서도 pre-commit 단계 훅이 다시 돌지 않아 CI 가 뒤늦게 같은 파일에서 bandit 1.9.4 의 B105 를 발견했습니다. 따라서 로컬 훅에 의존하지 않고 병합 도구 자체가 푸시 전에 검사합니다.

### 6.11 훅 우회 재검사 게이트 13 (2026-12-23)

- **적용 경로**: `scripts/orca_level1_gate.py` 의 게이트 13(`gate13_hook_recheck`)이 Capsule 을 받는 Level 1 병합 판정에서 돕니다. 자동 병합기(`scripts/orca_merge_chain.py`)와 수동 병합 훅(`scripts/premerge_level1_gate.py` 가 검증하는 Level 1 strict 증거)이 같은 게이트 판정을 쓰므로 `--no-verify` 로 훅을 건너뛴 커밋도 main 에 들어가지 않습니다.
- **재실행 범위**: 기준 브랜치(`main`)가 아닌 브랜치가 더하는 변경 파일 전체에 대해 pre-commit 단계의 읽기 전용 검사를 다시 돌립니다. 다른 게이트가 이미 반복하는 orca-scope-guard(게이트 2), validate-agent-rules(게이트 4), ruff 린트(게이트 4b), bandit(병합 체인)는 중복하지 않고, 나머지 pre-commit 단계 훅인 ruff-format 검사, check-yaml, check-toml, check-merge-conflict, trailing-whitespace, end-of-file-fixer 를 재실행합니다.
- **ruff-format**: `ruff format --check --force-exclude --no-cache --config <pyproject> <상대 경로>` 순서로 하위 명령 뒤에 옵션을 두고 임시 폴더를 작업 폴더로 실행해 `pyproject.toml` 의 `extend-exclude` 가 같은 상대 경로로 적용되게 합니다. 제외 대상 파일은 막지 않습니다.
- **병합 표식**: 줄 시작 `<<<<<<< `, 정확히 `=======` 인 줄, 줄 시작 `>>>>>>> ` 가 한 파일에 순서대로 있고 앞의 둘 사이에 있을 때만 `check-merge-conflict` 실패로 막습니다. `======= 34 passed =======` 같은 로그, 마크다운 제목 밑줄, 시험 문자열은 막지 않습니다.
- **이진 파일**: `git show` 결과를 바이트로 읽어 NUL 바이트나 UTF-8 해석 실패가 있으면 pre-commit 의 `types: [text]` 처럼 이진으로 보고 텍스트 검사에서 건너뛰며 `raw_data.skipped_files` 와 `raw_data.skipped_checks`, `details` 에 기록합니다. 줄바꿈 변환이나 앞뒤 공백 제거 없이 원문 바이트를 그대로 검사합니다.
- **비밀값 검사**: gitleaks 를 마지막 파일 내용이 아니라 `main..브랜치` 의 모든 커밋에 `-m` 을 붙여 병합 커밋의 부모별 차이까지 검사합니다. 병합 커밋 finding 이 기준 브랜치(`main`) 파일에 이미 있던 줄과 같으면 main 에서 온 내용으로 보고 제외하며, 병합 커밋에서 새로 들어온 비밀값과 병합 뒤 다음 커밋에서 지운 비밀값은 막습니다. 찾은 비밀값 값은 출력·결과 JSON·로그 어디에도 남기지 않고 규칙 이름(`RuleID`)과 파일 위치만 남깁니다.
- **차단과 기록**: 검사 실패, `main` 에 있던 `.pre-commit-config.yaml` 의 브랜치 삭제, ruff/uv/gitleaks 등 도구 실행 불가, 제한 시간 초과는 모두 `required=True` 실패로 병합을 막고 어떤 검사가 어떤 파일에서 실패했는지 `details` 와 `raw_data.failures` 에 남깁니다. 문서만 바뀐 변경처럼 해당 검사의 대상 파일이 없으면 건너뛴 검사를 `raw_data.skipped_checks` 와 `details` 에 남깁니다. 2026-12-23 `main` 의 최근 첫 부모 병합 40건에 두 부모를 base·branch 로 넣어 재실행한 결과 40건 통과, 오차단 0건이었습니다.
- **부작용 없음**: 검사는 브랜치 tree 의 파일 내용을 읽고 임시 디렉터리(`orca-precommit-*`)에서 ruff 를 실행한 뒤 정리하므로 작업 트리와 `HEAD` 를 바꾸지 않고 임시 폴더를 남기지 않습니다. 네트워크로 도구를 새로 받지 않으며(`uv --offline --no-sync` 또는 로컬 실행 파일), 도구를 실행할 수 없으면 fail-closed 로 막습니다.

### 6.12 자동 병합기 무거운 운영 작업 회피 (2026-12-24)

- **대상 작업**: `scripts/orca_auto_merge.py` 는 재학습·일일 갱신·판정·하한율 감시처럼 메모리를 많이 쓰는 worker 작업과 겹치면 전량 시험을 시작하지 않고 병합을 건너뜁니다. 실행 중 판정은 Redis 의 `arq:in-progress:*` 키를 읽어 cron 작업 이름(`cron:<task>:<ms>`)과 수동 작업의 `arq:job:<id>` payload 함수 이름을 대조합니다. 5분 간격 예열(`warm_home_summary_task` 등), 매시 수집(`refresh_institution_catalog_task` 등), 일반 수집 작업은 `HEAVY_OPERATION_TASK_NAMES` 에 넣지 않아 낮 시간 병합을 막지 않습니다.
- **정기 시작 직전 차단(KST)**: worker 컨테이너 `TZ=Asia/Seoul` 과 arq cron 의 로컬 시각 해석에 맞춰 상수 `HEAVY_OPERATION_SCHEDULES_KST` 에 `core4_floor_retrain_task 00:30`, `development_data_refresh_task`·`nightly_schedule_task 02:00`, `weekly_retrain_task 월요일 03:00`, `judge_daily_task 03:30`·`21:40`, `drift_monitor_task 04:00`, `ml_auto_promotion_task 05:30`, `core4_floor_coverage_monitor_task 05:37` 을 둡니다. 시작 직전 여유는 상수 `HEAVY_OPERATION_LEAD_SECONDS` (15분, 2026-12-24 실측 기준 Level 1 게이트 330초 + 병합 결과 전량 시험 276초 = 전체 628초에 약 4분 여유)로 두고, `tests/test_auto_merge_heavy_ops_20261224.py` 가 `src/tasks/worker.py` 의 실제 cron 정의와 대조해 시각이 어긋나면 실패합니다.
- **실행 여부 확인 불가 시 fail-closed**: Redis 연결·조회가 실패하면 `heavy_operation_status_unavailable` 사유를 결과 `preconditions.failures` 에 남기고 병합을 실행하지 않습니다. 이 코드는 정상 회피가 아니라 사전 조건 실패이므로 상태 전이 알림(중복 방지 포함)을 보내고, detail 에는 예외 원문 대신 오류 종류 이름만 남깁니다.
- **여러 후보 재확인**: 첫 후보 전 사전 조건 검사 뒤에도 실제 병합 체인을 시작하기 직전에 후보마다 다시 확인하고, 충돌하면 그 후보와 남은 후보를 건너뜁니다. 묶음 병합(`--batch`)은 이미 실행한 호출의 결과를 기록하는 후속 순회에서 중복 확인하지 않습니다.
- **알림 중복 방지**: 실행 중(`heavy_operation_running`)이나 시작 직전(`heavy_operation_upcoming`) 회피만으로 끝난 회차는 `heavy_operation_avoided` 로 표시하고 상태 알림을 새로 보내지 않으며 기존 `notify_state.json` 을 바꾸지 않습니다. 앞선 정상 회차나 다른 사전 조건 실패 알림이 회피 회차 때문에 중복 발송되지 않습니다.

### 6.13 같은 브랜치 중복 리뷰 최신 판정 단일화 (2026-12-24)

- **브랜치 단위 최신 리뷰 선택**: `scripts/orca_auto_merge.py` 는 리뷰 Task 를 브랜치별로 묶고, 같은 브랜치에 리뷰가 여러 건이면 가장 최근 리뷰 하나만 병합 후보로 씁니다. 대상 빌더 보고서의 브랜치를 우선 쓰고 없으면 실행 기록의 브랜치 조회, 리뷰 보고서의 `reviewed_branch` 순으로 확인합니다.
- **최신 순서 기준**: Task 에 기록된 `created_at` 과 `completed_at` 만 사용하며 Task id 순서는 쓰지 않습니다. 같은 브랜치 리뷰의 최신 순서를 기록값으로 가릴 수 없으면 `review_recency_undetermined` 사유로 병합하지 않습니다.
- **최신 리뷰가 통과가 아닐 때**: 최신 리뷰가 fail, 진행 중, 중지, 보고 없음이면 앞선 pass 로 병합하지 않습니다. 밀려난 pass 리뷰는 `newer_review_fail`, `newer_review_in_progress`, `newer_review_stopped`, `newer_review_report_missing`, `newer_review_pass` 중 해당 사유와 `latest_review_task_id` 를 결과 JSON `skipped` 에 남깁니다. 최신 리뷰가 진행 중이거나 중지된 경우에도 각각 `review_in_progress`, `review_stopped` 사유를 남깁니다.
- **중복 병합 방지**: 같은 브랜치의 pass 리뷰가 여러 건이어도 최신 리뷰 하나만 후보가 되어 병합 체인에 브랜치가 한 번만 넘어갑니다. 옛 fail 뒤 최신 pass 이면 최신 pass 로 정상 병합합니다.
