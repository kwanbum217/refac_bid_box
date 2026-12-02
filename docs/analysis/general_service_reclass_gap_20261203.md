# 첨부 재분류 일반용역 공고의 조달청 규칙 RULE_NOT_FOUND 원인과 세부유형·추정가격 띠 공급 방안 (2026-12-03)

> **작성일**: 2026-12-03
> **작업**: Orca Task `task_20543af12351` (builder, `run_edc8dc8dc18d`). 코드·규칙·DB 는 바꾸지 않고 조사 문서와 완료 보고만 쓴다.
> **정본 사양**: `.orca/capsules/task_20543af12351/capsule.yaml` (`ORCA_TASK_CAPSULE_V2`)
> **작업 브랜치**: `kwanbum217/cp-r9`
> **측정 창**: `bid_announcements` 공고일 2025-01-01 이후, `category='Servc'`
> **측정 수단**: `uv run python scripts/db_readonly_query.py --sql "<질의>" --format json`. `docker`·`mysql` 직접 호출은 쓰지 않았다.
> **선행 근거**: R-7 측정 문서 `reclass_rule_coverage_20261203.md` (이 워크트리 사본 `.cache/r9_ref/`)
> **범위**: 조사 문서 한 건과 완료 보고 JSON. 제품 코드·규칙·DB·`docs/context/CURRENT_STATE.md` 는 바꾸지 않았다.

---

## 1. 문제와 입력

### 1.1 질문

첨부 재분류로 `verdict='qualification'` 이 된 일반용역 공고는 낙찰방법명을 `적격심사제` 로 바꿔도 조달청 일반용역 규칙에서 전부 `RULE_NOT_FOUND` 가 된다. 이 문서는 세 가지를 공고 데이터로 확인한다.

1. 원래 낙030001 일반용역 공고의 낙찰방법명이 세부유형과 추정가격 띠를 어떤 형식으로 담는가.
2. 재분류 일반용역 공고에서 같은 정보를 얻을 수 있는 `raw_data` 필드는 무엇이고 얼마나 채워져 있는가.
3. 판별기가 이름 외 입력으로 같은 규칙을 고를 수 있는가, 그렇지 않다면 어떤 방안이 가능한가.

### 1.2 입력 집합

| 구분 | 정의 | 건수 |
| --- | --- | ---: |
| 재분류 양성(현행 원장) | `notice_method_reclassifications.verdict='qualification'` 이고 `bid_announcements.category='Servc'` 인 조인 | 662 |
| 그중 일반용역 | 위 집합에서 `raw_data.srvceDivNm='일반용역'` | 240 |
| 그중 기술용역 | 위 집합에서 `raw_data.srvceDivNm='기술용역'` | 422 |
| R-7 측정 표본 | R-7 배치 판정 306건 가운데 일반용역 | 70 |

현행 원장(`rule_version='r3-20261203'`, `source_method_code='낙030022'`)의 일반용역은 240건이다. R-7 문서의 70건은 306건 표본 기준이므로 두 수를 직접 비교하지 않는다. 두 집합 모두 일반용역 전건이 `RULE_NOT_FOUND` 였다는 구조는 같다.

재분류 240건의 원래 낙찰방법명은 전건이 `제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)` 이다. 따라서 재분류 연결은 코드만 바꾸는 것으로는 부족하고 이름도 함께 바꿔야 한다. 이 문서의 RULE_NOT_FOUND 재현은 R-7 과 같은 방식으로 코드를 `낙030001`, 이름을 `적격심사제` 로 바꾼 호출을 기준으로 한다.

