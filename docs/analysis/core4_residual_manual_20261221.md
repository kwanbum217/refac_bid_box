# 4개 업종 잔여 16건 수기심사·별표 미확정 재판정

> **작성일**: 2026-12-21
> **대상**: 화면 계산 차단 잔여 16건(조달청 키 수기심사 6건, 지역 키 수기심사 8건, 별표 미확정 2건)
> **기준 코드**: `kwanbum217/core4-residual-manual`

---

## 1. 요약

- 원문(공고문·첨부·기관 기준)을 다시 대조해 6건을 계산 지원으로 바꿨다.
  - 지역 기준으로 잘못 고정된 조달청 키 4건: 강릉시(강원), 아산시 2건(충남), 광주정보문화산업진흥원(전남광주통합특별시)
  - 화물 육상운송 별표를 여객으로 잘못 교정한 2건: 주식회사 에스알
- 나머지 10건은 원문 기준과 공고 하한율이 충돌하거나 적용 기준 자체가 수기심사여서 차단을 유지했다. 이 가운데 인천테크노파크 1건은 공고문이 관리규정외 수기심사를 명시하므로 `수기심사 확정`으로 기록한다.
- 같은 재분류 경로의 조달청 키 판정 1,124건을 변경 전후로 비교해 위 6건만 바뀌고 다른 공고는 바뀌지 않았음을 확인했다.

---

## 2. 막힌 코드 경로

| 경로 | 위치 | 역할 |
| --- | --- | --- |
| 수기심사 고정 분기 | `src/app/services/evaluation_rules.py:5423`, `:5473` | `MANUAL_EVAL_RECLASS_PIN_ENABLED` 와 `notice_method_reclassifications.rule_key` 로 조달청·지역 별표를 고정 |
| 하한율 충돌 차단 | `src/app/services/evaluation_rules.py:3773`, `:6206` | 고정한 별표의 기준 하한율과 공고 `sucsfbidLwltRate` 가 다르면 `MANUAL_EVALUATION` |
| 화물→여객 교정 | `src/app/services/evaluation_rules.py:3062`, `:5540` | 조달분류 `도로여객운송서비스` 를 근거로 화물 낙찰방법명을 여객으로 교정해 고시금액 미만 별표를 찾지 못하게 함 |
| 화면 차단 연결 | `src/app/services/bid_queries.py:768` | `qualification_calculation_block` 이 판별 결과를 화면 차단 코드로 사용 |

---

## 3. 16건 재판정 표

원문 인용 줄 번호는 `.orca/evidence/core4_residual_manual_20261221/texts/<공고번호>_<차수>.tsv` 의 줄 번호다. 이 파일은 공유 텍스트 저장소(`data/text_store`) 원문을 공고별로 옮긴 것이다.

