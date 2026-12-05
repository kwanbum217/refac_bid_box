# 02 카드 납기·계약기간 규칙 v1 잔존 조사

> 작성일: 2026-12-04
> 대상: `bid_risk_findings` 의 `rule_version='v1'` 행
> 결함: N5A. v1 납기·계약기간 규칙이 날짜의 "일"을 기간 일수로 읽음
> 수정: 규칙 v2 (`src/app/services/copilot/risk_scan.py:30`), 시험 `tests/test_copilot_risk_period_date_misread_20261204.py`
> 성격: 읽기 전용 조사. 코드·DB·재스캔 결과를 변경하지 않음

---

## 1. 요약

| 항목 | 값 |
| --- | --- |
| v1 행 / 공고 | 121행 / 54건 |
| v1 납기·계약기간(period) 행 / 공고 | 67행 / 39건 |
| v1 period 행 중 값이 1~31 | 50행 |
| 그중 날짜 표현과 함께 있어 오독으로 보이는 행 / 공고 | 17행 / 15건 |
| v2 행 / 공고 | 4행 / 1건 |
| v1 만 있고 v2 가 없는 공고 | 54건 |
| 그중 입찰 마감이 지나지 않은 공고 | 54건 (전부) |
| v1 과 v2 행을 동시에 가진 공고 | 0건 |
| 읽기 경로의 `rule_version` 필터 | 없음 (v1 이 그대로 노출) |
| 권고 | (나) 입찰 중 공고만 재스캔. 단 v1 행 정리 또는 읽기 필터가 선행되어야 함 |

핵심 판단: v1 행은 지금도 02 카드에 표시되며, 그중 17행은 "2027년 12월 31일" 같은
날짜를 "31일"로 읽은 값이다. 15개 공고 모두 입찰 마감 전이므로 방치할 수 없다.
다만 재스캔만으로는 해결되지 않는다(4장).

---

## 2. Q1. 읽기 경로는 `rule_version` 으로 거르는가

**아니오. 웹·API·PDF 어느 경로도 `rule_version` 으로 거르지 않는다. v1 행은 그대로 노출된다.**

| 경로 | 코드 | 필터 |
| --- | --- | --- |
| 카드·요약 공통 조회 | `src/app/services/copilot/risk_findings.py:206` `load_findings` | 질의 조건은 공고번호·차수뿐(`221`~`225`). `rule_version` 없음 |
| 요약 조립 | `src/app/services/copilot/summary.py:404` | `load_findings(session, keys)` 결과를 그대로 사용 |
| 02 카드 조립 | `src/app/services/copilot/cards.py:617` `_risk_card` | `_visible_findings`(`cards.py:679`)는 업종 조항 플래그만 거름. 버전 필터 없음 |
| 카드 항목 생성 | `src/app/services/copilot/cards.py:746` `_risk_card_with_findings` | `highest_by_clause(findings)` 로 조항별 1건 표시. 버전 필터 없음 |
| 목록 칩 높음 건수 | `src/app/services/copilot/bulk_facts.py:196`~`201` | `level='high'` 만 조건. `rule_version` 없음 |
| 인쇄·PDF | `src/app/services/copilot/pdf_report.py:59` | 카드 dict 를 그대로 받아 그림. 별도 조회 없음 |

즉 v1 잔존 행은 사용자 화면에 실제로 보인다. 02 카드 문구는 `finding_text`
(`risk_findings.py:286`)가 `rule_version` 을 보지 않고 값과 단위만 쓴다. v1 period 행은
전부 `unit='days'`, `level='info'` 이므로 카드에는 `납기·계약기간 31일 — 자체 통계 비교는 후속`
형태로 표시된다.

참고로 저장 경로는 버전을 구분한다. `analyze_notice` 는 같은 공고·같은 `RULE_VERSION`
(현재 `v2`) 행만 지운다(`risk_findings.py:164`~`169`). 따라서 v1 행은 재스캔 후에도 남는다.

---

## 3. Q2~Q4. 운영 잔존 규모

질의는 모두 `uv run python scripts/db_readonly_query.py --sql "..."` 로 실행했다.
`rule_version` 별 전체 규모는 아래와 같다.

### 3.1 Q2. 버전별 행·공고 수

| rule_version | 행 | 공고 |
| --- | --- | --- |
| v1 | 121 | 54 |
| v2 | 4 | 1 |

v1 조항별 내역:

| clause | 행 | 공고 | high |
| --- | --- | --- | --- |
| period (납기·계약기간) | 67 | 39 | 0 |
| unilateral_change | 30 | 19 | 0 |
| defect_liability | 10 | 6 | 0 |
| performance_limit | 8 | 4 | 0 |
| delay_penalty | 6 | 6 | 3 |

v2 조항별 내역: period 3행/1건, performance_limit 1행/1건.

