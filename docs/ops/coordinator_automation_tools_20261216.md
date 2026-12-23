# 코디네이터 자동화 도구 (2026-12-16)

> 작성일: 2026-12-16
> 수정일: 2026-12-23
> 버전: v1.6.0

## 1. 목적

코디네이터가 매번 손으로 반복하던 작업을 단일 명령으로 묶고, Intent 에서 반복 금지
조항을 생략할 수 있게 합니다. 모든 도구는 현재 작업 트리 안에서만 동작하며 실제
Orca Run·Task·워커 생성이나 운영 DB 쓰기를 하지 않습니다.

| 도구 | 스크립트 | 핵심 동작 |
| --- | --- | --- |
| 워크트리 준비 | `scripts/orca_worktree_prep.py` | Capsule·증거 복사, `orca.capsule` 워크트리 설정, 빈 셸 회수 |
| 워커 실행 | `scripts/orca_launch_worker.py` | Docker 확인, 워크트리 생성·준비, `worker-start` 기동 |
| 원장 병합 | `scripts/orca_analysis_index_merge.py` | `docs/analysis/index.yaml` 충돌을 경로 합집합으로 해소 |
| 병합 체인 | `scripts/orca_merge_chain.py` | 게이트 증거 -> 전량 시험 -> main 병합 -> 규칙 검증 -> 푸시 -> 원격 브랜치 정리 -> 로컬 정리 |
| 자동 병합 | `scripts/orca_auto_merge.py` | 리뷰 pass 브랜치를 사전 조건 확인 뒤 병합 체인으로 자동 병합 |
| Intent 공통 사실 | `scripts/orca_taskctl.py` (`expand`) | 반복 금지 조항을 Capsule `ground_truth` 에 자동 삽입 |

---

## 2. 워크트리 준비 (a)

`orca worktree create` 직후, `--start`(worker-start) 전에 한 번 실행합니다.

```bash
python3 scripts/orca_worktree_prep.py <워크트리> \
  --repo <주 저장소> \
  --task-id task_<id> \
  --intent <intent_name> \
  --evidence improve_ref \
  --json
```

- `--task-id` 는 `.orca/capsules/task_<id>`, `--intent` 는 `.orca/capsules/task_<intent>`
  디렉터리를 워크트리로 복사합니다. `--capsule-name <디렉터리>` 로 추가 복사할 수 있습니다.
- `--evidence <이름>` 은 `.orca/evidence/<이름>` 디렉터리나 파일을 워크트리로
  복사합니다. 여러 개면 반복 지정합니다.
- `git config extensions.worktreeConfig true` 뒤 `git config --worktree orca.capsule
  <Capsule 경로>` 를 실행하고, `--worktree --get` 으로 실제 값을 확인합니다.
- `orca terminal list --worktree path:<워크트리> --json` 에서 **안전하게 빈 셀로 확인된
  terminal 만** `orca terminal close --terminal <handle>` 로 닫습니다. 확인되지 않거나
  조금이라도 불확실한 terminal 은 기본 보존하며 `preserved_handles` 와
  `preserved_reasons` 에 사유를 남깁니다. 다음은 절대 닫지 않습니다.
  - 주 저장소·워크트리 `.orca/dispatch_receipts/*.json` 과
    `.orca/capsules/*/dispatch_receipt*.json` 에 기록된 기동 receipt 핸들
  - `agentIdentity`·`role`·`owner`·`creator`·`kind` 등 역할/소유자 메타데이터가 있는 창,
    `worker-`·`coordinator`·`human`·`reviewer`·에이전트 이름이 제목에 들어간 창
  - `worktreePath`(또는 `cwd`) 가 없어 소속 워크트리를 확인할 수 없는 창,
    다른 워크트리의 창, `--keep-handle` 로 지정한 핸들
  - `connected`·`writable` 가 참이 아니거나 `verdict` 가 `live` 가 아니거나
    `orphaned` 인 창
  - 호출한 코디네이터 자신의 터미널(`ORCA_TERMINAL_HANDLE` 등 환경으로 식별)
  - `orca orchestration worker-list --json` 에서 활성 Dispatch
    (`running`·`ready`·`dispatched`·`starting`·`active` 또는 활성 terminal 상태)에
    연결된 terminal
  - `orca agent list --worktree path:<워크트리> --json` 에 해당 워크트리의 에이전트
    세션이 하나라도 있거나, `orca agent list`·`orca orchestration worker-list` 호출이
    실패·해석 불가한 경우(`safety_check_unavailable`, 불확실하면 닫지 않음)
  - 제목이 워크트리 디렉터리 이름과 다르거나, `preview` 가 없거나 마지막 줄이
    셸 프롬프트(`$ % # > ❯ ➜`)로 끝나지 않거나 실행 중 표시가 있는 창
