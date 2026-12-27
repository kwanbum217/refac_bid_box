---
name: orca-section-coordination
description: refac_bid_box에서 둘 이상의 에이전트·섹션을 의존성, 공유 자원, 완료 검증과 함께 Orca로 조율할 때 사용합니다. 작업 분할, 병합 대기, 장시간 학습·색인, 인수인계가 포함되면 반드시 호출합니다.
---

# Orca 섹션 협업

Orca Run·Task·Dispatch·`worker_done` 조율. 의존 Task 검증 완료 전 시작 금지. 사고·근거·상세=[`docs/ops/orca_section_coordination_cases.md`](../../../docs/ops/orca_section_coordination_cases.md) 같은 절.

## 0. 공식 스킬 정본

- 조율 전 **`orca skills get orchestration`** 읽기(도구 정본). 이 문서=저장소 규칙.
- `worker-start`=감독 정본. `worktree create`·`terminal create`·`dispatch --inject`=`worker-start` 불가 argv·토폴로지만 쓰고 비감독 선택을 인수인계에 기록.
- 출력 `worker-read --dispatch <id>`, 실패 대체 `worker-start --retry-of <id>`, 타 서버 `--on <saved-environment>`.

## 1. 적용 조건

같은 파일·브랜치·트리, 산출물·병합·검증 의존, 공유 자원(병합·Docker·DB·색인·학습), 사용자 진행·인수인계 관리 중 하나=사용. 단일 짧은 읽기 전용, 파일·자원·순서 비겹침 격리 작업(자기 브랜치 새 파일+검증)=제외. 애매하면 겹침 한 문장 기록.

## 2. 시작 계약

1. `orca status --json` 런타임 확인+`orca skills get orchestration` 읽기.
2. 새 묶음 `orca orchestration run-create`, 이어받으면 Run·Task·Dispatch 로 소유자 확인.
3. 전 섹션 Task 등록+선행 `--deps`. 사양=**`ORCA_TASK_CAPSULE_V2`**, 필드 `objective`·`why_now`·`ground_truth`·`allowed_read_files`/`allowed_write_files`·`search_scope`·`forbidden`·`shared_resources`·`verification_commands`·`escalate_when`.
4. 충돌 자원(병합·데이터 변경·Docker Compose 제어·DB·ML 학습 장치·Meilisearch 색인)=단일 Task 소유, 나머지 의존성 대기.
5. 독립 Task 만 병렬 Dispatch. 같은 브랜치·트리 동시 쓰기 금지. 미커밋 산출물 의존=같은 트리 순차.
6. **동시 쓰기 워커 3대 상한**(트리 무관, 읽기 전용 제외). `scripts/orca_taskctl.py dispatch` 강제, 점유=`task-list` `dispatched`(`worker-list` 금지). `AGENTS.md` 4장 5.1.

### 2.1 표준 검증

아래 둘 필수(문서 전용=둘째만, 운영 코드·`src/ml/`=둘 다).

```bash
uv run pytest tests/ -q
python3 scripts/validate_agent_rules.py --quiet
```

게이트 3=변경 파일 요구 검증 능력 미커버 시 `--strict` 실패. `orca_taskctl.py expand` 명령 부착, 수동 Capsule 표 필수.

- `frontend/**`: `frontend_test`/`frontend_build`=`npm --prefix frontend run {test,build}`
- `Dockerfile*`·`.dockerignore`: `docker_build:<컨텍스트>`=`docker build ... <컨텍스트>`(컨텍스트별), `docker-compose*.yml`: `compose_config`=`docker compose config -q`
- `.github/workflows/*.yml`: `workflow_lint`=`uv run actionlint`; `src/**/*.py`·`scripts/**/*.py`: `backend_pytest`+`backend_mypy`=`uv run pytest ...`·`uv run mypy src`
- 그 밖 코드: `backend_pytest`; 문서·`.sh`: 능력 없음.
- Docker=공유 자원. docker 검증 Task=`shared_resources` `docker` `exclusive` 선언(검증 명령에 docker 있으면 점유).
- 실행 허용=`uv run pytest ...`·`uv run mypy ...`·`npm ci`·`npm run <script>`·`docker build`·`docker compose config`·`uv run actionlint`, 그 밖=게이트 3 실패.

#### 실행기 (`orca_run_verification.py`)

