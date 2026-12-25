# 4개 업종 일일 판정 고리

> **작성일**: 2026-12-16
> **수정일**: 2026-12-24
> **버전**: v1.6.0
> **근거**: `.orca/evidence/core4_prev/core4_autopath_design_20261216.md` 설계 A안 + B3 (T1·T2·T3·T6)
> **코드**: `src/tasks/judge_daily_task.py`, `src/tasks/core4_coverage_history.py`, `scripts/report_judge_freshness.py`, `scripts/reclass_batch.py`

파견·경비·위생관리·유료직업소개 4개 업종의 **새 공고를 매일 자동으로 골라
첨부 텍스트 추출 → 낙찰방법 판정 → 운영 DB 적재 → 실행 기록 → 알림**까지 처리하는
고리입니다. 지금까지 손으로 돌리던 `scripts/reclass_batch.py` 배치를 데이터 평면에서
자동화한 것이며, **규칙 버전·규칙 내용·DB 스키마는 건드리지 않습니다.**

2026-12-22 부터 대상에 4개 업종의 낙찰방법 코드 `낙030022`(제한적최저가
(낙찰하한율))와 `낙030004`(공고서참조) 공고를 더합니다. 첨부 원문상 실제
적격심사인 공고가 낙찰방법 코드만 다르게 올라오는 경우를 잡기 위해서입니다.
기존 `iter_core4_candidates` 모집단(낙030001 또는 낙찰방법명 적격심사)과
커버리지 분모·신선도 지표는 그대로 두고, 추가 유형 잔량은 `extra_core4_backlog`
로 따로 보고합니다.

---

## 1. 실행 조건

| 항목 | 값 | 위치 |
| --- | --- | --- |
| 실행 시각 | KST 03:30 · 21:40, 하루 2회 | `JUDGE_DAILY_CRON_KST` |
| 판정 창 | 최근 3일(당일 + 유예 2일) | `JUDGE_DAILY_WINDOW_DAYS` |
| 잡 타임아웃 | 3600초 | `JUDGE_DAILY_JOB_TIMEOUT_SECONDS` |
| 선점 키 | `bidbox:schedule:judge_daily_claim`, TTL 3600초 이상 | `JUDGE_DAILY_CLAIM_KEY` |
| 동시 실행 | `heavy_task_guard` 로 다른 무거운 작업과 상호 배제 | `src/tasks/worker.py` |
| 실행 이력 | `schedule_run_log.schedule_name = "judge_daily"` | `_record_schedule` |
| 중단 플래그 | `JUDGE_DAILY_ENABLED=0` | 환경변수 |
| 낮 수집 뒤 이어 실행 | 새 4개 업종 후보(추가 유형 포함)가 있으면 `intraday_collect_task` 가 같은 잡을 큐에 적재 | `JUDGE_AFTER_INTRADAY_COLLECT_ENABLED` |

- 하루 2회인 이유: 야간 수집(02:00) 뒤 한 번, 낮 증분 수집이 끝난 뒤 한 번 돌려
  당일 공고가 다음 날까지 미판정으로 남지 않게 합니다.
- 낮 증분 수집은 평일 07~20시 매시 10분, 주말 12:10 에 돌기 때문에, 07:10 수집
  공고가 KST 03:30·21:40 정기 실행만 기다리면 최대 약 14시간 반 동안 `rule_key`
  없이 노출됩니다. 이를 줄이려고 낮 수집이 끝난 직후 새 4개 업종 후보가 남아
  있을 때만 판정을 이어 실행합니다.
- 판정 창을 3일로 둔 이유: 앞선 실행이 실패한 공고를 다음 실행이 다시 집되, 같은
  공고를 무한히 다시 내려받지 않게 하기 위해서입니다. 현 규칙 버전 판정 행이
  이미 있으면 곧바로 건너뜁니다.

---

## 1.1 낮 증분 수집 뒤 이어 실행

