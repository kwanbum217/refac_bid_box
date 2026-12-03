# 코파일럿 4단계 낙찰 실적 표본 검증과 자기 신고 대조 절차

> 작성일: 2026-12-04
> 대상: `src/app/services/business/win_records.py` `refresh_win_records`, `src/app/models/business.py` `account_win_records`
> 설계: `docs/design/ai_bid_copilot_stages_design_20261130.md` 8.3, 8.7, 6.3
> 데이터: 운영 MySQL 8 읽기 전용, `bid_results` 3,479,691행 (2025-01-01 이후 576,366행)
> 코드 변경: 없음

---

## 1. 검증 대상과 계산 규칙

### 1.1 설계서 8.7 완료 기준

| 항목 | 기준 | 현재 상태 |
| --- | --- | --- |
| 실적 | 사용자 표본 10명 자동 산출과 자기 신고 대조 | 운영 등록 사용자 0명이라 대조 불가 |
| 제재 | 실제 제재 사례 표본 20건 판정 일치 | 이번 Task 범위 아님 |

`account_business_identities` 0행, `account_win_records` 0행, `account_performance_records` 0행,
`accounts_customuser` 8행이다. 실제 회원을 표본으로 쓸 수 없으므로, 낙찰 기록이 있는
사업자번호 10개를 표본으로 삼아 자동 산출 계산을 독립 SQL 집계와 대조했다.

### 1.2 `refresh_win_records` 의 실제 규칙

| 단계 | 코드 위치 | 규칙 |
| --- | --- | --- |
| 대상 회원 | `win_records.py:74-87` | `account_business_identities.user_id` distinct, `bizno_lookup` 복호화 후 `normalize_bizno`. 같은 번호가 둘이면 `setdefault` 로 작은 `user_id` 만 남김(유일 제약이 있어 실제로는 1명) |
| 스캔 범위 | `win_records.py:94-107` | `bid_results.id > last_id`, `rl_openg_dt IS NOT NULL`, `rl_openg_dt >= 2025-01-01`, id 오름차순 20,000행 청크 |
| 사업자번호 추출 | `win_records.py:189-195` | MySQL 은 `JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.bidwinnrBizno'))`, 그 외 방언은 `JSON_EXTRACT` |
| 정규화 | `bizno.py:27-40` | NFKC, 공백·하이픈·유니코드 대시 제거, `F`/`f` 시작과 10자리 숫자가 아니면 `None` |
| 집계 키 | `win_records.py:120-122` | `(user_id, bid_results.category)`. 건수는 행 수, 금액은 `int(sucsf_bid_amt or 0)` |
| 쓰기 | `win_records.py:140-186` | `(user_id, period_start, category)` 유일 제약 기준 upsert, 사라진 조합 삭제, 마지막 1회 커밋 |

핵심적으로 확인한 규칙 네 가지다.

1. 기간 하한은 `2025-01-01` 이고 상한 조건은 없다. `period_end` 는 `refreshed_at` 의 날짜로
   계산되지만 스캔 `WHERE` 에 쓰이지 않고 저장 컬럼 값으로만 쓰인다(`win_records.py:72, 179`).
2. 업종은 `raw_data` 가 아니라 `bid_results.category` 컬럼을 쓴다. `raw_data` 키 20개에는
   업종 필드가 없다.
3. 금액은 `raw_data.sucsfbidAmt` 가 아니라 `bid_results.sucsf_bid_amt` 컬럼을 쓴다.
4. 같은 공고·차수를 걸러내지 않고 행 단위로 센다. `bid_ntce_no`/`bid_ntce_ord` 중복 제거가 없다.

### 1.3 함수 규칙 재현 SQL

문서에는 사업자번호 원문을 남기지 않는다. 실행 시 `<표본 사업자번호>` 를 2.2 의 가린 번호에
대응하는 값으로 바꾼다.

