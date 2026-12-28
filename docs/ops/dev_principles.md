# 개발 원칙 10가지와 저장소 적용 대응표 (dev_principles)

> **작성일**: 2026-12-16
> **수정일**: 2026-12-28
> **버전**: v1.2.0
> **범위**: 백엔드 API, ML 학습·서빙, RAG 챗봇, React 프런트, Docker·CI, 운영·데이터 수집, Orca 조율
> **산업 범위**: other(사용자 승인 2026-12-16: 개발 원칙 10가지 프로젝트 전체 적용)
> **정본 관계**: 본 문서는 개발 원칙의 상세 해설과 대응표 정본입니다. 짧은 요약은 [`AGENTS.md`](../../AGENTS.md) 10장에 있고, 충돌 시 AGENTS.md 규칙이 우선합니다.
> **확인 기준**: 아래 표의 경로와 게이트 이름은 2026-12-16 이 작업 트리에서 실재를 확인한 것만 적었습니다. 확인하지 않은 장치는 적지 않았습니다. 2026-12-27 에 빈틈 칸을 다시 대조해 이미 만든 장치를 반영했습니다.

---

## 1. 원칙 10가지

Claude Code 를 포함한 AI 코딩 에이전트를 운용하며 얻은 원칙입니다. 이 저장소는 1인 작업 + Orca 다중 워커 조율 구조이므로 각 원칙이 특정 영역에 더 강하게 걸립니다.

| # | 원칙 | 저장소에서의 의미 | 주 강제 영역 |
| --- | --- | --- | --- |
| 1 | 큰 일을 통째로 맡기고 목표·우선순위를 문단으로 적기 | Task Capsule 의 `objective`·`required_change`·`ground_truth` 를 문단으로 채워 워커가 산출물 단위로 판단하게 한다 | Orca 조율 |
| 2 | 조율자 하나가 나머지를 돌리고 사람 호출 조건을 지침에 적기 | 코디네이터 1대 + 빌더/리뷰어 Dispatch, 사람 호출은 `escalate_when` 으로만 | Orca 조율, 운영 |
| 3 | 스스로 검증할 수 있는 앱 (시드 고정, 시드 DB, 테스트 사용자, 화면 직행 링크, verify 스킬) | 에이전트가 사람 개입 없이 화면과 API 를 확인할 수 있어야 한다 | 프런트, 백엔드, Docker·CI |
| 4 | 측정 가능한 목표·증거 출력·바뀌면 안 되는 것 지정 (시험은 에이전트가 못 고치게) | 완료 기준을 숫자와 명령으로 적고, 기존 시험 단언은 보호한다 | 전 영역, Orca 조율 |
| 5 | 취향 문제는 직접 써보는 아티팩트로 결정 | UI·문서 형식은 스크린샷·시안·실물로 비교하고 말로 다투지 않는다 | 프런트, 문서 |
| 6 | 맥락 없는 리뷰어가 반박, 리뷰 3라운드 초과면 접근 재검토 | 리뷰어 Capsule 을 별도 Dispatch 하고 반려 3회면 설계를 되돌아본다 | Orca 조율, ML |
| 7 | 상태 머신은 TLA+, 성질은 Lean, 부담되면 속성 기반 시험 | 형태가 무거우면 성질을 시험으로 고정한다(수집 구간 분할·재시도가 그 예) | 운영, ML |
| 8 | 완료 기준이 서면 CI·무인 실행에 넘기고 필수 검사는 CI, 비밀 키는 최소 | 사람이 매번 손으로 하던 확인을 CI 잡·게이트로 옮긴다 | Docker·CI, 운영 |
| 9 | 압축 뒤에도 이어지게 목표·결정 이유·실패한 시도·다음 할 일 기록 | 인수인계 문서·Capsule `ground_truth`·`docs/ops` 런북으로 남긴다 | Orca 조율, 운영 |
| 10 | 같은 문제 두 번이면 린트·게이트로, 반복 프롬프트는 예약 작업으로 | 반복 장애·반복 지시는 사람 기억이 아니라 기계 검사와 스케줄로 옮긴다 | 전 영역 |

---

## 2. 영역별 대응표

각 영역에서 원칙이 실제로 어디에 걸려 있는지, 무엇이 비어 있는지 정리했습니다. **개선 과업 id** 는 이미 Orca Task 로 등록된 것(7장)과 본 문서와 함께 작성한 Intent 초안(8장)을 가리킵니다.

