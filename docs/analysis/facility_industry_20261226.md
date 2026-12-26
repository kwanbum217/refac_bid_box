# 시설관리(1260) 다섯 번째 대상 업종 추가

> **작성일**: 2026-12-26
> **근거**: 2026-12-26 사용자 승인 (`industry_scope` 게이트)

---

## 1. 요약

건물(시설)관리용역(면허 1260, 화면 문구 "시설관리")을 다섯 번째 대상 업종으로 넣었다. 공고 목록, 낙찰 결과, 비교 통계, 홈 집계, 관심 업종, 매일 자동 판정이 1260 공고를 함께 다룬다. 가격 예측 모델의 학습, 승격, 감시, 적용 대상은 4개 업종(면허 코드 12개)으로 고정했다.

`src/app/services/bid_queries.py` 에 목록이 둘 있다.

| 상수 | 업종 | 용도 |
| --- | --- | --- |
| `BID_INDUSTRY_GROUPS` / `BID_INDUSTRY_CODES` | 5개(코드 13개) | 화면, 통계, 관심 업종, 매일 판정 |
| `MODEL_INDUSTRY_GROUPS` / `MODEL_INDUSTRY_CODES` | 4개(코드 12개) | 가격 모델, 정답 세트, 챗봇 잡음 면제, 예비가격 수집 우선순위 |

---

## 2. 정본을 읽는 곳의 결정

| 위치 | 결정 | 이유 |
| --- | --- | --- |
| `src/app/api/ui.py` 목록·결과·마이페이지 | 넓힘 | 화면 대상 |
| `src/app/services/bid_queries.py` `industry_filter_codes`, `industry_groups_payload`, 낙찰 결과 목록 | 넓힘 | 화면 대상 |
| `src/app/services/compare_stats_snapshots.py` | 넓힘 | 비교 통계 대상 |
| `src/app/services/home_summary.py` | 넓힘 | 홈 집계 대상 |
| `src/app/services/bid_preferences.py` | 넓힘 | 1260 을 관심 업종으로 저장할 수 있어야 함. 저장값은 바꾸지 않음 |
| `src/app/services/copilot/self_report.py` 보유 면허 선택 | 넓힘 | 사용자가 직접 고르는 값이며 AI 비용이 늘지 않음 |
| `scripts/reclass_batch.py` 모집단 | 넓힘 | 매일 자동 판정. 공고명 낱말 `CORE4_TITLE_LABELS` 는 그대로이고 1260 은 면허 코드로만 고름 |
| `src/tasks/core4_coverage_history.py`, `scripts/judge_coverage.py`, `scripts/report_judge_freshness.py` | 넓힘 | 판정 모집단을 따라감 |
| `src/app/services/judge/key_shadow.py` | 넓힘(코드 수정 없음) | 배치 판정 함수를 그대로 부름. 회차 상한은 그대로 |
| `src/ml/floor_excess_model.py`, `src/ml/auto_promotion.py`, `src/ml/core4_floor_frame.py`, `src/ml/core4_floor_monitor.py` | 유지 | 모델 모집단이 바뀌면 안 됨 |
| `scripts/copilot_gold_candidates.py` | 유지 | 정답 세트 도구 |
| `scripts/eval_servc_*`, `scripts/core4_prospective.py` | 유지 | 모델 평가. 업종 목록을 자체 상수나 `core4_floor_frame` 에서 읽음 |
| `bid_queries.industry_code_match_clause` (`src/rag/industry_terms.py`, `src/tasks/scheduled_tasks.py` 예비가격 수집) | 유지 | 챗봇 검색 결과와 수집 우선순위(모델 학습 재료)가 바뀌지 않게 함 |
| 독소조항 스캔 등 AI 비용 기능 | 유지 | 대상을 넓히지 않음 |

---

## 3. 옛 범위 값이 섞이지 않게 한 장치

| 값 | 조치 |
| --- | --- |
| 비교 통계 스냅숏 | `COMPARE_STATS_DEFINITION_VERSION` 4에서 5로 올림. 스냅숏 키가 `...:v5` 로 바뀜 |
| 비교 통계 응답 캐시(직전 정상 응답 포함) | 캐시 키에 정의 판이 들어 있어 함께 바뀜 |
| 홈 입찰 중 건수·마감 구간 | 키를 `home:summary:servc_counts:v5` 로 올림 |
| 검색 결과 캐시 | 키에 업종 코드 목록이 들어 있어 조치 불필요 |
| 관심 조건 건수·목록·마감 임박 캐시 | 저장한 업종 코드로 키를 만들고 뜻이 같아 조치 불필요 |

Meilisearch 는 문서에 모든 면허 코드가 이미 들어 있다. 2026-12-26 에 운영 색인을 읽기 전용으로 조회해 `license_codes = "1260"` 이 `announcement` 와 `result` 양쪽에서 결과를 돌려주는 것을 확인했다. 재색인은 필요 없다.

---

## 4. 배포 직후 절차

새 판의 스냅숏이 없는 동안 비교 분석 화면은 "집계 중"(`pending=true`)으로 답한다. worker 의 5분 주기 예열이 채우며, 바로 채우려면 app·worker 재시작 뒤 다음을 실행한다.

```sh
docker compose exec worker python -c "from src.tasks.scheduled_tasks import _rebuild_compare_stats_snapshots as r; print(r())"
```

홈 입찰 중 건수도 새 키가 채워질 때까지(worker 예열 주기 10분) "집계 중"이다.

---

## 5. 판정 커버리지

`data/judge_daily/coverage_history.jsonl` 의 최상위 값은 이전과 같은 4개 업종 모집단이라 이력이 이어지고 하락 알림 기준도 같다. 4개 업종에 들지 않고 1260 으로만 들어온 공고는 `facility` 항목에 따로 센다. 공고명 낱말(청소 등)에 걸리는 1260 공고는 4개 업종 쪽에 남는다. 수동 측정은 `scripts/judge_coverage.py --industry core4|facility|all` 로 나눠 본다.

---

## 6. 성능 (운영 DB 읽기 전용, `EXPLAIN ANALYZE` 3회 번갈아, ms)

| 질의 | 4개 업종 | 5개 업종 |
| --- | --- | --- |
| 공고 목록 첫 쪽 | 2429, 1599, 1616 | 1837, 1743, 1724 |
| 공고 전체 건수 | 1625, 1620, 1605 | 1712, 1710, 1700 |
| 비교 통계 공고 건수 | 1622, 1625, 1604 | 1714, 1732, 1731 |

중앙값 기준 약 1.05~1.08배로 1.5배 기준 안이다.
