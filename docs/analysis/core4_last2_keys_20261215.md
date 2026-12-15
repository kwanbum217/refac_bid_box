# 4개 업종 남은 공고 두 건 원문 근거 rule_key (LAST2KEYS)

> **작성일**: 2026-12-15
> **작업**: task_cdd1c536429e (core4_last2_keys_20261215, run_83eecd474fcf)
> **범위**: 대전 R26BK01884906_000, 양재 R26BK01846502_001 두 공고의 판정 키
> **선행**: `docs/analysis/core4_dj_source_20261215.md`, `docs/analysis/core4_yangjae_source2_20261215.md`, `docs/analysis/core4_last22_20261214.md`, `docs/analysis/core4_rowsel_20261213.md`

---

## 1. 요약

사용자 결정(2026-12-15)에 따라 두 공고에 원문 근거 `rule_key` 를 붙였습니다.

| 공고 | 기관·용역 | 판정 | rule_key | 근거 표기 |
| --- | --- | --- | --- | --- |
| R26BK01884906_000 | 대전과학산업진흥원, 대덕특구 부지관리 | qualification | `SERVC_LOCAL_DAEJEON_20260101_ATTACH_01` | 두 행 동치 |
| R26BK01846502_001 | 양재종합사회복지관, 경비 | qualification | `SERVC_QUAL_POST_20260526_ATTACH_01` | 공고 등록 정보 |

핵심 판단은 세 가지입니다.

1. **대전은 12-13 두 행 동치 결정을 대전 판본까지 넓혔습니다.** 대전 별표 6 의 청소·시설물경비·시설물관리 행과 소프트웨어·폐기물처리·기타 일반 행은 2억원 미만에서 입찰가격 산식(90 - 20 x |88 - 투찰률|)·통과점수 95점·낙찰하한율 87.745% 가 같습니다(`core4_dj_source_20261215.md` 5.4절). 원문이 별표·금액 구간·낙찰하한율을 하나도 인쇄하지 않아 행을 가릴 근거가 없고 추정가격이 102,486,536원이므로, 어느 행을 골라도 산식·하한율·통과점수가 같습니다.
2. **양재는 등록 정보와 인쇄값이 함께 맞을 때만 키를 붙입니다.** 첨부 원문이 기준명을 인쇄하지 않으므로(`core4_yangjae_source2_20261215.md` 7.2절), 등록 적용기준이 조달청 일반용역 적격심사 세부기준이고 낙찰방법명이 시설분야용역·추정가격 5억원 미만이며 추정가격이 5억원 미만이고 첨부 원문 인쇄 하한율이 그 판본 시설분야 값과 같을 때만 키를 냅니다. 같은 공고 000 차수의 87.745% 는 조달청 시설분야 값이 아니어서 키가 없습니다.
3. **판정 비교에서 두 공고 밖의 변화는 1건입니다.** 같은 발주기관·같은 업무·같은 서식으로 대전 동치 조건을 함께 채운 R25BK01215932_000 은 코디네이터 결정(2026-12-15)에 따라 유지하고, 물품 계약이행능력심사 공고 오탐은 "첨부가 어떤 기준명도 인쇄하지 않을 때만 등록 정보 경로를 쓴다"는 일반 조건으로 막았습니다.

---

## 2. 구현

### 2.1 공통: 호출 안에서만 보이는 등록 정보

`src/app/services/method_reclass_rules.py` 의 `judge_notice_texts` 에 선택 키워드 인자 두 개를 더했습니다.

| 인자 | 값 | 쓰임 |
| --- | --- | --- |
| `registration_standard` | `raw_data.sucsfbidMthdAppStd` | 등록 낙찰방법 적용기준 |
| `registration_method_name` | `raw_data.sucsfbidMthdNm` | 등록 낙찰방법명 |

`estimated_price` 와 같은 방식으로 `contextvars.ContextVar` 에 넣고 `finally` 에서 되돌립니다
(`_REGISTRATION_STANDARD`, `_REGISTRATION_METHOD_NAME`). 그래서 값이 다른 공고 판정으로 새지 않고,
인자를 주지 않는 기존 호출은 종전과 결과가 같습니다.