```sql
SELECT category,
       COUNT(*) AS win_count,
       SUM(COALESCE(sucsf_bid_amt, 0)) AS win_amount
FROM bid_results
WHERE rl_openg_dt IS NOT NULL
  AND rl_openg_dt >= '2025-01-01'
  AND JSON_UNQUOTE(JSON_EXTRACT(raw_data, '$.bidwinnrBizno')) = '<표본 사업자번호>'
GROUP BY category;
```

독립 집계는 사업자번호·개찰일·금액을 모두 `raw_data` 원문 필드에서 읽는다. 업종만
`raw_data` 에 없으므로 컬럼을 축으로 쓴다.

```sql
SELECT category,
       COUNT(*) AS raw_count,
       SUM(COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT(raw_data, '$.sucsfbidAmt')) AS SIGNED), 0)) AS raw_amount,
       COUNT(DISTINCT bid_ntce_no) AS distinct_notices
FROM bid_results
WHERE DATE(JSON_UNQUOTE(JSON_EXTRACT(raw_data, '$.rlOpengDt'))) >= '2025-01-01'
  AND JSON_UNQUOTE(JSON_EXTRACT(raw_data, '$.bidwinnrBizno')) = '<표본 사업자번호>'
GROUP BY category;
```

---

## 2. 표본 10개 대조

### 2.1 선정 규칙

2025-01-01 이후 낙찰 건수를 기준으로 많은 곳 3, 중간(40~60건) 4, 1~2건 3을 골랐다.
중간 구간은 업무구분이 2개인 업체만 골라 업종 분할을 함께 확인했다. 소량 구간에는
금액 컬럼이 NULL 인 표본(W09)을 1개 포함했다. 형식 변형 표본은 넣지 못했다. 2.5 에서
설명하듯 `bid_results` 원문에 하이픈·공백 표기가 0건이기 때문이다.

선정 질의는 다음과 같다. 결과에 사업자번호 원문이 나오므로 보고서에는 가린 값만 적는다.

```sh
uv run python scripts/db_readonly_query.py --sql "SELECT JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.bidwinnrBizno')) AS bizno, COUNT(*) AS n, SUM(COALESCE(sucsf_bid_amt,0)) AS amt, COUNT(DISTINCT category) AS cats FROM bid_results WHERE rl_openg_dt >= '2025-01-01' AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.bidwinnrBizno')) REGEXP '^[0-9]{10}\$' GROUP BY bizno ORDER BY n DESC" --format json
```

### 2.2 표본 목록

| 표본 | 구간 | 가린 사업자번호 | 2025-01-01 이후 건수 | 업무구분 |
| --- | --- | --- | ---: | --- |
| W01 | 많음 | 119-***-**** | 288 | Servc |
| W02 | 많음 | 138-***-**** | 284 | Servc |
| W03 | 많음 | 220-***-**** | 263 | Servc |
| W04 | 중간 | 302-***-**** | 60 | Cnstwk, Servc |
| W05 | 중간 | 313-***-**** | 60 | Cnstwk, Servc |
| W06 | 중간 | 621-***-**** | 60 | Cnstwk, Servc |
| W07 | 중간 | 108-***-**** | 59 | Servc, Thng |
| W08 | 소량 | 101-***-**** | 2 | Servc, Thng |
| W09 | 소량 | 102-***-**** | 1 | Thng |
| W10 | 소량 | 101-***-**** | 2 | Cnstwk, Thng |

W08 과 W10 은 앞 3자리가 같아 가린 번호가 동일하다. 표본 식별자로 구분한다.

### 2.3 업무구분별 대조표

