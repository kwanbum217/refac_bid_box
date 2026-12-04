# r14 사용자 검수 정답 회귀 보고서

> **작성일**: 2026-12-04
> **판정기**: `src/app/services/method_reclass_rules.py`
> **규칙 버전**: `r13-20261204` -> `r14-20261204`
> **시험**: `tests/test_reclass_user_gold_r14_20261204.py`
> **정답 세트**: `.cache/reclass_batch/human_labels_4ind_20261204.json` (18건)
> **전수 결과**: `.cache/r14/load_r14.jsonl` (13,700행)

---

## 1. 변경 요약

사용자 검수에서 확인한 두 문구 유형을 보류(undetermined) 문서에만 적용하는
회복 규칙으로 추가했습니다. 두 규칙 모두 `_judge_document` 가 보류로 끝난
문서에만 호출되므로 기존 확정 판정을 뒤집지 않습니다.

| 규칙 | rule_id | 판정 | 적용 조건 |
| --- | --- | --- | --- |
| (가) 제42조·적격심사 기준 동시 인용 | `R14-1_contract_article_decision` | qualification | 같은 항목에 국가계약법 시행령 제42조와 조달청 일반용역 적격심사 세부기준이 함께 있고, 그 항목이 낙찰자 결정·낙찰 방식 맥락 |
| (나) 제한적 최저가(낙찰하한율) | `R14-2_limited_low_price` | not_qualification | 낙찰하한율 이상 최저가격 낙찰 어형이 낙찰 방식 맥락에 있고, 문서에 종합평점·배점·점수 기준선·심사 후 낙찰자 결정 신호가 없음 |

### 1.1 (가) 결정 맥락 판별

- 같은 항목에 `낙찰자 결정`, `낙찰자 선정`, `낙찰 방법`, `낙찰 방식`,
  `계약상대자 결정` 표현이 있으면 결정 맥락입니다.
- 없으면 같은 파일의 앞선 항목을 최대 12개까지 거슬러 올라가 가장 가까운
  번호 절 머리글을 확인합니다. 그 머리글이 결정 맥락이면 인정하고, 다른
  번호 절(예: `6. 입찰참가자격`)이면 인정하지 않습니다.
- 같은 항목이 낙찰하한율 이상 최저가격 낙찰을 지시하고 문서에 배점 신호가
  없으면, 기준 인용만으로 적격심사를 확정하지 않습니다. 이 경계는
  R25BK00701951 처럼 기준을 인용하면서 실제 낙찰 방식은 제한적 최저가인
  문서를 막습니다.

### 1.2 (나) 배점 신호 가드

문서 어디든 `종합평점`, `통과점수`, `배점`, `평점`, `심사표`,
`NN점 이상/이내`, `심사하여 ... 낙찰자` 가 있으면 적용하지 않습니다.
기준 이름만 인용한 문장은 배점 신호로 보지 않습니다. U010·U139 처럼
`적격심사 세부기준에 의하여 87.995% 이상 최저가격 낙찰자 선정`이라고 적은
문서가 정답(not_qualification)이므로, 기준명 인용만으로는 막지 않습니다.

---

## 2. 사용자 검수 18건 회귀

`judge_notice_texts` 로 텍스트 캐시를 다시 판정한 결과입니다.

