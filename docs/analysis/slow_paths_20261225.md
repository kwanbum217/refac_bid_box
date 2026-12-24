# 느린 경로 3종 수정 기록 (2026-12-25, task_01baa8dbeff9)

> 작성일: 2026-12-25
> 대상: 챗봇 통계 질의, 첫 화면 예열, 상태 확인
> 근거: `.orca/evidence/audit_runtime/audit_runtime_20261225.md` 2장 D·3.1·4장, 운영 DB 실측

---

## 1. 요약

| 문제 | 원인 | 수정 | 확인 |
| --- | --- | --- | --- |
| "이번 주 마감되는 위생관리 공고 보여줘" 993,946ms | 마감일 창만 있고 분류·공고일 조건이 없어 `bid_announcements` 7,344,988행 전수 스캔. 업종 `LIKE` OR 체인과 `WITH RECURSIVE` 치환이 모든 행에 적용 | 기존 `ix_bid_ann_cat_clse` 선두 열인 `category IN (4개 분류)`와 MySQL `FORCE INDEX` 힌트로 마감일 창을 먼저 좁힘. 업종 판정은 `CASE` 로 양성 키워드를 먼저 거름 | EXPLAIN `type=range`, `key=ix_bid_ann_cat_clse`, `rows=5994` (기존 `type=ALL`, `key=NULL`, `rows=7,344,988`). 기관 순위 질의 991,512ms -> 0.46초 |
| 챗봇 통계 질의가 DB 를 무제한 붙잡음 | 서버 실행 시간 상한 없음 | 설정값 `RAG_STATS_QUERY_MAX_EXECUTION_TIME_MS`(기본 60,000ms)로 모든 정형 질의 SELECT 에 `/*+ MAX_EXECUTION_TIME(n) */` 부착. 상한 초과 시 남은 집계를 취소하고 조회를 중단하며 `query_skipped=true` 와 조건 축소 안내를 돌려줌. 실패·시간 초과 결과는 캐시에 저장하지 않음. 야간 예열은 `RAG_STATS_WARM_MAX_EXECUTION_TIME_MS`(기본 300,000ms) | 상한 1ms 실측: 0.76초에 `query_skipped=true`, 안내 문구 반환, 캐시 키 0개. 같은 질의 재실행 시 정상 집계 |
| `/health/ready` 스레드 누적·무제한 대기 | `asyncio.wait_for(asyncio.to_thread(...))` 타임아웃 뒤에도 작업 스레드가 살아 계속 실행. LLM 확인은 타임아웃 자체가 없음 | 확인 이름·함수별로 살아 있는 스레드를 추적해 타임아웃 돼도 끝나지 않은 확인은 새로 띄우지 않음. 스레드는 데몬으로 두고 완료 시 정리. LLM 확인에도 `CHECK_TIMEOUT_SECONDS` 제한 적용. 응답 필드는 그대로 | 느린 확인 20회 연속 호출 시 추가 스레드 최대 1개(기존 최대 20개). LLM 확인 지연 시 0.4초 안에 `ok=false`, `detail=TimeoutError` |
| 첫 화면 예열 4분 이상 정지 | 16분 통계 질의와 DB 경합. 저장 관심 조건 중복 계산 여지. 일부 조건 실패가 스케줄 상태에서 성공으로 보임 | 같은 조건(`license_codes` 순서 + `region_code`) 중복 건너뜀. 부분 실패 시 `status=partial_failure`(전부 실패 시 `failed`)를 페이로드에 실어 스케줄 래퍼의 `status=success` 를 덮음. 입찰 중 조건 질의가 기존 `ix_bid_ann_cat_clse` 를 타는지 EXPLAIN 확인 | 예열 1회 실측 0.369초(`open_count=267`, `matching_warmed=2`, `matching_failed=0`). 세 질의 모두 `key=ix_bid_ann_cat_clse`, `rows=7694`/`2688` |

---

## 2. 전후 측정

측정 방법: 운영 MySQL 같은 스냅샷에서 `MAX_EXECUTION_TIME(60000)` 을 세션에 걸고 정형 질의를 실행했다. 기준값은 감사 보고서 실측과 이번 재측정, 변경 후는 같은 질의를 같은 순서로 재측정했다. 운영 컨테이너가 동시에 수집 중이어서 같은 질의의 행 수가 측정 사이에 소폭 변동할 수 있어, 결과 동일성은 합성 SQLite 시험과 조건 동치(분류 4종 전수, `CASE` 단락 동치)로 함께 확인했다.