- `orca worktree create` 가 만든 셸임을 명시적으로 아는 핸들은
  `--shell-handle <handle>` 로 넘겨 제목·프롬프트 확인을 생략할 수 있습니다
  (receipt 핸들·호출자·활성 Dispatch·에이전트 세션·`agentIdentity` 창은 그래도
  닫지 않습니다).
- 빈 셸 닫기를 건너뛰려면 `--no-close-shells` 를 씁니다. 복사할 Capsule 이나 증거가
  없으면 아무것도 바꾸지 않고 실패합니다.

---

## 3. 분석 원장 병합 (b)

`docs/analysis/index.yaml` 에 Git 충돌 표시(`<<<<<<<`, `|||||||`, `=======`,
`>>>>>>>`)가 남았을 때 실행합니다.

```bash
python3 scripts/orca_analysis_index_merge.py --root <저장소> --json
python3 scripts/orca_analysis_index_merge.py --root <저장소> --dry-run --json
```

- 양쪽 문서 목록을 `path` 기준 합집합으로 합치고 중복 항목을 제거합니다.
- 같은 경로가 양쪽에 있으면 현재 쪽(ours) 항목을 남기고 `same_path_conflicts` 에
  기록합니다.
- 결과는 `analysis_index.write_ledger` 와 같은 헤더·스키마(`analysis-index-v1`)
  형식으로 경로 정렬해 다시 씁니다. `--dry-run` 은 파일을 쓰지 않습니다.

---

## 4. 병합 체인 (c)

브랜치 목록을 직렬로 처리합니다. 워크트리는 각 브랜치의 작업 트리 매핑에서 찾고
Capsule 경로는 워크트리 `orca.capsule` 설정(`--worktree`)에서 읽습니다.

```bash
python3 scripts/orca_merge_chain.py --repo <주 저장소> kwanbum217/branch-a kwanbum217/branch-b --json
```

브랜치마다 다음을 순서대로 실행합니다.

1. `scripts/orca_level1_gate.py --base main --branch <br> --repo <wt> --capsule <cap>
   --tests <변경된 시험 파일> --strict --record-evidence --json`. 이때
   `--allow-rework-round-exceed` 를 병합 체인에 넘기면 같은 플래그를 Level 1 게이트에
   전달해 리뷰 회차 상한 초과 승인을 그대로 통과시킵니다(기본은 전달하지 않음).
   `--tests` 자동 선택은 `tests/` 아래에서 바뀐 파일 중 파일명이 `test_*.py` 또는
   `*_test.py` 인 것만 고릅니다(`conftest.py`, `__init__.py`, 도우미 모듈 제외).
   병합 체인에 `--tests` 를 하나라도 명시하면 자동 선택은 하지 않고 명시한 것만
   넘깁니다. 바뀐 시험 파일이 없어 자동 목록이 비면 `--tests` 없이 실행하며, Capsule
   `verification_commands` 를 `--verify` 로 넘기는 검증에 맡깁니다.
   Level 1 게이트가 실패하면 `stopped.detail` 에 실패 게이트의 요약과 실패 대상의
   `target`·`exit_code`·실패 노드 앞 5개를 담아 다시 게이트를 돌리지 않고 원인을 알
   수 있게 합니다.
2. 전량 시험은 브랜치가 이미 `main` 을 포함하면 기존처럼 워크트리에서
   `python3 <주 저장소>/scripts/premerge_full_suite_gate.py --record` 를 실행해 브랜치
   기록을 재사용합니다. `main` 이 앞서 있으면 빌더 워크트리를 건드리지 않고 임시 분리
   워크트리에서 `main` 을 `--no-commit` 병합한 뒤 그 결과 트리에서
   `--record --merge-result-tree` 를 실행하고 임시 워크트리를 정리합니다. 증거와 검증
   기록은 병합 결과 `git write-tree` 트리로 남습니다.
