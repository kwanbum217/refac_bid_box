# 낙찰 실적 자동 산출 가상 회원 검증

> 작성일: 2026-12-03
> 대상: `src/app/services/business/win_records.py` `refresh_win_records`
> 설계: `docs/design/ai_bid_copilot_stages_design_20261130.md` 8.3, 8.7
> 데이터: 운영 MySQL 8 읽기 전용, `bid_results` 3,479,691행 중 2025-01-01 이후 576,366행
> 코드 변경: 없음

---

## 1. 목적과 방법

### 1.1 목적

코파일럿 4단계 낙찰 실적 자동 산출(설계서 8.3)이 업무구분별 건수·금액을 정확히 계산하는지,
2025-01-01 경계·외국법인 번호·사업자번호 표기 변형·공동수급에서 빠지거나 중복되는 낙찰이
있는지, 전체 1회 갱신에 얼마나 걸리는지를 읽기 전용으로 측정한다. 설계서 8.7 의
"사용자 표본 10명 자동 산출과 자기 신고 대조"는 아직 사업자번호를 등록한 실제 회원이
없으므로, 실제 낙찰 업체 10곳을 가상 회원으로 삼아 자동 산출과 독립 SQL 집계를 대조하는
대리 검증으로 수행한다.

### 1.2 가상 회원 주입

운영 `account_business_identities` 는 0행이고 `accounts_customuser` 는 8행이다. 따라서
`refresh_win_records` 가 실제로는 회원 0명을 돌려준다. 측정 스크립트는 다음 세 지점만
몽키패치해 가상 회원 10명을 주입했다.

| 지점 | 패치 내용 |
| --- | --- |
| 회원 목록 조회 | `session.execute` 가 `account_business_identities` 를 포함한 문장을 받으면 가상 `user_id` 10개를 돌려준다 |
| 사업자번호 조회 | `bizno_lookup(session, user_id)` 가 가상 회원별 실제 낙찰 업체 사업자번호를 돌려준다. 일부는 하이픈·공백 표기로 등록했다 |
| 결과 쓰기 | `_write_records` 를 쓰기 대신 집계 사전을 메모리에 모으고 `len(aggregates)` 를 돌려주는 함수로 바꾼다. `session.commit()` 은 호출되지 않는다 |

표본 사업자번호 원문과 몽키패치 스크립트는 커밋하지 않은 `.cache/r14/sample.json`,
`.cache/r14/measure_win_records.py` 에 있다. 보고서에는 가린 값만 적는다.

### 1.3 운영 DB 쓰기 차단 근거

측정 중 쓰기 SQL 이 한 번이라도 나가면 즉시 중단하도록 `before_cursor_execute` 이벤트에
감시를 걸었다. 측정 결과는 다음과 같다.

| 항목 | 값 |
| --- | --- |
| 실행된 SQL 문 | 33건, 모두 SELECT |
| 쓰기 SQL | 0건 |
| `account_win_records` 행 수 (측정 전 → 후) | 0 → 0 |
| 측정 종료 처리 | `session.rollback()` |

자동 산출 1회는 회원 목록 조회를 몽키패치로 가로채 DB 를 실행하지 않았고, 실제
실행된 SELECT 는 `bid_results` 청크 조회 29건과 측정 전후 행 수 확인 4건으로 총
33건이다. `_write_records` 가 패치되어 `INSERT`/`UPDATE`/`DELETE` 는 발생하지 않았고,
감시 목록에도 기록되지 않았다.

재현:

```sh
uv run python .cache/r14/measure_win_records.py
```

---

## 2. 표본

### 2.1 선정 규칙

2025-01-01 이후 `bid_results` 낙찰 건수를 기준으로 상위 4곳, 20~80건 구간 4곳, 1~2건 구간
2곳을 골랐다. 업무구분이 2개 이상인 업체를 우선했고, 2025-01-01 이전 낙찰이 있는 업체
1곳(S4)과 사업자번호를 하이픈·공백으로 등록한 가상 회원 3명(S1~S3)을 포함했다.

선정 질의(원문 업체명·사업자번호가 출력되므로 보고서에는 결과를 가린 값으로만 적는다):