| # | 공고번호-차수 | 기관 | 적재 키 | 원문 근거 | 원문 기준 대조 | 판정 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `R26BK01912794-000` | 강원특별자치도 강릉시 | `SERVC_QUAL_POST_20260526_ATTACH_01` | `texts/R26BK01912794_000.tsv:44` "「강원특별자치도 일반용역 적격심사 세부기준」(강원특별자치도 예규 제832호) <별표1> 3. 추정가격 5억원 미만 2억원 이상인 일반용역(단순노무에 의한 용역) ... 낙찰하한율(87.745%) ... 종합평점이 95점 이상"; `data/sources/qualification/files/gwd/0ab5d0ce1041_elis_gwd_main.txt:276`(단순노무 95점), `data/sources/qualification/files/gwd/6db5320aba06_tbl1_gwd.txt:673-678`(별표1 단순노무 입찰가격 산식) | 공고 하한율 87.745%·통과 95점이 `SERVC_LOCAL_GANGWON_20230611_SIMPLE_LABOR` 와 일치 | 계산 지원(강원 단순노무) |
| 2 | `R26BK01882342-000` | 충청남도 아산시 | `SERVC_QUAL_POST_20260526_ATTACH_01` | `texts/R26BK01882342_000.tsv:3` "예정가격 대비 입찰가격 87.995% 이상 ... 「충청남도 일반용역 적격심사 세부기준」(공고 제2026-1235호) [별표1] 시설 분야 용역, 추정가격 5억원 이상 ... 종합평점이 85점 이상"; `docs/analysis/core4_src_gn_cn_20261212.md:140-144`, `:167-169` | 공고 하한율 87.995%·통과 85점이 `SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01` 과 일치 | 계산 지원(충남 시설분야) |
| 3 | `R26BK01882357-000` | 충청남도 아산시 | `SERVC_QUAL_POST_20260526_ATTACH_01` | `texts/R26BK01882357_000.tsv:3` 동일 문구 "[별표1] 시설 분야 용역, 추정가격 5억원 이상 ... 종합평점이 85점 이상"; `docs/analysis/core4_src_gn_cn_20261212.md:140-144`, `:167-169` | 공고 하한율 87.995%·통과 85점이 같은 충남 시설분야 별표와 일치 | 계산 지원(충남 시설분야) |
| 4 | `R26BK01831549-000` | 재단법인 광주정보.문화산업진흥원 | `SERVC_QUAL_POST_20260526_ATTACH_01` | `docs/analysis/core4_src4_20261213.md:17`, `:135`; `data/sources/qualification/files/gj_music/efeb10664937_gonggo.txt:15`, `:35` "전남광주통합특별시 일반용역 적격심사 세부지침 [별표 1-1] 청소, 시설물경비, 시설물관리용역 ... 5억원미만 2억원이상", `:46` "낙찰하한율(87.745%) 이상 ... 종합평점이 95점 이상"; `data/sources/qualification/files/jn_gj/691aaba3f21b_jngj_att001.txt:259-269`(별표1 기타 단순노무 입찰가격 평점산식·87.745%) | 공고 하한율 87.745%·통과 95점이 `SERVC_LOCAL_JNGJ_20260716_ATTACH_01` 과 일치 | 계산 지원(전남광주 시설분야) |
| 5 | `R26BK01341524-000` | (사)벤처기업협회 | `SERVC_QUAL_POST_20260526_ATTACH_19` | `texts/R26BK01341524_000.tsv:48` "조달청 일반용역 적격심사 세부기준(조달청공고 제2025-257호, 2025.6.26.)", `:50` "[별표9] '수요기관 지정형 적격심사' 적용", `:186` "[별지 3] 수요기관 지정형 ... 입찰가격 60점" | 공고 API 하한율 87.995%가 2025-257호 별표9 기준 하한율(`PRE_20250901_ATTACH_17` 84.245%)과 불일치 | 차단 유지(원문 기준·하한율 충돌) |
| 6 | `R26BK01367637-000` | (사)벤처기업협회 | `SERVC_QUAL_POST_20260526_ATTACH_19` | `texts/R26BK01367637_000.tsv:48`, `:50` "조달청 일반용역 적격심사 세부기준(조달청공고 제2025-257호, 2025.6.26.)", "[별표9] 수요기관 지정형 적격심사 적용"; `docs/analysis/core4_annex9_printed_20261214.md:95`, `:102-105`(별표9 배점한도·평점계수 미확정, 공고 API 하한율 사용) | 공고 API 하한율 87.995%가 2025-257호 별표9 기준 하한율과 불일치 | 차단 유지(원문 기준·하한율 충돌) |
| 7 | `R26BK01344845-000` | 주식회사 에스알 | `SERVC_QUAL_POST_20260526_ATTACH_10` | `texts/R26BK01344845_000.tsv:65` "예정가격의 84.245%이상 ... 종합평점이 85점 이상", `:66` "조달청 일반용역적격심사 세부기준 제5조 제1항 제5호([별표 5의2] 화물 육상운송용역 적격심사 ... 추정가격 고시금액 이하, 배점한도 추정가격 5억원 미만)"; `docs/analysis/core4_edition_20261213.md:101` | 공고 하한율 84.245%·통과 85점이 `SERVC_QUAL_PRE_20250901_ATTACH_10`(화물 고시금액 미만)과 일치 | 계산 지원(화물 별표5의2) |
| 8 | `R26BK01372328-000` | 주식회사 에스알 | `SERVC_QUAL_POST_20260526_ATTACH_10` | `texts/R26BK01372328_000.tsv:65-66` "84.245%이상 ... 종합평점 85점 이상 ... [별표 5의2] 화물 육상운송용역 적격심사 ... 고시금액 이하"; `docs/analysis/core4_edition_20261213.md:101` | 동일 문구·동일 값 일치 | 계산 지원(화물 별표5의2) |
| 9 | `R26BK01908279-000` | ㈜엑스코 | `SERVC_LOCAL_DAEGU_20260511_ATTACH_01` | `docs/analysis/core4_local_key_manual_block_20261221.md:40` "낙찰하한율(89.995%) ... 종합평점이 85점 이상", 자체 기준 첨부 | 공고 89.995%·85점이 대구 단순노무 87.745%·95점과 불일치 | 차단 유지 |
| 10 | `R26BK01916637-000` | 경상북도 경주시 시립도서관 | `SERVC_LOCAL_GB_20260108_ATTACH_01` | `docs/analysis/core4_local_key_manual_block_20261221.md:41` "낙찰하한율(86.745%) ... 경상북도 일반용역 등 적격심사 세부기준 ... 종합평점 95점 이상" | 86.745%가 경북 현행 판본 행(87.745% 등)과 불일치 | 차단 유지 |
| 11 | `R26BK01851765-000` | 인천광역시 연수구 시설안전관리공단 | `SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR` | `docs/analysis/core4_local_key_manual_block_20261221.md:49` "인천광역시 예규 제488호 ... 낙찰하한율 89.995% ... 95점 이상" | 인천 예규 488호 단순노무 87.745%와 불일치 | 차단 유지 |
| 12 | `R26BK01851771-000` | 인천광역시 연수구 시설안전관리공단 | `SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR` | `docs/analysis/core4_local_key_manual_block_20261221.md:50` 동일 문구 | 동일 불일치 | 차단 유지 |
| 13 | `R26BK01592990-001` | 인천테크노파크 | `SERVC_LOCAL_INCHEON_20251224_ATTACH_01` | `docs/analysis/core4_local_key_manual_block_20261221.md:53` "관리규정외 수기심사로 진행되며, 기초금액 기준으로 평가 ... 단순노무용역 적용의 '88.25% 이상 투찰 시 25점 부여'는 적용하지 않습니다" | 공고문이 관리규정외 수기심사를 명시하고 자체 기준을 첨부 | 수기심사 확정 |
| 14 | `R26BK01780875-000` | 과천시체육회 | `SERVC_LOCAL_GG_20250808_ATTACH_1_1` | `docs/analysis/core4_local_key_manual_block_20261221.md:54` "(조달청 기준) 낙찰하한율(89.995%) ... 경기도 일반용역 적격심사 세부기준 [별표 1-1] 단순노무 ... 95점 이상" | 경기 별표 1-1 87.995%와 불일치 | 차단 유지 |
| 15 | `R26BK01525592-000` | 경기도농수산진흥원 | `SERVC_LOCAL_GG_20250808_ATTACH_1_1` | `docs/analysis/core4_local_key_manual_block_20261221.md:57` "기타 일반 용역 적격심사 세부기준 ... 95점 이상 ... (경기도 단순노무 용역 적격심사 세부기준에 따라 심사)" | 원문이 기타 일반과 단순노무를 함께 인용하고 87.745%는 일반 2억원 미만 행 값(단순노무 87.995%) | 차단 유지 |
| 16 | `R26BK01282333-000` | 서울주택도시개발공사 | `SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR` | `docs/analysis/core4_local_key_manual_block_20261221.md:59` "서울특별시 일반용역 적격심사 세부기준(2024.8.12. 시행) ... 낙찰하한율(86.745%) ... 95점 이상" | 서울 단순노무 산식 하한율 87.745%와 불일치(86.745%는 일반용역 행 값) | 차단 유지 |

