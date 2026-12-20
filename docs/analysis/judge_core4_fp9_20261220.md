# 낙찰방법 재판정 P1·P2·P3·P4 잔여 9건 수정

> 작성일: 2026-12-20
> 상태: active
> 작업 캡슐: `.orca/capsules/task_7aeaa2ad6b10_rework/capsule.yaml`

## 1. 요약

4개 업종 키 없음 잔여 가운데 판정 규칙 오탐 8건과 사용자 결정 1건(안광학 상충을 적격심사로 확정)을 판정 규칙 수정으로 풀었습니다.

- 같은 공고 안에 명시 기준 인용(조달청 일반용역 적격심사 세부기준 별표·조문 지목, 적격심사 낙찰제 문장)이 있으면 상투 음성 문단(동일가격 자동추첨, 협상예규 첨부목록, 제출 조항, 문서 제출 상투구)보다 우선하도록 `src/app/services/method_reclass_rules.py`를 수정했습니다.
- 대상 9건 전이가 모두 원문 지목 기준 키로 판정되었습니다(P1 6건 qualification, P2·P3 3건 `undetermined/standard_name_only` + 조달청 키, P4 1건 qualification + 기관 키).
- 전체 판정 비교(24,530건)에서 전이 30건(대상 9건, 대상 밖 21건)이 나왔고, 대상 밖 qualification 전이 3건도 원문이 기준을 명시 지목했습니다. 원문 지목 없이 적격심사로 바뀐 공고는 없어 규칙을 추가로 좁히지 않았습니다.

## 2. 변경 내용

### 2.1 코드

변경 파일은 `src/app/services/method_reclass_rules.py` 하나이며 `RULE_VERSION`, 기관 규칙 레지스트리, 업종 낱말, 플러그인(`src/app/services/judge/plugins/method_reclass.py`)은 수정하지 않았습니다.

| 항목 | 내용 |
| --- | --- |
| 명시 기준 인용 판별 | `_text_has_explicit_criteria_citation`, `_document_has_explicit_criteria_citation` 추가. 조달청 기준(별표·조문 지목 포함) 인용, 명칭에 `적격심사`가 들어간 기준의 적용·의거·낙찰자 결정 문맥, `적격심사낙찰제` 문장을 인용으로 봅니다. |
| 넓은 인용 창 | `_wide_citation_standard_matches`로 표준 매칭 창 밖의 조달청 기준 별표·조문 지목을 인용으로 엽니다. |
| 판본 지목 | `_PPS_CITED_EDITIONS`에 조달청 공고 제2026-606호 판본을 추가해 원문이 판본을 밝히면 같은 세부유형의 판본 키로 옮깁니다. |
| 상투 음성 문단 제외 | `_negotiation_hit_is_boilerplate`, `_r7_quote_is_boilerplate`로 `협상에의한계약 또는 2단계경쟁입찰` 공동계약 제출 조항, `(계약예규) 협상에 의한 계약체결기준` 첨부목록, 동일가격 자동추첨 문단을 협상·기준 음성 근거에서 뺍니다. |
| 상투 제출·보증 조항 완화 | 같은 공고 공고문 계열 문서에 명시 기준 인용이 있으면 `N4_submission_clause`, `negative_boilerplate_contract`, `negative_boilerplate_documents`를 확정 음성 근거로 쓰지 않습니다. |
| 공고문 지목 우선 | `_notice_criteria_takes_precedence`로 과업지시서에만 협상 병기가 있고 공고문이 기준을 지목한 경우 공고문 지목을 우선합니다. |

### 2.2 시험

`tests/test_judge_core4_fp9_20261220.py`에 대상 문형별 단언 8건과 보존 단언(진짜 협상·최저가 공고 유지) 1건을 추가했습니다. 기준 코드(`main`)에서 8건이 단언 실패하고 작업 코드에서 9건 모두 통과하는 것을 확인했습니다.

- 작업 코드: `uv run pytest tests/test_judge_core4_fp9_20261220.py -q` → `9 passed`
- 기준 코드(`main`의 `method_reclass_rules.py`를 선적재한 대조 실행): `8 failed, 1 passed`

## 3. 전체 판정 비교 증거

