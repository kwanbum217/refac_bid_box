# 재분류 기술용역의 조달청 총괄 규칙(LWLT) 선택 조건과 과잉 차단 후보 조사 (2026-12-03)

> **작성일**: 2026-12-03
> **작업**: Orca Task `task_b2ca293d120d` (builder, `run_edc8dc8dc18d`). 코드·규칙·DB 는 바꾸지 않고 조사 문서와 완료 보고만 쓴다.
> **정본 사양**: `.orca/capsules/task_b2ca293d120d/capsule.yaml` (`ORCA_TASK_CAPSULE_V2`)
> **작업 브랜치**: `kwanbum217/cp-r11`
> **측정 기준일**: 2026-12-03. `bid_announcements` 공고일 2026-09-01 이후, `category='Servc'`, `raw_data.srvceDivNm='기술용역'`
> **측정 수단**: `uv run python scripts/db_readonly_query.py --sql "<질의>" --format json` 와 `resolve_evaluation_rule_from_raw_data` 직접 호출. `docker`·`mysql` 직접 호출은 쓰지 않았다.
> **범위**: 조사 문서 한 건과 완료 보고 JSON. 제품 코드·규칙·DB·`docs/context/CURRENT_STATE.md` 는 바꾸지 않았다.

---

## 1. 문제와 입력

### 1.1 질문

직전 병합(`main 22d13d88`)으로 첨부 재분류 기술용역은 근거가 있으면 행안부 기술용역 별표, 조달청 대행이면 `SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT`, 나머지는 `MANUAL_EVALUATION` 으로 간다. 리뷰어는 원래 낙030001 기술용역 공고 가운데 조달청 총괄 규칙으로 가는 집단과 같은 조건인데 재분류에서는 수동 평가로 막히는 공고가 있는지 의문을 남겼다. 이 문서는 세 가지를 확인한다.

1. 원래 낙030001 기술용역 공고가 어떤 조건으로 `SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT` 에 도달하는가. 조건 축은 낙찰방법명 문구, 공고기관, 수요기관, 조달청 대행 여부다.
2. 그 조건을 재분류 기술용역에 그대로 적용하면 지금 `MANUAL_EVALUATION` 으로 가는 공고가 몇 건인가.
3. 그 후보들이 원문 근거까지 원래 집단과 같은가. 다르다면 어떤 근거가 빠졌는가.

### 1.2 입력 집합

| 구분 | 정의 | 건수 |
| --- | --- | ---: |
| 기술용역 전체 | `category='Servc'`, `raw_data.srvceDivNm='기술용역'`, 공고일 2026-09-01 이후 | 11,462 |
| 그중 낙찰방법명에 `적격심사` 포함 | 위 집합에서 `raw_data.sucsfbidMthdNm` 에 `적격심사` 포함 | 3,506 |
| 최종 LWLT | 위 3,506건을 판별기에 넣어 최종 규칙 ID 가 `SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT` 인 건 | 461 |
| 재분류 양성 최신 | `notice_method_reclassifications` 최신 판정 `verdict='qualification'`, `category='Servc'` | 2,722 |
| 그중 기술용역 | 위 재분류 양성을 `bid_announcements` 와 조인하고 `srvceDivNm='기술용역'` 으로 좁힌 건 | 1,738 |

리뷰 관찰의 "약 204건"은 표본 수치로 보인다. 현재 DB 전량을 재현하면 461건이고, 월별로 2026-09 160건, 2026-10 133건, 2026-11 161건, 2026-12 7건이다(12월은 3일까지). 204건과 정확히 일치하는 필터는 찾지 못했다. 이 문서의 수치는 모두 2026-12-03 DB 전량 기준이며, 재현 명령은 부록 A 에 있다.

### 1.3 확인에 쓴 판별기 경로

