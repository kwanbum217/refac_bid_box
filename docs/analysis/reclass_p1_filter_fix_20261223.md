# 적격심사 판정 필터 오류 정정과 상세 판정 버전 차단

> **작성일**: 2026-12-23
> **판정기**: `src/app/services/method_reclass_rules.py`
> **규칙 버전**: `r20-20261220` 유지
> **시험**: `tests/test_reclass_gold_errors_20261221.py`, `tests/test_reclass_p1_filter_fix_20261223.py`
> **전수 비교 자료**: `.cache/exp/reclass_p1_fix_compare_20261223/summary.json`
> **정정 대상**: [`docs/analysis/reclass_gold_errors_20261221.md`](reclass_gold_errors_20261221.md)

---

## 1. 정정 요약

커밋 `80863367`(2026-12-20)은 `RULE_VERSION` 을 올리지 않고 P1 오탐 필터와 D3 보류 문서 규칙을 넣었고,
이 때문에 r20 에서 적격심사(`qualification`)였던 공고 54건이 비적격(`not_qualification`)으로 뒤집혔다.
`.cache/exp/r20_vs_r21_changed.json` 의 81건 차이도 이 수정에서 나온 것이다. 이 문서는 그 오류를 바로잡는다.

| 구분 | 잘못된 동작 | 수정 후 동작 |
| --- | --- | --- |
| P1 오탐 필터 | 기준명의 `적격심사`까지 이어 읽은 일치를 다른 음성 신호가 있으면 지워, 기준명 인용 공고를 비적격으로 확정 | `_p1_lock_standard_scope_false_positive` 와 `_judge_document` 의 positives 제거 블록을 삭제. `P1_lock_decision_context` 양성 근거는 그대로 유지 |
| D3 본문 규칙 | 서약서·결격사유·법령 인용·재입찰 유찰 시 수의시담·타 법령 인용만으로도 비적격 확정 | 보류 문서에서도 공고 제목이나 입찰방법·계약방법 칸이 방식을 직접 밝힐 때만 확정 |
| D3 파일명 규칙 | 파일명에 `수의계약`, `카탈로그계약` 문자열이 있으면 확정 | 파일명이 공고 제목·안내 제목으로 방식을 직접 밝히고 확인서·서약·특수조건 등이 아닐 때만 확정 |
| 상세 판정 버전 | `_method_reclass_context` 가 버전을 가리지 않고 가장 최근 행을 읽어 비교용 새 버전 결과가 먼저 표시 | `rule_version == RULE_VERSION` 조건으로 운영 버전 행만 질의 1회로 읽음 |

P1 필터는 없애는 쪽을 택했다. 필터를 지지하던 유일한 정답 근거 `R25BK01019819` 는
`.cache/q1b_gold/raw_results.json` 의 자동 분류 `mention_only` 라벨이고, 원문에는
"낙찰자가 없는 경우 같은 기준 제5조제3항에 따라 재공고한다"는 문장도 있다.
"진짜 협상 계약을 원문이 직접 밝힐 때만" 필터를 좁히는 것보다 필터를 없애
기준명 인용만으로 뒤집히지 않게 하는 쪽이 가장 단순하고 안전하다.
`R25BK00568662`, `R25BK01254672`, `R26BK01408646` 처럼 총액입찰·적격심사 대상·세부평가기준·
종합평점 미달 문구가 있는 공고가 다시 `qualification` 을 유지한다.

D3 규칙은 `80863367` 이 새로 맞힌 정답 가운데 원문이 방식을 직접 말하는 문장을 유지한다.
예를 들어 `「지적확정측량 업무수행자 선정 심사표」에 의거 ... 고득점자 순으로 ... 선정`,
`견적서 제출 수의계약 안내공고`, `○ 입찰방법 : 수의계약`, `2단계 경쟁(규격-가격 분리 동시입찰)`,
`카탈로그계약` 을 입찰방법 칸·제목에 둔 문장은 계속 비적격으로 확정한다.
반면 아래 문장은 방식 자체를 밝히지 않으므로 보류(`undetermined`)로 남긴다.

