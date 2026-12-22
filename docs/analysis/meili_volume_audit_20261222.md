# Meilisearch 볼륨 24.3GB·메모리 6GB·증분 색인 지연 원인 감사 (2026-12-22)

> 작성일: 2026-12-22
> 재작업: 2026-12-22, 초안 커밋 `b3553f99` 반려 사유 반영
> 대상: `docker-compose.yml` meilisearch 서비스, `src/app/services/search_index.py`, `src/tasks/automation_tasks.py`, `src/tasks/automation_steps.py`, `src/tasks/scheduled_tasks.py`
> 범위: 코드·읽기 전용 자료 조사와 문서화만 수행했습니다. 코드·설정·색인·볼륨은 변경하지 않았습니다. Meilisearch API 는 이번 조사에서 직접 호출하지 않았습니다.
> 자료: 저장소 코드, 읽기 전용 MySQL 조회(`scripts/db_readonly_query.py`), 기존 실측 문서, 코디네이터 제공 docker stats·볼륨 분해 스냅숏(2026-12-22 22:53 KST), Meilisearch 관리 API GET 원문(`.orca/evidence/meili_tasks_20261222.txt`, 2026-12-22 23:25 KST경) 및 같은 조회의 요약 값(`databaseSize` 24,300,564,480, `usedDatabaseSize` 18,285,023,232, 문서 8,519,257, 대기 작업 0)

> 정정: 이전 초안은 docker stats CPU 25%를 "24코어 기준 6코어"로 읽었으나 이는 단위 오독입니다. docker stats 의 CPU 100% 는 코어 1개이므로 25% 는 0.25코어이고, 대상 Docker VM 은 14코어·메모리 9.7GiB 입니다. 2026-12-22 저녁 인수인계의 "CPU 를 6코어 넘게 썼다"는 표현도 같은 오독입니다. 이 재작업은 결론 표·3절·4절·5절·개선 표·미확인 사항을 정정하고, 6절에 소량 증분 색인 지연 원인과 7절에 원인별 개선안을 추가했습니다.

---

## 1. 결론 요약

| 증상 | 판정 | 핵심 근거 | 신뢰도 |
| --- | --- | --- | --- |
| 볼륨 24.3GB, 단일 색인 `data.mdb` 22.5GiB | 사용 중인 색인 본체 18.29GB와 LMDB 가 회수하지 않은 빈 페이지 6.02GB(24.8%)의 합이다. 852만 문서 규모에서 예상되는 크기이며, 반복 전체 재색인·upsert·설정 변경이 빈 페이지를 만들었으나 파일 크기는 줄지 않는다 | API `databaseSize` 24,300,564,480바이트(22.63GiB), `usedDatabaseSize` 18,285,023,232바이트(17.03GiB). 내부 DB 합계 16.61GiB(used의 약 97.5%) 중 `documents` 4.5GiB, facet·정렬 DB 7.65GiB, word·근접도 DB 3.89GiB. 문서 8,519,257건은 DB 계산과 일치 | 크기·문서 수·내부 DB 배분 확인. 빈 페이지를 만든 개별 연산 귀속은 추정 |
| 메모리 6.24GiB(한도 9.7GiB 공유) | 22.63GiB LMDB 파일의 mmap 상주 페이지와 색인 메모리 예산이 겹친 값이다. 22:53 스냅숏은 209건 증분 색인 task(uid 4618)가 22:53:17 KST 시작해 14.5분 처리 중인 시점이었다 | task 4618 `startedAt` 2026-12-22T13:53:17Z, 872.9초. 과거 VM 17.5GB에서 색인 23.7GB 중 RSS 7.4GB 관측. 색인 중 Meilisearch 기본 색인 메모리 예산은 가용 RAM 2/3 ≈ 6.47GiB | 색인 동시 진행은 확인. RSS 구성 분해는 추정 |
| CPU 6코어 넘게 | 사실이 아니다. 25% 는 0.25코어(14코어 VM)다. 22:53 은 증분 색인이 도는 중이었고, task 시간의 91.3%가 word prefix 후처리였으며 누적 블록 읽기 2.3TB(기동 약 35분)로 디스크 I/O 대기가 지배했다 | docker stats CPU 100% = 1코어. task 4618 `progressTrace` `post processing words` 797.22초/872.88초. 단일 스냅숏 CPU 25% | CPU 수치·task 동시 진행·단계별 시간 확인. I/O 귀속은 추정 |
| 소량 증분 색인이 매우 느리다 | 12-22 UTC 5배치 1,345건에 103.8분, 12-21 UTC 16배치 6,192건에 107.1분을 썼다. 209건 task 도 872.9초가 걸렸고 797.2초(91.3%)가 word prefix 후처리다. `prefixSearch: indexingTime` 설정과 22.63GiB 색인이 9.7GiB VM 을 넘는 page cache 미스가 원인으로 해석된다. 동기화마다 보내는 indexCreation(실패 0.081초)·settingsUpdate(0.0166초)는 원인이 아니다 | `.orca/evidence/meili_tasks_20261222.txt` tasks·batches·settings 원문, `search_index.py` `configure_index`, docker stats 블록 읽기 | 단계별 시간·설정·요청 동작 확인. 원인 배분과 VM 축소 영향은 추정 |

요약: 볼륨 24.30GB 는 852만 문서의 색인 사용분 18.29GB 와 LMDB 빈 페이지 6.02GB 로 나뉜다. 메모리 6.24GiB 는 이 파일의 mmap 페이지와 색인 예산이 겹친 값이며, 22:53 에는 209건 증분 색인이 실제로 처리 중이었다. CPU 는 6코어가 아니라 0.25코어였고 느린 증분 색인의 지배 원인은 `prefixSearch: indexingTime` 아래의 word prefix 후처리와 page cache 를 넘는 랜덤 디스크 읽기다. Meilisearch 작업 대기열은 23:25 조회 시 0건이고 누적 task 4,619건은 디스크 0.1GB 미만이다. 1순위 개선안은 7절에 적은 `prefixSearch` 영향 제거·축소 실험이다.

---

## 2. 측정 자료와 환경