`resolve_evaluation_rule_from_raw_data`([src/app/services/evaluation_rules.py:5612](/src/app/services/evaluation_rules.py:5612))가 `raw_data` 에서 낙찰방법명·코드·세부유형·공고일을 꺼내 `resolve_evaluation_rule`([src/app/services/evaluation_rules.py:4464](/src/app/services/evaluation_rules.py:4464))로 넘긴다. 이 함수가 `resolve_method_name`([src/app/services/evaluation_rules.py:4219](/src/app/services/evaluation_rules.py:4219))으로 판별용 이름을 정하고 `_resolve_by_method_name`([src/app/services/evaluation_rules.py:5389](/src/app/services/evaluation_rules.py:5389))에서 규칙을 고른다. 재분류 판정은 `method_reclass_store` 의 최신 판정 조회([src/app/services/method_reclass_store.py:238](/src/app/services/method_reclass_store.py:238))로 들어온다.

---

## 2. 원래 기관 기술용역의 LWLT 선택 조건

### 2.1 코드 분기

`_resolve_by_method_name` 은 다음 순서로 막거나 고른다.

| 순서 | 분기 | 코드 |
| ---: | --- | --- |
| 1 | `category != 'Servc'` 이면 `NOT_SERVC` | [src/app/services/evaluation_rules.py:5418](/src/app/services/evaluation_rules.py:5418) |
| 2 | 낙찰방법 전 결정방법에 `비예가` 가 있으면 `NON_PRED_PRICE` | [src/app/services/evaluation_rules.py:5427](/src/app/services/evaluation_rules.py:5427) |
| 3 | 낙찰방법명에 `관리규정외 수기심사` 가 있으면 `MANUAL_EVALUATION` | [src/app/services/evaluation_rules.py:5439](/src/app/services/evaluation_rules.py:5439) |
| 4 | 낙찰방법명에 `협상에의한계약` 이 있으면 `NEGOTIATION_CONTRACT` | [src/app/services/evaluation_rules.py:5452](/src/app/services/evaluation_rules.py:5452) |
| 5 | 낙찰방법명 계열이 알려진 비적격 계열이면 `NOT_QUALIFICATION_METHOD` | [src/app/services/evaluation_rules.py:5498](/src/app/services/evaluation_rules.py:5498) |
| 6 | **기술용역 적격심사이면 LWLT (공고일 2026-05-26 미만은 개정 전 판본)** | [src/app/services/evaluation_rules.py:5513](/src/app/services/evaluation_rules.py:5513) |

6번의 판정 함수는 `is_servc_tech_qualification`([src/app/services/evaluation_rules.py:5380](/src/app/services/evaluation_rules.py:5380))이고, 조건은 두 개뿐이다.

```python
return (
    srvce_div_nm == "기술용역"
    and bool(sucsfbid_mthd_nm)
    and "적격심사" in str(sucsfbid_mthd_nm)
)
```

즉 원래 경로에서 LWLT 를 가르는 것은 **세부유형이 기술용역이고 판별용 낙찰방법명에 `적격심사` 가 들어 있는가** 하나다. 공고기관·수요기관·조달청 대행 여부는 이 분기에서 읽지 않는다. 판별용 이름은 원문 이름이 있으면 원문을 쓰고, 원문이 `공고서참조` 이거나 비었을 때만 코드 계열명으로 대체한다([src/app/services/evaluation_rules.py:4228](/src/app/services/evaluation_rules.py:4228)). 규칙 객체 자체는 [src/app/services/evaluation_rules.py:1330](/src/app/services/evaluation_rules.py:1330)에 정의되어 있고, 공고 하한율을 그대로 쓰는 총괄 규칙이다.

이 분기를 지나도 공고의 낙찰방법 적용 기준(`sucsfbidMthdAppStd`)이 행안부 예규를 명시하면 규칙이 행안부 기술용역 별표로 교체된다([src/app/services/evaluation_rules.py:4671](/src/app/services/evaluation_rules.py:4671)). 이 교체는 LWLT 선택을 막는 것이 아니라 최종 규칙만 바꾼다. 그래서 "최종 LWLT" 는 위 두 조건을 만족하면서 공고가 조달청·한국지역난방공사·인천국제공항공사 기술용역 기준을 명시한 경우다. 기관·시·도 규칙 선택은 기술용역 규칙 ID 를 가진 결과에는 들어가지 않는다([src/app/services/evaluation_rules.py:4732](/src/app/services/evaluation_rules.py:4732)).

