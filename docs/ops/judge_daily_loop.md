# 4개 업종 일일 판정 고리

> **작성일**: 2026-12-16
> **버전**: v1.1.0
> **근거**: `.orca/evidence/core4_prev/core4_autopath_design_20261216.md` 설계 A안 + B3 (T1·T2·T3·T6)
> **코드**: `src/tasks/judge_daily_task.py`, `src/tasks/core4_coverage_history.py`, `scripts/report_judge_freshness.py`, `scripts/reclass_batch.py`

파견·경비·위생관리·유료직업소개 4개 업종의 **새 공고를 매일 자동으로 골라
첨부 텍스트 추출 → 낙찰방법 판정 → 운영 DB 적재 → 실행 기록 → 알림**까지 처리하는
고리입니다. 지금까지 손으로 돌리던 `scripts/reclass_batch.py` 배치를 데이터 평면에서
자동화한 것이며, **규칙 버전·규칙 내용·DB 스키마는 건드리지 않습니다.**

---

## 1. 실행 조건

| 항목 | 값 | 위치 |
| --- | --- | --- |
| 실행 시각 | KST 03:30 · 21:40 (UTC 18:30 · 12:40), 하루 2회 | `JUDGE_DAILY_CRON_UTC` |
| 판정 창 | 최근 3일(당일 + 유예 2일) | `JUDGE_DAILY_WINDOW_DAYS` |
| 잡 타임아웃 | 3600초 | `JUDGE_DAILY_JOB_TIMEOUT_SECONDS` |
| 선점 키 | `bidbox:schedule:judge_daily_claim`, TTL 3600초 이상 | `JUDGE_DAILY_CLAIM_KEY` |
| 동시 실행 | `heavy_task_guard` 로 다른 무거운 작업과 상호 배제 | `src/tasks/worker.py` |
| 실행 이력 | `schedule_run_log.schedule_name = "judge_daily"` | `_record_schedule` |
| 중단 플래그 | `JUDGE_DAILY_ENABLED=0` | 환경변수 |

- 하루 2회인 이유: 야간 수집(02:00) 뒤 한 번, 낮 증분 수집이 끝난 뒤 한 번 돌려
  당일 공고가 다음 날까지 미판정으로 남지 않게 합니다.
- 판정 창을 3일로 둔 이유: 앞선 실행이 실패한 공고를 다음 실행이 다시 집되, 같은
  공고를 무한히 다시 내려받지 않게 하기 위해서입니다. 현 규칙 버전 판정 행이
  이미 있으면 곧바로 건너뜁니다.

---

## 2. 흐름

```mermaid
flowchart TD
    A[cron 03:30/21:40] --> B{JUDGE_DAILY_ENABLED}
    B -- 꺼짐 --> Z1[skipped: disabled]
    B -- 켜짐 --> C{선점 획득}
    C -- 이미 실행 중 --> Z2[skipped: already_running]
    C -- 획득/Redis 장애 --> D[heavy_task_guard]
    D --> E[모집단 선정: 최근 3일 4개 업종 적격심사 최신 차수]
    E --> F{현 RULE_VERSION 행 있음?}
    F -- 있음 --> G[건너뜀]
    F -- 없음 --> H{첨부 URL 있음?}
    H -- 없음 --> I[undetermined / no_attachment_url]
    H -- 있음 --> J[텍스트 캐시 확인 → 내려받기 → 추출 → 판정]
    J --> K[레코드]
    I --> K
    K --> L[apply_judge_results: 행 단위 검증 후 insert-only 적재]
    L --> M[잔량 지표 계산]
    M --> M2[4개 업종 키 커버리지 계산·이력 한 줄 추가]
    M2 --> N{실패·부분 실패·잔량 정체·커버리지 하락?}
    N -- 예 --> O[웹훅 알림 1회]
    N -- 아니오 --> P[조용히 종료]
    O --> Q[실행 이력 기록]
    P --> Q
```

- **첨부 URL 이 없는 공고도 흔적을 남깁니다**(G6). 내려받기를 시도하지 않고
  `verdict=undetermined`, `error=no_attachment_url` 로 기록합니다. 그래야
  "아직 판정 안 됨"과 "판정했지만 근거가 없음"이 구분됩니다.
- 텍스트는 공유 저장소(`data/text_store`)를 그대로 씁니다. 같은 공고·차수 파일이
  이미 있으면 다시 내려받지 않습니다. 저장소 운영 규칙은
  [`text_store.md`](text_store.md) 를 봅니다.
- 적재는 `scripts/load_method_reclass.apply_judge_results` 를 씁니다. 한 레코드가
  검증에 걸려도 실행을 멈추지 않고 사유만 모으며, 기존 행은 고치지 않습니다.

---

## 3. 지표 정의

`scripts/report_judge_freshness.py` 가 유일한 정의입니다(읽기 전용, SELECT 만).