| 항목 | 값 | 출처 |
| --- | --- | --- |
| Docker 볼륨 `meilisearch_data` | 24.3GB | 코디네이터 스냅숏(2026-12-22 22:53 KST) |
| `/meili_data/data.ms` | 22.6G | 코디네이터 스냅숏 |
| `data.ms/indexes/fb3241d8-...` (단일 색인) | 22.5G | 코디네이터 스냅숏 |
| Meilisearch `databaseSize` | 24,300,564,480바이트(24.30GB, 22.63GiB) | 관리 API 조회 요약(23:25 KST경) |
| Meilisearch `usedDatabaseSize` | 18,285,023,232바이트(18.29GB, 17.03GiB) | 관리 API 조회 요약 |
| 미사용(빈) 페이지 | 6,015,541,248바이트(6.02GB, 5.60GiB), databaseSize의 24.8% | 위 두 값의 차이 |
| 색인 문서 수 | 8,519,257건 | API 조회 요약, 2.1절 DB 계산과 일치 |
| 작업 대기열(enqueued·processing) | 0건 | API 조회 요약 |
| 누적 task | 4,619건 | `.orca/evidence/meili_tasks_20261222.txt` `total: 4619` |
| Docker VM | 14코어, 메모리 한도 9.7GiB | 코디네이터 확인 |
| Meilisearch 컨테이너 메모리 / CPU | 6.24GiB / 25%(0.25코어) | 코디네이터 스냅숏(2026-12-22 22:53 KST) |
| Docker 누적 블록 읽기 | 2.3TB(컨테이너 기동 약 35분 경과 시점 표시값) | 코디네이터 제공 docker stats |
| 엔진 버전 | `pkgVersion` 1.14.0, `commitSha` 94b43001dbfaf9fd8db3ef446e7f5fc67e4b0f8d, 이미지 `getmeili/meilisearch:v1.14` | API `version`, `docker-compose.yml:268` |
| 색인 UID | `bid_records` (공고·낙찰 결과 합본) | `src/app/services/search_index.py:35` |

`du` 의 22.5G 표기와 API `databaseSize` 24.30GB(10진)는 표기 기준 차이다. 24,300,564,480바이트는 22.63GiB 이므로 색인 디렉터리 실측 22.5G 와 같은 값으로 본다. `data.ms` 전체 22.6G 와 `databaseSize` 차이는 0.1GB 미만이므로 작업 이력·인증 파일 몫은 작다.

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

이 시각 신규 `pipeline_executions` 행은 없다. `rag_stats_warm`은 시·도 용역 통계 SQL 집계 캐시 예열이고 Meilisearch를 쓰지 않는다(`src/tasks/rag_stats_warm.py:1-13`, `src/tasks/rag_stats_warm.py:101-152`). `home_summary_warm`도 DB 집계다.

다만 Meilisearch task 원문에는 2026-12-22T13:53:17Z(22:53:17 KST)에 시작해 14:07:50Z(23:07:50 KST)에 끝난 209건 `documentAdditionOrUpdate` task(uid 4618)가 있다. 즉 22:53 스냅숏 시점의 CPU 25%(0.25코어)·메모리 6.24GiB·블록 읽기는 이 증분 색인이 처리 중인 상태에서 잡혔다. 이 task 를 발생시킨 스케줄은 DB 실행 기록과 크론(평일 07~20시 매시 10분)에서 확인되지 않아 트리거는 미확인이다.

---

## 3. 디스크 24.3GB 원인

### 3.1 문서 규모가 기준선을 만들고, 빈 페이지가 6.02GB를 더한다 (확인 + 추정)

색인 대상은 852만 문서다. API `databaseSize` 기준 문서당 2,853바이트, `usedDatabaseSize` 기준 2,147바이트다.

| 시점 | 문서 수 | 색인 크기 | 문서당 | 출처 |
| --- | --- | --- | --- | --- |
| 2026-09-22 | 8,318,760 추정 동일 | 21.8GB | 2,632B | `docs/ops/rpo_rto_policy.md:52` |
| 2026-09-25 | 8,318,760 | 23.3GB | 2,801B | `docs/ops/rpo_rto_policy.md:52`, `docs/handoff/session_20260925_handoff_parallel_and_rto_drill.md:59` |
| 2026-11-24 | 약 843만 | 23.7GB | 2,812B | `docs/analysis/meili_ranking_sort_first_20261124.md:19`, `docs/handoff/handoff_20261124_close.md:80` |
| 2026-12-05 | 8,454,518 | - | - | `docs/handoff/handoff_20261205_close.md:38` |
| 현재 | 8,519,257 | databaseSize 24.30GB / used 18.29GB | 2,853B / 2,147B | API 조회 요약, 이번 조사 |

09-25 실측은 빈 전용 볼륨·임시 컨테이너에서 한 번에 적재한 값이다(`docs/ops/rpo_rto_policy.md:52`). 현재 `databaseSize` 24.30GB는 09-25 23.3GB보다 약 4.3% 크고, 그중 18.29GB가 사용 중이며 6.02GB(24.8%)가 미사용(빈) 페이지다. Meilisearch 가 쓰는 LMDB 는 삭제·갱신으로 생긴 빈 페이지를 재사용하지만 파일을 OS 에 되돌려 줄지 않으므로, 반복 전체 재색인(3.3절), 기존 문서 교체 upsert, 설정 변경이 빈 페이지로 남는다(빈 페이지가 어느 연산에서 얼마나 생겼는지는 미측정, 추정).

### 3.2 문서 원문보다 엔진 부속 자료가 대부분이다 (API 통계로 확인)

DB 최근 30일 표본 기준 문서에 들어가는 텍스트 평균은 공고 67자, 낙찰 69자다(`bid_ntce_nm`, `dminstt_nm`, `ntce_instt_nm`, `bidwinnr_nm`, `bid_ntce_no`, `category` 합). 필드 구성은 `src/app/services/search_index.py:95-186`에 있다.

| 구분 | 값 |
| --- | --- |
| 문서 원문 JSON 추정 | 공고 약 0.6KB, 낙찰 약 0.5KB, 가중 평균 약 0.58KB |
| 문서 원문 전체 추정 | 약 4.8GB (8,519,257건 × 0.58KB) |
| 실제 `usedDatabaseSize` / 문서 | 2,147B |
| 원문 대비 배율 | 약 3.7배 |

task 4618 통계의 `internalDatabaseSizes` 는 현재 색인의 내부 DB 크기 분포를 보여준다(합계 16.61GiB, API used 17.03GiB의 97.5%. 나머지 0.42GiB는 목록에 없는 내부 DB 또는 반올림으로 본다).