증거 디렉터리는 `.orca/evidence/judge_core4_fp9/`이며 커밋 대상이 아닙니다. 공유 텍스트 저장소의 공고문 텍스트를 규칙 코드만 바꿔 두 번 재판정한 결과입니다.

| 파일 | 행 수 | 내용 |
| --- | ---: | --- |
| `meta.tsv` | 24,530 | 텍스트 저장소 공고 메타(공고일·추정가격·등록 기준·등록 낙찰방법명) |
| `before_reclass.tsv` | 24,530 | 기준 코드 `judge_notice_texts` 재판정 결과 |
| `after_reclass.tsv` | 24,530 | 작업 코드 `judge_notice_texts` 재판정 결과 |
| `transitions.tsv` | 30 | before/after 판정·사유·규칙·키·인용이 달라진 행 |
| `summary.txt` | - | 전이 집계(대상 9, 대상 밖 21, `lost_keys=0`, `new_keys=0`) |
| `before.tsv` / `after.tsv` | 28,113 | `judge_snapshot_diff.py` 스냅샷 비교(0건 변동, 아래 3.3 참조) |

대상 9건 판정 결과입니다.

| 공고번호_차수 | 이전 판정 | 이후 판정 | 이후 규칙 키 |
| --- | --- | --- | --- |
| `R26BK01305549_001` | not_qualification / negotiation / R7-2_other_method | qualification / qualification_decision / P1_lock_decision_context | `SERVC_QUAL_POST_20260526_ATTACH_10` |
| `R26BK01321469_000` | not_qualification / negotiation / R7-2_other_method | qualification / qualification_decision / P1_lock_decision_context | `SERVC_QUAL_POST_20260526_ATTACH_01` |
| `R26BK01435289_000` | not_qualification / boilerplate / negative_boilerplate_contract | undetermined / standard_name_only / D1_standard_only | `SERVC_QUAL_POST_20260526_ATTACH_01` |
| `R26BK01443496_000` | not_qualification / negotiation / R7-2_other_method | qualification / qualification_decision / P1_lock_decision_context | `SERVC_QUAL_POST_20260526_ATTACH_01` |
| `R26BK01759021_000` | not_qualification / negotiation / R7-2_other_method | qualification / qualification_decision / P1_lock_decision_context | `SERVC_QUAL_POST_20260526_ATTACH_01` |
| `R26BK01777186_000` | not_qualification / negotiation / R7-2_other_method | qualification / qualification_decision / P1_lock_decision_context | `SERVC_QUAL_POST_20260526_ATTACH_10` |
| `R26BK01811857_000` | undetermined / conflict / D5_mixed_system | qualification / qualification_decision / P1_lock_decision_context | `SERVC_INST_KAOIF_20261111_DAEGU223_SIMPLE_LABOR` |
| `R26BK01878250_000` | not_qualification / boilerplate / N4_submission_clause | undetermined / standard_name_only / D1_standard_only | `SERVC_QUAL_POST_20260526_ATTACH_01` |
| `R26BK01906074_000` | not_qualification / boilerplate / negative_boilerplate_documents | undetermined / standard_name_only / D1_standard_only | `SERVC_QUAL_POST_20260526_ATTACH_01` |

`R26BK01305549_000`은 기준 코드에서도 이미 `qualification / P1_lock_decision_context / SERVC_QUAL_POST_20260526_ATTACH_10`이어서 전이로 잡히지 않았고 같은 공고의 001 차수만 전이했습니다. `R26BK01811857_000`은 안광학 상충 건으로 공고문 지목 기준과 기관 레지스트리 키(`SERVC_INST_KAOIF_20261111_DAEGU223_SIMPLE_LABOR`)가 최종 확정되었습니다.

## 4. `judge_snapshot_diff.py`가 0건인 이유

`.orca/evidence/judge_core4_fp9/diff.txt`의 28,113행 0건 변동은 이번 수정 대상이 그 도구의 측정 범위 밖이기 때문입니다. `scripts/judge_snapshot_diff.py`의 `collect_judgments`는 `scripts/report_rule_coverage.py`의 `classify_result`·`_to_record`를 거쳐 `resolve_evaluation_rule_from_raw_data`로 적격심사 평가기준 규칙 해석 결과(`scope`, `rule_id`, `block_code`)를 덤프합니다. `judge_notice_texts`(텍스트 기반 낙찰방법 재판정)는 호출하지 않습니다. 따라서 같은 규칙 코드 변경에도 이 도구는 전부 0건으로 나옵니다.