`verification` 수기 작성 금지. Capsule `verification_commands` 를 실행(게이트 6 이 재실행 건수 대조).

```bash
python3 scripts/orca_run_verification.py --capsule .orca/capsules/<task_id>/capsule.yaml --report .orca/capsules/<task_id>/worker_done.json
```

- 순서 실행, `command`·`result`·`exit_code`·`passed`·`failed`·`skipped` 기록(실패 있어도 계속).
- 판정=`parse_verification_command`(게이트 3 동일). 허용 목록 밖=셸 미전달, `exit_code 126`·`executed: false`·사유 기록.
- 종료 코드=전부 0:0, 실패:1. 실행 후 값 수정 금지. 환경 문제 수정 시 `blocking_issues`·`remaining_risks`+`escalation`.

#### 게이트 11 (실패→통과 증명)

새 시험=**기준(base) 단언 실패**+브랜치 통과 필수(차단 모드, `proven` 만 통과). Intent `tdd: required` 또는 `tdd: exempt(<사유>)`, 키 없으면 `unspecified`=`required`.

- `proven`(기준 단언 실패+브랜치 통과)=`pass`; `not_proven`·`collection_only`(기준 통과·수집·import 오류만)=`fail`; `branch_failed`·`error`·`no_tests`(브랜치 실패·도구 오류·`src/` 변경+대상 시험 0)=`fail`
- `exempt`(`docs`·`chore`·`refactor`·`test` 커밋만, `src/` 무변경)=`skipped`; `exempt_declared`(Capsule `tdd: exempt(<사유>)`)=`skipped`
- `fail`=strict 증거 없어 병합 훅 차단. `exempt_declared`=사유 기록+리뷰어 타당성 검토. 새 심볼은 시험 함수 **안에서** import(맨 위 import=`collection_only`).

#### 게이트 12 (리뷰 회차 상한)

원 Task 리뷰·재작업 **3회차까지**, 4회차부터 기본 거부.

- `orca_taskctl.py rework`=초과 재작업 발급 거부+접근 재검토 안내(종료 코드 5), 반려 기록 전 판정(거부 요청=상태 없음). `orca_taskctl.py create`(리뷰 Intent)=원 빌더 4회차 리뷰 Task 생성 거부(종료 코드 5, `review_round_limit_exceeded`), Capsule 생성 전 판정.
- 게이트 12: `role: reviewer`=`review_target_task_id` 계보, 대상 없으면 `fail`(required). 빌더=`task_id` 계보, 초과=`fail`(required). Capsule 없으면 `skipped`(not required).
- 회차=`_rework` 접미사 아니라 **원 빌더 계보**(리뷰 Capsule `review_target_task_id`, `deps` 있으면 `create` 자동 채움; `rejection.json` 수=하한).
- 대상 없는 reviewer Intent=`create` `review_target_missing`(종료 코드 5) 거부, 대상 없는 reviewer Capsule=게이트 12 `fail`.
- 연장=`--allow-rework-round-exceed` 를 **재작업·리뷰 발급+게이트 양쪽**에, 사유를 완료 보고에 기록.

#### 게이트 0 (위험 등급·Run 바인딩)

`orca_taskctl.py create` 전 사전 게이트. 정책 `.agents/policies/risk_tiers.yaml`, 구현 `scripts/orca_risk_tier.py`, 진입점 `validate_intent_risk_tier(intent)`.

- 1 `scope`→`scope_tier_floor` 최소 등급(`explore`/`routine`/`core`), 2 `risk`→`risk_to_tier`(`low`→`explore`, `medium`→`routine`, `high`→`core`), 3 Intent 등급<바닥=거부(종료 코드 6).
- 4 `run_id` 명시 시 `run-current` 생략, 미지정 시 `orca orchestration run-current --json`(실패=경고 후 진행). 5 리뷰어=`explore`, 문서 전용 면제(`tdd: exempt(문서)`+`docs/**`)=`explore` 허용.
- 6 `core`=`--allow-core` 필수(없으면 종료 코드 6), 모델 하한 미달·미기재=경고. 종료 코드 0 통과·6 위반, `--skip-risk-tier` 운영 비권장.

### 2.2 워커 창=현재 워크트리