`src/tasks/scheduled_tasks.py` 의 `intraday_collect_task` 가 수집·색인을 마친 뒤
같은 세션에서 `count_pending_core4_candidates` 로 **현 규칙 버전 미판정 4개 업종
후보 수**를 셉니다(모집단·판정 이력 정의는 정기 실행과 같고, 추가 유형
`낙030022`·`낙030004` 미판정도 함께 셉니다).

| 조건 | 동작 |
| --- | --- |
| `JUDGE_AFTER_INTRADAY_COLLECT_ENABLED=0` | 계수·적재 모두 하지 않고 `judge_daily: skipped(disabled)` |
| 수집 상태 `failed` | 판정을 부르지 않고 `skipped(collect_failed)` |
| 후보 0건 | 판정을 부르지 않고 `skipped(no_pending_candidates)` |
| 후보 1건 이상, Arq Redis 있음 | `judge_daily_task` 를 `_job_id=judge_after_intraday:<KST YYYYMMDDHH>` 로 Arq 큐에 적재(`enqueued`, `pending`, `job_id`) |
| 같은 KST 시간대 잡이 이미 대기열에 있음 | 새로 넣지 않고 `skipped(duplicate_job_id)` |
| 후보 1건 이상, Arq Redis 없음 | `skipped(no_arq_redis)` |
| 계수·적재 실패 | `failed` 로 남기되 수집 결과(`status`, `collect_seconds`, `sync_seconds`, `elapsed_seconds`)는 바꾸지 않음 |

- 판정은 **별도 Arq 작업**으로 넣습니다. 수집 태스크가 판정을 직접 기다리지 않아
  판정의 실패·지연이 수집 결과와 소요에 영향을 주지 않습니다.
- 같은 `judge_daily_task` 를 쓰므로 정기 실행(03:30·21:40)과 claim 잠금
  `bidbox:schedule:judge_daily_claim` 을 공유합니다. 이미 실행 중이면
  `skipped(already_running)` 으로 건너뛰고 실행 이력에 남습니다.
- 큐에 직접 넣은 판정 잡도 크론과 같은 **3600초 상한**으로 실행됩니다.
  `src/tasks/worker.py` 가 `WorkerSettings.functions` 에 `judge_daily_task` 를
  `arq_func(timeout=JUDGE_DAILY_JOB_TIMEOUT_SECONDS)` 로 등록하므로 Arq 기본
  `job_timeout`(1800초)이 아니라 함수 자체 타임아웃이 적용됩니다.
- Arq 잡 ID 는 `judge_after_intraday:<KST 날짜시>`(예: `judge_after_intraday:2026122112`)
  로 결정적입니다. 같은 KST 시간대에 수집이 다시 돌아도 새 잡이 쌓이지 않고
  Arq 가 중복 적재를 거부하면 `skipped(duplicate_job_id)` 로 남습니다.
- 03:30·21:40 정기 실행은 그대로 두어, 낮에 놓쳤거나 실패한 공고를 보충합니다.
- 기능 플래그 기본값은 켜짐(`true`)이며 `JUDGE_AFTER_INTRADAY_COLLECT_ENABLED=false`
  로 끌 수 있습니다. `JUDGE_DAILY_ENABLED` 와 같이 `src/app/core/config.py` 설정
  필드가 아니라 환경변수로 읽으므로 `.env.example` 과 `docs/ops/environment_variables.md`
  표에는 싣지 않습니다. 플래그를 꺼도 정기 실행은 `JUDGE_DAILY_ENABLED` 로만
  제어됩니다.

---

## 2. 흐름