| sheet | 공고번호 | 정답 | r14 판정 | rule_id | 일치 | 사유 |
| --- | --- | --- | --- | --- | --- | --- |
| U008 | R25BK00576608 | undetermined | undetermined | D2_no_signal | 예 | 취소공고, 판단 불가 정답 유지 |
| U192 | R26BK01487267 | qualification | undetermined | D2_no_signal | 아니오 | r13 부터 보류. r14 두 문구 없음 |
| U007 | R25BK00572957 | qualification | not_qualification | R13-1_low_price_conditional | 아니오 | r13 확정 유지. r14 변경 없음 |
| U047 | R25BK00714434 | not_qualification | undetermined | D2_no_signal | 아니오 | 소액수의. r14 두 문구 밖 |
| U095 | R25BK01021262 | not_qualification | undetermined | D1_mention_only | 아니오 | 텍스트에 제한적최저가·낙찰하한율 문구 없음. `입찰방법: ..., 조달청 일반용역 적격심사` 만 있음 |
| U010 | R25BK00578580 | not_qualification | not_qualification | R14-2_limited_low_price | 예 | 87.995% 이상 최저가격 낙찰자 선정 |
| U021 | R25BK00604391 | not_qualification | not_qualification | R14-2_limited_low_price | 예 | 낙찰하한율(87.995%) 이상 최저가격 |
| U127 | R25BK01229956 | not_qualification | not_qualification | R14-2_limited_low_price | 예 | 87.745% 이상 견적 중 최저가격 |
| U139 | R26BK01270916 | not_qualification | not_qualification | R14-2_limited_low_price | 예 | 87.995% 이상 최저가격 낙찰자 선정 |
| U146 | R26BK01291558 | not_qualification | not_qualification | R14-2_limited_low_price | 예 | 낙찰하한율(87.995%) 이상 최저가격 |
| U004 | R25BK00567612 | not_qualification | not_qualification | R14-2_limited_low_price | 예 | 87.995% 이상 최저가격 |
| U029 | R25BK00613639 | qualification | qualification | R14-1_contract_article_decision | 예 | 제42조 및 조달청 일반용역 적격심사 세부기준 |
| U147 | R26BK01293386 | qualification | qualification | R14-1_contract_article_decision | 예 | 제42조 및 조달청 일반용역 적격심사 세부기준 |
| U158 | R26BK01311488 | qualification | qualification | R14-1_contract_article_decision | 예 | 제42조 및 조달청 일반용역 적격심사 세부기준 |
| U170 | R26BK01339539 | qualification | qualification | R14-1_contract_article_decision | 예 | 제42조제1항, 낙찰자 결정 방법 절 |
| U020 | R25BK00603313 | not_qualification | not_qualification | R14-2_limited_low_price | 예 | 87.995% 이상 최저가격 |
| U119 | R25BK01209662 | not_qualification | not_qualification | R14-2_limited_low_price | 예 | 제한최저가(낙찰하한율 87.745%) |
| U180 | R26BK01401216 | not_qualification | not_qualification | R14-2_limited_low_price | 예 | 87.995% 이상 최저가격 |

- 일치 14/18. 대상 9건(U029·U147·U158·U095·U010·U021·U127·U139·U146) 중
  8건 일치, U095 1건 불일치.
- r14 가 정답과 반대 방향으로 새로 확정한 건수는 0입니다.
- U192·U007·U047 은 r13 이전부터 존재한 불일치이며 r14 확정을 바꾸지
  않았습니다.
- U095 는 텍스트 캐시 4개 파일 어디에도 `제한적 최저가`·`낙찰하한율` 문구가
  없고 `조달청 일반용역 적격심사` 한 줄만 있어, 문구 기반 판정기로는 정답
  근거를 만들 수 없습니다. 원문 공고의 낙찰 방식 필드는 텍스트 캐시에
  포함되지 않습니다.

---

## 3. 전수 회귀 (13,700건)

공고 목록은 r13 적재본을 사용하고, 텍스트 캐시만으로 재판정했습니다.
공식 명령은 아래와 같으며 13,700건 완료, 실패 0건이었습니다.

```sh
uv run python scripts/reclass_batch.py --codes 낙030022 --rejudge \
  --text-cache /Users/kwanbum/Documents/korea_IT/langchain_ai_vision/refac_bid_box/.cache/reclass_batch/texts \
  --out .cache/r14/load_r14.jsonl
```

| 항목 | r13 | r14 |
| --- | --- | --- |
| qualification | 7,474 | 7,478 |
| not_qualification | 6,049 | 6,068 |
| undetermined | 177 | 154 |
| 합계 | 13,700 | 13,700 |

### 3.1 판정 전이

| r13 -> r14 | 건수 |
| --- | --- |
| qualification -> qualification | 7,474 |
| not_qualification -> not_qualification | 6,049 |
| undetermined -> not_qualification | 19 |
| undetermined -> qualification | 4 |
| undetermined -> undetermined | 154 |

- 확정 뒤집힘(qualification <-> not_qualification): 0건
- 확정 -> 보류: 0건
- 허용 변화(보류 -> 확정): 23건

---

## 4. 새로 확정된 공고 23건

무작위 표본 20건이 아니라 23건 전부의 원문 인용과 결정 맥락을 확인해
검수 칸을 채웠습니다.