- 새 워크트리=사용자 요청·체크아웃 충돌 뒤에만(`worktree current` 기본). 격리 트리=`orca worktree create` 또는 `worker-start --worktree new-child`. **`git worktree add` 금지**(`orca worktree list` 미노출). 수동 트리=**Task 공유 자원에 경로 기록**, 종료 후 `git worktree remove`+`worker_done` 기록.

### 2.3 격리 트리 검증 예외

gitignore 산출물 부재로 아래 둘 실패=정상. 주 저장소 단독 재실행 통과 확인 후 `worker_done` 기록.

    tests/test_data_preservation.py::test_model_bin_files_exist
    tests/test_data_preservation.py::test_chroma_db_exists

`docs/` 에서 `.orca/` 아래 마크다운 링크 금지, 인라인 코드 참조.

### 2.3.1 원문 조사 워크트리

    python3 scripts/orca_prepare_worktree.py <워크트리> --repo <주 저장소> --capsule <Capsule> --with-sources

`--with-sources` 없으면 `data/sources/qualification/files/` 부재.

### 2.4 서빙 모델 로드=주 저장소

`data/model_files/*/model.bin` 로드 스크립트=격리 트리 실패. 운영 경로 평가·승격·서빙 실측=주 저장소+**서빙 루트 공유 자원 점유** Task.

### 2.5 워커 DB 조회=전용 실행기만

**`docker exec ... mysql`·`sh -c` 래핑 손 조립 지시 금지**(자동 승인 밖).

```bash
uv run python scripts/db_readonly_query.py --sql "SELECT COUNT(*) FROM bid_results"
```

- `SELECT`·`SHOW`·`EXPLAIN`·`DESC`·`WITH` 시작 **단일 문장만**, 세미콜론 다중·`INTO OUTFILE` 우회 거부, `READ ONLY` 트랜잭션 쓰기 차단. 기본 200행, `--limit`·`--format json`. `docker exec`·`docker compose exec`·`mysql` 직접·`sh -c` 래핑 금지.
- 이 실행기를 `orca_auto_approve.py` `UV_RUN_ALLOWED_SCRIPTS` 에 등록. **다른 스크립트 등록 시 쓰기 차단 확인 필수.** Capsule `ground_truth` 에 허용·**금지 형태·이유**, `review_checklist` 에 `raw_db_command`(`defect_when: yes`) 명시.
- **운영 스키마 시험 행 금지.** 실험=전용 스키마 생성 후 DROP(`tests/test_mysql_concurrency.py`). Capsule `forbidden` 에도 "운영 DB 쓰기 금지, 필요하면 전용 스키마" 명시.

### 2.6 규칙 변경 병합=판정 비교

`judge_snapshot_diff.py` 로 기준·변경 스냅숏 차이를 대상 목록과 대조(종료 코드 0), 주 저장소 브랜치 전환 금지.

    uv run python scripts/judge_snapshot_diff.py dump --output <기준.tsv>
    uv run python scripts/judge_snapshot_diff.py dump --output <변경.tsv>
    uv run python scripts/judge_snapshot_diff.py diff <기준.tsv> <변경.tsv> --expect <대상 목록>

### 2.7 원문 판정=원문 줄 인용

"준용 근거 확인" 요약 금지, **문서 경로+줄 번호** 인용. 조달청 기준·지방계약 법령·행안부 기준·예규 별표 선택=다른 근거 구분.

### 2.8 시간 측정=무부하 후

시간·지연·처리량·RSS 측정=`scripts/measurement_quiet_guard.py` `require_quiet_host` 경유. pytest·mypy·프런트·게이트·판정 비교·타 측정 실행 중=거부(종료 코드 3), 결과 JSON `host_quiet_check` 키 기록.

- 워커 Intent 측정 명령 `--wait-quiet 2400`; `--allow-concurrent-load`=사유를 완료 보고에 적을 때만(우회 결과=정본 근거 아님).
- 새 `benchmark_*`/`measure_*` 검사기 누락=`tests/test_measurement_quiet_guard_20261129.py` 실패.

### 2.9 검사기 import=저장소 루트 삽입 뒤

저장소 루트 `sys.path` 삽입이 `scripts.*` 첫 import **앞**. `__file__` 없는 표준입력 실행에만 import 실패 분기. 강제 시험=`test_guarded_scripts_import_guard_under_script_execution`.

### 2.10 정본 스킬 영수증=세션별

`orca_taskctl.py` 생성·Dispatch 계열=`.orca/skill_receipts/<코디네이터 핸들>.json` 로 **세션별** 확인.