```sql
SELECT rule_version, COUNT(*) AS rows_cnt,
       COUNT(DISTINCT CONCAT(bid_ntce_no,'-',bid_ntce_ord)) AS notices
FROM bid_risk_findings GROUP BY rule_version;

SELECT rule_version, clause, COUNT(*) AS rows_cnt,
       COUNT(DISTINCT CONCAT(bid_ntce_no,'-',bid_ntce_ord)) AS notices
FROM bid_risk_findings GROUP BY rule_version, clause
ORDER BY rule_version, clause;
```

### 3.2 Q3. 날짜 오독으로 보이는 v1 period 행

판별 기준(기계 판독, 문서 고정):

1. `rule_version='v1'`, `clause='period'`
2. `value` 가 정수 문자열이고 1 이상 31 이하 (날짜의 "일" 후보)
3. `quote` 가 다음 날짜 표현 중 하나를 포함
   - `매월 N일`
   - `N월 N일`
   - `N일까지`

```sql
SELECT COUNT(*) AS misread_rows,
       COUNT(DISTINCT CONCAT(bid_ntce_no,'-',bid_ntce_ord)) AS notices
FROM bid_risk_findings
WHERE rule_version='v1' AND clause='period'
  AND value REGEXP '^[0-9]+$' AND CAST(value AS UNSIGNED) BETWEEN 1 AND 31
  AND (quote REGEXP '매월[[:space:]]*[0-9]+일'
       OR quote REGEXP '[0-9]+월[[:space:]]*[0-9]+일'
       OR quote REGEXP '[0-9]+일[[:space:]]*까지');
```

결과: **17행 / 15공고**. 값이 1~31 인 v1 period 행 50행 중 17행이 날짜 표현과 겹친다.
나머지 33행은 "계약일로부터 10일 이내" 같은 실제 단기 기간이다.

17행을 육안으로 나누면 계약기간 종료일을 일수로 읽은 행이 15행이고, 나머지 2행은
계약기간이 아닌 날짜 표현이다(법 개정 적용일 `2018년 12월 4일`, 월간보고 제출일
`매월 7일`). 기계 기준 수치 17행을 정본으로 두고, 화면 영향이 큰 15행을 별도로 표기한다.

대표 10건:

| 공고번호 | 값 | 근거 문장 앞부분 |
| --- | --- | --- |
| R26BK01798393 | 17 | 착수일로부터 2027년 12월 17일까지 |
| R26BK01828027 | 30 | 과업기간 : 계약일로부터 2027년 6월 30일까지 |
| R26BK01847854 | 4 | 제3조(지체상금 ... 적용례) ... 2018년 12월 4일 이후에 계약기간이 만료되어 |
| R26BK01854703 | 31 | 계약기간 : 2027년 1월 1일 ~ 2028년 12월 31일 |
| R26BK01854703 | 7 | ... 월간보고서를 매월 7일 이내에 제출 |
| R26BK01859839 | 31 | 사업기간 : 착수일로부터 27년 1월 31일 이내 |
| R26BK01860189 | 31 | 본 과업의 계약기간은 2027년 1월 1일부터 2027년 12월 31일까지로 한다. |
| R26BK01870208 | 31 | 계약기간은 2027년 1월 1일부터 2028년 12월 31일까지(2년)로 하고 |
| R26BK01874892 | 1 | 제3조(계약기간) ① 본 계약기간은 2027년 1월 1일 |
| R26BK01875675 | 31 | ... 계약기간 : 계약일부터 ~ 12월 31일 |

```sql
SELECT bid_ntce_no, bid_ntce_ord, value, LEFT(quote,120) AS quote120
FROM bid_risk_findings
WHERE rule_version='v1' AND clause='period'
  AND value REGEXP '^[0-9]+$' AND CAST(value AS UNSIGNED) BETWEEN 1 AND 31
  AND (quote REGEXP '매월[[:space:]]*[0-9]+일'
       OR quote REGEXP '[0-9]+월[[:space:]]*[0-9]+일'
       OR quote REGEXP '[0-9]+일[[:space:]]*까지')
ORDER BY bid_ntce_no, bid_ntce_ord;
```

### 3.3 Q4. v1 만 있는 공고와 입찰 마감

| 항목 | 값 |
| --- | --- |
| v1 만 있고 v2 가 없는 공고 | 54 |
| 그중 `bid_clse_dt > NOW()` | 54 |
| v2 행을 함께 가진 v1 공고 | 0 |
| v1 period 행이 있는 공고 / 그중 마감 전 | 39 / 39 |
| 날짜 오독 17행이 있는 공고 / 그중 마감 전 | 15 / 15 |

v1 공고 54건이 전부 v2 공고 1건과 겹치지 않고, 전부 마감 전이다. 즉 v1 잔존은
이미 종료된 공고의 기록이 아니라 현재 진행 중인 공고의 표시값이다.
오독 15공고의 마감 시각 범위는 2026-12-04 10:00 ~ 2026-12-15 16:00 이다.