### 2.2 축별 판정

| 축 | LWLT 선택에 미치는 영향 | 데이터 |
| --- | --- | --- |
| 낙찰방법명 문구 | 결정적이다. `적격심사` 가 없으면 계열 게이트에서 막힌다. | 461건 전건이 `적격심사` 포함. 이름에서 `적격심사` 를 빼면 3건 모두 `NOT_QUALIFICATION_METHOD`. |
| 공고기관 | 원래 경로에서는 영향이 없다. | 조달청 대행 125건(27.1%)과 비대행 336건(72.9%)이 모두 LWLT. 공고기관을 조달청(1230)이나 지자체로 바꿔도 3건 모두 LWLT 유지. |
| 수요기관 | 원래 경로에서는 영향이 없다. | 수요기관이 조달청인 공고 1건, 아닌 공고 460건이 모두 LWLT. 공고기관과 수요기관이 같은 공고 336건, 다른 공고 125건도 모두 LWLT. |
| 조달청 대행 여부 | 원래 경로에서는 읽지 않는다. `_is_pps_proxy_announcement` 는 재분류 분기에서만 쓰인다. | 공고기관 조달청 125건, 수요기관 조달청 1건. 축을 바꿔도 결과 불변. |
| (참고) 낙찰방법 적용 기준 | 총괄 규칙 자체를 바꾼다. | 행안부 예규 명시 2,629건은 행안부 별표로 교체. 최종 LWLT 461건은 모두 조달청·지역난방·인천공항 기술용역 기준을 명시. |

### 2.3 3,506건의 최종 판정

| 최종 규칙 | 건수 | 비율 |
| --- | ---: | ---: |
| `SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT` | 461 | 13.1% |
| `SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_01` | 1,651 | 47.1% |
| `SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_02` | 978 | 27.9% |
| `SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_03` | 1 | 0.03% |
| `MANUAL_EVALUATION` (관리규정외 수기심사) | 358 | 10.2% |
| `NON_PRED_PRICE` | 57 | 1.6% |
| 합계 | 3,506 | 100.0% |

### 2.4 LWLT 461건의 분포

| 낙찰방법 적용 기준 | 건수 | 비율 |
| --- | ---: | ---: |
| 조달청 기술용역 적격심사 세부기준 | 447 | 97.0% |
| 한국지역난방공사 기술용역 적격심사 세부기준 | 8 | 1.7% |
| 인천국제공항공사 기술용역 적격심사 세부기준 | 6 | 1.3% |
| 합계 | 461 | 100.0% |

| 조달청 대행 축 | 건수 | 비율 |
| --- | ---: | ---: |
| 공고기관 조달청 계열(PPS) | 125 | 27.1% |
| 공고기관 비조달청 | 336 | 72.9% |
| 수요기관 조달청 계열 | 1 | 0.2% |
| 수요기관 비조달청 | 460 | 99.8% |

| P.Q 평가 여부(`pqEvalYn`) | 건수 | 비율 |
| --- | ---: | ---: |
| Y | 232 | 50.3% |
| N | 229 | 49.7% |

| 낙찰방법명 상위 5개 | 건수 | 비율 |
| --- | ---: | ---: |
| `적격심사제-추정가격이 고시금액 미만(건축사법에 따른 설계는 1억원 미만)인 기술용역 평가기준` | 200 | 43.4% |
| `적격심사제-추정가격이 10억원 이상인 기술용역의 평가기준` | 74 | 16.1% |
| `적격심사제-추정가격이 5억원 미만 고시금액 이상인 P.Q대상 기술용역 평가기준` | 54 | 11.7% |
| `적격심사제-추정가격이 10억원 미만 5억원 이상인 기술용역 평가기준` | 39 | 8.5% |
| `적격심사제-추정가격이 20억원 이상인 시공단계 건설사업관리 기술용역의 평가기준(기술인평가포함)` | 31 | 6.7% |