```sh
uv run python scripts/db_readonly_query.py --sql "SELECT JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.bidwinnrBizno')) AS bizno, MAX(bidwinnr_nm) AS nm, COUNT(*) AS n, SUM(COALESCE(sucsf_bid_amt,0)) AS amt, COUNT(DISTINCT category) AS cats FROM bid_results WHERE rl_openg_dt >= '2025-01-01' AND rl_openg_dt IS NOT NULL AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.bidwinnrBizno')) REGEXP '^[0-9]{10}\$' GROUP BY bizno ORDER BY n DESC" --format json
```

### 2.2 표본 10곳

| 표본 | 구간 | 가린 업체명 | 가린 사업자번호 | 등록 표기 | 2025-01-01 이후 낙찰 | 업무구분 수 |
| --- | --- | --- | --- | --- | ---: | ---: |
| S1 | 상위 | 주식회*** | 211-***-**** | 하이픈 | 483 | 2 |
| S2 | 상위 | 디비손*** | 201-***-**** | 공백 | 457 | 2 |
| S3 | 상위 | 메리츠*** | 116-***-**** | 앞뒤 공백 | 412 | 1 |
| S4 | 상위 | 주식회*** | 129-***-**** | 평문 | 343 | 2 |
| S5 | 중간 | 주식회*** | 311-***-**** | 평문 | 80 | 3 |
| S6 | 중간 | 천지환*** | 412-***-**** | 평문 | 80 | 2 |
| S7 | 중간 | (주)진*** | 124-***-**** | 평문 | 79 | 2 |
| S8 | 중간 | 주식회*** | 220-***-**** | 평문 | 76 | 2 |
| S9 | 소량 | 비씨테*** | 101-***-**** | 평문 | 2 | 2 |
| S10 | 소량 | 진호실*** | 101-***-**** | 평문 | 2 | 2 |

S9 와 S10 은 사업자번호 앞 3자리가 같아 가린 번호가 동일하다. 표본 식별자는 S9, S10 이다.

---

## 3. 자동 산출 대 SQL 대조

### 3.1 업체 합계

| 표본 | 자동 건수 | 자동 금액(원) | SQL 건수 | SQL 금액(원) | 일치 |
| --- | ---: | ---: | ---: | ---: | --- |
| S1 | 483 | 794,570,280,700 | 483 | 794,570,280,700 | 예 |
| S2 | 457 | 193,963,256,230 | 457 | 193,963,256,230 | 예 |
| S3 | 412 | 59,148,619,401 | 412 | 59,148,619,401 | 예 |
| S4 | 343 | 547,084,584,929 | 343 | 547,084,584,929 | 예 |
| S5 | 80 | 18,985,349,442 | 80 | 18,985,349,442 | 예 |
| S6 | 80 | 8,835,370,290 | 80 | 8,835,370,290 | 예 |
| S7 | 79 | 11,058,692,000 | 79 | 11,058,692,000 | 예 |
| S8 | 76 | 312,885,388,320 | 76 | 312,885,388,320 | 예 |
| S9 | 2 | 28,600,000 | 2 | 28,600,000 | 예 |
| S10 | 2 | 227,805,000 | 2 | 227,805,000 | 예 |
| 합계 | 2,014 | 1,946,787,946,312 | 2,014 | 1,946,787,946,312 | 예 |

### 3.2 업무구분별 상세