| 내부 DB | 크기 | 성격 |
| --- | ---: | --- |
| `documents` | 4.5 GiB | 문서 원문 저장 |
| `fieldIdDocidFacetStrings` | 3.55 GiB | filterable 문자열 필드 facet |
| `wordPairProximityDocids` | 2.13 GiB | `proximityPrecision: byWord` 근접도 |
| `fieldIdDocidFacetF64S` | 1.86 GiB | filterable 숫자 필드 facet |
| `facetIdF64Docids` | 1.66 GiB | 숫자 facet 값별 문서 |
| `wordPositionDocids` | 725.1 MiB | 위치 역색인 |
| `facetIdStringDocids` | 596.71 MiB | 문자열 facet 값별 문서 |
| `wordFidDocids` | 586.94 MiB | 필드별 단어 |
| `externalDocumentsIds` | 579.41 MiB | 외부 문서 ID 매핑 |
| `wordDocids` | 492.6 MiB | 단어별 문서 |

facet·정렬 계열 DB 넷(`fieldIdDocidFacetStrings`, `fieldIdDocidFacetF64S`, `facetIdF64Docids`, `facetIdStringDocids`)이 합계 7.65GiB로 used 의 약 45%이고 `documents` 4.5GiB보다 크다. 이는 `sucsf_bid_rate`(낙찰 352만 문서에서 문서마다 다른 소수), `filter_amount`(공고 금액), `source_id`(문서마다 유일) 같은 고카디널리티 filterable·sortable 속성 때문으로 해석된다.

설정은 관리 API GET 응답과 `src/app/services/search_index.py:214-258`에서 확인된다.

| 설정 | 내용 | 크기·색인 시간 관점 |
| --- | --- | --- |
| `searchableAttributes` | `bid_ntce_nm`, `bid_ntce_no`, `dminstt_nm`, `ntce_instt_nm`, `bidwinnr_nm` | 852만 문서 한글 텍스트 5필드의 토큰 역색인 |
| `filterableAttributes` | `dataset`, `category`, `qualification`, `qualification_analyzable`, `is_cancelled`, `is_private_contract`, `region_codes`, `participation_region_codes`, `license_codes`, `sucsf_bid_rate`, `filter_amount` | 고카디널리티 값이 facet DB 7.65GiB의 주 원인 |
| `sortableAttributes` | `bid_ntce_dt`, `bid_clse_dt`, `base_amount`, `rl_openg_dt`, `sucsf_bid_amt`, `sucsf_bid_rate`, `region_rank`, `source_id` | 정렬 속성 8개마다 전 문서 항목. `source_id`는 문서마다 유일 |
| `facetSearch` | `true` | facet 검색용 색인 유지. task 4618에서 `post processing facets` 14.56초 |
| `prefixSearch` | `"indexingTime"` | 색인 시 모든 단어 prefix 의 문서·위치 색인을 갱신. 6절 지연의 핵심 |
| `proximityPrecision` | `"byWord"` | 단어 쌍 근접도 DB 2.13GiB |
| `pagination.maxTotalHits` | `10_000_000` (`search_index.py:58`) | 문서 수 8,519,257보다 커서 사실상 상한이 없다 |

`facetSearch`·`prefixSearch`·`proximityPrecision` 은 코드 PATCH 와 compose 에서 지정하지 않으므로 엔진 1.14 기본값으로 들어간 값이다. 목록 요청은 `search` 한 번(`estimatedTotalHits` 사용, 별도 exact count 없음, `src/app/services/search_index.py:390-410`)이고 결과는 300초 캐시한다(`src/app/services/bid_queries.py:131`). exact `count(dataset=...)`는 일일 점검의 패리티 검사에서만 호출된다(`src/app/services/search_index_parity.py:94-95`, `src/tasks/scheduled_tasks.py:756`).

### 3.3 반복 전체 재색인: 빈 페이지는 만들지만 현재 크기를 크게 넘기지 않았다 (확인 + 추정)

전체 재색인은 `scripts/sync_search_index.py`로 1,000건 배치를 852만/1,000 ≈ 8,520번 POST하며, 빈 볼륨 실측은 951초(09-25)였다(`docs/ops/rpo_rto_policy.md:40`, `:52`). 문서 ID가 안정 ID(`announcement_{category}_{bid_ntce_no}`, `result_{id}`)라 새 차수는 기존 문서를 교체한다(`src/app/services/search_index.py:121-123`, `163-165`).

문서로 확인되는 전체 재색인 이력은 2026-09-23, 09-25, 11-09/10, 11-11, 11-22, 11-25, 12-05, 12-06이고 11-10에는 두 번째 재색인이 25%에서 중단됐다(`docs/handoff/handoff_20261109_session_close.md:18`, `docs/handoff/session_20260923c_qualification_badge_and_filter.md:47`, `docs/handoff/handoff_20261110_session_close.md:45`, `docs/handoff/handoff_20261111_session_close.md:47`, `docs/handoff/handoff_20261125_close.md:8`, `docs/handoff/handoff_20261205_close.md:38`, `docs/handoff/handoff_20261206_close.md:47`). 전체 재색인은 upsert만 하고 삭제하지 않는다(`src/app/services/search_index.py:607-641`). 삭제 정리는 별도 수동 스크립트이고 기본이 dry-run이다(`scripts/sync_search_index_deletions.py:215-258`).

현재 `databaseSize` 24.30GB는 빈 볼륨 1회 적재 실측 23.3GB보다 4.3% 큰 수준이고, `usedDatabaseSize`는 18.29GB로 그보다 작다. 반복 재색인이 파일을 통제 불능으로 부풀렸다는 증거는 없지만, 빈 페이지 6.02GB가 파일에 남아 있는 것은 확인된다.

위험 경로 하나는 코드에 있다. `nightly_schedule`과 `manual_full` 실행 모드는 `search` 스텝이 있는데(`src/tasks/run_mode_matrix.py:15-17`) `collected_since`(최근 24시간)는 `refresh_data`에만 준다(`src/tasks/automation_tasks.py:230-232`). 따라서 이 두 모드의 `search`는 `sync_search_index(db, collected_since=None)`로 852만 문서 전체를 다시 upsert한다(`src/tasks/automation_steps.py:127-136`). 현재 기본값은 `AUTOMATION_NIGHTLY_SCHEDULE_ENABLED = False`(`src/app/core/config.py:85`)이고 `pipeline_executions`에 `nightly_schedule` 실행이 0회, `manual_full`은 2026-07-31 2회뿐이라 이 경로는 최근 운영에서 돌지 않았다. 다만 `.env`에서 야간 스케줄을 켜면 매일 02:00 KST에 852만 문서 전량 재적재가 발생한다.

### 3.4 현재 정기 증분 동기화와 매 회차 설정 요청 (확인)