공고기관은 111개, 수요기관은 154개로 갈린다. 많은 수가 지자체·공공기관이고 조달청 대행 공고도 같은 규칙을 쓴다. 상위 공고기관은 조달청 86건, 한국원자력환경공단 16건, 한국수산자원공단제주본부 15건, 국방과학연구소 14건, 조달청 서울지방조달청 12건이다.

### 2.5 축 변형 실험

표본 3건의 `raw_data` 를 복사해 한 축씩 바꾼 결과다. 원본 공고번호는 `R26BK01705538`, `R26BK01697697`, `R26BK01705102` 이다.

| 변형 | 3건 결과 |
| --- | --- |
| 원본 | LWLT, LWLT, LWLT |
| 낙찰방법명에서 `적격심사` 제거 | `NOT_QUALIFICATION_METHOD` 3건 |
| 세부유형을 `일반용역` 으로 교체 | `RULE_NOT_FOUND` 3건 |
| `sucsfbidMthdAppStd`·`pqEvalYn` 제거 | LWLT 3건 |
| 낙찰방법 코드를 `낙030022` 로 교체 | LWLT 3건 |
| 공고기관을 조달청(1230)으로 교체 | LWLT 3건 |
| 공고기관을 지자체(`Z004979`)로 교체 | LWLT 3건 |

이 실험은 원래 경로의 선택 조건이 이름 문구와 세부유형 두 개뿐이며, 공고기관·수요기관·조달청 대행 여부·낙찰방법 코드·적용 기준 필드는 LWLT 선택 자체를 바꾸지 않는다는 것을 보여준다. 적용 기준 필드는 위 2.1절처럼 최종 규칙을 행안부 별표로 교체할 뿐이다.

---

## 3. 재분류 기술용역의 같은 조건 건수

### 3.1 재분류 분기

재분류 양성 공고는 낙찰방법명이 이미 적격심사 계열이 아니면 이름을 `적격심사제` 로 덮어쓴다([src/app/services/evaluation_rules.py:4601](/src/app/services/evaluation_rules.py:4601)). 그래서 2장의 기술용역 분기를 그대로 타고 LWLT 까지 간다. 그 뒤 재분류 기술용역 전용 분기가 결과를 다시 쓴다.

| 단계 | 내용 | 코드 |
| --- | --- | --- |
| 근거 별표 선택 | 인용 규칙 키가 행안부 기술용역 별표 ID 이면 그 별표로 고정 | [src/app/services/evaluation_rules.py:4644](/src/app/services/evaluation_rules.py:4644), [src/app/services/evaluation_rules.py:3938](/src/app/services/evaluation_rules.py:3938) |
| 적용 기준 보조 | 적용 기준이 행안부 예규면 낙찰방법명·`pqEvalYn` 으로 별표 확정 | [src/app/services/evaluation_rules.py:4647](/src/app/services/evaluation_rules.py:4647) |
| 대행 예외 | 공고기관이 조달청 대행이면 수동 차단을 면제 | [src/app/services/evaluation_rules.py:4650](/src/app/services/evaluation_rules.py:4650) |
| 최종 처리 | 근거 별표가 있으면 교체, 없고 대행도 아니면 `MANUAL_EVALUATION` | [src/app/services/evaluation_rules.py:5212](/src/app/services/evaluation_rules.py:5212) |

즉 재분류 기술용역은 원래 경로의 두 조건을 만족해 LWLT 에 도달한 뒤, **행안부 기술용역 별표 근거 또는 조달청 대행 여부**라는 추가 조건을 통과해야 LWLT 를 유지한다. 이 추가 조건이 원래 경로에는 없는 축이다.

### 3.2 재분류 기술용역 1,738건의 최종 판정

| 최종 결과 | 건수 | 비율 |
| --- | ---: | ---: |
| `SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_02` (인용 키 고정) | 14 | 0.8% |
| `SERVC_LOCAL_MOIS_TECH_20250701_1E_2E` (인용 키 고정) | 10 | 0.6% |
| `NON_PRED_PRICE` (원래 차단 유지) | 5 | 0.3% |
| `MANUAL_EVALUATION` (재분류 기술용역 분기) | 1,709 | 98.3% |
| LWLT 유지 | 0 | 0.0% |
| 합계 | 1,738 | 100.0% |

