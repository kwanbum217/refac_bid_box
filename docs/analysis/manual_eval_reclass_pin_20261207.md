# 수기심사 공고 재분류 고정 정확도 (2026-12-07)

> **작성일**: 2026-12-07
> **대상**: `src/app/services/evaluation_rules.py` 판별 순서, `MANUAL_EVAL_RECLASS_PIN_ENABLED` 플래그
> **표본**: 첨부 판정 엔진 출력 377건(수집 진행 중 시점), 그중 무작위 30건 정밀 검토
> **판정**: 일치 26 / 불일치 4 (13.3%)

---

## 1. 요약

낙찰방법명이 `적격심사제-관리규정외 수기심사`(낙찰방법코드 낙030001)인 용역 공고는 판별
3단계에서 무조건 `MANUAL_EVALUATION` 으로 차단됩니다. 첨부 판정 엔진이 `qualification`
판정과 함께 등록된 규칙 키(`method_reclass_rule_key`)를 찾은 경우, 기능 플래그
(`MANUAL_EVAL_RECLASS_PIN_ENABLED`, 기본 `false`)를 켜면 그 규칙으로 점수를 계산하도록
고쳤습니다.

| 구분 | 건수 |
| --- | --- |
| 표본 공고 | 377 |
| 플래그 꺼짐: `MANUAL_EVALUATION` 차단 | 377 (전량) |
| 플래그 켜짐: 차단 -> 계산 가능 | 79 (20.9%) |
| 플래그 켜짐: 차단 유지 | 298 (79.1%) |
| 차단이 풀린 공고에 고정된 규칙 | 29종 |

플래그가 꺼져 있으면 판별 경로가 종전과 완전히 같습니다. 켜져 있어도 규칙 키가 없거나
등록 규칙으로 해석되지 않거나, 판정이 `qualification` 이 아니거나, 인용 별표의 추정가격
띠가 DB 값과 어긋나면 차단을 유지합니다.

---

## 2. 결함과 수정

### 2.1 결함

`resolve_evaluation_rule` 은 원문 낙찰방법명이 이미 적격심사 계열이면(수기심사도 포함)
재분류 소스로 표시하지 않습니다. 따라서 재분류 고정 경로(첨부가 지목한 별표로 계산)를
타지 못하고, `_resolve_by_method_name` 3단계의 수기심사 무조건 차단만 남습니다. 첨부
판정이 등록된 규칙 키를 찾아도 버려집니다.

### 2.2 수정 (판별 순서)

| 단계 | 종전 | 수정 |
| --- | --- | --- |
| 재분류 후보 판정 | `method_reclass_source == RECLASS` 일 때만 별표 고정 계산 | 플래그가 켜져 있고 `qualification` + 수기심사 표기 + 원문이 적격심사 계열일 때도 고정 후보를 계산 |
| 3단계 수기심사 차단 | 무조건 `MANUAL_EVALUATION` | 후보가 등록 규칙으로 해석된 경우에만 건너뜀(`skip_manual_eval_block`) |
| 근거 표기 | 재분류 공고만 `RECLASS_ATTACHMENT` | 고정이 적용된 수기심사 공고도 같은 표기 |
| 재분류 수동 차단 문구 | `not pps_proxy` 면 대체 | 원래 재분류 공고에서만 대체(수기심사 후보가 해석 실패하면 3단계 차단 문구 유지) |

새 경로를 만들지 않고 기존 재분류 고정 경로(추정가격 띠 선택, `@under` 띠 충돌 검사,
공고 하한율 우선, 환경부·기관 인용 구분)를 그대로 재사용합니다.

### 2.3 기능 플래그

| 항목 | 값 |
| --- | --- |
| 이름 | `MANUAL_EVAL_RECLASS_PIN_ENABLED` |
| 기본값 | `false` |
| 읽는 위치 | `src/app/core/config.py` Settings, `evaluation_rules._manual_eval_reclass_pin_enabled()` |
| 끈 상태 보장 | 판별 경로가 종전과 동일(모든 기존 시험 통과) |

---

## 3. 측정 설계

```mermaid
flowchart LR
    A[out.jsonl<br/>bid_ntce_no·ord·verdict·rule_key·quote] --> B[DB bid_announcements<br/>raw_data 읽기 전용]
    B --> C[플래그 끔 판별]
    B --> D[플래그 켬 판별]
    C --> E[pin_effect.csv]
    D --> E
```