```mermaid
flowchart LR
    A["intraday_collect (평일 07:10~20:10 매시)"] -->|"collected_since=시작시각"| C["sync_search_index"]
    B["development_data_refresh (매일 02:00 KST)"] -->|"collected_since=24시간 전"| C
    C -->|"POST /indexes (실패 task)"| G["Meilisearch"]
    C -->|"PATCH /indexes/bid_records/settings"| G
    C -->|"1,000건 이하 배치 POST documents"| D["bid_records 색인 task 대기열"]
    D --> E["data.mdb 22.5GiB"]
    F["수동 스크립트 / manual_full / nightly_schedule"] -->|"collected_since 없음 = 852만 건"| C
```

| 경로 | 주기 | `collected_since` | 실측 규모 |
| --- | --- | --- | --- |
| `development_data_refresh` | 매일 02:00 KST (`src/tasks/worker.py:572-578`, DB 기록 17:00 UTC) | 24시간 전 (`src/tasks/automation_tasks.py:230-232`) | 24시간 창 약 공고 1,540행 + 낙찰 1,000건 |
| `intraday_collect` | 평일 07:10~20:10 매시 10분, 주말 12:10 (`src/tasks/worker.py:705-720`) | 회차 시작 시각(`src/tasks/scheduled_tasks.py:2139-2150`, `2296-2304`) | 그날 그 회차 수집분 |
| 전체 | - | 없음 | 8,520,000건 |

`sync_search_index`는 호출될 때마다 `MeiliSearchClient.configure_index()`를 먼저 실행한다(`src/app/services/search_index.py:607-609`, `214-258`).

1. `POST /indexes`로 `bid_records`를 만든다. 이미 있으면 HTTP 오류가 `SearchBackendUnavailable`로 바뀌어 잡히고, 이어서 `GET /indexes/bid_records`로 존재를 확인한다.
2. 같은 설정을 `PATCH /indexes/bid_records/settings`로 매번 보낸다.
3. 문서 배치를 `POST /indexes/bid_records/documents`로 보낸다. 클라이언트는 task 완료를 기다리지 않고 POST 응답만 받고 다음 배치로 넘어간다.

task 원문에서 이 동작이 확인된다. 12-22 13:53 호출은 task uid 4616 `indexCreation`(실패) 0.081초, uid 4617 `settingsUpdate`(성공) 0.0166초, uid 4618 `documentAdditionOrUpdate` 209건 872.9초를 만들었다. 설정 PATCH 는 현재 값과 같아 11.41ms 적용으로 끝났고 전체 색인 재계산을 유발하지 않았다. 따라서 indexCreation·settingsUpdate 는 이번 지연의 원인이 아니며 합쳐 0.1초 미만이다. 다만 매 동기화마다 task 2건(실패 1건 포함)을 남기고, 설정이 달라지면 전체 재색인을 유발할 수 있는 경로다.

### 3.5 데이터가 있는 24.3GB의 구성 요약

- `usedDatabaseSize` 18.29GB: 내부 DB 합계 16.61GiB(약 17.84GB) 중 `documents` 4.5GiB, facet·정렬 DB 7.65GiB, word·근접도 계열 3.89GiB, 외부 ID 매핑 0.57GiB. 나머지 약 0.42GiB는 내부 목록에 없는 DB·반올림 (API 작업 통계로 확인, 개별 DB 목록은 task 4618 시점 스냅숏).
- 미사용 빈 페이지 6.02GB: LMDB 파일에 남았으나 사용 중이 아닌 페이지 (차이 계산 확인, 발생 원인 귀속은 추정).
- 작업 대기열·태스크 이력·인증: 0.1GB 미만 (확인). 23:25 조회 대기 작업 0건, 누적 task 4,619건.
- 고아 문서(DB에서 사라졌으나 색인에 남은 문서): 수동 삭제 스크립트만 있어 존재할 수 있으나 개수 미확인.

---

## 4. 메모리 6.24GiB 원인

1. 색인 파일이 컨테이너 메모리 한도보다 크다. 22.63GiB `data.mdb`를 Meilisearch가 mmap으로 열고, 검색·색인이 닿은 페이지가 RSS에 잡힌다. 6.24GiB는 파일의 약 27.6%이고 VM 메모리 한도 9.7GiB의 약 64%다. 과거에도 같은 구조가 관찰됐다: 색인 23.7GB가 VM 메모리 17.5GB에 다 올라가지 못하고 Meilisearch가 7.4GB를 썼으며, 첫 검색이 디스크 읽기로 13~1,417ms였다(`docs/handoff/handoff_20261124_close.md:80`). 이후 VM 메모리를 20GiB로 늘렸고(`docs/handoff/handoff_20261125_close.md:50`, `docs/handoff/handoff_20261129_close.md:76`), 2026-12-22 오전에는 메모리 고갈(스왑 28GB) 때문에 20GB에서 10GB로 낮췄다(`docs/handoff/handoff_20261222_close.md:55`). 현재 VM 은 14코어·9.7GiB 로 보인다.
2. 22:53 스냅숏은 209건 증분 색인이 처리 중인 상태였다(2.2절). 색인 중 Meilisearch 1.14는 `MEILI_MAX_INDEXING_MEMORY`를 주지 않으면 가용 RAM의 2/3를 색인 메모리 예산으로 잡는다(엔진 문서 기본값). 한도 9.7GiB 기준 2/3는 6.47GiB로 관찰값 6.24GiB와 근접하다. compose는 이 환경변수를 설정하지 않는다(`docker-compose.yml:266-277`). 다만 관측값 하나로 mmap 페이지와 색인 예산의 기여를 분해하지 못했다.
3. 힙 누수 증거는 확인하지 못했다. 관리 API 통계에는 프로세스 메모리 분해가 없고, 컨테이너 스냅숏도 단일 값이다.

---

## 5. CPU 사용: 6코어가 아니라 0.25코어다 (정정)

### 5.1 단위 정정과 22:53 겹침

docker stats 의 CPU 퍼센트는 100%가 코어 1개다. 관측값 25%는 0.25코어이므로 "CPU 다코어"나 "6코어 넘게 사용"이 아니다. 대상 Docker VM 은 24코어가 아니라 14코어, 메모리 9.7GiB다.