---

## 4. 코드 변경

- `src/app/services/evaluation_rules.py`
  - `resolve_evaluation_rule_from_raw_data` 가 `MethodReclassification.quote` 를 `resolve_evaluation_rule` 로 전달해 원문 인용의 세부유형 신호를 잃지 않게 했다.
  - `_infer_local_sido_name`·`_local_reclass_service_type_hint`·`_local_rule_for_pps_reclass_fallback` 추가: 조달청 키로 고정한 수기심사 공고의 하한율이 충돌할 때, 수요기관 시·도와 원문 세부유형(`단순노무`/`시설분야`/`시설물`)이 정확히 하나의 유효 지역 규칙과 일치하면 그 지역 규칙으로 바꾼다.
  - `_is_freight_annex_reclass_key` 추가 및 여객 교정 우회: 재분류 판정이 화물 별표(`ATTACH_10`/`ATTACH_11`)를 명시하면 조달분류에 따른 화물→여객 교정을 적용하지 않는다.
- `tests/test_core4_residual_manual_20261221.py`: 전환 6건과 벤처 2건 차단 유지 회귀 시험 5개.

---

## 5. 검증

- `uv run pytest tests/test_core4_residual_manual_20261221.py tests/test_core4_local_key_manual_block_20261221.py tests/test_manual_eval_reclass_pin_20261207.py tests/test_core4_annex9_printed_20261214.py tests/test_method_cross_check_20261107.py -q` → 64 passed.
- `scripts/judge_snapshot_diff.py` 로 main 스냅숏과 브랜치 스냅숏(Servc 12개월, 28,266건)을 비교한 결과 변경 0건이다. 이 도구는 `method_reclass` 고정 경로를 넘기지 않으므로 기존 문서(`docs/analysis/core4_local_key_manual_block_20261221.md:82`)와 같은 이유로 0건이 정상이다.
- 같은 재분류 경로 1,124건(`rule_version='r20-20261220'`·`SERVC_QUAL_%` 키)을 별도 측정(`.orca/evidence/core4_residual_manual_20261221/measure_reclass_diff.py`)으로 비교한 결과, 변경된 공고는 위 6건뿐이다.
