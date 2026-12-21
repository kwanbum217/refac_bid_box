# CURRENT_STATE 6.1 E 26건 기관 기준 등록 실태 대조 (2026-12-21)

> **작성일**: 2026-12-21
> **작업**: task_ee81404acf1a (current_state_e26_audit_20261221)
> **범위**: `docs/context/CURRENT_STATE.md:134` 의 "4개 업종 기관 기준 E 26건 중 10건 미등록(2026-12-13)" 문장과 2026-12-21 `main` 상태 대조
> **입력**: SRC3 조사표 [`core4_inst_b_job_20261212.md`](core4_inst_b_job_20261212.md) 3절 E(`core4_inst_b_job_20261212.tsv` `section=E` 26행), 읽기 전용 DB `notice_method_reclassifications`, 레지스트리 모듈
> **증거**: [`.orca/evidence/e26_r20_judgments_20261221.json`](../../.orca/evidence/e26_r20_judgments_20261221.json), [`.orca/evidence/current_state_e26_audit_20261221.json`](../../.orca/evidence/current_state_e26_audit_20261221.json)
> **코드 변경**: 없음 (문서 대조 전용)

---

## 1. 결론

- **종전 문장은 현재 `main` 과 다릅니다.** 26건 전부 `qualification` 판정이고, `r20-20261220` 판정 테이블에서 **22건이 `rule_key` 를 가지며 미등록은 4건**입니다.
- 2026-12-13 조사 당시 10건 미등록(주택관리공단 4, 서울시 기준 3, 여수 2, 부산 1)은 이후 6건이 회복됐습니다.
  - 주택관리공단 4건: 2026-12-15 커밋 `6b9c8a4e` 로 최고점자 선정형 순위별 고정점수 규칙 `SERVC_INST_KOHOM_20240411_RANK`(A안) 등록.
  - 서울시 기준 2건(서울주택도시개발공사, 서울에이아이재단): 2026-12-13 시·도 기준명·인쇄 하한율 기반 별표 행 판정 보강(커밋 `204dc979`·`17078550`·`b1f4098b`)으로 `SERVC_LOCAL_SEOUL_20240812_ATTACH_01` 키 회복.
- **남은 미등록 4건은 등록 규칙이 없어서가 아니라 업종 오분류로 4개 업종 모집단 밖입니다.** 문래청소년수련관 1(급식 납품, `청소년`⊃`청소`), 부산문화회관 1(공연 항공권 대행, `청소년`⊃`청소`), 여수시도시관리공단 2(청소차량 CNG 내압용기 교체, `청소차` 잡음) 모두 현재 `title_has_industry_work` 가 `False` 입니다.
- 공항공사 지침 제777호 시설분야 규칙(`SERVC_INST_KAC_20260302_FACILITY`, 2026-12-14 커밋 `4cd1659e`)은 E 26건이 아니라 SRC3 B 계열 공고 `R26BK01392260_000` 대상이므로 E 26건 건수에 영향이 없습니다.
- r14(2026-12-04)~r20(2026-12-20) 판정 규칙 승격은 판정 테이블 버전을 `r20-20261220`(23,745행)으로 올렸지만, 남은 4건에는 원문 근거가 없어 키를 만들지 않았습니다.

---

## 2. 대조 방법

| 구분 | 위치·질의 | 확인 내용 |
| --- | --- | --- |
| SRC3 26건 정의 | `docs/analysis/core4_inst_b_job_20261212.md` 3절, `core4_inst_b_job_20261212.tsv` `section=E` | 공고번호·기관·업종·공고 첨부 원문 경로(26행) |
| 정량평가 레지스트리 | `src/app/services/evaluation_rules_institution.py`, `src/app/services/evaluation_rules_local.py` | 규칙 `rule_id` 와 등록 모듈·행 |
| 정량 배점표 | `src/app/services/evaluation_quant_institution.py`, `quant_score_table_for_rule` (`evaluation_rules.py:7134`) | 기관 정량평가 배점표 유무와 `quant_basis` |
| 판정 규칙 | `src/app/services/method_reclass_rules.py:94` `RULE_VERSION = "r20-20261220"`, `notice_method_reclassifications` 읽기 전용 SELECT | `verdict`·`rule_key`·기준명·통과점수 |
| 업종 판정 | `src/rag/industry_terms.py` `title_has_industry_work` | 4건이 4개 업종 잡음 규칙에 걸리는지 |
| 12-13 이후 변화 | `git log -S` 로 각 규칙·공고번호 도입 커밋 확인 | 등록 시점과 커밋 |

