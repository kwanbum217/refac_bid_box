# Meilisearch 볼륨 22.5GB·메모리 6GB·CPU 다코어 원인 감사 (2026-12-22)

> 작성일: 2026-12-22
> 대상: `docker-compose.yml` meilisearch 서비스, `src/app/services/search_index.py`, `src/tasks/automation_tasks.py`, `src/tasks/automation_steps.py`, `src/tasks/scheduled_tasks.py`
> 범위: 코드·읽기 전용 자료 조사와 문서화만 수행했습니다. 코드·설정·색인·볼륨은 변경하지 않았습니다.
> 자료: 저장소 코드, 읽기 전용 MySQL 조회(`scripts/db_readonly_query.py`), 기존 실측 문서, 코디네이터 제공 docker stats·볼륨 분해 스냅숏(2026-12-22 22:53 KST)

---

## 1. 결론 요약

| 증상 | 판정 | 핵심 근거 | 신뢰도 |
| --- | --- | --- | --- |
| 볼륨 24.3GB, 단일 색인 `data.mdb` 22.5GB | 정상 규모의 색인 본체다. 반복 재색인·삭제 잔존·작업 이력 누적으로 부풀었다는 증거는 없다 | 색인 대상 문서 8,519,257건(공고 5,002,466 + 낙찰 3,516,791). 빈 볼륨 1회 재색인 실측이 8,318,760건에 23.3GB였고 현재가 더 크지 않다 | 확인(문서 수·실측 문서), 엔진 내부 배분은 추정 |
| 메모리 6.24GiB(한도 9.7GiB 공유) | 힙 누수가 아니라 22.5GB LMDB 파일의 mmap 상주 페이지로 해석된다. 색인 작업이 돌았다면 Meilisearch 기본 색인 메모리 예산(가용 RAM 2/3 ≈ 6.4GiB)과도 근접한다 | 과거 실측 Meilisearch RSS 7.4GB, 22.5GB 색인이 VM 메모리보다 큼 | 추정(Meili API 401로 프로세스 메모리 분해 미확인) |
| CPU 다코어(25%, 24코어 기준 약 6코어) | 색인 작업 중에는 정상적으로 설명된다. compose에 스레드·메모리·CPU 상한이 없어 엔진 기본값(색인 스레드=가용 코어 전체, 색인 메모리=가용 RAM 2/3)을 그대로 쓴다 | `docker-compose.yml` 266~277행에 `MEILI_MAX_INDEXING_*`·`cpus`·`mem_limit` 없음. 엔진 기본값은 Meilisearch 1.14 문서 기준 | 제한 없음은 확인, 당시 CPU 주체는 미확인 |

요약: 22.5GB는 852만 문서를 공고·낙찰 한 색인에 담는 현재 설정의 자연 크기이고, 6.24GiB는 그 파일의 mmap 페이지가 상주한 값이다. CPU 다코어는 색인 작업이 있을 때만 설명되며, 조사 시점(22:53 KST)의 DB 실행 기록에는 앱이 유발한 색인 동기화가 없었다. Meilisearch API가 인증 없이 401을 돌려 task 대기열·인덱스 통계를 읽지 못해, 당시 CPU가 엔진 자체 작업(남은 task 처리 등)이었는지는 확인하지 못했다.

---

## 2. 측정 자료와 환경

| 항목 | 값 | 출처 |
| --- | --- | --- |
| Docker 볼륨 `meilisearch_data` | 24.3GB | 코디네이터 스냅숏 |
| `/meili_data/data.ms` | 22.6GB | 코디네이터 스냅숏 |
| `data.ms/indexes/fb3241d8-...` (단일 색인) | 22.5GB | 코디네이터 스냅숏 |
| Meilisearch 컨테이너 메모리 / CPU | 6.24GiB / 25%(한도 9.7GiB 공유) | 코디네이터 스냅숏(2026-12-22 22:53 KST) |
| 엔진 이미지 | `getmeili/meilisearch:v1.14` | `docker-compose.yml:268` |
| 색인 UID | `bid_records` (공고·낙찰 결과 합본) | `src/app/services/search_index.py:35` |
| Meili API 접근 | `GET /health` 200 `available`, `GET /indexes` 401 `missing_authorization_header` | 이번 조사에서 직접 시도. 이후 API 조회 중단 |