| 표본 | 업무구분 | 함수 규칙 건수 | 함수 규칙 금액(원) | 독립 집계 건수 | 독립 집계 금액(원) | 일치 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| W01 | Servc | 288 | 61,593,071,159 | 288 | 61,593,071,159 | 예 |
| W02 | Servc | 284 | 443,814,169,500 | 284 | 443,814,169,500 | 예 |
| W03 | Servc | 263 | 437,717,347,300 | 263 | 437,717,347,300 | 예 |
| W04 | Cnstwk | 5 | 750,426,070 | 5 | 750,426,070 | 예 |
| W04 | Servc | 55 | 3,157,330,030 | 55 | 3,157,330,030 | 예 |
| W05 | Cnstwk | 2 | 323,623,290 | 2 | 323,623,290 | 예 |
| W05 | Servc | 58 | 10,495,685,283 | 58 | 10,495,685,283 | 예 |
| W06 | Cnstwk | 1 | 122,416,000 | 1 | 122,416,000 | 예 |
| W06 | Servc | 59 | 6,387,636,000 | 59 | 6,387,636,000 | 예 |
| W07 | Servc | 58 | 6,583,712,514 | 58 | 6,583,712,514 | 예 |
| W07 | Thng | 1 | 120,000,000 | 1 | 120,000,000 | 예 |
| W08 | Servc | 1 | 14,200,000 | 1 | 14,200,000 | 예 |
| W08 | Thng | 1 | 14,400,000 | 1 | 14,400,000 | 예 |
| W09 | Thng | 1 | 0 | 1 | 4,098 | 아니오 |
| W10 | Cnstwk | 1 | 103,581,000 | 1 | 103,581,000 | 예 |
| W10 | Thng | 1 | 124,224,000 | 1 | 124,224,000 | 예 |
| 합계 | | 1,079 | 971,321,822,146 | 1,079 | 971,321,826,244 | 금액 1건 차이 |

건수는 16개 (표본, 업무구분) 조합 전부 일치했고, 금액은 15개 조합이 일치했다. 유일한
차이는 W09 의 4,098원이다. `bid_results.sucsf_bid_amt` 가 NULL 이라 함수가 0으로 더하는데
`raw_data.sucsfbidAmt` 에는 `4098` 이 들어 있다. 3.2 에서 전체 규모를 다룬다.

### 2.4 업체 합계와 기간 확장

| 표본 | 함수 규칙 건수 | 함수 규칙 금액(원) | 최근 3년 건수 | 최근 3년 금액(원) |
| --- | ---: | ---: | ---: | ---: |
| W01 | 288 | 61,593,071,159 | 288 | 61,593,071,159 |
| W02 | 284 | 443,814,169,500 | 286 | 445,456,169,500 |
| W03 | 263 | 437,717,347,300 | 265 | 438,127,688,300 |
| W04 | 60 | 3,907,756,100 | 60 | 3,907,756,100 |
| W05 | 60 | 10,819,308,573 | 60 | 10,819,308,573 |
| W06 | 60 | 6,510,052,000 | 60 | 6,510,052,000 |
| W07 | 59 | 6,703,712,514 | 59 | 6,703,712,514 |
| W08 | 2 | 28,600,000 | 2 | 28,600,000 |
| W09 | 1 | 0 | 1 | 4,098 |
| W10 | 2 | 227,805,000 | 2 | 227,805,000 |

최근 3년은 2023-12-04 이후를 뜻한다. W02 는 2건 1,642,000,000원, W03 은 2건 410,341,000원이
2025-01-01 이전(2024년)에 있다. 함수는 이 4건을 넣지 않는다. 코드 주석
(`win_records.py:30-32`)이 밝힌 대로 2024년 이전 `raw_data` 가 비어 있어 자동 산출 범위를
2025-01-01 이후로 좁힌 결과다. 설계서 8.3 의 "최근 3년"과 다른 지점이므로, 화면 문구와
자기 신고 대조에서 이 차이를 명시해야 한다.

### 2.5 형식 변형과 외국법인 번호

전체 기간 `bidwinnrBizno` 표기는 평문 10자리 506,472건, 빈 값 2,973,072건, `F` 시작 147건,
그 밖의 형식 0건이다. 하이픈·공백·전각 표기가 섞인 값은 한 건도 없다. 따라서 표본에
형식 변형 사례를 넣을 수 없었고, `normalize_bizno` 의 변형 처리는 운영 데이터로는
검증되지 않았다. 등록 측 정규화는 `docs/analysis/win_records_proxy_check_20261203.md` 4.2-4.3
에서 가상 회원 3명(하이픈·공백·앞뒤 공백)으로 확인된 바 있다.