| 영역 | 관련 원칙 | 현재 강제 장치 (확인한 경로·게이트) | 빈틈 | 개선 과업 id |
| --- | --- | --- | --- | --- |
| 백엔드 API (FastAPI) | 3, 4, 8 | `make lint`(ruff), `make typecheck`(mypy src), `make security`(bandit), `make dup-check`; `Makefile:205` `make check-tests` 의 `--cov-fail-under=80`; CI `cross-platform-test`(SQLite in-memory), `pytest-warning-budget`; `scripts/validate_commit_message.py`; DB 읽기는 `scripts/db_readonly_query.py` + `tests/test_db_readonly_query.py` | MySQL 방언은 `tests/test_mysql_dialect_gate_20261216.py` 가 컴파일로, 콜레이션은 `tests/mysql_real/` 이 실제 MySQL 로 본다. 남은 것: OpenAPI 는 경로·오퍼레이션 수만 고정하고(`tests/test_perf_unit_gate.py`) 응답 스키마는 고정하지 않음. P95 는 러너 편차 때문에 CI 에 두지 않고 `docs/ops/latency_gate_protocol.md` 절차로 잰다 | `mysql_dialect_gate_20261216` |
| ML 학습·서빙 | 4, 6, 7 | 특징 단일 공급원 `src/ml/features.py`, 계약 시험 `tests/test_serving_feature_parity.py`·`tests/test_feature_map_single_build.py`, 값 대조 `scripts/audit_feature_parity_values.py`(수동); 학습 시드·특징 게이트 시험 `tests/test_ml_seed_feature_gate_20261216.py`(`ModelTrainer.train_and_register` 의 `seed`, 기본 42) + 저장소 검사 `scripts/check_feature_single_source.py`(허용 목록 사유 명시, `docs/ops/ml_seed_feature_gate_20261216.md`); 승격 `src/ml/promotion.py` + `docs/ops/model_promotion_runbook.md`; 드리프트 `src/ml/monitoring.py` + `docs/ops/psi_drift_monitoring.md` | 시드 재현성 시험은 합성 소형 데이터 기준이며 운영 자산 전체 재현성 실측은 별도 | `ml_seed_feature_gate_20261216` |
| RAG 챗봇 (하이브리드) | 4, 5, 6 | 가드 시험 `tests/test_rag_injection_guard.py`, `tests/test_rag_leak_guard.py`, `tests/test_rag_singleflight.py`, `tests/test_rag_lexical_channel.py` 등; 정답·측정기 동시 수정 차단 `scripts/check_chat_gold_measurer_split.py`(+`tests/test_chat_gold_measurer_split.py`); fixture 무결성 `scripts/validate_llm_quality_fixture.py`(`data/eval/llm_quality_fixture_v2.json`); 실측 `scripts/measure_llm_quality.py`(=`--fixture` 필수), `scripts/measure_chat_user_questions.py`(실행 시점 DB 정답 대조), `scripts/measure_kb_retrieval.py` | `make rag-regression` 이 표준 진입점이다(`docs/ops/rag_regression_command.md`). 남은 것: 실측은 스택과 Ollama 가 필요해 CI 가 아니라 사람이 실행한다 | `rag_regression_command_20261216` |
| React 프런트 | 3, 5 | `frontend/package.json` scripts(`lint`·`test`·`build`), `make frontend-check`, CI `lint-and-validate` 의 Frontend Lint·Type Check·Tests·Build, Tailwind 재현성 검사; 브라우저 E2E `tests/e2e/` + CI `e2e-browser-test`, `docs/ops/e2e_browser_testing.md` | `frontend-verify` 스킬과 `docs/ops/frontend_verify_env.md` 가 시드·직행 링크·증거 절차를 정하고, 화면 변경 병합은 E2E 증거 트리가 일치해야 한다. 남은 것: 화면 증거 칸이 하나라 병합 직전에 다시 기록해야 한다 | `frontend_verify_env_20261216` |
| Docker·CI | 3, 8 | `docker-compose.yml`, `docker-compose.prod.yml`, `tests/test_prod_compose_topology.py`, `tests/test_worker_compose.py`, `tests/test_dev_compose_loopback_ports.py`; `make lint-workflows`(actionlint); CI `supply-chain`(gitleaks·Trivy·SBOM·`scripts/check_vulnerability_allowlist.py`), `docker-build`; 런북 `docs/ops/production_compose_runbook.md` | 스택 기동 후 헬스·스모크 확인은 `web-platform-launch` 스킬의 수동 절차이고, 기동 실패 원인 요약을 남기는 자동 게이트가 없다 | `ops_watch_gate_20261216` |
| 운영·데이터 수집 | 7, 8, 10 | 나라장터 7일 상한 `src/app/services/api_collector.py:91`(`RANGE_DAYS = 7`)과 `[07]` 절반 분할(`api_collector.py:592`); 낙찰 적재 정체 감시 `src/tasks/coverage_tasks.py`(`RESULT_COLLECTION_STALE_DAYS` 기본 3, `src/app/core/config.py:51`)와 `src/tasks/notifier.py`; 수집 공백 알림 `COLLECTION_GAP_ALERT_HOURS = 72`(`src/tasks/scheduled_tasks.py:97`); 점검 스크립트 `scripts/audit_result_missing.py`, `scripts/check_mysql_stats_freshness.py`; 문서 `docs/ops/scheduling.md`, `docs/ops/alerting.md`, `docs/ops/result_collection_range_20261215.md` | 실패·취소 알림(`notify_schedule_catchup_failure`)과 7일 초과 요청 거부(`ensure_range_within_limit`)를 넣었고 `tests/test_ops_watch_gate_20261216.py` 가 고정한다. 남은 것: 수집 상태 전이는 명세로 고정하지 않음 | `ops_watch_gate_20261216` |
| Orca 조율 | 1, 2, 4, 6, 9 | `scripts/orca_taskctl.py`(expand·dispatch), `scripts/orca_level1_gate.py` 게이트 1~12(변경 파일·범위·테스트·규칙·리뷰·`worker_done` 보고·gitignore·커밋 메시지·lockfile·명령 실재성·실패→통과 증명·리뷰 회차 상한), `scripts/premerge_full_suite_gate.py`, `scripts/orca_worker_done_guard.py`, `scripts/orca_forbidden_artifacts.py`, `scripts/measurement_quiet_guard.py`, `scripts/validate_agent_rules.py`, `docs/ops/orca_task_capsule_v2.md`, `docs/ops/multi_agent_setup.md` | 기존 시험 단언 삭제는 pre-commit 훅(`scripts/orca_scope_guard.py`)이 막고, 세션 기록 초안은 `scripts/session_notes.py` 가 만든다. 시험이 사라지거나 건너뛰어진 것은 CI 가 실행 기록 비교(`scripts/test_outcome_compare.py`)로 막는다. **남은 것: `scripts/test_integrity_check.py` 는 CI 와 Level 1 게이트 어디에도 연결되어 있지 않아, `--no-verify` 로 커밋한 단언 약화는 막지 못한다** | `improve_test_guard`(task_0d300ff8878c), `improve_session_notes`(task_f58fe6d38d8d) |

