# Claude 메모리 색인 재편안 (2026-12-16)

> **작성일**: 2026-12-16
> **대상**: `~/.claude/projects/-Users-kwanbum-Documents-korea-IT-langchain-ai-vision-refac-bid-box/memory/MEMORY.md` (210항목)
> **성격**: 재편안(제안). 이 문서는 제안만 담았고 실제 메모리 파일은 쓰지 않았다.
> **적용 주체**: 코디네이터(승인 뒤 MEMORY.md 만 재작성)

---

## 1. 목표와 원칙

`MEMORY.md` 210항목이 단일 평면 목록이라 세션이 길어질수록 찾기 어렵다. 개별 메모리 파일(`*.md`)은 이름·내용을 그대로 두고, `MEMORY.md` 색인만 5개 주제 묶음으로 재편한다.

| 원칙 | 내용 |
| --- | --- |
| 파일 무수정 | 개별 메모리 파일의 이름과 내용은 바꾸지 않는다. `MEMORY.md` 항목만 재배치한다 |
| 항목 보존 | 210항목 전부를 한 번씩만 배치한다(아래 3장 목록과 현행 `MEMORY.md` 입력이 1:1) |
| 기존 순서 유지 | 각 묶음 안에서는 현행 `MEMORY.md` 순서를 그대로 둔다(날짜 정렬은 적용자가 선택한다) |
| 한 줄 형식 유지 | `- 제목 (`파일.md`) — 요약` 형식을 쓰고, 저장소 밖 메모리 파일을 가리키는 마크다운 링크는 쓰지 않는다 |

---

## 2. 주제 묶음 정의

| 묶음 | 포함 기준 | 항목 수 |
| --- | --- | --- |
| 워커 운용 | 워커 모델·effort·런처·Dispatch 경로, 감시·정체·회수, 코디네이터 보고와 세션 운영 | 68건 |
| 게이트 | Level 1/병합/시험/리뷰 게이트, Capsule·보고서·증거 규칙, CI·린트·규칙 검증, 작업 절차 결정 | 61건 |
| 판정 엔진 결정 | 판정 규칙·정답 기준·승격·자동 고리, RAG/LLM/모델 고도화와 제품·UI·리포트 결정 | 39건 |
| 데이터 | DB·수집·커버리지·분모·첨부·원문·백업·메타데이터 | 16건 |
| 운영 사고 | 실제로 터진 사고와 그 교훈(유실·오염·정체·오판·환경 차이) | 26건 |
| 합계 | | 210건 |

---

## 3. 묶음별 항목(재편 결과)

각 줄은 현행 `MEMORY.md` 의 항목을 그대로 옮긴 것이다. 파일명은 메모리 디렉터리(`~/.claude/projects/.../memory/`) 기준 상대 이름이다. 묶음 순서는 워커 운용 -> 게이트 -> 판정 엔진 결정 -> 데이터 -> 운영 사고.

### 3.1 워커 운용 (68건)