- 다른 세션 파일 통과 금지(`receipt_missing`). 단일 `.orca/skill_receipt.json`=마이그레이션용만, 핸들 불일치 `coordinator_handle_mismatch`.
- 발급·검증=`sha256`·`appVersion` 대조.

```bash
python3 scripts/orca_skill_receipt.py issue
python3 scripts/orca_skill_receipt.py verify --json
```

## 3. 감독 절차

1. **`orca orchestration worker-start --worktree current`** Dispatch. `--worktree new-child`=사용자 요청·체크아웃 충돌을 말한 뒤에만. `--model`·`--effort` 사용자 요청 반영(`--effort`=`--model` 동반 필수, 둘 다 `--terminal` 불가). receipt 확인(`ready`·setup `running`=정상, 실패·미상=`stage`·`effects`·`residualResources`, **추측 재시도 금지**). 실패 대체=`worker-start --task <task> --retry-of <dispatch>`(+`--worktree`·`--agent`/`--terminal`). 출력 `worker-read --dispatch <id> --limit 50`, 터미널 핸들 추적 금지.
2. Dispatch 직후 `orca terminal read --terminal <handle>` 로 **지시 수신 확인**(프롬프트 비어 있지 않고 응답 중). `task-list`·`dispatch-show`·`dispatch --inject` `ok: true`=근거 아님.
3. 기동 2분 내 2번 확인. 커밋 0·미커밋 0 5분 이상=정체 판정 후 터미널 재확인. 진행 보고 전 확인 필수.
4. 장시간 작업=`check --wait --types worker_done,escalation,question`.
5. 워커=**`ORCA_WORKER_DONE_V2`** 로 `worker_done` 정확히 한 번, 본문 3문장 요약(수행·발견·잔여 리스크)+아티팩트 경로.
6. `worker_done` 후 기계 검증+독립 리뷰어(`ORCA_REVIEW_DONE_V2`)+핵심 diff 검토 후 다음 의존 Task 시작. 반려 후 재작업을 완료 Task 에 태우기 금지. `ready` 재 Dispatch 또는 재작업 Task 새 `report_path`.
7. 실패·차단=완료 아님. `escalate_when` 해당 시 범위 확대 금지, `escalation`/`question` 보고, 코디네이터 범위 승인·Capsule 갱신.

### 3.1 모델 풀 정책 (정본)

- **위임**: 100줄 이상 분석·감사·측정 보고서, 낯선 코드 탐색. **위임 안 함**: 긴 측정 실행, 50줄 이하 판정 문서. **위임 금지**: 산출물 검증, 병합 판정, 게이트·승격 기준 제정, 되돌리기 어려운 조작.
- Codex(`gpt-5.6-sol`, `high`)=코디네이터 전용(워커 금지). Claude 구독=예비 코디네이터, 워커 금지. Antigravity Google(Gemini Flash)=주력 워커, Antigravity Claude 계열=별도 풀.
- OpenCode 무료(`opencode/nemotron-3.5-lightning-free`)=병렬 조사, 임계 경로 금지. Cerebras(`cerebras/gpt-oss-120b`, 65K)=전체 탐색 불가.
- 무료 풀=자동 선택 아님. `orca_model_router.py`=`builder`·`investigator`+`low` 에서만 `--allow-free`, 쓰기 범위 있으면 병합 전 검증 경고, `reviewer` 안 열고 산출물 재검증.
- Task Capsule v2 자족 작성, `README.md`·`AGENTS.md`·`SKILLS.md` 재독 금지, 확정 사실 "재조사 불필요" 명시, 보고 항목 지정.

### 3.2 코디네이터 토큰=왕복 횟수가 결정

- 검증·게이트·diff=**한 호출로 묶기**. 재독 금지, 형식은 **저장소 검증기 소스** 확인.
- **터미널 폴링 금지.** 커밋 대기=`until [ -n "$(git -C <worktree> log --oneline main..HEAD)" ]; do sleep 15; done`.
- 터미널 읽기=**도달 확인(3장 2)·정체 판정·권한·질문 모달** 때만.

### 3.2.1 감시는 도구로 (`orca_worker_watch.py`)