---

## 3. 원칙별 대응 요약

| 원칙 | 대표 강제 장치 | 남은 빈틈 |
| --- | --- | --- |
| 1 통째로 맡기기 | Capsule `objective`·`required_change`, `scripts/orca_taskctl.py expand` | 목표 분해 품질은 기계로 못 재고 리뷰 1라운드에 의존 |
| 2 조율자 하나 | `docs/ops/multi_agent_setup.md` 4장 규칙, `scripts/orca_level1_gate.py` 게이트 5·6 | 감시 도구(`scripts/orca_worker_watch.py`) 판정 기준이 문서와 도구에 나뉘어 있음 |
| 3 스스로 검증하는 앱 | `make check-all`, `tests/e2e/`, `scripts/seed_demo_member.py`, `web-platform-launch`·`frontend-verify` 스킬 | 화면 증거 칸이 하나뿐 |
| 4 측정 가능한 목표와 증거 | Capsule `verification_commands` + 게이트 3, `--cov-fail-under=80`, `docs/context/CURRENT_STATE.md` 판정 원장 | 시험 단언 약화 보호가 훅에만 있고 CI 에 없음(2장 Orca 조율 행, 시험 소실은 CI 실행 기록 비교가 막음). RAG 실측과 P95 는 사람이 실행 |
| 5 아티팩트로 취향 결정 | `frontend/` Vite 프리뷰, `docs/ops/*` 표·Mermaid, e2e 스크린샷 | 스크린샷 산출물의 고정 경로·비교 기준 없음 |
| 6 맥락 없는 리뷰어 | 리뷰어 Dispatch(`scripts/orca_run_reviewer.py`), 리뷰 Capsule `review_checklist`, 게이트 12(리뷰 3회차 상한, 초과 발급 거부) | 상한에 닿기 전 원인 분석은 코디네이터 판단에 의존 |
| 7 상태 머신·속성 기반 시험 | `src/app/services/api_collector.py` 구간 분할 재시도와 `tests/test_result_range_fix_20261215.py`, `tests/test_schedule_catchup.py` | 수집 상태 전이를 명세로 고정하지 않음 |
| 8 CI·무인 실행, 비밀 키 최소 | CI `supply-chain`·`g1-schema-signature`·`mysql-ngram-integration`, `scripts/check_vulnerability_allowlist.py`, `docs/ops/secret_rotation_runbook.md` | 측정·회귀 명령이 CI 밖(RAG·ML), 개발 스택 기동 뒤 확인은 스킬 절차 |
| 9 압축 뒤에도 이어지는 기록 | Capsule `ground_truth`, `docs/ops/*` 런북, `docs/handoff/`, `docs/context/CURRENT_STATE.md` | `scripts/session_notes.py` 초안의 결정 이유 칸은 사람이 채움 |
| 10 반복은 게이트·예약 작업으로 | `scripts/orca_level1_gate.py`, `scripts/premerge_full_suite_gate.py`, `src/tasks/worker.py` cron, `docs/ops/scheduling.md` | 7일 상한과 야간 수집 실패는 닫음. 새 반복 장애는 두 번째에 게이트로 옮긴다 |

