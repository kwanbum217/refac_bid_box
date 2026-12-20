# 반복 운영 장애 게이트와 알림 (2026-12-16)

> **작성일**: 2026-12-16
> **범위**: 나라장터 7일 상한 기계적 게이트, 야간 `schedule_catchup` 실패·취소 알림, 낙찰결과 적재 정체 경고 회귀 고정
> **산업 범위**: core4 (파견·경비·위생관리·유료직업소개 포함 용역 중심, 수집 경로는 전 업종 공통)

---

## 1. 목적

사람이 기억해야만 막던 반복 운영 장애를 시험 게이트와 알림으로 닫습니다.
코드가 다시 같은 상태로 돌아가면 시험이 실패하고, 실제 운영에서 실패하면 운영 경고가 발신되게 합니다.

| 항목 | 종전 | 변경 |
| --- | --- | --- |
| 나라장터 7일 상한 | `split_date_range` 를 거치지 않는 새 수집 경로는 8일 이상 폭을 그대로 요청할 수 있음 | `_fetch_paged` 진입 시 `ensure_range_within_limit` 이 7일 초과 구간을 HTTP 요청 전에 거부 |
| 야간 `schedule_catchup` 실패·취소 | `build_catchup_ledger` 원장에만 기록하고 알림 없음 | `notify_schedule_catchup_failure` 로 경고 발신. 연속 실패 1회와 3회마다 알리고 성공 시 횟수 초기화 |
| `schedule_run_log.error_message` | 취소(`CancelledError`)는 기록 자체가 없음 | 취소도 실패 행으로 남기고 예외 메시지 또는 타입 이름을 `error_message` 에 기록 |
| 낙찰결과 적재 정체 | 기존 경고 경로 회귀 고정 필요 | 정체 경고가 `warning` 레벨로 발신되고 감시 상태가 `ok` 가 아님을 시험으로 고정 |

---

## 2. 코드 게이트

### 2.1 7일 상한을 요청 직전에 막는다

- `src/app/services/api_collector.py` 의 `ensure_range_within_limit(start_date, end_date)` 은 구간 포함 일수를 계산해 `RANGE_DAYS`(7)를 넘으면 `ValueError` 를 올립니다.
- `_fetch_paged` 첫 줄에서 이 검사를 호출합니다. 공고·낙찰·개찰결과·면허제한·참가가능지역의 모든 진입점은 공용 `split_date_range` 를 쓰고, 나중에 추가되는 수집 경로가 분할을 건너뛰고 8일 이상 구간을 넘겨도 요청 전에 실패합니다.
- `tests/test_ops_watch_gate_20261216.py` 는 다음을 단언합니다.
  - 다섯 수집 진입점(stream/fetch 포함 8개 함수)이 모두 `split_date_range` 를 호출하고 모든 요청 구간의 포함 일수가 `RANGE_DAYS` 이하임
  - 8일 구간을 `_fetch_paged` 에 직접 전달하면 HTTP 요청 기록이 비어 있고 `ValueError` 가 발생함
  - 7일 경계 구간은 정상 통과함

### 2.2 야간 따라잡기 실패·취소 알림

- `src/tasks/scheduled_tasks.py` 는 실행 전에 직전 `catchup_ledger` 를 읽어 `consecutive_failures` 를 이어 갑니다.
- 실패·취소 시 원장에 `consecutive_failures` 를 기록하고, `1회` 또는 `CATCHUP_FAILURE_ALERT_REPEAT_EVERY`(3)의 배수일 때만 `notify_schedule_catchup_failure` 를 호출합니다. 성공하면 원장의 `consecutive_failures` 를 0으로 되돌립니다.
- 알림 본문에는 대상 작업, 상태·사유, 원인, 연속 실패 횟수, 마지막 수집 경과와 시각, 확인해야 할 기록 위치를 담습니다.
- `_record_schedule` 은 `CancelledError` 도 받아 `record_schedule_result` 를 호출한 뒤 다시 예외를 올립니다. 예외 메시지가 비어 있으면 예외 타입 이름을 `error_message` 에 남깁니다.

### 2.3 낙찰결과 적재 정체 경고

- `src/tasks/coverage_tasks.py` 의 `_notify_result_collection_staleness` 가 경고 본문과 `warning` 레벨을 담당합니다.
- 회귀 시험은 `bid_results` 최신 적재가 기준일을 넘었을 때 경고가 한 번 발신되고 결과 status 가 `ok` 가 아님을 확인합니다.

---

## 3. 시험 명령

```sh
uv run pytest tests/test_ops_watch_gate_20261216.py -q
```

추가로 관련 기존 시험을 함께 확인합니다.

```sh
uv run pytest \
  tests/test_result_range_fix_20261215.py \
  tests/test_collection_gap_alerts.py \
  tests/test_schedule_catchup.py \
  tests/test_schedule_catchup_nightly_slot_20261128.py \
  tests/test_collector_catchup.py \
  tests/test_monitor_catchup.py \
  tests/test_result_coverage.py \
  tests/test_schedule_run_log_20261111.py \
  tests/test_schedule_run_log_dup_20261113.py \
  tests/test_schedule_run_log_isolation_20261113.py \
  tests/test_api_collector_mapping.py \
  tests/test_api_collector_retry.py \
  tests/test_api_collector_xml_safety.py \
  tests/test_api_collector_xml_sanitize.py \
  tests/test_mlops_notifier.py -q
```

---

## 4. 스택 기동 스모크 확인 절차

변경 뒤 실제 컨테이너가 정상 기동되고 수집 스케줄 상태를 관측할 수 있는지 아래 순서로 확인하고, 결과를 이 문서 하단에 요약합니다.

1. 스택을 기동합니다.

   ```sh
   make up
   ```

2. API 준비 상태를 확인합니다. `status` 가 `ready` 또는 `degraded` 이면 기동으로 봅니다.

   ```sh
   docker compose ps
   curl -fsS http://127.0.0.1:8000/api/v1/health/ready
   ```

3. 워커와 수집기 로그에 `[07]` 입력범위값 초과 오류나 기동 실패가 없는지 확인합니다.

   ```sh
   docker compose logs --tail=200 app worker
   ```

4. 스케줄 실행 이력과 따라잡기 원장 필드를 확인합니다.

   ```sh
   docker compose exec -T db mysql -uroot -p"${MYSQL_ROOT_PASSWORD:-rootpassword}" procurement \
     -e "SELECT schedule_name, success, status, error_message FROM schedule_run_log ORDER BY id DESC LIMIT 10;"
   docker compose exec -T redis redis-cli GET bidbox:schedule:catchup_ledger
   ```

5. 확인이 끝나면 스택을 내립니다.

   ```sh
   make down
   ```

### 4.1 이번 작업 확인 결과

- 자동 시험은 외부 API·웹훅·도커 없이 수행했고 위 시험 명령이 모두 통과했습니다.
- 실제 컨테이너 기동 스모크는 병합 뒤 운영 담당자가 위 절차로 수행하며, 요약에는 기동 시각, `/api/v1/health/ready` 응답 상태, `schedule_catchup` 최근 행의 `success`·`status`·`error_message`, 따라잡기 원장의 `status`·`consecutive_failures` 를 남깁니다.