- AI-native SDLC 적용 2026-12-18 (`user-decision-20261218-ai-native-sdlc.md`) — A1~A6 병렬 후 상시 반영, 지표 짝 원장으로 다음 병목 선택
- 낙찰하한율 2026-05-26 레짐 전환 (`nakchal-lower-limit-regime-change-20260526.md`) — 2%p 일괄 인상
- 병렬 Claude 세션 간섭 (`parallel-claude-sessions-in-repo.md`) — git add -A 와 git stash 금지
- 호스트 DB 이중화 해소 (`host-db-dedup-and-derived-tables.md`) — 2026-08-09 .env를 3306으로
- 리팩터링 로드맵 잔여 과업 2026-08-19 (`roadmap-remaining-work-20260819.md`) — 컷오버를 막는 것은 Windows 실기 검증 하나뿐
- 워커 워크트리 이탈로 main 탈취 (`worker-escaped-worktree-hijacked-main.md`) — 병합 전 브랜치 확인
- 측정 중 저장소 동결 (`measurement-requires-frozen-repo.md`) — 측정 중 병합이 72회차를 날림
- 워커 모델 배정 원칙 (`worker-model-assignment-preferences.md`) — 2026-11-22 현행 빌더 opencode-go/deepseek-v4.1-flash
- LLM generalization 승격 기준 (`llm-generalization-promotion-criteria.md`) — blind fixture 에서 e4b 상대 비교가 정본
- Antigravity 런처 경로의 승인 설정 누락 (`antigravity-launcher-skips-approval-setup.md`) — taskctl dispatch 우회 시 자동 승인 4단계가 빠짐
- 워커 소진 시 대체 풀 2026-12-03 (`worker-exhaustion-fallback-pool-20261203.md`) — 소진 확인 뒤 묻지 않고 codex luna·agy·opencode·pi coarena gpt-6-luna(분당 10회)·pi openrouter deepseek-v4.1-flash-1017(유료 크레딧) 등으로 대체
- 인수인계 테스트 수치 재실행 (`handoff-test-counts-need-rerun.md`) — 2026-09-01 에 "2,928건 통과" 가 실제로는 실패 27건이었음
- ngram 선행필터 기각 (`ngram-prefilter-rejected.md`) — probe warm 배율은 운영 콜드로 이전되지 않음
- 선행 의무는 게이트로 강제한다 (`enforce-prerequisites-with-gates-not-prose.md`) — 문서 조항으로 둔 규칙은 깨졌고 종료 코드로 거부한 규칙만 지켜졌다
- agy TUI 는 런처 없이 안 뜬다 (`agy-tui-hangs-without-launcher.md`) — Checking for updates 정체
- stale orca.capsule 이 커밋을 막는다 (`stale-orca-capsule-blocks-all-commits.md`) — 삭제된 워크트리를 가리키면 병합 커밋까지 fail-closed
- 진단은 코드 근거로 (`diagnosis-needs-code-evidence-not-symptom.md`) — 증상에서 역추론한 원인을 ground_truth 에 못박으면 워커가 틀린 전제로 구현한다
- Capsule 전량 테스트 마커 (`capsule-fullsuite-needs-data-assets-marker.md`) — -m 'not data_assets' 를 빠뜨리면 워커가 model.bin 을 링크하고 rm 승인을 요청한다
- Codex 워커 승인 대화창 정체 (`codex-worker-blocks-on-approval.md`) — worker_watch 와 하트비트로는 못 잡는다
- 워커 effort 는 명시 지정 (`set-worker-effort-per-task.md`) — codex config 전역 xhigh 가 절차적 과제까지 최고 등급으로 태운다
- Level 1 게이트 병렬 기본 (`level1-gates-must-run-serially.md`) — 2026-09-14 스킬 4.3 대로 병렬
- 병합 묶기와 CI 비차단 확인 (`check-ci-after-every-merge.md`) — 한 브랜치 한 병합
- 범위 밖 실패는 main 에서 재현 (`out-of-scope-failures-may-block-main.md`) — 2026-09-16 두 워커가 전 병합을 막는 스냅샷 결함을 범위 밖으로 넘김
- 운영 런북은 독립 리뷰 필수 (`ops-runbooks-need-independent-review.md`) — 2026-09-16 체크리스트 한 건에서 차단 10건
- Command Code 빌더 운용 (`cmd-command-code-builder-operation.md`) — deepseek-v4.1-flash 가 빌더 기본값
- Intent YAML 은 들여쓰기·따옴표로 (`intent-yaml-must-be-indented-quoted.md`) — safe_dump 목록을 확장기가 못 읽어 Capsule 이 기본값으로 조용히 채워짐
- taskctl launcher Dispatch 의 --repo 는 주 저장소 (`taskctl-launcher-dispatch-repo-is-main.md`) — 워크트리는 --worktree path: 로
- 같은 날 재측정은 날짜 간 환경 차이를 배제 못 한다 (`same-day-rerun-does-not-exclude-cross-day-env.md`) — DB import 1.7배를 스냅샷 탓으로 오판
- 상태 문서 갱신 리뷰는 현재 설정 대조 (`doc-refresh-review-needs-current-config.md`) — 2026-09-26 현황판이 과거 설계 문서의 compose false 를 옮겼고 리뷰어가 pass
- worker 상시 가동, 개발 재학습 유지 (`worker-stays-up-dev-retrain-on.md`) — 2026-09-26 사용자 결정
- 리뷰 yes 조항에는 판정 기준을 함께 (`reviewer-yes-rule-needs-scope-and-rounding-criteria.md`) — 2026-09-28 문턱 없는 yes 조항으로 재리뷰가 세 번 게이트 5 실패
- Bash 도구 셸은 zsh (`bash-tool-is-zsh-no-word-split.md`) — set -- $var 로 안 나뉘고 bash 3.2 는 ${var^^} 없음
- 병합 후 app 재시작 필수 (`app-container-needs-restart-after-merge.md`) — 의존성 변경 병합은 build 후 up(12-01 app 다운)
- 스킬 미러는 복제 유지 (`skill-mirrors-keep-copies-not-symlinks.md`) — 2026-10-12 사용자 결정
- 조사 0건 결과를 blocked 로 보고 (`null-result-builder-marks-blocked.md`) — 2026-10-12 R1 빌더가 "근거 없음"을 blocking_issues 로 넣어 게이트 6 실패
- M7A 이후 cmd 워커 승인창 정체 (`m7a-cmd-worker-dialog-stall.md`) — 2026-10-13 3시간 반 정체의 실제 원인은 $? 오판(AA1 수정)
- 워커 정체는 사용자가 먼저 보면 안 된다 (`user-must-not-find-worker-stalls.md`) — 2026-10-13 cmd 대화창 정체를 사용자가 네 번 먼저 발견해 크게 화냄
- 게이트 능력과 생성 모듈 2026-10-13 (`gate-capabilities-and-generated-modules-20261013.md`) — 템플릿은 build:css+tailwind.css diff
- 원장 깨는 빌더는 코디네이터 브랜치로 (`ledger-touching-builder-needs-coordinator-branch.md`) — 병합 커밋 수정은 증거 훅을 못 넘는다
- rework 보고서는 누적 기준 (`rework-report-must-be-cumulative.md`) — 2026-10-18 A·B rework 의 changed_files·(x20) 표기로 게이트 6 실패
- 규칙 병합 전 전체 판정 비교 (`rule-merge-needs-full-judgment-diff.md`) — 31,305건 judge 덤프 diff 로 의도한 건수만 바뀌는지 확인
- 챗봇 실사용 질문 우선 (`chatbot-real-user-questions-priority.md`) — 최신 공고 목록·낙찰 분석이 핵심
- 병합 결과 시험은 종료 코드로 커밋을 막는다 (`merge-commit-must-gate-on-test-result.md`) — 2026-10-31 파이프로 또 놓침(b14142ad→edb40d4d)
- 측정이 사용자 API 한도에 막힘 (`benchmark-blocked-by-user-rate-limit.md`) — 2026-11-13 benchmark_latency 3회 429 로 판정 불가
- 나라장터 키 빈 값 전송 (`g2b-key-empty-on-host-run.md`) — 2026-11-13 소급 429·401 원인은 호스트 uv run 에서 os.getenv 키가 비는 것
- grok 병렬 세션과 오타 경로 (`parallel-grok-sportsgrow-session.md`) — 2026-11-17 sportsgrow grok 창은 이 Run 소유 아님
- 폴더명 변경 후 Orca 세션 분리 (`folder-rename-orca-orphaned-sessions.md`) — 2026-11-18 langchain 으로 변경
- 워커 모델 선제 교체 금지 (`no-preemptive-worker-model-swap.md`) — 2026-11-18 크레딧 0.7 에서 grok 으로 미리 바꿨다가 지적
- Ollama 병렬도 실측 2026-11-22 (`ollama-parallel-remeasure-20261122.md`) — 미설정은 사실상 직렬(88토큰/s 고정)
- opencode run 이 scratch 를 벗어남 (`opencode-run-escapes-scratch-cwd.md`) — 2026-11-26 언어 A/B 워커가 실제 dispersed-floor-band 워크트리에 커밋
- pi + SuperGrok 코디네이터 구성 (`pi-grok-coordinator-setup.md`) — 2026-11-28 pi 1.7.0, 구독 OAuth(크레딧 아님)
- 게이트 11 editable finder 누출 (`gate11-editable-finder-leak.md`) — 새 모듈 브랜치를 not_proven 으로 오판
- 데이터 도구는 실데이터 실행 후 병합 (`data-tool-needs-real-run-before-merge.md`) — 12-01 P1 리뷰 pass 뒤 긴 한글 파일명으로 전체 중단
- 비적격 코드 공고 첨부 재분류 (`user-decisions-20261202-non-qual-quant-eval-reclass.md`) — 12-02 지시·12-03 위임
- 사용자 결정 2026-12-04 분포 단독·검수지 범위 (`user-decisions-20261204-distribution-only-gold-sheets.md`) — 분위 곡선은 추천 없어도 분포 표시(Q2D)
- 워크트리 가중치 링크 금지 (`worktree-model-link-breaks-registry-tests.md`) — 12-05 링크하자 실패 1건이 3건으로, 시험 수정 병합 후 rebase 로
- codex 리뷰어 실측이 실제 워크트리 브랜치를 바꿈 (`codex-reviewer-ran-scenario-in-real-worktree.md`) — 12-05 feature 브랜치 생성, 병합 전 브랜치·reflog 확인
- 판정 승격 수동 절차 (`judge-promotion-manual-path-20261206.md`) — rebase·게이트 재실행, --gold 필수, 허용 목록 밖(문서·추출 코드)은 먼저 일반 병합(12-19)
- 사용자 결정 2026-12-07 적격심사 뱃지·기준 확대·풀 (`user-decisions-20261207-qualification-badge-and-pool.md`) — 뱃지는 계산 가능과 분리, 자체 기준 빈도 상위부터 등록, 오픈코드 리셋 후 빌더 go deepseek·리뷰어 go glm-5.3-flash
- 정정 Task 가 병합 Capsule (`report-fix-task-must-own-merge-capsule.md`) — 12-12 정정 7건이 task_id·scope 불일치로 전부 게이트 6 실패, scope 는 브랜치 diff 전체
- 웹 화면 unslop 1~4단계 승인 2026-12-13 (`user-decision-20261213-ui-unslop-stages.md`) — 진단→토큰→문구·상태→프레임워크 정리, npx 도구 미도입
- 무인 진행 12-14 정오까지 (`overnight-run-until-20261214-noon.md`) — 완료, 99.35%·잔여 13건(DBPRICE 64797a17), 인수인계 handoff_20261214_close.md
- Cline sleep 폴링 정체 (`cline-sleep-poll-stall.md`) — 12-14 끝난 시험을 sleep && grep 으로 기다리다 멈춤, 결과를 terminal send 로 깨움
- 지난 사용자 결정 모음 2026-10~11 (`decisions-history-202610-11.md`) — 12건 묶음, 개별 파일은 그대로
- 세션 운영 교훈 모음 2026-10~11 (`session-ops-lessons-history.md`) — 4건 묶음, 개별 파일은 그대로
- 지난 워커 풀 결정 모음 2026-08~11 (`worker-pool-history.md`) — 8건 묶음, 개별 파일은 그대로
- Cline 은 orca reply 를 못 받는다 (`cline-orca-reply-not-delivered.md`) — 12-15 LAST2KEY 몇 시간 대기, 답은 terminal send 병행, 정체는 화면 3회 동일만으로 판정
- pi ClinePass 워커 2026-12-15 (`pi-clinepass-workers-20261215.md`) — Cline CLI 대신 pi 확장으로 worker-start 감독 경로, 빌더 deepseek-1017 high·리뷰어 glm-5.3-flash low