**Dispatch 한 워커 감시=상시 의무.** `orca_taskctl.py dispatch`=기동 성공 시 `scripts/orca_worker_watch.py --watch --respawn` 배경 자동 기동. 자동 승인 감시기 부착 실패=`dispatch` fail-closed 거부(종료 코드 2), `--skip-auto-approve-check` 시에만 경고와 허용.

- 명령 `python3 scripts/orca_worker_watch.py`(요약)·`--json`·`--watch`(상시 루프, 자동 부착).
- **종료 코드 1=사람 개입 차단, 조치 전 다음 Task Dispatch 금지.** 실행: Dispatch 직후, 보고 전, `worker_done` ack 직후 회수(`python3 scripts/orca_settled_session_audit.py`), 대기 중 폴링 대체.
- **커밋 0·미커밋 0 지속=터미널 직접 읽기**.

### 3.3 Dispatch 전 점검표

**통과 전 Dispatch 금지.**

- Capsule 워크트리 안 복사(gitignore), `task-create --spec` Capsule 경로 실재, 지시문에 트리 경계 명시("현재 작업 디렉터리 벗어나면 계약 위반").
- **워커에게 주는 경로=전부 워크트리 상대 경로**. `orca_taskctl.py` 강제, `allowed_read_files`·`report_path`=작성자 책임.
- `review_checklist` 필수: 키 `id`·`question`·`defect_when`(`yes`/`no` 극성).
- `.env` 워크트리 배치(10장), `escalate_when` 에 사실 불일치 조항, 검증 명령이 acceptance 실제 검사.
- 직전 completed 워커 터미널 회수(`orca_settled_session_audit.py` 가 Dispatch 거부), 코드 수정 없는 재검증 Task 런처 `--no-commit-notice`.
- **`industry_scope`**=4개 업종 우선, `other(...)`=사용자 승인 근거 필수. `.orca/intents/` builder·investigator 키 없으면 `create` 거부.
- builder=`counterexamples`(high 는 `design_decisions` 도) 필수, 무해당=`none(<이유>)`.
- 빌더 브랜치에 코디네이터 커밋(main 병합·문서 수정) 금지(게이트 6).
- `dispatch` `terminal_not_settled`(코드 3)=**오탐**, `orca terminal read` 1회 후 진행.

### 3.4 `check --ack`=메시지 ID 아니라 배치 ID

**`--ack` 에 최상위 `deliveryId`(`delivery_...`)** 전달(`msg_...` ID 는 `stale_delivery`).

```bash
while :; do
  did=$(orca orchestration check --json | python3 -c "import json,sys; print(json.load(sys.stdin).get('result',{}).get('deliveryId') or '')")
  [ -z "$did" ] && break
  orca orchestration check --ack "$did" >/dev/null
done
```

- **배달 소진=감독 절차.** 비어질 때까지 반복해 `question` 누락 방지.
- **`check --wait` 를 `timeout N` 으로 감싸기 금지**. 상한=`--timeout-ms`. `--wait` keepalive JSON 은 stderr 로 나오므로 `2>&1` 금지, stdout 만 파싱. JSON 없으면 종료 코드·원문 출력.

## 4. 보고·완료 계약

### 4.1 아티팩트 보고서와 `worker_done` 분리 (필수)

아티팩트 보고서=`worker_done` 통보를 **보강(augment)**, **대체(replace) 불가.**

1. 완료 시 반드시 `orca orchestration send --type worker_done ...` 실행(Task 완료 조건).
2. `--body`=3문장 이내 요약(수행·발견·잔여 리스크). 대량 로그·diff 복사 금지, `--report-path`·아티팩트 경로.
3. 코드 변경 작업 `commit_count: 0`=`succeeded` 대신 `escalation`.
4. 코디네이터=`python3 scripts/summarize_worker_done.py --report <보고> --capsule <Capsule>` 다이제스트 수신(종료 코드 0·1·2=준수·위반·파싱 실패).

### 4.2 3단계 검증

1. **Level 1**: `python3 scripts/orca_level1_gate.py --base main --branch <작업브랜치> --repo <워크트리> --tests '<대상 테스트>' --capsule <Capsule>` 로 11대 게이트. 종료 코드 0 통과·1 실패·2 도구 오류.
   - **게이트 10**=명령 옵션 실재성(`docker`·`npm`·`gh`·`uv`, `scripts/*.py` argparse AST). 문서 반례 제외=같은 줄·앞 줄 `command-reality-ignore`.