| 지표 | 정의 |
| --- | --- |
| `population` | 최근 30일(기본) 4개 업종 적격심사 공고의 최신 차수 건수 |
| `judged` | 그중 `notice_method_reclassifications` 에 **현 `RULE_VERSION`** 행이 있는 건수 |
| `unjudged` | 모집단 − 판정 |
| `overdue_24h` | 미판정 중 공고일시로부터 24시간이 지난 건수 (B3 지표) |
| `max_delay_hours` | 미판정 중 가장 긴 경과 시간 |
| `oldest_unjudged` | 오래된 미판정 목록(기본 20건) |

옛 규칙 버전 행만 있는 공고는 **미판정으로 셉니다.** 규칙이 바뀌면 다시 판정해야
하는 대상이기 때문입니다.

```bash
# 사람이 보는 요약
uv run python scripts/report_judge_freshness.py

# 기계가 읽는 JSON (주간 점검·리포트 첨부용)
uv run python scripts/report_judge_freshness.py --json --out .orca/reports/judge_freshness.json
```

---

## 3.1 4개 업종 키 커버리지 이력

`src/tasks/core4_coverage_history.py` 가 판정 실행 끝에 한 번 돕니다(읽기 전용, SELECT 만).

| 항목 | 정의 |
| --- | --- |
| 모집단 | 2026-01-01 이후 4개 업종 적격심사 공고의 최신 차수(`iter_core4_candidates`) |
| 분모 | 모집단 − 결정 목록으로 뺀 공고(`config/core4_coverage_exclusions.yaml`) |
| 키 있음 | 그 공고의 어느 차수든 `notice_method_reclassifications.rule_key` 가 있는 행이 있는 건 |
| `coverage_pct` | 키 있음 ÷ 분모 × 100 (분모가 0이면 `null`) |

- 이력 파일: `data/judge_daily/coverage_history.jsonl`, 실행마다 한 줄입니다.
  줄에는 `measured_date`, `population`, `excluded`, `excluded_by_reason`,
  `denominator`, `with_key`, `without_key`, `coverage_pct`, `previous_coverage_pct`,
  `coverage_dropped` 가 들어갑니다.
- 100% 미만이면 **키 없음 목록**(`missing_keys`: 공고번호·차수·공고명·공고일시)을
  같은 줄에 남깁니다. 100% 면 목록을 쓰지 않습니다.
- **분모 제외**(`config/core4_coverage_exclusions.yaml`)는 결정이 끝난 공고만
  공고번호와 결정 날짜로 적습니다. 사유 종류는 `text_not_found`(원문 미지목)와
  `not_eligible_screening`(적격심사 아님) 두 가지이며, 목록에 없거나 사유가
  이상하면 계산을 멈춥니다.
- 커버리지 계산이 실패해도 판정 실행은 계속합니다. 결과에는
  `key_coverage_error` 만 남습니다.

---

## 4. 알림

`src/tasks/notifier.py` 의 기존 웹훅을 그대로 씁니다. 알림은 **실행 1회당 최대 1건**입니다.

| 사유 | 조건 | 본문에 담는 것 |
| --- | --- | --- |
| `status:failed` | 연속 실패 한도로 중단 | 실패 건수·첫 실패 공고·실패 목록 경로·수동 절차 |
| `status:partial` | 일부 공고 실패 | 이번 실행 실패 건수와 공고번호 5건 |
| `status:error` | 실행 자체 예외 | 오류 요약과 스택은 워커 로그 |
| `backlog_not_decreasing` | `overdue_24h > 0` 이고 직전 실행보다 줄지 않음 | 잔량·24시간 초과 건수 |
| `key_coverage_dropped` | 키 커버리지가 전날 기록보다 떨어짐 | 커버리지·전날 값·키 없음 목록 5건 |

- 잔량 추이는 `data/judge_daily/state.json` 에 남깁니다(`checked_at`, `overdue_24h`,
  `unjudged`, `alert_reason`). 직전 값과 비교해 "줄었으면 조용히, 그대로면 알림"입니다.
- 커버리지 비교 대상은 `coverage_history.jsonl` 의 **오늘보다 앞선 가장 최근 날짜**
  기록입니다. 같은 날 두 번째 실행은 그날 첫 실행이 아니라 전날 기록과 비교합니다.
- 첫 실행에서 이미 24시간 초과 잔량이 있으면 알립니다(비교 대상이 없는 상태를
  정상으로 보지 않습니다).

---

## 5. 실패와 중단

- **연속 실패 5건**이면 실행을 멈춥니다(`JUDGE_DAILY_MAX_CONSECUTIVE_FAILURES`).
  실패로 세는 것은 내려받기 실패(`download_failed`)와 예외입니다. 첨부 URL 이
  없어 생긴 `no_attachment_url` 은 연결 문제가 아니므로 세지 않습니다.
- 실패 목록은 `data/judge_daily/failures_<실행시각>.json` 에 남습니다. 실행 이력
  (`schedule_run_log`)에는 사유 한 줄이 들어갑니다.
- 런타임 파일 쓰기가 실패해도 판정 실행은 계속합니다(알림 본문에만 경로가 빠짐).

### 5.1 수동 확인과 백필

