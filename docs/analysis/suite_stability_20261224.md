# 전량 시험 안정성 조사 (2026-12-24)

> **작성일**: 2026-12-24
> **브랜치**: `kwanbum217/suite-stability-1224`
> **범위**: 전량 pytest 시험의 장비 속도·파일 배치·실제 시각 의존 원인 분석과 회귀 방지

---

## 1. 결론 요약

- `79d30bf0` 의 `test_worker_kill_alert_20261224.py::test_heartbeat_iteration_detects_dead_run` 실패는 제품 코드 결함이 아니라 시험의 고정 횟수 대기(`400회 x 0.01초 = 약 4초`)가 느린 `asyncio.to_thread` 실행을 기다리지 못한 것이었습니다.
- 같은 유형인 고정 횟수 짧은 대기 루프 3곳(`test_refresh_index_memory_20261224.py` 2곳, `test_worker_kill_alert_20261224.py` 1곳)과 같은 패턴이 남아 있던 `test_document_extraction_hardening.py` 1곳을 조건·사건 기반 대기로 바꿨습니다.
- 전량 시험 파일 순서를 재현 가능하게 섞는 환경변수 `PYTEST_SUITE_SHUFFLE_SEED` 를 `tests/conftest.py` 에 추가했고, 기본값은 꺼짐입니다.
- 같은 고정 횟수 짧은 대기 루프가 다시 들어오지 못하게 AST 정적 위생 시험 `tests/test_suite_stability_hygiene_20261224.py` 를 추가했습니다.
- 운영 코드(`src/`)는 바꾸지 않았습니다. 기존 시험의 단언·개수·대상은 줄이지 않았고 건너뛰기·재시도도 추가하지 않았습니다.

---

## 2. 재현과 원인

### 2.1 79d30bf0 실패 재현 절차와 결과

기준 커밋 `79d30bf0` 의 `tests/test_worker_kill_alert_20261224.py` 를 임시 시험 파일로 꺼내고, 프로세스 안에서 `asyncio.to_thread` 호출마다 0.8초 지연을 더한 뒤 실패 시험만 실행했습니다. 지연은 스레드풀 작업이 느린 장비·과부하 러너를 모사합니다. 같은 지연 조건에서 고친 시험도 실행했습니다.

| 대상 | 지연 조건 | 결과 | 실행 시간 |
| --- | --- | --- | --- |
| 기준 코드 시험 | `asyncio.to_thread` +0.8초 | `assert 0 == 1` 실패 (`rows == []`) | 5.30초 |
| 고친 시험 | 같은 지연 | 통과 | 5.24초 |

- 재현 로그: `.orca/evidence/suite_stability_20261224/repro_heartbeat_slow_thread.log`
- 기준 시험은 heartbeat 반복을 400회, 매회 0.01초 자고 4초 남짓만 기다립니다. 느려진 스레드풀에서 `record_worker_heartbeat` 와 `detect_and_recover_killed_schedule_runs` 가 두 번째 관측에 도달하기 전에 기다림이 끝나 `rows` 가 빈 채로 단언했습니다.
- 제품 경로 점검: `src/tasks/worker.py` 의 `_heartbeat_loop` 는 `record_worker_heartbeat` 뒤 `detect_and_recover_killed_schedule_runs` 를 반복하고, `schedule_run_markers` 의 관측 간격은 `WORKER_HEARTBEAT_INTERVAL_SECONDS` 로 계산됩니다. 시험의 `ticking_clock` 은 호출마다 30초를 더해 0.05초 간격을 충족하므로 감지 조건 자체는 정상입니다. 실패한 것은 제품 감지가 아니라 시험의 벽시계 예산이었습니다.
- 고친 시험은 `worker._notify_killed_schedule_run` 이 탐지 알림을 마치면 `asyncio.Event` 를 세우고, 시험은 그 사건을 기다립니다. 30초 상한은 무한 대기 방지용 안전 장치일 뿐 기다림을 종료하는 조건이 아닙니다.

### 2.2 다른 대기 루프

- `test_refresh_index_memory_20261224.py` 의 자식 종료 확인(`100회 x 0.05초`)과 CLI SIGTERM 시작 표지 확인(`300회 x 0.05초`)은 고정 횟수를 없앴습니다. 자식 종료는 조건 확인과 `time.monotonic()` 상한(기존 최대와 같은 5초)으로, CLI 시작은 자식 `sitecustomize` 가 표지를 쓴 직후 로컬 소켓으로 보내는 접속 사건으로 기다립니다. 실패 시 남는 35초 상한은 무한 대기 방지용입니다.
- `test_document_extraction_hardening.py` 의 추출 슬롯 반납 확인(`300회 x 0.01초`)은 세마포어 반납 시 사건을 세우는 방식으로 바꿔 슬롯이 두 자리 비면 즉시 확인합니다. 10초 상한은 무한 대기 방지용입니다.

---

## 3. 전량 시험 흔들기 결과