2. **Level 2**: 독립 리뷰어 **`ORCA_REVIEW_DONE_V2`** 로 acceptance criteria·회귀 위험·G1(데이터 무손실)·Train/Serve 단일화·동시성·스코프 초과 교차 검증.
3. **Level 3**: 핵심 알고리즘·DB 변경점·모델 승격 게이트 등 비가역 위험만 코디네이터 diff 검토 후 병합 결정.

**코디네이터 직접 브랜치**도 최소 Capsule 로 게이트 2·3 강제+`--strict --record-evidence` 병합 증거 기록(없으면 `prepare-commit-msg` 훅이 `MERGE_HEAD` 대조 차단).

```bash
python3 scripts/orca_taskctl.py coordinator-capsule --slug <식별자> --objective "<목표>" --scope <경로> --scope <경로>
python3 scripts/orca_level1_gate.py --base main --branch <브랜치> --repo . --capsule .orca/capsules/coord_<식별자>/capsule.yaml --strict --record-evidence
```

**리뷰어 축소**: `low`+게이트 11 `proven` 또는 문서만 변경+운영 자원 무변경=생략, `medium`=유지+`--effort low`, `high`·운영 자원 변경·측정·백테스트·운영 런북=유지.

### 4.3 검증=완료 순서대로 병렬

**워커 완료 즉시 검증 시작, 다른 워커 대기 금지.** 검증=읽기 전용·워크트리 분리라 병렬 안전(동시 쓰기 상한=워커에만).

- Level 1 게이트=**병렬**, Level 2 리뷰어=**병렬**, Level 3 diff=병렬, **`main` 병합=직렬**(공유 자원).

```bash
orca orchestration check --wait --types worker_done,escalation,question --json
python3 scripts/orca_level1_gate.py --base main --branch <브랜치> --repo <워크트리> --capsule <Capsule> --json > <스크래치>/gate_<태그>.json 2>&1 &
```

**게이트 출력 직접 읽기 금지(3.2 절)**, 파일에서 `exit_code`·`status` 만 추출. ack+회수 직후 리뷰어 Dispatch. 공유 자원(Docker·DB·Meilisearch 색인·서빙 트리) 점유 검증만 직렬.

### 4.3.1 검증 기록 재사용

같은 커밋 트리 통과 검증 재실행 금지. `scripts/orca_run_verification.py`·게이트 3·premerge 전량 시험 게이트=`git rev-parse HEAD^{tree}`, `worktree_clean`, `executed_at`, `command` 기록+git-common-dir 아래 `.cache/verification_records/<tree>.json` 기록.

- 재사용 조건: HEAD tree 일치, 명령=Capsule 검증 명령 정확 일치, `worktree_clean: true`, 24시간 이내, `exit_code` 0. 재사용=`reused <실행 시각>`, 강제=`--no-reuse`. 기록=실행기만 쓰고 게이트가 명령 대조.
- premerge 전량 시험 게이트=병합 결과 트리(`git write-tree`) 같을 때만 재사용.
- 빌더 반복=`python3 scripts/impacted_tests.py --base main`(비면 전량), 게이트·병합 증거=항상 전량 시험. `pytest-xdist` `-n auto`, 공유 자원 병렬 파손 시험=격리, 단언 약화 금지.

### 4.3.2 (4.3.3 이 대체)

### 4.3.3 기록 위협 모델·입력 지문·xdist 강제

- **기록 형식**: `VERIFICATION_RECORDS_V3`, 필드 `command`·`tree`·`exit_code`·`worktree_clean`·`executed_at`·`summary`·`summary_hash`·`inputs_fingerprint`·`signature`. 필수 필드 누락·`summary_hash` 불일치·서명 손상=재사용 금지. 워크트리 안 기록 파일 거부, 게이트=명령·tree·`MERGE_HEAD`·`summary_hash`·`inputs_fingerprint`·서명 대조.
- **검증 입력 지문**: 2MiB 이하 gitignored 입력=전체 SHA-256. 2MiB 초과 입력 있으면 크기·mtime 지문 금지+재사용 거부(사유 출력)·새 실행. 지문 계산 실패=fail-closed 거부.
- **xdist 파일 단위 강제**: `pyproject.toml` `addopts` `--dist loadfile` 고정, `tests/conftest.py` `pytest_configure` 는 xdist 병렬 시 `loadgroup`/`loadscope` 도 `loadfile` 고정.