3. 주 저장소가 `main` 인지 확인한 뒤 `git merge --no-ff --no-commit <br>` 로 병합을
   진행합니다. 충돌이 나면 `git merge --abort` 로 되돌립니다. 판정 승격 브랜치
   (`main...<br>` 차집합에 `artifacts/judge_promotion/` 증거가 있는 브랜치)가 아닌
   일반 병합에서는 병합 커밋을 만들기 전에 `docs/context/CURRENT_STATE.md` 의
   `source_commit` 값을 병합 전 기준 `main` HEAD 의 짧은 해시 8자리
   (`git rev-parse --short=8 HEAD`, 병합 전 값)로 바꿔 스테이징해 같은 병합 커밋
   안에 포함합니다. 그 뒤 `git commit -m "merge: ..."` 로 병합 커밋을 만듭니다.
   판정 승격 브랜치 병합은 승격 증거 훅이 병합 커밋의 CURRENT_STATE 변경을
   거부하므로 CURRENT_STATE 를 건드리지 않습니다.
4. `python3 <주 저장소>/scripts/validate_agent_rules.py` (일반 브랜치는 `--quiet`,
   판정 승격 브랜치는 상세 출력으로 실행)
5. `git push origin main`. 단 4번이 실패하면 푸시하지 않습니다. 판정 승격 브랜치에서
   `CURRENT_STATE 필수 필드` 검사 한 건만 `source_commit` 이 HEAD 보다 뒤처짐으로
   실패하면 `stopped.step` 을 `rules` 가 아니라 `state_refresh_required` 로 남기고
   멈춥니다. 이때 이미 만든 병합 커밋은 main 에 남아 있으며, 코디네이터 브랜치에서
   `docs/context/CURRENT_STATE.md` 의 `source_commit` 을 병합 커밋 해시로 갱신해 함께
   push 하면 됩니다. 그 밖의 규칙 검증 실패는 기존처럼 `rules` 단계 실패입니다.
6. 원격 작업 브랜치를 정리합니다. 푸시(5번)가 성공한 뒤에만 `git fetch --prune
   <remote>` 로 `origin/<base>` 를 갱신하고, `git merge-base --is-ancestor
   origin/<br> origin/<base>` 가 참인 원격 브랜치만 `git push <remote> --delete
   <br>` 로 삭제합니다. 원격에 브랜치가 없으면 건너뛰고, `main`·`master`·기준
   브랜치와 다른 워크트리에 체크아웃된 활성 브랜치는 지우지 않습니다.
   `--keep-remote-branch` 로 원격 삭제를 끌 수 있습니다. 원격 삭제 실패는 병합을
   실패로 바꾸지 않고 결과 JSON `remote_branch_cleanup` 에 항목별
   `branch`·`status`(`deleted`·`skipped`·`failed`)·`reason`·`detail` 사유를 남깁니다.
7. 워크트리 `.orca/` 를 주 저장소 `.orca/evidence/wt_<워크트리 이름>/` 로 보관하고,
   `--archive-cache` 를 명시한 경우에만 워크트리 `.cache/` 도
   `.orca/evidence/wt_<워크트리 이름>/.cache/` 로 보관합니다. 그 뒤
   `git log --oneline <base>..<br>` 로 미병합 커밋을 확인해 있으면 항상 `cleanup`
   단계에서 멈춥니다. 이어 `git status --porcelain --untracked-files=all` 이 비어 있지
   않으면(추적 파일 변경 또는 무시되지 않은 untracked 파일) `cleanup` 단계에서
   멈춥니다. `git status --porcelain=v1 --ignored --untracked-files=all` 에서는
   보관된 `.orca/`, 준비 도구가 만드는 무시 대상(`__pycache__`, `.pytest_cache`,
   `.ruff_cache`, `.mypy_cache`, `.hypothesis`, `.venv`, `node_modules`, 디렉터리
   이름이 `.egg-info` 로 끝나는 패키지 설치 산출물(`*.egg-info/`), 그리고 첫 줄에
   `# 워커 워크트리 최소 .env (scripts/orca_worker_env.py 자동 생성)` 머리말이 있는
   `.env`)과 (`--archive-cache` 를 준 경우의) `.cache/` 만 허용합니다. 그 밖의 무시
   파일(예: 머리말 없는 `.env` 또는 임의의 로컬 파일)이 있으면 `cleanup` 단계에서
   멈추고 워크트리와 브랜치를 보존합니다. 통과할 때만
   `orca worktree rm --worktree path:<wt> --force --json` 으로 제거하고
   `git branch -d <br>` 로 로컬 브랜치를 삭제합니다. `orca worktree rm` 이 실패하면
   `git worktree remove --force` 로 우회하지 않고 `cleanup` 단계에서 멈춥니다.

