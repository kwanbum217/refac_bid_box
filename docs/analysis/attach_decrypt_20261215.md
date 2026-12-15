# 첨부 추출기 배포용 HWP·빈 암호 PDF 지원 (ATTACH-DECRYPT)

> **작성일**: 2026-12-15
> **작업**: task_17cfd6f07499 (attach_decrypt_20261215, run_83eecd474fcf)
> **대상**: `src/app/services/attachments/hwp.py`, `src/app/services/attachments/extract.py`
> **선행**: `docs/analysis/core4_t3_resource_20261214.md`(3.1~3.3절 원문 확보 조사), `docs/analysis/core4_src5_20261213.md`
> **코드 변경**: 정본 첨부 추출기 2개 모듈. 새 의존성 없음(`cryptography`·`olefile`·`pdfplumber` 는 기존 의존성)

---

## 1. 요약

배포용(DRM) HWP 5.0 과 빈 사용자 암호 PDF 를 정본 추출기가 형식 판별 단계에서 거절하던 것을 고쳤습니다. 두 형식 모두 본문이 파일 안에 있었으므로, 이제는 문단·표 셀 단위로 본문을 뽑고 인용 위치 체계(문단 번호·표 셀 번호)도 기존과 같습니다. 비밀번호(사용자 암호)가 실제로 걸린 HWP·PDF 는 계속 거절합니다.

1. **배포용 HWP**: `FileHeader` 플래그 `0x4` 를 만나면 `BodyText` 대신 `ViewText/SectionN` 을 읽고, 첫 레코드(`HWPTAG_DISTRIBUTE_DOC_DATA`, tag 28) 256바이트에서 MSVC `rand()` 키스트림과 AES-128 키를 유도해 나머지를 AES-128-ECB 로 복호한 뒤, 압축 플래그가 있으면 raw deflate 로 풉니다. 복호한 바이트는 기존 `parse_records` → `_records_to_units` 경로로 그대로 들어가므로 문단·표 셀 단위와 인용 위치가 BodyText 문서와 동일합니다.
2. **빈 사용자 암호 PDF**: `pdf.doc.encryption` 만 보고 거절하던 검사를 없앴습니다. pdfplumber(pdfminer)는 빈 사용자 암호 PDF 를 스스로 열기 때문에, 열리면 그대로 추출하고 열리지 않을 때만 거절합니다. 거절 사유는 예외 사슬에서 `PDFPasswordIncorrect` 를 찾아 "사용자 암호가 걸린 PDF 는 읽을 수 없습니다." 로 알립니다.

실파일 2건(R26BK01270852 붙임1 배포용 HWP, R26BK01897546 붙임1 암호 PDF)에서 조사 문서 4.1·4.2절 인용 문장이 모두 나왔고, `judge_notice_texts` 판정 키도 두 건 모두 `SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR` 로 같았습니다.

---

## 2. 변경 내용

```mermaid
flowchart TD
    A[첨부 바이트] --> B{형식 판별}
    B -->|HWP 5.0| C{FileHeader 플래그}
    C -->|0x2 암호| D[UnsupportedFormatError encrypted]
    C -->|0x4 배포용| E[ViewText/SectionN]
    C -->|그 외| F[BodyText/SectionN]
    E --> G[첫 레코드 256바이트에서 AES-128 키 유도]
    G --> H[AES-128-ECB 복호]
    H --> I{압축 플래그}
    I -->|0x1| J[raw deflate 해제]
    I -->|없음| K[레코드 바이트]
    J --> L[parse_records]
    K --> L
    F --> M{압축 플래그}
    M -->|0x1| N[raw deflate 해제]
    M -->|없음| O[레코드 바이트]
    N --> L
    O --> L
    L --> P[문단·표 셀 단위]
    B -->|PDF| Q[pdfplumber.open 빈 암호]
    Q -->|열림| R[쪽 단위 텍스트]
    Q -->|PDFPasswordIncorrect| S[CorruptAttachmentError 사용자 암호]
```

### 2.1 배포용 HWP (`src/app/services/attachments/hwp.py`)