`F` 시작 외국법인 번호는 `normalize_bizno` 가 `None` 을 돌려주므로 집계에서 빠진다. 2025-01-01
이후 18건, 전체 147건이다.

---

## 3. 규칙 차이와 경계 사례

### 3.1 기간 상한 없음

`refresh_win_records` 는 `period_end` 를 저장 값으로만 쓰고 스캔 조건에 넣지 않는다.
오늘(2026-12-04) 기준 `bid_results` 최대 `rl_openg_dt` 는 2026-11-17 이므로 현재는 미래
행이 없어 영향이 없다. 그러나 개찰일이 미래인 행이 적재되면 다음 갱신에서 실적으로
잡힌다. 상한 조건을 넣을지는 코드 변경 판단 사항이며, 이번 Task 는 코드를 바꾸지 않았다.

### 3.2 금액 NULL

2025-01-01 이후 `sucsf_bid_amt` 가 NULL 인 행은 5,831건이다. 이 가운데 1,336건은
`raw_data.sucsfbidAmt` 에 양수 금액이 있다. 함수는 컬럼만 읽으므로 이 금액을 0으로 더한다.
합계로 178,505,970원이 빠진다.

| 업무구분 | NULL 행 | 원문 금액 양수 | 원문 최대 금액(원) |
| --- | ---: | ---: | ---: |
| Thng | 5,579 | 1,091 | 27,275,437 |
| Servc | 185 | 184 | 57,415,742 |
| Frgcpt | 59 | 59 | 25,790,164 |
| Cnstwk | 8 | 2 | 604 |
| 합계 | 5,831 | 1,336 | |

W09 가 이 경우다. 함수 결과는 1건 0원, 원문 기준은 1건 4,098원이다. 원문 금액이
4,098원처럼 계약 금액으로 보기 어려운 값도 있어, 컬럼 NULL 을 원문으로 대체할지 여부는
데이터 적재 품질과 함께 판단해야 한다.

### 3.3 중복 적재

2025-01-01 이후 같은 `(bid_ntce_no, bid_ntce_ord)` 가 2행인 조합은 2건이다. 두 건 모두
같은 사업자번호·같은 금액·같은 개찰일인데 업무구분만 Servc 와 Frgcpt 로 다르다. 함수는
행을 그대로 세므로 같은 낙찰을 두 번 더하고 두 업무구분에 각각 기록한다.

| 공고번호 | 차수 | 사업자번호 | 행 수 | 고유 공고 수 | 업무구분 | 1행 금액(원) |
| --- | --- | --- | ---: | ---: | --- | ---: |
| R25BK00568706 | 000 | 266-***-**** | 2 | 1 | Servc, Frgcpt | 4,530,000 |
| R25BK00777983 | 002 | 109-***-**** | 2 | 1 | Servc, Frgcpt | 71,500 |

이 두 사업자번호의 2025-01-01 이후 행은 각각 5건인데 고유 공고는 4건이다. 함수 규칙
합계는 5건 848,669,800원(266-)과 5건 68,035,000원(109-)이고, 공고 단위로 중복을 제거하면
4건 844,139,800원과 4건 67,963,500원이다. 표본 10개에는 이 사업자번호가 없어 2.3 대조표에는
영향이 없다. 적재 단계의 업무구분 중복이 원인이므로 `refresh_win_records` 만 고쳐서는
해결되지 않는다.

### 3.4 업종 축의 한계

독립 집계는 `raw_data` 원문 필드만으로 사업자번호·기간·금액을 다시 계산할 수 있지만,
업종은 `raw_data` 에 없어 `bid_results.category` 컬럼을 축으로 써야 한다. 따라서 2.3 의
"업무구분별" 대조는 업종 분류 자체의 정확성을 검증하지 않고, 같은 행 집합을 같은 업종
축으로 나눴을 때 건수·금액이 맞는지만 검증한다.

---

## 4. 업종별 사업자번호 적재율