또한 이 도구는 운영 DB 적재값을 그대로 덤프하는 것이 아니라 매 실행마다 DB `bid_announcements.raw_data`에서 평가기준 규칙을 다시 계산합니다. 재판정 결과를 DB에 저장하는 작업은 이번 범위가 아니므로 어느 쪽이든 스냅샷 비교로는 이번 변경을 볼 수 없습니다. 측정 계층이 다른 도구이므로 낙찰방법 재판정 전체 비교는 `compare_reclass.py`의 `before_reclass.tsv`/`after_reclass.tsv`를 사용했습니다.

두 파일의 행 수 차이(28,113 대 24,530)는 모집단 차이입니다. `before.tsv`는 DB 조회 조건(최근 12개월, 업무구분 Servc, 낙찰방법코드 낙030001)을 적용한 공고 차수 28,113건이고, `before_reclass.tsv`는 공유 텍스트 저장소의 전체 공고 텍스트 캐시 24,530건입니다. 두 모집단의 교집합은 8,881건입니다.

## 5. 대상 밖 전이 21건 검증

### 5.1 전이 유형별 집계

| 이전 판정 | 이후 판정 | 건수 | 공고번호_차수 |
| --- | --- | ---: | --- |
| undetermined / standard_name_only / D1_standard_only | undetermined / standard_name_only / D1_standard_only | 5 | `R25BK00639940_000`, `R26BK01328807_000`, `R26BK01341531_000`, `R26BK01341531_001`, `R26BK01343209_000` |
| not_qualification / price_only / R14-2_limited_low_price | undetermined / standard_name_only / D1_standard_only | 2 | `R25BK00578580_000`, `R25BK00701951_000` |
| not_qualification / boilerplate / negative_boilerplate_contract | undetermined / standard_name_only / D1_standard_only | 2 | `R25BK00841685_000`, `R25BK01241966_000` |
| not_qualification / boilerplate / negative_boilerplate_documents | undetermined / standard_name_only / D1_standard_only | 2 | `R26BK01529634_000`, `R26BK01544140_000` |
| not_qualification / boilerplate / negative_boilerplate_documents | not_qualification / boilerplate / negative_boilerplate_ineligible | 2 | `R26BK01680099_000`, `R26BK01726855_000` |
| undetermined / conflict / D5_mixed_system | qualification / qualification_decision / P1_lock_decision_context | 2 | `R26BK01790559_000`, `R26BK01822613_000` |
| qualification / qualification_decision / R7-3_qualification_context | qualification / qualification_decision / P1_screening_composite_score | 2 | `R26BK01837272_000`, `R26BK01860837_000` |
| not_qualification / boilerplate / negative_boilerplate_contract | not_qualification / price_only / R14-2_limited_low_price | 1 | `R25BK00575222_001` |
| not_qualification / boilerplate / N4_submission_clause | undetermined / standard_name_only / D1_standard_only | 1 | `R25BK01237685_000` |
| not_qualification / boilerplate / N4_submission_clause | not_qualification / price_only / R7-1_low_price | 1 | `R25BK01247822_000` |
| not_qualification / negotiation / R7-2_other_method | qualification / qualification_decision / P1_lock_decision_context | 1 | `R26BK01568206_000` |

`undetermined` 5건은 판정과 규칙 키는 그대로이고 인용 문단·별표 참조만 바뀐 행입니다(예: `R26BK01341531_000` 별표 2 → 별표 1). `negative_boilerplate_documents` 2건은 상투 문서 제출 문단 대신 다른 상투 음성(`negative_boilerplate_ineligible`)이 선택된 행으로 확정 음성은 유지됩니다. `qualification` 2건은 `R7-3_qualification_context`에서 `P1_screening_composite_score`로 규칙 ID만 정리되었고 판정과 키는 유지됩니다.

### 5.2 qualification으로 바뀐 대상 밖 3건

원문이 기준을 지목했는지 확인했습니다. 3건 모두 기준명과 별표를 직접 인용하고 있어 규칙을 좁히지 않았습니다.

