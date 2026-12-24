# Arq 스케줄러 및 기동 시 수집 따라잡기 운영 명세서

> **작성일**: 2026-09-03
> **상태**: 운영 정본
> **대상 모듈**: `src/tasks/worker.py`, `src/tasks/scheduled_tasks.py`, `src/app/core/config.py`

---

## 1. 개요

본 문서는 refac_bid_box 프로젝트의 정기 크론 스케줄 구조 및 워커 프로세스 오프라인 중 누락된 수집을 복구하기 위한 **기동 시 스케줄 따라잡기(Startup Catch-up)** 메커니즘을 정의합니다.

기존 모놀리식의 Harness 야간 파이프라인 및 Airflow 주간 재학습 DAG는 Arq 크론 기반 비동기 워커로 단일화되었습니다. 그러나 Arq 크론은 프로세스가 실행 중인 상태에서 정해진 시각(02:00 등)이 도래해야만 발화하며, 개발 장비 오프라인 등으로 워커가 중지되어 있는 동안 누락된 스케줄은 자동으로 소급 실행되지 않는 한계가 있었습니다.

이에 따라 프로세스 기동 시점에 마지막 수집 시각을 확인하고, 임계를 초과한 경우 누락된 수집을 안전하게 백그라운드로 보충 실행하는 따라잡기 메커니즘을 도입하였습니다.

---

## 2. 정기 크론 스케줄 구조

워커 프로세스는 `src.tasks.worker.WorkerSettings`에 정의된 크론 규칙에 따라 주기적인 자동화 작업을 수행합니다.

| 스케줄 태스크 | 발화 시각 | 기본 활성 여부 | 주요 작업 내용 |
| --- | --- | :---: | --- |
| `development_data_refresh_task` | 매일 02:00 | **True** | 개발 DB 최신화 (공고/낙찰 수집, KB 갱신, 상위 N/기관이력 집계) |
| `nightly_schedule_task` | 매일 02:00 | **False** | 운영 전체 야간 번들 (수집, KB, 예측, 전체 검증, 집계 갱신) |
| `weekly_retrain_task` | 매주 월 03:00 | **False** | 카테고리별 모델 자동 재학습 파이프라인 (fan-out) |
| `drift_monitor_task` | 매일 04:00 | **False** | 7일 윈도우 개찰 데이터 기반 다차원 PSI 드리프트 모니터링 |
| `backup_schedule_task` | 매일 03:00 | **False** | MySQL/ChromaDB/가중치 정기 통합 스냅샷 백업 |
| `intraday_collect_task` | 평일 07~20시 매시 10분 | **True** | 오늘(KST) 공고 4종과 면허제한·참가가능지역만 증분 수집, 설정 시각에 묶어 검색 색인 반영 |
| `intraday_collect_task` | 토·일 12:10 | **True** | 주말 낮 1회 증분 수집 (평일과 같은 범위), 검색 색인은 항상 반영 |