설계서 8.3 은 착수 전 `raw_data` 내 사업자번호 적재율을 측정하라고 요구한다. 적재율은
`bidwinnrBizno` 가 10자리 숫자로 유효한 행의 비율로 계산했다.

### 4.1 최근 3년 (2023-12-04 이후, 설계서 기준)

| 업무구분 | 전체 행 | 유효 10자리 | 적재율 | 빈 값 | F 번호 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cnstwk | 379,096 | 228,066 | 60.16% | 151,030 | 0 |
| Servc | 343,101 | 213,578 | 62.25% | 129,520 | 3 |
| Thng | 213,139 | 50,821 | 23.84% | 162,317 | 1 |
| Frgcpt | 1,877 | 1,848 | 98.45% | 0 | 29 |
| 합계 | 937,213 | 494,313 | 52.74% | 442,867 | 33 |

### 4.2 자동 산출 범위 (2025-01-01 이후)

| 업무구분 | 전체 행 | 유효 10자리 | 적재율 | 빈 값 | F 번호 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cnstwk | 227,888 | 227,638 | 99.89% | 250 | 0 |
| Servc | 213,614 | 212,964 | 99.70% | 647 | 3 |
| Thng | 133,862 | 50,819 | 37.96% | 83,042 | 1 |
| Frgcpt | 1,002 | 988 | 98.60% | 0 | 14 |
| 합계 | 576,366 | 492,409 | 85.43% | 83,939 | 18 |

### 4.3 해석

- 3년 창과 2025년 창의 차이는 대부분 2024년 행의 `raw_data` 공백 때문이다. 3년 창의
  Cnstwk 적재율 60.16% 는 2025년 창 99.89% 와 대조적이며, 2024년 이전 원문이 비어 있다는
  코드 주석과 일치한다.
- 2025년 이후에도 Thng 는 37.96% 로 낮다. 물품 낙찰은 원문에 사업자번호가 없는 경우가
  많아, 물품 업종은 자동 산출만으로 실적을 채우기 어렵다. 설계서 8.3 의 "적재율이 낮으면
  자기 신고 유지" 조건에 해당한다.
- Servc·Cnstwk 는 99%대이고 Frgcpt 는 98.60% 다. 이 세 업종은 자동 산출을 주 경로로
  쓰고 자기 신고는 보완으로 두는 것이 타당하다.

---

## 5. 자기 신고 대조 절차

### 5.1 현재 상태와 가능 시점

| 확인 항목 | 값 | 의미 |
| --- | ---: | --- |
| 사업자번호 등록 회원 | 0명 | 자동 산출 대상 없음 |
| `account_win_records` 행 | 0행 | 일일 갱신 결과 없음 |
| 자기 신고 실적 | 0행 | 대조할 신고 값 없음 |
| 전체 회원 | 8명 | 아직 등록·신고 전 |

대조는 다음 세 조건이 모두 참이 된 뒤에 가능하다.

1. 회원이 사업자번호를 등록한다(`account_business_identities` 1행, `BIZNO_ENCRYPTION_KEY`
   설정 필요, `identity.is_registration_enabled`).
2. 같은 회원이 자기 신고 실적을 1건 이상 입력한다(`account_performance_records`,
   설계 6.3, 화면 경로 `src/app/api/ui.py:1008`).
3. 등록 후 일일 갱신이 1회 돈다. 갱신은 매일 03:50 KST(`scheduled_tasks.py:3686-3687`,
   Arq 크론 `worker.py:623-631`)에 실행되고, 키가 비어 있으면 `disabled` 로 끝난다.

따라서 표본 10명 기준으로는 "10명이 등록·신고를 마친 다음 날 03:50 KST 이후"가 가장
이른 시점이다. 등록만 하고 신고가 없으면 건수 대조는 되지만 금액 대조와 신고 누락
판정은 할 수 없다.

### 5.2 절차 1: 대상·커버리지 확인

읽기 전용 SQL 한 번으로 표본 규모를 확인한다.

