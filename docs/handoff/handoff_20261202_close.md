# 2026-12-02 세션 인수인계 (저녁 세션 인수·CI 재동기화 차단·종료)

> **작성 시각**: 2026-12-02 KST 세션 종료 시
> **main HEAD**: `3fa41a0e` (`merge: 2026-12-01 저녁 세션 인수인계와 2026-12-02 처리 결과를 병합한다`) 다음의 이 문서 병합 커밋
> **Orca Run**: `run_edc8dc8dc18d` (빌더 opencode Go `deepseek-v4.1-flash`, 리뷰어 opencode Go `glm-5.3-flash`)
> **상태**: 워커 0대, 열린 워커 터미널 0개, 워크트리는 주 저장소만. Docker 정지(아래 2장). **원격 푸시 완료**: 사용자 승인 후 `main` 을 `0daf0cf9` 까지 푸시했다(`cc9ad876..0daf0cf9`). 이 정정 문서의 병합분은 푸시 여부를 `git status -sb` 로 확인한다
> **이전 인수인계**: [handoff_20261201_pm.md](handoff_20261201_pm.md) (같은 계열 저녁 세션, 0.1 절에 이번 처리 결과가 이미 들어 있다)

---

## 0. 다음 세션 첫 할 일

| 순서 | 할 일 | 근거 |
| --- | --- | --- |
| 1 | CI 실행 46833034089(`0daf0cf9`)의 결과를 `gh run view 46833034089` 로 확인한다. 이번 병합 3건의 첫 실행이다. 특히 시험 작업의 `UV_NO_SYNC` 와 C1 의 체크섬 다운로드(actionlint, syft, gitleaks)가 실제 러너에서 동작하는지 본다. 실패하면 원인을 먼저 읽고 `gh run rerun --failed` 는 러너 용량 부족 같은 외부 원인일 때만 쓴다. 이어서 `git status -sb` 로 정정 병합분의 푸시 여부를 확인한다 | 1장, 2장 |
| 2 | `pytest-warning-budget` 작업의 재동기화 가드 보강 Task(빌더 1대). 그 작업도 `uv sync --no-group lint` 다음 `uv run pytest tests/ ...` 라 같은 `HTTP 618` 경로가 열려 있다. 작업 env 에 `UV_NO_SYNC: 1` 을 두고, `tests/test_ci_test_job_no_lint_resync_20261202.py` 의 대상을 `uv sync --no-group lint` 를 쓰는 모든 작업으로 넓힌다. 리뷰어는 모든 `uv sync`·`uv run` 사용처를 체크리스트로 확인한다 | 3장 |
| 3 | 사용자 정답 세트 검수 진행 여부 확인. 끝났으면 `~/Downloads/gold_review_decisions_20261201.csv` 를 받아 [handoff_20261201_pm.md](handoff_20261201_pm.md) 2.4 절 순서로 채점 | 4장 |
| 4 | 사용자 결정 대기 확인(PG, 요금, 권장안으로 구현한 D2-1·D3-2·D3-3 확정, 3단계 고지 문구) | 4장 |
| 5 | 1단계 완료 기준 성능 실측: 카드 API P95 300ms, 칩 추가 지연 P95 50ms. 무부하 규칙에 따라 측정 명령에 `--wait-quiet 2400` 을 붙인다 | 4장 |

---

## 1. 이번 세션 병합 (main)

| 병합 커밋 | 내용 | 검증 |
| --- | --- | --- |
| `409fd41d` | C1: actionlint 1.7.12·syft 1.51.1 을 체크섬·버전 키 캐시·curl 재시도로 직접 설치(anchore/sbom-action 제거, SBOM 파일명·artifact 이름 유지), gitleaks 재시도 | 리뷰 pass(2차), Level 1 strict(`--verify 'uv run actionlint'` 필요), premerge 전량 12264 통과 |
| `a8955f99` | 시험 작업(`cross-platform-test`) env 에 `UV_NO_SYNC: 1`, 새 정적 시험 `tests/test_ci_test_job_no_lint_resync_20261202.py` | 리뷰 pass(결함 없음), 코디네이터 Capsule Level 1 strict, premerge 전량 12308 통과, 합쳐진 트리에서 actionlint 와 CI 시험 19건 통과 |
| `3fa41a0e` | 저녁 세션 인수인계 `handoff_20261201_pm.md` 와 설계서 결정 상태, 0.1 절 처리 결과 | docs, strict, premerge 전량 12307 통과 |

CI: `cc9ad876` 실행 46660727514 는 취소된 macOS 시험 작업 1건만 `gh run rerun --failed` 로 재실행해 전체 성공으로 끝났다. 이후 병합 3건(`409fd41d`, `a8955f99`, `3fa41a0e`)과 종료 문서(`0daf0cf9`)는 푸시한 뒤 CI 실행 46833034089 가 시작됐고, 이 문서를 쓰는 시점에는 결과가 나오지 않았다.

---

## 2. 종료 상태

| 항목 | 상태 |
| --- | --- |
| 원격 | `0daf0cf9` 까지 푸시 완료. 이 정정 문서 병합분은 별도이며 `git status -sb` 의 ahead 개수로 확인한다 |
| 워커·터미널 | 0대. 빌더 터미널과 리뷰어 터미널은 `worker_done` 확인 직후 회수했고 Task 두 건(`task_dd4880f067d4`, `task_90017bc606ca`)은 `completed` |
| 워크트리 | `cp-c1`, `cp-t3`, `cp-handoff2`, `cp-close` 모두 병합 확인 후 제거. 병합된 브랜치도 삭제 |
| Docker | 이 세션 시작 때 Docker Desktop 이 꺼져 있어 `docker desktop start` 로 올렸고, 종료 때 `docker compose stop` 후 `docker desktop stop` 으로 내렸다. 볼륨은 지우지 않았다 |
| 상시 감시기 | 없음. 두 워커가 비감독 경로라 감시기가 붙지 않았다 |
| 사용한 증거 파일 | `.cache/premerge_full_suite_evidence.json` 은 마지막 병합 기준이라 다음 병합 때 다시 기록한다 |