---

## 4. 2026-12-16 에 등록한 개선 과업

| Task id | 이름 | 내용 |
| --- | --- | --- |
| `task_596dadf9d163` | `orca-ops-hardening` | 조율 도구 3건 보강 |
| `task_264490c28518` | `improve_automation` | 수작업 절차 자동화 |
| `task_0d300ff8878c` | `improve_test_guard` | 기존 시험 단언 수정 차단 게이트, 일일 판정 커버리지 기록 |
| `task_0c1733ae99f3` | `improve_judge_verify` | judge_verify 단일 검증 경로 |
| `task_f58fe6d38d8d` | `improve_session_notes` | 완료 세션 NOTES 생성기 |

---

## 5. 2026-12-16 개선 과업 초안 5건 (이후 구현됨)

Intent 초안은 `.orca/evidence/dev_principles/intents/` 에 있고, `python3 scripts/orca_taskctl.py expand --intent <파일> --out <경로>` 로 확장 검증을 통과했습니다. 작성 당시에는 Task 를 만들지 않았고, 이후 다섯 건 모두 구현되어 2장 표에 반영했습니다.

| Intent 파일 | 영역 | 목표 | report_path |
| --- | --- | --- | --- |
| `ops_watch_gate_20261216.yaml` | 운영·데이터 수집, Docker·CI | 반복 운영 장애를 게이트·알림으로 닫는다: 7일 상한 초과 요청 차단, 낙찰 적재 정체·야간 `schedule_catchup` 실패 알림, 기동 스모크 요약 | `.orca/reports/ops_watch_gate_20261216.json` |
| `mysql_dialect_gate_20261216.yaml` | 백엔드 API, Docker·CI | SQLite 시험이 못 잡는 MySQL 방언·콜레이션 결함을 운영 DB 쓰기 없이 상시 검사한다 | `.orca/reports/mysql_dialect_gate_20261216.json` |
| `frontend_verify_env_20261216.yaml` | React 프런트 | 시드 데이터·테스트 사용자·화면 직행 링크·verify 스킬로 프런트 자체 검증 환경을 만든다 | `.orca/reports/frontend_verify_env_20261216.json` |
| `rag_regression_command_20261216.yaml` | RAG 챗봇 | 기존 평가 세트를 재사용하는 실사용 질문 회귀 명령을 만들고 채점기·정답 동시 수정을 막는다 | `.orca/reports/rag_regression_command_20261216.json` |
| `ml_seed_feature_gate_20261216.yaml` | ML 학습·서빙 | 학습 시드 고정과 `src/ml/features.py` 외 특징 생성 금지를 시험·검사로 강제한다 | `.orca/reports/ml_seed_feature_gate_20261216.json` |

---

## 6. 원칙을 새 장치로 굳힐 때의 규칙