`data.ms` 22.6GB 중 색인 디렉터리가 22.5GB이므로 작업 이력(`tasks`), 인증, 갱신 임시 파일을 합친 나머지는 0.1GB 미만이다. 작업 대기열·태스크 이력이 디스크 22.5GB에 기여한 몫은 최대 0.1GB다.

### 2.1 MySQL 읽기 전용 실측

| 질의 대상 | 값 |
| --- | --- |
| `bid_announcements` 전체 행(2015-01-01~2026-12-22) | 5,655,473 |
| `bid_announcements`의 `(bid_ntce_no, category)` 고유 쌍 = 색인 공고 문서 수 | 5,002,466 |
| `bid_results` 전체 행 = 색인 낙찰 문서 수 | 3,516,791 |
| 색인 대상 문서 합계 | 8,519,257 |
| 최근 30일 공고 행 / 고유 쌍 | 58,893 / 52,931 |
| 최근 30일 낙찰 결과 | 29,254 |
| 최근 7일 `collected_at` 공고 행 | 10,782 |
| `pipeline_executions`: `development_data_refresh` | 101회, 최근 30일 39회, 최근 2026-12-21 17:00 UTC(02:00 KST) |
| `pipeline_executions`: `manual_full` / `nightly_schedule` | 2회(2026-07-31) / 0회 |

문서 수 산출 근거: 공고는 `latest_announcement_filter`로 `(공고번호, 업무구분)`마다 최신 차수 1건만 문서가 되고(`src/app/services/search_index.py:434-442`, `docs/handoff/handoff_20261125_close.md:8`), 낙찰은 `bid_results` 전 행이 문서가 된다(`src/app/services/search_index.py:624-632`).

### 2.2 2026-12-22 22:53 KST 기동 시각의 실행 기록

| schedule_name | 결과 | 시작(UTC) | 시간 |
| --- | --- | --- | --- |
| `schedule_catchup` | skipped | 2026-12-22 13:53:39 | 2.6초 |
| `home_summary_warm` | success | 2026-12-22 13:53:39 | 2.2초 |
| `rag_stats_warm` | success | 2026-12-22 13:53:39 | 901초 |
| `intraday_collect` (마지막) | success | 2026-12-22 08:10:01 | 89초 |

이 시각 신규 `pipeline_executions` 행은 없다. `rag_stats_warm`은 시·도 용역 통계 SQL 집계 캐시 예열이고 Meilisearch를 쓰지 않는다(`src/tasks/rag_stats_warm.py:1-13`, `src/tasks/rag_stats_warm.py:101-152`). `home_summary_warm`도 DB 집계다. 즉 앱·워커 쪽에서 22:53 KST에 Meilisearch 색인을 시작한 기록은 없다.

---

## 3. 디스크 22.5GB 원인

### 3.1 문서 규모가 기준선을 만든다 (확인)

색인 대상은 852만 문서다. 이 규모에서 22.5GB는 문서당 2,641바이트다.

| 시점 | 문서 수 | 색인 크기 | 문서당 | 출처 |
| --- | --- | --- | --- | --- |
| 2026-09-22 | 8,318,760 추정 동일 | 21.8GB | 2,632B | `docs/ops/rpo_rto_policy.md:52` |
| 2026-09-25 | 8,318,760 | 23.3GB | 2,801B | `docs/ops/rpo_rto_policy.md:52`, `docs/handoff/session_20260925_handoff_parallel_and_rto_drill.md:59` |
| 2026-11-24 | 약 843만 | 23.7GB | 2,812B | `docs/analysis/meili_ranking_sort_first_20261124.md:19`, `docs/handoff/handoff_20261124_close.md:80` |
| 2026-12-05 | 8,454,518 | - | - | `docs/handoff/handoff_20261205_close.md:38` |
| 현재 | 8,519,257 | 22.5GB | 2,641B | 이번 조사 |

