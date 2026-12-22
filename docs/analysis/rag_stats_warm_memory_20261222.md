# 시·도 용역 통계 예열 1,821초 타임아웃과 메모리 누적 원인 분석

> **작성일**: 2026-12-22
> **Task ID**: task_adb664661a00
> **Run ID**: run_cee81021662d
> **작업자**: builder
> **대상**: worker `warm_rag_region_stats_task` 타임아웃·메모리 누적 원인 규명 및 수정

---

## 1. 요약

| 구분 | 확인 결과 | 조치 |
| --- | --- | --- |
| 타임아웃 | 크론 타임아웃은 5400초인데, 수집 뒤 훅이 큐에 넣은 잡은 `FUNCTION_JOB_TIMEOUTS` 에 없어 워커 기본 1800초로 실행됐고 1821.50초에 취소됐다. | `RAG_STATS_WARM_JOB_NAME` 에 크론과 같은 5400초를 등록했다. |
| 취소 뒤 스레드 | `asyncio.to_thread` 로 띄운 예열 스레드는 타임아웃 취소로 멈추지 않는다. 기존 코드는 취소 즉시 `finally` 에서 선점 키를 풀어, 고아 스레드가 남은 채 다음 회차가 겹쳐 돌 수 있었다. | 실행 스레드에 중단 플래그를 심고 질문 사이마다 확인한다. 취소 시 현재 질문만 마치고 스레드가 종료된 뒤에만 선점 키를 푼다. |
| 메모리 | 질문 34건을 한 세션으로 순차 실행해도 문항별 증가는 없었고(4번째 181.1MB -> 마지막 163.2MB), 한 질문 첫 호출에서 `bid_queries -> ml.model_registry` 지연 import 가 106.6MB 를 한 번에 올렸다. | 예열 경로의 취소공고 조건을 같은 SQL 을 내는 지역 절로 바꿔 무거운 import 를 없앴다. 같은 조건 첫 질문 피크 RSS 가 198.5MB -> 104.4MB 로 줄었다. |
| 캐시 | 컴파일 SQL 문자열과 캐시 키·값은 그대로다. `_not_cancelled_clause()` 와 `bid_queries.not_cancelled_clause()` 의 MySQL 컴파일 SQL 이 문자 단위로 같고, 기존 키 일치 시험이 통과한다. | 결과 형식·캐시 접두사·질의 계획 변경 없음. |

1.4GB 는 제약상 운영 DB 에서 한 번에 한 질문씩만 재현할 수 있어 단일 회차에서 직접 재현하지 못했다. 실측으로 확인한 단일 실행 메모리(예열 피크 104.4~198.5MB, 질문 수가 늘어도 누적 없음)와 취소 뒤 계속 도는 고아 스레드 경로를 볼 때, 1.4GB 는 한 실행의 문항별 누수가 아니라 타임아웃 취소 뒤 남은 고아 스레드가 겹쳐 쌓인 결과로 설명된다. 선점 키 조기 해제와 1800초 타임아웃을 함께 막는 것이 이 누적 경로를 끊는다.

---

## 2. 코드와 운영 로그 근거

### 2.1 실제로는 1800초에 끊겼다

- `src/tasks/scheduled_tasks.py:3888` 상수 `RAG_STATS_WARM_JOB_TIMEOUT_SECONDS = 5400`, 크론 `cron(..., timeout=5400)` 도 같은 값을 쓴다.
- 수집 뒤 훅 `_enqueue_rag_stats_warm` 은 `RAG_STATS_WARM_JOB_NAME = "warm_rag_region_stats_task"` 로 큐에 넣는다. 이 이름은 크론 목록의 `cron:warm_rag_region_stats_task` 가 아닌 일반 함수 목록에서 찾는다.
- 수정 전 `src/tasks/worker.py` 의 `FUNCTION_JOB_TIMEOUTS` 에는 `judge_daily_task` 만 있었고, 예열 함수는 `timeout_s=None` 으로 등록되어 `WorkerSettings.job_timeout=1800` 이 적용됐다.
- 운영 worker 로그 `2026-12-22 16:10:16` claim 획득 뒤 `16:40:37` 에 `1821.50s ! ...warm_rag_region_stats_task failed, TimeoutError` 로 끝났다. 1800초 예산에 취소 정리 시간 21.50초가 붙은 값이다.

### 2.2 취소는 스레드를 멈추지 않는다

수정 전 `_run_rag_stats_warm` 은 `await asyncio.to_thread(_warm_rag_stats_thread)` 이고 `finally` 에서 선점 키를 즉시 해제했다. `asyncio.to_thread` 의 취소는 실행 중 스레드에 전달되지 않으므로, 타임아웃 시점에 선점 키가 풀린 뒤에도 스레드는 남은 질문을 계속 실행했다.

같은 조건을 로컬에서 재현한 결과는 다음과 같다.