- `입찰, 낙찰, 수의 시담, 계약체결 등과 관련하여 금품을 제공하지 않겠습니다.`
- `지방자치단체 수의계약 운영요령에 규정한 결격사유에 해당하지 않습니다.`
- `계약 담당자는 제25조(수의계약에 의할 수 있는 경우)에 따라 계약할 수 있다.`
- `재입찰에서도 낙찰자가 결정되지 아니할 경우 최저가 투찰자 순으로 수의 시담하여 낙찰자를 결정할 수 있다.`
- `제출서류: 6. 서울특별시교육청 수의계약 통합서약서 1부(서식 붙임)`
- `상기 수의계약 건과 관련하여 당사는 퇴직자 영입현황을 확인합니다.`

---

## 2. 코드 변경

| 파일 | 함수 | 변경 |
| --- | --- | --- |
| `src/app/services/method_reclass_rules.py` | `_p1_lock_standard_scope_false_positive` | 삭제 |
| `src/app/services/method_reclass_rules.py` | `_judge_document` | positives 에서 P1 필터로 빼던 블록 삭제 |
| `src/app/services/method_reclass_rules.py` | `_d3_explicit_other_method`, `_d3_filename_other_method` | 제목·입찰방법 칸·직접 선정 문장·공고 제목 파일명만 인정하도록 축소. 제목 표시는 `안내`·`전자시담`까지만 두고 고득점자 순은 선정·결정·낙찰 문맥일 때만 인정. `카탈로그평가서` 파일명은 제목 근거로 인정 |
| `src/app/services/bid_queries.py` | `_method_reclass_context` | `model.rule_version == RULE_VERSION` 조건과 최신순 `limit(1)` 로 운영 판정 버전 행만 읽음. 질의 횟수는 1회 유지 |
| `tests/test_detail_reclass_provenance_20261203.py` | `provenance_bids` | 시드의 `rule_version` 을 `RULE_VERSION` 으로 변경(단언 유지) |
| `tests/test_manual_eval_pin_ui_text_20261208.py` | `detail_bids` | 시드의 `rule_version` 을 `RULE_VERSION` 으로 변경(단언 유지) |
| `tests/test_reclass_gold_errors_20261221.py` | P1·D3 시험 | 승인 범위에서 잘못된 기대값만 원문 근거로 정정 |
| `tests/test_reclass_p1_filter_fix_20261223.py` | 신규 | 기준 코드에서 실패하는 회귀 시험 추가 |

`RULE_VERSION` 은 `r20-20261220` 을 그대로 둔다. 규칙 3건 승격과 새 버전 발급은 별도 작업이다.

---

## 3. 전수 비교

운영 DB 에는 SELECT 만 보내고, 저장된 r20 판정 23,886건과 수정 코드의 판정을 비교했다.
`.cache/exp/reclass_p1_fix_compare_20261223/compare_full.py` 가
`scripts/judge_shadow_load.py` 의 `_method_source_rows`, `_method_targets`, `load_cached_notice` 와
`judge_notice_texts` 경로를 읽기 전용으로 재사용했고, 텍스트는 주 저장소 `data/text_store` 만 읽었다.
`judge_shadow_load.py --execute` 는 실행하지 않았다. 3개 프로세스(`nice -n 10`)로 나눠 실행했다.

| 항목 | 값 |
| --- | --- |
| r20 저장 판정 전체 | 23,886건 |
| 비교 완료 | 23,870건 |
| 텍스트 저장소 부재로 제외 | 16건(모두 저장 r20 판정 `undetermined`, 인용 없음) |
| 대상 누락(`missing_targets`) | 0건 |
| 판정 변경 | 11건 |
| 적격 → 비적격 | **0건** |
| 보류 → 비적격 | 11건 |
| 보류 → 적격 | 0건 |
| 비적격 → 적격 / 비적격 → 보류 / 적격 → 보류 | 0건 |

| 판정 | r20 저장 | 수정 코드 |
| --- | --- | --- |
| `qualification` | 17,411 | 17,411 |
| `not_qualification` | 6,267 | 6,278 |
| `undetermined` | 192 | 181 |