또한 22:53 스냅숏 시점에는 앱 스케줄 기록이 없었지만 Meilisearch task uid 4618(209건 증분)이 22:53:17 KST 시작해 23:07:50 KST 끝났다(2.2절). 즉 관측 CPU 0.25코어·메모리 6.24GiB·블록 읽기 2.3TB 는 이 색인 task 가 도는 동안의 값이다. 이 task 시간의 91.3%가 word prefix 후처리이고, 기동 약 35분에 누적 블록 읽기 2.3TB는 평균 약 1.1GB/s 읽기(계산)에 해당한다. CPU 가 놀고 디스크 읽기 대기가 컸던 I/O 병목으로 해석된다(추정).

### 5.2 상한이 없는 엔진 기본값 (확인 + 문서 기본값)

`docker-compose.yml:266-277`의 meilisearch 서비스에는 CPU·메모리 상한(`cpus`, `mem_limit`, `deploy.resources`)과 색인 예산 환경변수(`MEILI_MAX_INDEXING_MEMORY`, `MEILI_MAX_INDEXING_THREADS`)가 없다. 환경변수는 `MEILI_MASTER_KEY`, `MEILI_NO_ANALYTICS` 두 개뿐이다. Meilisearch 1.14 기본값은 색인 스레드 수가 가용 코어 수, 색인 메모리 예산이 가용 RAM의 2/3이므로, 전체 재색인처럼 CPU 를 쓰는 작업에서는 14코어를 모두 쓸 수 있다. 다만 이번 22:53 증분에서는 병목이 CPU 가 아니어서 실제 사용이 0.25코어에 머물렀다.

### 5.3 색인 작업을 발생시키는 코드 경로

| 경로 | 조건 | 근거 |
| --- | --- | --- |
| 워커 기동 따라잡기 | `AUTOMATION_SCHEDULE_CATCHUP_ENABLED`가 참이고 놓친 스케줄이 있을 때 `development_data_refresh` 실행 | `src/tasks/worker.py:471-511`, `524-531` |
| 일일 최신화 | 매일 02:00 KST, 24시간 창 동기화 | `src/tasks/worker.py:572-578` |
| 낮 증분 수집 | 평일 07:10~20:10 매시, 회차 수집분 동기화 | `src/tasks/worker.py:705-720`, `src/tasks/scheduled_tasks.py:2145-2150` |
| 수동 전체 실행 | 관리 API의 `manual_full` | `src/tasks/automation_tasks.py:443-445` |
| 수동 스크립트 | `scripts/sync_search_index.py` 인자 없이 실행 | `scripts/sync_search_index.py:1-34` |

22:53 task 4618의 트리거는 위 경로와 DB 실행 기록 어디에도 해당하지 않아 미확인으로 남긴다. 관리 API 조회 시점(23:25)의 대기 작업은 0건이었다.

---

## 6. 소량 증분 색인 지연 원인 (신규)

### 6.1 실측 규모와 대조 (확인)

`.orca/evidence/meili_tasks_20261222.txt` 상단 요약은 날짜별 tasks 수·배치 수·문서 수·처리시간 합계다. 날짜는 UTC 기준이므로 KST 로는 오전 9시에 날짜가 바뀐다.

| UTC 날짜 | tasks | batches | documents | 처리시간 합계 | 문서/분 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2026-12-19 | 570 | 3 | 568,942 | 1.3분 | 약 437,000 |
| 2026-12-20 | 5 | 5 | 537 | 18.4분 | 약 29 |
| 2026-12-21 | 20 | 16 | 6,192 | 107.1분 | 약 58 |
| 2026-12-22 | 5 | 5 | 1,345 | 103.8분 | 약 13 |

12-22 UTC 5배치의 합은 353 + 996 + 1,030 + 2,974 + 873 = 6,226초로 103.8분과 정확히 맞는다. 같은 날 12-22 KST 09:24~23:07 사이에 5회 처리됐고 처리시간 합계가 104분이므로, 건당 4.6초 꼴이다. 12-21 은 6,192건에 107.1분으로 건당 약 1.0초다. 대조로 2026-09-25 빈 임시 볼륨 전체 재색인은 8,318,760건을 951.2초(약 8,746건/초)에 적재했다(`docs/ops/rpo_rto_policy.md:40`, `:52`).

증거 원문에 수록된 최신 배치 15행의 주요 값(시각은 UTC, 괄호는 KST):

| startedAt(UTC) | KST | 문서 수 | 처리시간 |
| --- | --- | ---: | ---: |
| 2026-12-22 13:53:17 | 12-22 22:53 | 209 | 873초(14.6분) |
| 2026-12-22 07:10:16 | 12-22 16:10 | 756 | 2,974초(49.6분) |
| 2026-12-22 02:10:07 | 12-22 11:10 | 156 | 1,030초 |
| 2026-12-22 01:10:08 | 12-22 10:10 | 159 | 996초 |
| 2026-12-22 00:24:43 | 12-22 09:24 | 65 | 353초 |
| 2026-12-21 23:10:04 | 12-22 08:10 | 15 | 425초 |
| 2026-12-21 22:10:04 | 12-22 07:10 | 4 | 321초 |
| 2026-12-21 17:28:07 | 12-22 02:28 | 3,253(5 task: 228·1000·1000·25·1000) | 646초 |
| 2026-12-21 17:08:55 | 12-22 02:08 | 1,000 | 1,152초 |
| 2026-12-21 11:10:12 | 12-21 20:10 | 119 | 746초 |

4건이 321초, 15건이 425초 걸린 것은 문서 수에 비례하지 않는 고정 비용이 크다는 뜻이다. 756건은 49.6분, 209건은 14.6분으로 건수가 늘수록 함께 늘지만 건당 수 초 수준이다. 12-21 UTC 16배치 중 나머지 7배치는 원문 상단 15행에 없어 개별 확인이 안 된다.

### 6.2 209건 task 4618 단계별 시간 (확인)

`progressTrace` 를 비율과 함께 정리하면 다음과 같다(전체 `processing tasks` 872.88초).

| 단계 | 시간 | 전체 대비 |
| --- | ---: | ---: |
| `indexing` 합계 | 872.77초 | 99.99% |
| 그중 `post processing words` | 797.22초 | 91.33% |
| - `word prefix position docids` | 598.07초 | 68.52% |
| - `word prefix field id docids` | 119.22초 | 13.66% |
| - `word prefix docids` | 54.61초 | 6.26% |
| - `word fst` | 25.32초 | 2.90% |
| `finalizing > committing` | 46.17초 | 5.29% |
| `post processing facets` | 14.56초 | 1.67% |
| - `facet search` | 8.14초 | 0.93% |
| `merging word proximity` | 6.93초 | 0.79% |
| `merging word caches` | 5.80초 | 0.66% |
| 문서 추출(`extracting documents`) | 0.033초 | 0.004% |
| 단어 추출(`extracting words`) | 0.317초 | 0.036% |
| facet 추출 | 0.002초 | 0.0003% |

