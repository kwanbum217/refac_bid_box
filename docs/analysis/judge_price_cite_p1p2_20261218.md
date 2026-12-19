# 판정 오탐 두 유형 수정 (2026-12-18)

> **작성일**: 2026-12-18
> **수정일**: 2026-12-20
> **범위**: 적격심사 문장 안의 최저가격 어형 오탐 9건과 인천광역시 예규 제488호 첨부 기준 귀속 2건
> **규칙 버전**: `r18-20261214` 유지

---

## 1. 변경 요약

P1 은 `price_only` 저가 확정을 막는 가드를 P1 문형으로 좁혔습니다. 한 문장 안에 `최저가격`·`최저가`·`최저입찰가격` 어형과 `적격심사`·`적격여부를심사` 가 함께 있을 때만 가드가 동작합니다. 가드 검사 문자열은 세그먼트 경계를 `.` 로 잇고, 원문 줄 중 머리글 줄은 문장 경계로 끊어 다음 줄 본문과 이어 붙이지 않습니다. 줄바꿈으로 이어진 본문 문장은 계속 이어서 검사하므로 P1 대상 9건 문형은 그대로 가드에 걸립니다. 이전 시도의 문서 전체 `별표`·기준명 가드는 제출 서류 안내나 표준 문구만으로도 `price_only` 를 억제해 대상 밖 전이를 552건 만들었으므로 제거했습니다.

또한 공고 등록 낙찰방법명(`bid_announcements.raw_data.sucsfbidMthdNm`)이 적격심사가 없는 최저가·제한적최저가 계열인 공고에서는 P1 가드를 적용하지 않습니다. 등록 낙찰방법명은 발주기관이 나라장터에 고른 외부 신호이며, 이런 공고는 문서 안 표준 문구에 적격심사 문장이 섞여 있어도 실제 낙찰방법은 최저가 계열이기 때문입니다. 한계도 분명합니다. 2025년 이전 공고의 낙찰방법명은 `공고서참조` 자리표시라 판단할 수 없으므로 가드를 끄지 않고 그대로 적용합니다. 등록명이 실제 낙찰방법과 다른 공고에서는 가드가 꺼질 수 있으므로, 등록명 신뢰도가 낮아지는 공고 유형이 확인되면 별도 보정이 필요합니다. 이번 비교 모집단의 관련 전이 552건은 모두 2025년 이후 등록명이 유효했습니다.

P2 는 기준 후보 검색에서 `준용` 문맥의 기준명을 적용 기준 후보에서 제외하도록 유지했습니다. 첨부 기준 본문의 「지방자치단체 입찰시 낙찰자 결정기준」(행정안전부 예규 제488호) 준용 문장이 기준 후보를 덮지 않습니다. 인천 지역 키 규칙이나 규칙 버전은 변경하지 않았습니다.

## 2. 회귀시험

| 시험 | 결과 |
| --- | --- |
| P1 대상 9건 문형이 `price_only`로 확정되지 않음 | 통과 |
| 머리글 줄과 다음 줄 최저가 본문이 한 문단에 있어도 `price_only`로 확정되지 않음 | 통과 |
| 줄바꿈으로 이어진 본문의 최저가격·적격심사 문장은 가드 유지 | 통과 |
| 적격심사 문맥 없는 진짜 최저가격 낙찰 | `price_only` 유지 |
| 무관한 `별표` 언급 두 문형이 `price_only` 유지 | 통과 |
| 등록 낙찰방법명이 제한적최저가인 공고의 `price_only` 유지 | 통과 |
| 준용 문장 안의 행정안전부 기준명 | 선택되지 않음 |
| `uv run pytest -q tests/test_judge_price_cite_p1p2_20261218.py` | 16 passed |

새 시험은 기준 커밋 `7d97d6e5`에서 대상 문형 단언 실패를 확인했습니다. 전량 시험과 mypy 는 코디네이터가 수행합니다.

## 3. 전체 판정 비교