09-25 실측은 빈 전용 볼륨·임시 컨테이너에서 한 번에 적재한 값이다(`docs/ops/rpo_rto_policy.md:52`). 현재 값이 그보다 크지 않으므로, 볼륨이 재색인 이력 때문에 기준선을 넘어 커졌다고 볼 근거가 없다.

### 3.2 문서 원문보다 엔진 부속 자료가 대부분이다 (일부 추정)

DB 최근 30일 표본 기준 문서에 들어가는 텍스트 평균은 공고 67자, 낙찰 69자다(`bid_ntce_nm`, `dminstt_nm`, `ntce_instt_nm`, `bidwinnr_nm`, `bid_ntce_no`, `category` 합). 필드 구성은 `src/app/services/search_index.py:95-186`에 있다.

| 구분 | 값 |
| --- | --- |
| 문서 원문 JSON 추정 | 공고 약 0.6KB, 낙찰 약 0.5KB, 가중 평균 약 0.58KB |
| 문서 원문 전체 추정 | 약 4.8GB (8,519,257건 × 0.58KB) |
| 실제 색인 / 문서 | 2,641B |
| 원문 대비 배율 | 약 4.6배 |

원문 대비 4.6배는 엔진의 역색인, 필터용 facet DB, 정렬 DB가 만든 몫이다(배율은 산술 확인, DB별 용량 배분은 엔진 내부라 미확인). 설정은 다음과 같다(`src/app/services/search_index.py:214-258`).

| 설정 | 내용 | 크기 관점 |
| --- | --- | --- |
| `searchableAttributes` | `bid_ntce_nm`, `bid_ntce_no`, `dminstt_nm`, `ntce_instt_nm`, `bidwinnr_nm` | 852만 문서 × 한글 텍스트 5개 필드의 토큰 역색인 |
| `filterableAttributes` | `dataset`, `category`, `qualification`, `qualification_analyzable`, `is_cancelled`, `is_private_contract`, `region_codes`, `participation_region_codes`, `license_codes`, `sucsf_bid_rate`, `filter_amount` | 값마다 facet 항목. `sucsf_bid_rate`(낙찰 352만 문서에서 문서마다 다른 소수), `filter_amount`(공고 금액, 사실상 유일)가 고카디널리티라 facet 키가 수백만 개 |
| `sortableAttributes` | `bid_ntce_dt`, `bid_clse_dt`, `base_amount`, `rl_openg_dt`, `sucsf_bid_amt`, `sucsf_bid_rate`, `region_rank`, `source_id` | 정렬 속성 8개마다 전 문서 항목. `source_id`는 문서마다 유일(852만 키) |
| `pagination.maxTotalHits` | `INDEX_MAX_TOTAL_HITS = 10_000_000` (`search_index.py:58`) | 문서 수 8,519,257보다 커서 사실상 상한이 없다. exact count·깊은 offset 계산 시 전량 범위 비용 |

목록 요청은 `search` 한 번(`estimatedTotalHits` 사용, 별도 exact count 없음, `src/app/services/search_index.py:390-410`)이고 결과는 300초 캐시한다(`src/app/services/bid_queries.py:131`). exact `count(dataset=...)`는 일일 점검의 패리티 검사에서만 호출된다(`src/app/services/search_index_parity.py:94-95`, `src/tasks/scheduled_tasks.py:756`).

### 3.3 반복 전체 재색인: 이력은 많지만 볼륨을 키우지 않았다 (확인)

전체 재색인은 `scripts/sync_search_index.py`로 1,000건 배치를 852만/1,000 ≈ 8,520번 POST하며 약 45분 걸린다(`src/app/services/search_index.py:56`, `docs/handoff/handoff_20261110_session_close.md:15`). 문서 ID가 안정 ID(`announcement_{category}_{bid_ntce_no}`, `result_{id}`)라 새 차수는 기존 문서를 교체한다(`src/app/services/search_index.py:121-123`, `163-165`).

