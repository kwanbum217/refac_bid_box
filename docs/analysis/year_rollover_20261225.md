# 연도 전환 시험 안정화와 운영 코드 점검

> **작성일**: 2026-12-25
> **버전**: v1.0.0
> **대상 시험**: 2027년 1월에 깨지던 7건

---

## 1. 요약

| 구분 | 결과 |
| --- | --- |
| 시험 수정 | 3개 시험 파일의 날짜 의존 7건을 시험 안 시계 고정·고정 기준 시각으로 바꿈 |
| 신규 회귀 시험 | `tests/test_january_date_20261225.py` 에서 네 날짜를 운영 시계만 바꿔 확인 |
| 정적 위생 | `tests/test_suite_stability_hygiene_20261224.py` 에 월 경계 시계 누락 검출 2종 추가 |
| 운영 코드 | 월별 이용량·크레딧 경계는 연도 전환을 처리하나, 기관 고시금액 하드코딩과 시계 중복 조회를 문서화 |

---

## 2. 깨지던 7건과 원인

기준일은 `NOW = datetime(2026, 12, 1/3, 3, 0)` 이고 원장 기간은 2026년 12월
(`DEC_PERIOD_START = 2026-11-30T15:00:00Z`)로 고정했지만, 운영 경로는
`utcnow()` 로 실제 현재 달을 계산했습니다. 2027년 1월에는 실제 달이 2027-01 이
되어 시드한 2026-12 원장이 이번 달 사용량에 잡히지 않았습니다.

| 시험 파일 | 2027년 1월에 깨지는 시험 | 원인 |
| --- | --- | --- |
| `tests/test_copilot_usage_wiring_20261201.py` | `test_print_report_replaces_body_when_quota_exceeded`, `test_mypage_shows_monthly_usage_bar`, `test_print_blocked_shows_credit_balance_when_enabled` | 경로의 `entitlements.utcnow()` 미고정 |
| `tests/test_copilot_credit_wiring_20261203.py` | `test_credit_used_after_quota`, `test_print_blocked_shows_credit_balance`, `test_pdf_blocked_returns_403_with_credit` | 경로의 `entitlements.utcnow()`·`credits.utcnow()` 미고정 |
| `tests/test_backend_rest_fixes.py` | `test_bid_ntce_dt_feeds_time_features` | 공고일이 없는 특징이 `pd.Timestamp.now().month` 를 쓰므로 1월에는 고정 공고일 2024-01 과 월이 같아짐 |

수정 내용:

- 이용권·크레딧 시험은 `monkeypatch` 로 운영 모듈의 `utcnow` 를 `NOW` 에 고정했습니다.
- 특징 시험은 공고일이 없는 쪽에도 기준 날짜 `bid_clse_dt` 를 명시해 요청 시각
  월을 비교 대상에서 뺐습니다.
- 운영 코드의 월별 이용량 초기화와 특징 계산 결과 자체는 바꾸지 않았습니다.

---

## 3. 날짜 검증

`tests/test_january_date_20261225.py` 는 시스템 시각을 바꾸지 않고 운영 모듈의
시계만 바꿔 다음 네 시각에서 확인합니다.

| 시각(UTC) | KST 날짜 | 검증 대상 |
| --- | --- | --- |
| 2026-12-31 03:00 | 2026-12-31 | 12월 기간 시작, 다음 달 경계 |
| 2027-01-01 03:00 | 2027-01-01 | 12월에서 1월로 넘어가는 연도 경계 |
| 2027-01-23 03:00 | 2027-01-23 | 1월 중순 고정 상수 |
| 2027-02-28 03:00 | 2027-02-28 | 2월에서 3월 경계 |

검증 항목은 KST 달력 월 이용량 합·한도, 크레딧 기간 경계와 지난달 차감
재열람 차단, 공고일이 없을 때의 특징 월·레짐입니다.

---

## 4. 정적 위생 시험이 놓친 이유와 확장

`tests/test_suite_stability_hygiene_20261224.py` 는 기존에 고정 횟수 짧은
`sleep` 루프만 AST 로 검사했고, 시험이 실제 시계를 고정하지 않은 채 달력 월
데이터를 심는 패턴은 보지 않았습니다. 다음 두 규칙을 오탐 없이 추가했습니다.

| 규칙 | 검출 대상 | 현재 위반 |
| --- | --- | --- |
| 경로 기간 시계 | `TestClient` 를 만들고 `period_start` 원장을 심으며 고정 `datetime(...)` 을 쓰지만 `utcnow`·`kst_now` 등 시계 패치가 없는 시험 | 0건 |
| 특징 요청 시계 | `build_feature_dict` 호출에 공고 관련 날짜 키가 없고 `month`·`is_post_regime_shift` 를 단언하지만 시계 패치가 없는 시험 | 0건 |

두 규칙 모두 탐지기 자체 시험과 저장소 전수 검사를 갖습니다. 예외 목록은
추가하지 않았습니다.

---

## 5. 운영 코드 점검