기준 커밋 `7d97d6e5`와 현재 코드를 같은 원본 입력으로 비교했습니다. `git show 7d97d6e5:<경로>` 로 기준 플러그인·규칙 모듈만 메모리에 적재했고 checkout·stash 는 사용하지 않았습니다. 입력은 텍스트 저장소 공고 캐시 24,375건과 `bid_announcements` 메타데이터이며, 공고마다 텍스트를 한 번만 읽어 기준 판정과 현재 판정에 동시에 넣었습니다. 실행 명령은 `uv run python .orca/evidence/judge_price_cite_p1p2_rework/compare_reclass.py --workers 16 --reuse-inputs` 입니다. 재작업(2026-12-20)에서 머리글 줄 경계 보정 후 같은 입력으로 다시 실행해 전이 28건, 대상 공고번호 변경 9건, 대상 밖 전이 18건, 인용만 바뀐 행 0건을 그대로 확인했습니다.

| 구분 | 건수 |
| --- | --- |
| 전체 입력 행 | 24,375 |
| 기준 판정 행 (`before.tsv`) | 24,375 |
| 수정 판정 행 (`after.tsv`) | 24,375 |
| 전이 행 (`transitions.tsv`, verdict·reason·rule_key·standard·rule_id 기준) | 28 |
| 인용 문장만 바뀐 행 (`quote_only_changes`) | 0 |
| 대상 공고번호 변경 | 9 |
| 대상 공고번호 밖 전이 | 18 |

28개 전이 행은 P1 대상 9개 공고번호의 `_000` 9행과 같은 공고번호 다른 차수 `R26BK01341531_001` 1행, 그리고 대상 밖 18행입니다. 대상 11개 공고번호는 모두 입력에 있고 `targets.tsv` 에 기준·수정 판정을 남겼습니다.

**대상 P1 9건 상세:**

| 공고번호 | 차수 | 기준 판정 | 수정 판정 | 수정 rule_key |
| --- | --- | --- | --- | --- |
| R26BK01321469 | 000 | not_qualification/price_only | not_qualification/negotiation | None |
| R26BK01341531 | 000 | not_qualification/price_only | undetermined/standard_name_only | SERVC_QUAL_POST_20260526_ATTACH_01 |
| R26BK01341531 | 001 | not_qualification/price_only | undetermined/standard_name_only | SERVC_QUAL_POST_20260526_ATTACH_01 |
| R26BK01435289 | 000 | not_qualification/price_only | not_qualification/boilerplate | None |
| R26BK01443496 | 000 | not_qualification/price_only | not_qualification/negotiation | None |
| R26BK01680099 | 000 | not_qualification/price_only | not_qualification/boilerplate | None |
| R26BK01726855 | 000 | not_qualification/price_only | not_qualification/boilerplate | None |
| R26BK01759021 | 000 | not_qualification/price_only | not_qualification/negotiation | None |
| R26BK01777186 | 000 | not_qualification/price_only | not_qualification/negotiation | None |
| R26BK01878250 | 000 | not_qualification/price_only | not_qualification/boilerplate | None |

P1 9건 모두 `price_only` 확정이 사라졌고, 1건(`R26BK01341531`)은 `undetermined/standard_name_only` 인용 경로로 rule_key 가 붙었습니다. 같은 공고번호 다른 차수 `R26BK01341531_001` 도 같은 문형이라 함께 전이했습니다.

**P2 대상 2건:** `R26BK01270852_000` 과 `R26BK01897546_000` 은 기준 판정과 수정 판정 모두 `qualification` 이고 rule_key 도 양쪽 모두 `SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR` 입니다. 두 공고는 기준 커밋에서도 인천 지역 키로 수렴해 전이 행은 없으나, 준용 문장 기준명 선택 결함 자체는 회귀시험 `test_standard_quoted_only_for_adoption_is_not_selected` 로 기준 코드 실패·수정 코드 통과를 확인했습니다. 진짜 최저가 공고 `R26BK01277917_000` 은 기준·수정 모두 `not_qualification/price_only` 를 유지합니다.

### 3.1 대상 밖 전이 552건에서 18건으로 축소한 경위

재작업 1차 비교에서 대상 밖 전이는 552건이었습니다. 외부 신호인 등록 낙찰방법명을 붙여 분류했습니다.