문서로 확인되는 전체 재색인 이력은 2026-09-23, 09-25, 11-09/10, 11-11, 11-22, 11-25, 12-05, 12-06이고 11-10에는 두 번째 재색인이 25%에서 중단됐다(`docs/handoff/handoff_20261109_session_close.md:18`, `docs/handoff/session_20260923c_qualification_badge_and_filter.md:47`, `docs/handoff/handoff_20261110_session_close.md:45`, `docs/handoff/handoff_20261111_session_close.md:47`, `docs/handoff/handoff_20261125_close.md:8`, `docs/handoff/handoff_20261205_close.md:38`, `docs/handoff/handoff_20261206_close.md:47`).

전체 재색인은 upsert만 하고 삭제하지 않는다(`src/app/services/search_index.py:607-641`). 삭제 정리는 별도 수동 스크립트이고 기본이 dry-run이다(`scripts/sync_search_index_deletions.py:215-258`). 그런데도 현재 22.5GB는 빈 볼륨 1회 적재 실측 23.3GB(8,318,760건)보다 작다. 즉 LMDB가 삭제·갱신 페이지를 회수하지 못해 파일이 계속 커졌다는 설명은 증거와 맞지 않는다. 중단된 재색인 1건도 업서트 중단이라 이후 적재로 덮인다(`docs/handoff/handoff_20261110_session_close.md:45`).

위험 경로 하나는 코드에 있다. `nightly_schedule`과 `manual_full` 실행 모드는 `search` 스텝이 있는데(`src/tasks/run_mode_matrix.py:15-17`) `collected_since`(최근 24시간)는 `refresh_data`에만 준다(`src/tasks/automation_tasks.py:230-232`). 따라서 이 두 모드의 `search`는 `sync_search_index(db, collected_since=None)`로 852만 문서 전체를 다시 upsert한다(`src/tasks/automation_steps.py:127-136`). 현재 기본값은 `AUTOMATION_NIGHTLY_SCHEDULE_ENABLED = False`(`src/app/core/config.py:85`)이고 `pipeline_executions`에 `nightly_schedule` 실행이 0회, `manual_full`은 2026-07-31 2회뿐이라 이 경로는 최근 운영에서 돌지 않았다. 다만 `.env`에서 야간 스케줄을 켜면 매일 02:00 KST에 852만 문서 전량 재적재가 발생한다.

### 3.4 현재 정기 증분 동기화 (확인)

```mermaid
flowchart LR
    A["intraday_collect (평일 07:10~20:10 매시)"] -->|"collected_since=시작시각"| C["sync_search_index"]
    B["development_data_refresh (매일 02:00 KST)"] -->|"collected_since=24시간 전"| C
    C -->|"1,000건 배치 POST"| D["Meilisearch bid_records 색인"]
    D --> E["data.mdb 22.5GB"]
    F["수동 스크립트 / manual_full / nightly_schedule"] -->|"collected_since 없음 = 852만 건"| C
```

| 경로 | 주기 | `collected_since` | 실측 규모 |
| --- | --- | --- | --- |
| `development_data_refresh` | 매일 02:00 KST (`src/tasks/worker.py:572-578`, DB 기록 17:00 UTC) | 24시간 전 (`src/tasks/automation_tasks.py:230-232`) | 24시간 창 약 공고 1,540행 + 낙찰 1,000건 |
| `intraday_collect` | 평일 07:10~20:10 매시 10분, 주말 12:10 (`src/tasks/worker.py:705-720`) | 회차 시작 시각(`src/tasks/scheduled_tasks.py:2139-2150`, `2296-2304`) | 그날 그 회차 수집분 |
| 전체 | - | 없음 | 8,520,000건, 약 45분 |