1,738건 전건이 공고기관 비조달청이고 `sucsfbidMthdAppStd` 가 비어 있다. 그래서 대행 예외(0건)와 적용 기준 보조(0건)는 실제로 발동하지 않았고, 인용 규칙 키가 행안부 기술용역 별표인 24건만 자동 규칙을 얻었다. 나머지 1,709건이 수동 평가로 남는다.

### 3.3 과잉 차단 후보 건수

"같은 조건"을 어디까지 볼지에 따라 답이 달라진다. 그래서 네 가지 기준을 함께 적는다.

| 기준 | 정의 | 건수 |
| --- | --- | ---: |
| A. 코드가 실제로 보는 조건 | 2장의 LWLT 조건(기술용역 + 판별명에 `적격심사` + 선행 차단 없음)만 같다고 볼 때 | **1,709** |
| B. 원문 근거까지 같은 조건 | 원래 LWLT 461건처럼 공고가 기술용역 적격심사 기준을 명시(`sucsfbidMthdAppStd` 비어 있지 않음)한 경우 | **0** |
| C. 공고기관만 같은 조건 | 공고기관 문자열이 원래 LWLT 461건의 공고기관 111개에 들어가는 경우 | **197** |
| D. 최근 공고만 | 공고일 2026-09-01 이후인 경우 | **405** |

A 의 1,709건은 재분류 분기가 없으면 원래 경로에서 전부 LWLT 로 갔을 공고다. 재분류가 이름을 `적격심사제` 로 바꾸면서 2장의 두 조건을 만들었기 때문이다. 반면 B 는 0건이다. 1,709건 전건이 `sucsfbidMthdAppStd` 와 `pqEvalYn` 이 비어 있어, 원래 LWLT 461건이 공통으로 가진 "공고가 기준을 명시했다"는 근거가 없다. C 의 197건은 같은 기관이 원래 경로에서 LWLT 로 간 이력이 있지만, 그 공고들도 자기 공고에는 기준을 명시하지 않았다.

### 3.4 수동 차단 후보의 속성

| 항목 | 값 |
| --- | --- |
| 원래 낙찰방법 코드 | `낙030022` 1,709건 (100%) |
| 공고기관 조달청 대행 | 0건 |
| `sucsfbidMthdAppStd` | 빈 값 1,709건 (100%) |
| `pqEvalYn` | 빈 값 1,709건 (100%) |
| 인용 규칙 키 없음 | 1,664건 |
| 인용 규칙 키 `SERVC_QUAL_POST_20260526_ATTACH_01` | 45건 |
| 공고기관 수 | 220개 |
| 공고일 범위 | 2025-12-16 ~ 2026-12-01 |

공고기관 상위는 충청남도 천안시 102건, 국토교통부 국토지리정보원 69건, 국토교통부 대전지방국토관리청 충주국토관리사무소 67건, 논산국토관리사무소 63건, 경기도 광주시 42건이다. 인용 키가 있는 45건도 조달청 일반용역 별표 ID 이고 행안부 기술용역 별표 ID 가 아니어서 기술용역 고정 근거로 쓰이지 않는다.

---

## 4. 후보 표본 10건 원문 대조

월별로 한 건씩 뽑은 수동 차단 후보 10건의 `raw_data` 원문 필드다. 모두 원래 낙찰방법명이 `제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)` 이고, 재분류 판정은 `qualification` 이다.