`writeChannelCongestion` 은 attempts 14,351, blocking 0.0%였다. 내부 DB 크기 변화량은 문서 209건 추가에 비해 `documents` +132KiB, `fieldIdDocidFacetStrings` +108KiB 등으로 작다. 즉 문서 파싱·전송·facet 추출은 거의 시간을 쓰지 않았고, 시간의 91.3%가 기존 단어 prefix 색인을 갱신하는 `post processing words` 에서 소비됐다. 문장 분해·payload 준비·커밋(46초)까지 합해도 209건 처리의 사실상 전부가 색인 자료구조 갱신과 그 디스크 쓰기다.

### 6.3 설정과 코드에서 확인되는 원인 (확인 + 추정)

1. `prefixSearch: "indexingTime"` (설정 API 응답 확인). 색인 시점에 단어 prefix 별 문서·필드·위치 색인을 유지하도록 하는 설정이다. 증분 문서를 넣을 때마다 새 단어와 교체된 기존 문서의 단어에 대해 prefix 색인을 다시 계산한다. task 4618 시간의 91.3%가 `post processing words`, 그중 `word prefix position docids` 598초, `word prefix field id docids` 119초, `word prefix docids` 54.6초로 이 설정과 일치한다. 이 설정을 코드·compose 에서 명시하지 않아 엔진 기본값으로 들어간 값이다(`search_index.py:214-258`, `docker-compose.yml:266-277`).
2. 색인이 VM 보다 크다. `databaseSize` 22.63GiB > VM 9.7GiB. 앱 2.9GB·worker(warm_rag) 1.4GB·DB·Redis 까지 같은 VM 에서 메모리를 나눈다(`docs/handoff/handoff_20261222_evening_close.md:54`). 색인 자료구조 갱신이 22.63GiB LMDB 전역의 B-tree 페이지를 랜덤하게 읽고 쓰므로 page cache 적중률이 낮고, 기동 약 35분에 누적 블록 읽기 2.3TB(제공값, 평균 약 1.1GB/s)가 이를 뒷받침한다(추정).
3. 고카디널리티 facet·정렬 DB 7.65GiB 와 `proximityPrecision: byWord`(2.13GiB)는 갱신 범위와 페이지 분산을 키운다. 다만 task 4618에서 facet 후처리는 14.56초, 근접도 병합은 6.93초로 prefix 후처리보다 훨씬 작았다. 현재 증분 시간의 지배 원인은 facet 이 아니라 word prefix 다(확인 + 추정).
4. 매 동기화 호출의 `POST /indexes`(실패 task)와 `PATCH settings`(성공 task)는 각각 0.081초, 0.0166초다. 지연 원인이 아니다(확인). 설정 값이 그대로라 엔진이 색인을 다시 계산하지 않았다.
5. 클라이언트가 task 완료를 기다리지 않으므로(`search_index.py:260-262`) `sync_search_index` 반환 시간은 POST 시간뿐이고, 서버 쪽 처리 시간은 task 로 쌓인다. 시간당 1회 동기화가 15~50분 걸리면 다음 회차가 대기열에서 밀릴 수 있다. 23:25 조회 시점에는 대기 작업 0건이었다.

### 6.4 VM 메모리 축소 시점과의 대조 (확인 + 추정)

| 시점 | VM 메모리 | 색인 | 사실 |
| --- | --- | --- | --- |
| 2026-11-24 | 17.5GB | 23.7GB | Meilisearch RSS 7.4GB, 콜드 검색 13~1,417ms (`docs/handoff/handoff_20261124_close.md:80`) |
| 2026-11-25 | 20GiB로 증설 | 문서 8,434,634 | `docs/handoff/handoff_20261125_close.md:8`, `:50` |
| 2026-12-20 (UTC) | 20GiB | 22~24GB대 | 이미 증분 537건에 18.4분 |
| 2026-12-21 (UTC) | 20GiB | 22~24GB대 | 증분 6,192건에 107.1분 |
| 2026-12-22 오전 KST | 20GB → 10GB로 축소(사용자 승인) | 22.63GiB | 스왑 28GB 고갈 때문에 축소 (`docs/handoff/handoff_20261222_close.md:55`), 현재 9.7GiB·14코어 |
| 2026-12-22 KST 낮 | 10GB | 22.63GiB | 756건 49.6분, 156건 17.2분, 159건 16.6분, 65건 5.9분 |

느린 증분은 VM 축소 전인 12-20 UTC(12-20 09:00~12-21 09:00 KST)부터 이미 관측됐다. 따라서 VM 20GB→10GB 축소는 최초 원인이 아니다. 축소 뒤에는 page cache 가 줄고 앱·worker 와 메모리를 다투어 악화 요인이 됐을 수 있지만, 증거 원문의 배치별 문서 수·고정 비용이 달라 축소 전후 차이를 수치로 분리하지 못한다(추정). 한편 축소 전 20GiB 도 22.63GiB 파일보다 작았고, 11-24 에 17.5GB VM 에서도 RSS 7.4GB·콜드 읽기가 관측됐으므로, 색인이 VM 메모리에 다 들어가지 못하는 상태는 축소 전부터 있었다(확인 + 추정).

### 6.5 12-19 대조값의 해석 한계 (확인 + 미확인)

12-19 UTC 요약은 570 task·3 batch·568,942건·1.3분이다. 같은 API 원문이지만 이 줄에는 배치별 상세와 작업 종류가 없어 어떤 적재였는지, 왜 빨랐는지는 확정하지 않는다. 다만 대조 구조는 분명하다. 빈 볼륨 전체 재색인 8,318,760건이 951.2초인 것처럼 새/순차 적재는 빠르고, 이미 852만 문서와 22.63GiB DB 가 있는 운영 색인에 4~756건을 교체 upsert 하는 증분만 건당 수 초~수십 초로 느리다. 기존 문서 교체는 이전 문서의 단어·facet·근접도 색인을 제거하고 다시 넣어야 해 랜덤 페이지 갱신 범위가 크다(추정). 12-22 task 4618 통계에서 새 내부 DB 증가분은 수십~수백 KiB 인데도 797초가 걸린 점이 "대량 쓰기"보다 "기존 대형 DB 의 랜덤 읽기·갱신"이라는 해석과 맞는다.

### 6.6 확인과 추정 구분