```sql
SELECT COUNT(*) AS v1_only_notices FROM (
  SELECT bid_ntce_no, bid_ntce_ord FROM bid_risk_findings
  WHERE rule_version='v1'
    AND CONCAT(bid_ntce_no,'-',bid_ntce_ord) NOT IN (
      SELECT CONCAT(bid_ntce_no,'-',bid_ntce_ord) FROM bid_risk_findings
      WHERE rule_version='v2')
  GROUP BY bid_ntce_no, bid_ntce_ord) t;

SELECT COUNT(*) AS v1_only_open FROM (
  SELECT f.bid_ntce_no, f.bid_ntce_ord FROM bid_risk_findings f
  WHERE f.rule_version='v1'
    AND CONCAT(f.bid_ntce_no,'-',f.bid_ntce_ord) NOT IN (
      SELECT CONCAT(bid_ntce_no,'-',bid_ntce_ord) FROM bid_risk_findings
      WHERE rule_version='v2')
  GROUP BY f.bid_ntce_no, f.bid_ntce_ord) t
JOIN bid_announcements a
  ON a.bid_ntce_no=t.bid_ntce_no AND a.bid_ntce_ord=t.bid_ntce_ord
WHERE a.bid_clse_dt > NOW();
```

---

## 4. 재스캔만으로는 고쳐지지 않는 이유

`analyze_notice` 의 삭제 조건은 같은 `rule_version` 행만이다(`risk_findings.py:164`~`169`).
v1 공고를 재스캔하면 v2 행이 추가될 뿐 v1 행은 남는다. 그리고 `load_findings` 는
`id` 오름차순으로 읽고(`risk_findings.py:225`), 카드는 조항별로 등급이 가장 높은
1건을 고르되 동률이면 먼저 만난 행을 유지한다(`risk_findings.py:268`~`279` 의
`>` 비교). v1 period 행과 v2 period 행은 둘 다 `info` 이므로, v1 행(id 가 작음)이
계속 대표로 선택된다.

따라서 재스캔의 효과를 내려면 다음 중 하나가 선행되어야 한다.

1. 재스캔 대상 공고의 v1 행을 지운 뒤 v2 로 다시 스캔
2. 읽기 경로(`load_findings`, `bulk_facts` 높음 건수)에 `rule_version` 필터를 넣어 v1 을 숨김

이번 조사는 위 조치를 실행하지 않았다. 운영 DB 쓰기와 재스캔은 범위 밖이다.

---

## 5. 결론과 권고

**권고: (나) 입찰 중 공고만 재스캔.**

근거 수치:

- v1 잔존은 54공고 121행이며, 그중 39공고 67행이 납기·계약기간이다.
- 날짜 오독 17행이 15공고에 남아 있고, 15공고 모두 입찰 마감 전이다.
- v1 공고 54건이 전부 마감 전이므로 (나)의 대상은 곧 v1 잔존 전체다. 마감이 지난
  v1 공고가 0건이므로 (다) 전체 재스캔과 실제 작업량은 같다. 폐쇄 공고를 건드리지
  않는다는 점에서 (나)를 택한다.
- (가) 재스캔 불필요는 성립하지 않는다. 읽기 경로에 `rule_version` 필터가 없어
  (`risk_findings.py:221`~`225`, `bulk_facts.py:198`~`200`) v1 이 그대로 보인다.

실행 시 주의:

- 재스캔 전에 대상 공고의 v1 행을 정리하거나 읽기 경로에 v2 필터를 넣어야 한다.
  그러지 않으면 4장 이유로 카드에는 v1 값이 계속 남는다.
- v1 비-period 행(unilateral_change 30행, defect_liability 10행, performance_limit 8행,
  delay_penalty 6행)도 같은 읽기 경로로 노출된다. 재스캔 범위에 함께 포함하는 편이
  일관적이다.

---

## 6. 재현 정보

| 항목 | 값 |
| --- | --- |
| 규칙 버전 상수 | `src/app/services/copilot/risk_scan.py:30` (`RULE_VERSION = "v2"`) |
| 저장·삭제 | `src/app/services/copilot/risk_findings.py:146`~`197` |
| 읽기 | `src/app/services/copilot/risk_findings.py:206`~`243` |
| 카드 | `src/app/services/copilot/cards.py:617`, `:746` |
| 목록 칩 | `src/app/services/copilot/bulk_facts.py:190`~`201` |
| PDF | `src/app/services/copilot/pdf_report.py:59` |
| 결과 테이블 | `bid_risk_findings` (`src/app/models/attachments.py:132` 부근) |
| 마감 시각 | `bid_announcements.bid_clse_dt` (`src/app/models/bids.py:377`) |
| 조사 기준 시각 | 2026-12-04, `NOW()` 기준 |