| 질문 | 기준 시간 | 변경 후 시간 | 결과 확인 |
| --- | ---: | ---: | --- |
| 이번 주 마감되는 위생관리 공고 보여줘 | 993,946ms (감사, 기관 순위 991,512ms·5,663,499행) | 7,976ms (재측정 59,442ms, 콜드 스캔) | 조건 동치·SQLite 회귀 시험 통과. 마감일 기관 순위 0.46초 |
| 최근 한 달 위생관리 공고 목록 | 65,389ms | 6,095ms | 결과 해시 `bf75125917946d07` 동일 |
| 이번 달 청소 용역 공고 건수 | 16,134ms | 0.634ms | 결과 해시 `d95c992b9ff54134` 동일 |
| 2025년 3분기 파견 용역 공고 건수 | 전수 스캔 경로 | 1,237ms | 결과 해시 `f4d097479d6ab25b` |
| 최근 1개월 경비 낙찰률 | 전수 스캔 경로 | 0.332ms | 결과 해시 `13e88a1faf4e5258` |
| 2025년 하반기 위생관리 공고 건수 | 전수 스캔 경로 | 7,071ms | 결과 해시 `d44a0d2459703bd6` |
| 2025년 상반기 시설관리 낙찰 금액 | 전수 스캔 경로 | 3,880ms | 결과 해시 `1f809bd8bd9d5007` |
| 올해 시설관리 낙찰 금액 | 전수 스캔 경로 | 6,333ms | 결과 해시 `669279e9d058d4b7` |

참고 단서:

- 감사 보고서의 "파견 용역 평균 낙찰률은?" 기준 실측은 10,314ms 였다.
- `bid_results` 전체(1.3GB, 3.5M 행)를 공고명 조건으로 훑는 낙찰 집계는 콜드 캐시에서 수십 초가 걸린다. 새 색인은 추가하지 않았고, 그래서 질의 상한 60초와 결과 캐시로 상한을 보장한다. 기존 `ix_bid_results_repeat_hist` 는 공고명 컬럼을 포함하므로 조건이 맞을 때만 힌트로 지정하되, 옵티마이저가 커버링으로 쓸 수 없는 집계에서는 채택되지 않는다.
- 마감일 창 + 업종 조건의 공고 집계는 분류 4종(`Thng`, `Cnstwk`, `Servc`, `Frgcpt`, 모두 NOT NULL)을 명시해도 결과가 같다. 업종 잡음 규칙의 `CASE` 전환은 잡음 제외·업종 코드 면제 의미를 그대로 두고 `EXISTS` 치환을 양성 키워드 일치 행에만 평가하게 한다.

### 2.1 EXPLAIN 실측

- 변경 전(감사 `explain_closing_soon.json`): `bid_announcements` `type=ALL`, `key=NULL`, `rows=7,344,988`, `Extra=Using where; Using temporary; Using filesort`
- 변경 후 기관 순위: `bid_announcements` `type=range`, `key=ix_bid_ann_cat_clse`, `key_len=51`, `rows=5994`, `Extra=Using index condition; Using temporary; Using filesort`
- 첫 화면 예열(홈 개수·관심 조건 목록·마감 임박): 모두 `type=range`, `key=ix_bid_ann_cat_clse`, `rows=7694`/`2688` -> 입찰 중 공고로 먼저 좁히는 것을 확인했고 추가 힌트는 넣지 않았다.

### 2.2 상한 동작

- 상한 1ms, 문제 질의 실행: 0.76초에 `query_skipped=true`, `insufficiency_hints=["질의 실행 시간 상한을 넘어 조회를 중단했습니다. 기간이나 업종 등 조건을 더 좁혀 다시 질문해 주세요."]`, 캐시 키 0개.
- 같은 질의를 정상 상한으로 재실행하면 `query_skipped` 없이 집계를 반환했다.
- 야간 예열 경로(`warm_rag_region_stats`)는 호출 스택을 인식해 별도 상한을 쓰고, 시험에서는 `retrieve_structured_data(..., warmup=True)` 로 확인한다.
- SQLite 시험 환경에서는 방언 확인 후 힌트를 붙이지 않아 기존 동작이 유지된다.

---

## 3. 시험

`tests/test_slow_paths_20261225.py` 8건이 기준 코드에서 실패하고 수정 뒤 통과한다.

- 마감일+업종 공고 질의가 `ix_bid_ann_cat_clse` 와 분류 `IN` 을 사용
- 날짜 없는 업종 낙찰 질의가 `ix_bid_results_repeat_hist` 를 사용
- 일반 상한과 예열 상한이 다르게 적용
- 상한 초과가 안내로 바뀌고 캐시를 오염시키지 않음
- 느린 확인 20회에도 스레드가 늘지 않음
- LLM 확인 타임아웃
- 중복 관심 조건 1회만 예열
- 부분 실패가 `partial_failure` 상태로 드러남

검증 명령:

```sh
uv run pytest tests/ -q -m 'not data_assets'
uv run mypy src
python3 scripts/validate_agent_rules.py --quiet
```