제외한 16건은 모두 텍스트가 없어 판정 자체가 불가능한 공고이다.
`R26BK01312493_000`, `R26BK01331927_000`, `R26BK01345873_000`, `R26BK01347795_000`,
`R26BK01372832_000`, `R26BK01382864_000`, `R26BK01383165_000`, `R26BK01383473_000`,
`R26BK01386985_001`, `R26BK01389574_000`, `R26BK01416776_000`, `R26BK01458482_002`,
`R26BK01511927_000`, `R26BK01556841_000`, `R26BK01578895_000`, `R26BK01651811_000`.

### 3.1 기준명 인용과 최저가격 결정 문장 동시 출현

같은 23,886건 원문에서 `최저가격으로 낙찰자 결정` 문장만 있는 공고는 8건(텍스트 부재 16건 제외)이고,
그중 기준명 인용이 함께 있는 공고는 1건이다. `_STANDARD_SCOPE_NEGOTIATION` 에 맞는 기준명 인용은 0건,
`적격심사`와 `낙찰자결정기준`·`적격심사세부기준`을 함께 적은 일반 기준명 인용은 1건이다.

| 공고번호 | 차수 | r20 저장 | 수정 후 | 원문 인용 |
| --- | --- | --- | --- | --- |
| `R25BK00646137` | 001 | `qualification` | `qualification` (`P1_pass_threshold`) | 2) 예정가격의 84.245%이상 최저가격으로 낙찰자를 결정하며 동일가격 입찰자가 2인 이상일 때는 수행능력평가점수가 최고인 자를 낙찰자로 결정하며, 수행능력 평가점수도 동일한 경우에는 추첨으로 낙찰자를 결정합니다. |

이 공고는 같은 문서에 `조달청 일반용역 적격심사 세부기준 [별표 7]` 인용과
`종합평점이 적격통과점수(85점 이상)에 미달하는 입찰자` 문장이 함께 있다.
원문상으로는 예정가격의 84.245% 이상 최저가격 낙찰자 결정 문장이 있어 최저가 낙찰 성격이 있으나,
r20 저장 판정과 수정 후 판정 모두 `qualification` 이므로 이번 수정의 적격→비적격 0건 조건과 충돌하지 않는다.
이 1건은 기준명 인용과 최저가 낙찰 문장이 섞인 잔여 사례로 기록하며, 별도 정답 검수 없이 비적격으로 뒤집지 않는다.

---

## 4. 보류에서 비적격으로 바뀐 11건

11건 모두 원문이 방식을 직접 밝힌 경우이며, 약한 인용이나 서약서 문장은 없다.