```bash
uv run python scripts/measure_manual_eval_pin.py \
    --input /Users/kwanbum/Documents/korea_IT/langchain_ai_vision/refac_bid_box/.cache/manual_eval/out.jsonl \
    --out .cache/manual_eval/pin_effect.csv
```

- 표본 파일은 워크트리가 아니라 주 저장소 절대 경로에 있고, 수집이 진행 중이라 행 수가
  늘어납니다. 이 문서의 숫자는 **377행 시점** 실행 결과입니다.
- DB 는 `SELECT` 만 사용하고, 판정은 플래그를 같은 프로세스에서 껐다 켜며 비교합니다.
- 첨부 판정 입력은 엔진 출력의 `verdict`·`rule_key`를 그대로 쓰고, 인용 문장 앞 120자를
  CSV 에 남겨 근거를 추적할 수 있게 했습니다.
- 시·도·기관 축(`region_code`, `local_service_type`)은 넘기지 않았습니다. 이 수정의 고정
  값은 추정가격과 규칙 키만 읽고 축 선택 결과를 덮어쓰므로 대조에는 영향이 없습니다.

---

## 4. 전수 효과와 규칙 키 분포

- 플래그 꺼짐에서 377건 전부 `MANUAL_EVALUATION` -> 켬에서 79건 계산 가능, 298건 차단 유지.
- 차단이 유지된 298건 중 294건은 규칙 키가 없습니다(첨부가 기관 세부기준만 인용).
- 나머지 4건은 `SERVC_LOCAL_GB_20260108_ATTACH_01` 키가 있으나 2025년 공고라 규칙
  시행일(2026-01-08) 이전이어서 해석되지 않았습니다. 의도한 유지입니다.

| 순위 | 규칙 키 | 건수 |
| --- | --- | --- |
| 1 | `SERVC_LOCAL_GG_20250808_ATTACH_1_6` | 13 |
| 2 | `SERVC_LOCAL_GG_20250808_ATTACH_1_4` | 7 |
| 3 | `SERVC_LOCAL_BUSAN_20250626_SIMPLE_LABOR` | 5 |
| 4 | `SERVC_LOCAL_GG_20250808_ATTACH_1_2` | 5 |
| 5 | `SERVC_LOCAL_CB_20231020_SIMPLE_LABOR` | 4 |
| 6 | `SERVC_LOCAL_GG_20250808_ATTACH_1_5` | 4 |
| 7 | `SERVC_LOCAL_INCHEON_20251224_ATTACH_01` | 4 |
| 8 | `SERVC_LOCAL_ULSAN_20220810_ATTACH_1_1` | 4 |
| 9 | `SERVC_LOCAL_JEONNAM_20230302_ATTACH_1_1_4` | 3 |
| 10 | `SERVC_LOCAL_GG_20250808_ATTACH_1_3` | 3 |
| 11 | `SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR` | 2 |
| 12 | `SERVC_LOCAL_GB_20260108_ATTACH_03` | 2 |
| 13 | `SERVC_LOCAL_GB_20260108_ATTACH_01` | 2 |
| 14 | `SERVC_LOCAL_GANGWON_20230611_ATTACH_02` | 2 |
| 15 | `SERVC_LOCAL_GB_20260108_ATTACH_04` | 2 |
| 16 | `SERVC_LOCAL_DAEJEON_20260101_ATTACH_01` | 2 |
| 17 | `SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_03` | 2 |
| 18 | `SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_03` | 2 |
| 19 | `SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01` | 1 |
| 20 | `SERVC_LOCAL_DAEJEON_20260101_ATTACH_1_3` | 1 |
| 21 | `SERVC_LOCAL_SEJONG_20251201_ATTACH_02` | 1 |
| 22 | `SERVC_LOCAL_JNGJ_20260716_ATTACH_05` | 1 |
| 23 | `SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_01` | 1 |
| 24 | `SERVC_LOCAL_INCHEON_20241204_ATTACH_01` | 1 |
| 25 | `SERVC_LOCAL_SEOUL_20240812_ATTACH_01_5` | 1 |
| 26 | `SERVC_LOCAL_JEONNAM_20230302_ATTACH_5_1_4` | 1 |
| 27 | `SERVC_LOCAL_DAEJEON_20240120_ATTACH_1_3` | 1 |
| 28 | `SERVC_LOCAL_GB_20241212_ATTACH_01` | 1 |
| 29 | `SERVC_LOCAL_GB_20241212_ATTACH_05` | 1 |