### 5.1 연도 전환을 정상 처리하는 경로

| 파일:줄 | 확인 내용 |
| --- | --- |
| `src/app/services/copilot/entitlements.py:120-138` | KST 월 시작 계산과 `month == 12` 다음 달 연도 증가 처리 |
| `src/app/services/copilot/credits.py:88-100` | KST 월 `[시작, 끝)` 계산의 12월 연도 증가 처리 |
| `src/app/services/api_collector.py:1088-1091` | 수집 월 시작의 12월->다음 해 1월 처리 |
| `src/rag/query_planning.py:2761-2847` | 월만 지정한 상대 날짜의 연도 보정, 분기 시작 연도 보정 |
| `src/rag/answer_format.py:700-716` | 현재 연·월 비교로 상대 월 라벨 결정 |
| `src/app/services/business/win_records.py:149-156` | 윤년 2월 29일 3년 전 날짜 보정 |
| `src/app/services/copilot/events.py:146-157` | `subtract_months` 의 연도·월 보정과 말일 클램프 |

### 5.2 잔여 위험과 재현 방법

#### 기관 규칙의 2026년 고시금액 하드코딩

- 위치: `src/app/services/evaluation_rules_institution.py:239`,
  `src/app/services/evaluation_flat_zones.py:32`
- 내용: 두 상수는 `notice_amount_for_year(2026)` 을 모듈 로드 시 고정합니다.
  `src/ml/notice_amount.py` 의 연도 표에서 2027년은 기본값 220,000,000원이고
  용역 기술 규칙의 첫 구간 상한(`src/app/services/evaluation_rules.py:1284`)은
  `resolve_score_params` 가 공고일 연도 값으로 치환하지만, 기관 규칙·평탄 구간은
  2026년 230,000,000원을 계속 씁니다.
- 영향: 2027년 공고일을 가진 기관 규칙 평가에서 고시금액 경계가 2027년 기본값
  220,000,000원이 아니라 230,000,000원으로 남아, 추정가격 220,000,000원 이상
  230,000,000원 미만 구간의 구간 판정이 달라질 수 있습니다. 2027년 고시금액이
  공식 확정되기 전까지의 의도된 스냅샷인지 확인이 필요합니다.
- 재현: `notice_amount_for_year(2027)` 은 220,000,000원인데
  `evaluation_rules_institution._INSTITUTION_NOTICE_AMOUNT` 는
  230,000,000원입니다. 2027-01-01 공고일과 추정가격 225,000,000원으로 기관
  규칙을 평가하면 2027 기본값 기준과 다른 구간이 선택되는지 비교합니다.

#### 한도 판정과 원장 기록의 시계 중복 조회

- 위치: `src/app/services/copilot/entitlements.py:444-452`, `477-480`
- 내용: `consume(now=None)` 은 `moment = utcnow()` 로 한 번 읽고,
  `_evaluate(now=None)` 가 내부에서 `utcnow()` 를 다시 읽은 뒤, 원장 기간 시작은
  처음 읽은 `moment` 로 계산합니다. 크레딧 차감에도 처음 `moment` 를 넘깁니다.
- 영향: KST 월 경계(매월 1일 00:00, 특히 2027-01-01) 순간 두 조회 사이에 달이
  바뀌면 판정은 새 달, 원장 기록은 이전 달 기준이 될 수 있어 한도·크레딧 중복
  차감이나 월 귀속이 어긋날 수 있습니다. 현재 시각을 주입하면 재현됩니다.
- 재현: `utcnow` 를 첫 호출은 `2026-12-31T14:59:59.999999Z`, 두 번째 호출은
  `2026-12-31T15:00:00Z` 로 번갈아 돌려주고 `consume(now=None)` 을 호출해
  판정의 `period_start` 와 기록 원장의 `period_start` 를 비교합니다.

#### 윤년 창 계산의 365일 근사

- 위치: `src/app/services/report/notice_facts.py:266`
- 내용: 최근 3년 창을 `timedelta(days=3 * 365)` 로 자릅니다. 2027년 1월에는
  경계가 정확히 맞지만 2028년 2월 29일 이후에는 하루 어긋날 수 있습니다.
- 영향: 2027년 1월 즉시 고장은 아니며 2028년 윤년에 3년 전 같은 날짜 하루가
  창에서 빠지거나 더해질 수 있습니다.
- 재현: 기준 시각을 2028-03-01 로 두고 2025-03-01 00:00~24:00 낙찰 결과가
  조회 창에 포함되는지 비교합니다.

---

## 6. 결론

- 7건은 실제 달력 월에 의존하던 시험 결함이었고 운영 코드의 월별 계산 결과는
  바꾸지 않았습니다.
- 2027년 1월에 바로 깨지는 운영 코드 오류는 재현되지 않았습니다. 다만 기관
  고시금액 2026년 상수와 `consume` 시계 중복 조회는 위의 재현 조건에서 경계
  불일치를 만들 수 있으므로 후속 작업으로 확인이 필요합니다.
