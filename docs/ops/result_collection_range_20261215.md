# 나라장터 조회 구간 7일 상한 대응과 낙찰 적재 정체 감시 (2026-12-15)

> **작성일**: 2026-12-15
> **브랜치**: `kwanbum217/result-range-fix`
> **범위**: 수집 구간 상한, `[07]` 응답 구간 분할 재시도, 갱신 실패 알림, 적재 정체 감시
> **산업 범위**: core4 (파견·경비·위생관리·유료직업소개 포함 용역 중심, 수집 경로는 전 업종 공통)

---

## 1. 원인

나라장터 OpenAPI(`apis.data.go.kr/1230000`) 조회 기간 상한이 7일로 줄었습니다.
2026-12-15 워커 환경 실측(`getScsbidListSttusServc`, `numOfRows=1`, `inqryDiv=1`) 결과는 아래와 같습니다.

| 조회 구간 | 폭 | 응답 |
| --- | --- | --- |
| 20261214~20261214 | 1일 | HTTP 200, `resultCode` 00 |
| 20261212~20261214 | 3일 | HTTP 200, `resultCode` 00 |
| 20261208~20261214 | 7일 | HTTP 200, `resultCode` 00 (totalCount 3,273) |
| 20261207~20261214 | 8일 | HTTP 200, `resultCode` 07 "입력범위값 초과 에러" |
| 20261201~20261214 | 14일 | HTTP 200, `resultCode` 07 |

`src/app/services/api_collector.py` 는 `RANGE_DAYS = 15` 로 구간을 나눠 요청했습니다.
모든 구간이 15일(또는 14일) 폭이라 조회 자체가 `[07]` 로 거절되었고, 워커 로그에는
`낙찰정보 20261201~20261214 구간 수집 실패: 낙찰정보 API 오류 [07]: 입력범위값 초과 에러`
가 공사·용역·외자에서 매일 남았습니다.

그런데 이 실패는 아무에게도 닿지 않았습니다.

| 경로 | 종전 동작 | 결과 |
| --- | --- | --- |
| `development_data_refresh_task` | 파이프라인이 `success` 가 아니면 알림 없이 결과만 반환 | 매일 "수집 부분 성공 (공고 N건, 낙찰 0건, 시도 13건 중 실패 4건)" 이 기록되고도 알림 없음 |
| `_record_schedule` | 예외일 때만 `error_message` 기록 | 예외 없는 실패는 `schedule_run_log.error_message` 가 비어 있음 |
| `_run_result_coverage_monitor` | 매칭률만 판정 | 낙찰 결과 적재가 2026-11-18 이후 멈춰도 매주 `ok` 기록 |

---

## 2. 수정 내용

### 2.1 수집 구간을 7일로 맞춘다

- `RANGE_DAYS = 7` 로 변경했습니다. 실측 상한(7일)과 같고, 8일부터 `[07]` 이므로 여유가 없습니다.
- 공고·낙찰·개찰결과·면허제한·참가가능지역이 모두 같은 `split_date_range` 를 쓰므로 한 번에 정리됩니다.
- `scripts/backfill_from_g2b.py` 의 `CHUNK_DAYS` 를 `7 * 16` 으로 바꾸고 15일 표기를 고쳤습니다.
  한 번의 `collect_bids` 가 16개 구간을 동시에 내보내는 성질은 그대로 유지됩니다.

### 2.2 `[07]` 응답은 구간을 절반으로 나눠 재시도한다

```mermaid
flowchart TD
    A[구간 수집] --> B{resultCode}
    B -->|00| C[적재]
    B -->|07 입력범위값 초과| D{하루 구간인가}
    D -->|아니오| E[절반 분할 후 두 구간 재수집]
    E --> B
    D -->|예| F[실패 구간으로 기록]
    B -->|그 밖의 코드| F
```