| 구분 | 건수 |
| --- | --- |
| 1차 대상 밖 전이 | 552 |
| (a) 적격심사 계열 | 29 |
| (b) 최저가·제한경쟁 최저가 계열 | 523 |
| (c) 판단 불가 | 0 |
| 2025년 이후 유효 등록명 | 552 |
| 4개 업종 해당 | 24 (경비 13, 위생관리 14, 파견 1, 유료직업소개 0; 복수 업종 중복 포함) |

1차 552건 중 523건이 최저가 계열이어서, 가드를 P1 문형으로 좁힌 2차 비교에서는 대상 밖 전이가 27건(적격심사 18, 최저가 9)과 인용만 바뀐 행 46건(전부 최저가 계열)으로 줄었습니다. 이어서 등록 낙찰방법명이 적격심사 없는 최저가·제한적최저가 계열인 공고에는 가드를 적용하지 않도록 보정한 최종 비교에서 대상 밖 전이 18건, 인용만 바뀐 행 0건이 되었습니다.

### 3.2 최종 대상 밖 전이 18건

| 전이 유형 | 건수 |
| --- | --- |
| `not_qualification/price_only` -> `not_qualification/boilerplate` | 15 |
| `not_qualification/price_only` -> `not_qualification/negotiation` | 1 |
| `not_qualification/price_only` -> `qualification/qualification_decision` | 1 |
| `not_qualification/price_only` -> `undetermined/standard_name_only` | 1 |

최종 대상 밖 전이 18건은 모두 (a) 적격심사 계열이며 2025년 이후 등록명이 유효합니다. 4개 업종 해당은 2건입니다(`R26BK01568206_000` 경비업, `R26BK01906074_000` 건물위생관리업·경비업). 표본 원문은 다음과 같습니다.

| 공고번호 | 기준 -> 수정 | 기준 인용 / 수정 인용 |
| --- | --- | --- |
| R25BK01227112_000 | price_only -> boilerplate | `동일가격 입찰자가 2인 이상이면 ... 나라장터 자동추첨으로 낙찰자를 결정합니다.` |
| R25BK01240099_000 | price_only -> standard_name_only | 수정: `적격심사 기준: 「경기도 음식물류 폐기물 처리용역 적격심사 세부기준」` |
| R26BK01284892_000 | price_only -> qualification_decision | `495% 이상 가격으로 입찰한 자 중 최저가 입찰자 순으로 「건설엔지니어링 적격심사 ... 기준」` |
| R26BK01568206_000 | price_only -> negotiation | 기준: `예정가격 이하로서 최저가격으로 입찰한 자 순서대로 적격 여부를 심사하여 결정` |
| R26BK01906074_000 | price_only -> boilerplate | 기준: `동일가격 입찰인 경우에는 전자조달시스템을 통해 자동으로 추첨하는 방식을 적용하여 낙찰자를 결정합니다.` |

전체 18건의 판정·원문 인용과 업종 분류는 `.orca/evidence/judge_price_cite_p1p2_rework/off_target_classified.tsv` 에, 1차 552건 분류와 원문은 `.orca/evidence/judge_price_cite_p1p2_rework/off_target_classified_pre_narrow.tsv` 에 있습니다.

증거 파일(모두 `.orca/evidence/judge_price_cite_p1p2_rework/`):

- `inputs.tsv`: 같은 원본 입력 24,375행
- `before.tsv`, `after.tsv`: 기준·수정 판정 24,375행씩
- `transitions.tsv`: 전이 28행
- `targets.tsv`: 대상 11개 공고번호 기준·수정 판정
- `summary.json`: 전체 비교 수치
- `off_target_summary.json`: 1차 552건·최종 18건 방법·연도·업종 분류 수치
- `off_target_classified.tsv`: 최종 18건 분류·전이·원문
- `off_target_classified_pre_narrow.tsv`: 1차 552건 분류·전이·원문
- `compare_reclass.py`, `classify_off_target.py`: 재현 스크립트

## 4. 검증

| 명령 | 결과 |
| --- | --- |
| `uv run pytest -q tests/test_judge_price_cite_p1p2_20261218.py` | 16 passed |
| `uv run python .orca/evidence/judge_price_cite_p1p2_rework/compare_reclass.py --workers 16 --reuse-inputs` | 전이 28, 대상 밖 18, 인용만 0 |
| 전체 시험·mypy | 코디네이터가 최종 소스 기준으로 실행 |