## 5. 상태 표현과 인수인계

상태: 등록됨·진행 중(유효 Dispatch)·검증 완료(`worker_done`+검증)·병합 완료(`main` `--no-ff`+원격 반영)·차단됨(사용자 결정·외부 상태).

"작업 중"·"병합됨"·"다른 섹션 시작 가능"=위 Orca 상태+검증 근거 있을 때만. 세션 종료 시 Run 미완료 Task·소유자·의존성·다음 명령·사용자 결정 사항을 하나의 인수인계로 남김.

## 6. Git 및 안전 규칙

- **`git merge` 직전마다 `git branch --show-current` 로 주 저장소 `main` 확인.**
- **브랜치 삭제 전 `git log --oneline main..<branch>` 출력 읽기.** `-D`=병합 확인 후에만.
- Git 병합 Task=작업 브랜치 테스트+`python3 scripts/validate_agent_rules.py --quiet` 통과 후에만.
- 워커 완료 보고=병합 권한 아님. 병합 Task 별도 등록 또는 사용자 명시 승인 시에만 병합.
- 다른 섹션 미커밋 변경 덮어쓰기·활성 Dispatch 소유 파일 수정 금지.
- Orca 런타임·실험 기능 미준비 시 조율 시작 금지+원인 보고. 일반 하위 에이전트 실행을 Orca 조율이라 표현 금지.
- 준비 판정=`orca status --json` `result.runtime.state`=`ready`+`reachable` 참.

## 7. 진행 중 런타임 단절

1. **작업 자체 계속**(실행 중 학습·색인·측정 중단 금지).
2. **상태 선언 중지**: 복구 전 `worker_done`·완료·병합 가능 선언 금지, 5장 상태 어휘 금지.
3. **되돌리기 어려운 작업 새로 시작 금지**(병합·승격·데이터 변경·공유 자원 점유).
4. 복구 후 진행을 Task 에 반영하고 정상 절차.
5. 복구 없이 종료 시 실행 작업·검증 결과·미반영 상태를 문서로 남기고 Orca 기록이 비어 있음을 사용자에게 명시.

## 8. 완료 섹션 자원 반납

**회수=`worker_done` ack 의 일부.**

- **성공·실패 보고 모두** `worker-release` 대상. 사용자 명시 유지 요청만 `worker-retain --dispatch <id>` 기록. **조용한 생략 금지.**
- **타임아웃·TUI 유휴·heartbeat·status·question·escalation·반려·stale `worker_done`=회수 사유 아님.** 릴리스=완료 후 정리.
- 같은 에이전트 바로 다음 Task=`worker-show --dispatch <id>` `worker.agent_terminal_handle` 을 읽어 `worker-start --task <next> --terminal <handle>` 로 **소유권 이전.**
- `release_pending`·`release_unknown`=`terminal close` 대체 금지, receipt 복구 절차.
- `orca_settled_session_audit.py` 통과≠회수 완료. `git worktree list`·`orca terminal list` 실물 확인.
- Task `completed`+워커 창 잔존=조율 미완. `origin/main` 반영 대기로 창 유지 금지. `orca_taskctl.py dispatch` 잔류 시 종료 코드 1 거부.

### 8.1 반납 순서

1. Dispatch `completed` 확인=`orca orchestration dispatch-show --task <id> --json`(ack 직후)
2. 워커 터미널 해제=`orca orchestration worker-release --dispatch <id>`(병합 전)
3. `retained` 창만 닫기=`orca terminal close --terminal <handle>`(`--tab` 금지, 병합 전)
4. 로컬 `main` 병합 트리 제거=`git worktree remove <path>`(로컬 병합 후)
5. 병합 브랜치 삭제=`git log --oneline main..<branch>` 읽은 뒤 `git branch -d`(로컬 병합 후)

`git branch -d` 거부=미병합, **`-D` 강제 금지.** `origin/main` 미반영=회수 지연 사유 아님. `orca worktree rm`=로컬 브랜치도 삭제 → `rm` 전 5행 `git log` 확인, `rm` 뒤 `branch -d` `not found`=정상.

### 8.2 정리 금지 대상

활성 Dispatch 소유 트리·미병합 브랜치·타 섹션 미커밋 변경 트리. **다른 섹션 하나라도 실행 중이면 일괄 정리 금지.**