- `development_data_refresh_task`와 `nightly_schedule_task`는 상호 배타적입니다. `AUTOMATION_NIGHTLY_SCHEDULE_ENABLED=True`인 경우 `development_data_refresh_task`는 `skipped:nightly_schedule_enabled`로 안전하게 건너뜁니다.
- 개발 환경 및 도커 컴포즈 표준 구성에서는 가벼운 `development_data_refresh_task`가 기본 활성화(True)되며, 전체 검증·재학습을 수반하는 `nightly_schedule_task`는 비활성화(False)됩니다.
- `intraday_collect_task`는 `INTRADAY_COLLECT_ENABLED`(기본 True)로 끌 수 있습니다. 낙찰·개찰 결과 수집, KB 재구축, 대시보드 집계 재계산은 하지 않습니다.
- 검색 색인 반영 주기: `INTRADAY_SEARCH_INDEX_SYNC_TIMES`가 비면 모든 회차가 지금과 같은 인자(회차 시작 시각)로 색인합니다. `HH:MM` KST 목록(예: `10:10,15:10,20:10`)을 넣으면 평일에는 현재 시각이 목록에 있는지가 아니라 **마지막 성공 색인 이후 지나간 예정 시각이 있는지**로 판정합니다. 따라서 무거운 작업으로 회차를 건너뛰거나 색인이 실패하면 다음 수집 회차가 빠진 구간까지 대신 색인합니다. 주말 12:10 회차는 목록과 무관하게 항상 색인합니다.
- 색인 구간 시작은 마지막 성공 색인의 시작 시각에서 약간 겹치게 앞당깁니다. 성공 기록이 없거나 24시간보다 오래됐거나 조회에 실패하면 24시간 전으로 잡습니다. 색인 성공은 `schedule_run_log`의 별도 스케줄 이름(`intraday_search_index`)으로 남기고, 색인이 실패하면 성공으로 기록하지 않습니다. 이 별도 이름은 기존 감시·따라잡기 판정이 참조하지 않습니다.
- docker-compose worker 서비스는 컨테이너가 `.env`를 직접 읽지 않으므로 `INTRADAY_SEARCH_INDEX_SYNC_TIMES`를 빈 기본값으로 전달합니다. 운영에서 시각 목록을 켜려면 배포 환경의 환경변수로 지정합니다.
- 겹침 방지: 낮 수집은 무거운 작업 잠금이 잡혀 있으면 대기하지 않고 `skipped:heavy_task_running`으로 끝납니다. 수집 claim 키(`bidbox:schedule:collection_claim`)를 야간 수집·기동 따라잡기와 공유하고, 해제는 `finally`에서 자기 토큰으로만 수행합니다.
- 야간 누락일 계산과 기동 따라잡기 판정은 오늘(KST) 0시 이전 게시 공고만 체크포인트로 봅니다. 낮 수집분이 야간 슬롯 누락을 가리지 않습니다.
- 야간 낙찰 결과 수집은 등록일시보다 늦게 API 에 노출되는 결과를 놓치지 않도록, 체크포인트와 무관하게 최근 14일(어제 포함) 구간을 매일 다시 받습니다. 적재는 INSERT IGNORE 라 중복 행이 생기지 않으며, 공고만 받는 낮 수집과 개찰결과 수집 구간은 바뀌지 않습니다.
- 회차 관측: 완료 시 `낮 시간 증분 수집 완료: 공고 N건, 색인 M건, API 요청 R회(429 Q회), 수집 X초, 색인 Y초` 한 줄을 남기고, 반환 dict 에 `api_requests`, `api_rate_limited`, `collect_seconds`(collect_bids 구간), `sync_seconds`(sync_search_index 구간)를 더합니다. 호출 계수는 `api_collector.api_call_counter()` 컨텍스트 안에서 발생한 요청만 세므로, 동시에 도는 야간 수집·소급 스크립트의 호출은 섞이지 않습니다.

---

## 3. 기동 시 수집 따라잡기 및 공통 Redis 원자 claim 아키텍처

```mermaid
flowchart TD
    A["수집 진입점 발화<br/>(정규 cron 또는 기동 catch-up)"] --> B["acquire_schedule_claim<br/>(RedisConnection 직접 사용)"]
    B --> C{"Redis 연결 가능 여부"}
    C -- 불가/명령예외 --> D["fail-closed: failed (작업 차단)"]
    C -- 연결 정상 --> E{"SET NX EX<br/>(bidbox:schedule:collection_claim)"}
    E -- 이미 선점됨 (None) --> F["skipped: already_claimed (중복 차단)"]
    E -- 획득 성공 (True) --> G["_create_scheduled_execution"]
    G --> H["run_automation_pipeline 실행"]
    H --> I["후속 집계 (상위 N, 기관 이력) 갱신"]
    I --> J["성공 시 claim 해제 (bidbox:schedule:collection_claim)<br/>실패 시 claim 유지"]
    A -. 기동 catch-up 완료 시 .-> K["쿨다운 키 기록 (bidbox:schedule:catchup_cooldown)<br/>성공/실패 무관 6시간 유지"]
```

### 3.1 6대 설계 원칙