- 응답 봉투 오류는 `ApiResultCodeError` 로 올라오며 `result_code` 를 보존합니다.
- `[07]` 이면 `split_range_in_half` 로 두 구간을 나눠 다시 수집합니다. 재귀이므로 상한이 더 줄어도 동작합니다.
- 하루 구간도 `[07]` 이면 더 나눌 수 없으므로 그때 실패로 남깁니다. 이것이 재시도 폭증을 막는 종료 조건입니다.
- `[07]` 이 아닌 코드(예: `[30]` 서비스 키 오류)는 종전처럼 분할 없이 그 구간의 실패로 남깁니다. 요청 수가 늘지 않습니다.

### 2.3 데이터 갱신 비성공은 알림으로 보낸다

- `development_data_refresh_task` 가 `status != "success"` 이면 `notify_task_failure` 로
  실패 사유(파이프라인이 돌려준 `error`, 즉 실패 스텝 요약)와 `execution_id`, 완료 스텝을 보냅니다.
  알림 발신 실패는 삼키고 경고 로그만 남겨 스케줄 결과를 되돌리지 않습니다.
- `_record_schedule` 이 비성공 결과의 `error`·`message`·`reason` 을 `schedule_run_log.error_message`
  (`status: 사유` 형식)로 남깁니다. 예외 없는 실패도 실행 이력만 보고 원인을 알 수 있습니다.

### 2.4 낙찰 적재 정체를 감시가 잡는다

- `src/app/services/result_coverage.py` 에 읽기 전용 조회 `latest_result_collected_at` 을 추가했습니다
  (`SELECT MAX(collected_at) FROM bid_results`).
- `_run_result_coverage_monitor` 는 최신 적재 시각이 `RESULT_COLLECTION_STALE_DAYS`(기본 3일)보다
  뒤처지면 "낙찰결과 적재 정체 경고" 알림을 보내고 `status` 를 `stale` 로 반환합니다.
  이 스케줄의 `success_statuses` 는 `{"ok"}` 이므로 `stale` 은 `schedule_run_log` 에 실패로 남고
  `error_message` 에 "낙찰결과 적재 정체: 마지막 적재 ... (기준 3일)" 이 기록됩니다.
- 매칭률 감시 로직은 변경하지 않았습니다. 매칭률 경고와 적재 정체 경고는 서로 독립으로 발신됩니다.
- `bid_results` 가 비어 있으면 판정하지 않습니다(빈 환경 오경보 방지).
- 설정: 환경변수 `RESULT_COLLECTION_STALE_DAYS` (기본 3). `Settings` 필드가 아니라 `G2B_MAX_CONCURRENT` 와 같은 운영 조정값으로 두었습니다.

---

## 3. 재적재 절차 (2026-11-17 이후 누락분)

이 Task 는 코드·시험·문서까지만 다룹니다. 실제 재적재는 병합 뒤 운영 경로에서 실행합니다.

1. 재적재 대상 구간을 확인합니다. 낙찰 결과 조회 축은 등록일(`inqryDiv=1`)입니다.

   ```sh
   docker compose exec worker python scripts/backfill_from_g2b.py \
       --fetch-type result --since 20261117 --dry-run
   ```

2. 실제 적재합니다. 구간 상한이 7일이라 `api_collector` 가 자동으로 7일 창으로 나누고,
   `[07]` 이 오면 절반으로 더 나눠 재시도합니다.

   ```sh
   docker compose exec worker python scripts/backfill_from_g2b.py \
       --fetch-type result --since 20261117 --sync-downstream
   ```

   운영 Compose 는 `-f docker-compose.prod.yml` 을 붙입니다.

3. 반드시 **워커 컨테이너 안에서** 실행합니다. 서비스 키는 컨테이너 환경변수(`G2B_SERVICE_KEY`)로
   주입되며, 호스트에서 `uv run python scripts/backfill_from_g2b.py` 로 돌리면 `.env` 가
   환경변수로 올라오지 않아 키가 빈 값으로 전송되고 게이트웨이가 401·429 를 돌려준 사례가
   있었습니다(2026-11-13). 호스트 실행이 꼭 필요하면 `G2B_SERVICE_KEY` 를 먼저 export 하십시오.

