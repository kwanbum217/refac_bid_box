# 개발 원칙 10가지와 저장소 적용 대응표 (dev_principles)

> **작성일**: 2026-12-16
> **버전**: v1.0.0
> **범위**: 백엔드 API, ML 학습·서빙, RAG 챗봇, React 프런트, Docker·CI, 운영·데이터 수집, Orca 조율
> **산업 범위**: other(사용자 승인 2026-12-16: 개발 원칙 10가지 프로젝트 전체 적용)
> **정본 관계**: 본 문서는 개발 원칙의 상세 해설과 대응표 정본입니다. 짧은 요약은 [`AGENTS.md`](../../AGENTS.md) 10장에 있고, 충돌 시 AGENTS.md 규칙이 우선합니다.
> **확인 기준**: 아래 표의 경로와 게이트 이름은 2026-12-16 이 작업 트리에서 실재를 확인한 것만 적었습니다. 확인하지 않은 장치는 적지 않았습니다.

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
| 백엔드 API (FastAPI) | 3, 4, 8 | `make lint`(ruff), `make typecheck`(mypy src), `make security`(bandit), `make dup-check`; `Makefile:205` `make check-tests` 의 `--cov-fail-under=80`; CI `cross-platform-test`(SQLite in-memory), `pytest-warning-budget`; `scripts/validate_commit_message.py`; DB 읽기는 `scripts/db_readonly_query.py` + `tests/test_db_readonly_query.py` | 기본 시험이 SQLite 라 MySQL 방언·콜레이션이 잡히지 않음(아래 ML/운영 영역과 같은 뿌리). OpenAPI 응답 스키마를 고정하는 계약 시험 없음. P95 레이턴시 자동 게이트 없이 벤치마크 문서로만 관리 | `mysql_dialect_gate_20261216` |
| ML 학습·서빙 | 4, 6, 7 | 특징 단일 공급원 `src/ml/features.py`, 계약 시험 `tests/test_serving_feature_parity.py`·`tests/test_feature_map_single_build.py`, 값 대조 `scripts/audit_feature_parity_values.py`(수동); 승격 `src/ml/promotion.py` + `docs/ops/model_promotion_runbook.md`; 드리프트 `src/ml/monitoring.py` + `docs/ops/psi_drift_monitoring.md` | 학습 시드가 `src/ml/training_config.py:51`·`src/ml/trainer.py:167` 에 42 로 박혀 있으나 재현성을 단언하는 시험·게이트가 없음. `scripts/eval_servc_flag_features.py:12`, `scripts/compare_servc_inst_fallback_paired.py:15`, `scripts/diagnose_serving_vs_holdout_model.py:106` 처럼 실험 스크립트가 특징을 직접 붙이는 경로가 남아 있고 이를 막는 검사가 없음 | `ml_seed_feature_gate_20261216` |
| RAG 챗봇 (하이브리드) | 4, 5, 6 | 가드 시험 `tests/test_rag_injection_guard.py`, `tests/test_rag_leak_guard.py`, `tests/test_rag_singleflight.py`, `tests/test_rag_lexical_channel.py` 등; 정답·측정기 동시 수정 차단 `scripts/check_chat_gold_measurer_split.py`(+`tests/test_chat_gold_measurer_split.py`); fixture 무결성 `scripts/validate_llm_quality_fixture.py`(`data/eval/llm_quality_fixture_v2.json`); 실측 `scripts/measure_llm_quality.py`(=`--fixture` 필수), `scripts/measure_chat_user_questions.py`(실행 시점 DB 정답 대조), `scripts/measure_kb_retrieval.py` | 위 측정기는 Makefile 타깃과 CI 잡에 없어 `.agents/skills/platform-health-checklist/SKILL.md` 표를 사람이 보고 수동 실행한다. 실사용 질문 회귀를 한 명령으로 도는 표준 진입점이 없다 | `rag_regression_command_20261216` |
| React 프런트 | 3, 5 | `frontend/package.json` scripts(`lint`·`test`·`build`), `make frontend-check`, CI `lint-and-validate` 의 Frontend Lint·Type Check·Tests·Build, Tailwind 재현성 검사; 브라우저 E2E `tests/e2e/` + CI `e2e-browser-test`, `docs/ops/e2e_browser_testing.md` | 검증용 시드 데이터·테스트 사용자는 `scripts/seed_demo_member.py` 하나뿐이고 표준 절차 문서가 없다. 화면 직행 링크 목록과 verify 스킬이 없어 에이전트가 매번 라우트를 스스로 찾는다 | `frontend_verify_env_20261216` |
| Docker·CI | 3, 8 | `docker-compose.yml`, `docker-compose.prod.yml`, `tests/test_prod_compose_topology.py`, `tests/test_worker_compose.py`, `tests/test_dev_compose_loopback_ports.py`; `make lint-workflows`(actionlint); CI `supply-chain`(gitleaks·Trivy·SBOM·`scripts/check_vulnerability_allowlist.py`), `docker-build`; 런북 `docs/ops/production_compose_runbook.md` | 스택 기동 후 헬스·스모크 확인은 `web-platform-launch` 스킬의 수동 절차이고, 기동 실패 원인 요약을 남기는 자동 게이트가 없다 | `ops_watch_gate_20261216` |
| 운영·데이터 수집 | 7, 8, 10 | 나라장터 7일 상한 `src/app/services/api_collector.py:91`(`RANGE_DAYS = 7`)과 `[07]` 절반 분할(`api_collector.py:592`); 낙찰 적재 정체 감시 `src/tasks/coverage_tasks.py`(`RESULT_COLLECTION_STALE_DAYS` 기본 3, `src/app/core/config.py:51`)와 `src/tasks/notifier.py`; 수집 공백 알림 `COLLECTION_GAP_ALERT_HOURS = 72`(`src/tasks/scheduled_tasks.py:97`); 점검 스크립트 `scripts/audit_result_missing.py`, `scripts/check_mysql_stats_freshness.py`; 문서 `docs/ops/scheduling.md`, `docs/ops/alerting.md`, `docs/ops/result_collection_range_20261215.md` | `schedule_catchup` 은 실패를 원장(`record_catchup_attempt`)에만 남기고 알림을 보내지 않는다(`src/tasks/scheduled_tasks.py:3133-3268`). 7일 상한은 `RANGE_DAYS` 상수와 분할 시험에만 기대고, 새 수집 경로가 상한을 넘겨도 막는 검사가 없다 | `ops_watch_gate_20261216` |
| Orca 조율 | 1, 2, 4, 6, 9 | `scripts/orca_taskctl.py`(expand·dispatch), `scripts/orca_level1_gate.py` 게이트 1~11(변경 파일·범위·테스트·규칙·리뷰·`worker_done` 보고·gitignore·커밋 메시지·lockfile·명령 실재성·실패→통과 증명), `scripts/premerge_full_suite_gate.py`, `scripts/orca_worker_done_guard.py`, `scripts/orca_forbidden_artifacts.py`, `scripts/measurement_quiet_guard.py`, `scripts/validate_agent_rules.py`, `docs/ops/orca_task_capsule_v2.md`, `docs/ops/multi_agent_setup.md` | 기존 시험 단언을 빌더가 지우는 것을 막는 장치가 없다(게이트 11 은 새 시험이 실패→통과하는지만 본다). 완료 세션의 NOTES 생성이 수작업이다 | `improve_test_guard`(task_0d300ff8878c), `improve_session_notes`(task_f58fe6d38d8d) |