### 2.2 대전 두 행 동치 (`_daejeon_equivalent_rule_key`)

`_document_rule_key_with_basis` 의 키 없음 사슬 끝(기관 발췌본 규칙 앞)에 넣었습니다. 다음을 모두
요구합니다.

1. `notice_date` 가 있음
2. `_remaining_rule_region` 이 대전광역시이고, 문장에 전체 표기 `대전광역시` 가 적격심사와 함께 있음
3. 기준명이 `대전광역시일반용역` 으로 붙어 있음(`_rowimpl_general_standard_cited`)
4. 폐기물처리용역·건설폐기물 적격심사 세부기준을 함께 인용한 문장이 없음
5. **다른 세부유형 기준(소프트웨어용역·정보통신용역 등)을 지목한 문장이 없음**
   (`_daejeon_equivalent_other_subtype_cited`)
6. **문서가 낙찰하한율을 인쇄하지 않음**(`_remaining_printed_rate` 가 None)
7. 4개 업종 업무 낱말이 공고명·첨부 이름·용역명 줄에 있음
8. 단순노무 행 적용 선언이 없음(`_rowimpl_declares_simple_row`, `_remaining_declares_simple_labor_row`)
9. 금액 구간이 2억원 미만(원문 구간, 없으면 공고 API 추정가격)
10. 공고일에 효력이 있는 대전 일반·단순노무 행 키가 각각 하나로 정해지고, 그 구간 등록 하한율 집합이 같음

5번은 업무 낱말만으로 세부유형을 뒤집지 않게 하는 가드입니다. 대전 공고 R26BK01809733 은
공고명에 업무 낱말(청소)이 있지만 인용문이 `[별표 1-2] 소프트웨어용역 적격심사` 를 지목합니다.
이 문장이 있는 문서에는 별표 6 의 일반/단순노무 두 행 구분을 적용할 근거가 없으므로 키를 내지
않습니다(`tests/test_djgb_keyword_fallback_20261212.py` 6.3절 인용 세부유형 가드와 같은 취지).
가드를 더한 뒤에도 후보 1,582건의 판정 덤프는 한 바이트도 달라지지 않았습니다(바뀐 공고 3건 그대로).

6번이 이 경로의 폭을 좁히는 핵심입니다. 인쇄 하한율이 있으면 종전 행 선택 규칙이 그 값을 근거로
행을 정하므로 이 경로를 쓰지 않습니다. 그래서 87.745% 를 인쇄하는 대전 공고(예: R26BK01889880_000
한옥스테이 관리)의 판정은 바뀌지 않습니다.

### 2.3 양재 등록 정보 (`_registration_pps_facility_key`)

같은 사슬에서 대전 경로 뒤에 넣었습니다. 네 조건을 모두 요구합니다.

| 조건 | 확인 방법 |
| --- | --- |
| 등록 적용기준이 조달청 일반용역 적격심사 세부기준 | 공백을 지운 문자열에 `조달청일반용역적격심사세부기준` 포함 |
| 등록 낙찰방법명이 시설분야·5억원 미만 | 공백을 지운 문자열에 `시설분야` 와 `5억원미만` 포함 |
| 추정가격 5억원 미만 | `_ESTIMATED_PRICE` 값이 500,000,000 미만 |
| 인쇄 하한율이 그 판본 시설분야 행 값과 같음 | 공고일 2026-05-26 이후 89.995%, 이전 87.995% 이고 규칙 대표값과 일치 |
| 첨부 원문이 어떤 기준명도 인쇄하지 않음 | 판정 엔진 기준 인용(`_standard_matches`)이 없고 `세부기준`·`세부지침` 표지도 없음(`_registration_standard_cited`) |