1. **명시적 활성화 (Disabled by Default)**:
   - 기동만으로 대량의 공고/낙찰 데이터를 외부 API로부터 수집하는 무거운 작업이 자동 발화되는 것은 의도치 않은 리소스 점유를 유발합니다.
   - 따라서 `AUTOMATION_SCHEDULE_CATCHUP_ENABLED`의 기본값은 `False`이며, 컨테이너 환경변수나 `.env`를 통해 명시적으로 켠 경우에만 동작합니다.

2. **Redis SET NX EX 기반 공통 원자 claim 및 쿨다운 키 분리 (Atomic Claim & Distinct Cooldown Key)**:
   - `CacheLayer`는 Redis 장애 시 프로세스 로컬 메모리로 degrade하므로 분산 단일 실행 가드로 사용할 수 없습니다.
   - 따라서 `RedisConnection`을 직접 사용하여 `SET bidbox:schedule:collection_claim payload EX {ttl} NX` 단일 원자 명령으로 실행 권한을 선점합니다.
   - 각 실행은 획득 시 발급되는 UUID 고유 소유 토큰(`token`)을 payload에 포함합니다.
   - 해제(`release_schedule_claim`)는 단순 DEL이나 GET 후 DEL 조합이 아니라 Redis Lua 스크립트(`RELEASE_SCHEDULE_CLAIM_SCRIPT`)를 통한 **단일 원자 비교-삭제**로 수행됩니다. 이를 통해 이전 실행(stale owner)이 지연 후 완료될 때 TTL 만료 뒤 새로 생성된 후속 실행의 claim을 잘못 삭제하는 경합을 원천 차단합니다.
   - **키 분리 원칙**: 동시 실행 방지용 임대(lease) 키(`bidbox:schedule:collection_claim`)와 재시작 폭주 방지용 쿨다운 키(`bidbox:schedule:catchup_cooldown`)는 수명과 목적이 완전히 다르므로 서로 다른 키로 분리하여 관리합니다.

3. **공통 정규 진입점 단일 가드 (Shared Entrypoint Guard & Zero Self-Collision)**:
   - 정규 cron 2종(`nightly_schedule_task`, `development_data_refresh_task`)과 기동 따라잡기가 동일한 claim 키(`bidbox:schedule:collection_claim`)와 TTL 계약을 공유합니다.
   - 따라잡기 진입점(`run_schedule_catchup_task`)은 바깥에서 별도로 claim을 획득하지 않고 호출 대상 스케줄 태스크 내부의 원자 claim을 그대로 재사용하여 자기 충돌(self-collision)과 우회 경로를 방지합니다.

4. **Redis 장애 시 무조건 차단 (Fail-Closed Policy)**:
   - Redis 서버 미가용, 연결 순단, 타임아웃, 명령 오류 발생 시 작업을 허용(fail-open)하지 않고 즉시 작업을 중단(fail-closed, `redis_unavailable` / `command_error`)합니다.
   - `run_automation_pipeline` 및 후속 집계 함수가 절대 호출되지 않도록 엄격히 보장합니다.

5. **비차단 백그라운드 기동 (Non-blocking Startup)**:
   - 데이터 수집 및 집계 파이프라인은 네트워크 및 DB 상황에 따라 수십 분이 소요될 수 있습니다.
   - 워커의 `_on_startup` 훅에서 동기(`await`)로 대기하지 않고, `asyncio.create_task`를 통해 비동기 백그라운드 태스크로 분리 실행합니다.
   - 따라잡기 작업 중 예외가 발생하더라도 워커 프로세스의 생존과 다른 Arq 큐 작업 처리에 일절 영향을 주지 않도록 예외를 완전 격리합니다.

