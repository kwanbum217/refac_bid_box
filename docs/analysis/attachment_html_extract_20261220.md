# 첨부 HTML 추출 결함과 영향 규모

> **작성일**: 2026-12-20
> **작업**: task_51a265d5a5c9 (run_cee81021662d)
> **범위**: `src/app/services/attachments/extract.py` HTML 첨부 추출 추가와 4개 업종 적격심사 모집단 영향 측정

---

## 1. 요약

| 항목 | 내용 |
| --- | --- |
| 결함 | 첨부 추출기가 `.html`·`.htm` 첨부를 `unknown` 형식으로 던져 공고문 본문이 판정에 쓰이지 않았습니다 |
| 재현 공고 | `R26BK01322477_000` (죽호학원 인력경비 용역) 첨부 `..html`(fileSeq 1) 이 `지원하지 않는 첨부 형식입니다: unknown` 로 실패 |
| 수정 | 표준 라이브러리 `html.parser` 로 문단·표 셀 단위 텍스트 추출, 새 의존성 없음 |
| 모집단 영향 | 4개 업종 적격심사 모집단 4239건 중 HTML 첨부 공고 1건, 그 HTML 텍스트가 공유 텍스트 저장소에 없는 공고 1건 |

---

## 2. 수정 내용

| 지점 | 변경 |
| --- | --- |
| `detect_format` | 기존 PDF·OLE·ZIP 분기 뒤에 HTML 분기를 더합니다. 파일명 확장자(`.html`·`.htm`, `..html` 같은 이중 점 포함) 또는 내용 서명(`<!DOCTYPE html`, `<html`, 앞부분 공백·BOM 허용) 중 하나면 `html` |
| 인코딩 | `meta charset` 선언, BOM, `utf-8`, `cp949`(euc-kr) 순으로 시도 |
| 본문 분해 | `script`·`style` 내용은 버리고 `p`·`div`·`br`·`tr`·`td`·`th`·`li` 등 블록 경계로 `TextUnit` 을 나눕니다. 표 셀은 `unit_type='cell'`, `table_index`·`cell_index` 를 붙입니다 |
| `extract_text` | `html` 형식이면 `_html_units` 로 분기합니다. 상한은 50MB(`MAX_HTML_BYTES`) |

기존 형식(pdf, hwp, hwpx, docx, xlsx, zip)의 판별 순서와 추출 경로는 바꾸지 않았습니다.

---

## 3. 영향 규모 측정

### 3.1 측정 방법

| 단계 | 방법 |
| --- | --- |
| 모집단 | `scripts/reclass_batch.py --core4-dry-run --limit 0` (2025-01-01 이후, 규칙 버전 `r19-20261220`) |
| HTML 첨부 후보 | `scripts/db_readonly_query.py --sql` 로 `category='Servc'`·`bid_ntce_dt >= '2025-01-01'` 공고 중 `raw_data` 에 `.html`·`.htm` 첨부 파일명이 있는 행을 뽑고, `notice_attachments` 로 이름을 확인 |
| 모집단 교집합 | 그 공고번호들의 모든 차수 행과 면허제한 행을 읽어 `_core4_target_from_orders` 로 모집단 포함 여부를 판정(정본 함수 그대로). 임의 추출한 미판정 25건으로 복제 판정을 검증해 25건 모두 재현 |
| 텍스트 저장소 | 주 저장소 `data/text_store/notices/<공고번호>_<차수>.json.gz` 를 읽어 파일명이 `.html`·`.htm` 인 인용 단위 존재 여부 확인(읽기만) |

원문 재수집과 텍스트 저장소·DB·Redis 쓰기는 하지 않았습니다.

### 3.2 결과 표

| 구분 | 건수 |
| --- | --- |
| 4개 업종 적격심사 모집단 (2025-01-01 이후, `r19-20261220`) | 4239 |
| 그중 현 규칙 판정 완료 | 2767 |
| 그중 미판정 | 1472 |
| 전체 Servc 공고 중 `.html`·`.htm` 첨부 파일명 보유 (참고) | 행 145건 / 공고번호 128개 |
| 모집단 중 `.html`·`.htm` 첨부 공고 | 1 |
| 모집단 HTML 첨부 공고 중 텍스트 저장소에 HTML 텍스트가 없는 공고 | 1 |
| 재수집 대상 | 1 |

### 3.3 재수집 대상 공고

| 공고번호_차수 | 공고일 | 첨부 파일명 | 텍스트 저장소 상태 |
| --- | --- | --- | --- |
| `R26BK01322477_000` | 2026-02-06 | `2026학년도 죽호학원(금호고, 금파공고, 금호중앙중) 인력경비 용역 입찰 공고문..html` (fileSeq 1) | 저장소 항목 있음(인용 단위 107개)이나 모두 hwp 2건에서 나온 것이고 HTML 인용 단위는 0개, 현 규칙 판정 `undetermined` |

재수집 대상 목록 파일: `.orca/evidence/attachment_html/refetch_targets.txt`

### 3.4 해석

- 모집단 영향은 1건으로 작지만, 그 1건은 공고문 본문(적격심사 세부기준 별표 인쇄)이 통째로 빠져 `undetermined/D2_no_signal` 로 남은 재현 공고입니다.
- `.html` 첨부는 대부분 나라장터 `summary.html` 처럼 모집단 밖 공고에 붙어, 업종 범위를 넓히면 영향 공고가 늘어납니다(전체 Servc 기준 공고번호 128개). 이번 재수집 범위는 모집단 1건만 대상으로 합니다.

---

## 4. 검증

| 시험 | 확인 내용 |
| --- | --- |
| `tests/test_attachment_html_extract_20261220.py` | 이중 점 파일명(`..html`), 서명만 있고 확장자 없는 경우, `.htm` 확장자, 표 셀 분리(`table_index`·`cell_index`), `script`·`style` 제거, cp949(선언 있음·없음), 비-HTML(텍스트·XML) 오판 방지, 기존 형식 분기 보존 |
| 합성 픽스처 | `tests/fixtures/attachment_html/notice_sample.html` (실제 공고 원본 아님) |
| 기존 시험 | `uv run pytest tests/ -q -m 'not data_assets'` 로 기존 형식 회귀 없음 확인 |