---

## 3. 26건 전수 등록 현황 (r20-20261220 기준)

정량 배점표 열의 "없음"은 `quant_basis=AGENCY_DOCUMENT_NOT_LOADED` 로 정량점수 직접 입력 경로를 탄다는 뜻입니다. "있음"은 `INSTITUTION_QUANT_SCORE_TABLES` 에 배점표가 등록되어 있다는 뜻입니다.

| # | 공고번호_차수 | 기관(업종) | 정량평가 레지스트리 규칙 | 정량 배점표 | r20 판정 rule_key | 기관 기준 파일 근거 경로 |
| ---: | --- | --- | --- | :---: | --- | --- |
| 1 | R26BK01407735_000 | 대구교통공사(위생관리) | `SERVC_INST_DTC_20241025_GENERAL` (`evaluation_rules_institution.py:4130`) | 없음 | `SERVC_INST_DTC_20241025_GENERAL` | `data/sources/qualification/files/daegu_transit/e21c14e7e04e_일반용역 적격심사 세부기준(20241025, 개정전문).hwpx.txt`; `docs/analysis/core4_inst_b_job_20261212.md` 3.1·3.3 |
| 2 | R26BK01408034_000 | 대구교통공사(위생관리) | `SERVC_INST_DTC_20241025_GENERAL` (`:4130`) | 없음 | `SERVC_INST_DTC_20241025_GENERAL` | 같은 1행 경로 (`e21c14e7e04e...hwpx.txt`); `core4_inst_b_job_20261212.md` 3.1·3.3 |
| 3 | R26BK01676453_000 | 대구교통공사(위생관리) | `SERVC_INST_DTC_20241025_GENERAL` (`:4130`) | 없음 | `SERVC_INST_DTC_20241025_GENERAL` | `data/sources/qualification/files/daegu_transit/804e0e7f6194_일반용역 적격심사 세부기준(20241025 개정전문).hwpx.txt`; `core4_inst_b_job_20261212.md` 3.1·3.3 |
| 4 | R26BK01428644_000 | 서울주택도시개발공사(파견) | `SERVC_LOCAL_SEOUL_20240812_ATTACH_01` (`evaluation_rules_local.py:2626`) | 없음 | `SERVC_LOCAL_SEOUL_20240812_ATTACH_01` | `data/sources/qualification/files/sh/41f3a45312ab_입찰공고문(SH 전자공고 제2026-0079호)-검토.pdf.txt`; `docs/analysis/servc_formula_recover_c_20261005.md:76-103` |
| 5 | R25BK01207466_000 | 재단법인서울에이아이재단(파견) | `SERVC_LOCAL_SEOUL_20240812_ATTACH_01` (`evaluation_rules_local.py:2626`) | 없음 | `SERVC_LOCAL_SEOUL_20240812_ATTACH_01` | `data/sources/qualification/files/seoul_ai_foundation/6b1a3a9dd038_입찰공고문.hwp.txt`; `docs/analysis/servc_formula_recover_c_20261005.md:76-103` |
| 6 | R26BK01296498_000 | 서울시립문래청소년수련관(위생관리) | 없음 (서울 규칙은 있으나 시행일·별표 미지목) | 없음 | 없음(NULL) | `data/sources/qualification/files/mullae_youth/37ca3328d556_2026년 문래청소년센터 유아스포츠단 급식 납품 입찰공고문.hwp.txt`; `core4_inst_b_job_20261212.md` 3.3 |
| 7 | R26BK01857655_000 | 재단법인 대구 애락원(경비) | `SERVC_INST_AERAKWON_20261126_SIMPLE_LABOR` (`evaluation_rules_institution.py:4315`) | 없음 | `SERVC_INST_AERAKWON_20261126_SIMPLE_LABOR` | `data/sources/qualification/files/daegu_aerakwon/32e718251b9e_애락원 단순노무용역 적격심사 세부기준.hwp.txt`; `core4_inst_b_job_20261212.md` 3.1·3.2·3.3 |
| 8 | R25BK01209772_000 | 안산도시개발(주)(위생관리) | `SERVC_INST_ANSAN_20240206_GENERAL` (`evaluation_rules_institution.py:4174`) | 없음 | `SERVC_INST_ANSAN_20240206_GENERAL` | `data/sources/qualification/files/ansan_urban/3709ed4762bc_6. 일반용역 적격심사 세부기준(안산도시개발).hwp.txt`; `core4_inst_b_job_20261212.md` 3.1·3.3 |
| 9 | R26BK01307060_000 | 안산도시개발(주)(경비) | `SERVC_INST_ANSAN_20240206_GENERAL` (`:4174`) | 없음 | `SERVC_INST_ANSAN_20240206_GENERAL` | 같은 8행 경로 (`3709ed4762bc...hwp.txt`); `core4_inst_b_job_20261212.md` 3.1·3.3 |
| 10 | R26BK01374759_000 | 안산도시개발(주)(파견) | `SERVC_INST_ANSAN_20240206_GENERAL` (`:4174`) | 없음 | `SERVC_INST_ANSAN_20240206_GENERAL` | 같은 8행 경로 (`3709ed4762bc...hwp.txt`); `core4_inst_b_job_20261212.md` 3.1·3.3 |
| 11 | R26BK01772183_000 | 안산도시개발(주)(파견) | `SERVC_INST_ANSAN_20240206_GENERAL` (`:4174`) | 없음 | `SERVC_INST_ANSAN_20240206_GENERAL` | 같은 8행 경로 (`3709ed4762bc...hwp.txt`); `core4_inst_b_job_20261212.md` 3.1·3.3 |
| 12 | R26BK01860064_000 | 안산도시개발(주)(위생관리) | `SERVC_INST_ANSAN_20240206_GENERAL` (`:4174`) | 없음 | `SERVC_INST_ANSAN_20240206_GENERAL` | 같은 8행 경로 (`3709ed4762bc...hwp.txt`); `core4_inst_b_job_20261212.md` 3.1·3.3 |
| 13 | R26BK01404300_000 | 인천공항시설관리 주식회사(위생관리) | `SERVC_INST_IIAFM_20250901_OTHER` (`evaluation_rules_institution.py:3483`) | 있음 (`INSTITUTION_QUANT_SCORE_TABLES`, `evaluation_quant_institution.py`) | `SERVC_INST_IIAFM_20250901_OTHER` | `data/sources/qualification/files/airport_fc/653cb5898f84_1.입찰공고문(원본).pdf.txt`; `docs/analysis/servc_formula_userfiles_agency_20261004.md:9` |
| 14 | R26BK01495721_000 | 인천공항시설관리 주식회사(위생관리) | `SERVC_INST_IIAFM_20250901_INSURANCE` (`evaluation_rules_institution.py:3379`) | 있음 (`INSTITUTION_QUANT_SCORE_TABLES`) | `SERVC_INST_IIAFM_20250901_INSURANCE` | `data/sources/qualification/files/airport_fc/0f2d302b7208_1.입찰공고문.pdf.txt`; `docs/analysis/servc_formula_userfiles_agency_20261004.md:9` |
| 15 | R26BK01599260_000 | 재단법인부산문화회관(위생관리) | 없음 (부산 규칙은 있으나 별표·금액구간 미지목) | 없음 | 없음(NULL) | `data/sources/qualification/files/busan_culture/e9e432402d6e_[개정전문]부산광역시 일반용역 적격심사 세부기준.hwpx.txt`; `core4_inst_b_job_20261212.md` 3.3 |
| 16 | R26BK01270427_000 | 우면산인프라웨이주식회사(위생관리) | `SERVC_INST_WOOMYEONSAN_20260113_FACILITY` (`evaluation_rules_institution.py:4359`) | 없음 | `SERVC_INST_WOOMYEONSAN_20260113_FACILITY` | `data/sources/qualification/files/woomyeonsan/4f81440c1652_적격심사 세부평가기준_우면산인프라웨이(주).hwp.txt`; `core4_inst_b_job_20261212.md` 3.1·3.2·3.3 |
| 17 | R26BK01294956_000 | 주택관리공단(주)(경비) | `SERVC_INST_KOHOM_20240411_RANK` (`evaluation_rules_institution.py:4958`·`:4971`) | 없음 (순위별 가격 고정점수, `price_rank_scores`) | `SERVC_INST_KOHOM_20240411_RANK` | `data/sources/qualification/files/housing_mgmt/a54cd92a597e_2군단 군 숙소 청소·경비 용역 계약서 및 지침서.hwp.txt`; `docs/analysis/core4_housing_rank_rule_20261214.md`, `core4_inst_source_20261214.md` 3.1·3.2 |
| 18 | R26BK01295535_000 | 주택관리공단(주)(위생관리) | `SERVC_INST_KOHOM_20240411_RANK` (`:4958`·`:4971`) | 없음 (`price_rank_scores`) | `SERVC_INST_KOHOM_20240411_RANK` | `data/sources/qualification/files/housing_mgmt/cb0e20ed2976_2026년 3군단 청소용역 입찰공고.hwp.txt`; `core4_housing_rank_rule_20261214.md`, `core4_inst_source_20261214.md` 3.1·3.2 |
| 19 | R26BK01812667_000 | 주택관리공단(주) 부산울산지사(경비) | `SERVC_INST_KOHOM_20240411_RANK` (`:4958`·`:4971`) | 없음 (`price_rank_scores`) | `SERVC_INST_KOHOM_20240411_RANK` | `data/sources/qualification/files/housing_mgmt/8cd53eebb8dd_01. 2027년 경비용역 입찰공고(종갓집공공실버주택 외 1개 단지).hwp.txt`; `core4_housing_rank_rule_20261214.md`, `core4_inst_source_20261214.md` 3.1·3.2 |
| 20 | R26BK01812865_000 | 주택관리공단(주) 부산울산지사(위생관리) | `SERVC_INST_KOHOM_20240411_RANK` (`:4958`·`:4971`) | 없음 (`price_rank_scores`) | `SERVC_INST_KOHOM_20240411_RANK` | `data/sources/qualification/files/housing_mgmt/a1685a3c053c_01. 2027년 청소용역 입찰공고(종갓집공공실버주택 외 1개 단지).hwp.txt`; `core4_housing_rank_rule_20261214.md`, `core4_inst_source_20261214.md` 3.1·3.2 |
| 21 | R26BK01509296_000 | 한국마사회(파견) | `SERVC_INST_KRA_20220801_FACILITY` (`evaluation_rules_institution.py:4220`) | 없음 | `SERVC_INST_KRA_20220801_FACILITY` | `data/sources/qualification/files/kma/9235d7d1f309_일반용역적격심사세부기준.hwp.txt`; `core4_inst_b_job_20261212.md` 3.1·3.3 |
| 22 | R26BK01819294_000 | 한국부동산원(파견) | `SERVC_INST_REB_20260813_CLEANING_SECURITY` (`evaluation_rules_institution.py:4266`) | 없음 | `SERVC_INST_REB_20260813_CLEANING_SECURITY` | `data/sources/qualification/files/reb/b756bff0331d_첨부서류.zip.txt`; `core4_inst_b_job_20261212.md` 3.1·3.2·3.3 |
| 23 | R26BK01521921_000 | 한국석유공사(위생관리) | `SERVC_INST_KNOC_20190930_FACILITY` (`evaluation_rules_institution.py:2571`) | 있음 (`INSTITUTION_QUANT_SCORE_TABLES`) | `SERVC_INST_KNOC_20190930_FACILITY` | `data/sources/qualification/files/knoc/8aaa4d98faf6_별첨3.용역 적격심사 세부기준.hwp.txt`; `docs/analysis/servc_formula_recover_a_20261005.md:5` |
| 24 | R26BK01546482_000 | 한국석유공사(위생관리) | `SERVC_INST_KNOC_20190930_FACILITY` (`:2571`) | 있음 (`INSTITUTION_QUANT_SCORE_TABLES`) | `SERVC_INST_KNOC_20190930_FACILITY` | `data/sources/qualification/files/knoc/8aaa4d98faf6_별첨3.용역 적격심사 세부기준.hwp.txt`; `servc_formula_recover_a_20261005.md:5` |
| 25 | R26BK01813161_000 | 여수시도시관리공단(위생관리) | 없음 (행안부 예규 제373호 기술·학술연구용역 규칙 미등록) | 없음 | 없음(NULL) | `data/sources/qualification/files/yeosu_facility/0260a18bca28_(붙임1)입찰공고문_청소차량 CNG 내압용기 교체 용역.pdf.txt`; `core4_inst_b_job_20261212.md` 3.3 |
| 26 | R26BK01829347_000 | 여수시도시관리공단(위생관리) | 없음 (행안부 예규 제373호 기술·학술연구용역 규칙 미등록) | 없음 | 없음(NULL) | `data/sources/qualification/files/yeosu_facility/47066a4149ba_(붙임1) 입찰 재공고문_청소차량 CNG 내압용기 교체 용역.pdf.txt`; `core4_inst_b_job_20261212.md` 3.3 |