- Level 1 게이트 실패, 전량 시험 실패, 병합 충돌, 규칙 검증 실패,
  `state_refresh_required`, 푸시 실패, 정리 실패(dirty 워크트리·`orca worktree rm`
  실패 포함) 중 하나라도 나오면 그 지점에서 멈추고 `stopped.step` 에 단계 이름을
  남깁니다. 푸시가 성공한 브랜치는 정리 단계에서 멈춰도 `merged` 에 남고, 정리
  실패 항목은 `cleanup_pending`(`branch`·`step`·`detail`)에 따로 기록됩니다.
  `ok` 는 false 이며 종료 코드 3 으로 정리 실패만 있었음을 구분합니다(정리 외
  실패는 1, 전체 성공은 0). 정리 단계에서 멈출 때도 main 병합과 푸시는 이미 끝난
  상태이며 워크트리와 브랜치는 그대로 남습니다.
- 시험 실행이 워크트리 루트에 `catboost_info/` 를 남기지 않도록 `tests/conftest.py`
  의 자동 픽스처가 `CatBoostRegressor` 생성자 기본값을 `allow_writing_files=False` 와
  임시 `train_dir` 로 격리합니다. 운영 코드(`src/ml`)의 모델 파라미터는 바꾸지
  않습니다.
- 병합 충돌 시 `git merge --abort` 로 main 작업 트리를 되돌립니다.
- JSON 결과에는 단계별 누적 소요 초 `timings`(`level1_gate`, `premerge`, `merge`,
  `push`, `cleanup`)와 게이트 6·전량 시험 기록 재사용 여부 `reused`
  (`level1_gate`, `premerge`)가 남습니다. `timings.premerge_tree` 와
  `reused.premerge_tree` 에는 전량 시험이 실행된 트리(`branch_tree` 또는
  `merge_tree`)가 남고, `full_suite` step 에는 `elapsed_seconds`·`reused` 와 함께
  `tree` 가 붙습니다. 각 성공 step 에는 그 브랜치에서의 `elapsed_seconds` 와 해당 시
  재사용 여부 `reused` 가 함께 붙습니다.
- 빌더 지시문(`scripts/orca_taskctl.py` 의 `build_capsule_notice`)은 최종 검증 직전에
  `git merge --no-edit main` 을 한 번 실행한 뒤 `scripts/orca_run_verification.py` 를
  돌리도록 안내합니다. 병합 결과 tree 가 브랜치 tree 와 같아지면 premerge 전량 시험이
  같은 tree 의 실행 기록을 재사용해 병합 한 건의 전량 시험 중복 실행을 줄입니다.
  브랜치가 `main` 보다 뒤처져 있으면 병합 체인이 임시 분리 워크트리에서 병합 결과
  tree 로 전량 시험을 먼저 검증하므로 병합 뒤 `main` CI 에서야 처음 검증되는 경로를
  막습니다.
- 병합·푸시 뒤에는 `scripts/check_container_code.py` 를 한 번 실행합니다. 실행 중인
  `app`·`worker` 컨테이너의 `/app/scripts` 와 이미지에 구워지는 코드·의존성 파일
  (`pyproject.toml`, `uv.lock` 포함, `.dockerignore` 제외, `src` 등 마운트 제외)을
  저장소 HEAD blob 해시와 비교합니다. 종료 코드는 0 일치, 1 불일치(다른 파일 목록과
  해결 명령 출력), 2 확인 불가(docker 꺼짐·컨테이너 없음·시간 초과)이며, `src` 가
  직접 import 하는 `scripts` 모듈(`importlib.import_module("scripts.X")` 포함) 차이는
  더 심각한 항목으로 따로 표시하고 요약·경고 목록 맨 앞에 둡니다. 그다음 `scripts/`,
  의존성 파일, `config/`·`migrations/` 순으로 적습니다. `*.md`, `.gitignore`, `.ignore`,
  `.env.example`, `docker-compose*.yml`, `ops/`, `.github/` 만 다르면 실행 영향 없는
  참고 건수만 적고 경고 없이 종료 코드 0 으로 끝냅니다.
  ```bash
  python3 scripts/check_container_code.py --repo <주 저장소> [--json]
  ```
  불일치 해결은 출력된 `docker compose build app worker` 뒤
  `docker compose up -d --no-deps app worker` 순서입니다. 병합 체인은 결과를 JSON
  `container_code_check` 와 `WARN` 사람 출력으로 남기고, 확인 실패·30초 초과는 확인
  불가로만 적으며 병합 성공 여부·종료 코드를 바꾸거나 자동 빌드·재시작하지 않습니다.