| 번호 | 공고번호 | 차수 | 분류 | 판정 변경 | 새 rule_id | 위치 | 원문 인용 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `R25BK00608658` | 000 | Servc | undetermined → not_qualification | `D3_other_method_high_score` | 문단 182 | 방역소독 민간위탁 수탁자 선정방법은 소독수행능력 50점 + 가격입찰 50점으로 100점 만점으로 하여 합산점수가 80점 이상인 자로서 최고 득점자 순위별로 9개 업체를 선정하며 최고 득점자가(차 순위별 최고 득점자 포함) 동일할 경우에는 방역소독 수행능력 평가 고득점 업체, 민간위탁 적격자 심사위원회 심사점수 고득점 업체, 방역소독 수행능력평가표 중 방역장비 보유 및 성능 평가 고득점 |
| 2 | `R25BK00996260` | 000 | Servc | undetermined → not_qualification | `D3_other_method_high_score` | 문단 38 | 평가는 우리군에서 작성한 기준에 의해 수행하며, 평가결과 동점자가 발생할 경우에는 기술 분야의 고득점자로 결정하고, 기술 분야에서도 동점자가 발생할 경우 경제성 분야의 고득점자 순으로 결정합니다. |
| 3 | `R25BK01223011` | 004 | Servc | undetermined → not_qualification | `D3_other_method_private_contract` | 문단 0 | 폐기물처리용역 수의계약 견적 제출 안내 공고 |
| 4 | `R25BK01223665` | 000 | Servc | undetermined → not_qualification | `D3_other_method_high_score` | 쪽 3 | 서류와 면접심사로 적격여부를 심사하여 고득점자 순에 의하여 낙찰자를 결정합니다. |
| 5 | `R26BK01365680` | 000 | Servc | undetermined → not_qualification | `D3_other_method_private_contract` | 쪽 1 | 견적서 제출 수의계약 안내공고 가. |
| 6 | `R26BK01396966` | 000 | Servc | undetermined → not_qualification | `D3_other_method_private_contract` | 쪽 1 | 견적서 제출 수의계약 안내공고(재공고) 가. |
| 7 | `R26BK01528022` | 000 | Servc | undetermined → not_qualification | `D3_other_method_high_score` | 문단 55 | 「지적확정측량 업무수행자 선정 심사표」 에 의거 심사에 따른 평가점수 평점이 고득점자 순으로 지적확정측량 업무수행자 선정 |
| 8 | `R26BK01549630` | 000 | Servc | undetermined → not_qualification | `D3_other_method_high_score` | 문단 68 | 평가는 우리군에서 작성한 기준에 의해 수행하며, 평가결과 동점자가 발생할 경우에는 기술 분야의 고득점자로 결정하고, 기술 분야에서도 동점자가 발생할 경우 경제성 분야의 고득점자 순으로 결정합니다. |
| 9 | `R26BK01596579` | 000 | Servc | undetermined → not_qualification | `D3_other_method_high_score` | 문단 52 | 「지적확정측량 업무수행자 선정 심사표」에 의거 심사에 따른 평가점수 평점이 고득점자 순으로 지적확정측량 업무수행자 선정 |
| 10 | `R26BK01629431` | 000 | Servc | undetermined → not_qualification | `D3_other_method_high_score` | 문단 56 | 「지적확정측량 업무수행자 선정 심사표」 에 의거 심사에 따른 평가점수 평점이 고득점자 순으로 지적확정측량 업무수행자 선정 |
| 11 | `R26BK01752396` | 000 | Servc | undetermined → not_qualification | `D3_other_method_high_score` | 문단 52 | 「지적확정측량 업무수행자 선정 심사표」에 의거 심사에 따른 평가점수 평점이 고득점자 순으로 지적확정측량 업무수행자 선정 |

- `D3_other_method_high_score` 8건, `D3_other_method_private_contract` 3건이다.
- 11건 모두 r20 저장 판정이 `undetermined` 였으므로 "적격 → 비적격 0건" 조건과 충돌하지 않는다.
- 정답 세트의 `R26BK01752396` 처럼 원문이 고득점자 순 선정을 직접 밝히는 개선은 유지한다.
  반면 `R25BK01019819` 는 약한 `mention_only` 라벨에 기대어 비적격으로 뒤집었던 것을 되돌려
  `qualification` 을 유지한다. 서약서·확인서·법령 인용으로 확정하던 D3 오탐도 더 이상 비적격으로 확정하지 않는다.

### 4.1 q1b 정답 세트 240건 점수

같은 `.cache/q1b_gold/raw_results.json`·`.cache/q1b_gold/texts` 로 커밋 `80863367` 이전, 이후, 이번 수정 후를 평가했다.

| 시점 | 맞힌 건수(오류 제외) | 오류 | TP | FP | TN | 정답 음성 보류 | precision | recall |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `80863367` 이전 | 208 / 240 | 32 | 67 | 1 | 139 | 31 | 0.9853 | 1.0 |
| `80863367` 이후 | 218 / 240 | 22 | 67 | 0 | 149 | 22 | 1.0 | 1.0 |
| 수정 후 | 214 / 240 | 26 | 67 | 1 | 145 | 25 | 0.9853 | 1.0 |

- 수정 후 점수는 80863367 이전 기준선과 같은 오류 수준으로 돌아온다. `80863367` 이 줄인 10건은
  서약서·확인서·법령 인용 같은 약한 문장을 비적격으로 확정한 오탐이었다.
- 남은 오탐 1건은 `R25BK01019819_000` 의 `mention_only` 자동 라벨이며, 원문은 기준명 인용과
  전자입찰 동점자 추첨 문장뿐이므로 `qualification` 유지가 타당하다.