### 3.2 게이트 (61건)

- 커버리지 DB 적재 기준 2026-12-20 (`core4-coverage-db-loaded-vs-engine.md`) — 일일 도구는 적재 키 기준, 미적재 546건 적재 후 99.41%
- frontend verify 게이트 2026-12-20 (`user-decision-20261220-frontend-verify-gate.md`) — 화면 변경 병합은 E2E 증거 tree 일치 필요, 2차 첫 순서
- luna 소진 시 openrouter 무료 배정 2026-12-18 (`user-decision-20261218-luna-fallback-openrouter-free.md`) — 핵심 glm-5.3:free, 일반 nemotron super, 절차 lightning
- RAG LLM·임베딩 백엔드 결정 (`refac-bid-box-llm-backend-decision.md`) — 기본 Ollama gemma4:e2b(2026-12-04 운영 확인)
- Orca 워커 Dispatch 함정 (`orca-worker-dispatch-pitfalls.md`) — Capsule 워크트리 복사
- 감사 보고서는 기준 커밋부터 확인 (`audit-reports-need-base-commit-check.md`) — 2026-08-31 Grok 보고서가 838커밋 뒤처져 10건 중 8건이 이미 수정 완료
- 워커 감시 기계화 (`worker-supervision-is-now-enforced.md`) — Dispatch 가 승인 감시기 실패 시 거부하고 상시 감시기를 자동 기동
- 컷오버 조건부 선언 2026-09-01 (`cutover-declared-conditionally-20260901.md`) — G1/G3 통과
- 정본 스킬 재독은 조율 시작 전 필수 (`orca-canonical-skill-must-be-read-first.md`) — dispatch --inject 는 비감독
- taskctl dispatch --terminal 은 --worktree 를 무시한다 (`taskctl-terminal-dispatch-ignores-worktree.md`) — 워커가 주 저장소에서 브랜치를 만듦
- 진행 보고는 검증을 기다리지 않는다 (`report-progress-without-waiting-for-verification.md`) — 확정된 것을 먼저 보고하고 미확인 항목은 "확인 중"으로 분리
- source_commit 뒤처짐은 모든 브랜치를 막는다 (`source-commit-staleness-blocks-every-branch.md`) — 5커밋 초과 시 워커 브랜치까지 실패
- 리뷰 체크리스트 id 일치 (`orca-review-checklist-ids-must-match.md`) — 리뷰 Capsule id 가 빌더 Capsule 과 다르면 Level 1 게이트 5 가 실패
- rework 워커의 Capsule 이탈 (`orca-rework-capsule-path-mismatch.md`) — 파일은 정상 생성된다. 워커가 유사 이름 리뷰 Capsule 로 스스로 이탈하고 그 ID 까지 베낀다
- OpenCode Muse 기동과 effort (`opencode-muse-launch-and-effort.md`) — 터미널은 --command 로 런처를 넣어 생성
- premerge 증거는 MERGE_HEAD 와 일치해야 한다 (`premerge-evidence-must-match-merge-head.md`) — 워커 워크트리를 지우기 전에 거기서 --record
- 워크트리 기준 커밋 뒤처짐 (`orca-worktree-create-uses-stale-base.md`) — orca worktree create 는 현재 main 이 아니라 세션 시작 커밋 기준
- 리뷰어는 빌더 브랜치에 커밋하면 안 된다 (`reviewer-must-not-commit-to-builder-branch.md`) — 게이트 2와 6이 반드시 실패
- chromadb 1.x 업그레이드 보류 (`chromadb-1x-upgrade-on-hold-no-upstream-fix.md`) — 2026-09-13 CVE 3건 1.5.9 까지 미수정
- 워커 대기는 추적되는 배경으로 (`worker-wait-must-be-tracked-background.md`) — 셸 & 분리와 heartbeat 줄 json.load 로 2026-09-13 완료를 두 번 놓침
- 2024년 이전 낙찰방법명은 공고서참조뿐 (`pre2025-servc-method-name-placeholder.md`) — 용역 sucsfbidMthdNm 100% 자리표시
- 리뷰어 테스트 범위 축소의 함정 (`narrow-reviewer-test-scope-misses-regressions.md`) — 2026-09-14 빌더 474건 허위 보고와 리뷰어 누락
- 모델 고도화는 용역 우선 (`servc-first-model-priority.md`) — 2026-09-15 공사 모델을 권장안으로 착수했다가 중단됨
- timeout 래퍼 금지 (`orca-check-wait-returns-empty.md`) — macOS 에 timeout 이 없어 "check --wait 빈 결과" 로 오판
- cmd 워커 승인 대화창 함정 (`cmd-worker-approval-dialog-pitfalls.md`) — 다섯 원인과 감시기 재기동 필수
- 리뷰어 보고서 파일명 어긋남 (`reviewer-writes-worker-done-filename.md`) — 원인은 taskctl preamble 이 Intent report_path 부재 시 worker_done.json 을 지시…
- 호스트 백업은 컨테이너 mysqldump 로 (`host-backup-needs-container-mysqldump.md`) — 호스트 26.7 은 인증 플러그인 실패
- 워크트리 빈 셸은 만든 직후 닫기 (`close-worktree-shell-at-create.md`) — orca worktree create 의 Terminal 1 은 안 쓰인다
- 병렬 요청 시 워커 수 선고지 (`announce-worker-count-before-parallel.md`) — 2026-09-26 직접 처리 섹션을 안 알려 "워커 하나뿐인데 뭘 병렬로" 지적
- 종료 전 자기 배경 작업 회수 (`shutdown-must-reclaim-own-bg-tasks.md`) — 2026-09-26 Orca 프로세스만 보고 CI 감시 배경 작업 2개를 남겨 지적받음
- 빌더 브랜치에 코디네이터 커밋 금지 (`merging-main-into-builder-breaks-gate6.md`) — 2026-09-28 main 병합·문서 커밋 모두 게이트 6 실패
- Orca Dispatch 함정 2026-10-02 (`orca-dispatch-pitfalls-20261002.md`) — 빌더 codex gpt-6-luna 명시
- push 전 검증은 파이프 없이 (`validate-before-push-not-piped.md`) — 2026-10-02 `| tail && git push` 로 규칙 검증 실패가 푸시됨
- 공급망 job 은 세 층 (`supply-chain-job-layered-failures.md`) — pip-audit → npm audit → Trivy 순으로 앞 실패가 뒤를 가림
- LOCAL 하한율 원문 점검 잔여 (`local-rules-band-lwlt-audit-pending.md`) — 5개 지역 10억+·경북 별표 4 는 9bdae2c8 로 반영 완료
- 추적 해제 병합이 로컬 파일을 지운다 (`untrack-merge-deletes-local-file.md`) — git rm --cached 브랜치를 병합·pull 하면 작업 트리 파일 삭제
- agy 리뷰어 교체 시 정체 두 가지 (`agy-reviewer-swap-trust-and-capsule-path.md`) — 2026-10-12 muse 무료 한도 초과로 교체
- CI 개별 커버리지 목록 (`ci-per-file-coverage-needs-new-tests-listed.md`) — 2026-10-12 Z3 새 시험이 ci.yml 목록에 없어 83% 미달
- 워커는 TUI 로 실행 (`workers-must-run-in-tui.md`) — 2026-10-13 사용자 결정
- 할 일 끝난 워크트리 즉시 제거 (`remove-worktree-right-after-merge.md`) — 10-14~12-01 지적 8회
- 워커가 공유 DB 연결을 끊었다 (`worker-killed-shared-db-connections.md`) — 2026-10-18 조사 빌더가 docker exec mysqladmin kill 로 11개 강제 종료
- 회수는 dispatch completed 확인 뒤 (`release-only-after-dispatch-completed.md`) — 2026-10-18 보고 파일만 보고 회수해 리뷰 Dispatch failed
- HWP 대조는 표 셀로 (`hwp-compare-use-table-rows.md`) — .flat 은 정렬 오차로 문단 유실(10-20 농어촌공사 제10조 오판)
- orca.capsule 은 --worktree 로 (`orca-capsule-config-use-worktree-scope.md`) — 2026-10-18 공용 값이 지운 Capsule 을 가리켜 커밋 거부
- 워커 3대 상시 유지 (`keep-three-workers-busy.md`) — 2026-10-24 지시
- Docker Desktop 은 CLI 로 내릴 것 (`docker-desktop-quit-via-cli.md`) — osascript quit 는 VM 비정상 종료 오류 창을 띄운다(2026-11-05)
- 병합 게이트의 Windows 공백 (`windows-ci-gap-in-merge-gates.md`) — 12-19 Windows 전용 실패 17건이 병합 뒤 CI 에서야 드러남, subprocess 시험은 경로 고정 금지
- Meilisearch 처음 검색 2026-11-29 (`meili-cold-first-search-20261129.md`) — 재시작 직후 1.45초
- 사용자 결정 2026-12-01 코파일럿 (`user-decisions-20261201-copilot-stage1.md`) — 4단계까지 확장
- 런처 preamble 300초 제한 (`launcher-preamble-timeout-300s.md`) — 미리 띄운 런처는 죽고 뒤늦은 dispatch 는 exit 0 이어도 무인
- uv default-groups 가 --no-dev 로 새어 나감 (`uv-default-groups-leak-into-no-dev.md`) — 12-01 lint 그룹 분리가 actionlint 를 운영 이미지에 넣어 Trivy 실패
- rework Capsule report_path (`rework-capsule-report-path-gate6.md`) — rework 는 보고 경로를 Capsule 안으로 바꿔 게이트 6 실패
- 마이그레이션 리뷰의 운영 DB alembic (`migration-review-must-forbid-live-alembic.md`) — 2026-12-03 C1 리뷰어가 운영 DB 에 upgrade 적용 후 원복
- 전략 리포트 교체 2026-12-05 (`user-decision-20261205-strategy-report-replaced.md`) — 옛 strategy 경로는 새 보고서로 307, 옛 렌더러 삭제
- 사용자 결정 2026-12-05 브라우저·크레딧·결제 (`user-decisions-20261205-browser-credits-billing.md`) — 화면 확인 브라우저 자동화 허용, 크레딧은 사용자 직접, 결제·실적은 서비스 후
- 책임 전가 정답 기준 통일 2026-12-07 (`user-decision-20261207-liability-gold-criterion.md`) — 원인 불문 사고 책임 일체는 Y, 6/0/1 로 목표 달성
- 커버리지 분모 공고번호·취소 제외 2026-12-13 (`user-decision-20261213-coverage-denominator.md`) — 88.6%, 키없음 236, 원문없음 0
- UI 4단계 B안 2026-12-13 (`user-decision-20261213-ui-stage4-b.md`) — daisyUI 제거까지 4-3, 배지 통합 제외
- 일일 판정 고리 승인 2026-12-16 (`user-decision-20261216-judge-daily-loop.md`) — A안+B3, 03:30·21:40 KST, undetermined 기록, 리뷰어 필수·병합 뒤 백필
- 10가지 원칙 개선 과업 2026-12-16 (`user-decision-20261216-ten-principles-tasks.md`) — 조율 도구 3건 병합 뒤 개선 4건 직렬 Dispatch(task id 기록)
- 분모 제외 결정 2026-12-16 (`user-decision-20261216-denominator-exclusions.md`) — 원문 확보 조사 뒤 태재대 2·한양사이버대 2 미지목 제외, 거제경찰서 최저가라 모집단 제외