6. **성공 시 claim 해제 및 쿨다운 키의 독립적 수명 보장 (Claim Release vs Cooldown Preservation)**:
   - 외부 API 장애, 네트워크 순단 등으로 수집이 실패한 상태에서 워커 컨테이너가 재시작을 반복할 경우, 매 기동마다 수집을 재시도하여 외부 API 쿼터를 소진하거나 부하를 가중시키는 사고가 발생할 수 있습니다.
   - 파이프라인 실행 중 예외 발생뿐만 아니라, 파이프라인이 예외 없이 `status=failed` 또는 `partial` 결과 dict를 반환한 경우, 그리고 후속 집계 실패로 `partial_success`가 된 경우에도 claim 키를 해제하지 않고 유지합니다.
   - 파이프라인 및 후속 집계가 정상 완료(`status == "success"`)되면 자기 토큰으로 claim 키(`bidbox:schedule:collection_claim`)만 해제합니다.
   - 기동 따라잡기 시도가 완료되면 성공/실패 여부와 무관하게 `finally` 블록에서 쿨다운 키(`bidbox:schedule:catchup_cooldown`)를 독립적으로 기록합니다. 태스크 성공 시의 claim 해제는 claim 키에만 적용되고 쿨다운 키를 절대 삭제하지 않으므로, 성공 후에도 TTL(`AUTOMATION_SCHEDULE_CATCHUP_COOLDOWN_HOURS`, 기본 6시간) 동안 재시작 루프에 의한 중복 수집이 완벽히 방어됩니다.

### 3.2 놓친 크론 슬롯 판정 (Missed Schedule Slot)

기동 따라잡기의 정본 발화 조건은 **마지막으로 지나간 매일 02:00 크론 슬롯 이후 수집이 있었는지**입니다. 경과 시간 임계치(`AUTOMATION_SCHEDULE_CATCHUP_THRESHOLD_HOURS`)만 보면 스택 오프라인으로 02:00 수집이 빠져도 경과 24시간 미만이면 건너뛰는 문제가 있습니다.

판정 로직:
1. 현재 시각(`now`)이 오늘 02:00 이후이면 마지막 슬롯은 **오늘 02:00**, 이전이면 **어제 02:00**입니다.
2. 슬롯 시각은 워커 크론과 동일한 naive 시각(UTC)으로 계산합니다.
3. `latest_collected_at`이 마지막 슬롯보다 이전이면 `reason=missed_schedule`로 발화합니다.
4. 슬롯 이후 수집이 있으면 기존 경과 시간 임계치 판정으로 넘어갑니다.
5. 쿨다운(`in_cooldown`)은 슬롯 누락 판정보다 먼저 확인하여 재시작 루프를 방어합니다.

---

## 4. 환경 변수 및 설정 명세

| 설정 키 | 타입 | 기본값 | 설명 |
| --- | :---: | :---: | --- |
| `AUTOMATION_DATA_REFRESH_SCHEDULE_ENABLED` | bool | `True` | 개발 DB 최신화 크론 활성화 (기본 경로) |
| `AUTOMATION_NIGHTLY_SCHEDULE_ENABLED` | bool | `False` | 운영 전체 야간 번들 크론 활성화 |
| `AUTOMATION_SCHEDULE_CATCHUP_ENABLED` | bool | `False` | 기동 시 누락 수집 따라잡기 활성화 |
| `AUTOMATION_SCHEDULE_CATCHUP_THRESHOLD_HOURS` | int | `24` | 수집 누락 판정 기준 경과 시간 (시간 단위, 슬롯 누락 미발화 시 백스톱) |
| `AUTOMATION_SCHEDULE_CATCHUP_COOLDOWN_HOURS` | int | `6` | 재시작 루프 방어 재시도 쿨다운 (시간 단위) |
| `INTRADAY_SEARCH_INDEX_SYNC_TIMES` | str | `(빈 값)` | 낮 시간 수집 뒤 검색 색인 반영을 묶을 KST 시각 목록(`HH:MM`, 쉼표 구분). 비면 매 회차 색인, 잘못된 값은 설정 로드에서 거부 |

---

## 5. 관측성 및 실행 이력 추적

따라잡기 판정 및 실행 결과는 구조화 로그와 Redis 캐시 상태 원장에 완벽히 기록됩니다.

1. **구조화 로그**:
   - 판정 시점: `스케줄 따라잡기 판정: needed={bool}, reason={str}, details={dict}`
   - 실행 착수: `스케줄 따라잡기 실행 시작 (target_task={task}, details={dict})`
   - 판단 근거(마지막 수집 시각, 경과 시간, 임계값 등)가 항상 로그에 명시되어 사후 감사(Audit)가 가능합니다.