| 주장 | 구분 |
| --- | --- |
| 12-22 UTC 1,345건 103.8분, 209건 872.9초, 단계별 시간 배분 | 확인 (tasks API 원문) |
| `prefixSearch: indexingTime`, `facetSearch: true`, `proximityPrecision: byWord` 설정 | 확인 (settings API 원문) |
| 매 동기화 indexCreation 실패·settingsUpdate 성공·0.1초 미만 | 확인 (tasks 원문, 코드) |
| VM 20GB→10GB 축소일 12-22 오전, 이전 20GiB | 확인 (인수인계 문서) |
| 22.63GiB 색인이 9.7GiB VM 보다 크고 누적 블록 읽기 2.3TB | 확인 (API, docker stats 제공값) |
| word prefix 후처리가 지연의 91.3% | 확인 (progressTrace) |
| page cache 미스·랜덤 디스크 읽기가 word prefix 후처리 시간을 키웠다 | 추정 |
| VM 축소가 12-22 낮 배치를 악화시켰다 | 추정 (수치 분리 불가) |
| 12-19 1.3분의 작업 종류와 기전 | 미확인 (요약 줄만 존재) |

---

## 7. 개선 후보 (실행하지 않음, 사용자 승인·실측 필요)

| 순위 | 후보 | 대상 원인 | 기대 효과 | 위험 | 재색인 필요 | 사용자 승인 |
| ---: | --- | --- | --- | --- | --- | --- |
| 1 | `prefixSearch: indexingTime` 영향 제거·축소. 색인 시점 prefix 처리를 끄는 설정 또는 검색 요구에 맞는 대체 방식을 빈 볼륨에서 먼저 실측해 결정 | 209건 task 872.9초 중 797.2초(91.3%)인 word prefix 후처리 | 증분 배치 시간 대폭 감소 기대. prefix 후처리를 없앨 수 있으면 남는 큰 항목은 커밋 46초, facet 15초 수준 | 부분 문자열 검색 동작이 달라진다. 설정 변경은 전체 재색인을 유발할 수 있어 빈 볼륨 실측이 필수 | 예(설정 변경 시 전체 재색인) | 예(검색 동작·재색인) |
| 2 | 빈 볼륨에서 전체 재색인해 LMDB 빈 페이지 회수(또는 색인 재생성) | `databaseSize` 24.30GB 중 미사용 6.02GB(24.8%) | 파일 24.30GB → 18.29GB 수준. page cache 적중률·디스크 읽기 개선 기대. 빈 볼륨 전체 재색인 951초 실측 근거 | 재색인 중 최신성 지연·자원 경합. 1순위 원인(prefix 갱신)은 남는다 | 예 | 예 |
| 3 | VM 메모리 한도 10GB→16~20GB 복원 또는 Meilisearch 전용 여유 확보, worker·app 메모리 축소 | 22.63GiB 색인 > 9.7GiB VM, page cache 미스 | page cache 증가로 랜덤 읽기 감소 기대. 단 20GiB 시절에도 12-20·12-21 지연이 있어 단독 해결은 아니다 | 호스트 24GB에서 스왑 재발(12-22 스왑 28GB, 전량 시험 20분 초과). 완화책 | 아니오 | 예(Docker 설정 변경·재시작) |
| 4 | 고카디널리티 filterable·sortable 축소 또는 구간화(`sucsf_bid_rate`, `filter_amount`, `source_id` 등) | facet·정렬 DB 7.65GiB(used의 45%), 갱신 페이지 범위 | 색인 크기·쓰기량·메모리 감소, 증분 시간 개선 기대 | 목록 필터·정렬 동작 변경, 동등성 시험과 화면 확인 필요 | 예 | 예(화면·검색 동작) |
| 5 | compose 에 `MEILI_MAX_INDEXING_MEMORY`·`MEILI_MAX_INDEXING_THREADS`와 `mem_limit`·`cpus` 명시 | 상한 없음(기본 스레드=14코어, 예산=RAM 2/3 ≈ 6.47GiB) | 다른 컨테이너 기아와 전체 재색인 폭주 방지. 관측 CPU 가 0.25코어라 현 증분 병목 자체는 줄이지 못한다 | 전체 재색인 시간 증가. 값 결정에 실측 필요 | 아니오 | 예(설정 변경) |
| 6 | `configure_index`가 매 동기화마다 `POST /indexes`와 `PATCH settings`를 보내지 않도록 정리 | 매 회차 실패 task 1건·설정 task 1건(합 0.1초 미만). 설정 변경 시 의도치 않은 재색인 위험 | task 이력 노이즈 제거, 설정 변경 사고 위험 감소 | 낮음. 초기 생성·설정 경로 시험 필요 | 아니오 | 아니오(동작 동일, 코드 시험 필요) |
| 7 | `nightly_schedule`의 `search`에 `collected_since` 전달 또는 야간 스케줄을 끈 상태 유지 | 잠재적 야간 852만 건 전량 upsert 경로 | 미래의 대량 재적재 방지 | 현재 기본값 False, 운영 기록 0회. 켜려면 코드 수정과 시험 필요 | 아니오 | 예(스케줄 운영 결정) |
| 8 | `pagination.maxTotalHits` 하향(예: 10,000) | 검색 exact count·깊은 offset 비용 | 검색 비용 상한 | 현재 페이지 상한(`MAX_LIST_PAGE = 1,000`)·화면 요구와 함께 검토 | 아니오 | 예(검색 동작) |
| 9 | 삭제 정리 스크립트 정기 실행 또는 동기화 후 삭제 반영 | 고아 문서 제거 | 정합성 개선. LMDB 파일 크기는 줄지 않음 | 대량 삭제 상한(`--max-ratio`)·수동 승인 유지 | 아니오(삭제만) | 예 |
| 10 | 공고·낙찰 색인 분리 | 재색인·운영 범위 축소 | 장애 격리·부분 재색인 | 코드·재색인·패리티 시험 변경. 문서당 저장량 감소 효과는 작음 | 예 | 예 |

1순위 근거: 22:53 task 4618 에서 시간 배분이 확정된 유일한 지배 항목이 word prefix 후처리 797.2초/872.9초(91.3%)이고, 설정 응답의 `prefixSearch: indexingTime`과 맞는다. 다만 부분 문자열 검색 동작 변화와 전체 재색인 비용이 따르므로, 운영 색인에 바로 적용하지 말고 빈 임시 볼륨에서 같은 209건 규모 증분으로 전후 시간을 재는 실험이 먼저다. 2순위(빈 페이지 회수)는 파일 크기를 24.30GB에서 18.29GB 수준으로 줄이지만 1순위 원인을 없애지 못하므로 단독 1순위로 두지 않는다.