- `scripts/orca_auto_merge.py` 의 병합 완료 알림 본문에는 병합 체인이 남긴 컨테이너 코드
  확인 경고가 한 줄 덧붙습니다.
- `--base`(기본 `main`), `--remote`(기본 `origin`), `--tests`, `--verify`, `--capsule`,
  `--message`, `--archive-cache`, `--allow-rework-round-exceed`, `--keep-remote-branch`
  로 기본값을 덮어쓸 수 있습니다.
- 병합된 작업 브랜치의 원격·로컬 잔존 여부는 `scripts/branch_hygiene_audit.py` 로
  감사합니다. `scripts/orca_auto_merge.py` 한 회차가 끝난 뒤와 세션 종료 점검에서
  `python3 scripts/branch_hygiene_audit.py --repo <주 저장소> --json` 을 호출해
  `remaining.total` 이 0 인지 확인하고, 0 이 아니면 `--fix` 로 병합 확인분만 지운 뒤
  다시 감사해 0 을 확인합니다. 자세한 규칙은
  `docs/ops/git_branching_strategy.md` 5.1 절을 따릅니다.

---

## 5. Intent 공통 금지 조항 (d)

`scripts/orca_taskctl.py` 의 `expand_intent_to_capsule` 이 다음 항목을 Capsule
`ground_truth` 에 자동 삽입합니다. Intent 에서는 생략할 수 있습니다.

- 작업 트리 경계: 현재 작업 트리 밖 쓰기 금지, `.env` 생성·수정 금지, 주 저장소
  `.orca/` 와 `~/.claude` 쓰기 금지
- git 금지: `git stash`, `git add -A`, `git config` 쓰기, 푸시, `--no-verify`,
  `pkill`, `killall`, 실제 Orca Run·Task·워커·운영 DB 쓰기 금지
- pi 워커: 명령 앞에서 끝까지 대기, sleep 폴링·pytest 병렬·새 라이브러리 금지,
  커밋 메시지 형식, `orca_run_verification.py` 로 보고서 verification 작성
- DB 실행기 형태: `uv run python scripts/db_readonly_query.py <sql> --json` 만 허용
- `worker_done` 이 신원 문제로 거부되면 `--type handoff` 로 보고 경로를 보내고 멈춤

Intent 에 같은 조항이 이미 있으면 앵커 문자열(`작업 트리는 현재 디렉터리이며`,
`git stash, git add -A`, `너는 pi 워커다`, `uv run python
scripts/db_readonly_query.py`, `worker_done 이 신원 문제로 거부되면 --type handoff`)로
감지해 중복 삽입하지 않습니다.

---

## 6. worker_done 가드 검증 결과 게이트

`scripts/orca_worker_done_guard.py` 는 보고서 형식·`changed_files`·쓰기 범위와 함께
성공 계열 status(`succeeded`·`completed`·`done`·`success`) 보고의 `verification`
실행 결과를 검사합니다.

- `verification` 항목의 `exit_code` 가 0 이 아니거나 `executed` 가 `false` 이면
  stderr 에 실패 명령·`exit_code`·`result` 요약을 출력하고 종료 코드 2 로 전송을
  거부합니다. 이때 `orca orchestration send` 는 호출하지 않습니다.
- `verification` 이 리스트가 아닌 값(`dict`, 문자열, `null`)인 성공 보고도 같은
  검증 게이트에서 거부합니다. 형식 오류로 게이트를 우회하지 못합니다.
- 기록된 `tree`(`orca_run_verification.py` 가 남기는 `HEAD^{tree}`)가 현재 HEAD
  tree 와 다르면 같은 방식으로 거부하고 `orca_run_verification.py` 재실행을
  안내합니다. `tree` 가 없는 옛 형식 기록은 거부 대신 stderr 경고만 남깁니다.
- 실패·차단 status 보고는 검증 결과와 무관하게 그대로 전송을 허용합니다.
- 같은 Task 의 연속 거부 횟수를 `.orca/capsules/<task_id>/done_guard_attempts.json`
  에 기록하며, 3회째 거부부터는 status 를 failed 로 바꾸거나 `--type escalation`
  으로 보고하라는 안내로 바꿉니다. 가드를 통과하면 카운터를 삭제합니다.
- 지시문은 거부 시 stderr 의 실패를 고친 뒤 `orca_run_verification.py` 와 가드를
  다시 실행하라고 안내합니다.