2. **Redis 상태 원장, 단일 실행 claim 및 catch-up 쿨다운 키**:
   - 실행 claim 키: `bidbox:schedule:collection_claim` (SET NX EX, TTL 기본 6시간)
     - 페이로드 스키마:
       ```json
       {
         "owner": "nightly_schedule",
         "token": "4f9b8c2e0a1b4c6d8e9f0a1b2c3d4e5f",
         "claimed_at": "2026-09-03T02:00:00+00:00",
         "ttl": 21600
       }
       ```
     - 역할: `nightly_schedule_task`, `development_data_refresh_task`, 기동 따라잡기가 공통 사용하는 분산 실행 lease
     - 분산 환경 다중 워커 및 동시 스케줄 발화 시 단일 실행 보장
     - Redis 장애 시 fail-closed 정책으로 비정상 중복 수집 원천 차단
     - 정상 완료 시 자기 토큰 비교를 통한 원자적 해제 (`RELEASE_SCHEDULE_CLAIM_SCRIPT`), 실패 시 TTL 만료까지 유지
   - 기동 catch-up 쿨다운 키: `bidbox:schedule:catchup_cooldown` (SET EX, TTL 기본 6시간)
     - 페이로드 스키마:
       ```json
       {
         "attempted_at": "2026-09-03T18:45:00+00:00",
         "ttl": 21600
       }
       ```
     - 역할: 기동 시 catch-up 시도 완료 후 재시작 루프 방어 쿨다운 마커
     - `run_schedule_catchup_task` 실행 완료 시 성공/실패와 무관하게 항상 기록
     - 태스크 성공 시 claim 해제와 무관하게 TTL 동안 독립적으로 유지
   - 스케줄 결과 원장 키: `bidbox:worker:schedules`
   - 필드 `schedule_catchup`:
     ```json
     {
       "last_run_at": "2026-09-03T18:45:00+00:00",
       "success": true
     }
     ```

---

## 6. 워커 강제 종료로 남은 자동화 실행 정리

워커 프로세스가 메모리 부족 등으로 강제 종료되면 `pipeline_executions` 행의 `status` 는 `running` 에서 바뀌지 않는다. 상태 갱신은 작업이 정상 종료하거나 예외를 잡았을 때만 돌기 때문이다. 이를 정리하는 기능은 데이터 변경을 동반하므로 기본값을 꺼 둔다.

### 6.1 설정

| 설정 키 | 기본값 | 역할 |
| --- | :---: | --- |
| `AUTOMATION_STALE_CLEANUP_ENABLED` | `False` | 워커 기동 시 한 번 정리 실행. 꺼져 있으면 대상 건수만 로그에 남기고 어떤 행도 바꾸지 않는다 |
| `AUTOMATION_STALE_CLEANUP_GRACE_SECONDS` | `1800` | 실행 종류별 최대 실행 시간에 더하는 여유 시간(초) |

### 6.2 대상 판정

1. `status == "running"` 이고 `started_at` 과 `run_mode` 가 있는 행만 검토한다.
2. 실행 종류별 최대 실행 시간(기본 1800초, 무거운 실행 모드 10800초)에 여유 시간을 더한 값을 경과했을 때만 후보로 본다. 경계값과 같으면 최근 실행으로 남긴다.
3. 다음 진행 증거가 하나라도 있으면 실제로 도는 실행으로 보고 건드리지 않는다.
   - 같은 프로세스의 무거운 작업 잠금(`heavy_task_guard`)
   - Redis 스케줄 claim(`bidbox:schedule:collection_claim`, `bidbox:schedule:weekly_retrain_claim`)
   - Arq 진행 표시(`arq:in-progress:<job_id>`) 또는 대기열 잔존(`arq:queue`)
4. Redis 조회 실패, 최대 실행 시간을 모르는 `run_mode`, 시작 시각 누락처럼 진행 여부를 확인할 수 없으면 건드리지 않는다.
5. 대상이면 `status` 를 `failed`, `ended_at` 을 현재 시각으로 바꾸고 `logs_summary` 와 `raw_status_payload.stale_execution_cleanup` 에 이유를 남긴다. 기존 `raw_status_payload` 키와 `started_at` 은 보존하며, `status == "running"` 조건을 붙여 원자적으로 갱신한다.

### 6.3 미리보기