### 8.3 정리 시점

Task 병합 직후=그 Task 워커·트리만. Run 종료=그 Run 완료 Task 전부. 세션 종료=활성 섹션 없을 때만 일괄. 정리 사실을 인수인계에 남기고 **"정리했다"·"안 했다" 구분.**

### 8.4 `worker-release` 로 안 닫히는 터미널

`worker-release`=**재사용 터미널 미닫음**(`reused_agent_terminal`→`retained`, `worker-show` `effects` `action`).

```bash
orca terminal list
orca terminal show --terminal <handle>  # preview·tabId 확인
orca terminal close --terminal <handle> # --tab 금지, 창 단위
```

**`--tab` 금지**. 닫기 전 `tabId` 자기 것 확인, `preview` 에 병합 완료 SHA·`worker_done` 흔적 없으면 닫지 않음.

## 9. `worker_done` 이후 워커는 지시 미수신

`orca orchestration send`=**워커 `check` 실행 시 도착.** `worker_done` 후 턴 종료 시 메시지 미독.

- 보고 전 `git -C <worktree> log --oneline main..HEAD | wc -l`, `git -C <worktree> status --short`. **`worker_done`+커밋 0=완료 처리 금지.**
- 유휴 워커=`orca terminal send --terminal <handle> --text "<지시>" --enter`. 유휴로 보이면 `terminal show` `preview` 로 미전송 텍스트 확인.

## 10. 격리 트리=최소 `.env` 만

`.env`=Git 미추적·`SECRET_KEY` 필수 검증. **주 저장소 `.env` 통째 복사 금지.** 워커 기동 직후 코디네이터가 허용 목록 키만 담은 최소 `.env` 배치.

```bash
python3 scripts/orca_prepare_worktree.py <워크트리> --repo <주 저장소> --capsule <Capsule 경로>
```

- `ALLOWED_WORKER_ENV_KEYS` 만 이동·나머지 버림. `SECRET_KEY`=`secrets.token_hex(32)` 신규 생성(`scripts/orca_worker_env.py`).
- 제외: `G2B_SERVICE_KEY`, `G2B_USRINFO_SERVICE_KEY`, `GEMINI_API_KEY`, `MODEL_MANIFEST_SIGNING_KEY`, `MYSQL_ROOT_PASSWORD`, `GF_SECURITY_ADMIN_PASSWORD`, `ALERTMANAGER_SLACK_WEBHOOK_URL`, `MLOPS_WEBHOOK_URL`.
- 기존 `.env` 금지 키 잔존·`SECRET_KEY` 가 주 저장소와 같으면 최소 `.env` 재작성. `--check`=그 상태 미준비 판정.
- DB 키(`DATABASE_URL`, `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`)=읽기 전용 조회용, 워커는 조회만+쓰기 질의 금지.
- 값 문서·커밋 기록 금지, 워커에 `.env` 커밋 금지 지시.

## 11. 코디네이터 반복 작업 도구

```bash
python3 scripts/orca_worktree_prep.py <워크트리> --repo <주 저장소> --task-id task_<id> --intent <intent_name> --evidence <증거 이름> --json
python3 scripts/orca_analysis_index_merge.py --root <저장소> --json
python3 scripts/orca_merge_chain.py --repo <주 저장소> <branch1> <branch2> --json
```

- (a)=receipt·메타·호출자 터미널(`ORCA_TERMINAL_HANDLE`)·`worker-list`·`orca agent list` 세션 등 불확실 창 보존, 확인된 빈 셸만 닫음(`preserved_handles`·`preserved_reasons`, `--shell-handle`·`--no-close-shells`).
- (b)=같은 경로 양쪽 존재 시 ours 유지, 경로 정렬·`analysis-index-v1` 재작성(`--dry-run`).
- (c)=실패·충돌 지점 정지+`stopped.step`, 충돌 시 `git merge --abort` 후 이후 브랜치 미처리. 정리=`.orca/` 증거(`--archive-cache` 시 `.cache/`) 보관, 미병합 커밋·dirty·untracked·ignored(`.env`)·`orca worktree rm` 실패 시 `--force` 없이 `cleanup` 정지·워크트리 보존.
- (d) `orca_taskctl.py expand`=작업 트리 경계·git 금지·pi 워커·DB 실행기·handoff 조항 누락 시 자동 삽입(앵커로 중복 방지).