| 표본 | 업무구분 | 자동 건수 | 자동 금액(원) | SQL 건수 | SQL 금액(원) | 일치 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| S1 | Cnstwk | 3 | 5,329,524,700 | 3 | 5,329,524,700 | 예 |
| S1 | Servc | 480 | 789,240,756,000 | 480 | 789,240,756,000 | 예 |
| S2 | Servc | 456 | 193,937,556,230 | 456 | 193,937,556,230 | 예 |
| S2 | Thng | 1 | 25,700,000 | 1 | 25,700,000 | 예 |
| S3 | Servc | 412 | 59,148,619,401 | 412 | 59,148,619,401 | 예 |
| S4 | Cnstwk | 3 | 50,542,688,148 | 3 | 50,542,688,148 | 예 |
| S4 | Servc | 340 | 496,541,896,781 | 340 | 496,541,896,781 | 예 |
| S5 | Cnstwk | 5 | 1,331,542,305 | 5 | 1,331,542,305 | 예 |
| S5 | Servc | 69 | 16,139,864,850 | 69 | 16,139,864,850 | 예 |
| S5 | Thng | 6 | 1,513,942,287 | 6 | 1,513,942,287 | 예 |
| S6 | Cnstwk | 6 | 847,419,200 | 6 | 847,419,200 | 예 |
| S6 | Servc | 74 | 7,987,951,090 | 74 | 7,987,951,090 | 예 |
| S7 | Cnstwk | 1 | 356,368,000 | 1 | 356,368,000 | 예 |
| S7 | Servc | 78 | 10,702,324,000 | 78 | 10,702,324,000 | 예 |
| S8 | Servc | 72 | 291,720,924,050 | 72 | 291,720,924,050 | 예 |
| S8 | Thng | 4 | 21,164,464,270 | 4 | 21,164,464,270 | 예 |
| S9 | Servc | 1 | 14,200,000 | 1 | 14,200,000 | 예 |
| S9 | Thng | 1 | 14,400,000 | 1 | 14,400,000 | 예 |
| S10 | Cnstwk | 1 | 103,581,000 | 1 | 103,581,000 | 예 |
| S10 | Thng | 1 | 124,224,000 | 1 | 124,224,000 | 예 |

20개 (업체, 업무구분) 조합 전부 일치했고 불일치는 0건이다. 자동 산출의 업체 합계와
SQL 합계도 각각 2,014건, 1,946,787,946,312원으로 같다.

재현:

```sh
uv run python .cache/r14/measure_win_records.py
uv run python .cache/r14/compare.py
```

독립 SQL 집계는 표본 사업자번호 10개를 `IN` 목록으로 넣고, 자동 산출과 같은 기간 조건
(`rl_openg_dt >= '2025-01-01'`, `rl_openg_dt IS NOT NULL`)과 같은 금액 처리
(`SUM(COALESCE(sucsf_bid_amt,0))`)로 수행했다.

```sh
uv run python - <<'PY'
import json
import subprocess

members = json.load(open('.cache/r14/sample.json'))['members']
biznos = ",".join(
    "'%s'" % m['bizno'].replace('-', '').replace(' ', '')
    for m in members
)
sql = f"""
SELECT JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.bidwinnrBizno')) AS bizno,
       category,
       COUNT(*) AS n,
       SUM(COALESCE(sucsf_bid_amt,0)) AS amt
FROM bid_results
WHERE rl_openg_dt >= '2025-01-01'
  AND rl_openg_dt IS NOT NULL
  AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.bidwinnrBizno')) IN ({biznos})
GROUP BY bizno, category
ORDER BY bizno, category
"""
subprocess.run(
    ['uv', 'run', 'python', 'scripts/db_readonly_query.py', '--sql', sql, '--format', 'json'],
    check=True,
)
PY
```

---

## 4. 경계 사례

### 4.1 2025-01-01 경계

S4 는 2025-01-01 이전 낙찰 5건(8,078,168,000원)과 이후 낙찰 343건(547,084,584,929원)을
가진다. 자동 산출 결과는 343건, 547,084,584,929원으로 이후분과 정확히 같고 이전 5건은
포함하지 않았다. 2025-01-01 이후 첫 낙찰은 2025-01-10 18:00:00 이다.

| 구간 | 건수 | 금액(원) | 자동 산출 포함 |
| --- | ---: | ---: | --- |
| 2024-01-01 ~ 2024-12-31 | 5 | 8,078,168,000 | 아니오 |
| 2025-01-01 이후 | 343 | 547,084,584,929 | 예 |

`rl_openg_dt` 가 정확히 `2025-01-01 00:00:00` 인 행은 전체 0건이므로 포함 경계 자체는
데이터로 검증되지 않았다. 자동 산출과 SQL 이 같은 `>=` 조건을 쓰므로 경계 판정은 두 경로가
동일하다.