| 공고번호 | 공고일 | 공고기관 | 수요기관 | 적용 기준 | P.Q | 인용 규칙 키 | 재분류 후 판정 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `R25BK01232384` | 2025-12-16 | 국토교통부 부산지방국토관리청 대구국토관리사무소 | 같음 | 없음 | 없음 | 없음 | `MANUAL_EVALUATION` |
| `R25BK01255232` | 2026-01-02 | 경기도 양주시 | 같음 | 없음 | 없음 | 없음 | `MANUAL_EVALUATION` |
| `R26BK01308357` | 2026-02-02 | 경상북도 예천군 | 같음 | 없음 | 없음 | 없음 | `MANUAL_EVALUATION` |
| `R26BK01357457` | 2026-03-03 | 국토교통부 대전지방국토관리청 논산국토관리사무소 | 같음 | 없음 | 없음 | 없음 | `MANUAL_EVALUATION` |
| `R26BK01435614` | 2026-04-01 | 부산광역시 부산진구 | 같음 | 없음 | 없음 | 없음 | `MANUAL_EVALUATION` |
| `R26BK01501455` | 2026-05-04 | 충청남도 천안시 | 같음 | 없음 | 없음 | 없음 | `MANUAL_EVALUATION` |
| `R26BK01550820` | 2026-06-01 | 기후에너지환경부 한강유역환경청 | 같음 | 없음 | 없음 | 없음 | `MANUAL_EVALUATION` |
| `R26BK01608271` | 2026-07-01 | 국토교통부 부산지방국토관리청 진주국토관리사무소 | 같음 | 없음 | 없음 | 없음 | `MANUAL_EVALUATION` |
| `R26BK01661114` | 2026-08-03 | 강원특별자치도 강릉시 | 같음 | 없음 | 없음 | 없음 | `MANUAL_EVALUATION` |
| `R26BK01707199` | 2026-09-01 | 기후에너지환경부 원주지방환경청 | 같음 | 없음 | 없음 | 없음 | `MANUAL_EVALUATION` |

대조를 위해 원래 LWLT 표본 3건을 같은 열로 적는다.

| 공고번호 | 공고일 | 공고기관 | 수요기관 | 적용 기준 | P.Q | 인용 규칙 키 | 판정 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `R26BK01705538` | 2026-09-01 | 한국지능정보사회진흥원 | 같음 | 조달청 기술용역 적격심사 세부기준 | N | 없음 | LWLT |
| `R26BK01697697` | 2026-09-01 | 해양수산부 인천지방해양수산청 | 같음 | 조달청 기술용역 적격심사 세부기준 | Y | 없음 | LWLT |
| `R26BK01705102` | 2026-09-01 | 조달청 | 국토교통부 | 조달청 기술용역 적격심사 세부기준 | Y | 없음 | LWLT |

10건 모두 공고 원문에 적용 기준과 P.Q 표시가 없다. 원래 LWLT 집단은 461건 전건이 세 가지 기술용역 기준 가운데 하나를 명시하고 `pqEvalYn` 도 채워져 있다. 따라서 후보 1,709건은 코드가 보는 두 조건은 같지만, 원래 집단을 하나로 묶는 원문 근거는 공유하지 않는다.

---

## 5. 정합 방안과 권장안

| 방안 | 내용 | 현재 적용 건수 | 판단 |
| --- | --- | ---: | --- |
| A. 현행 유지 | 재분류 기술용역은 인용 키·적용 기준·조달청 대행 근거가 없으면 수동 평가로 남긴다. | 1,709 | 권장 |
| B. 원문 근거 한정 자동화 | `sucsfbidMthdAppStd` 가 조달청·지역난방·인천공항 기술용역 기준을 명시하면 LWLT 로 푼다. | 0 | 근거가 쌓이면 재검토. 지금은 효과 없음 |
| C. 인용 키 확장 | 인용 키가 조달청 기술용역 별표 ID 이면 해당 별표로 고정한다. | 0 (기술용역 키) | 기술용역 키가 생기면 재검토. 현재 45건은 일반용역 별표 키 |
| D. 대행 예외 확대 | 조달청 대행이 아니어도 수동 차단을 풀어 LWLT 로 보낸다. | 1,709 | 기각. 근거 없는 추정이 된다 |
| E. 기관 이력 추론 | 같은 기관이 과거 LWLT 로 간 이력이 있으면 LWLT 로 푼다. | 197 | 기각. 같은 기관이 근거 있는 공고와 없는 공고를 함께 낸다 |