- 정답 양성 67건과 정답 hold 2건의 방향은 세 시점 모두 동일하다.

---

## 5. 약한 문장 보류 검증

`tests/test_reclass_p1_filter_fix_20261223.py` 는 아래 문장을 `judge_notice_texts` 에 직접 넣어
모두 `undetermined` 로 남는지 확인한다(기준 코드에서는 `not_qualification` 으로 실패).

| 유형 | 입력 문장 | 결과 |
| --- | --- | --- |
| 청렴 서약 | `입찰, 낙찰, 수의 시담, 계약체결 등과 관련하여 금품을 제공하지 않겠습니다.` | undetermined |
| 결격사유 | `지방자치단체 수의계약 운영요령에 규정한 결격사유에 해당하지 않습니다.` | undetermined |
| 법령 인용 | `계약 담당자는 제25조(수의계약에 의할 수 있는 경우)에 따라 계약할 수 있다.` | undetermined |
| 유찰 시 수의시담 | `재입찰에서도 낙찰자가 결정되지 아니할 경우 최저가 투찰자 순으로 수의 시담하여 낙찰자를 결정할 수 있다.` | undetermined |
| 제출서류 서약서 | `제출서류: 6. 서울특별시교육청 수의계약 통합서약서 1부(서식 붙임)` | undetermined |
| 퇴직자 확인서 | `상기 수의계약 건과 관련하여 당사는 퇴직자 영입현황을 확인합니다.` | undetermined |
| 유찰 대체 문장 | `유찰된 경우 1회에 한하여 재입찰을 실시하며, 재입찰 시에도 유찰될 경우 수의계약으로 처리할 수 있다.` | undetermined |

반대로 입찰방법 칸(`○ 입찰방법 : 수의계약`, `○ 입찰방법 : 카탈로그계약`, 2단계 경쟁),
공고 제목(`용역 수의(소액)계약 전자시담 안내 공고서`), 직접 선정 문장(고득점자 순 선정),
공고 제목 파일명(`수의계약 가격협상 안내.hwp`)은 계속 `not_qualification` 으로 확정한다.

---

## 6. 상세 화면의 판정 버전 차단

`src/app/services/bid_queries.py` 의 `_method_reclass_context` 는
`model.rule_version == RULE_VERSION` 조건을 질의에 추가하고 `judged_at DESC, id DESC` 로 최신 1건만 읽는다.
질의 횟수는 기존과 같이 상세 조회당 1회다.

- 운영 `r20-20261220` 행이 있는데 비교용 `r21-20261223` 행이 더 최근이어도 상세는 r20 행의 판정·인용·버전을 표시한다.
- 운영 행이 없고 비교용 새 버전 행만 있는 공고는 상세 재분류 블록을 만들지 않는다(다른 버전 행 누출 없음).
- `tests/test_reclass_p1_filter_fix_20261223.py::test_detail_reads_only_operational_rule_version` 이 두 경우를 고정한다.
- 기존 회귀 픽스처 `tests/test_detail_reclass_provenance_20261203.py` 와
  `tests/test_manual_eval_pin_ui_text_20261208.py` 는 시드의 `rule_version` 만 `RULE_VERSION` 으로 바꿨고 단언은 유지했다.

---

## 7. `judge_snapshot_diff.py` 스냅샷이 변경을 잡지 못한 이유

`docs/analysis/reclass_gold_errors_20261221.md` 8장의 스냅샷 변경 0건은 이번 오류를 부정하는 증거가 아니다.
`scripts/judge_snapshot_diff.py` 의 `collect_judgments` 는
`scripts/report_rule_coverage.py` 의 `_to_record` 만 호출하고, `_to_record` 는
`resolve_evaluation_rule_from_raw_data` 로 raw_data 의 평가기준 규칙 해석 결과만 만든다.
`snapshot_row` 와 `classify_result` 는 그 결과의 `scope`, `rule_id`, `block_code` 만 스냅샷에 적는다.