고정된 79건은 모두 `SERVC_LOCAL_*` 기관 인용 키이고, 조달청 별표 접두(`SERVC_QUAL_POST_`,
`SERVC_QUAL_PRE_`)는 0건입니다.

---

## 5. 무작위 30건 정확도 검토

`pin_effect.csv` 의 차단 해제 79건에서 시드 `20261207` 로 30건을 뽑아, 첨부 텍스트의
인용 문장과 그 주변 문단이 지목한 기관 세부기준·별표·용역 분야·추정가격 띠를 고정된
규칙과 대조했습니다.

| 번호 | 공고번호 | 고정된 규칙 키 | 첨부가 지목한 기준 | 판정 |
| --- | --- | --- | --- | --- |
| 1 | R26BK01771435_000 | `SERVC_LOCAL_GG_20250808_ATTACH_1_6` | 경기도 별표1-6 기타 일반용역(5억 미만 2억 이상) | 일치 |
| 2 | R26BK01875198_000 | `SERVC_LOCAL_GB_20260108_ATTACH_03` | 경북 별표3 폐기물처리(5억 이상) | 일치 |
| 3 | R26BK01803307_000 | `SERVC_LOCAL_GB_20260108_ATTACH_04` | 경북 별표4 기타 일반용역(5억 미만) | 일치 |
| 4 | R25BK01208457_001 | `SERVC_LOCAL_GB_20241212_ATTACH_05` | 경북 별표4 폐기물처리(5억 미만). 키 접미 번호와 문서 별표 번호는 다른 체계이나 용역 분야가 같음 | 일치 |
| 5 | R25BK01213235_000 | `SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_03` | 충남 별표3 폐기물처리(5억 미만) | 일치 |
| 6 | R26BK01269352_000 | `SERVC_LOCAL_BUSAN_20250626_SIMPLE_LABOR` | 부산 별표1 단순노무(5억 미만 2억 이상) | 일치 |
| 7 | R26BK01269871_000 | `SERVC_LOCAL_GG_20250808_ATTACH_1_4` | 경기 별표1-4 육상운송용역 | 일치 |
| 8 | R25BK01232196_000 | `SERVC_LOCAL_BUSAN_20250626_SIMPLE_LABOR` | 부산 별표1 단순노무(2억 미만) | 일치 |
| 9 | R26BK01552575_001 | `SERVC_LOCAL_GG_20250808_ATTACH_1_5` | 경기 별표1-5 보험용역(5억 미만) | 일치 |
| 10 | R25BK01207529_000 | `SERVC_LOCAL_JEONNAM_20230302_ATTACH_1_1_4` | 전남 별표4 시설분야용역 | 일치 |
| 11 | R26BK01862528_000 | `SERVC_LOCAL_GB_20260108_ATTACH_01` | 경북 별표1 단순노무(5억 미만) | 일치 |
| 12 | R25BK01208112_000 | `SERVC_LOCAL_ULSAN_20220810_ATTACH_1_1` | 울산 별표1-1 생활폐기물 수집·운반(5억 미만) | 일치 |
| 13 | R26BK01880471_000 | `SERVC_LOCAL_GG_20250808_ATTACH_1_2` | 경기 별표1-2 소프트웨어(2억 이상 5억 미만) | 일치 |
| 14 | R26BK01306938_000 | `SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR` | 서울 별표1.4 "단순노무 **외**의 용역"(2억 미만) | **불일치** |
| 15 | R26BK01710701_000 | `SERVC_LOCAL_INCHEON_20251224_ATTACH_01` | 인천 별표1 4. 일반용역(2억 미만) | 일치 |
| 16 | R26BK01341220_000 | `SERVC_LOCAL_GG_20250808_ATTACH_1_3` | 경기 별표1-3 폐기물처리(2억 미만) | 일치 |
| 17 | R26BK01639870_000 | `SERVC_LOCAL_JNGJ_20260716_ATTACH_05` | 첨부가 별표·세부기준을 지목하지 않음(낙찰하한율 문장만) | **불일치** |
| 18 | R26BK01876483_000 | `SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01` | 충남 시설분야 별표1(5억 미만) | 일치 |
| 19 | R25BK01208908_000 | `SERVC_LOCAL_GG_20250808_ATTACH_1_2` | 경기 별표1-2 소프트웨어(2억 미만) | 일치 |
| 20 | R26BK01661825_000 | `SERVC_LOCAL_BUSAN_20250626_SIMPLE_LABOR` | 부산 별표1 "단순노무 **외**"(5억 이상 10억 미만) | **불일치** |
| 21 | R25BK01247384_000 | `SERVC_LOCAL_GANGWON_20230611_ATTACH_02` | 강원 별표2 폐기물처리(2억 미만) | 일치 |
| 22 | R26BK01654376_000 | `SERVC_LOCAL_GG_20250808_ATTACH_1_6` | 경기 별표1-6 기타 일반용역(2억 미만) | 일치 |
| 23 | R26BK01881505_000 | `SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_03` | 충남 별표3 폐기물처리(5억 미만) | 일치 |
| 24 | R25BK01207750_000 | `SERVC_LOCAL_ULSAN_20220810_ATTACH_1_1` | 울산 별표1-1 생활폐기물 수집·운반(10억 이상) | 일치 |
| 25 | R26BK01855280_000 | `SERVC_LOCAL_GG_20250808_ATTACH_1_6` | 경기 별표1-6 기타 일반용역(2억 미만) | 일치 |
| 26 | R25BK01207776_000 | `SERVC_LOCAL_ULSAN_20220810_ATTACH_1_1` | 울산 별표1-1 생활폐기물 수집·운반(10억 이상) | 일치 |
| 27 | R26BK01343728_000 | `SERVC_LOCAL_GG_20250808_ATTACH_1_6` | 경기 별표1-6 기타 일반용역 | 일치 |
| 28 | R26BK01734844_000 | `SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR` | 서울 별표1(10억 미만 5억 이상), 입찰가격 "단순노무 **외**" | **불일치** |
| 29 | R26BK01811748_000 | `SERVC_LOCAL_GG_20250808_ATTACH_1_6` | 경기 별표1-6 기타 일반용역(2억 미만) | 일치 |
| 30 | R26BK01731229_000 | `SERVC_LOCAL_GG_20250808_ATTACH_1_6` | 경기 별표1-6 기타 일반용역(2억 미만) | 일치 |