권장안은 A 다. 리뷰어가 우려한 과잉 차단은 코드가 실제로 보는 두 조건만 비교하면 1,709건으로 나타나지만, 원래 집단이 공통으로 가진 "공고가 기술용역 기준을 명시했다"는 조건까지 비교하면 0건이다. 1,709건을 일괄로 LWLT 에 보내면 공고가 명시하지 않은 조달청 총괄 규칙(기준비율 0.90)을 적용하게 되고, 실제 기준이 행안부 예규(기준비율 0.88)인 지자체 공고에서 점수가 틀어질 수 있다. 이는 "근거 없는 추정 규칙 금지" 원칙과 충돌한다.

자동화를 늘리려면 B 처럼 공고 원문 필드가 기준을 명시한 경우만 허용하는 좁은 조건이 안전하다. 현재 그 조건을 만족하는 재분류 기술용역은 0건이므로 코드를 바꿔도 즉시 효과가 없다. 인용 키 쪽은 현재 45건이 조달청 일반용역 별표 키(`SERVC_QUAL_POST_20260526_ATTACH_01`)여서 기술용역 별표로 해석할 근거가 없다. 별도 판정이 필요하다.

---

## 6. 위험

| 위험 | 내용 | 대응 |
| --- | --- | --- |
| 데이터 증가 | 공고와 재분류 판정이 계속 쌓여 461·1,738·1,709 같은 수치가 달라진다. | 수치마다 기준일과 재현 명령을 적었다. 재측정은 부록 A 로 한다. |
| 적용 기준 수집 공백 | `sucsfbidMthdAppStd` 가 비어 있는 것이 "기준 없음"인지 "수집 누락"인지 이 문서만으로 확정할 수 없다. | 1,709건의 수동 차단 사유를 근거 부재로 단정하지 않았다. 수집 보강 뒤 B 조건을 다시 재야 한다. |
| 재분류 원장 오판 | 재분류는 판정 규칙 `r3-20261203` 의 결과이고 원문 판정 오류가 그대로 후보에 섞인다. | 후보 10건의 원문 필드를 함께 적었다. 자동 규칙 확대 전 표본 원문 검토가 필요하다. |
| 인용 키 불일치 | 수동 차단 45건의 인용 키가 조달청 일반용역 별표다. 기술용역 근거로 오독하면 안 된다. | 기술용역 별표 ID 와 일반용역 별표 ID 를 분리해 셌다. |
| 표본 수 불일치 | 리뷰 관찰의 약 204건과 현재 전량 461건이 다르다. | 204건은 표본으로 보고, 전량 재현값 461건을 기준으로 삼았다. |
| 기관 축 오해 | 공고기관이 같다는 이유로 자동 해제하면 근거 없는 공고까지 풀린다. | C 197건을 별도로 세고 권장안에서 기각했다. |

---

## 부록 A. 재현 스니펫

다음 명령은 읽기 전용 조회와 판별기 직접 호출만 한다. 출력의 `tech`, `lwlt`, `reclass_manual` 등이 본문 수치와 같아야 한다.