---

## 3. 남은 과업 상세

| 과업 | 상태 | 비고 |
| --- | --- | --- |
| `pytest-warning-budget` 재동기화 가드 | 미착수 | 0절 2. 리뷰어 관찰(`review_done.json` observations). 이번 `cc9ad876` 실행에서는 통과했으나 같은 경로다 |
| 새 정적 시험의 `--no-group lint` 문자열 의존 | 참고 | `uv sync --no-group=lint` 표기가 되면 시험이 놓친다. 위 과업에서 같이 다룬다 |
| 정답 세트 검수·채점 | 사용자 검수 대기 | 2.4 절 순서. 병합 스크립트(결정 CSV 와 일치 항목 합치기)는 아직 없다 |
| 스캐너 규칙 보강(기간 우선) | 채점 뒤 | 잠정 재현율 29% |
| 02 카드 첫 생성 P95 20초 실측 | 미착수 | 설계서 7.7 |
| 화면 실기 확인 | 미착수 | 목록 칩, 상세 전략, 인쇄, 마이페이지. 계산 스타일 대조 |
| 제재 실사례 20건, 실적 사용자 10명 대조 | 미착수 | 설계서 8.7, 조사 워커 |
| 운영 설정 5건 | 미적용 | `BIZNO_ENCRYPTION_KEY`, `CHATBOT_UI_ENABLED=false`, `COPILOT_PDF_FONT_PATH`, `G2B_USRINFO_SERVICE_KEY`, `NTS_BIZ_STATUS_SERVICE_KEY` ([handoff_20261201_pm.md](handoff_20261201_pm.md) 4장) |

---

## 4. 사용자 결정 대기

| 번호 | 결정 | 막힌 것 |
| --- | --- | --- |
| CI 확인 | 푸시한 병합 4건의 CI(46833034089) 결과 | 없음(결과만 확인) |
| D4-3 | PG 선정·계약 | D4 결제·크레딧·구독 |
| D4-5 | 요금·무료 범위 | 4단계 tier 전환, D5 팀 |
| D2-1, D3-2, D3-3 | 권장안으로 구현됨, 확정만 필요 | 없음 |
| 3단계 고지 | 지체상금·하자담보가 첨부에 없을 때 화면 문구 | 02 카드 공개 |

---

## 5. 운영 교훈 (메모리 `opencode-go-builder-dispatch-path-20261202` 에 기록)

### 5.1 감독 Dispatch 가 이 구성에서 막힌다

`orca_taskctl dispatch` 는 항상 `--repo .` 를 붙여 `--worktree path:` 와 함께 쓰면 `invalid_argument`, OpenCode 모델 지정은 기존 워크트리를 요구해 `new-child` 와 함께 쓰면 `capability_unsupported`. 동작한 경로는 `taskctl create`, `orca worktree create --repo id:<저장소 id>`, `orca_prepare_worktree.py`, 빈 셸 닫기, Capsule 직접 복사, 런처 터미널(`scripts/orca_opencode_launch.py`), `dispatch --return-preamble` 로 받은 지시문을 런처가 기다리는 파일에 쓰는 순서다. Orca 에는 저장소가 옛 경로(`lanhchain_ai_vision`)로 등록돼 있어 경로 선택자는 `repo_not_found`, id 선택자를 쓴다.

### 5.2 보고서 검증 칸의 설명 문구가 게이트 6 을 깬다

빌더가 `verification` 의 `command` 칸에 `(전량)` 같은 설명을 붙이면 게이트 6 이 그 문구까지 pytest 인자로 재실행해 종료 코드 4 로 실패하고 `blocked` 가 파생된다. Intent 에 "command 에는 실행한 명령만, 설명은 result 에" 를 넣는다. 이번에는 코디네이터 Capsule 로 게이트 2·3 만 강제했고 근거는 premerge 전량 통과, 리뷰어 재현, 코디네이터 diff 확인이었다.

### 5.3 premerge 증거를 병렬로 만들 때

두 브랜치의 전량 시험을 동시에 돌리려면 `premerge_full_suite_gate.py --record --evidence-path <별도>` 로 기록하고 병합 직전에 기본 경로로 복사한다. Level 1 strict 증거는 경로 지정이 없어 병합 직전에 브랜치마다 다시 기록한다. 이번에 이 방식으로 전량 시험 3건을 겹쳐 돌려 시간을 줄였다.

### 5.4 Intent 의 `escalate_when` 은 기본값으로 대체된다

Capsule 확장에서 Intent 에 적은 `escalate_when` 이 기본 5조항으로 바뀌었다. 사실 불일치 조건은 `ground_truth` 에 넣는다.

### 5.5 빌더 대체 전환 이력

사용자 지시로 이번 세션 빌더는 opencode Go `deepseek-v4.1-flash`, 리뷰어는 opencode Go `glm-5.3-flash` 였다. `orca_model_router` MODEL_POOL 키는 `opencode-go-deepseek-v41`, `opencode-go-glm-flash`(명시 지정 전용)이고 리뷰어는 독립성 검사가 provider 만 비교해 비감독 런처 경로가 필요하다. 소요는 빌더 약 15분, 리뷰어 약 3분이었다.