```sql
SELECT COUNT(*) AS identity_users,
       SUM(EXISTS (SELECT 1 FROM account_win_records w WHERE w.user_id = i.user_id)) AS batch_users,
       SUM(EXISTS (SELECT 1 FROM account_performance_records p WHERE p.user_id = i.user_id)) AS self_report_users
FROM account_business_identities i;
```

### 5.3 절차 2: 사용자·업무구분 합계 대조

자동 산출과 자기 신고를 같은 기간(2025-01-01 이후)으로 맞춘다. 자기 신고는 민간 실적과
2024년 이전 실적이 섞일 수 있으므로 `is_public_sector = 1` 과 날짜 조건을 건다.

```sql
SELECT w.user_id,
       w.category,
       w.win_count AS auto_count,
       w.win_amount AS auto_amount,
       COALESCE(s.self_count, 0) AS self_count,
       COALESCE(s.self_amount, 0) AS self_amount
FROM account_win_records w
LEFT JOIN (
    SELECT user_id,
           category,
           COUNT(*) AS self_count,
           SUM(contract_amount) AS self_amount
    FROM account_performance_records
    WHERE is_public_sector = 1
      AND COALESCE(end_date, start_date) >= '2025-01-01'
    GROUP BY user_id, category
) s ON s.user_id = w.user_id AND s.category = w.category
WHERE w.period_start = '2025-01-01 00:00:00'
ORDER BY w.user_id, w.category;
```

### 5.4 절차 3: 건별 대응 확인

합계만 맞아도 서로 다른 낙찰이 상쇄될 수 있으므로 건별로 맞춘다. 사업자번호는
암호문만 저장되어 SQL 로는 `bid_results` 와 연결할 수 없다. 읽기 전용 파이썬 스크립트에서
`identity.get_user_bizno(session, user_id)` 로 복호화한 값(출력하지 않음)으로
`bid_results.raw_data` 를 조회하고, 자기 신고의 `title`·`client_name`·`contract_amount` 와
`bid_ntce_nm`·`dminstt_nm`·`sucsf_bid_amt` 를 비교한다.

```sql
SELECT bid_ntce_no, bid_ntce_ord, bid_ntce_nm, dminstt_nm,
       sucsf_bid_amt, rl_openg_dt, category
FROM bid_results
WHERE rl_openg_dt >= '2025-01-01'
  AND JSON_UNQUOTE(JSON_EXTRACT(raw_data, '$.bidwinnrBizno')) = '<복호화한 사업자번호>'
ORDER BY rl_openg_dt, bid_ntce_no, bid_ntce_ord;
```

건별 대응은 공고명과 금액이 완전히 같지 않을 수 있으므로, 발주처·업무구분·금액
(±10% 이내)·개찰일 전후 90일 범위에서 후보를 찾고 사람이 확인하는 반자동 절차로 둔다.

### 5.5 판정 기준

| 판정 | 조건 | 조치 |
| --- | --- | --- |
| 통과 | 표본 10명 중 8명 이상에서 건수 차이 0, 금액 차이 0 | 자동 산출을 신뢰하고 자기 신고는 보완 표시 |
| 조건부 통과 | 건수 차이는 0이고 금액 차이가 ±10% 이내(부가세·계약 변경) | 차이 사유를 화면에 표시 |
| 경고 | 자동 산출 건수가 자기 신고보다 많고, 많은 건이 공고명으로 확인됨 | 신고 누락으로 기록하고 사용자에게 보완 안내 |
| 실패 | 자동 산출에 없는 낙찰을 신고했거나, 금액 차이가 ±10%를 넘고 사유가 없음 | 원인 조사 전 자동 산출 값을 노출하지 않음 |

비교 시 주의할 점은 다음과 같다.

- 기간: 자동 산출은 2025-01-01 이후만 담는다. 자기 신고의 2024년 이전 실적은 비교에서
  빼야 한다. 3년 기준으로 비교하려면 자동 산출 쪽도 3년으로 확장해야 하는데, 2024년
  원문 공백 때문에 불가능하다.