- `--dispatch-capability` 토큰이 없고 `.orca/dispatch_capabilities/<task_id>.capability`
  기록도 해소하지 못하면, `orca orchestration worker-show --dispatch <dispatch_id> --json`
  으로 자기 Dispatch 가 `worker-start` 감독 워커인지 확인합니다. `result.state` 가
  감독 워커 상태(`starting`·`ready`·`start_unknown`·`stopping`·`stop_unknown`·`succeeded`·
  `failed`·`stopped`·`abandoned`)이고 `dispatchId`·`taskId`·`terminal` 이 현재 전송
  신원과 일치할 때만 capability 없이 전송합니다. 조회 실패·JSON 해석 불가·
  `unsupervised` 상태·식별 불일치는 모두 기존처럼 종료 코드 2 로 거부합니다(fail-closed).
- 실측(2026-12-21): `worker-start` 로 띄운 감독 워커(`ctx_6a10c4ad7eea`, `term_15e7e678-2994-4550-b816-54c0c6fd5abb`)에서
  `orca orchestration worker-show --dispatch ... --json` 이 `state=ready` 와 일치하는 `taskId`·`terminal` 을
  반환했고, `orca orchestration send --dispatch-capability` 없이 보낸 `--type status` 전송이 종료 코드 0 으로
  접수되었습니다(`recordedOnTask=task_446297b0356a`).


---

## 7. 자동 병합 (e)

`scripts/orca_auto_merge.py` 는 리뷰 완료 -> main 병합 대기의 코디네이터 처리
병목(중앙값 47.8분)을 줄이기 위해, 리뷰 판정이 pass 이고 게이트 통과가 확인된
브랜치를 코디네이터 없이 `scripts/orca_merge_chain.py` 로 병합합니다.

- Orca DB 는 `mode=ro` 로만 열어 이 Run(`--run-id`)의 완료된 reviewer Task 를
  찾습니다. 리뷰 Capsule 의 `review_target_task_id` 로 빌더 Task·Capsule 을 찾고
  재작업 계보면 최신 재작업 Task 를 사용합니다. 브랜치는 Capsule·제목·spec 문구를
  추측하지 않고 빌더의 worker_done 보고서(`ORCA_WORKER_DONE_V2`, 빌더 Capsule 의
  `report_path`) `branch` 필드만 써서 정합니다. 보고서가 없거나 `branch` 가 비면
  `branch_unresolved` 로 제외합니다. 같은 보고서의 `commit` 을 리뷰된 커밋으로 보고,
  `commit` 이 없으면 `commit_unresolved`, 브랜치 HEAD 가 그 커밋과 다르면(리뷰 뒤
  추가 커밋) `unreviewed_commits` 로 제외합니다.
- 리뷰 보고는 리뷰 Capsule 의 `report_path`(ORCA_REVIEW_DONE_V2)를 읽어
  `scripts/validate_review_report.py` 의 실효 판정이 pass 인 것만 후보로 씁니다.
  review_checklist 가 없거나 비어 있거나 파싱에 실패하면 선언 pass 라도 판정 불가로
  보고 후보에서 제외하며, 사유를 `reviews` 와 `skipped` 에 남깁니다. 계약 위반·
  결함 확인으로 실효 판정이 pass 가 아니면 병합하지 않습니다. 같은 원 빌더에 대해
  더 최신 리뷰가 fail 이면 이전 pass 후보를 건너뜁니다.
- 이미 main 에 병합된 브랜치, 브랜치가 없는 후보, `artifacts/judge_promotion/` 또는
  judge 규칙 파일(`src/app/services/method_reclass_rules.py`,
  `src/app/services/copilot/risk_scan.py`, `src/app/services/judge/`)을 바꾸는 판정
  승격 경로는 건너뜁니다.
- 사전 조건: 주 저장소가 `main` 이고 작업 트리가 깨끗해야 하며, Docker 가 기동 중이고
  다른 병합 체인·`orca_level1_gate.py`·전량 pytest 프로세스가 없어야 하며, main CI 가
  최근 3회 연속 실패하지 않아야 합니다. 하나라도 어긋나면 아무것도 하지 않고 사유를
  결과 파일에 남깁니다. Docker/`gh` 확인은 실패 시에도 사유를 남기고 차단합니다.