### 3.3 판정 엔진 결정 (39건)

- 4개 업종 우선 (`core4-industries-priority.md`) — 파견·경비·위생관리·유료직업소개 효과로 순위, 그 밖은 승인 후(12-08 지적, industry_scope 게이트)
- 원본 DB 유실과 parquet 복구 (`original-db-data-loss-and-parquet-recovery.md`) — 10년치 입찰 데이터가 사라진 경위와 복구 결과
- 1인 작업 워크플로우 (`solo-workflow-no-pull-requests.md`) — PR 만들지 말 것
- 작업별 모델·effort 추천 (`recommend-model-effort-per-task.md`) — 착수 전마다 적합한 모델과 effort를 선제 제시
- kimi 워커는 런처로 띄울 것 (`kimi-worker-must-use-launcher.md`) — terminal send 로 띄우면 워커 행이 안 생겨 사용자가 진행을 못 봄
- 콜드 SQL은 게이트가 아니다 (`coldsql-metric-is-not-a-gate.md`) — 같은 조건에서 333초와 433초
- Antigravity Read URL 대화창 미탐지 (`antigravity-read-url-dialog-not-auto-approved.md`) — 감시기가 못 잡아 도메인마다 멈춘다
- 원장 active 항목 갱신 지연 (`ledger-active-items-lag-implementation.md`) — 2026-09-14 active 두 건이 이미 구현·측정 완료
- canonical 불변 테스트는 오탐을 못 잡는다 (`canonical-invariance-misses-false-positives.md`) — 2026-09-15 aj1 공기업 규칙이 지역명 건설공사를 오인
- RAG 프롬프트와 채점기 충돌 (`rag-prompt-scorer-conflicts.md`) — 2026-09-15 적대적 점수용 문구가 canonical 거절을 두 번 깨뜨림
- CSS 변경은 계산 스타일 대조로 수용 (`css-change-needs-computed-style-diff.md`) — 2026-10-04 tailwind 4 회귀를 선택자 비교·리뷰 4회가 놓침
- 정량평가 레지스트리는 조달청뿐 (`evaluation-registry-procurement-only.md`) — 기관·지역 규칙 0개
- 워커 stash 는 워크트리 간 공유 (`worker-stash-shared-across-worktrees.md`) — 2026-10-20 E·F 작업이 한 스택에 섞임
- cmd 토큰 A/B 2026-11-13 (`token-ab-cmd-20261113.md`) — 포니테일·--no-skills 1차 -83% 가 확증에서 뒤집혀 효과 미검출(p=0.54)
- EXAONE 보조 조사 전용 (`kilo-exaone-retest-pending.md`) — 2026-11-15 사용자 결정
- Meili 동기화는 비동기 (`meili-sync-is-async-check-tasks.md`) — sync 완료 출력 뒤에도 작업 대기열이 비어야 반영
- opencode Go 워커 effort 기본 high (`opencode-go-worker-variant-default-high.md`) — 2026-11-23 지시
- 측정 무부하 검사기 (`measurement-quiet-guard.md`) — 시간 측정은 부하 시 종료 코드 3, Intent 에 --wait-quiet 2400, 문서 대신 게이트로 강제(사용자 지시)
- 첨부 추출 새 라이브러리 보류 2026-12-03 (`user-decisions-20261203-attachment-libs-on-hold.md`) — xlrd·Pillow·DRM·배포용 HWP 보류
- SQLite 시험은 MySQL UNION 콜레이션을 못 잡는다 (`sqlite-tests-miss-mysql-union-collation.md`) — 12-03 코파일럿 API 10시간 전부 500, 합치는 질의는 운영 DB 로 컴파일 결과 실행
- 세션 종료 기록 모음 (`session-close-history.md`) — 지난 세션 종료·상태 22건, 최신 정본은 docs/handoff 최신 close 문서
- 판정 엔진 진행 결정 2026-12-05 (`judge-engine-deferred-20261204.md`) — 권장안 + 모델 e2e 방식(승격 버전·정답 세트 게이트) 반영, 설계 보강 후 2단계
- 빌더 pi minimax 2026-12-05 (`user-decision-20261205-builder-pi-minimax.md`) — 빌더 현행 pi openrouter nvidia/nemotron-3-ultra-550b-a55b:free xhigh(12-05 밤, 크레딧 2달러), grok 402 소진·minimax 이전, 리뷰어 codex gpt-6-luna high
- 재판정 후 병합 2026-12-05 (`user-decision-20261205-rejudge73-before-merge.md`) — 2-1단계 병합 전 73건 r14 재판정(캐시 없는 72건은 --refetch)
- 워커가 만든 워크트리 .env (`worker-created-worktree-env-breaks-tests.md`) — 12-05 .env.example 복사본이 전량 7건을 깨고 빌더는 범위 밖이라 보고
- 독소조항 extra_compensation 의미 (`copilot-risk-extra-compensation-meaning.md`) — 추가 변상(손해배상·위약벌)이지 추가 과업 무상이 아니다
- pi coarena 무료 모델 (`pi-coarena-free-models-20261206.md`) — 12-06 pi 에 coarena 공급자, 무료 deepseek-1017·gemini-3.8-flash·gpt-6-luna·ergo
- 판정 자동 고리 launchd 설치 2026-12-06 (`judge-autopilot-launchd-installed-20261206.md`) — r15 첫 무인 병합, --if-due 30분 폴링, uv TCC 권한 필요
- Jev 0단계 실측 2026-12-06 (`jev-stage0-not-adopted-20261206.md`) — TypeSafe API 는 1단계 후보 통과, jev-router 는 라우터라 미채택
- 사용자 결정 2026-12-06 플래그·조기 실행 (`user-decisions-20261206-flags-on-and-early-runs.md`) — 크레딧·업종 조항 켬(노출 2개), 자동 고리·드리프트는 앞당겨 실행
- 계약기간 정답 기준 통일 2026-12-07 (`user-decision-20261207-period-gold-criterion.md`) — period 는 문구 존재·값 일치로 판정
- pgrep 대기 자기 일치 교착 (`pgrep-wait-self-match-deadlock.md`) — 12-07 병합 체인 셋이 6시간 서로를 기다림, 직렬은 한 스크립트 for 루프로
- 문서 작업 전체 시험 항목 제거 상시 승인 (`doc-only-report-fullsuite-removal-standing.md`) — 게이트 6 건수 불일치 시 묻지 않고 그 항목만 제거
- 동치 행 일반 키 2026-12-13 (`user-decision-20261213-equivalent-rows-general-key.md`) — 2억 미만 동치 7건 ATTACH_01 + 두 행 동치 근거
- 단일 배치 대기로 worker_done 누락 (`worker-done-missed-by-single-delivery-wait.md`) — 깨어날 때마다 활성 Task 전부를 sqlite 로 대조, 시각 조건 금지(12-13 두 건 1시간 누락)
- 워커 질문 답 전 사용자 결정 확인 (`check-user-decisions-before-answering-workers.md`) — 12-14 동치 행 결정과 반대로 답해 EQUIV 로 정정
- 남은 3건 결정 2026-12-15 (`user-decision-20261215-last3-keys.md`) — 대전·양재 001 키 부여, 울산 동구 원문 미지목 확정으로 분모 제외
- JS 병합 후 강력 새로고침 (`browser-hard-reload-after-js-merge.md`) — 열린 탭은 no-cache 여도 옛 스크립트(12-14)
- 긴 실행 작업은 워커에게 (`delegate-long-ops-to-workers.md`) — 수집·재추출·재판정·재측정은 빌더 과업, 코디네이터는 조율·병합만(12-15 토큰 지적)

