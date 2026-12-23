# 4개 업종 하한율 모델 예측 구간 적중률 일일 감시

> 작성일: 2026-12-23
> 대상 모델: `servc_core4_floor_v1`
> 구현: `src/ml/core4_floor_monitor.py`, `src/tasks/worker.py`
> 운영 도구: `scripts/core4_floor_coverage_monitor.py`
> 시험: `tests/test_core4_floor_monitor_20261223.py`

---

## 1. 목적

새 모델 `servc_core4_floor_v1` 이 실제로 서빙한 예측 구간(`rate_low` ~ `rate_high`)이
새로 개찰된 낙찰 결과를 얼마나 포함하는지 매일 재고, 포함률이 88% 아래로 떨어지면
경고 알림을 보낸다. 모델은 자동으로 끄지 않고 경고만 한다.

---

## 2. 판정 규칙

| 항목 | 값 | 비고 |
| --- | --- | --- |
| 대상 공고 | `Servc` 낙찰 결과 중 `rl_openg_dt > training_cutoff` | `training_cutoff` 는 서빙 세대 `metadata.json` 값(KST) |
| 사전 대상 필터 | SQL 면허제한 4개 업종 일치 + 예측 전 `core4_floor_applicable` 확인 | 대상이 아닌 공고는 예측하지 않음 |
| 표본 제외 | 실제 `model_id != servc_core4_floor_v1` 또는 `fallback_used=true` | 새 모델이 실제로 쓰인 공고만 표본 |
| 기관 이력 | 개찰일 이전 값만 사용 | `auto_promotion.resolve_asof_overrides` 재사용 |
| 이동 창 | 최근 개찰 300건 | `WINDOW_SIZE = 300` |
| 최소 표본 | 200건 | 미만이면 `insufficient_sample`, 경고 없음(정상 부족) |
| 경고 기준 | 포함률 88% 미만 | `status=below_threshold`, 88.0% 는 정상 |
| 포함 판정 | 화면 값 기준 `rate_low <= 실제 <= rate_high` | 허용 오차 없음, 경계값 포함 |
| 화면 값 | 운영 예측 경로(`predict_price_api`) 응답의 반올림·하한 보정 후 값 | `rate_low`, `rate_high`, `prediction_rate` |
| 예측 실패 경고 | 대상 예측 실패율 50% 이상 | `prediction_failing`, 시도 20건 이상이면 조기 중단 |
| 알림 | 경고·회복 시 `notify` | 같은 상태는 상태 변경 시와 7일마다만 알림 |

- 예측은 운영 API 경로를 그대로 호출하되 익명 쿼터 제한기만 끈다. 운영 Redis 캐시에는 쓰지 않는다.
- DB 질의는 최신순 배치(`CANDIDATE_BATCH_SIZE = 200`)로 커서 페이징해 한 번에 적은 양만 읽고,
  새 모델이 실제로 쓰인 표본이 300건 모이면 멈춘다.
- `ML_CORE4_FLOOR_MODEL_ENABLED=false` 이면 감시 작업은 상태 파일을 건드리지 않고 조용히 건너뛴다.
- `data/core4_floor_monitor/` 는 `.gitignore` 대상이며, 매일 갱신되는 상태 파일은 커밋하지 않는다.

---

## 3. 예약 실행과 동시 실행 차단

| 항목 | 값 |
| --- | --- |
| 작업 함수 | `core4_floor_coverage_monitor_task` (`src/ml/core4_floor_monitor.py`) |
| 실행 시각 | 매일 05:37 KST (`Asia/Seoul`) |
| 타임아웃 | 10800초 (`HEAVY_TASK_NAMES` 등록) |
| 등록 위치 | `src/tasks/worker.py` `WorkerSettings.cron_jobs` |
| 상호 배제 | `heavy_task_guard("core4_floor_coverage_monitor_task")` |

05:30 자동 승격 뒤에 돌도록 정했다. 05:37 은 기존 작업의 매시 5분(기관 목록),
매시 23분(기준금액 증분), 5분 배수(비교 통계 워밍), 10분 배수(홈 요약 워밍),
05:20(제재 동기화), 06:00(예정가격 수집·RAG 워밍), 06:10(밴드 레짐) 과 겹치지 않는다.

`core4_floor_coverage_monitor_task` 와 `ml_auto_promotion_task` 는 둘 다 같은
`heavy_task_guard` 잠금을 잡는다. 두 작업 모두 `predictions.build_feature_dict` 전역을
잠시 바꿔 끼워 AS OF 기관 이력을 주입하므로, 한 작업이 예측하는 동안 다른 작업은
잠금 대기 상태로 멈춘다. 시험은 자동 승격 대역이 잠금을 쥔 동안 감시 태스크를
동시에 출발시켜 평가가 시작되지 않고 대기하는 것을 단언한다.

---

## 4. 상태와 알림

- 상태 파일: `data/core4_floor_monitor/state.json` (원자적 교체 쓰기, git 무시)
- 정상·경고 상태
  - `ok`, `below_threshold`, `insufficient_sample`(정상 표본 부족, 알림 없음)
  - `model_unavailable`: 모델 미설치, 메타데이터 읽기 실패, `training_cutoff` 누락
  - `prediction_failing`: 대상 표본 예측의 절반 이상 실패(API 오류·폴백·구간 누락)
  - `monitor_error`: 평가·세션 예외
- 알림 대상 상태(`ALERTABLE_STATUSES`)는 `below_threshold`, `model_unavailable`,
  `prediction_failing`, `monitor_error` 이며 모두 같은 억제 규칙을 쓴다.
  - 상태가 바뀌면 즉시 알린다.
  - 같은 상태가 이어지면 마지막 알림에서 7일이 지났을 때만 다시 알린다.
  - 경고 대상에서 `ok` 로 돌아오면 회복 알림을 한 번 보낸다.