---

## 8. 확인 방법 (읽기 전용, 이번 조사에서 실행하지 않은 것 포함)

1. MySQL: `uv run python scripts/db_readonly_query.py --sql "SELECT COUNT(*) AS total_results FROM bid_results"` 등 2.1절 질의.
2. Meilisearch(마스터 키는 셸 환경변수로만 전달, `.env` 값 출력 금지):
   - `curl -s -H "Authorization: Bearer $MEILI_MASTER_KEY" http://127.0.0.1:7700/stats` — `databaseSize`, `usedDatabaseSize`, `indexes.bid_records.numberOfDocuments`
   - `curl -s -H "Authorization: Bearer $MEILI_MASTER_KEY" "http://127.0.0.1:7700/tasks?statuses=enqueued,processing"` — 대기 작업
   - `curl -s -H "Authorization: Bearer $MEILI_MASTER_KEY" "http://127.0.0.1:7700/tasks?limit=20"` — 최근 task `duration`·`startedAt`·`details`·`stats.progressTrace`·`stats.internalDatabaseSizes`
   - `curl -s -H "Authorization: Bearer $MEILI_MASTER_KEY" http://127.0.0.1:7700/indexes/bid_records/settings` — `prefixSearch`, `facetSearch`, `proximityPrecision`
3. 컨테이너 관찰: `docker stats --no-stream`을 수 회 샘플링하고 `docker compose logs meilisearch`로 색인 작업 로그를 확인한다. docker stats 의 CPU% 는 100%=1코어, `BlockIO` 는 컨테이너 기동 이후 누적값이다. CPU 25%를 코어 수로 환산하지 말고 0.25코어로 읽는다.
4. 볼륨 분해: 색인 디렉터리 하위 파일 크기(`data.mdb`, `lock.mdb`), `data.ms/tasks` 크기 확인. `du` 의 G 와 API 바이트 값의 10진/2진 기준을 구분한다.

---

## 9. 미확인 사항

- 22:53 task 4618(209건)의 트리거를 DB 실행 기록·크론에서 찾지 못했다. `schedule_catchup`은 skipped 였고, 평일 낮 크론 시각도 아니다. 23:25 조회 시 대기 작업은 0건이었다.
- CPU 0.25코어 스냅숏은 단일 값이고 user/system/iowait 분해가 없다. I/O 병목 귀속은 task 의 word prefix 후처리 시간과 누적 블록 읽기 2.3TB에서 나온 추정이다.
- 12-19 요약(568,942건 1.3분)의 작업 종류·배치별 상세와 12-21 UTC 16배치 중 원문에 없는 7배치의 값은 확인하지 못했다.
- VM 메모리 20GB→10GB 축소 시각은 12-22 오전으로만 기록돼 있고, 축소 전후 배치 시간 차이에서 축소 효과만 분리하지 못했다.
- 빈 페이지 6.02GB를 만든 연산별 기여(재색인·upsert·설정 변경)와 고아 문서 수는 미측정이다.
- 내부 DB 목록은 task 4618의 `internalDatabaseSizes` 스냅숏이며 합계 16.61GiB와 API used 17.03GiB의 차이 0.42GiB는 목록에 없는 내부 DB·반올림으로 추정한다.
- 3.2절의 문서 원문 크기(약 4.8GB)는 최근 30일 표본 문자열 길이에 필드 키를 더한 추정이다.
- `.env` 값은 읽지 않았다. 야간 스케줄 활성 여부는 기본값(`False`)과 `pipeline_executions`의 `nightly_schedule` 0회 기록으로 추정했다.
- Meilisearch API 는 이번 조사에서 직접 호출하지 않았고, 관리 API 원문(`.orca/evidence/meili_tasks_20261222.txt`)과 코디네이터 조회 요약을 사용했다.

---

## 10. 참고

- 코드
  - `src/app/services/search_index.py` — `INDEX_UID`, 배치 상수, 문서 생성, 설정, `configure_index`, 검색·count, `sync_search_index`
  - `src/app/services/search_index_parity.py` — 패리티 검사와 `count(dataset=...)` 호출
  - `src/tasks/automation_tasks.py`, `src/tasks/automation_steps.py`, `src/tasks/run_mode_matrix.py` — 실행 모드별 `search` 스텝과 `collected_since`
  - `src/tasks/scheduled_tasks.py`, `src/tasks/worker.py` — 크론, 기동 따라잡기, `intraday_collect`, 예열
  - `scripts/sync_search_index.py`, `scripts/sync_search_index_deletions.py` — 수동 전체 재색인, 수동 삭제 정리
  - `docker-compose.yml:266-277` — meilisearch 서비스 환경변수·상한
- 실측·증거 자료
  - `.orca/evidence/meili_tasks_20261222.txt` — 12-19~12-22 날짜별 task·배치 요약, 개별 배치 목록, engine version, settings 응답, 최신 task 3건의 progressTrace·internalDatabaseSizes
  - `docs/ops/rpo_rto_policy.md:40`, `:52` — 빈 볼륨 전체 재색인 951.2초/23.3GB·839.3초/21.8GB, 문서 8,318,760건
  - `docs/handoff/session_20260925_handoff_parallel_and_rto_drill.md:59` — 색인 크기 실측 비교
  - `docs/handoff/handoff_20261110_session_close.md:15`, `:45` — 전체 재색인 45분, 중단 1건
  - `docs/handoff/handoff_20261124_close.md:80` — 색인 23.7GB, Meilisearch 7.4GB RSS, VM 17.5GB
  - `docs/handoff/handoff_20261125_close.md:8`, `:50` — 문서 8,434,634건, VM 메모리 20GiB 증설
  - `docs/handoff/handoff_20261129_close.md:76` — 색인이 VM 메모리보다 큼
  - `docs/handoff/handoff_20261205_close.md:38`, `docs/handoff/handoff_20261206_close.md:47` — 최근 전체 재색인
  - `docs/handoff/handoff_20261222_close.md:55` — Docker 메모리 한도 20GB → 10GB 축소
  - `docs/handoff/handoff_20261222_evening_close.md:54-55` — worker·app 메모리, Meilisearch 볼륨·CPU 관찰
  - `docs/analysis/meili_ranking_sort_first_20261124.md` — 색인 규모·검색 지연 실측
- Meilisearch 1.14 문서 태그(`v1.14`): `learn/indexing/indexing_best_practices.mdx`, `reference/api/settings.mdx`