`tests/conftest.py` 의 `PYTEST_SUITE_SHUFFLE_SEED` 로 파일 순서를 섞고 `PYTEST_XDIST_WORKERS` 로 워커 수를 바꿔 정본 전량 명령(`uv run pytest tests/ -q -m 'not data_assets'`)을 5회 실행했습니다. 모두 같은 결과로 통과했습니다.

| 회차 | 파일 순서 | 워커 수 | 결과 | 실행 시간 | 로그 |
| --- | --- | --- | --- | --- | --- |
| 1 | 섞지 않음 | 2 | 16225 passed, 52 skipped, 2 xfailed | 535.00초 | `.orca/evidence/suite_stability_20261224/run1_unshuffled_w2.log` |
| 2 | 씨앗 `20261224` | 4 | 16225 passed, 52 skipped, 2 xfailed | 275.84초 | `.orca/evidence/suite_stability_20261224/run2_seed20261224_w4.log` |
| 3 | 씨앗 `79` | 3 | 16225 passed, 52 skipped, 2 xfailed | 375.85초 | `.orca/evidence/suite_stability_20261224/run3_seed79_w3.log` |
| 4 | 무작위 → `3095561055` | 2 | 16225 passed, 52 skipped, 2 xfailed | 541.72초 | `.orca/evidence/suite_stability_20261224/run4_random_w2.log` |
| 5 | 무작위 → `13004603` | 4 | 16225 passed, 52 skipped, 2 xfailed | 252.13초 | `.orca/evidence/suite_stability_20261224/run5_random_w4.log` |

- 무작위 씨앗은 실행 시작 시 뽑아 `PYTEST_SUITE_SHUFFLE_SEED` 에 다시 기록하고 `suite_shuffle_seed=<값>` 을 출력하므로 같은 순서를 재현할 수 있습니다. 4회차와 5회차 로그 첫머리에 위 씨앗 값이 남아 있습니다.
- 5회차 실행 뒤 `test_refresh_index_memory_20261224.py` 와 `test_document_extraction_hardening.py` 의 대기를 조건 폴링에서 사건 기반으로 다듬었고, 두 파일은 다시 실행해 24 passed 를 확인했습니다. 최종 커밋 뒤 정본 검증 명령도 다시 실행했습니다.

---

## 4. 순서 섞기와 정적 위생 검사

### 4.1 파일 순서 섞기

- 환경변수 `PYTEST_SUITE_SHUFFLE_SEED` 가 비어 있으면 섞지 않습니다(기본 꺼짐).
- 정수면 그 값을 씨앗으로 쓰고, `random` 이면 실행 시 씨앗을 뽑아 환경변수에 구체 정수로 전파합니다. xdist 컨트롤러와 워커, 재실행이 같은 파일 순서를 봅니다.
- 파일 내부 시험 순서는 유지하고 파일 사이 순서만 섞습니다. 기존 xdist `loadfile` 분배와 함께 파일이 여러 워커로 쪼개지지 않습니다.

### 4.2 정적 위생 시험

`tests/test_suite_stability_hygiene_20261224.py` 는 `tests/` 아래 시험을 AST 로 읽어 `for ... in range(상수)` 루프 안에서 리터럴 0.1초 이하 `sleep` 을 호출하는 고정 횟수 짧은 대기 패턴을 찾습니다. 정당한 예외는 `ALLOWED_FIXED_COUNT_WAITS` 에 이유와 함께 적어야 하며 현재 예외는 없습니다. 조건 대기(`time.monotonic() < deadline`, 사건 `wait()`)는 잡지 않습니다.

---

## 5. 과거 main 병합 전 실패 10건 분류

주 저장소 `.cache/premerge_failures/*.json` 를 읽기 전용으로 확인했습니다.

| 기록 | 실패 시험 | 원인과 현재 상태 |
| --- | --- | --- |
| `20261222T165548`, `20261222T172527` | `test_model_registry_split.py::test_module_line_count_limits` | 후보 브랜치가 main 분할 기준과 달라 생긴 결정적 줄 수 불일치. 시간·순서·시계 유형이 아니며 현재 전량 시험 통과 |
| `20261222T171900` | alembic 표 생성, cron 타임아웃, g1 기준선 3건, model_registry | 기준선·브랜치 내용 불일치로 같은 트리에서 반복된 결정적 실패. 현재 전량 시험 통과 |
| `20261222T173808` | 위 5건 + `test_verification_reuse_20261218.py::test_xdist_keeps_fixed_schema_module_on_one_worker` | xdist 파일 분배가 파일을 가르는 순서 의존 유형. 이후 `loadfile` 고정과 시험 보강으로 현재 통과 |
| `20261222T183334` | `test_ops_hygiene_20261223.py::test_explicit_allow_marker_passes_guard` | conftest 재수입 때 운영 DB 가드가 두 번 등록되는 전역 상태 유형. `0585be39` 에서 한 번만 등록하도록 고쳐 현재 통과 |
| `20261222T183811`, `20261222T184155` | UI SSR·상세 피드백·결과 직렬화·챗봇 줄 수·예측 계측 등 11건 | 후보 트리에 아직 합쳐지지 않은 main 변경이 빠져 같은 트리에서 반복 실패. 시간·순서 유형이 아니며 현재 통과 |
| `20261223T055225` | 유찰 규칙 재분류 15건 | 규칙 변경과 기대값 불일치가 결정적으로 재현된 실패. 시간·순서 유형이 아니며 현재 통과 |
| `20261223T080043` | `test_validate_doc_reality_20261222.py::test_git_archive_copy_matches_working_tree` | 파일 배치 유형. 작업 트리와 `git archive` 복제본의 색인 차이를 비교해 미색인 파일에서 실패. `3d2686d3` 에서 색인 트리 기준으로 고쳐 현재 통과 |
| `20261224T052931` | `test_core4_prospective_20261223.py::test_run_predict_isolates_single_bid_failure_and_cli_reports_partial_failure` | 실제 시각 유형. 고정 공고 시각과 실행 시각 `kst_now()` 가 섞여 개찰 전 자격이 사라짐. `062f65d7` 에서 `kst_now` 를 고정해 현재 통과 |