### 3.4 데이터 (16건)

- 검증 루프 적용·워커 2026-12-19 (`user-decision-20261219-verification-loop-and-free-workers.md`) — A3·A5 확장, B1~B3, 게이트 기준·HWP 승인, 현행 빌더 openrouter deepseek-1214·리뷰어 openrouter gpt-6-luna(크레딧)
- Servc 모델 작업 상태 2026-08-09 (`servc-model-work-state-20260806.md`) — 사전 순위 축 소진
- KB 커버리지 작업 상태 2026-08-07 (`kb-coverage-work-state-20260807.md`) — 50만 건 확대 완료·병합(top-5 98.0%)
- 서빙 메타데이터 브랜치 전환 위험 (`serving-metadata-branch-switch-hazard.md`) — metadata.json은 Git 추적
- Level 1 게이트는 mypy 플래그 필수 (`level1-gate-needs-mypy-verify-flag.md`) — --tests 만 주면 backend_mypy 미충족
- 웹 피드백 병합 후 코디네이터 과업 2026-10-06 (`web-feedback-post-merge-tasks-20261006.md`) — 1~8 완료
- 리뷰 pass 도 근거란을 읽을 것 (`review-pass-read-evidence-text.md`) — 2026-10-18 리뷰어가 pass 로 두고 근거란에 교차표 오류를 적음
- 워커 직접 집계 스크립트가 운영 Redis 오염 (`worker-adhoc-scripts-pollute-shared-redis.md`) — 2026-10-26 SQLite 픽스처 uv run python -c 가 rag:* 캐시에 소형 값을 남겨 운영 답 9·1…
- 워크트리당 대기 런처는 하나 (`one-launcher-per-worktree.md`) — 2026-11-13 런처 둘이면 옛 터미널이 preamble 을 가져가 실제 워커를 닫음
- 사용자 결정 2026-11-22 챗봇 업종어 (`user-decisions-20261122-chatbot-industry-term.md`) — 업종어는 공고명 키워드 조건+미적용 안내(A+D)
- opencode Go 빌더 Dispatch 경로 2026-12-02 (`opencode-go-builder-dispatch-path-20261202.md`) — taskctl 감독 경로 막힘 2곳
- 회수 워크트리 .cache·원문 유실 (`worktree-cache-lost-on-release-20261203.md`) — 12-03 두 번, 12-14 data/sources 원문 22건. rm 전 rsync
- ClinePass 워커 도입 2026-12-13 (`clinepass-worker-setup-20261213.md`) — 빌더 cline deepseek-v4.1-flash-1017·리뷰어 glm-5.3-flash(12-13 결정), 임시 launch_cline.sh
- Cline worker_done 신원 혼선 (`cline-worker-done-identity-mixup.md`) — 12-14 다른 Cline 워커 터미널로 식별돼 거부, task-update 로 수동 완료
- 낙찰 API 7일 상한 2026-12-15 (`g2b-result-api-7day-limit-20261215.md`) — 15일 구간이 [07] 로 실패해 11-18 이후 낙찰 적재 정지, 알림·감시 공백
- 10가지 원칙은 프로젝트 전체 원칙 (`ten-principles-apply-to-whole-project.md`) — 판정엔진만이 아니라 백엔드·ML·RAG·프런트·CI·운영 전부에 적용(12-16 지시)