- 금액 정의: 자동 산출은 `sucsf_bid_amt`(낙찰 금액), 자기 신고는 `contract_amount`(계약
  금액)다. 부가세·옵션·계약 변경으로 달라질 수 있어 금액은 허용 오차를 두고 본다.
- 업종: 두 경로 모두 `CATEGORY_LABELS` 코드(Cnstwk, Servc, Thng, Frgcpt)를 쓴다. 같은
  코드 체계인지 등록 화면과 `self_report.performance_category_choices` 로 확인한다.
- 민간·중복: 자기 신고는 `is_public_sector` 로 거르고, 자동 산출은 3.3 의 업무구분 중복
  적재를 먼저 제거한 뒤 비교한다. 중복이 남아 있으면 자동 건수가 1~2건 부풀 수 있다.
- 사업자번호 변경: 등록 후 번호를 바꾸면 갱신 전까지 이전 번호 기준 값이 남는다. 대조
  시점의 `refreshed_at` 과 등록 `verified_at` 을 함께 확인한다.

---

## 6. 결론

| 항목 | 판정 | 근거 |
| --- | --- | --- |
| 자동 산출 계산 정확성 | 통과 | 표본 10개, 16개 (표본, 업무구분) 조합의 건수 전부 일치, 금액 15/16 일치 |
| 금액 컬럼 NULL 처리 | 조건부 | 2025년 이후 1,336건, 178,505,970원이 0으로 계산됨. W09 가 실제 사례 |
| 기간 규칙 | 조건부 | 설계 8.3 "최근 3년"과 코드 2025-01-01 이 다름. W02·W03 4건 제외 |
| 중복 적재 | 조건부 | 업무구분만 다른 동일 낙찰 2건이 2건으로 계산됨. 적재 단계 문제 |
| 기간 상한 | 주의 | 스캔에 상한이 없어 미래 개찰일 행이 들어오면 실적으로 잡힘. 현재 0건 |
| 사업자번호 적재율 | 조건부 | 2025년 이후 Servc 99.70%, Cnstwk 99.89%, Thng 37.96%, Frgcpt 98.60% |
| 자기 신고 대조 | 불가 | 등록 0명, 자동 산출 0행, 신고 0행. 절차와 판정 기준만 마련 |
| 설계서 8.7 완료 기준 | 미충족 | 계산 경로는 검증했으나 "사용자 표본 10명 자기 신고 대조"는 사용자 등록 후 가능 |

남은 일은 다음과 같다.

1. 사업자번호 등록 회원이 10명 이상 생기면 5.2-5.5 절차로 자기 신고 대조를 수행한다.
2. `sucsf_bid_amt` NULL 행의 `raw_data.sucsfbidAmt` 대체 여부와, 4,098원 같은 이상
   금액의 처리 기준을 정한다.
3. 업무구분만 다른 중복 적재를 적재 단계에서 제거할지 결정한다. 필요하면 수집기의
   업무구분 중복 저장을 먼저 고쳐야 한다.
4. 스캔 상한(`rl_openg_dt < period_end`)을 넣을지 결정한다. 코드 변경은 후속 Task 다.
5. 물품(Thng) 적재율 37.96% 를 올릴 원천 필드가 있는지 확인한다. 없으면 물품은 자기
   신고를 기본으로 안내한다.

---

## 7. 재현

```sh
uv run python scripts/db_readonly_query.py --sql "SELECT category, COUNT(*) FROM bid_results WHERE rl_openg_dt >= '2025-01-01' GROUP BY category" --format json
uv run pytest tests/test_validate_doc_links.py -q
python3 scripts/validate_agent_rules.py --quiet
```

사업자번호 원문은 문서와 저장소에 남기지 않았다. 표본 재현이 필요하면 2.1 선정 질의로
다시 뽑아 2.3 의 재현 SQL에 넣는다. 이번 검증은 읽기 전용 SELECT 만 사용했고
`refresh_win_records` 는 운영 DB 세션에서 실행하지 않았다.