정밀도: 26 / 30 = 86.7%.

### 5.1 불일치 4건 분석

| 유형 | 건수 | 내용 | 원인 |
| --- | --- | --- | --- |
| 단순노무 / 단순노무 외 혼동 | 3 (14·20·28) | 첨부는 "단순노무 외" 기준을 지목했는데 엔진이 `SIMPLE_LABOR` 키를 냈음 | 첨부 판정 엔진의 키 선택 오류. 이 수정은 엔진 키를 그대로 신뢰하므로 오판이 그대로 계산에 이어짐 |
| 별표 근거 없는 키 | 1 (17) | 첨부에 별표·세부기준 문장이 없고 낙찰하한율 문장만 있는데 `JNGJ` 육상운송 키가 붙었음 | 엔진이 지역·용역 맥락으로 키를 추정 |

즉 불일치는 고정 경로의 계산 오류가 아니라 **입력 키의 품질 문제**입니다. 플래그를 켜기
전에 엔진 키 정밀도를 먼저 올려야 합니다.

---

## 6. 시험과 검증

| 시험 | 확인 내용 |
| --- | --- |
| `tests/test_manual_eval_reclass_pin_20261207.py` (8건) | 플래그 끔 차단 유지, 기관 키·조달청 키·환경부 기술용역 키 고정 계산, 키 없음/미등록 키/not_qualification/`@under` 띠 충돌 차단 유지 |
| `tests/test_env_doc_parity.py`, `tests/test_logging_config.py` | 새 설정 필드의 환경변수 문서·`.env.example` 정합 |
| 기존 전량 시험 | 플래그 기본 꺼짐이라 판정 결과 불변 |

이 변경은 CI `cross-platform-test` 잡에 좁은 시험 단계(`Run manual evaluation reclass pin
tests`)로 등록했습니다.

---

## 7. 한계와 후속

1. 표본은 수집 진행 중인 377건 기준입니다. 수집이 끝나면 같은 스크립트로 다시 재고,
   차단 해제 건수와 규칙 키 분포를 갱신해야 합니다.
2. 플래그를 켜면 엔진 키 오판 3유형(단순노무 외, 근거 없는 키)이 계산으로 이어집니다.
   켜기 전에 `SIMPLE_LABOR`와 일반용역 키 구분, 별표 근거 없는 키의 보류 처리를
   판정 엔진 쪽에서 먼저 고쳐야 합니다.
3. 이 문서의 정밀도는 표본 30건 기준입니다. 플래그를 운영에서 켤 때는 표본을 100건
   이상으로 늘려 재측정하십시오.