- 주요 기록 필드
  - 건수: `candidate_count`, `target_count`, `non_target_count`, `sample_count`, `hit_count`,
    `excluded_count`, `prediction_attempt_count`, `prediction_failure_count`
  - 지표: `coverage`, `avg_width`, `avg_error`, `period`, `prediction_failure_ratio`
  - 계측: `query_elapsed_ms`, `applicability_elapsed_ms`, `asof_elapsed_ms`,
    `predict_elapsed_ms`, `scan_elapsed_ms`, `evaluation_elapsed_ms`
  - 억제: `last_notified_at`, `last_notified_status`, `last_notification_reason`
- 알림에는 모델 ID, 포함률과 건수, 기준 88%, 표본 건수, 기간, 평균 구간 폭, 평균 오차,
  끄는 방법(`ML_CORE4_FLOOR_MODEL_ENABLED=false`)을 담는다. 실패 상태 알림에는 오류 유형·
  실패 건수·사유를 담는다.

---

## 5. 운영 DB 읽기 전용 실행 결과

### 5.1 일일 감시 1회

```sh
ML_CORE4_FLOOR_MODEL_ENABLED=true uv run python scripts/core4_floor_coverage_monitor.py --once --read-only
```

이 환경은 모델 자산이 설치되지 않은 격리 워크트리이므로 `servc_core4_floor_v1` 서빙
메타데이터가 없다. 감시는 모델 미사용 상태를 상태 파일에 기록하고 경고 판정으로 알림을
시도하지만, 수동 `--once` 실행에는 발신기가 없어 실제 발신은 하지 않는다.

| 항목 | 값 |
| --- | --- |
| DB 세션 | `SET SESSION TRANSACTION READ ONLY` (읽기 전용) |
| 상태 | `model_unavailable` |
| 사유 | `model_not_installed` |
| 모델 설치 | `false` |
| `sample_count` | 0 |
| `hit_count` | 0 |
| `coverage` | `null` |
| `training_cutoff` | `null` (모델 메타데이터 없음) |
| `latest_result_opened_at` | `2026-12-22T23:45:41` |
| 알림 판정 | `notify=true`, `kind=warning`, `reason=state_changed` |
| 수동 발신 | `notified=false` |
| 상태 파일 | `data/core4_floor_monitor/state.json` (git 무시) |

실제 운영 DB의 `bid_results` 에는 `Servc` 결과가 1,118,222건, 최신 개찰 2026-12-22 23:45:41 까지
존재한다(`scripts/db_readonly_query.py --sql ... --format json` 로 읽기 전용 확인). 모델이 설치되면
같은 실행이 서빙 세대 `training_cutoff` 이후 공고를 300건 이동 창으로 채점한다.

### 5.2 과거 학습 종료 시각으로 300건 창 채우기 비용

모델 추론 자체는 이 워크트리에 모델이 없어 합성 응답으로 바꾸고, 나머지 운영 DB 조회 경로
(면허 4개 업종 SQL 사전 필터 → `core4_floor_applicable` → AS OF 기관 이력 → 300건 절단)를
읽기 전용으로 실행했다.

```sh
ML_CORE4_FLOOR_MODEL_ENABLED=true uv run python scripts/core4_floor_coverage_monitor.py \
  --once --measure-window --training-cutoff 2026-12-14T00:00:00 --read-only
```

| 항목 | 값 |
| --- | --- |
| `training_cutoff` | `2026-12-14T00:00:00` (KST) |
| `sample_count` (창 채움) | 300 |
| `candidate_count` (SQL 사전 필터 후 조회 행) | 341 |
| `target_count` (`core4_floor_applicable` 통과) | 332 |
| `non_target_count` (조회 후 제외) | 9 |
| `prediction_attempt_count` (대상만 예측) | 300 |
| `scan_elapsed_ms` | 5198.831 |
| `query_elapsed_ms` (후보 페이징 조회) | 1167.468 |
| `applicability_elapsed_ms` (대상 판정) | 610.307 |
| `asof_elapsed_ms` (기관 이력 AS OF) | 3420.507 |
| `predict_elapsed_ms` (합성 예측 함수) | 0.064 |
| `evaluation_elapsed_ms` | 5198.831 |

같은 기간 실제 `Servc` 낙찰 결과는 3,032건(`scripts/db_readonly_query.py` 확인)이므로,
사전 필터 없이 전부 예측하던 경로 대비 약 3,032건 → 300건만 예측한다. 조회 자체도
SQL 사전 필터로 341건만 메모리로 가져온다.

---

## 6. 검증

- `tests/test_core4_floor_monitor_20261223.py`
  - 화면 값 기준 포함 경계(하한·상한)·허용 오차 없음
  - 300/200/0.88 상수와 200건 미만 표본 부족, 88% 미만 경고, 88.0% 정상
  - 학습 종료 이전 개찰·같은 시각·4개 업종/하한율 비대상·새 모델 미사용·기관 이력 제외
  - 대상 공고만 예측하고 비대상은 예측하지 않음
  - 스위치 꺼짐 건너뜀, 반복 알림 억제, 7일 주기, 회복 알림, 상태 파일 보존
  - 모델 미설치·메타데이터 파손·감시 예외·예측 대부분 실패의 상태 기록과 경고
  - 상태 디렉터리 `.gitignore` 무시 및 상태 파일 미추적
  - 자동 승격과 `heavy_task_guard` 겹침 재현 시 감시 대기
  - KST 05:37 cron 등록과 기존 작업 비겹침