---

## 3. 원칙별 대응 요약

| 원칙 | 대표 강제 장치 | 남은 빈틈 |
| --- | --- | --- |
| 1 통째로 맡기기 | Capsule `objective`·`required_change`, `scripts/orca_taskctl.py expand` | 목표 분해 품질은 기계로 못 재고 리뷰 1라운드에 의존 |
| 2 조율자 하나 | `docs/ops/multi_agent_setup.md` 4장 규칙, `scripts/orca_level1_gate.py` 게이트 5·6 | 감시 도구(`scripts/orca_worker_watch.py`) 판정 기준이 문서와 도구에 나뉘어 있음 |
| 3 스스로 검증하는 앱 | `make check-all`, `tests/e2e/`, `scripts/seed_demo_member.py`, `web-platform-launch` 스킬 | 화면 직행 링크·verify 스킬 부재(`frontend_verify_env_20261216`) |
| 4 측정 가능한 목표와 증거 | Capsule `verification_commands` + 게이트 3, `--cov-fail-under=80`, `docs/context/CURRENT_STATE.md` 판정 원장 | 기존 시험 단언 보호 장치 없음(`improve_test_guard`), 지표 없는 영역(RAG 실측·P95)은 사람 손에 남음 |
| 5 아티팩트로 취향 결정 | `frontend/` Vite 프리뷰, `docs/ops/*` 표·Mermaid, e2e 스크린샷 | 스크린샷 산출물의 고정 경로·비교 기준 없음 |
| 6 맥락 없는 리뷰어 | 리뷰어 Dispatch(`scripts/orca_run_reviewer.py`), 리뷰 Capsule `review_checklist` | 반려 3회 시 접근 재검토를 강제하는 카운터 없음 |
| 7 상태 머신·속성 기반 시험 | `src/app/services/api_collector.py` 구간 분할 재시도와 `tests/test_result_range_fix_20261215.py`, `tests/test_schedule_catchup.py` | 수집 상태 전이를 명세로 고정하지 않음 |
| 8 CI·무인 실행, 비밀 키 최소 | CI `supply-chain`·`g1-schema-signature`·`mysql-ngram-integration`, `scripts/check_vulnerability_allowlist.py`, `docs/ops/secret_rotation_runbook.md` | 측정·회귀 명령이 CI 밖(RAG·ML), 기동 스모크 자동화 없음 |
| 9 압축 뒤에도 이어지는 기록 | Capsule `ground_truth`, `docs/ops/*` 런북, `docs/handoff/`, `docs/context/CURRENT_STATE.md` | 세션 NOTES 생성이 수작업(`improve_session_notes`) |
| 10 반복은 게이트·예약 작업으로 | `scripts/orca_level1_gate.py`, `scripts/premerge_full_suite_gate.py`, `src/tasks/worker.py` cron, `docs/ops/scheduling.md` | 반복 운영 장애(7일 상한·야간 catchup 실패)가 아직 게이트·알림으로 닫히지 않음(`ops_watch_gate_20261216`) |

---

## 4. 이미 등록된 개선 과업

| Task id | 이름 | 내용 |
| --- | --- | --- |
| `task_596dadf9d163` | `orca-ops-hardening` | 조율 도구 3건 보강 |
| `task_264490c28518` | `improve_automation` | 수작업 절차 자동화 |
| `task_0d300ff8878c` | `improve_test_guard` | 기존 시험 단언 수정 차단 게이트, 일일 판정 커버리지 기록 |
| `task_0c1733ae99f3` | `improve_judge_verify` | judge_verify 단일 검증 경로 |
| `task_f58fe6d38d8d` | `improve_session_notes` | 완료 세션 NOTES 생성기 |

---

## 5. 새 개선 과업 초안 5건

Intent 초안은 `.orca/evidence/dev_principles/intents/` 에 있고, `python3 scripts/orca_taskctl.py expand --intent <파일> --out <경로>` 로 확장 검증을 통과했습니다. 실제 Orca Task 는 만들지 않았습니다.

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