### 3.5 운영 사고 (26건)

- 4개 업종 원문 매핑 상시 목표 (`core4-source-mapping-goal.md`) — 키 커버리지 100% 기준, 12-15 최신 분모 94.56%(2,102/2,223), 다음은 handoff_20261215_close.md 4절
- Antigravity 워커 감시 (`antigravity-worker-supervision.md`) — 멈추는 세 지점과 해제법
- 배경 감시는 정체 시 종료해야 한다 (`background-watcher-must-exit-on-stall.md`) — 경보를 로그에만 적으면 도달하지 않음
- Out of credits 는 신호가 아니다 (`antigravity-out-of-credits-is-not-a-signal.md`) — Google AI Pro 라 크레딧 0이어도 동작
- main 병합은 Level 1 strict 증거 필수 (`main-merge-needs-level1-strict-evidence.md`) — 2026-09-25 훅 도입
- coordinator-capsule 덮어쓰기 없음·MERGE_HEAD 잔류 (`coordinator-capsule-no-overwrite-and-stale-merge-head.md`) — 2026-10-06 같은 slug 재생성은 무시되고 훅 거부 뒤 병합이 조용히 안 됨
- 운영 DB 마이그레이션은 리뷰 뒤 적용 (`db-migration-apply-after-review.md`) — 승인 없으면 Modify Shared Resources
- 코디네이터 보고는 한국어 (`coordinator-reports-must-be-korean.md`) — 2026-10-17 긴 세션 중반부터 영문 보고로 흘러 지적받음
- question 은 회수 신호가 아니다 (`question-message-must-not-trigger-release.md`) — 2026-10-25 소진·회수를 한 명령에 묶어 질문 중인 빌더 터미널을 닫음
- Windows CI 경로 구분자 (`windows-ci-path-separator-in-tests.md`) — 2026-11-11 str(Path) 비교 시험이 Windows CI 에서만 실패
- pytest 가 운영 schedule_run_log 오염 (`pytest-pollutes-schedule-run-log.md`) — 2026-11-13 965행 중 962행이 호스트 pytest 행
- 사용자 결정 2026-11-15 공고 명시 조달청 기준 (`user-decisions-20261115-stated-pps.md`) — sucsfbidMthdAppStd 조달청 명시 시 지역 규칙 부재면 조달청 산식(통합특별시·대구·충남)
- agy Claude 모델 id (`agy-claude-model-id.md`) — claude-sonnet-5 는 조용히 Gemini 로 뜬다
- 입찰 중 집계의 취소공고 (`cancelled-notices-in-open-counts.md`) — 최신 차수 필터는 번호 단위라 취소 번호가 남음
- 사용자 결정 2026-11-25 추천가 (`user-decisions-20261125-bid-recommendation.md`) — 보완 투찰률 중심
- 정본 스킬 영수증은 코디네이터 간 공유 (`skill-receipt-shared-between-coordinators.md`) — pi /orca-start 가 Claude 영수증을 무효화
- opencode MCP 컨테이너 잔류 (`opencode-mcp-containers-leak.md`) — 워커마다 mcp/fetch·filesystem 한 쌍
- opencode 상주 서비스 신원 누출 (`opencode-shared-service-identity-leak.md`) — 11-29 신원 섞임 근본 원인
- 워커 풀 자동 충원 (`keep-worker-pool-full-without-prompting.md`) — 12-03 지시
- 코파일럿 요금 크레딧 우선 2026-12-03 (`user-decisions-20261203-copilot-credit-first.md`) — 12-04 deep_report 무료 유지 결정(차감 미발생)
- 판정 엔진 무인 운용 결정 2026-12-05 (`user-decision-20261205-judge-engine-autonomous.md`) — 게이트 통과 시 자동 적재·병합, 드리프트 시 자동 조사·수정, 롤백 없음, 판정 엔진만
- 선행 결과 전 워커 금지 (`no-workers-before-prerequisite-results.md`) — 12-07 표본 실측 전에 pi 워커 3대를 돌려 토큰 낭비 지적, 목표 변경 시 진행 워커 점검
- 진도 개선 결정 2026-12-13 (`user-decision-20261213-throughput-fixes.md`) — 보고 자체 검증·넓은 범위·원칙 선확정·잔여 순, 규칙 파일 지역별 분할 승인
- DB 추정가격 구간 폴백 2026-12-14 (`user-decision-20261214-db-estimated-price-band.md`) — 공고문 금액 부재 시 presmptPrce, 신규 키 2건
- 주택관리공단·공항공사 규칙 결정 2026-12-14 (`user-decision-20261214-housing-kac-rules.md`) — 주택관리공단 최고점자 유형 신설(A안), 공항공사 지침 777호 등록
- 종료 전 병합 시간 역산 (`end-of-day-merge-time-budget.md`) — 병합 1건 약 10분 직렬, 인수인계는 마지막 브랜치에 묶기(12-14)

---

## 4. 새 MEMORY.md 골격(예시)

```markdown
# 세션 메모리 색인

## 1. 워커 운용

- 항목 제목 (`파일.md`) — 요약

## 2. 게이트

- 항목 제목 (`파일.md`) — 요약

## 3. 판정 엔진 결정

- 항목 제목 (`파일.md`) — 요약

## 4. 데이터

- 항목 제목 (`파일.md`) — 요약

## 5. 운영 사고

- 항목 제목 (`파일.md`) — 요약
```

---

## 5. 적용 절차(코디네이터 승인 뒤)

1. 사용자 승인을 받는다. 이 문서 작성 시점에 메모리 파일은 변경하지 않았다.
2. 현행 `MEMORY.md` 를 같은 디렉터리에 `MEMORY.md.bak-20261216` 로 복사한다.
3. 3장의 다섯 목록을 그대로 이어 붙여 `MEMORY.md` 를 재작성한다. 개별 `*.md` 파일은 수정하지 않는다.
4. 링크 대상 파일이 모두 존재하는지 확인한다(210개 파일, 중복·누락 0건).
5. 되돌리기: `MEMORY.md.bak-20261216` 을 `MEMORY.md` 로 되돌린다.