| 공고번호 | 차수 | 판정 | rule_id | 인용 | 검수 |
| --- | --- | --- | --- | --- | --- |
| R26BK01399179 | 001 | not | R14-2 | 낙찰자결정은 ... 87.745% 이상 견적 중 최저가격 ... 낙찰자로 결정 | 적합 |
| R26BK01401216 | 000 | not | R14-2 | 87.995% 이상 입찰서 제출자 중 최저가격 ... 낙찰자로 선정 | 적합 |
| R26BK01339539 | 001 | qual | R14-1 | 국가계약법 시행령 제42조제1항 및 낙찰자 결정 방법 | 적합 |
| R26BK01311488 | 000 | qual | R14-1 | 국가계약법 제42조 및 조달청 일반용역 적격심사 세부기준 | 적합 |
| R26BK01308339 | 000 | not | R14-2 | 87.995% 이상 견적가격 중 최저가격 제출자를 낙찰자로 결정 | 적합 |
| R26BK01298909 | 000 | not | R14-2 | 88% 이상 제출자 중 최저가격 제출자를 계약상대자로 결정 | 적합 |
| R26BK01293386 | 001 | qual | R14-1 | 국가계약법 제42조 및 조달청 일반용역 적격심사 세부기준 | 적합 |
| R26BK01291558 | 000 | not | R14-2 | 낙찰하한율(87.995%) 이상 최저가격 입찰자 | 적합 |
| R26BK01270916 | 000 | not | R14-2 | 87.995% 이상 제출자 중 최저가격 제출자를 낙찰자로 선정 | 적합 |
| R25BK01229956 | 000 | not | R14-2 | 87.745% 이상 견적서 제출자 중 최저가격 견적자를 결정 | 적합 |
| R25BK01209662 | 000 | not | R14-2 | 낙찰자 결정은 제한최저가(낙찰하한율 87.745%) | 적합 |
| R25BK00860488 | 000 | not | R14-2 | 낙찰하한율 87.745% 이상 제출자 중 최저가격을 적격심사 대상자로 결정 | 적합(경계) |
| R25BK00701951 | 000 | not | R14-2 | 제42조·적격심사 기준 인용과 같은 항목에 낙찰하한율 84.245% 최저가격 결정, 배점 없음 | 적합(경계) |
| R25BK00673088 | 000 | not | R14-2 | 87.995% 이상 견적가격 중 최저가격 제출자 | 적합 |
| R25BK00655930 | 000 | not | R14-2 | 낙찰자결정방법: 입찰가 88% 이상 중 최저가격 제시 업체 | 적합 |
| R25BK00633872 | 000 | not | R14-2 | 낙찰자결정방법: 입찰가 88% 이상 중 최저가격 제시 업체 | 적합 |
| R25BK00619232 | 000 | not | R14-2 | 87.745% 이상 최저가격 견적 제출자를 낙찰자로 결정 | 적합 |
| R25BK00613639 | 000 | qual | R14-1 | 국가계약법 제42조 및 조달청 일반용역 적격심사 세부기준 | 적합 |
| R25BK00604391 | 001 | not | R14-2 | 낙찰하한율(87.995%) 이상 최저가격 입찰자 | 적합 |
| R25BK00603313 | 000 | not | R14-2 | 87.995% 이상 최저가격 입찰서 제출자를 낙찰자로 결정 | 적합 |
| R25BK00596738 | 000 | not | R14-2 | 87.745% 이상 견적서 제출자 중 최저가격 순 | 적합 |
| R25BK00578580 | 000 | not | R14-2 | 87.995% 이상 제출자 중 최저가격 제출자를 낙찰자로 선정 | 적합 |
| R25BK00567612 | 000 | not | R14-2 | 87.995% 이상 최저가격 입찰서 제출자를 낙찰자로 결정 | 적합 |

경계 2건은 실제 낙찰 방식이 제한적 최저가이면서 기준명을 함께 인용한
문서입니다. 같은 항목에 배점·종합평점·점수 기준선이 없어 (나) 규칙으로
아님을 확정했습니다.

---

## 5. 시험

- `tests/test_reclass_user_gold_r14_20261204.py`
  - (가) 양성 3, 경계 음성 3
  - (나) 양성 3, 경계 음성 3
  - RULE_VERSION r14 단언
- 기준 코드(`HEAD`) 트리에서 이 시험은 7건 단언 실패, 6건 통과입니다.
  수집 오류 없이 새 동작을 단언하며 실패함을 확인했습니다.
- RULE_VERSION 을 단언하던 기존 시험 11개 파일을 r14 로 고쳤습니다.
- r5 회귀 픽스처의 보류 -> 아님 확정 기대값을 12에서 13으로 고쳤습니다.
  r14 가 보류 1건을 추가로 아님으로 확정하기 때문입니다.
- `.github/workflows/ci.yml` 에 r14 시험 단계를 추가했습니다.
- `uv run mypy src` 통과, `ruff check`·`ruff format --check` 통과.
- 전량 시험 통과 건수는 `.orca/reports/reclass_r14_user_gold_20261204.json`
  의 verification 에 적었습니다.