마지막 조건은 코디네이터 결정(2026-12-15)에 따른 일반 조건입니다. 원문이 다른 기준을 지목한
공고(중소기업자간 경쟁제품 계약이행능력심사 세부기준 등)에 등록 정보만으로 시설분야 키를
붙이지 않기 위해서입니다. 특정 낱말을 지목하는 가드가 아니라, 첨부가 기준명을 하나라도
인쇄했는지를 보는 조건입니다.

추가로 원문이 시·도 일반용역 기준을 인용한 공고(`_remaining_rule_region` 이 값이 있음)와 조달청
기술용역 기준 인용, 여객·소프트웨어 같은 다른 세부유형 표지가 있는 공고는 제외합니다. 판정 근거에는
`공고 등록 정보` 를 남깁니다.

### 2.4 호출부

`scripts/reclass_batch.py` 의 `process_notice` 가 `raw_data` 에서 두 필드를 읽어 넘깁니다
(`_registration_standard`, `_registration_method_name`). `scripts/judge_shadow_load.py` 는 같은
`process_notice` 를 쓰므로 함께 적용됩니다. `judge_notice_texts_engine` 어댑터도 두 인자를 그대로
넘깁니다.

---

## 3. 전체 판정 비교

바뀌기 전 코드(기준 트리 `git archive kwanbum217/core4-source-docs`)와 이 브랜치 코드로 같은
텍스트를 각각 판정해 비교했습니다. 비교 스크립트는 `.orca/evidence/last2_keys_meta.py`,
`last2_keys_scan.py`, `last2_keys_dump.py`, `last2_keys_diff.py` 이고 결과는
`.orca/evidence/last2_keys_diff_summary.json` 입니다.

| 항목 | 값 |
| --- | ---: |
| 비교 대상(공고일이 있는 캐시 공고) | 24,168 |
| 그중 새 경로가 바뀔 수 있는 후보 | 1,582 |
| 비교한 공고 | 1,582 |
| 바뀐 공고 | 3 |
| 그중 사용자 결정이 지목한 두 공고 | 2 |
| 그 밖에 바뀐 공고 | 1 |

후보를 1,582건으로 좁힌 근거는 다음과 같습니다. 두 새 경로는 모두 `notice_date` 를 요구하고,
대전 경로는 문서 텍스트에 `대전광역시` 표기가 있어야 하며(`_remaining_rule_region` 과
`_rowimpl_full_region_cited` 가 같은 낱말을 요구), 등록 정보 경로는 등록 적용기준 문자열이
`조달청 일반용역 적격심사 세부기준` 이어야 합니다. 그래서 나머지 22,586건은 두 경로가 실행될 수
없어 판정이 바뀔 수 없습니다.

텍스트는 2026-12-15 저장소 통합 뒤 경로인 `data/text_store/notices`(24,168건)에서 읽었습니다.
통합 전 캐시(`.cache/reclass_batch/texts`·`.cache/k2/texts`)로 만든 기준 코드 덤프와 새 경로로
만든 기준 코드 덤프가 바이트까지 같아, 판정 입력이 달라지지 않았음을 확인했습니다.

### 3.1 바뀐 공고 3건

| 공고 | 바뀌기 전 | 바뀐 뒤 |
| --- | --- | --- |
| R26BK01884906_000 | 키 없음 | `SERVC_LOCAL_DAEJEON_20260101_ATTACH_01` / 두 행 동치 |
| R26BK01846502_001 | 키 없음 | `SERVC_QUAL_POST_20260526_ATTACH_01` / 공고 등록 정보 |
| R25BK01215932_000 | 키 없음 | `SERVC_LOCAL_DAEJEON_20240120_ATTACH_01` / 두 행 동치 |

### 3.2 두 공고 밖에서 바뀐 1건

| 공고 | 내용 | 판단 |
| --- | --- | --- |
| R25BK01215932_000 | 재단법인 대전과학산업진흥원의 26년 K켄달스퀘어 부지관리(2025-12-09, 110,476,845원). 공고문이 「대전광역시 일반용역 적격심사 세부기준」만 인쇄합니다. | 같은 조건으로 함께 바뀐 공고입니다. 대상 공고와 같은 발주기관·같은 업무·같은 서식이고 대전 동치 조건을 모두 채웁니다. 코디네이터 결정(2026-12-15)으로 유지합니다. |