```bash
# 1. 창 안 모집단 수와 목록만 확인 (내려받기·저장 없음, SELECT 만)
uv run python scripts/reclass_batch.py --core4-dry-run --since 2026-12-07

# 2. 지연·잔량 확인
uv run python scripts/report_judge_freshness.py --window-days 7

# 3. 실패한 공고만 다시 판정 (목록 파일: 공고번호_차수 줄 또는 JSON)
uv run python scripts/reclass_batch.py --notices .cache/judge_daily/retry.txt --out .cache/judge_daily/retry.jsonl

# 4. 적재 (insert-only, 기존 행 불변)
uv run python scripts/load_method_reclass.py .cache/judge_daily/retry.jsonl --execute
```

### 5.2 중단이 필요할 때

| 상황 | 조치 |
| --- | --- |
| 일시 중지 | `.env` 에 `JUDGE_DAILY_ENABLED=0` 후 워커 재시작 |
| 즉시 중지 | 워커를 내리거나 `src/tasks/worker.py` 의 `JUDGE_DAILY_CRON_UTC` 등록을 빼고 재배포 |
| 잘못 적재됨 | 행을 지우지 않고 사유를 기록한 뒤 규칙 버전을 올려 재판정(기존 운영 방식과 같음) |

`JUDGE_DAILY_ENABLED` 는 아직 `src/app/core/config.py` 의 설정 필드가 아니라
환경변수로 읽습니다. 설정 필드 등록은 후속 작업입니다(등록되면 설정값이 우선).

---

## 6. 로그와 확인 지점

| 확인 대상 | 방법 |
| --- | --- |
| 실행 성공/실패 | `schedule_run_log` 에서 `schedule_name = 'judge_daily'` 최근 행 |
| 이번에 넣은 행 | `notice_method_reclassifications` 에서 `judged_at` 최근 값과 `rule_version` |
| 잔량 추이 | `data/judge_daily/state.json` 과 `scripts/report_judge_freshness.py` |
| 실패 상세 | `data/judge_daily/failures_*.json`, 워커 로그(`공고 판정 예외`) |
| 알림 발신 | 웹훅 수신 로그, `state.json` 의 `alert_reason` |
| 키 커버리지 이력 | `data/judge_daily/coverage_history.jsonl`, 분모 제외 결정은 `config/core4_coverage_exclusions.yaml` |

---

## 7. 시험

`tests/test_judge_daily_20261216.py` 가 인수 조건을 고정합니다.

| 시험 | 확인하는 것 |
| --- | --- |
| `test_core4_selection_matches_canonical_population` | 최신 차수·취소 제외·적격심사·업종 코드/제목 라벨, 코드 경계(`11721` ≠ `1172`) |
| `test_core4_selection_ignores_other_orders_industry_hit` | 다른 차수 업종 낱말 적중 시 최신 차수로 선정 |
| `test_freshness_report_counts_population_and_overdue` | 모집단·현 버전 판정·24시간 초과·최장 지연 |
| `test_run_records_undetermined_for_notice_without_attachment` | URL 없는 공고의 `no_attachment_url` 기록(G6) |
| `test_run_skips_notice_judged_with_current_rule_version` | 같은 규칙 버전 재판정 금지 |
| `test_run_is_idempotent_across_rounds` | 두 번 돌려도 행이 늘지 않음 |
| `test_run_stops_after_five_consecutive_download_failures` | 연속 5건 중단·실패 목록 파일 |
| `test_alert_reason_rules` | 실패·잔량 정체·감소 시 무알림 |
| `test_task_skips_when_flag_disabled` | 중단 플래그 |
| `test_cron_registers_two_daily_runs` | 두 번 등록·1시간 타임아웃·기동 시 미실행 |
| `test_apply_judge_results_isolates_invalid_record` | 레코드 하나 오류가 전체를 막지 않음 |

키 커버리지 이력과 하락 알림은 `tests/test_improve_test_guard_20261216.py` 가 고정합니다.

| 시험 | 확인하는 것 |
| --- | --- |
| `test_exclusions_config_marks_decided_notices` | 분모 제외 결정 6건과 사유 종류 |
| `test_coverage_subtracts_decided_exclusions_from_denominator` | 분모 제외·사유별 집계·키 없음 목록 |
| `test_coverage_counts_key_from_any_order_and_any_rule_version` | 어느 차수·어느 규칙 버전의 키든 셈 |
| `test_coverage_omits_missing_keys_at_full_coverage` | 100% 면 키 없음 목록 없음 |
| `test_record_coverage_history_flags_drop_against_previous_day` | 전날 대비 하락 표시, 같은 날 두 번째 실행은 전날과 비교 |
| `test_run_judge_daily_records_key_coverage_history` | 판정 고리 끝에 이력 한 줄 기록 |
| `test_run_judge_daily_survives_coverage_failure` | 커버리지 실패가 판정을 막지 않음 |
| `test_alert_reason_flags_key_coverage_drop` | 하락 시 알림 사유와 본문 |
| `test_task_notifies_when_key_coverage_drops` | 기존 notifier 1회 발신 |

```bash
uv run pytest tests/test_judge_daily_20261216.py -q
uv run pytest tests/test_improve_test_guard_20261216.py -q
```