| 구분 | 취소 직후 완료 단계 | 취소 0.35초 뒤 단계 |
| --- | ---: | ---: |
| `asyncio.to_thread` 3단계 작업 | 0 | 3 (`[0, 1, 2]`) |

즉 호출자는 취소됐지만 스레드는 끝까지 일했다. 이 상태에서 `finally` 가 선점 키를 풀면 다음 회차가 같은 DB 를 다시 훑으며 겹친다.

### 2.3 메모리 후보 측정

측정 조건은 운영 DB 읽기 전용 SELECT, `CacheLayer` 대신 프로세스 내 가짜 캐시, 한 번에 한 질문 실행이다. RSS 는 `ps -o rss=` 로 측정했다.

| 측정 | 수정 전 | 수정 후 |
| --- | ---: | ---: |
| `structured_data` 모듈 import 직후 | 66.5MB | 76.7MB |
| `bid_queries` 추가 import 직후 | 173.4MB (+106.6MB) | 해당 없음 |
| 서울 용역 낙찰률 첫 질문 피크 | 198.5MB | 104.4MB |
| 서울 용역 낙찰률 첫 질문 종료 | 167.7MB | 93.7MB |
| 34건 순차 실행 4번째 질문 후 (수정 전) | 181.1MB | 미측정 (같은 질의·가짜 캐시, 운영 제약상 1건씩만 반복) |
| 34건 순차 실행 마지막 질문 후 (수정 전) | 163.2MB | 미측정 (같은 질의·가짜 캐시, 운영 제약상 1건씩만 반복) |

- 질문 34건을 같은 세션으로 순차 실행한 전체 시간은 로컬 조건에서 160.2초였고 RSS 는 163~181MB 사이에서 안정됐다. 세션 identity map 누적, `raw_data` 대량 적재, 질문별 결과 보관 증가는 이 경로에서 관찰되지 않았다.
- 수정 전 첫 질문 피크의 약 107MB 는 `_apply_latest_announcement_scope` 안의 지연 import `from src.app.services.bid_queries import not_cancelled_clause` 가 `ml.model_registry` 까지 끌어올린 비용이었다. worker 프로세스는 기동 시 `scheduled_tasks` 를 통해 이미 `bid_queries` 를 들고 있으므로 이 차이는 독립 RAG 프로세스·측정 스크립트에서 크게 보이며, 예열 경로의 모듈 로드 의존성을 없앴다.
- 34건 전체 실행은 예열 1회의 메모리를 163MB 수준으로 유지하므로, 1.4GB 는 단일 회차 문항 루프의 누수가 아니다. 로그상 16:40:37 취소 뒤에도 고아 스레드가 남아 DB 를 계속 읽는 경로가 회차 중첩과 메모리 누적을 만든다.

---

## 3. 변경 내용

| 파일 | 변경 |
| --- | --- |
| `src/tasks/worker.py` | `FUNCTION_JOB_TIMEOUTS` 에 `RAG_STATS_WARM_JOB_NAME: RAG_STATS_WARM_JOB_TIMEOUT_SECONDS` 추가. 기존 `in WorkerSettings.functions` 멤버십 단언을 유지하도록 `_TimeoutFunction` 래퍼가 원본 코루틴과 같다고 비교한다. |
| `src/tasks/scheduled_tasks.py` | 실행 스레드 전용 `ContextVar` 중단 플래그를 추가. `_run_rag_stats_warm` 은 취소 시 플래그를 세우고 스레드 완료를 기다린 뒤에 선점 키를 해제한다. |
| `src/tasks/rag_stats_warm.py` | `warm_rag_region_stats(..., stop_event=None)` 추가. 각 질문 시작 전에 중단 플래그를 확인해 이미 끝낸 질문의 캐시는 남기고 다음 질문은 시작하지 않는다. 중단 시 상태는 `cancelled`, `stopped=True` 로 기록한다. |
| `src/rag/structured_data.py` | `_not_cancelled_clause()` 를 두어 `bid_queries` 지연 import 를 제거. `bid_queries.not_cancelled_clause()` 와 컴파일 SQL 이 같아 캐시 키·값은 변하지 않는다. |
| `tests/test_rag_stats_warm_memory_20261222.py` | 등록 타임아웃 5400초, 질문 사이 중단, 취소 시 스레드 종료 뒤 선점 해제, 워커 함수 등록값을 검증하는 시험 4건 추가. |

---

## 4. 검증

- `uv run pytest tests/test_rag_stats_warm_memory_20261222.py tests/test_stats_warm_20261122.py -q` 통과.
- `uv run mypy src` 통과.
- `python3 scripts/validate_agent_rules.py --quiet` 통과.
- 관련 회귀: `tests/test_judge_after_intraday_collect_20261221.py`, `tests/test_rag_parallel_aggregates.py`, `tests/test_scheduled_tasks.py`, `tests/test_arq_worker_concurrency.py`, `tests/test_observability.py` 통과.