코디네이터 결정으로 등록 정보 경로에 "첨부가 어떤 기준명도 인쇄하지 않음" 조건을 더한 뒤,
한국산업인력공단 R26BK01281469_000(중기부 물품 계약이행능력심사 세부기준·87.995% 인쇄)은 바뀌지
않습니다. 두 건의 상세 근거는 `.orca/evidence/last2_keys_extra.tsv` 에 적었습니다.

---

## 4. 반례와 오분류 방지

`tests/test_core4_last2_keys_20261215.py` 가 단언하는 반례입니다. 모두 키를 붙이지 않습니다.

| 반례 | 조건 |
| --- | --- |
| 양재 000 차수 87.745% | 조달청 시설분야 값(87.995·89.995)이 아님 |
| 등록 적용기준이 다른 기관 기준 | 서울특별시 일반용역 적격심사 세부기준 |
| 낙찰방법명이 시설분야 아님 / 5억원 이상 | `적격심사제-일반용역 …`, `… 5억원 이상` |
| 등록 정보가 관리규정외 | 실제 대상 공고의 등록값 |
| 추정가격 5억원 이상 | 500,000,000원 |
| 공고일이 판본 시행일 이전 | 2026-01-19 에 89.995% |
| 대전 2억원 이상 | 250,000,000원 |
| 대전 추정가격 미확인 | 인자 없음 |
| 대전 단순노무 선언 | 공고문이 `단순노무용역으로 평가` 를 인쇄 |
| 대전 + 인용문이 다른 세부유형 지목 | `[별표 1-2] 소프트웨어용역 적격심사` 를 인쇄하고 업무 낱말은 청소 |
| 첨부가 다른 기준명 인쇄 + 등록 정보 네 조건 충족 | 중소기업자간 경쟁제품 계약이행능력심사 세부기준 인용 문단을 더하면 적격 판정은 유지되고 키만 없음 |
| 새 인자를 주지 않는 호출 | 양재 대상이 종전처럼 키 없음 |
| 서울·인천 두 행 동치 | 새 인자 없이 종전과 같은 키·근거 |

기준 코드에서의 증명은 다음과 같습니다. 대전 양성 시험은 기준 코드에서
`AssertionError: assert None == 'SERVC_LOCAL_DAEJEON_20260101_ATTACH_01'` 로, 양재 양성 시험은 공개
진입점(`scripts.reclass_batch.process_notice`)을 지나는 시험에서
`AssertionError: assert None == 'SERVC_QUAL_POST_20260526_ATTACH_01'` 로 떨어집니다.

---

## 5. 재현 방법

```sh
# 0) 텍스트 저장소(2026-12-15 통합 경로). 비교 스크립트 기본값입니다.
#    /Users/kwanbum/Documents/korea_IT/langchain_ai_vision/refac_bid_box/data/text_store/notices

# 1) 비교용 메타(공고일·추정가격·등록 정보)와 후보 추출
SECRET_KEY=... uv run python .orca/evidence/last2_keys_meta.py
uv run python .orca/evidence/last2_keys_scan.py

# 2) 기준 코드 트리와 두 판정 덤프
mkdir -p .orca/evidence/base_tree
git archive kwanbum217/core4-source-docs | tar -x -C .orca/evidence/base_tree
SECRET_KEY=... uv run python .orca/evidence/last2_keys_dump.py \
  .orca/evidence/base_tree .orca/evidence/last2_keys_base.tsv \
  .orca/evidence/last2_keys_meta_candidates.json
SECRET_KEY=... uv run python .orca/evidence/last2_keys_dump.py \
  . .orca/evidence/last2_keys_head.tsv .orca/evidence/last2_keys_meta_candidates.json

# 3) 비교
uv run python .orca/evidence/last2_keys_diff.py \
  .orca/evidence/last2_keys_base.tsv .orca/evidence/last2_keys_head.tsv
```

새 패키지는 설치하지 않았습니다.