재현(S4 사업자번호는 `.cache/r14/sample.json` 에서 읽는다):

```sh
uv run python - <<'PY'
import json
import subprocess

m = json.load(open('.cache/r14/sample.json'))['members'][3]
bizno = m['bizno'].replace('-', '').replace(' ', '')
sql = f"""
SELECT SUM(rl_openg_dt < '2025-01-01') AS pre_n,
       SUM(CASE WHEN rl_openg_dt < '2025-01-01' THEN COALESCE(sucsf_bid_amt,0) ELSE 0 END) AS pre_amt,
       SUM(rl_openg_dt >= '2025-01-01') AS post_n,
       SUM(CASE WHEN rl_openg_dt >= '2025-01-01' THEN COALESCE(sucsf_bid_amt,0) ELSE 0 END) AS post_amt,
       MIN(CASE WHEN rl_openg_dt >= '2025-01-01' THEN rl_openg_dt END) AS first_post
FROM bid_results
WHERE rl_openg_dt >= '2024-01-01'
  AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.bidwinnrBizno')) = '{bizno}'
"""
subprocess.run(
    ['uv', 'run', 'python', 'scripts/db_readonly_query.py', '--sql', sql, '--format', 'json'],
    check=True,
)
PY
```

### 4.2 외국법인 F 번호

2025-01-01 이후 외국법인 번호(`F` 로 시작) 낙찰은 18건, 전체 기간은 147건이다. 모두
`normalize_bizno` 가 `None` 을 돌려주므로 자동 산출 집계에 들어가지 않는다. 표본 10곳에는
F 번호 업체가 없어 대조 표에는 영향이 없다.

| 구간 | F 번호 낙찰 행 | 자동 산출 포함 |
| --- | ---: | --- |
| 2025-01-01 이후 | 18 | 아니오 |
| 전체 기간 | 147 | 아니오 |

정규화 확인:

| 입력 형태 | `normalize_bizno` 결과 |
| --- | --- |
| `F` 로 시작 | `None` |
| 하이픈 포함 | 하이픈을 제거한 10자리 숫자 |
| 공백 포함(앞뒤 포함) | 공백을 제거한 10자리 숫자 |
| 9자리 또는 11자리 | `None` |
| 빈 값·`None` | `None` |

S1~S3 의 실제 등록값으로 확인했으며, 원문은 `.cache/r14/sample.json` 에만 있다.

재현:

```sh
uv run python scripts/db_readonly_query.py --sql "SELECT CASE WHEN j LIKE 'F%' OR j LIKE 'f%' THEN 'foreign_F' WHEN j REGEXP '^[0-9]{10}\$' THEN 'plain10' ELSE 'other' END AS fmt, COUNT(*) AS n FROM (SELECT JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.bidwinnrBizno')) AS j FROM bid_results WHERE rl_openg_dt >= '2025-01-01' AND rl_openg_dt IS NOT NULL) t GROUP BY fmt" --format json
```

### 4.3 사업자번호 표기 변형

`bid_results` 의 `bidwinnrBizno` 표기 분포는 전체 기간 기준으로 평문 10자리 506,472건,
키 없음·빈 값 2,973,072건, F 번호 147건이고, 하이픈·공백이 섞인 값은 0건이다. 즉 적재
단계에서 이미 평문 10자리로 정규화되어 있다.

| 표기 | 전체 기간 행 수 | 비고 |
| --- | ---: | --- |
| 평문 10자리 | 506,472 | 자동 산출 대상 |
| 키 없음·빈 값 | 2,973,072 | 집계 제외 |
| F 번호 | 147 | 집계 제외 |
| 하이픈·공백 포함 | 0 | 데이터 없음 |

DB 표기는 평문뿐이지만, 가상 회원 등록값을 하이픈(S1), 공백(S2), 앞뒤 공백(S3)으로 넣어
조회 측 정규화를 시험했다. 세 표본 모두 평문 적재값과 같은 사업자번호로 매칭되어 대조
표의 건수·금액이 일치했다. 따라서 등록 표기 변형은 자동 산출에서 빠지지 않는다.

재현:

```sh
uv run python scripts/db_readonly_query.py --sql "SELECT CASE WHEN j IS NULL OR j='' THEN 'null_or_empty' WHEN j LIKE 'F%' OR j LIKE 'f%' THEN 'foreign_F' WHEN j REGEXP '^[0-9]{10}\$' THEN 'plain10' WHEN j REGEXP '^[0-9]{3}-[0-9]{2}-[0-9]{5}\$' THEN 'hyphen_std' WHEN j REGEXP '^[0-9]{3}[- ][0-9]{2}[- ][0-9]{5}\$' THEN 'hyphen_space_std' WHEN j REGEXP '^[0-9 -]+\$' THEN 'digits_with_sep' ELSE 'other' END AS fmt, COUNT(*) AS n FROM (SELECT JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.bidwinnrBizno')) AS j FROM bid_results) t GROUP BY fmt ORDER BY n DESC" --format json
```

### 4.4 공동수급

`bid_results.raw_data` 의 키 20개에는 공동수급 구분·지분 필드가 없다. 같은 공고·업무구분에
서로 다른 낙찰 사업자번호가 2개 이상인 경우도 0건이다. 공고명에 "공동"이 들어간 2025년
이후 공고는 5,652건이지만, 표본으로 확인한 사례는 "공동주택 위수탁관리용역"처럼 공동수급과
무관한 명칭이었다.

| 확인 항목 | 값 |
| --- | ---: |
| `raw_data` 키 수 | 20 |
| 공동수급 구분·지분 필드 | 없음 |
| 같은 공고·업무구분의 복수 낙찰 사업자번호 | 0건 |
| 공고명에 "공동" 포함(2025-01-01 이후) | 5,652건 |

따라서 공동수급 낙찰이 `bid_results` 에 대표 업체 1곳의 행으로만 적재된다면, 나머지
구성원의 실적은 자동 산출에서 빠진다. 이는 자동 산출과 SQL 의 불일치가 아니라 데이터
적재 범위의 한계다. 공동수급 구성원별 실적이 필요하면 원천 API 의 공동수급 필드 적재가
선행되어야 한다.

재현:

```sh
uv run python scripts/db_readonly_query.py --sql "SELECT COUNT(*) AS multi_winner_groups FROM (SELECT bid_ntce_no, bid_ntce_ord, category, COUNT(DISTINCT JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.bidwinnrBizno'))) AS c FROM bid_results WHERE rl_openg_dt >= '2025-01-01' AND rl_openg_dt IS NOT NULL AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.bidwinnrBizno')) REGEXP '^[0-9]{10}\$' GROUP BY 1,2,3 HAVING c > 1) t" --format json
uv run python scripts/db_readonly_query.py --sql "SELECT COUNT(*) AS joint_name_rows FROM bid_results WHERE rl_openg_dt >= '2025-01-01' AND bid_ntce_nm LIKE '%공동%'" --format json
```

### 4.5 중복 낙찰

같은 공고·업무구분·사업자번호 조합이 2행 이상인 그룹은 1건이었다. 공고번호
`R25BK00705959`, 업무구분 Servc, 사업자번호 307-***-****(코웨***)이며, 차수 `001` 과 `000`
두 행의 금액이 8,028,540원과 7,298,673원, 개찰일이 2025-03-17과 2025-03-14로 서로 다르다.
자동 산출과 SQL 은 두 행을 모두 세므로 결과는 같지만, 같은 공고번호의 재공고·재입찰을
별개 낙찰로 볼지 여부는 업무 확인이 필요하다.

| 확인 항목 | 값 |
| --- | ---: |
| 같은 공고·차수·업무구분·사업자번호 중복 그룹 | 0건 |
| 같은 공고·업무구분·사업자번호 중복 그룹 | 1건(2행) |
| 같은 공고·업무구분·사업자번호·개찰일·금액 중복 그룹 | 0건 |

재현:

```sh
uv run python scripts/db_readonly_query.py --sql "SELECT COUNT(*) AS dup_groups, COALESCE(SUM(c-1),0) AS extra_rows FROM (SELECT bid_ntce_no, category, JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.bidwinnrBizno')) AS bizno, COUNT(*) AS c FROM bid_results WHERE rl_openg_dt >= '2025-01-01' AND rl_openg_dt IS NOT NULL AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.bidwinnrBizno')) REGEXP '^[0-9]{10}\$' GROUP BY 1,2,3 HAVING c > 1) t" --format json
```

### 4.6 NULL 금액·NULL 개찰일

사업자번호가 유효한 행 중 `sucsf_bid_amt` 가 NULL 인 행은 전체 기간 14,343건, `rl_openg_dt`
가 NULL 인 행은 1건이다. 자동 산출은 금액 NULL 을 0으로 더하고 건수에는 포함하며, 개찰일
NULL 은 기간 조건에서 제외한다. SQL 대조도 `COALESCE(sucsf_bid_amt,0)` 과
`rl_openg_dt IS NOT NULL` 로 같은 처리다. 표본 10곳의 20개 조합에서는 금액이 모두
일치했으므로 표본 구간의 NULL 처리 차이는 없었다.

| 항목 | 전체 기간 | 자동 산출 처리 | SQL 처리 |
| --- | ---: | --- | --- |
| 금액 NULL | 14,343건 | 0으로 합산, 건수 포함 | `COALESCE(...,0)` |
| 개찰일 NULL | 1건 | 기간 조건에서 제외 | `IS NOT NULL` |

재현:

```sh
uv run python scripts/db_readonly_query.py --sql "SELECT SUM(sucsf_bid_amt IS NULL) AS null_amt, SUM(rl_openg_dt IS NULL) AS null_dt, SUM(rl_openg_dt = '2025-01-01 00:00:00') AS exact_start FROM bid_results WHERE JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.bidwinnrBizno')) REGEXP '^[0-9]{10}\$'" --format json
```

---

## 5. 성능

### 5.1 전체 1회 갱신

| 항목 | 값 |
| --- | ---: |
| 표본 회원 수 | 10명 |
| 훑은 `bid_results` 행 | 576,366행 |
| 청크 크기 | 20,000행 |
| 청크 조회 횟수 | 29회 |
| 집계 결과 행 | 20개(업체·업무구분) |
| 1회 갱신 소요 시간 | 콜드 캐시 433.998초(7분 14초), 워밍 재실행 95.606초(1분 36초) |
| 처리량 | 콜드 초당 1,328행, 워밍 초당 6,028행 |
| 실행 SQL | 33건, 모두 SELECT |
| 쓰기 SQL | 0건 |

433.998초는 측정 환경의 버퍼 풀이 비어 있는 콜드 캐시 실행값이다. 같은 환경에서 첫 실행으로
버퍼 풀이 데워진 뒤 다시 실행한 워밍 재실행은 95.606초였다. 콜드 실행의 표본 회원 수는
10명, 워밍 재실행은 1개 업체(users=1)였다. 갱신은 회원 수와 관계없이 같은 범위를 훑으므로
두 실행의 훑은 행 수는 576,366행으로 같다. 아래 실행 계획과 운영 영향은 콜드 값을 기준으로 적었다.

### 5.2 실행 계획

청크 조회의 실행 계획은 `PRIMARY` 범위 스캔이었다. `rl_openg_dt` 인덱스가 있어도
`ORDER BY id LIMIT 20000` 키셋 페이지네이션이 기본 키를 선택했다.

| 항목 | 값 |
| --- | --- |
| type | range |
| key | PRIMARY |
| 예상 rows | 1,514,021 |
| filtered | 37.21% |
| Extra | Using where |

첫 청크에서 약 151만 행을 훑고 그중 37%가 기간 조건을 통과하는 비용이 크다. 29개 청크를
합치면 사실상 `bid_results` 전체를 한 번 훑는다. 그래도 회원 수와 무관하게 1회만 훑는
구조이므로, 회원별로 따로 집계하는 방식보다 유리하다. 참고로 표본 10곳만 대상으로 한
독립 SQL 집계도 JSON 추출 때문에 326초(5분 26초)가 걸렸다.

재현:

```sh
uv run python scripts/db_readonly_query.py --sql "EXPLAIN SELECT id, category, sucsf_bid_amt, JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.bidwinnrBizno')) FROM bid_results WHERE id > 0 AND rl_openg_dt IS NOT NULL AND rl_openg_dt >= '2025-01-01' ORDER BY id LIMIT 20000" --format json
```

### 5.3 운영 영향

일 1회 배치로 도는 설계(8.3)에는 콜드 7분 14초, 워밍 1분 36초가 허용 범위다. 다만 갱신 트랜잭션이 스캔
동안 열려 있고 마지막에 `_write_records` 가 한 번 커밋하므로, 스캔 중에는 MySQL 의
REPEATABLE READ 스냅샷이 유지된다. 스캔 중 새로 적재된 낙찰은 다음 갱신에서 반영된다.
요청 경로에서 직접 호출하지 말고 배치로만 실행해야 한다.

---

## 6. 결론과 설계서 8.7 판정

### 6.1 판정

| 항목 | 판정 | 근거 |
| --- | --- | --- |
| 업무구분별 건수·금액 정확성 | 통과 | 표본 10곳, 20개 조합 전부 독립 SQL 과 일치. 합계 2,014건, 1,946,787,946,312원 |
| 2025-01-01 경계 | 통과 | S4 의 이전 5건 제외, 이후 343건만 포함 |
| 외국법인 F 번호 | 통과 | 2025년 이후 18건 모두 정규화 `None` 으로 제외 |
| 사업자번호 표기 변형 | 통과 | 하이픈·공백·앞뒤 공백 등록 3건 모두 평문 적재값과 매칭 |
| 공동수급 | 조건부 | `raw_data` 에 공동수급 필드가 없고 복수 낙찰 사업자번호 행도 0건. 구성원별 실적은 산출 불가 |
| 중복 낙찰 | 조건부 | 같은 공고·업무구분·사업자번호 2행 1건 발견. 자동 산출과 SQL 은 동일하게 2건으로 셈 |
| 1회 갱신 성능 | 통과(배치 기준) | 576,366행 콜드 433.998초·워밍 95.606초, 쓰기 0건 |
| 설계서 8.7 완료 기준 | 조건부 | 실제 회원의 자기 신고 대조는 회원 등록 후에만 가능. 이번 검증은 독립 SQL 대리 대조 |

설계서 8.7 의 "사용자 표본 10명 자동 산출과 자기 신고 대조"는 실제 사업자번호 등록
회원이 없어 자기 신고 값과 대조하지 못했다. 대신 실제 낙찰 업체 10곳을 가상 회원으로
두고 자동 산출과 독립 SQL 집계를 대조해 계산 경로의 정확성을 확인했다. 따라서 완료
기준은 **조건부**다.

### 6.2 남은 확인

1. 실제 회원 10명이 사업자번호를 등록하고 자기 신고 실적(설계 6.3)을 입력한 뒤 자동
   산출과 건수·금액을 대조해야 한다. 현재 `account_business_identities` 는 0행이므로
   운영 자동 산출 결과도 0행이다.
2. 공동수급 낙찰을 구성원별 실적으로 계산할지 결정해야 한다. 필요하면 원천 API 의
   공동수급 필드를 `raw_data` 에 적재하는 후속 작업이 선행되어야 한다.
3. `R25BK00705959` 처럼 같은 공고번호에 차수가 다른 2행이 있는 경우를 별개 낙찰로 볼지
   업무 규칙을 확정해야 한다. 자동 산출은 현재 행 단위로 센다.
4. 일일 배치 시간이 문제가 되면 `(rl_openg_dt, id)` 복합 인덱스나 기간 사전 필터로
   7분 14초를 줄일 수 있다. 이번 Task 는 코드를 바꾸지 않았다.

### 6.3 재현 순서

```sh
uv run python .cache/r14/measure_win_records.py
uv run python .cache/r14/compare.py
python3 scripts/validate_agent_rules.py --quiet
python3 scripts/validate_doc_links.py --quiet
```

측정 스크립트는 `.cache/r14/` 아래에 있고 커밋하지 않는다. 표본 사업자번호 원문도 같은
디렉터리의 `sample.json` 에만 있다.