쓰기 없이 바뀔 행의 실행 식별자, 시작 시각, 이유를 JSON 으로 출력한다. 테이블과 컬럼은 바꾸지 않았으므로 별도 마이그레이션이 필요 없다.

```sh
uv run python scripts/automation_stale_preview.py
uv run python scripts/automation_stale_preview.py --now 2026-12-23T12:00:00
```

---

## 7. 워커 강제 종료로 남은 스케줄 실행 기록 복구

스케줄 실행 기록은 태스크가 끝날 때 한 번만 남으므로, 프로세스가 SIGKILL 등으로 사라지면 `schedule_run_log` 에 아무 행도 남지 않는다. 실행 시작 시 Redis 에 실행 표식을 남기고, 다음 기동 또는 하트비트 반복에서 주인이 사라진 표식을 찾아 실패 기록과 알림을 남긴다.

### 7.1 Redis 표식

| 키 | TTL | 내용 |
| --- | :---: | --- |
| `bidbox:schedule:run:<schedule_name>:<run_id>` | 24시간 | 스케줄 이름, 시작 시각(UTC naive), worker 식별자, 실행별 고유 id |
| `bidbox:worker:alive:<worker_id>` | 하트비트 간격의 4배(최소 600초) | worker 생존 표식. 일반·백업 worker 모두 `record_worker_heartbeat` 에서 갱신 |

실행 표식 TTL 은 가장 긴 스케줄 타임아웃(3시간)보다 길게 둔다. 표식 키는 실행별로 따로 두어 같은 스케줄이 겹쳐 돌 수 있다. DB 테이블과 컬럼은 바꾸지 않는다.

### 7.2 판정과 선점

1. 탐지기는 `_on_startup`, `_on_backup_startup`, `_heartbeat_loop` 에서 이벤트 루프 밖 스레드로 실행한다.
2. Redis 를 `SCAN` 으로 훑어 실행 표식을 읽는다. 자기 worker 의 실행 표식은 생존 표식이 없어도 절대 선점하지 않는다.
3. 다른 worker 의 실행은 생존 표식이 한 번 보이지 않았다고 바로 강제 종료로 판정하지 않는다. 프로세스 메모리에 단조 시계로 처음 보지 못한 시각을 기억하고, 하트비트 간격 이상 떨어진 뒤의 탐지에서도 보이지 않을 때만 선점한다. 중간에 생존 표식이 확인되면 기억을 지운다. 기동 직후 탐지와 첫 하트비트 탐지가 거의 동시에 돌아도 두 번으로 세지 않는다.
4. 같은 컨테이너가 바로 재시작해 이전 생존 표식이 남아 있어도 TTL(최소 600초)이 지나면 뒤이은 반복에서 찾는다. 최소 TTL 은 Mac 잠자기, 이벤트 루프를 오래 막는 작업, Redis 재시작 뒤의 짧은 생존 표식 부재를 견디기 위한 것이다.
5. 표식 삭제(`DEL`)가 1을 돌려준 탐지기만 기록과 알림을 수행해, 두 탐지기가 동시에 찾아도 한 번만 남는다.
6. 선점한 뒤 기록하기 전에 `schedule_run_log` 에 같은 `schedule_name`, 같은 `worker_id`, 시작 시각 차이 1초 이내(MySQL DATETIME 초 단위 반올림)인 행이 있으면 기록과 알림을 모두 하지 않는다. 끝 처리에서 표식 삭제가 Redis 순간 장애로 실패해 표식이 남은 완료 실행의 중복 오탐을 막는다. 이 조회가 실패하면 기록과 알림을 진행한다.
7. 선점한 실행마다 `schedule_run_log` 한 행(`success=False`, `status="killed"`, 시작 시각은 표식 값)과 기존 notifier 의 `notify_task_failure` 알림 한 번을 남긴다. 기록 실패와 알림 실패는 서로를 막지 않는다.
8. Redis 를 쓸 수 없으면 아무것도 실패로 처리하지 않으며 작업과 워커 기동을 막지 않는다. `CacheLayer` 의 메모리 대체값은 판정에 쓰지 않는다. `automation_stale_cleanup` 설정과 동작은 건드리지 않는다.