---

## 4. 미등록 4건 사유

| 공고번호_차수 | 기관 | 현 r20 판정 기준·인용 | 키가 없는 원인 | 업종 판정 | 근거 경로 |
| --- | --- | --- | --- | --- | --- |
| R26BK01296498_000 | 서울시립문래청소년수련관 | 서울시 일반용역 적격심사 세부기준 기준명만 인용(시행일 미기재), 통과점수 95·하한율 87.745% | 서울 2024-08-12 판 규칙은 레지스트리에 있으나 공고문이 시행일·별표를 지목하지 않아 판본·행을 고를 수 없음 | 업종 오분류: 급식 납품(`식품제조·가공업/1399`, `식품접객업(위탁급식영업)/1450`). `청소년`→`청소` 부분 문자열 | `docs/analysis/core4_inst_b_job_20261212.md` 3.3; `docs/analysis/core4_inst_e3_20261213.md` 4절; `docs/analysis/core4_industry_misclass_20261213.tsv` 4행; `src/rag/industry_terms.py:91` |
| R26BK01599260_000 | 재단법인부산문화회관 | 부산광역시 일반용역 적격심사 세부기준 제3조 평가기준(공고 제2025-1981호), 통과점수 95·하한율 87.745% | 부산 2025-06-26 판 규칙(`SERVC_LOCAL_BUSAN_20250626_ATTACH_01`, `evaluation_rules_local.py:2661`)은 있으나 공고문이 별표·금액구간을 지목하지 않았고 r20 판정은 행안부 기준 제38조로 귀속 | 업종 오분류: 공연 교류 항공권·부대업무 대행(`종합여행업/1261`, `국내외여행업/1262`). `청소년`→`청소` 부분 문자열 | `docs/analysis/core4_inst_e3_20261213.md` 4절; `docs/analysis/core4_industry_misclass_20261213.tsv` 2행; `docs/analysis/core4_inst_b_job_20261212.md` 3.3 |
| R26BK01813161_000 | 여수시도시관리공단 | 행정안전부 예규 제373호(2026-07-01 시행) 제2장의2 기술·학술연구용역 적격심사 세부기준 [별표2] 4, 통과점수 95·하한율 87.745% | 레지스트리에 행안부 예규 제373호 기술·학술연구용역 평가규칙(`rule_key`)이 없음. `evaluation_flat_zones.py:758-762` 의 평탄 구간 근거와 `band_regime_classifier.py:35` `MOIS_TECH` 표지 분류만 존재 | 업종 오분류: 청소차량 9대 CNG 내압용기 36개 교체(`자동차관리사업(자동차종합정비업)/5815`, `기계설비가스공사업/6202`). `청소차` 잡음(노면청소차량 운행·청소용역 문맥 없음) | `docs/analysis/core4_inst_e3_20261213.md` 4절; `docs/analysis/core4_industry_misclass_20261213.tsv` 12행; `docs/analysis/core4_inst_b_job_20261212.md` 3.3; `src/rag/industry_terms.py:53`·`:71` |
| R26BK01829347_000 | 여수시도시관리공단 | 위와 같음(2026-11-05 공고의 재공고) | 위와 같음 | 위와 같음 | `docs/analysis/core4_inst_e3_20261213.md` 4절; `docs/analysis/core4_industry_misclass_20261213.tsv` 13행; `docs/analysis/core4_inst_b_job_20261212.md` 3.3 |