4. 적재 확인은 읽기 전용 질의로 합니다.

   ```sh
   docker compose exec worker python -c "\
   from src.app.core.db import SessionLocal; from sqlalchemy import func, select; \
   from src.app.models.bids import BidResult; \
   db = SessionLocal(); print(db.scalar(select(func.max(BidResult.collected_at))))"
   ```

5. 재적재 뒤에는 다음 정기 실행의 `schedule_run_log` 를 확인합니다.
   `result_coverage_monitor` 의 `status` 가 `ok` 이고 `development_data_refresh` 가 `success` 여야 합니다.

백필은 INSERT IGNORE 기반이라 여러 번 실행해도 중복이 쌓이지 않습니다.

---

## 4. 검증

| 명령 | 결과 |
| --- | --- |
| `uv run pytest tests/test_result_range_fix_20261215.py tests/test_collect_partial_failure.py -q` | 12 passed |
| `uv run pytest tests/ -q -m "not data_assets"` | 14448 passed, 42 skipped, 4 deselected, 2 xfailed (실패 0) |
| `uv run mypy src` | Success: no issues found in 214 source files |
| `python3 scripts/validate_agent_rules.py --quiet` | 검증 통과: 23/23 건 |

`data_assets` 표식 시험은 격리 워크트리에 모델·벡터DB 자산이 없어 제외했습니다.

추가 시험(`tests/test_result_range_fix_20261215.py`)이 단언하는 동작은 아래와 같습니다.

| 시험 | 단언 |
| --- | --- |
| `test_split_date_range_never_exceeds_seven_days` | `RANGE_DAYS == 7`, 모든 구간 폭이 7일 이하 |
| `test_range_exceeded_response_is_retried_with_halved_ranges` | `[07]` 응답에서 절반 분할을 반복해 하루 구간 7개를 모두 요청하고 7건을 모은다 |
| `test_single_day_range_exceeded_is_left_as_failure` | 하루 구간도 `[07]` 이면 3회 요청 뒤 실패로 남는다(무한 재시도 없음) |
| `test_other_result_codes_are_not_split` | `[30]` 등 다른 코드는 1회 요청으로 실패 처리 |
| `test_record_schedule_keeps_failure_reason` | 비성공 결과의 사유가 `error_message` 에 남는다 |
| `test_development_data_refresh_notifies_on_non_success` | 비성공 결과에서 "개발 데이터 최신화" 실패 알림이 발신된다 |
| `test_coverage_monitor_warns_and_fails_when_results_are_stale` | 적재 5일 정체 시 경고 발신, `status != ok`, 사유 기록 |
| `test_coverage_monitor_stays_quiet_when_results_are_fresh` | 최근 적재면 무경고, `status == ok` |

외부 API 는 호출하지 않습니다. HTTP 응답은 XML 봉투 대역으로, 알림은 모의 함수로 대체했습니다.
기준 코드(병합 전 `main`)에서는 위 시험 중 동작 변경을 단언하는 항목이 실패하고,
이 브랜치에서 통과합니다.

---

## 5. 남은 일

- 병합 뒤 운영 경로에서 3장 절차로 2026-11-17 이후 낙찰 결과를 재적재합니다(이 Task 범위 밖).
- 공고 API 도 같은 게이트웨이 제한을 공유하므로 7일 창으로 이미 맞췄습니다. 상한이 더 줄면
  `[07]` 분할 재시도가 자동으로 흡수하지만, 하루 구간에서도 `[07]` 이 나면 코드 변경이 필요합니다.
- 수요기관 정보(`ao/UsrInfoService02`)와 부정당제재 동기화는 다른 오퍼레이션이라 연 단위 창을
  그대로 두었습니다. 이 계열에서도 `[07]` 이 관측되면 같은 분할 처리를 적용해야 합니다.
