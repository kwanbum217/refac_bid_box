# 첨부 HWP 문단 누락 조사와 R13 판정 근거 범위 정정 (2026-12-19)

> **작성일**: 2026-12-19
> **대상**: R25BK00788552 입찰공고문.hwp 문단 28·29, 4개 업종 적격심사 모집단
> **결론**: HWP 추출은 문단 29 를 버리지 않았다. 실제 원인은 입찰유의서 보일러플레이트의 심사 문장이 R13 조건부 저가 낙찰 회복을 막은 것이다.

---

## 1. 조사 결과 요약

| 항목 | 수정 전 | 수정 후 |
| --- | --- | --- |
| R25BK00788552 문단 29 HWP 추출 단위 포함 | 포함 | 포함 |
| R25BK00788552 문단 29 엔진 입력 세그먼트 포함 | 포함 | 포함 |
| R25BK00788552 판정 | undetermined D2_no_signal | not_qualification price_only R13-1 |
| 실제 HWP 381개 파일 문단 텍스트 손실 | 0건 | 0건 |
| 2026년 4개 업종 적격심사 모집단 | 2,360건(텍스트 캐시 2,205) | 같음 |
| 모집단 판정 변경 | - | 0건(R25BK 는 2025년 공고로 분모 밖) |

### 1.1 HWP 추출 손실 재현 시도

- G2B 원문 `입찰공고문.hwp`(fileSeq=1, 99,840 바이트)을 내려받아 해시 캐시와 대조했다. sha256 `2460ba0aae55584fd2db8b606884ff8f575f7590c3bdda893d9232dea79f0c9a` 가 공유 텍스트 저장소 해시 캐시와 일치했다.
- 현재 추출기 출력은 58단위(본문 문단 43, 표 셀 15)이고 문단 28("5. 낙찰자 결정 방법")과 문단 29("가. 유효 입찰자 중 본 대학교 예정가격 이하 최저가 제시한 입찰자를 낙찰자로 결정한다.")가 모두 들어 있다.
- 공유 텍스트 저장소의 `R25BK00788552_000`(213단위)과 `segments_from_extraction`→`_dedupe_segments` 결과에도 문단 29 가 남는다.
- `data/sources/qualification/files` 의 HWP 229개(깨진 파일 3개 제외)와 주 저장소 `data/attachments` 의 HWP 152개 전부에서 비어 있지 않은 `PARA_TEXT` 레코드 수와 추출 단위 수가 일치했다. 표 셀까지 포함해 문단 텍스트를 버리는 경로는 0건이다.

### 1.2 실제 원인

R13-1 규칙은 보류 문서 전체를 이어 붙인 문자열에서 적격심사 가드와 심사 예외를 검사한다. R25BK00788552 의 첨부 `입찰유의서.pdf` 쪽 3 에 다음과 같은 보일러플레이트가 있었다.

> 약이행능력을 심사하여 낙찰자를 결정하는 등 낙찰자 결정에 장시간이 소요되는 경우에는 그러하지 아니할 수 있다.

이 문장이 `_R13_SCREENING_EXCEPTION` 에 걸려 R13 회복이 중단됐다. 문단 29 가 없어서가 아니라, 다른 첨부의 표준 약관 문장이 근거 문서와 함께 검사됐기 때문이다.

## 2. 수정 내용

- `src/app/services/judge/plugins/method_reclass.py`
  - `_r13_evidence_segments` 추가: `method_reclass_rules` 의 `_document_kind` 와 `_NON_EVIDENCE_DOCS` 정본으로 계약일반조건·입찰유의서·청렴서약 계열을 제외한 판정 근거 문서만 남긴다.
  - `_r13_conditional_low_price` 의 문서 가드·심사 예외·저가 어형 검사를 이 근거 문서 목록에만 적용한다.
- `src/app/services/attachments/hwp.py`
  - `PARA_HEADER` 가 빠지거나 잘린 레코드에서 `PARA_TEXT` 를 조용히 버리던 경로를 막았다. 표 셀이 열려 있으면 셀 단위로, 아니면 본문 문단 단위로 보존한다.
  - 실측 HWP 381개에서 이 고아 문단 레코드는 0건이라 기존 출력 변화는 없다.
- `tests/test_hwp_paragraph_loss_20261219.py`
  - 입찰유의서 보일러플레이트가 R13 을 막지 않는지, 근거 문서 필터가 계약·유의서·서약 문서를 제외하는지, HWP 레코드가 머리글과 본문 문단을 모두 보존하는지, 고아 `PARA_TEXT` 를 버리지 않는지 검사한다.

## 3. 모집단 측정

- 기준: 2026-01-01 이후 등록, 최신 차수, 적격심사 방식, 4개 업종(파견·경비·위생관리·유료직업소개) 면허·업종 또는 공고명 매칭.
- 모집단 2,360건 중 텍스트 캐시 2,205건을 판정했다(원문 미수집 155건).
- 수정 전후 판정 분포는 모두 `qualification` 2,185, `not_qualification` 14, `undetermined` 6 으로 동일하다. 2026년 모집단에서 판정이 바뀐 공고는 0건이다.
- R25BK00788552(2025년 공고라 2026년 모집단 밖)는 `undetermined D2_no_signal` 에서 `not_qualification price_only R13-1` 로 바뀌었다. 인용은 `입찰공고문.hwp` 문단 5 다.
- 머리글만 있고 본문 문단이 없는 항목으로 잡힌 공고는 수정 전후 8건으로 같다. 이는 목차·참고문서 목록의 머리글을 탐지한 것이고 HWP 추출 문단 손실은 없다.

## 4. 증거 파일

- `.orca/evidence/hwp_paragraph_loss/before.json`: 수정 전 모집단 판정과 머리글 항목 탐지
- `.orca/evidence/hwp_paragraph_loss/after.json`: 수정 후 모집단 판정과 머리글 항목 탐지
- `.orca/evidence/hwp_paragraph_loss/verdict_changes.json`: 판정 변경 요약
- `.orca/evidence/hwp_paragraph_loss/measure_population.py`: 모집단 측정 재현 스크립트