- 4건 모두 `src/rag/industry_terms.py` `title_has_industry_work(공고명, "위생관리")` 가 `False` 로, 2026-12-21 현재 4개 업종 모집단 밖입니다.
- 따라서 4건은 레지스트리 등록 대상이 아니며, 업종 범위가 넓어지지 않는 한 추가 등록하지 않습니다.

---

## 5. 2026-12-13 이후 변화와 종전 문장 대조

| 시점 | 커밋·문서 | 변화 | E 26건 영향 |
| --- | --- | --- | --- |
| 2026-12-12 | `core4_inst_b_job_20261212.md` / `.tsv` (SRC3) | E 26건 조사, `current_rule_key` 26건 모두 공백 | 26건 키 없음 상태의 원자료 |
| 2026-12-13 | `docs/context/CURRENT_STATE.md:134` 종전 문장 | 16건 등록·10건 미등록으로 기록 | 주택관리공단 4, 서울시 기준 3, 여수 2, 부산 1 미등록 |
| 2026-12-13 | `204dc979`·`17078550`·`b1f4098b` | 기준명만 인용한 공고의 시·도 별표 행 판정, 공고 인쇄 하한율로 행 선택 | 서울시 기준 2건(`R26BK01428644`, `R25BK01207466`) `SERVC_LOCAL_SEOUL_20240812_ATTACH_01` 키 회복 |
| 2026-12-13 | `b07e01ae`·`3d49eab5` | 기관 규칙 6곳 등록(대구교통공사·안산도시개발·한국마사회·한국부동산원·대구애락원·우면산인프라웨이) | 종전 16건에 포함된 12건 |
| 2026-12-14 | `4cd1659e`, `core4_kac_777_rule_20261214.md` | 한국공항공사 지침 제777호 시설분야 5억원 미만 `SERVC_INST_KAC_20260302_FACILITY` 등록 | E 26건 밖(SRC3 B 계열 `R26BK01392260_000`) |
| 2026-12-14~15 | `6b9c8a4e`, `core4_housing_rank_rule_20261214.md` | 주택관리공단 최고점자 선정형 `SERVC_INST_KOHOM_20240411_RANK`(A안) 등록 | 주택관리공단 4건 키 회복 |
| 2026-12-20 | `50a9f7ee` | 판정 규칙 버전 `r20-20261220` 승격(섀도 23,745행) | 26건 재적재 결과 22건 키 있음·4건 키 없음 |
| 2026-12-20 | `b174dec0`, `core4_remain14_20261220.md` | 업종 잡음 규칙 보강(`청소차` 문맥 예외 등) | 미등록 4건의 업종 오분류 판정 근거 |