---

## 6. 실제 경과 시간 상한 단언 검토

후보 12곳을 읽고 위험한 고정 횟수 대기만 바꿨으며 정상 동작하는 시간 상한은 약화하지 않았습니다.

| 시험 | 상한 | 판단 |
| --- | --- | --- |
| `test_refresh_index_memory_20261224.py` 자식 정리 5건 | 4~10초 | 자식 종료·정리 조건을 먼저 확인하고 상한은 여유가 있어 유지 |
| `test_cline_stall_guard_20261215.py` | 5초 | 이미 끝난 요약 확인 경로라 즉시 반환, 유지 |
| `test_cpu_utilization_metric.py` | 수면 시간의 절반 | 표본 간격 자체를 검증하는 비율 단언, 유지 |
| `test_db_readonly_query.py` | 0.5초 | 20만 자 한 번 통과 선형 검사 대비 여유, 유지 |
| `test_health.py` | 1초 (`_HANG_SECONDS/2`) | 0.02초 타임아웃 대비 50배 여유, 유지 |
| `test_kb_incremental_indexing.py` | 5초 | 10만 행 차분 계산 대비 여유, 유지 |
| `test_validate_doc_reality_20261222.py` | 60초 | 실제 저장소 문서 전체 점검 상한, 유지 |

---

## 7. 실제 시계와 고정 날짜 후보

- `test_core4_prospective_20261223.py` 는 `062f65d7` 에서 비교 실험 기록 시각을 고정해 실제 시계 의존을 제거했습니다. 현재 통과합니다.
- `tests/test_vulnerability_allowlist.py::test_real_allowlist_satisfies_contract` 는 `.github/vulnerability-allowlist.yml` 의 `expires_on` 을 실제 `date.today()` 로 검사합니다. 현재 만료일은 2027-03-31(경고용 picomatch 는 2027-01-31)이므로 2027-04-01 이후에는 갱신 전까지 실패합니다. 이는 의도된 만료 게이트이므로 시험을 약화하지 않았습니다.
- `tests/test_filter_npm_audit.py`, `tests/test_filter_trivy_results.py` 의 고정 `expires_on` 은 필터 시험이 날짜를 현재 시각과 비교하지 않아 시계 영향이 없습니다.
- `tests/test_announcement_list_query.py` 의 `date.today()` 는 기대 창과 질의 창을 같은 날짜로 계산해 자정이나 실행일 변화에 안전합니다.
- `tests/test_result_coverage.py` 는 기준일을 주입하고, `tests/test_judge_autopilot_loop_repair_20261222.py` 도 고정 `now` 를 명시해 실제 시계와 섞이지 않습니다.

---

## 8. 변경 파일과 검증

- `tests/conftest.py`: `PYTEST_SUITE_SHUFFLE_SEED` 파일 순서 섞기와 씨앗 출력
- `tests/test_worker_kill_alert_20261224.py`: heartbeat 탐지 시험을 사건 대기로 변경
- `tests/test_refresh_index_memory_20261224.py`: 자식 종료 조건 대기, CLI 시작 표지 소켓 사건 대기
- `tests/test_document_extraction_hardening.py`: 추출 슬롯 반납 사건 대기
- `tests/test_suite_stability_hygiene_20261224.py`: 고정 횟수 짧은 대기 정적 위생 시험
- `docs/analysis/suite_stability_20261224.md`, `docs/analysis/index.yaml`: 조사 기록과 색인 등록

최종 검증은 Capsule 정본 명령인 `uv run pytest tests/ -q -m 'not data_assets'`, `uv run mypy src`, `python3 scripts/validate_agent_rules.py --quiet` 를 `scripts/orca_run_verification.py` 로 실행해 기록했습니다. 상세 결과는 `.orca/reports/suite_stability_20261224.json` 에 있습니다.