| 공고번호_차수 | 이전 → 이후 | 원문 지목 근거 |
| --- | --- | --- |
| `R26BK01790559_000` | D5_mixed_system → qualification / P1 / `SERVC_INST_KAOIF_20261111_DAEGU223_SIMPLE_LABOR` | 붙임 1. 입찰공고문 쪽 4 L15~L16 "가격으로 입찰한 자 순으로 대구광역시 일반용역 적격심사 세부기준(예규 제223호) 별표1의 추정가격 2억원 이상에 따라 심사하여 낙찰자를 결정합니다." 공고문 쪽 2 L14 "적격심사대상 용역". 과업지시서 쪽 2 L6에 "제한경쟁입찰(협상에 의한 계약), 적격심사낙찰제" 병기. |
| `R26BK01822613_000` | D5_mixed_system → qualification / P1 / `SERVC_INST_KAOIF_20261111_DAEGU223_SIMPLE_LABOR` | 위와 같은 문형. 공고문 쪽 4 L15~L16 "대구광역시 일반용역 적격심사 세부기준(예규 제223호) 별표1" 지목, 공고문 쪽 2 L14 "적격심사대상 용역". |
| `R26BK01568206_000` | R7-2_other_method → qualification / P1 / `SERVC_QUAL_POST_20260526_ATTACH_01` | 공고서 쪽 1 L60 "조달청 일반용역 적격심사 세부기준 제5조 제1항 제2호 [별표2] (시설분야용역 적격심사: 추정가격 5억원 미만)". 과업지시서 문단 129 동일 지목. 등록 낙찰방법명도 "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만". |

### 5.3 negative → price_only 2건

| 공고번호_차수 | 이전 → 이후 | 원문 인용 및 근거 |
| --- | --- | --- |
| `R25BK00575222_001` | negative_boilerplate_contract → price_only / `R14-2_limited_low_price` | 공고문.hwp 문단 34 "낙찰자 결정은 “가”항의 예정가격에 대한 낙찰하한율(87.745%) 이상 최저가로 입찰한 자의 순으로 적격심사를 실시하고, 적격심사 대상자는 통보받은 날부터 7일 이내 심사에 필요한 서류를 제출하여야 함". 등록 낙찰방법명 "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)"이며 문서에 종합평점·배점 신호가 없어 `_r14_limited_low_price`가 제한적 최저가로 회복했습니다. |
| `R25BK01247822_000` | N4_submission_clause → price_only / `R7-1_low_price` | 공고문.hwp 문단 26 "예정가격 이하로서 예정가격 대비 견적가격을 88% 이상으로 제출한 자 중 최저가격으로 제출한 자부터 순서대로 지방자치단체 입찰 및 계약 집행기준 제5장 수의계약 운영요령 <별표1> 배제사유 중 어느 하나에도 해당하지 않는 자를 계약상대자로 결정합니다." 견적제출 공고이고 등록 낙찰방법명도 제한적최저가(낙찰하한율)입니다. |

두 건 모두 N4·보증 조항 상투 음성이 아니라 실제 낙찰자 결정 문장(최저가·낙찰하한율)을 확정 근거로 되찾은 전이입니다. 5.1의 N4·보증 음성 → `undetermined` 전이 5건은 명시 기준 인용이 있는 공고에서 상투 음성만 제거되어 보류(`standard_name_only`)로 남은 행입니다.

### 5.4 진짜 협상·최저가 공고 유지

`transitions.tsv`에서 협상(`negotiation`)으로 남아 있던 공고의 전이는 `negotiation_exits=6`이며, 6건 모두 위 5.2에 해당하는 기준 명시 지목 공고(대상 5건 + `R26BK01568206_000`)입니다. 기준을 지목하지 않는 진짜 협상 공고는 협상으로 유지되었고, 기존 규칙 키를 잃은 공고(`lost_keys=0`)나 새 규칙 키가 생긴 공고(`new_keys=0`)는 없습니다. 보존 단언 시험 `test_true_negotiation_and_lowest_price_stay_negative`가 제안서 기술능력평가 후 협상 공고는 `not_qualification/negotiation`, 최저가 공고는 `not_qualification/price_only`로 남는 것을 확인합니다.

## 6. 재현 명령

```bash
uv run pytest tests/test_judge_core4_fp9_20261220.py -q
uv run mypy src/app/services/method_reclass_rules.py
python3 scripts/validate_agent_rules.py
```