- 후보는 리뷰 완료 시각 순으로 하나씩 병합합니다. 병합 체인에는 원 빌더
  `builder_capsule` 을 `--capsule` 로 명시하고, `--verify "uv run mypy src"` 와
  `--archive-cache` 를 넘기며 병합 메시지는 `scripts/orca_merge_chain.py` 의
  `derive_merge_message` 로 `merge: <커밋 제목>` 을 파생합니다. 브랜치 끝이 병합
  커밋이면 `base..branch` 의 마지막 비병합 커밋 제목을 쓰고, 이미 `merge:` 로
  시작하면 겹쳐 붙이지 않으며, 제목이 없거나 git 조회가 실패하면
  `merge: <브랜치> 병합` 을 씁니다. 묶음 병합에는 브랜치별 파생 제목을
  `--batch-message BRANCH=MESSAGE` 로 넘겨 단건과 같은 제목을 쓰게 합니다.
  워크트리 `orca.capsule` 설정이 리뷰 Capsule 로 덮여 있어도 병합 체인이
  원 빌더 Capsule 을 쓰게 하기 위함입니다. 종료 코드 0·3 은 성공으로 기록하고
  다음 후보로 가며, 1 이면 그 자리에서 멈추고 남은 후보를 처리하지 않습니다.
- Level 1 게이트가 실패하면 게이트 JSON 전문을 주 저장소
  `.cache/merge_chain/<UTC>_<브랜치 slug>_level1.json` 에 남기고 결과 JSON 의
  `stopped.level1_gate_json` 과 `stopped.detail` 에 그 경로를 기록합니다.
  병합 성공 시에는 남기지 않습니다. 자식 프로세스는 `VIRTUAL_ENV`·`UV_*`·
  `GIT_*`·`PYTHONPATH` 를 제거하고 `LANG=LC_ALL=en_US.UTF-8`,
  `PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8` 로 정규화해 launchd 와 코디네이터
  셸이 같은 판정을 내리게 합니다.
- 단일 실행 잠금(fcntl 비차단 잠금, `.cache/orca_auto_merge.lock`)으로 중복 실행을
  거부하고, `--dry-run` 은 후보·판정만 출력하며, `--once` 는 한 실행에서 최대 한 건만
  병합합니다. `--notify <코디네이터 핸들>` 을 주면 병합 성공·병합 실패
  (`merge_chain_failed` 등) 때는 항상 `orca orchestration send --to <핸들> --type status`
  로 한 줄 알립니다. 선행 조건 미충족 noop·잠금 보유 같은 중단 상태는 직전 회차 상태와
  같으면 알리지 않고, 선행 조건 실패 코드 집합이 바뀌거나 정상 상태로 복귀한 경우처럼
  결과 상태가 달라졌을 때만 알립니다. 직전 상태는
  `.cache/orca_auto_merge/notify_state.json` 에 저장하며, 상태 파일이 없거나 손상됐으면
  fail-open 으로 한 번 알리고 상태 파일을 다시 기록합니다. 이전 알림 전송이 실패하면
  상태 파일을 진행하지 않아 다음 회차에 다시 알립니다.
- 결과는 `.cache/orca_auto_merge/<UTC>.json` 에 남깁니다. `reviews`(리뷰별 실효 판정),
  `candidates`(후보별 결정·사유·브랜치·병합 종료 코드), `merged`, `skipped`,
  `failures`, `preconditions`, `notifications` 를 포함합니다.
- 실행 중인 다른 병합 체인·게이트·전량 pytest 판정은 셸·편집기·grep 처럼 명령줄에
  문자열만 가진 프로세스를 제외하고, 실제로 python 이 그 스크립트를 실행 중인
  프로세스만 차단합니다. 자기 자신과 조상 프로세스도 제외합니다.

### launchd 운용

macOS 주 저장소에서 10분 간격으로 `--once` 실행을 등록하는 작업 정의는
`ops/launchd/com.refacbidbox.auto-merge.plist` 입니다. `--notify` 핸들은
코디네이터 터미널 핸들이라 세션마다 바뀌므로 새 코디네이터 세션에서 갱신하고
다시 bootstrap 합니다.

```bash
plutil -lint ops/launchd/com.refacbidbox.auto-merge.plist
cp ops/launchd/com.refacbidbox.auto-merge.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.refacbidbox.auto-merge.plist
launchctl print gui/$(id -u)/com.refacbidbox.auto-merge
launchctl bootout gui/$(id -u)/com.refacbidbox.auto-merge
```

실행 로그는 `.cache/orca_auto_merge/launchd.out.log` 와
`.cache/orca_auto_merge/launchd.err.log`, 결과 JSON 과 알림 직전 상태
(`notify_state.json`)는 `.cache/orca_auto_merge/` 에 남습니다.
plist 환경에는 `PATH`, `HOME`, `LANG` 외에 `LC_ALL=en_US.UTF-8`,
`PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8` 도 넣어 둡니다.

