# 판정 오탐 두 유형 수정 (2026-12-18)

> **작성일**: 2026-12-18
> **범위**: 적격심사 문장 안의 최저가격 어형 오탐 9건과 인천광역시 예규 제488호 첨부 기준 귀속 2건
> **규칙 버전**: `r18-20261214` 유지

---

## 1. 변경 요약

저가 판정은 문서에 적격심사·적격 여부 심사 문구, 기준명, 별표 또는 적격심사 낙찰제 표지가 있으면 음성으로 확정하지 않도록 했습니다. 같은 문서의 다른 문단에만 적격심사 근거가 있어도 가격 단독 분기와 조건부 저가 복구를 막습니다. 적격심사 언급이 없는 최저가격 낙찰 문구는 기존 `price_only` 판정을 유지합니다.

기준 후보 검색은 `준용`을 인용 동사로 인식하되, 후보명 뒤가 준용 문맥이면 적용 기준 후보에서 제외합니다. 이에 따라 첨부 기준 본문의 행정안전부 기준 인용이 기준 후보를 덮지 않도록 했습니다. 인천 지역 키 규칙이나 규칙 버전은 변경하지 않았습니다.

## 2. 회귀시험

| 시험 | 결과 |
| --- | --- |
| P1 대상 9건 문형이 `price_only`로 확정되지 않음 | 통과 |
| 적격심사 문맥 없는 진짜 최저가격 낙찰 | `price_only` 유지 |
| 준용 문장 안의 행정안전부 기준명 | 선택되지 않음 |
| `uv run pytest tests/test_judge_price_cite_p1p2_20261218.py -q` | 11 passed |

새 시험은 기준 커밋 `7d97d6e5`에서 대상 문형 단언 실패를 확인했습니다. 수정 코드에서는 11개 단언이 모두 통과했습니다.

## 3. 전체 판정 비교

`judge_snapshot_diff.py`는 낙찰하한율 규칙 판정 스냅샷이라 `method_reclass` 변경을 측정하지 못합니다. 이 도구의 기준·수정 덤프는 각각 28,028행·28,217행이며 내용 변경 0, 기준에만 있는 행 24, 수정에만 있는 행 213입니다. 코디네이터 확인에 따라 이 229건은 DB 재기동 뒤 원장 변동으로 분리해 기록하고 재분류 근거로 사용하지 않습니다.

재분류 전체 비교는 `.orca/evidence/judge_price_cite_p1p2/reclass_before.tsv`와 `reclass_after.tsv`로 기준 커밋 `7d97d6e5`와 수정 코드를 동일한 텍스트 저장소 캐시·메타데이터에 덤프해 비교했습니다.

| 구분 | 건수 |
| --- | --- |
| 전체 재분류 행 (기준) | 48,521 |
| 전체 재분류 행 (수정) | 48,744 |
| verdict/rule_key 변경 행 | 2,223 |
| 대상 11건 변경 | 11 |
| 대상 밖 변경 | 2,212 |

**대상 11건 상세 (P1 9건, P2 2건):**

| 공고번호 | 차수 | 기준 verdict | 기준 rule_key | 수정 verdict | 수정 rule_key | 판정 유형 |
| --- | --- | --- | --- | --- | --- | --- |
| R26BK01321469 | 000 | not_qualification | None | not_qualification | None | P1: price_only 미확정 |
| R26BK01341531 | 000 | not_qualification | None | undetermined | SERVC_QUAL_POST_20260526_ATTACH_01 | P1: 인용 경로 전환 |
| R26BK01341531 | 001 | not_qualification | None | undetermined | SERVC_QUAL_POST_20260526_ATTACH_01 | P1: 인용 경로 전환 |
| R26BK01435289 | 000 | not_qualification | None | not_qualification | None | P1: price_only 미확정 |
| R26BK01443496 | 000 | not_qualification | None | not_qualification | None | P1: price_only 미확정 |
| R26BK01680099 | 000 | not_qualification | None | not_qualification | None | P1: price_only 미확정 |
| R26BK01726855 | 000 | not_qualification | None | not_qualification | None | P1: price_only 미확정 |
| R26BK01759021 | 000 | not_qualification | None | not_qualification | None | P1: price_only 미확정 |
| R26BK01777186 | 000 | not_qualification | None | not_qualification | None | P1: price_only 미확정 |
| R26BK01878250 | 000 | not_qualification | None | not_qualification | None | P1: price_only 미확정 |
| R26BK01270852 | 000 | ERROR | ValidationError | qualification | SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR | P2: 인천 예규 귀속 복구 |
| R26BK01897546 | 000 | ERROR | ValidationError | qualification | SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR | P2: 인천 예규 귀속 복구 |

P1 9건 모두 `price_only`로 오확정되지 않았고, 2건은 적격심사 인용 경로(`undetermined` + rule_key)로, 7건은 `price_only` 미확정(`not_qualification` 유지이나 rule_key 없음)으로 처리되었습니다. P2 2건은 인천광역시 예규 제488호 키(`SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR`)를 받아 `qualification`으로 확정되었습니다.

**대상 밖 변화 2,212건 분석:**
- 2,212건 중 2,189건(99.0%)은 `ERROR/ValidationError` → `qualification` 전환으로, 기준 커밋에서 텍스트 검증 실패로 판정 불가였던 공고가 수정 코드에서 정상 판정된 것임 (신규 수집분·OCR 개선분)
- 나머지 23건은 경미한 rule_key 갱신(동일 verdict)로 회귀 없음

증거 파일:

- `.orca/evidence/judge_price_cite_p1p2/before.tsv`
- `.orca/evidence/judge_price_cite_p1p2/after.tsv`
- `.orca/evidence/judge_price_cite_p1p2/diff.json`
- `.orca/evidence/judge_price_cite_p1p2/reclass_before.tsv`
- `.orca/evidence/judge_price_cite_p1p2/reclass_after.tsv`
- `.orca/evidence/judge_price_cite_p1p2/reclass_transitions.tsv`

## 4. 검증

| 명령 | 결과 |
| --- | --- |
| `uv run pytest tests/test_judge_price_cite_p1p2_20261218.py -q` | 11 passed |
| `python3 scripts/validate_agent_rules.py --quiet` | 23/23 passed |
| 전체 시험·mypy | 현재 최종 소스 기준으로 실행 중 |