최근 30일 `development_data_refresh`는 39회(예정 30회 + 재시도·수동 9회)지만 모두 24시간 창이다. 하루 증분은 색인 852만 건의 0.03% 수준이라 22.5GB를 설명하는 성장 요인이 아니다.

### 3.5 데이터가 있는 22.5GB의 구성 요약

- 문서 852만 건 × 2.64KB/문서(원문 0.58KB + 역색인·facet·정렬 DB 약 4.6배) = 22.5GB (산술 확인, 배분 추정).
- 작업 대기열·태스크 이력·인증: 0.1GB 미만 (확인).
- 고아 문서(DB에서 사라졌으나 색인에 남은 문서): 수동 삭제 스크립트만 있어 존재할 수 있으나 개수 미확인. 빈 볼륨 재적재 실측 대비 초과분이 없어 22.5GB의 주 원인은 아니라고 본다.

---

## 4. 메모리 6.24GiB 원인

1. 색인 파일이 컨테이너 메모리 한도보다 크다. 22.5GB `data.mdb`를 Meilisearch가 mmap으로 열고, 검색·집계가 닿은 페이지는 RSS에 잡힌다. 6.24GiB는 파일의 약 28%이고 한도 9.7GiB의 약 64%다. 과거에도 같은 구조가 관찰됐다: 색인 23.7GB가 Docker VM 메모리 17.5GB에 다 올라가지 못하고 Meilisearch가 7.4GB를 썼으며, 첫 검색이 디스크 읽기로 13~1,417ms였다(`docs/handoff/handoff_20261124_close.md:80`). 이후 VM 메모리를 20GiB로 늘렸다(`docs/handoff/handoff_20261125_close.md:50`, `docs/handoff/handoff_20261129_close.md:76`).
2. 색인 작업 중 메모리 예산도 6.24GiB와 겹친다. Meilisearch 1.14는 `MEILI_MAX_INDEXING_MEMORY`를 주지 않으면 가용 RAM의 2/3를 색인 메모리 예산으로 쓴다(엔진 문서 기본값, 실측 아님). 한도 9.7GiB 기준 2/3는 6.47GiB로 관찰값 6.24GiB와 근접하다. compose는 이 환경변수를 설정하지 않는다(`docker-compose.yml:266-277`).
3. 힙 누수 증거는 확인하지 못했다. Meilisearch API가 401이어서 `/stats`와 프로세스 메모리 분해를 읽지 못했으므로, 1과 2 중 어느 쪽이 관찰값을 만들었는지는 미확인으로 남긴다.

---

## 5. CPU 다코어 원인

### 5.1 상한이 없는 엔진 기본값 (확인 + 문서 기본값)

`docker-compose.yml:266-277`의 meilisearch 서비스에는 CPU·메모리 상한(`cpus`, `mem_limit`, `deploy.resources`)과 색인 예산 환경변수(`MEILI_MAX_INDEXING_MEMORY`, `MEILI_MAX_INDEXING_THREADS`)가 없다. 환경변수는 `MEILI_MASTER_KEY`, `MEILI_NO_ANALYTICS` 두 개뿐이다. Meilisearch 1.14 기본값은 색인 스레드 수가 가용 코어 수, 색인 메모리 예산이 가용 RAM의 2/3이므로, 색인 작업이 하나라도 돌면 VM 코어(6개 이상)를 전부 쓸 수 있다. 호스트 24코어 기준 docker stats 25%는 약 6코어에 해당한다.

### 5.2 색인 작업을 발생시키는 코드 경로

| 경로 | 조건 | 근거 |
| --- | --- | --- |
| 워커 기동 따라잡기 | `AUTOMATION_SCHEDULE_CATCHUP_ENABLED`가 참이고 놓친 스케줄이 있을 때 `development_data_refresh` 실행 | `src/tasks/worker.py:471-511`, `524-531` |
| 일일 최신화 | 매일 02:00 KST, 24시간 창 동기화 | `src/tasks/worker.py:572-578` |
| 낮 증분 수집 | 평일 07:10~20:10 매시, 회차 수집분 동기화 | `src/tasks/worker.py:705-720`, `src/tasks/scheduled_tasks.py:2145-2150` |
| 수동 전체 실행 | 관리 API의 `manual_full` | `src/tasks/automation_tasks.py:443-445` |
| 수동 스크립트 | `scripts/sync_search_index.py` 인자 없이 실행 | `scripts/sync_search_index.py:1-34` |