```mermaid
flowchart TD
    A0[낮 증분 수집 완료] --> A1{JUDGE_AFTER_INTRADAY_COLLECT_ENABLED}
    A1 -- 꺼짐 --> Z0[skipped: disabled]
    A1 -- 켜짐 --> A2{미판정 4개 업종 후보 > 0}
    A2 -- 0건 --> Z0b[판정 미호출]
    A2 -- 있음 --> A3[Arq 큐에 judge_daily_task 적재]
    A3 --> C
    A[cron 03:30/21:40] --> B{JUDGE_DAILY_ENABLED}
    B -- 꺼짐 --> Z1[skipped: disabled]
    B -- 켜짐 --> C{선점 획득}
    C -- 이미 실행 중 --> Z2[skipped: already_running]
    C -- 획득/Redis 장애 --> D[heavy_task_guard]
    D --> E[모집단 선정: 최근 3일 4개 업종 적격심사 + 추가 유형 낙030022·낙030004 최신 차수]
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
- 추가 유형은 기존 모집단에 이미 들어간 공고(낙찰방법명에 `적격심사` 포함)를
  빼고 세므로 두 모집단이 겹치지 않습니다. 실행 결과의 `candidates`는 합계이고,
  `core4_candidates`·`extra_candidates`로 나눠 남깁니다.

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

- 위 정의와 `report_judge_freshness.py` 의 분모는 기존 `iter_core4_candidates`
  그대로입니다. 추가 유형(`낙030022`·`낙030004`) 잔량은 `judge_daily_task` 결과의
  `extra_core4_backlog`(population·judged·unjudged·overdue_24h·max_delay_hours)로
  기존 분모와 분리해 보고합니다.
- `count_pending_core4_candidates` 는 낮 수집 뒤 이어 실행을 위해 기존 모집단과
  추가 유형의 미판정을 합쳐 셉니다.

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
| `status:error` | 실행 자체 예외 | 첫 줄에 실행 실패·오류 종류·`safe_error` 로 마스킹한 메시지 요약, 수집 0건은 미수집·미집계로 표시(스택은 워커 로그) |
| `backlog_not_decreasing` | `overdue_24h > 0` 이고 직전 실행보다 줄지 않음 | 잔량·24시간 초과 건수 |
| `key_coverage_dropped` | 키 커버리지가 전날 기록보다 떨어짐 | 커버리지·전날 값·키 없음 목록 5건 |

- 잔량 추이는 `data/judge_daily/state.json` 에 남깁니다(`checked_at`, `overdue_24h`,
  `unjudged`, `alert_reason`). 직전 값과 비교해 "줄었으면 조용히, 그대로면 알림"입니다.
- 커버리지 비교 대상은 `coverage_history.jsonl` 의 **오늘보다 앞선 가장 최근 날짜**
  기록입니다. 같은 날 두 번째 실행은 그날 첫 실행이 아니라 전날 기록과 비교합니다.
- 첫 실행에서 이미 24시간 초과 잔량이 있으면 알립니다(비교 대상이 없는 상태를
  정상으로 보지 않습니다).
- `status:error` 경고 제목은 `4개 업종 일일 판정 실행 실패` 이며 첫 줄에 실패 원인이
  드러납니다. 예외 원문 대신 `safe_error`(`error_type`, `error`)의 마스킹된 요약만
  쓰고, 모집단·판정·새 행의 0건은 정상 0건이 아니라 미수집·미집계 값으로 적습니다.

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

# 1-1. 기간을 지정한 1회 백필 dry-run (기존/추가 유형 대상·미판정 건수, SELECT 만)
uv run python scripts/reclass_batch.py --core4-backfill --since 2026-12-02 --until 2026-12-22 --dry-run

# 1-2. 기간을 지정한 1회 백필 실행 (첨부 추출·판정·insert-only 적재, 운영 DB 수동 실행)
uv run python scripts/reclass_batch.py --core4-backfill --since 2026-12-02 --until 2026-12-22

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
| 낮 수집 뒤 이어 실행만 중지 | `.env` 에 `JUDGE_AFTER_INTRADAY_COLLECT_ENABLED=false` 후 워커 재시작(정기 실행은 유지) |
| 즉시 중지 | 워커를 내리거나 `src/tasks/worker.py` 의 `JUDGE_DAILY_CRON_KST` 등록을 빼고 재배포 |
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

추가 유형(낙030022·낙030004) 선정·분리 집계·기간 백필은
`tests/test_judge_daily_lowest_reclass_20261222.py` 가 고정합니다.

| 시험 | 확인하는 것 |
| --- | --- |
| `test_extra_selection_keeps_core4_population_and_covers_new_methods` | 기존 모집단 선정 유지, 추가 유형만 4개 업종·최신 차수·취소 제외로 선정 |
| `test_run_judge_daily_includes_extra_and_separates_backlog` | 일일 고리가 추가 유형을 판정하고 잔량을 기존 분모와 분리 |
| `test_core4_backfill_summary_and_cli_dry_run_separates_extra` | 기간 백필 dry-run 이 추가 유형 건수를 분리 보고하고 쓰지 않음 |
| `test_run_judge_daily_until_limits_backfill_window` | 기간 상한까지 백필하고 기간 밖은 건드리지 않음 |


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

## 9. 판정 뒤 기준표 시험 단계

판정·적재·커버리지 기록이 끝나면 `JUDGE_KEY_SHADOW_ENABLED` 가 켜져 있을 때
기준표 시험 단계(`_run_key_shadow_step`)가 한 회차 돕니다. 적격심사인데
`rule_key` 가 빈 공고에 기준표 배정 후보를 골라 `data/judge_key_shadow/` 에
기록만 남기고, 화면·예측·운영 DB 는 건드리지 않습니다. 이 단계는 일일 판정의 알림과 상태 저장을 끝내고
`heavy_task_guard` 를 푼 뒤에 돌며, arq 잡 제한의 남은 시간이 모자라면 건너뜁니다. 이 단계의 결과는 반환값
`key_shadow` 키에만 붙고, `status`·건수·알림은 바뀌지 않습니다. 판정과 커버리지 기록까지 끝난
회차(운영 경로 `_run_judge_daily_thread` 가 표식을 남긴 결과)에만 돕니다. 개발 compose 는
기본 켜짐, 운영 compose 는 기본 꺼짐이며 상세는 [`judge_key_shadow.md`](judge_key_shadow.md) 를 봅니다.

낮 증분 수집 뒤 이어 실행은 `tests/test_judge_after_intraday_collect_20261221.py`
가 고정합니다.

| 시험 | 확인하는 것 |
| --- | --- |
| `test_intraday_collect_enqueues_judge_when_pending_candidates_exist` | 후보가 있으면 `judge_daily_task` 적재 |
| `test_intraday_collect_skips_judge_when_zero_candidates` | 후보 0건이면 판정 미호출 |
| `test_intraday_collect_disabled_flag_does_not_count_or_enqueue` | 플래그 꺼짐 시 계수·적재 없음 |
| `test_count_failure_does_not_change_collect_status` | 계수 실패가 수집 결과·소요를 바꾸지 않음 |
| `test_enqueue_failure_does_not_change_collect_status` | 적재 실패가 수집 결과를 바꾸지 않음 |
| `test_missing_arq_redis_skips_enqueue` | Arq Redis 없으면 적재 생략 |
| `test_judge_daily_task_reuses_existing_claim_and_skips_when_running` | 기존 claim 잠금 공유·중복 건너뜀 |
| `test_daily_cron_and_judge_function_registration_are_unchanged` | 정기 두 슬롯·함수 등록·중단 플래그 유지 |
| `test_count_pending_core4_candidates_only_counts_unjudged_in_window` | 판정 창 안 현 규칙 버전 미판정만 계수 |
| `test_judge_after_intraday_job_id_is_deterministic_per_kst_hour` | 결정적 잡 ID 가 KST 날짜시 기준 |
| `test_duplicate_enqueue_in_same_kst_hour_is_skipped` | 같은 시간대 중복 적재는 `skipped(duplicate_job_id)` |
| `test_enqueued_judge_daily_job_uses_cron_timeout_in_arq_worker` | Arq 워커에서 큐 적재 판정 잡의 실제 상한이 3600초 |