`ProcessType` 은 `Standard` 로 둡니다. `Background` 는 macOS 가 CPU 와 디스크 사용을
낮춥니다. 2026-12-22 자동 병합의 전량 시험은 `Background` 에서 875초(15,323건),
`Standard` 에서 226초(15,339건)였습니다. 등급마다 한 번씩 잰 값이고 앞 실행 때 호스트
부하가 더 높았으므로 배율은 참고값입니다.

사용 예:
```bash
uv run python scripts/orca_auto_merge.py --repo <주 저장소> --run-id <run_id> --dry-run
uv run python scripts/orca_auto_merge.py --repo <주 저장소> --run-id <run_id> \
    --notify <코디네이터 터미널 핸들> --once
```

시험은 `tests/test_orca_auto_merge_20261221.py` 가 임시 git 저장소·합성 Orca SQLite
DB·합성 리뷰 보고로 수행하고, 실행 중 병합 판정 회귀는
`tests/test_orca_auto_merge_busy_20261221.py` 가 합성 ps 출력으로 확인합니다.
launchd 환경 회귀와 Capsule 고정은 `tests/test_auto_merge_launchd_env_20261221.py`,
게이트 실패 JSON 보관은 `tests/test_orca_merge_chain.py` 가 확인합니다.

---

## 8. 워커 실행 (f)

코디네이터가 임시 셸 스크립트로 반복하던 워크트리 생성·준비·`worker-start`
기동을 `scripts/orca_launch_worker.py` 로 묶었습니다. 주 저장소는 스크립트 위치와
`git rev-parse --git-common-dir` 로 찾고, 워크트리 루트는 `--workspace-root`,
`ORCA_WORKSPACE_ROOT`, Orca 의 같은 저장소 워크트리 목록 순으로 결정하므로 사용자
홈이나 저장소 ID 를 하드코딩하지 않습니다.

```bash
python3 scripts/orca_launch_worker.py <워크트리 이름> task_<id> <intent_slug> \
  --model <모델 ID> \
  --agent pi --effort high \
  --run <run_id> \
  --repo-id <저장소 id>
```

- 위치 인자는 워크트리 이름, 복사하고 기동할 `task_id`, Capsule Intent 슬러그입니다.
  `.orca/capsules/<task_id>` 와 `.orca/capsules/task_<intent_slug>` 를 대상 워크트리로
  복사합니다.
- `--model` 은 필수이며 기본값이 없습니다. `--agent` 기본값은 `pi`, `--effort` 기본값은
  `high`, `--run` 기본값은 `ORCA_RUN_ID` 환경변수입니다.
- Docker 가 기동되지 않으면 다른 작업을 하지 않고 종료 코드 7 로 거부합니다.
- 대상 워크트리가 없으면 `orca worktree create --name <이름> --repo id:<repo-id> 또는
  path:<주 저장소> --base-branch main --branch kwanbum217/<이름> --setup skip --json`
  으로 만듭니다. 이어서 `scripts/orca_worktree_prep.py` 의 안전 판정으로 그 워크트리의
  빈 셸만 닫고, Capsule 을 복사한 뒤
  `python3 scripts/orca_prepare_worktree.py <워크트리> --repo <주 저장소> --capsule
  .orca/capsules/task_<intent>/capsule.yaml` 을 실행하고,
  `orca orchestration worker-start --task <task_id> --agent <agent> --model <model>
  --effort <effort> --worktree path:<워크트리> --run <run_id> --json` 을 호출합니다.
  `orca_prepare_worktree.py` 에 전달하는 옵션은 대상 스크립트의 argparse 가 받는 옵션만
  사용합니다.
- 결과는 `ok`, `dispatchId`, `state`, `terminal` 을 포함합니다. `--json` 은 이를 기계 판독
  가능한 JSON 한 건으로 출력하고, `--dry-run` 은 외부 명령을 실행하지 않고 생성·준비·
  기동 명령만 출력합니다.
- 시험은 `tests/test_orca_launch_worker_20261221.py` 가 외부 호출을 monkeypatch 로
  대체해 Docker 거부(종료 코드 7), `--dry-run`, `--json`, Capsule 복사, 빈 셸 안전 판정
  재사용, 실패 시 중단을 확인합니다. 또한 `--help` 와 실제 parser 로
  `orca_prepare_worktree.py` 명령 인자가 지원 옵션만 쓰는지 대조합니다.