### 5.3 22:53 KST 관찰 시점의 판단

- DB 실행 기록에는 22:53 KST에 앱이 유발한 `development_data_refresh`·`intraday_collect`·`sync_search_index`가 없다(2.2절). 기동 따라잡기는 skipped였고, 예열 두 개는 SQL·Chroma 경로다.
- 따라서 당시 CPU 다코어는 앱의 동기화 요청이 아니라 Meilisearch 컨테이너 자체 동작이다(추정). Meilisearch는 작업 대기열을 디스크에 보존하고 기동 시 `enqueued`·`processing` 상태 작업을 이어서 처리한다. 이전 재색인이 중간에 끊겼다면 기동 직후 남은 배치를 전 코어·메모리 예산 상한으로 처리할 수 있다. 다만 API 401로 `/tasks?statuses=enqueued,processing`과 `/stats`를 읽지 못해 실제 대기열·처리 상태는 확인하지 못했다.
- 보조 설명으로, 22.5GB mmap 파일의 콜드 페이지 폴트도 CPU·메모리를 함께 올린다. 색인 파일이 컨테이너 한도보다 커서 시간이 지날수록 페이지 재읽기가 늘어난다(4절).
- 조사 시점 CPU 수치는 단일 스냅숏(25%)이라 지속 여부·피크·프로세스 귀속을 구분할 수 없다.

---

## 6. 개선 후보 (실행하지 않음, 사용자 승인·실측 필요)

| 후보 | 기대 효과 | 비용·위험 |
| --- | --- | --- |
| compose에 `MEILI_MAX_INDEXING_MEMORY`(예: 2~3GiB), `MEILI_MAX_INDEXING_THREADS`(예: 2~3), 컨테이너 `mem_limit`·`cpus` 명시 | 색인 중 메모리·CPU 상한 고정, 다른 컨테이너 기아 방지 | 전체 재색인 시간 증가. 값 결정에 실측 필요 |
| `nightly_schedule`의 `search`에도 `collected_since`를 주거나 야간 스케줄을 계속 끈 상태 유지 | 야간 852만 건 전량 재적재 경로 제거 | 야간 스케줄을 쓰려면 `automation_tasks.py` 수정과 마이그레이션 성격 시험 필요 |
| 고카디널리티 필터·정렬 축소: `sucsf_bid_rate`·`filter_amount` 구간화 또는 필터 제거 검토, `source_id` 정렬 제거 검토 | facet·정렬 DB 크기와 색인 시간 감소 | 목록 필터·정렬 동등성 시험과 전체 재색인 필요 |
| `INDEX_MAX_TOTAL_HITS` 하향(예: 10,000) | 깊은 페이지·exact count 비용 상한 | 현재 페이지 상한(`MAX_LIST_PAGE = 1_000`)·화면 요구와 함께 검토 |
| 삭제 정리 스크립트 정기 실행 또는 동기화 후 삭제 반영 | 고아 문서 제거, LMDB 빈 페이지 재사용 | 대량 삭제 상한(`--max-ratio`)·수동 승인 유지. 파일 크기는 줄지 않음 |
| 공고·낙찰 색인 분리 | 재색인 범위 축소, 운영성 향상 | 코드·재색인·패리티 시험 변경 필요. 문서당 저장량 감소 효과는 작음 |

---

## 7. 확인 방법 (읽기 전용, 이번 조사에서 실행하지 않은 것 포함)