이 경로는 `judge_notice_texts`(첨부 원문 텍스트 기반 낙찰방법 재판정)를 호출하지 않고,
`notice_method_reclassifications` 의 `verdict`·D3/P1 규칙 결과도 스냅샷 열에 담지 않는다.
게다가 기본 조회 조건은 `category=Servc`, `method_code=낙030001` 이라 문제가 집중된 다른 낙찰방법 코드를 거른다.
따라서 P1 필터 삭제나 D3 축소처럼 텍스트 재분류 규칙만 바꾼 변경은 이 스냅샷에서 항상 0건으로 보인다.
이번 수정의 검증은 스냅샷 대신 저장 판정 23,886건 전수 비교와 직접 판정 시험으로 했다.

---

## 8. 시험 정정 내역

승인 범위에서 잘못된 기대값만 원문 근거와 함께 바로잡았다. 다른 시험의 단언은 약화하지 않았다.

| 시험 | 이전 기대 | 정정 후 | 근거 |
| --- | --- | --- | --- |
| `test_p1_lock_standard_citation_is_not_qualification` | `not_qualification`, rule_id != P1 | `qualification` | 기준명 인용 문장과 동점자 추첨 문장만으로 뒤집을 수 없다 |
| D3 약한 문장 2건(`용역개요` 서약서, `퇴직자영입현황확인서`) | `not_qualification` | `test_weak_method_mentions_stay_undetermined` 로 분리해 `undetermined` | 서약서·확인서 문구는 방식을 밝히지 않는다 |
| `test_catalog_contract_file_becomes_negative` 픽스처 | 파일명 `디지털서비스 카탈로그계약 특수조건.hwp` + 특수조건 문장 | `공고문.hwp` + `○ 입찰방법 : 카탈로그계약` 문장 | D3 기준상 입찰방법 칸이 방식을 직접 밝히는 경우만 확정 |
| `tests/test_reclass_rules_harden_20261221.py` P1 시험 2개 파라미터 | `not_qualification`, `price_only`, `negative_price_only` | `qualification`, `qualification_decision`, `P1_lock_decision_context` | `80863367` 직후 커밋 `9b5ccc34` 가 삭제한 필터가 하던 일을 그대로 고정한 시험이라 기준명 인용만으로 뒤집지 않는다 |
| `tests/test_reclass_rules_harden_20261221.py` 문장 1건 | `평가서: 카탈로그평가서 제출` 을 `not_qualification` | 별도 시험으로 분리해 `undetermined` | 평가서 제출 문구는 공고 제목·입찰방법 칸이 아니므로 D3 확정 대상이 아니다 |

새 시험 `tests/test_reclass_p1_filter_fix_20261223.py` 는 기준 코드에서 단언 실패하고 수정 코드에서 통과한다.
시험 파일 안에서만 새 심볼을 import 해 기준 코드에서 수집 오류가 나지 않는다.

---

## 9. 검증 결과

| 점검 | 결과 |
| --- | --- |
| `uv run pytest tests/ -q -m 'not data_assets'` | 15,789 passed, 52 skipped, 2 xfailed (229.41s) |
| `uv run mypy src` | Success: no issues found in 226 source files |
| `python3 scripts/validate_agent_rules.py --quiet` | 23/23 통과 |
| `uv run ruff check` (수정 파일) | All checks passed |
| 저장 판정 전수 비교 | 23,886건 중 23,870건 비교, 적격→비적격 0건, 보류→비적격 11건, 제외 16건 |
| q1b 정답 세트 240건 | 수정 후 214/240, 오류 26, TP 67, FP 1, TN 145, 보류 25 |

---

## 10. 남은 작업

- `RULE_VERSION` 은 `r20-20261220` 유지다. 규칙 3건 승격과 새 판정 버전 발급은 코디네이터 별도 브랜치에서 한다.
- 텍스트 저장소가 비어 비교하지 못한 16건은 모두 r20 저장 판정이 `undetermined` 이며 인용이 없다.
  텍스트 추출 보강 없이 규칙으로 판정할 수 없으므로 이번 변경에서는 보류로 둔다.
- `tests/test_data_preservation.py` 의 격리 워크트리 자산 부재 실패 2건은 데이터 자산 예외로 정상이다.