1. 문서 조항만으로 끝내지 않습니다. 원칙 10 에 따라 두 번째 반복부터는 린트·게이트·예약 작업으로 옮깁니다.
2. 새 게이트는 `scripts/orca_level1_gate.py` 의 기존 게이트 구조를 따르고 `--strict` 에서 실패로 판정합니다.
3. 새 시험은 `tests/` 에 두고, 기준 코드에서 단언 실패하는 것을 게이트 11 로 증명합니다.
4. 운영 DB 는 읽기만 합니다. 쓰기 검증이 필요하면 시드 DB·모의 객체로 대체합니다.
5. 확인하지 않은 파일 경로나 게이트 이름을 강제 장치로 적지 않습니다. 이 문서의 표가 그 기준의 예입니다.
6. 새 장치를 넣을 때 본 문서의 대응표와 AGENTS.md 10장을 같은 커밋에서 갱신합니다.
7. 결함을 앞 단계 검사로 옮기는 기준은 위험도로 나눕니다. 고위험 변경의 차단 결함은 첫 번째부터, 그 밖의 결함은 두 번째부터 검사로 옮깁니다. 옮길 곳은 타입과 lint, 그다음 CI 에 연결된 시험, 마지막이 규칙 문장 순입니다. 새 검사는 수정 없이 실패하는 것을 게이트 11 로 증명하고, 검사가 대신하게 된 규칙 문장은 지우되 `scripts/validate_agent_rules.py` 가 요구하는 핵심 문구는 남깁니다. 이번 위험 등급 정책이 실제 저장소에 없는 경로를 가리킨 누락을 시험으로 옮긴 것이 그 예입니다(사용자 승인 2026-12-28).

---

## 7. 큰 일을 맡기는 12가지 팁과 우리 판정 (2026-12-27)

Addy Osmani 의 "Claude Code 에 더 큰 일을 맡기는 법"과 Claude Code 공식 문서를 저장소와 대조하고 사용자 승인을 받아 정한 판정입니다.

| # | 팁 | 판정 | 우리 방식 |
| --- | --- | --- | --- |
| 1 | 앱 실행과 시험 방법을 가르친다 | 유지 | `web-platform-launch`, `frontend-verify` 스킬 |
| 2 | 문제를 통째로 맡기고 자료를 준다 | 유지 | Capsule 의 `ground_truth` 에 자료 경로를 적는다 |
| 3 | 결과와 수치, 바뀌면 안 되는 것을 적는다 | 보강 | 지시마다 완료 판정과 **반례**(하면 안 되는 결과)를 적는다. 독소조항 v6 은 반례가 빠져 두 번 불합격했다 |
| 4 | 큰일 전에 인터뷰한다 | 부분 도입 | 설계가 바뀌는 큰 작업만, 결과를 바꾸는 질문을 추천안과 함께 묻고 답을 지시에 적는다 |
| 5 | 두 번째 에이전트가 반박한다 | 유지 | 다른 계열 모델 리뷰어. 지시문에 코디네이터 의견을 넣지 않는다 |
| 6 | Stop 훅으로 끝을 막는다 | 보류 | 병합 게이트가 같은 일을 하고, 워커를 기다리는 코디네이터 턴까지 막는다 |
| 7 | 두 번 고쳐 주면 규칙으로 적는다 | 유지, 정리 추가 | 기억 목록은 시작할 때 200줄 또는 25KB 까지만 읽히므로 그 아래로 둔다 |
| 8 | 자동 모드 규칙을 적는다 | 보강 | 정답 자료(`data/gold/`)와 Docker 볼륨 삭제는 자동 모드 규칙과 권한 확인 규칙을 함께 건다. 자동 모드는 저장소 안 파일 수정을 대개 규칙과 대조하지 않는다 |
| 9 | 클라우드 세션으로 보낸다 | 제한 | 로컬 DB·모델·Orca 가 없으므로 문서 같은 독립 작업만 |
| 10 | 반복 작업을 예약한다 | 유지 | 일일 수집·판정, 주간 재학습, 자동 병합이 이미 예약되어 있다 |
| 11 | `/ship` 으로 마무리한다 | 쓰지 않음 | 공개 저장소에서는 커밋하지 않고 PR 방식이다 |
| 12 | 검토할 것을 먼저 정한다 | 도입 | 완료 보고는 되돌리기 어려운 변경, 검증한 것과 안 한 것, 스스로 내린 결정부터 적는다 |

`/goal` 은 별도 모델이 대화에 나온 내용만으로 끝났는지 판정합니다. 쓸 때는 시험 결과를 출력하게 하고 "20번 안에 중단" 같은 상한을 함께 적습니다.