| 항목 | 내용 |
| --- | --- |
| 스트림 선택 | 배포용 플래그가 있으면 `ViewText/SectionN`, 없으면 종전대로 `BodyText/SectionN` |
| 키 유도 | 256바이트 머리 앞 4바이트 little-endian 시드로 MSVC `rand()`(LCG `state*214013+2531011`)를 돌려 `rand() & 0xFF` 키 바이트와 `(rand() & 0xF) + 1` 반복 길이로 4번째 바이트부터 RLE-XOR 복호, `4 + (seed & 0xF)` 오프셋 16바이트가 AES-128 키 |
| 본문 복호 | 남은 꼬리를 AES-128-ECB 로 복호(16바이트 배수가 아닌 꼬리는 버림), 압축 플래그가 있으면 raw deflate 해제 |
| 거절 유지 | `0x2`(암호) 플래그는 `UnsupportedFormatError('encrypted')` |
| 배포용인데 `ViewText` 없음 | 복호할 본문이 없으므로 `UnsupportedFormatError('distribution')`(종전과 같은 형식명) |
| 손상 처리 | 머리 크기가 256바이트가 아니거나 첫 레코드가 배포 정보가 아니면 `CorruptAttachmentError` |
| 파서 재사용 | 복호한 바이트를 기존 `parse_records`·`_records_to_units` 에 넘겨 문단·표 셀 단위와 인용 위치가 종전과 같음 |

### 2.2 PDF (`src/app/services/attachments/extract.py`)

| 항목 | 내용 |
| --- | --- |
| 제거한 검사 | `pdf.doc.encryption is not None` 이면 무조건 거절하던 분기. 암호화 여부는 빈 사용자 암호로 열렸는지와 무관 |
| 추출 | pdfplumber 가 빈 사용자 암호로 열면 쪽 단위 텍스트를 그대로 뽑음 |
| 거절 | 열리지 않을 때 예외 사슬에 pdfminer `PDFPasswordIncorrect` 가 있으면 "사용자 암호가 걸린 PDF 는 읽을 수 없습니다.", 그 밖에는 "PDF 를 읽을 수 없습니다." |
| 판별 재사용 | 사슬 판별은 업로드 검증 `src/app/services/document_extraction/pdf_text.py` 의 `_chain_contains_password_error` 를 그대로 씁니다(정의 단일화) |

### 2.3 추출기 버전

`scripts/text_store.py` 의 `extractor_version()` 은 `src/app/services/attachments/extract.py` 파일 해시로 지문을 만듭니다. 별도 버전 문자열을 손으로 올리지 않아도 값이 바뀌어 재추출 대상이 구분됩니다.

| 시점 | 값 |
| --- | --- |
| 변경 전(`HEAD`) | `attachments-extract-sha256-8bfa4dae8a5b5b49` |
| 변경 후 | `attachments-extract-sha256-d71d56f76efa64e0` |

---

## 3. 시험

`tests/test_attachment_decrypt_20261215.py` 를 새로 만들었습니다. 실제 문서 바이트는 저장소에 넣지 않고 시험 안에서 합성합니다.

| 시험 | 내용 |
| --- | --- |
| `test_distribution_document_body_is_decrypted` | pyhwp `distdoc` 절차의 역연산으로 합성한 배포용 문서에서 문단·표 셀이 기존 인용 위치(문단 0·1, 표 1 셀 1·2)로 나오는지 |
| `test_distribution_document_without_compression_is_decrypted` | 압축 플래그가 없는 배포용 문서(비압축 꼬리) |
| `test_distribution_document_without_view_text_is_unsupported` | `ViewText` 가 없으면 종전대로 `distribution` 거절 |
| `test_distribution_head_size_is_validated` | 머리가 256바이트가 아니면 손상 처리 |
| `test_password_protected_hwp_is_still_rejected` | `0x2` 플래그는 계속 `encrypted` 거절 |
| `test_empty_user_password_pdf_is_extracted` | 표준 보안 핸들러(V=1/R=2, RC4 40비트)로 빈 사용자 암호를 건 PDF 에서 본문 추출 |
| `test_user_password_pdf_is_rejected` | 사용자 암호 `secret` 이 걸린 PDF 거절 |
| `test_plain_pdf_is_still_extracted` | 암호화하지 않은 PDF 회귀 |