종전 문장과 현재 상태의 차이:

| 항목 | 종전 문장 (2026-12-13) | 현재 `main` (2026-12-21) |
| --- | --- | --- |
| 미등록 건수 | 10건 | 4건 |
| 주택관리공단 4건 | 통과점수 미기재로 미등록 | `SERVC_INST_KOHOM_20240411_RANK` 로 등록 |
| 서울시 기준 3건 | 시·도 기준 인용으로 미등록 | 2건 `SERVC_LOCAL_SEOUL_20240812_ATTACH_01` 등록, 문래 1건은 업종 오분류로 미등록 |
| 여수 2건 | 예규 인용으로 미등록 | 미등록(업종 오분류, 행안부 기술용역 규칙 미등록) |
| 부산 1건 | 시·도 기준 인용으로 미등록 | 미등록(업종 오분류, 별표·구간 미지목) |
| 판정 테이블 | r14 이전 | `r20-20261220` (26건 전부 `qualification`) |

---

## 6. `CURRENT_STATE.md:134` 수정안

종전:

> - **4개 업종 기관 기준 E 26건 중 10건 미등록(2026-12-13)**: 나머지는 통과점수 미기재(주택관리공단 4건) 또는 시·도 기준·예규 인용(서울 3·여수 2·부산 1)입니다. 사유는 SRC3 조사표 3절.

수정 (CURRENT_STATE.md 8,000자 예산 때문에 링크를 포함한 간결 문장으로 반영):

> - **4개 업종 기관 기준 E 26건 중 4건 미등록(2026-12-21)**: 22건 등록, 4건은 업종 오분류. [전수 표](../analysis/current_state_e26_audit_20261221.md).

상세 내용(12-13 이후 증감, 기관별 규칙·근거 경로)은 이 문서 3~5절이 정본입니다.

---

## 7. 검증

| 명령 | 기대 |
| --- | --- |
| `python3 scripts/validate_agent_rules.py --quiet` | 통과 |
| `uv run pytest tests/test_validate_doc_links.py -q` | 통과 |