1. MySQL: `uv run python scripts/db_readonly_query.py --sql "SELECT COUNT(*) AS total_results FROM bid_results"` 등 2.1절 질의.
2. Meilisearch(마스터 키는 셸 환경변수로만 전달, `.env` 값 출력 금지):
   - `curl -s -H "Authorization: Bearer $MEILI_MASTER_KEY" http://127.0.0.1:7700/stats`
   - `curl -s -H "Authorization: Bearer $MEILI_MASTER_KEY" "http://127.0.0.1:7700/tasks?statuses=enqueued,processing"`
   - `curl -s -H "Authorization: Bearer $MEILI_MASTER_KEY" http://127.0.0.1:7700/indexes/bid_records/stats`
3. 컨테이너 관찰: `docker stats --no-stream`을 수 회 샘플링하고 `docker compose logs meilisearch`로 색인 작업 로그를 확인한다.
4. 볼륨 분해: 색인 디렉터리 하위 파일 크기(`data.mdb`, `lock.mdb`), `data.ms/tasks` 크기 확인.

---

## 8. 미확인 사항

- Meilisearch API 401로 인덱스 통계(`/stats`), 작업 대기열(`/tasks`), 실제 문서 수를 읽지 못했다. 문서 수 8,519,257은 DB에서 계산한 값이다.
- 22:53 KST 스냅숏의 CPU 6코어가 엔진 색인 작업인지 mmap 페이지 폴트인지 호스트 전체 부하인지 구분하지 못했다.
- 색인 파일 내부의 문서·역색인·facet·정렬 DB별 용량 배분과 고아 문서 수는 미측정이다.
- `.env` 값은 읽지 않았다. 야간 스케줄 활성 여부는 기본값(`False`)과 `pipeline_executions`의 `nightly_schedule` 0회 기록으로 추정했다.
- 3.2절의 문서 원문 크기(약 4.8GB)는 최근 30일 표본 문자열 길이에 필드 키를 더한 추정이다.

---

## 9. 참고

- 코드
  - `src/app/services/search_index.py` — `INDEX_UID`, 배치 상수, 문서 생성, 설정, 검색·count, `sync_search_index`
  - `src/app/services/search_index_parity.py` — 패리티 검사와 `count(dataset=...)` 호출
  - `src/tasks/automation_tasks.py`, `src/tasks/automation_steps.py`, `src/tasks/run_mode_matrix.py` — 실행 모드별 `search` 스텝과 `collected_since`
  - `src/tasks/scheduled_tasks.py`, `src/tasks/worker.py` — 크론, 기동 따라잡기, `intraday_collect`, 예열
  - `scripts/sync_search_index.py`, `scripts/sync_search_index_deletions.py` — 수동 전체 재색인, 수동 삭제 정리
  - `docker-compose.yml:266-277` — meilisearch 서비스 환경변수·상한
- 기존 실측·기록
  - `docs/ops/rpo_rto_policy.md:52` — 빈 볼륨 재색인 839.3초/21.8GB, 951.2초/23.3GB, 문서 8,318,760건
  - `docs/handoff/session_20260925_handoff_parallel_and_rto_drill.md:59` — 색인 크기 실측 비교
  - `docs/handoff/handoff_20261110_session_close.md:15`, `:45` — 전체 재색인 45분, 중단 1건
  - `docs/handoff/handoff_20261124_close.md:80` — 색인 23.7GB, Meilisearch 7.4GB, VM 17.5GB
  - `docs/handoff/handoff_20261125_close.md:8`, `:50` — 문서 8,434,634건, VM 메모리 20GiB 증설
  - `docs/handoff/handoff_20261129_close.md:76` — 색인이 VM 메모리보다 큼
  - `docs/handoff/handoff_20261205_close.md:38`, `docs/handoff/handoff_20261206_close.md:47` — 최근 전체 재색인
  - `docs/analysis/meili_ranking_sort_first_20261124.md` — 색인 규모·검색 지연 실측
- Meilisearch 1.14 문서 태그(`v1.14`): `learn/indexing/indexing_best_practices.mdx`, `reference/api/settings.mdx`