```bash
PYTHONPATH=. uv run python - <<'PY'
from __future__ import annotations

from collections import Counter
from datetime import datetime

from sqlalchemy import select

from src.app.core.db import SessionLocal
from src.app.models.bids import BidAnnouncement
from src.app.models.method_reclass import NoticeMethodReclassification
from src.app.services.evaluation_rules import (
    SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT,
    SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT_PRE_20260526,
    _is_pps_proxy_announcement,
    resolve_evaluation_rule_from_raw_data,
)
from src.app.services.method_reclass_store import MethodReclassification

LWLT = {
    SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT.rule_id,
    SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT_PRE_20260526.rule_id,
}
s = lambda v: str(v or "").strip()

with SessionLocal() as db:
    tech = []
    for bid in db.execute(
        select(BidAnnouncement).where(
            BidAnnouncement.category == "Servc",
            BidAnnouncement.bid_ntce_dt >= datetime(2026, 9, 1),
        )
    ).scalars():
        raw = bid.raw_data if isinstance(bid.raw_data, dict) else {}
        if s(raw.get("srvceDivNm")) == "기술용역":
            tech.append((bid, raw))

    lwlt = []
    app_std = Counter()
    proxy = Counter()
    demand_proxy = Counter()
    same_axis = Counter()
    for bid, raw in tech:
        res = resolve_evaluation_rule_from_raw_data(category="Servc", raw_data=raw)
        if res.rule is not None and res.rule.rule_id in LWLT:
            lwlt.append((bid, raw))
            app_std["".join(s(raw.get("sucsfbidMthdAppStd")).split()) or "EMPTY"] += 1
            proxy["PPS" if _is_pps_proxy_announcement(
                s(raw.get("ntceInsttCd")), s(raw.get("ntceInsttNm"))
            ) else "NON"] += 1
            demand_proxy["PPS" if _is_pps_proxy_announcement(
                s(raw.get("dminsttCd")), s(raw.get("dminsttNm"))
            ) else "NON"] += 1
            same_axis["SAME" if s(raw.get("ntceInsttCd")) == s(raw.get("dminsttCd")) else "DIFF"] += 1

    rows = db.execute(
        select(NoticeMethodReclassification).where(
            NoticeMethodReclassification.category == "Servc"
        )
    ).scalars()
    latest = {}
    for row in rows:
        key = (row.bid_ntce_no, row.bid_ntce_ord)
        if key not in latest or (row.judged_at, row.id) > (latest[key].judged_at, latest[key].id):
            latest[key] = row

    reclass_tech = manual = same_app_std = 0
    orig_inst = {s(raw.get("ntceInsttNm")) for _, raw in lwlt}
    manual_orig_inst = 0
    manual_since = 0
    for row in latest.values():
        if row.verdict != "qualification":
            continue
        bid = db.execute(
            select(BidAnnouncement).where(
                BidAnnouncement.category == "Servc",
                BidAnnouncement.bid_ntce_no == row.bid_ntce_no,
                BidAnnouncement.bid_ntce_ord == row.bid_ntce_ord,
            )
        ).scalars().first()
        if bid is None:
            continue
        raw = bid.raw_data if isinstance(bid.raw_data, dict) else {}
        if s(raw.get("srvceDivNm")) != "기술용역":
            continue
        reclass_tech += 1
        res = resolve_evaluation_rule_from_raw_data(
            category="Servc",
            raw_data=raw,
            method_reclass=MethodReclassification(row.verdict, row.rule_key),
        )
        if res.block_reason_code == "MANUAL_EVALUATION" and "재분류 기술용역" in (
            res.block_reason_message or ""
        ):
            manual += 1
            manual_orig_inst += s(raw.get("ntceInsttNm")) in orig_inst
            manual_since += bid.bid_ntce_dt >= datetime(2026, 9, 1)
            same_app_std += bool("".join(s(raw.get("sucsfbidMthdAppStd")).split()))

print("tech", len(tech))
print("tech_qual_name", sum("적격심사" in s(raw.get("sucsfbidMthdNm")) for _, raw in tech))
print("lwlt", len(lwlt))
print("lwlt_app_std", app_std.most_common())
print("lwlt_proxy", proxy)
print("lwlt_demand_proxy", demand_proxy)
print("lwlt_ann_demand_same", same_axis)
print("reclass_tech", reclass_tech)
print("reclass_manual", manual)
print("reclass_manual_nonempty_app_std", same_app_std)
print("reclass_manual_in_original_inst", manual_orig_inst)
print("reclass_manual_since_20260901", manual_since)
PY
```

확인된 출력은 다음과 같다.

```text
tech 11462
tech_qual_name 3506
lwlt 461
lwlt_app_std [('조달청기술용역적격심사세부기준', 447), ('한국지역난방공사기술용역적격심사세부기준', 8), ('인천국제공항공사기술용역적격심사세부기준', 6)]
lwlt_proxy Counter({'NON': 336, 'PPS': 125})
lwlt_demand_proxy Counter({'NON': 460, 'PPS': 1})
lwlt_ann_demand_same Counter({'SAME': 336, 'DIFF': 125})
reclass_tech 1738
reclass_manual 1709
reclass_manual_nonempty_app_std 0
reclass_manual_in_original_inst 197
reclass_manual_since_20260901 405
```

## 부록 B. 검증 명령

```bash
python3 scripts/validate_agent_rules.py --quiet
python3 scripts/validate_doc_links.py --quiet
```