재현: [Q3](#q3-재분류-양성-집합), [Q14](#q14-재분류-일반용역의-원래-낙찰방법명).

### 1.3 확인에 쓴 판별기 경로

`resolve_evaluation_rule_from_raw_data` (src/app/services/evaluation_rules.py:5352) 가 `raw_data` 에서 낙찰방법명·코드·세부유형·공고일을 꺼내 `resolve_evaluation_rule` (src/app/services/evaluation_rules.py:4373) 로 넘기고, 이 함수가 `resolve_method_name` (src/app/services/evaluation_rules.py:4139) 과 `_resolve_by_method_name` (src/app/services/evaluation_rules.py:5129) 을 거쳐 별표를 고른다.

---

## 2. 낙030001 일반용역 낙찰방법명 구조

### 2.1 명명 접두 규칙

공고일 2025-01-01 이후 낙030001 일반용역 37,253건은 전건이 `적격심사제-` 로 시작한다. 이름이 정확히 `적격심사제` 인 공고는 0건이다.

| 항목 | 건수 | 비율 |
| --- | ---: | ---: |
| 낙030001 일반용역 전체 | 37,253 | 100.0% |
| `적격심사제-` 접두 | 37,253 | 100.0% |
| 이름이 정확히 `적격심사제` | 0 | 0.0% |
| 이름에 `적격심사` 포함 | 37,253 | 100.0% |

즉 나라장터는 `적격심사제` 뒤에 `-` 를 붙이고, 그 뒤에 세부유형과 추정가격 띠를 실어 준다. 재분류가 이름을 총칭 `적격심사제` 로만 바꾸면 원래 이름에 있던 이 꼬리가 사라진다.

재현: [Q2](#q2-낙030001-일반용역-명명-접두).

### 2.2 이름 상위 20개

| 순위 | 낙찰방법명 | 건수 | 비율 |
| ---: | --- | ---: | ---: |
| 1 | 적격심사제-관리규정외 수기심사(총점입력) | 15,369 | 41.3% |
| 2 | 적격심사제-추정가격 2억원 미만인 용역 | 4,022 | 10.8% |
| 3 | 적격심사제-여객 육상운송용역 적격심사 추정가격 5억원미만 | 2,920 | 7.8% |
| 4 | 적격심사제-시설분야용역 적격심사 추정가격 5억원 미만 | 2,882 | 7.7% |
| 5 | 적격심사제-추정가격 5억원 미만 2억원 이상인 용역 | 2,065 | 5.5% |
| 6 | 적격심사제-보험용역 적격심사 추정가격 5억원미만 | 1,553 | 4.2% |
| 7 | 적격심사제-폐기물처리용역 적격심사 추정가격 고시금액미만 | 1,127 | 3.0% |
| 8 | 적격심사제-학술연구용역 적격심사 추정가격 고시금액 미만 | 989 | 2.7% |
| 9 | 적격심사제-추정가격 15억원 미만 5억원 이상인 용역 | 805 | 2.2% |
| 10 | 적격심사제-수리ㆍ점검용역 적격심사 고시금액 미만 | 651 | 1.7% |
| 11 | 적격심사제-임대차 적격심사 추정가격 고시금액 미만 | 581 | 1.6% |
| 12 | 적격심사제-시설분야용역 적격심사 추정가격 5억원 이상 | 554 | 1.5% |
| 13 | 적격심사제-소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원 미만 | 430 | 1.2% |
| 14 | 적격심사제-수요기관 지정형 적격심사 추정가격 고시금액 미만 | 412 | 1.1% |
| 15 | 적격심사제-보험용역 적격심사 추정가격 5억원이상 | 282 | 0.8% |
| 16 | 적격심사제-소프트웨어용역(중소기업자간 경쟁제품 비대상) 추정가격 고시금액미만 | 237 | 0.6% |
| 17 | 적격심사제-화물 육상운송용역 적격심사 추정가격 고시금액미만 | 219 | 0.6% |
| 18 | 적격심사제-임대차 적격심사 추정가격 고시금액 이상 | 218 | 0.6% |
| 19 | 적격심사제-추정가격 2억미만 1억이상 | 211 | 0.6% |
| 20 | 적격심사제-수리ㆍ점검용역 적격심사 5억원 미만 고시금액 이상 | 156 | 0.4% |

재현: [Q1](#q1-낙030001-일반용역-낙찰방법명-상위-20).

### 2.3 이름이 담는 두 정보

이름은 두 구간으로 나뉜다.

| 구간 | 예 | 판별기에서의 역할 |
| --- | --- | --- |
| 계열 접두 | `적격심사제` | `_resolve_by_method_name` 의 계열 게이트(src/app/services/evaluation_rules.py:5239-5246). 이 값이 `적격심사제` 가 아니면 `NOT_QUALIFICATION_METHOD` 로 차단된다. |
| 세부유형·띠 꼬리 | `-시설분야용역 적격심사 추정가격 5억원 미만`, `-추정가격 2억원 미만인 용역` | `match_rule_by_mthd_nm`(src/app/services/evaluation_rules.py:4089) 의 부분 문자열 매칭. 등록된 `patterns` 가 전부 세부유형과 띠를 함께 담는다. |

띠만 있는 이름도 있다. `추정가격 2억원 미만인 용역`, `추정가격 5억원 미만 2억원 이상인 용역`, `추정가격 15억원 미만 5억원 이상인 용역` 이 그것이고, 이 경우 띠 자체가 규칙 ID(`SERVC_QUAL_POST_20260526_ATTACH_12~14`, src/app/services/evaluation_rules.py:956-1003)를 가른다. 세부유형이 있는 이름은 별표 하나가 5억원 미만·이상 두 패턴을 함께 가지므로 띠는 점수 계산 단계에서 `estimated_price` 로 다시 고른다.

`관리규정외 수기심사` 15,369건(41.3%)은 별표 대상이 아니라 `MANUAL_EVALUATION` 으로 먼저 차단된다. 별표를 실제로 고르는 모집단은 나머지 21,884건(58.7%)이다.

### 2.4 왜 `적격심사제` 만으로는 안 걸리는가

등록 패턴은 모두 `시설분야용역 적격심사 추정가격 5억원 미만` 처럼 세부유형과 띠를 포함한다. `match_rule_by_mthd_nm` 은 정규화 문자열의 부분 문자열 포함 여부만 보므로(src/app/services/evaluation_rules.py:4112-4120), 총칭 `적격심사제` 는 어떤 패턴에도 포함되지 않는다. 계열 게이트는 통과하지만 별표 매칭이 `None` 을 돌려주고, 곧바로 `RULE_NOT_FOUND` 로 차단된다(src/app/services/evaluation_rules.py:5297-5310).

측정으로 확인한 호출 결과다.

| 낙찰방법명 | `estimated_price` | 차단 코드 | 선택 규칙 |
| --- | --- | --- | --- |
| `적격심사제` | 없음 | `RULE_NOT_FOUND` | 없음 |
| `적격심사제` | 174,348,181 | `RULE_NOT_FOUND` | 없음 |
| `적격심사제-시설분야용역 적격심사 추정가격 5억원 미만` | 없음 | 없음 | `SERVC_QUAL_POST_20260526_ATTACH_01` |
| `적격심사제-추정가격 2억원 미만인 용역` | 없음 | 없음 | `SERVC_QUAL_MOE_CDW_ATTACH_04` |

마지막 행은 별표 매칭 자체는 성공했지만 환경부 건설폐기물 고시 규칙으로 다시 배정된 결과다. 띠 전용 이름 `SERVC_QUAL_POST_20260526_ATTACH_12~14` 는 `_MOE_CDW_PPS_BAND_RULE_IDS`(src/app/services/evaluation_rules.py:1806)에 등록되어 있고, `_is_moe_cdw_fallback_target`(src/app/services/evaluation_rules.py:1816)이 이를 환경부 고시 대상으로 간주하기 때문이다. 이름을 합성하는 방안의 위험을 5.2절과 6.3절에서 다시 다룬다.

---

## 3. 재분류 일반용역 공고의 대체 필드 채움률

### 3.1 대상

현행 원장의 재분류 양성 일반용역 240건이다. 이 집합은 `raw_data.srvceDivNm='일반용역'` 으로 뽑았으므로 세부유형 필드는 정의상 100% 채워져 있다. 문제는 그 값이 `일반용역` 이라는 축 하나뿐이라는 점이다.

### 3.2 필드 채움률

| 필드 | 의미 | 채움 건수 | 채움률 |
| --- | --- | ---: | ---: |
| `srvceDivNm` | 용역 구분(기술·일반) | 240 | 100.0% |
| `pubPrcrmntLrgClsfcNm` | 조달분류 대분류 | 240 | 100.0% |
| `pubPrcrmntMidClsfcNm` | 조달분류 중분류 | 240 | 100.0% |
| `pubPrcrmntClsfcNm` | 조달분류 세분류 | 240 | 100.0% |
| `presmptPrce` | 추정가격 | 235 | 97.9% |
| `asignBdgtAmt` | 배정예산금액 | 235 | 97.9% |
| `base_amount` (컬럼) | 기준금액 | 235 | 97.9% |
| `sucsfbidLwltRate` | 낙찰하한율 | 240 | 100.0% |
| `sucsfbidMthdAppStd` | 낙찰방법 적용 기준 | 0 | 0.0% |
| `standard_name` (원장) | 인용 기준 이름 | 127 | 52.9% |
| `standard_ref` (원장) | 인용 조항 | 102 | 42.5% |
| `rule_key` (원장) | 인용 규칙 키 | 24 | 10.0% |
| `quote` (원장) | 인용 문장 | 240 | 100.0% |
| `pass_score` (원장) | 통과점수 | 159 | 66.3% |
| `file_id` (원장) | 첨부 파일 ID | 0 | 0.0% |

추정가격 계열 세 필드(`presmptPrce`, `asignBdgtAmt`, `base_amount`)는 같은 235건에서 채워진다. 나머지 5건(2.1%)은 띠를 계산할 수 없다.

재현: [Q4](#q4-재분류-일반용역-필드-채움률), [Q12](#q12-재분류-일반용역-기준금액과-기관-수).

### 3.3 인용 기준과 규칙 키

| `standard_name` | `rule_key` | 건수 | 비율 |
| --- | --- | ---: | ---: |
| (없음) | (없음) | 113 | 47.1% |
| 기관 적격심사 세부기준 | (없음) | 97 | 40.4% |
| 행정안전부 지방자치단체 입찰시 낙찰자 결정기준 | `SERVC_LOCAL_MOIS_TECH_20250701_1E_2E` | 14 | 5.8% |
| 조달청 일반용역 적격심사 세부기준 | `SERVC_QUAL_POST_20260526_ATTACH_01` | 10 | 4.2% |
| 적격심사 세부기준 | (없음) | 6 | 2.5% |

주목할 점은 두 가지다.

1. 조달청 일반용역 기준을 명시한 10건은 전건이 `rule_key=SERVC_QUAL_POST_20260526_ATTACH_01` 을 가진다. 즉 조달청 기준을 인용한 부분집합에서는 규칙 직접 지정이 100% 가능하다.
2. 나머지 230건은 기관·행안부·총칭·무인용이다. 이 공고들에 조달청 별표를 강제로 붙이는 것은 인용 기준과 다른 계열을 고르는 일이다.

14건의 `SERVC_LOCAL_MOIS_TECH_20250701_1E_2E` 는 행안부 지방 기술용역 규칙 키다. 일반용역 공고에 이 키를 그대로 조달청 규칙으로 연결하면 안 된다.

재현: [Q5](#q5-재분류-일반용역-인용-기준-교차표), [Q6](#q6-재분류-일반용역-규칙-키-분포).

### 3.4 공고기관과 계약 체제

| 항목 | 건수 | 비율 |
| --- | ---: | ---: |
| 공고기관명에 `조달청` 포함 | 0 | 0.0% |
| 교육 계열 기관명 | 9 | 3.8% |
| 그 밖의 지방자치단체·공공기관 | 231 | 96.3% |
| 고유 수요기관 수 | 123 | - |

재분류 양성 일반용역 240건 가운데 공고기관이 조달청인 공고는 없다. R-7 측정은 `region_code`·`contract_regime` 을 넘기지 않고 조달청 경로로만 호출했으므로, 이 집합에서 조달청 일반용역 별표를 고르는 것 자체가 실제 적용 체제와 어긋날 수 있다. 이 점은 6.1절의 위험으로 따로 적는다.

재현: [Q7](#q7-재분류-일반용역-공고기관).

### 3.5 추정가격 띠 분포

`presmptPrce` 를 띠로 나눈 결과다. 0 이나 빈 값은 `없음` 으로 셌다.

| 띠 | 건수 | 비율 |
| --- | ---: | ---: |
| 2억원 미만 | 143 | 59.6% |
| 2억원 이상 5억원 미만 | 46 | 19.2% |
| 5억원 이상 15억원 미만 | 33 | 13.8% |
| 15억원 이상 30억원 미만 | 7 | 2.9% |
| 30억원 이상 | 6 | 2.5% |
| 없음 | 5 | 2.1% |

즉 추정가격만으로는 235건(97.9%)의 띠를 정할 수 있다. 세부유형은 이 필드에서 나오지 않는다.

재현: [Q8](#q8-재분류-일반용역-추정가격-띠).

### 3.6 조달분류로 세부유형을 정할 수 있는가

낙030001 일반용역 37,253건에서 조달분류와 이름의 세부유형을 교차했다. 대분류 하나가 여러 세부유형에 걸린다.

| 조달분류 대분류 | 이름의 세부유형 | 건수 |
| --- | --- | ---: |
| 폐기물 처리 및 재활용서비스 | 띠전용 | 7,024 |
| 폐기물 처리 및 재활용서비스 | 수기심사 | 4,271 |
| 시설물관리 및 청소서비스 | 수기심사 | 3,729 |
| 여행·숙박·음식·운송 및 보험서비스 | 여객육상운송 | 2,926 |
| 시설물관리 및 청소서비스 | 시설분야용역 | 2,477 |
| 여행·숙박·음식·운송 및 보험서비스 | 수기심사 | 2,008 |
| 행사관리 및 기타 사업 지원서비스 | 수기심사 | 1,859 |
| 여행·숙박·음식·운송 및 보험서비스 | 보험용역 | 1,824 |
| 폐기물 처리 및 재활용서비스 | 폐기물처리 | 1,381 |
| 임대·위탁 및 수리서비스 | 수기심사 | 1,273 |
| 교육 및 전문직종/기술서비스 | 수기심사 | 921 |
| ICT 서비스 | 수기심사 | 915 |

중분류로 좁혀도 같다. `수기심사` 를 제외한 21,884건에서 중분류 값 35개 중 33개가 복수 세부유형에 걸리고, 그 33개가 21,871건(99.94%)을 덮는다. 단일 세부유형으로 떨어지는 중분류 값은 2개, 13건(0.06%)뿐이다.

| 중분류 단일성 | 값 개수 | 덮는 건수 | 비율 |
| --- | ---: | ---: | ---: |
| 복수 세부유형 | 33 | 21,871 | 99.94% |
| 단일 세부유형 | 2 | 13 | 0.06% |

결론은 명확하다. `pubPrcrmntLrgClsfcNm`·`pubPrcrmntMidClsfcNm`·`pubPrcrmntClsfcNm` 은 세부유형의 단서는 되지만 결정 근거가 되지 못한다. 이 필드로 이름을 합성하면 99.9%에서 다른 별표를 고를 수 있다.

재현: [Q9](#q9-조달분류-대분류와-세부유형-교차), [Q10](#q10-조달분류-중분류-단일성).

### 3.7 띠 이름과 추정가격의 일치도

띠 전용 이름을 가진 낙030001 일반용역 6,892건에서 이름이 말하는 띠와 `presmptPrce` 가 일치하는지 셌다.

| 이름의 띠 | 건수 | 추정가격이 띠 안 | 띠 밖 |
| --- | ---: | ---: | ---: |
| `추정가격 2억원 미만인 용역` | 4,022 | 4,022 | 0 |
| `추정가격 5억원 미만 2억원 이상인 용역` | 2,065 | 2,065 | 0 |
| `추정가격 15억원 미만 5억원 이상인 용역` | 805 | 805 | 0 |
| 합계 | 6,892 | 6,892 | 0 |

띠 판정 자체는 `presmptPrce` 로 100% 재현된다. 위험은 띠가 아니라 세부유형에 있다.

재현: [Q11](#q11-띠-이름과-추정가격-일치).

---

## 4. 판별기 선택 함수 분석

### 4.1 호출 사슬

| 단계 | 위치 | 하는 일 |
| --- | --- | --- |
| 1 | `resolve_evaluation_rule_from_raw_data` (src/app/services/evaluation_rules.py:5352) | `sucsfbidMthdNm`, `sucsfbidMthdCd`, `srvceDivNm`, `bidNtceDt`, `presmptPrce` 를 꺼내 넘긴다. `presmptPrce` 는 `estimated_price` 인자로만 전달된다. |
| 2 | `resolve_method_name` (src/app/services/evaluation_rules.py:4139) | 이름이 비어 있거나 `공고서참조` 일 때만 코드 계열명으로 대체한다. 이름이 있으면 그대로 쓴다. |
| 3 | `_resolve_by_method_name` (src/app/services/evaluation_rules.py:5129) | 계열 게이트, 기술용역 분기, 별표 매칭 순으로 판정한다. |
| 4 | `match_rule_by_mthd_nm` (src/app/services/evaluation_rules.py:4089) | 등록 패턴을 정규화 길이 내림차순으로 훑어 부분 문자열이 겹치는 첫 규칙을 돌려준다. |

### 4.2 이름 외 입력이 규칙 선택에 닿는가

| 입력 | 규칙(별표) 선택에 쓰이는가 | 근거 |
| --- | --- | --- |
| `srvceDivNm` | 기술용역 여부만 가른다. 일반용역 세부유형으로는 쓰이지 않는다. | `is_servc_tech_qualification` (src/app/services/evaluation_rules.py:5120), 분기 (src/app/services/evaluation_rules.py:5251) |
| `estimated_price` | 별표 선택에는 쓰이지 않는다. 점수 계산 단계의 가격 배점·하한율 띠에만 쓰인다. | `select_price_band` 호출 (src/app/services/evaluation_rules.py:3379, 3473) |
| `sucsfbidLwltRate` | 선택된 별표의 기본 하한율과 대조해 적용값만 정한다. | src/app/services/evaluation_rules.py:5315-5342 |
| `raw_data` 조달분류 | 조달청 일반용역 경로에서 별표 선택에 쓰이지 않는다. | `_resolve_by_method_name` 은 분류 필드를 받지 않는다. |
| `srvceDivNm`+`method_name` | 기술용역 총괄 규칙 하나만 고른다. | src/app/services/evaluation_rules.py:5120-5127 |
| 공고일 | 시행일 벌 선택과 시행일 대조에 쓰인다. | `_rules_for_announcement_date` (src/app/services/evaluation_rules.py:4182), `_allocate_rules_for_announcement` (src/app/services/evaluation_rules.py:4195) |

가격으로 별표를 고르는 함수는 하나뿐이다. `_select_pps_general_under_2e_rule` (src/app/services/evaluation_rules.py:3866) 은 `table_name='추정가격 2억원 미만인 용역'` 규칙을 공고일 판본에서 찾는다. 이 함수는 전남 지역의 띠 표기 공고를 조달청 2억미만 규칙으로 준용하는 분기(src/app/services/evaluation_rules.py:5008)에서만 호출된다. 일반용역 전체의 세부유형·띠를 공급하는 경로는 없다.

`grep '_select_pps_general'` 결과도 이 함수 하나다. 즉 판별기에는 "세부유형 + 추정가격" 을 직접 받는 인자나 선택기가 현재 없다.

### 4.3 `RULE_NOT_FOUND` 재현

2.4절 측정은 다음 호출로 재현한다. `raw_data` 는 재분류 일반용역 한 건의 사본에 코드와 이름만 바꾼 것이다.

```python
from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data as r
base = {
    "bidNtceDt": "2026-12-01 20:11:06",
    "sucsfbidMthdCd": "낙030001",
    "srvceDivNm": "일반용역",
    "sucsfbidLwltRate": "87.745",
    "presmptPrce": "174348181",
}
for nm, ep in [
    ("적격심사제", None),
    ("적격심사제", "174348181"),
    ("적격심사제-시설분야용역 적격심사 추정가격 5억원 미만", None),
    ("적격심사제-추정가격 2억원 미만인 용역", None),
]:
    raw = dict(base, sucsfbidMthdNm=nm)
    res = r("Servc", raw, estimated_price=ep)
    print(nm, res.is_blocked, res.block_reason_code, res.rule.rule_id if res.rule else None)
```

출력은 2.4절 표와 같다.

---

## 5. 방안 비교와 권장안

### 5.1 세 방안

| 방안 | 세부유형 출처 | 띠 출처 | 정확도 위험(잘못된 띠 선택) | 변경 범위 | 기존 결과 불변 | 대상 회복 |
| --- | --- | --- | --- | --- | --- | --- |
| A. 재분류 공고에 한해 `raw_data` 필드로 낙찰방법명 합성 | `pubPrcrmnt*ClsfcNm` 추정 | `presmptPrce` | 매우 높음. 중분류 99.94%가 복수 세부유형이고, 띠 전용 이름은 환경부 고시 규칙으로 재배정된다(2.4절). | 재분류 연결 계층 1곳과 이름 합성 함수. 판별기 시그니처는 그대로. | 유지(재분류 공고에만 적용) | 240건 모두에 이름이 붙지만 상당수가 다른 별표 |
| B. 판별기에 세부유형·추정가격 인자 추가 | 호출자가 명시 | `presmptPrce` | 중간. 띠는 100% 재현되지만 세부유형을 호출자가 정해야 하고, 그 출처가 없으면 추정이 된다. 다만 선택이 명시적이라 시험·감사가 가능하다. | `resolve_evaluation_rule`·`_resolve_by_method_name` 시그니처와 선택기 추가, 호출부 수정. 범위가 가장 넓다. | 유지(인자 미지정 시 종전 경로) | 인자 공급원이 정해질 때까지 0건 |
| C. 인용 기준(`standard_name`·`rule_key`)으로 규칙 직접 지정 | `rule_key` | `presmptPrce`(별표 내 띠) | 낮음. `rule_key` 가 규칙 ID 와 1:1 이면 추정이 없다. 다만 키가 다른 계열이면 오연결 위험. | 재분류 연결 계층에서 `rule_key`→`rule_id` 매핑, 판별기에 규칙 고정 인자 추가. 좁다. | 유지(지정 공고에만 적용) | 조달청 기준 인용 10건(해당 부분집합의 100%) |

### 5.2 수치로 본 각 방안

- A 는 세부유형을 조달분류에서 가져오려 하지만, 중분류 기준 21,884건 중 21,871건(99.94%)이 복수 세부유형에 걸린다. 게다가 띠 전용 이름을 합성하면 `SERVC_QUAL_POST_20260526_ATTACH_12~14` 가 `_MOE_CDW_PPS_BAND_RULE_IDS` 에 걸려 환경부 고시로 재배정된다(2.4절 측정). 이름 합성은 가장 적은 변경으로 가장 큰 오선택 위험을 만든다.
- B 는 띠를 `presmptPrce` 로 100% 재현할 수 있고(3.7절), 선택을 명시적 인자로 드러내 시험 가능하게 만든다. 그러나 세부유형 공급원이 없으면 "누가 값을 넣는가" 문제가 호출자로 옮겨갈 뿐이다. 인터페이스로는 옳지만 단독 회복 수단은 아니다.
- C 는 조달청 기준을 인용한 10건 전건에서 `rule_key` 가 `SERVC_QUAL_POST_20260526_ATTACH_01` 과 정확히 일치한다(3.3절). 이 10건에 한해 잘못된 띠 선택 위험이 사실상 0 이다. 반면 전체 240건 기준 회복률은 4.2% 이고, 230건은 조달청 기준 대상이 아니다.

### 5.3 권장안

**C 를 권장한다.** 조달청 일반용역 규칙을 실제로 적용해야 하는 공고는 인용 기준이 조달청을 명시한 10건이고, 이 10건은 `rule_key` 로 규칙을 정확히 고정할 수 있다. 세부유형은 `rule_key`(첨부 인용)에서 얻고, 별표 내 5억원 미만·이상 띠는 `presmptPrce` 로 고른다. 이 조합은 추정 없이 두 정보를 모두 공급한다.

남는 230건은 C 로도 풀리지 않는다. 이들은 기관·행안부 기준을 인용했거나 인용이 없고, 공고기관도 조달청이 아니다. 이 공고들에 조달청 별표를 붙이는 대신 `region_code`·`contract_regime` 을 넘겨 시·도·기관 규칙 경로로 보내는 것이 맞다. 그 작업은 이 문서의 세 방안 밖이며, R-7 이 지적한 "연결 경로에서 축을 넘겨 다시 재야 한다" 는 조건과 같다.

B 는 C 의 확장 인터페이스로만 둔다. 첨부 파싱이 세부유형까지 확정하는 날, C 가 고정한 규칙 ID 대신 B 인자로 같은 값을 넘길 수 있다. A 는 채택하지 않는다.

### 5.4 적용 시 최소 조건

| 조건 | 이유 |
| --- | --- |
| `rule_key` 가 현행 판본의 `rule_id` 인지 확인 | `SERVC_QUAL_POST_20260526_ATTACH_01` 은 2026-05-26 판이다. 공고일이 다른 벌이면 시행일 대조에서 `RULE_REGIME_MISMATCH` 가 날 수 있다. |
| `rule_key` 계열이 조달청인지 확인 | 14건의 `SERVC_LOCAL_MOIS_TECH_20250701_1E_2E` 는 행안부 지방 기술용역 키다. 조달청 규칙으로 고정하면 안 된다. |
| `rule_key` 가 없으면 차단 유지 | `standard_name` 총칭(6건)과 무인용(113건)은 별표를 특정하지 못한다. 추정하지 않는다. |
| 띠는 `presmptPrce` 로 계산하되 0·결측은 차단 | 5건(2.1%)은 추정가격이 없다. |

---

## 6. 위험

### 6.1 계열 불일치

재분류 양성 일반용역 240건 가운데 공고기관이 조달청인 공고는 0건이다(3.4절). R-7 측정은 `region_code`·`contract_regime` 을 넘기지 않아 이 공고들을 조달청 일반용역 경로로 내렸고, 그래서 70건 전건이 `RULE_NOT_FOUND` 가 됐다. 실제 연결 경로에서도 같은 호출을 쓰면 지방 공고에 조달청 별표를 붙이는 오적용이 생긴다. RULE_NOT_FOUND 원인의 절반은 이름 구조이고, 나머지 절반은 축 미전달이다.

### 6.2 인용 키의 계열·판본 불일치

`rule_key` 24건 중 14건은 행안부 지방 기술용역 키다. 키 문자열만 보고 규칙을 고정하면 일반용역 공고에 기술용역 규칙을 붙일 수 있다. 또 `ATTACH_01` 은 2026-05-26 판이므로 공고일이 2026-07-27 이후인 공고에 그대로 고정하면 판본 대조에서 막히거나 다른 하한율을 쓸 수 있다.

### 6.3 합성 이름의 패턴 충돌

`match_rule_by_mthd_nm` 은 부분 문자열 매칭이고, 정규화 길이가 긴 패턴이 먼저 이긴다. 띠 전용 이름 `추정가격 2억원 미만인 용역` 은 실제로 `SERVC_QUAL_MOE_CDW_ATTACH_04` 로 배정됐다(2.4절). 합성 이름이 다른 세부유형의 긴 패턴과 겹치면 엉뚱한 별표가 조용히 선택된다.

### 6.4 조달분류의 결정력 부족

중분류 33개가 21,871건(99.94%)에서 복수 세부유형에 걸린다(3.6절). 조달분류를 세부유형 공급원으로 쓰는 한 오선택을 막을 수 없다.

### 6.5 추정가격 결측

5건(2.1%)은 `presmptPrce` 가 없거나 0 이다. 이 공고는 띠를 정할 수 없으므로 이름을 합성해도 별표 내 띠를 확정하지 못한다. `sucsfbidLwltRate` 는 100% 있으나 이 값은 띠를 역산하는 근거가 아니다.

### 6.6 표본 비교 주의

R-7 의 306건·70건과 현행 원장의 662건·240건은 다른 표본이다. 비율만 비교하고 건수를 직접 대조하지 않는다. 회복률을 보고할 때는 어느 표본인지 함께 적는다.

---

## 부록 A. 재현 질의

공통 조건은 `category='Servc'`, 공고일 2025-01-01 이후다. `raw_data` 는 JSON 이므로 `JSON_UNQUOTE(JSON_EXTRACT(...))` 로 꺼낸다. 아래 질의는 모두 `scripts/db_readonly_query.py` 로 실행했고, 질의 사이에 1초를 쉬었다.

### Q1. 낙030001 일반용역 낙찰방법명 상위 20

```sql
SELECT JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) AS mthd_nm, COUNT(*) AS cnt
FROM bid_announcements
WHERE category='Servc'
  AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.srvceDivNm'))='일반용역'
  AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdCd'))='낙030001'
  AND bid_ntce_dt >= '2025-01-01'
GROUP BY mthd_nm
ORDER BY cnt DESC
LIMIT 20;
```

### Q2. 낙030001 일반용역 명명 접두

```sql
SELECT COUNT(*) AS n,
       SUM(CASE WHEN nm LIKE '적격심사제-%' THEN 1 ELSE 0 END) AS prefixed,
       SUM(CASE WHEN nm='적격심사제' THEN 1 ELSE 0 END) AS plain,
       SUM(CASE WHEN nm LIKE '%적격심사%' THEN 1 ELSE 0 END) AS has_qual
FROM (
  SELECT JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) AS nm
  FROM bid_announcements
  WHERE category='Servc'
    AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.srvceDivNm'))='일반용역'
    AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdCd'))='낙030001'
    AND bid_ntce_dt >= '2025-01-01'
) t;
```

### Q3. 재분류 양성 집합

```sql
SELECT COUNT(*) AS cnt,
       SUM(CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.srvceDivNm'))='일반용역' THEN 1 ELSE 0 END) AS general_cnt,
       SUM(CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.srvceDivNm'))='기술용역' THEN 1 ELSE 0 END) AS tech_cnt
FROM notice_method_reclassifications r
JOIN bid_announcements b
  ON b.bid_ntce_no=r.bid_ntce_no AND b.bid_ntce_ord=r.bid_ntce_ord
WHERE r.verdict='qualification' AND b.category='Servc';
```

### Q4. 재분류 일반용역 필드 채움률

```sql
SELECT COUNT(*) AS n,
       SUM(CASE WHEN COALESCE(JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.srvceDivNm')),'')<>'' THEN 1 ELSE 0 END) AS srvce_div,
       SUM(CASE WHEN COALESCE(JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.pubPrcrmntLrgClsfcNm')),'')<>'' THEN 1 ELSE 0 END) AS lrg,
       SUM(CASE WHEN COALESCE(JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.pubPrcrmntMidClsfcNm')),'')<>'' THEN 1 ELSE 0 END) AS mid,
       SUM(CASE WHEN COALESCE(JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.pubPrcrmntClsfcNm')),'')<>'' THEN 1 ELSE 0 END) AS cls,
       SUM(CASE WHEN COALESCE(JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.presmptPrce')),'') NOT IN ('','0') THEN 1 ELSE 0 END) AS presmpt,
       SUM(CASE WHEN COALESCE(JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.asignBdgtAmt')),'') NOT IN ('','0') THEN 1 ELSE 0 END) AS asign,
       SUM(CASE WHEN COALESCE(JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.sucsfbidLwltRate')),'')<>'' THEN 1 ELSE 0 END) AS lwlt,
       SUM(CASE WHEN COALESCE(JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.sucsfbidMthdAppStd')),'')<>'' THEN 1 ELSE 0 END) AS appstd,
       SUM(CASE WHEN COALESCE(r.rule_key,'')<>'' THEN 1 ELSE 0 END) AS rule_key,
       SUM(CASE WHEN COALESCE(r.standard_name,'')<>'' THEN 1 ELSE 0 END) AS std_name
FROM notice_method_reclassifications r
JOIN bid_announcements b
  ON b.bid_ntce_no=r.bid_ntce_no AND b.bid_ntce_ord=r.bid_ntce_ord
WHERE r.verdict='qualification' AND b.category='Servc'
  AND JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.srvceDivNm'))='일반용역';
```

`standard_ref`, `quote`, `pass_score`, `file_id` 채움은 같은 조인에서 `r.standard_ref`, `r.quote`, `r.pass_score`, `r.file_id` 를 같은 방식으로 센다.

### Q5. 재분류 일반용역 인용 기준 교차표

```sql
SELECT COALESCE(r.standard_name,'(없음)') AS std,
       COALESCE(r.rule_key,'(없음)') AS rk,
       COUNT(*) AS cnt
FROM notice_method_reclassifications r
JOIN bid_announcements b
  ON b.bid_ntce_no=r.bid_ntce_no AND b.bid_ntce_ord=r.bid_ntce_ord
WHERE r.verdict='qualification' AND b.category='Servc'
  AND JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.srvceDivNm'))='일반용역'
GROUP BY std, rk
ORDER BY cnt DESC;
```

### Q6. 재분류 일반용역 규칙 키 분포

```sql
SELECT r.rule_key, COUNT(*) AS cnt
FROM notice_method_reclassifications r
JOIN bid_announcements b
  ON b.bid_ntce_no=r.bid_ntce_no AND b.bid_ntce_ord=r.bid_ntce_ord
WHERE r.verdict='qualification' AND b.category='Servc'
  AND JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.srvceDivNm'))='일반용역'
GROUP BY r.rule_key
ORDER BY cnt DESC;
```

### Q7. 재분류 일반용역 공고기관

```sql
SELECT SUM(CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.ntceInsttNm')) LIKE '%조달청%' THEN 1 ELSE 0 END) AS pps,
       SUM(CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.ntceInsttNm')) LIKE '%교육%' THEN 1 ELSE 0 END) AS edu,
       COUNT(*) AS n
FROM notice_method_reclassifications r
JOIN bid_announcements b
  ON b.bid_ntce_no=r.bid_ntce_no AND b.bid_ntce_ord=r.bid_ntce_ord
WHERE r.verdict='qualification' AND b.category='Servc'
  AND JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.srvceDivNm'))='일반용역';
```

### Q8. 재분류 일반용역 추정가격 띠

```sql
SELECT CASE
         WHEN p IS NULL OR p <= 0 THEN '없음'
         WHEN p < 200000000 THEN '2억미만'
         WHEN p < 500000000 THEN '2억~5억'
         WHEN p < 1500000000 THEN '5억~15억'
         WHEN p < 3000000000 THEN '15억~30억'
         ELSE '30억이상'
       END AS band,
       COUNT(*) AS cnt
FROM (
  SELECT CAST(JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.presmptPrce')) AS DECIMAL(20,0)) AS p
  FROM notice_method_reclassifications r
  JOIN bid_announcements b
    ON b.bid_ntce_no=r.bid_ntce_no AND b.bid_ntce_ord=r.bid_ntce_ord
  WHERE r.verdict='qualification' AND b.category='Servc'
    AND JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.srvceDivNm'))='일반용역'
) t
GROUP BY band
ORDER BY cnt DESC;
```

### Q9. 조달분류 대분류와 세부유형 교차

```sql
SELECT lrg, bucket, COUNT(*) AS cnt
FROM (
  SELECT JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.pubPrcrmntLrgClsfcNm')) AS lrg,
         CASE
           WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%시설분야용역%' THEN '시설분야용역'
           WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%보험용역%' THEN '보험용역'
           WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%여객 육상운송용역%' THEN '여객육상운송'
           WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%화물 육상운송용역%' THEN '화물육상운송'
           WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%비대상%' THEN 'SW_비대상'
           WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%소프트웨어용역%' THEN 'SW_대상'
           WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%학술연구용역%' THEN '학술연구'
           WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%폐기물처리용역%' THEN '폐기물처리'
           WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%수리ㆍ점검용역%' THEN '수리점검'
           WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%임대차%' THEN '임대차'
           WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%수요기관 지정형%' THEN '수요기관지정형'
           WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%관리규정외 수기심사%' THEN '수기심사'
           ELSE '띠전용'
         END AS bucket
  FROM bid_announcements
  WHERE category='Servc'
    AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.srvceDivNm'))='일반용역'
    AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdCd'))='낙030001'
    AND bid_ntce_dt >= '2025-01-01'
) t
GROUP BY lrg, bucket
ORDER BY cnt DESC
LIMIT 12;
```

### Q10. 조달분류 중분류 단일성

```sql
SELECT pure, COUNT(*) AS value_cnt, SUM(total) AS row_cnt
FROM (
  SELECT mid,
         COUNT(DISTINCT bucket) AS kinds,
         SUM(cnt) AS total,
         CASE WHEN COUNT(DISTINCT bucket)=1 THEN '단일' ELSE '복수' END AS pure
  FROM (
    SELECT JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.pubPrcrmntMidClsfcNm')) AS mid,
           CASE
             WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%시설분야용역%' THEN '시설분야용역'
             WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%보험용역%' THEN '보험용역'
             WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%여객 육상운송용역%' THEN '여객육상운송'
             WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%화물 육상운송용역%' THEN '화물육상운송'
             WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%비대상%' THEN 'SW_비대상'
             WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%소프트웨어용역%' THEN 'SW_대상'
             WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%학술연구용역%' THEN '학술연구'
             WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%폐기물처리용역%' THEN '폐기물처리'
             WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%수리ㆍ점검용역%' THEN '수리점검'
             WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%임대차%' THEN '임대차'
             WHEN JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '%수요기관 지정형%' THEN '수요기관지정형'
             ELSE '띠전용'
           END AS bucket,
           COUNT(*) AS cnt
    FROM bid_announcements
    WHERE category='Servc'
      AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.srvceDivNm'))='일반용역'
      AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdCd'))='낙030001'
      AND bid_ntce_dt >= '2025-01-01'
      AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) NOT LIKE '%관리규정외 수기심사%'
    GROUP BY mid, bucket
  ) a
  GROUP BY mid
) u
GROUP BY pure;
```

### Q11. 띠 이름과 추정가격 일치

```sql
SELECT bucket,
       COUNT(*) AS n,
       SUM(CASE WHEN inside THEN 1 ELSE 0 END) AS inside_cnt,
       SUM(CASE WHEN inside THEN 0 ELSE 1 END) AS outside_cnt
FROM (
  SELECT CASE
           WHEN nm LIKE '%2억원 미만인 용역%' THEN '2억미만'
           WHEN nm LIKE '%5억원 미만 2억원 이상인 용역%' THEN '2억~5억'
           WHEN nm LIKE '%15억원 미만 5억원 이상인 용역%' THEN '5억~15억'
           ELSE '기타'
         END AS bucket,
         CAST(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.presmptPrce')) AS DECIMAL(20,0)) AS p,
         CASE
           WHEN nm LIKE '%2억원 미만인 용역%'
                AND CAST(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.presmptPrce')) AS DECIMAL(20,0)) < 200000000 THEN 1
           WHEN nm LIKE '%5억원 미만 2억원 이상인 용역%'
                AND CAST(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.presmptPrce')) AS DECIMAL(20,0)) >= 200000000
                AND CAST(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.presmptPrce')) AS DECIMAL(20,0)) < 500000000 THEN 1
           WHEN nm LIKE '%15억원 미만 5억원 이상인 용역%'
                AND CAST(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.presmptPrce')) AS DECIMAL(20,0)) >= 500000000
                AND CAST(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.presmptPrce')) AS DECIMAL(20,0)) < 1500000000 THEN 1
           ELSE 0
         END AS inside
  FROM (
    SELECT JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) AS nm, raw_data
    FROM bid_announcements
    WHERE category='Servc'
      AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.srvceDivNm'))='일반용역'
      AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdCd'))='낙030001'
      AND bid_ntce_dt >= '2025-01-01'
      AND JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.sucsfbidMthdNm')) LIKE '적격심사제-추정가격%'
  ) t
) u
GROUP BY bucket;
```

### Q12. 재분류 일반용역 기준금액과 기관 수

```sql
SELECT SUM(CASE WHEN b.base_amount > 0 THEN 1 ELSE 0 END) AS base_fill,
       COUNT(DISTINCT b.dminstt_nm) AS inst_cnt,
       SUM(CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.dminsttNm')) LIKE '%교육청%' THEN 1 ELSE 0 END) AS edu_office,
       COUNT(*) AS n
FROM notice_method_reclassifications r
JOIN bid_announcements b
  ON b.bid_ntce_no=r.bid_ntce_no AND b.bid_ntce_ord=r.bid_ntce_ord
WHERE r.verdict='qualification' AND b.category='Servc'
  AND JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.srvceDivNm'))='일반용역';
```

### Q13. 재분류 일반용역 원장 필드 채움률

```sql
SELECT SUM(CASE WHEN COALESCE(r.standard_ref,'')<>'' THEN 1 ELSE 0 END) AS std_ref,
       SUM(CASE WHEN COALESCE(r.quote,'')<>'' THEN 1 ELSE 0 END) AS quote_fill,
       SUM(CASE WHEN COALESCE(r.standard_issuer,'')<>'' THEN 1 ELSE 0 END) AS issuer,
       SUM(CASE WHEN r.pass_score IS NOT NULL THEN 1 ELSE 0 END) AS pass_score,
       SUM(CASE WHEN COALESCE(r.file_id,'')<>'' THEN 1 ELSE 0 END) AS file_id,
       COUNT(*) AS n
FROM notice_method_reclassifications r
JOIN bid_announcements b
  ON b.bid_ntce_no=r.bid_ntce_no AND b.bid_ntce_ord=r.bid_ntce_ord
WHERE r.verdict='qualification' AND b.category='Servc'
  AND JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.srvceDivNm'))='일반용역';
```

### Q14. 재분류 일반용역의 원래 낙찰방법명

```sql
SELECT LEFT(JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.sucsfbidMthdNm')), 40) AS head,
       COUNT(*) AS cnt
FROM notice_method_reclassifications r
JOIN bid_announcements b
  ON b.bid_ntce_no=r.bid_ntce_no AND b.bid_ntce_ord=r.bid_ntce_ord
WHERE r.verdict='qualification' AND b.category='Servc'
  AND JSON_UNQUOTE(JSON_EXTRACT(b.raw_data,'$.srvceDivNm'))='일반용역'
GROUP BY head
ORDER BY cnt DESC
LIMIT 10;
```