기준 코드(`HEAD`)에서 이 파일의 새 시험 5건이 실패(배포용 3건, 빈 암호 PDF 1건, 암호 메시지 1건)하는 것을 확인하고 고쳤습니다. 기존 첨부 추출 시험(`tests/test_attachment_hwp_20261201.py`, `tests/test_attachment_extraction_fixes_20261203.py`, `tests/test_attachment_fetch_extract_20261201.py`, `tests/test_document_extraction_api.py`)은 그대로 통과합니다. 배포용인데 `ViewText` 가 없는 문서를 `distribution` 으로 알리는 종전 시험도 그대로 통과합니다.

---

## 4. 실파일 검증

원본은 주 저장소 `.orca/evidence/t3_resource_20261214/downloads` 에서 읽기만 했고, 추출 결과·판정은 이 워크트리 `.orca/evidence/attach_decrypt/` 에만 썼습니다. 스크립트는 `.orca/evidence/attach_decrypt/verify_real_files.py` 입니다.

| 공고 | 원본 | 형식 | 단위 | 글자 | 인용 일치 | 판정 | 키 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R26BK01270852 | `R26BK01270852_seq1.hwp`(128,512바이트) | 배포용 HWP 5.0 | 208 | 8,660 | 7/7 | qualification | `SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR` |
| R26BK01897546 | `R26BK01897546_seq1.pdf` | 빈 사용자 암호 PDF | 9(쪽) | 8,245 | 6/6 | qualification | `SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR` |

- 인용 문장은 `docs/analysis/core4_t3_resource_20261214.md` 4.1·4.2절에서 뽑았습니다. 원문의 ‘ ’ 표기와 조사 문서의 ' ' 표기가 달라, 공백·따옴표를 지우고 비교했습니다.
- 판정은 조사 문서와 같은 조건(`notice_date`, `estimated_price`)으로 `judge_notice_texts` 를 돌렸습니다. 두 건 모두 조사 문서의 키와 같습니다.
- 배포용 HWP 의 인용 위치도 조사 문서와 같습니다(예: `문단 46` = 적용 별표 문장, `문단 47` = 단순노무 배점 문장).

---

## 5. 파급 규모

배치 보고(주 저장소 `.cache/reclass_batch/*.jsonl`, 읽기 전용)에서 실패 사유를, 공유 텍스트 저장소(`scripts/text_store.py` `resolve_text_store_root`)에서 텍스트 보유 여부를 확인했습니다. 스크립트와 전체 출력은 `.orca/evidence/attach_decrypt/impact.py`, `.orca/evidence/attach_decrypt/impact.txt` 입니다.

| 항목 | 값 |
| --- | --- |
| 배포용(`distribution`) HWP 로 실패한 첨부 | 10건 |
| 암호화 PDF 로 실패한 첨부 | 22건 |
| 위 오류가 남은 공고(중복 제거) | 28건 |
| 텍스트 저장소에 기록이 없어 이번 개선으로 텍스트가 새로 생기는 공고 | 7건 |
| 텍스트가 있는 공고 중 4개 업종 업무 낱말이 있는 공고 | 12건 |
| 배치 판정이 적격심사였던 공고 | 13건 |

셀 수 없는 값과 이유는 두 가지입니다.

1. 해시 단위 기록은 `units`·`source` 만 저장해 실패 사유를 남기지 않습니다. 그래서 오류 첨부는 실패 사유가 남는 배치 보고에서 셌습니다.
2. 4개 업종(파견·경비·위생관리·유료직업소개) 해당 여부는 배치 보고에 공고명·업종 필드가 없어, 텍스트가 있는 공고만 `method_reclass_rules` 의 업무 낱말 표(`_REMAINING_CORE4_WORK`)로 근사했습니다. 텍스트가 아예 없는 7건은 업무 낱말을 볼 수 없어 분류하지 못했습니다.

---

## 6. 남은 일

- 재추출·재적재는 이 작업에서 하지 않았습니다. 공유 텍스트 저장소에 쓰지 않는 계약이며, 병합 뒤 코디네이터가 추출기 지문(`attachments-extract-sha256-d71d56f76efa64e0`)이 다른 기록부터 다시 뽑으면 됩니다.
- `docs/analysis/index.yaml` 에 이 문서를 등록했습니다.
