# 코파일럿 3단계 첨부 수집 실패율 실데이터 측정

> 작성일: 2026-12-03
> 기준: `docs/design/ai_bid_copilot_stages_design_20261130.md:427` 7.7 완료 기준 중 "첨부 수집 실패율 5% 이하"
> 측정 대상: 용역(Servc) 공고 첨부 수집·텍스트 추출 파이프라인 (`src/app/services/attachments/`)
> 산출물: 본 보고서와 기계 판독용 `.orca/reports/r18_copilot_attachment_failure_rate_20261203.json`
> 운영 코드 변경: 없음. DB 는 읽기 전용 질의만 사용했고 쓰기·스키마 변경은 없다.
> 측정 시점: 2026-12-03 12:40~13:05 (KST), DB 스냅샷 기준

---

## 1. 목적과 실패율 정의

### 1.1 기준 문장

설계서 7.7 은 "정답 세트 기준 통과(7.5), 첨부 수집 실패율 5% 이하, 카드 02 첫 생성 P95 20초 이하, 이후 P95 300ms"를 완료 기준으로 둔다. 이 보고서는 그중 **첨부 수집 실패율**만 실데이터로 잰다. 정확도(7.5)와 레이턴시(P95)는 이 Task 범위가 아니다.

### 1.2 분모·분자 정의

수집과 추출은 다른 단계이므로 네 가지를 분리해 센다. 이 정의를 먼저 확정하고 두 방법에 같은 기준을 적용했다.

| 지표 | 분모 | 분자 | 해석 |
| --- | --- | --- | --- |
| 파일 단위 수집 실패율 | 수집을 시도한 첨부 파일 수(정책 거부 포함) | 최종 상태가 `failed` 인 파일 수 | 7.7 의 "첨부 수집 실패율" 본 지표 |
| 공고 단위 수집 실패율 | 첨부 링크가 1개 이상 있는 공고(번호+차수) 수 | 저장된(`stored`) 첨부가 0건인 공고 수 | 카드 02 가 "원문을 가져오지 못했습니다"가 되는 비율 |
| 정책 거부 | 수집 시도 첨부 파일 수 | 허용 호스트 밖, 50MB 초과, 실행 파일로 거부한 수 | 실패와 분리해 별도 집계 |
| 추출 실패 | 다운로드에 성공한 파일 수 | 지원하지 않는 형식, 손상, 빈 텍스트 수 | 수집 성공과 분리해 별도 집계 |

세부 규칙은 다음과 같다.

- 파일 단위 분모는 `src/app/services/attachments/fetch.py:205` `download_attachment` 를 실제로 호출한 첨부 수다. 운영 기록에서는 `bid_attachment_files` 행 1건이 시도 1건에 대응한다. 같은 공고·순번을 재시도해도 최종 상태 1행만 남으므로 "파일 단위 최종 실패율"이지 "시도 횟수 실패율"이 아니다.
- 공고 단위 분모는 `src/app/services/announcement_attachments.py:40` `describe_announcement_links` 가 돌려준 첨부가 1개 이상인 공고다. 첨부 링크 자체가 없는 공고는 수집 대상이 아니므로 분모에서 뺀다.
- `stored` 판정은 운영 코드와 같다. 다운로드와 압축 해제에 성공하면 `stored` 이고, 텍스트 추출이 실패해도 상태는 `stored` 다(`src/app/services/attachments/store.py:342`, `:347`).
- 재시도는 설계 7.1 대로 3회다(`src/app/services/attachments/fetch.py:29`). 3회 모두 실패해야 `failed` 로 센다.
- 텍스트 추출 실패는 `bid_attachment_texts` 행이 0건이거나, 행은 있어도 문자 수가 0인 경우로 본다. 운영 코드는 빈 문자열 행을 저장하지 않는다(`src/app/services/attachments/store.py:204`).

### 1.3 측정 창과 모집단

| 항목 | 값 | 재현 |
| --- | --- | --- |
| 모집단 기간 | 2026-11-19 ~ 2026-12-03 (14일) | 아래 2.1 질의의 `bid_ntce_dt >= '2026-11-19'` |
| 용역 공고 행 | 11,423 | `SELECT COUNT(*) FROM bid_announcements WHERE category='Servc' AND bid_ntce_dt >= '2026-11-19'` |
| 첨부 링크가 있는 공고(번호+차수) | 10,392 | 2.4 질의 |
| 첨부 링크가 없는 공고 | 1,031 (9.03%) | 11,423 - 10,392 = 1,031 |
| 첨부 링크 총수 | 38,455 | 2.4 질의 |
| 허용 호스트 밖 링크 | 0 | 2.4 질의 |

첨부 링크가 없는 1,031건은 02 카드가 원문을 요구할 수 없는 공고이므로 수집 실패율 분모에서 제외했다. 이 제외 자체가 카드 품질에 영향을 주므로 6장 한계에 다시 적는다.

---

## 2. 방법 1: 운영 기록

### 2.1 상태·확장자 분포

`bid_attachment_files` 전체행은 15건, 4공고다. 모두 2026-12-02 06:08~06:39(KST)에 생성됐고 `pending` 은 없다.

```bash
uv run python scripts/db_readonly_query.py --sql "SELECT status, ext, COUNT(*) AS n FROM bid_attachment_files GROUP BY status, ext ORDER BY status, ext" --format json
```

| status | ext | 건수 |
| --- | --- | ---: |
| stored | hwp | 2 |
| stored | hwpx | 6 |
| stored | pdf | 6 |
| stored | xlsx | 1 |
| 합계 | | 15 |

### 2.2 파일 단위·공고 단위 실패율

```bash
uv run python scripts/db_readonly_query.py --sql "SELECT DATE(fetched_at) AS d, COUNT(*) AS files, COUNT(DISTINCT bid_ntce_no) AS notices, SUM(status='failed') AS failed FROM bid_attachment_files GROUP BY DATE(fetched_at)" --format json
```

| 날짜 | 파일 | 공고 | failed | 파일 단위 실패율 |
| --- | ---: | ---: | ---: | ---: |
| 2026-12-02 | 15 | 4 | 0 | 0.00% |

- 공고 단위: 4공고 모두 `stored` 첨부가 1건 이상이다. 실패 0/4 = **0.00%**. 근거는 2.3 표의 공고별 `stored` 건수다.
- 기간별 추이: 행이 하루에만 있어 추이를 그릴 수 없다. 15건은 2026-12-02 에 운영 수집을 실제로 호출한 4공고의 결과이며, 이후 카드 요청이 없어 누적되지 않았다.

### 2.3 공고별 구성과 추출 결과

```bash
uv run python scripts/db_readonly_query.py --sql "SELECT f.id, f.bid_ntce_no, f.seq, f.ext, f.status, LEFT(COALESCE(f.error,''),120) AS err, COUNT(t.id) AS text_rows, COALESCE(SUM(CHAR_LENGTH(t.text)),0) AS chars FROM bid_attachment_files f LEFT JOIN bid_attachment_texts t ON t.file_id=f.id GROUP BY f.id, f.bid_ntce_no, f.seq, f.ext, f.status, f.error ORDER BY f.id" --format json
```

| 공고 | 첨부 | stored | 텍스트 있는 파일 | 메모 |
| --- | ---: | ---: | ---: | --- |
| R26BK01870560 | 2 | 2 | 2 | pdf, hwpx |
| R26BK01870208 | 4 | 4 | 4 | pdf 2, hwp 1, hwpx 1 |
| R26BK01867389 | 6 | 6 | 4 | xlsx 1건 추출 불가, pdf 1건 빈 텍스트 |
| R26BK01871486 | 3 | 3 | 3 | hwpx 2, pdf 1 |
| 합계 | 15 | 15 | 13 | 추출 커버리지 86.67% |

| 추출 구분 | 건수 | 비율(15건 기준) | 비율(지원 형식 14건 기준) |
| --- | ---: | ---: | ---: |
| 텍스트 저장 | 13 | 86.67% | 92.86% |
| 지원하지 않는 형식(xlsx) | 1 | 6.67% | 7.14% |
| 빈 텍스트(pdf) | 1 | 6.67% | 7.14% |

- 빈 텍스트 pdf 는 id 12(R26BK01867389 seq 6, 68,649바이트)다. `bid_attachment_texts` 행이 0건이다.
- xlsx 는 id 11 이며 `error` 에 "지원하지 않는 형식(xlsx)이라 텍스트를 추출하지 않았습니다."가 남아 있다. 설계 7.2 가 DOCX/XLSX 를 보류했으므로 정책상 정상이지만, 텍스트 커버리지에는 손실이다.
- 운영 기록은 최종 상태만 남기므로 재시도 횟수와 `skipped`(이미 저장된 파일)는 알 수 없다.

### 2.4 정책 거부(모집단 링크 기준)

정책 거부는 `bid_attachment_files` 에 행을 만들지 않으므로 테이블로 잴 수 없다. 모집단의 원본 URL 을 직접 세었다. 아래 질의는 첨부 1~10번 URL 을 JSON 배열로 만들어 행 단위로 펼친 뒤, 허용 호스트(`https://www.g2b.go.kr`)가 아닌 링크를 센다.

```bash
uv run python scripts/db_readonly_query.py --sql "SELECT COUNT(*) AS links_present, SUM(CASE WHEN LEFT(u,21)='https://www.g2b.go.kr' THEN 0 ELSE 1 END) AS policy_rejected, COUNT(DISTINCT CONCAT(bid_ntce_no,'-',bid_ntce_ord)) AS notices_with_links FROM bid_announcements JOIN JSON_TABLE(CONCAT('[', COALESCE(JSON_QUOTE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.ntceSpecDocUrl1')),'')),'null'), ',', COALESCE(JSON_QUOTE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.ntceSpecDocUrl2')),'')),'null'), ',', COALESCE(JSON_QUOTE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.ntceSpecDocUrl3')),'')),'null'), ',', COALESCE(JSON_QUOTE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.ntceSpecDocUrl4')),'')),'null'), ',', COALESCE(JSON_QUOTE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.ntceSpecDocUrl5')),'')),'null'), ',', COALESCE(JSON_QUOTE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.ntceSpecDocUrl6')),'')),'null'), ',', COALESCE(JSON_QUOTE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.ntceSpecDocUrl7')),'')),'null'), ',', COALESCE(JSON_QUOTE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.ntceSpecDocUrl8')),'')),'null'), ',', COALESCE(JSON_QUOTE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.ntceSpecDocUrl9')),'')),'null'), ',', COALESCE(JSON_QUOTE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'\$.ntceSpecDocUrl10')),'')),'null'), ']'), '\$[*]' COLUMNS (u VARCHAR(500) PATH '\$')) jt WHERE category='Servc' AND bid_ntce_dt >= '2026-11-19' AND u IS NOT NULL AND u <> ''" --format json
```

| 항목 | 값 |
| --- | ---: |
| 링크 있는 공고(번호+차수) | 10,392 |
| 링크 총수 | 38,455 |
| 허용 호스트 밖 | 0 |
| 정책 거부율 | 0.00% |

허용 호스트 밖 링크와 50MB 초과, 실행 파일 거부는 운영 기록·모집단 모두 0건이다. 즉 현재 나라장터 첨부 URL 은 전부 `https://www.g2b.go.kr` 이다.

---

## 3. 방법 2: 표본 재수집

### 3.1 표본 선택(시드)

운영 수집 함수를 DB 쓰기 없이 직접 호출했다. 표본은 아래 순서로 결정론적으로 골랐다. 재실행하면 같은 표본이 나온다.

1. 2026-11-19 이후 용역 공고 중 `ntceSpecDocUrl1` 이 허용 호스트인 행을 `MD5(CONCAT(bid_ntce_no, bid_ntce_ord, 'r1820261203'))` 오름차순으로 200건 뽑는다. `db_readonly_query.py` 의 기본 행 상한이 200이다.
2. 첫 첨부 파일명의 확장자로 층화해 hwp 30, pdf 30, hwpx 40 을 고르고, 부족분은 같은 순서의 나머지 공고로 채워 100건을 만든다.
3. 표본 100건의 공고일 범위는 2026-11-19 09:36 ~ 2026-12-03 09:53 이고, 11개 날짜에 걸쳐 있다.

```bash
uv run python scripts/db_readonly_query.py --sql "SELECT bid_ntce_no, bid_ntce_ord, bid_ntce_dt, raw_data FROM bid_announcements WHERE category='Servc' AND bid_ntce_dt >= '2026-11-19' AND LEFT(JSON_UNQUOTE(JSON_EXTRACT(raw_data,'$.ntceSpecDocUrl1')),21) = 'https://www.g2b.go.kr' ORDER BY MD5(CONCAT(bid_ntce_no, bid_ntce_ord, 'r1820261203')) LIMIT 200" --format json > .cache/r18/candidates.json
```

| 층 | 선택 공고 | 실제 첫 첨부 형식 분포 |
| --- | ---: | --- |
| hwp | 30 | hwp 30 |
| pdf | 30 | pdf 30 |
| hwpx | 40 | hwpx 39, unknown 1 |
| 합계 | 100 | |

hwp 30 / pdf 30 / hwpx 40 으로 맞춘 이유는 설계 7.5 정답 세트(HWP 60·PDF 30·HWPX 10)와 달리, 최근 14일 실제 분포가 hwpx 우세이기 때문이다. 정답 세트 구성과 운영 분포가 다르다는 점은 6장에 적는다.

### 3.2 수집·추출 호출 방식

DB 세션과 저장 함수를 쓰지 않고 `download_attachment`, `_select_payload`, `extract_text` 만 호출했다. 이 세 함수가 운영 `collect_notice` 의 내려받기·압축 선택·추출과 같은 경로다(`src/app/services/attachments/store.py:302`, `:303`, `:347`). 요청 간격은 1.05초, 동시 연결 1개로 나라장터 부하를 제한했다. 재시도는 운영과 같이 3회이며, 각 시도 사이에도 1.05초를 두어 초당 1건 이하를 지켰다. 내려받은 바이트는 메모리에서만 다뤘고 `.cache/r18/` 에도 원본을 남기지 않았다.

### 3.3 파일 단위 결과

| 결과 | 건수 | 비율(346건) |
| --- | ---: | ---: |
| 수집 성공(stored) | 346 | 100.00% |
| 수집 실패(failed) | 0 | 0.00% |
| 정책 거부 | 0 | 0.00% |

- 파일 단위 수집 실패율 **0/346 = 0.00%**.
- 재시도가 필요했던 파일은 0건이다(모든 파일 1회 시도 성공).
- 공고당 첨부 수는 1건 7, 2건 20, 3건 34, 4건 17, 5건 11, 6건 6, 7건 3, 8건 1, 9건 1 이다. 합계 346건, 총 122.2MB, 최대 14.9MB 로 50MB 상한에 걸린 파일은 없다.

### 3.4 형식별 수집·추출 결과

| 판별 형식 | 파일 | 수집 성공 | 텍스트 저장 | 빈 텍스트 | 추출 불가·손상 |
| --- | ---: | ---: | ---: | ---: | ---: |
| pdf | 117 | 117 | 108 | 8 | 1(손상) |
| hwp | 104 | 104 | 104 | 0 | 0 |
| hwpx | 104 | 104 | 104 | 0 | 0 |
| xlsx | 16 | 16 | 0 | 0 | 16 |
| unknown | 4 | 4 | 0 | 0 | 4 |
| docx | 1 | 1 | 0 | 0 | 1 |
| 합계 | 346 | 346 | 316 | 8 | 22 |

- 수집 성공 열 합계가 346인 것은 모든 파일이 다운로드에는 성공했다는 뜻이다. 각 행에서 텍스트 저장·빈 텍스트·추출 불가의 합이 파일 수와 같다.
- 추출 성공은 316건(91.33%), 빈 텍스트 8건(2.31%), 추출 불가·손상 22건(6.36%)이다. 추출 불가 22건은 지원하지 않는 형식 21건(xlsx 16, docx 1, unknown 4)과 손상 1건(pdf)이다.
- 텍스트 형식(pdf·hwp·hwpx) 325건만 보면 추출 성공 316건(97.23%), 빈 텍스트 8건(2.46%), 손상 1건(0.31%)이다.

### 3.5 공고 단위 결과

| 결과 | 공고 | 비율(100공고) |
| --- | ---: | ---: |
| 저장 첨부 1건 이상(카드 02 원문 표시 가능) | 100 | 100.00% |
| 저장 첨부 0건("원문을 가져오지 못했습니다") | 0 | 0.00% |
| 텍스트 있는 첨부 1건 이상(02 카드 스캔 가능) | 98 | 98.00% |
| 텍스트 있는 첨부 0건 | 2 | 2.00% |

공고 단위 수집 실패율은 **0/100 = 0.00%** 이다. 텍스트 기준으로는 2공고가 실패했다.

| 공고 | 첨부 | 상태 | 원인 |
| --- | ---: | --- | --- |
| R26BK01837269 | 1 | unknown, 추출 불가 | 파일명은 `.hwpx` 인데 내용은 OLE(HWP 5.x) 매직이다 |
| R26BK01848562 | 1 | pdf, 빈 텍스트 | 174,155바이트 pdf, pdfplumber 텍스트 0자(이미지 PDF) |

R26BK01837269 는 수집에는 성공했지만 형식 판별이 실패해 카드 02 가 스캔할 원문이 없다. 즉 "수집 실패율 0%"가 "02 카드 원문 확보 100%"를 뜻하지 않는다.

### 3.6 추출 실패 원인별 건수

| 원인 | 건수 | 파일 비율(346) | 대표 사례 |
| --- | ---: | ---: | --- |
| xlsx 미지원(설계 7.2 보류) | 16 | 4.62% | `산출내역서(본오도서관).xlsx` 등 내역서·현황표 |
| OLE 매직 + `.hwpx` 이름 → unknown | 3 | 0.87% | R26BK01837269 seq 1, R26BK01873911 seq 3·5 |
| HWPML(XML) `.hwp` → unknown | 1 | 0.29% | R26BK01869006 seq 2 `(계약예규) 공사계약특수조건.hwp` |
| docx 미지원(설계 7.2 보류) | 1 | 0.29% | R26BK01867746 seq 2 |
| pdf 손상 | 1 | 0.29% | R26BK01865286 seq 2 `재공고 입찰.pdf` |
| pdf 빈 텍스트 | 8 | 2.31% | R26BK01858194 seq 3 설계서(14.9MB) 등 |
| 합계 | 30 | 8.67% | |

추출 실패 30건은 수집 실패 0건과 별개다. 30건 모두 다운로드와 저장 자체는 성공했다.

---

## 4. 실패 유형별 원인과 재현 예

### 4.1 OLE 매직인데 `.hwpx` 이름인 첨부(3건)

`src/app/services/attachments/extract.py:137` 는 OLE 복합 문서 매직(`D0 CF 11 E0 A1 B1 1A E1`)을 만나면 파일명 확장자가 `hwp` 일 때만 HWP 로 판별하고, 그 외에는 unknown 으로 둔다.

```text
src/app/services/attachments/extract.py:137
    if data.startswith(_OLE_MAGIC):
        return HWP if _extension(file_name) == "hwp" else UNKNOWN
```

나라장터에는 실제 HWP 5.x 바이너리를 `.hwpx` 로 등록한 공고가 있다. 세 건 모두 첫 8바이트가 OLE 매직이었다.

| 공고 | 순번 | 파일명 | 크기 | 첫 8바이트 |
| --- | ---: | --- | ---: | --- |
| R26BK01837269 | 1 | `취소공고문(입찰).hwpx` | 24,576 | `d0 cf 11 e0 a1 b1 1a e1` |
| R26BK01873911 | 3 | `과업지시서(청계통합정수장).hwpx` | 164,864 | `d0 cf 11 e0 a1 b1 1a e1` |
| R26BK01873911 | 5 | `설계설명서(청계통합정수장).hwpx` | 36,864 | `d0 cf 11 e0 a1 b1 1a e1` |

재현은 표본 결과의 해당 URL 을 `download_attachment` 로 받아 `detect_format(data, file_name)` 을 호출하면 된다. 반환값이 `unknown` 이고 `extract_text` 는 `UnsupportedFormatError` 를 던진다. `detect_format` 을 확장자와 무관하게 OLE 를 HWP 로 판별하도록 고치면 이 3건은 HWP 추출 경로로 들어간다. 이 수정은 이 Task 범위 밖이므로 하지 않았다.

### 4.2 HWPML(XML) `.hwp`(1건)

R26BK01869006 seq 2 는 파일명이 `.hwp` 이지만 내용이 `<?xml version="1.0" ... <HWPML> ... </HWPML>` 인 HWPML 문서다. 매직이 OLE 도 ZIP 도 아니라 unknown 이 된다. HWP 5.x 본문 레코드 해독기(`src/app/services/attachments/hwp.py`)로는 읽을 수 없는 형식이므로, 필요하면 HWPML 파서를 별도로 두어야 한다. 빈도는 1/346(0.29%)이다.

### 4.3 빈 텍스트 PDF(8건)

`src/app/services/attachments/extract.py:155` `_extract_pdf` 는 pdfplumber 로 쪽별 텍스트를 뽑고 끝낸다. 설계 7.2 는 "글자 없는 쪽은 기존 `ocr.py`" 를 요구하지만, 첨부 추출 경로에는 OCR 호출이 없다. `src/app/services/attachments/` 안에서 `ocr` 를 참조하는 코드는 0건이다.

| 공고 | 순번 | 크기 | 파일명(앞부분) |
| --- | ---: | ---: | --- |
| R26BK01858194 | 3 | 14,860,024 | 설계서_부산항 북항 1단계 재개발사업 친수공원 ... |
| R26BK01845273 | 4 | 937,577 | (공고문 첨부용)[상생결제제도 안내자료] ... |
| R26BK01848562 | 1 | 174,155 | 2026년 5차 산불예방숲가꾸기사업(신리지구) ... |
| R26BK01861255 | 4 | 2,051,015 | 물품공급·기술지원협약서.pdf |
| R26BK01869259 | 1 | 219,771 | 첨부1-1_(입찰공고문)_유통물류센터 ... |
| R26BK01854409 | 6 | 49,566 | 2027학년도 2학년 수학여행 원가계산서.pdf |
| R26BK01875143 | 1 | 63,365 | 2026-448(기술지원협약서).pdf |
| R26BK01857657 | 1 | 284,311 | 2027년 제주소년원 직원식당 입찰운영 제안 평가표(변환).pdf |

R26BK01848562 는 첨부가 1건뿐이라 이 PDF 하나가 빈 텍스트이면 그 공고는 02 카드 스캔 대상이 없다. PDF 117건 중 8건(6.84%)이 빈 텍스트다.

### 4.4 손상 PDF(1건)

R26BK01865286 seq 2 `재공고 입찰.pdf` 는 236,822바이트이고 `%PDF-1.6` 매직과 `%%EOF` 는 있으나 pdfplumber 가 열지 못해 `CorruptAttachmentError("PDF 를 읽을 수 없습니다.")` 가 난다. 수집 단계는 매직만 보므로 `stored` 로 남고, `error` 에만 추출 실패가 기록된다. 운영 기록에도 같은 구조가 있다(2.3 표의 빈 pdf).

### 4.5 xlsx·docx 미지원(17건)

설계 7.2 가 DOCX/XLSX 를 "보류"로 두었으므로 정책상 예상된 결과다. 다만 02 카드가 참조하는 본문이 xlsx 안에만 있는 공고는 텍스트 확보가 안 된다. 표본에서는 16건이 xlsx, 1건이 docx 였고, 이 중 1건(R26BK01837269)은 유일한 첨부가 아니라 별도 문제였다. xlsx 는 주로 산출내역서·현황표라 RFP 본문 손실 위험은 낮지만, `src/app/services/attachments/store.py:246` 이 `error` 에 사유를 남기므로 운영에서 건수 추적은 가능하다.

### 4.6 파일명이 퍼센트 인코딩으로 저장되는 문제(수집 실패 아님)

운영 `bid_attachment_files.file_name` 15건 전부가 `%EA%B3%B5%EA%B3%A0%EB%AC%B8.pdf` 처럼 퍼센트 인코딩된 이름이다. `src/app/services/attachments/fetch.py:135` `_file_name` 은 `filename*` 형식만 `unquote` 하고 일반 `filename=` 값은 풀지 않는다. 표본에서도 같은 현상이 재현됐다(예: `1.%202027%ED%95%99...hwpx`). 수집·추출 판정에는 영향이 없지만 카드 02 에 파일명을 그대로 노출하면 사용자에게 인코딩 문자열이 보인다. 7.7 지표와 별개로 고칠 항목이다.

---

## 5. 판정과 고칠 것

### 5.1 판정

**7.7 의 "첨부 수집 실패율 5% 이하" 기준은 통과다.**

| 방법 | 파일 단위 | 공고 단위 | 판정 |
| --- | ---: | ---: | --- |
| 운영 기록(15파일·4공고) | 0.00% | 0.00% | 통과(표본이 작아 6장 한계 참조) |
| 표본 재수집(346파일·100공고) | 0.00% | 0.00% | 통과 |

표본 346건에서 실패가 0건이므로 95% 신뢰 상한은 약 0.87%(3/346, rule of three)로 5% 보다 낮다. 반면 운영 기록 15건만으로는 95% 상한이 약 20%라 그 자체로는 기준 충족을 입증하지 못한다. 따라서 판정 근거는 표본 재수집 쪽이다.

**단, "02 카드 원문 확보율"은 별도 지표로 봐야 한다.** 수집 실패 0%에도 표본 100공고 중 2공고(2.00%)는 텍스트가 없고, 파일 기준 30/346(8.67%)이 추출 실패다. 7.7 문장은 수집 실패율만 요구하므로 기준은 통과지만, 3단계 카드 품질을 "완료"로 선언하려면 아래 두 건을 먼저 고치는 것이 맞다.

### 5.2 고칠 것

| 우선 | 항목 | 위치 | 근거 수치 | 기대 효과 |
| ---: | --- | --- | --- | --- |
| 1 | OLE 매직이면 확장자와 무관하게 HWP 로 판별 | `src/app/services/attachments/extract.py:137` | 3/346(0.87%), 공고 2건 | 잘못 명명된 hwpx 3건 추출 가능 |
| 2 | 글자 없는 PDF 쪽에 기존 OCR 경로 연결 | `src/app/services/attachments/extract.py:155`, `src/app/services/document_extraction/ocr.py` | 8/117 PDF(6.84%), 공고 8건 | 이미지 PDF 8건 텍스트 확보, 공고 단위 실패 2%→0% 가능 |
| 3 | `filename=` 값도 `unquote` | `src/app/services/attachments/fetch.py:143` | 운영 15/15, 표본 전건 | 카드 파일명 표시 정상화 |
| 4 | `stored` 이지만 텍스트 0건인 파일을 운영 지표로 노출 | `src/app/services/attachments/store.py:347` | 표본 30/346(8.67%) | 수집 실패율 0%가 가리는 추출 손실 추적 |
| 5 | xlsx 표 추출 여부 결정(설계 D3-1·D3-2 후속) | `src/app/services/attachments/extract.py:244` | 16/346(4.62%) | 내역서 기반 조항 대조 확장 |

1·2번은 추출 실패 30건 중 11건(3+8)을 직접 줄인다. 1번은 형식 판별 한 줄 수정으로 끝나므로 가장 먼저 처리할 만하다. 2번은 OCR 비용(쪽수·시간) 때문에 02 카드 P95 20초 기준과 함께 설계해야 한다. 3번은 표시 문제이고 수집률에는 영향이 없다.

---

## 6. 한계

| 한계 | 내용 | 영향 |
| --- | --- | --- |
| 운영 기록 표본이 작다 | 4공고·15파일, 하루(2026-12-02)뿐이다. 95% 상한 약 20% | 운영 기록만으로 5% 기준을 입증할 수 없다. 판정은 표본 재수집에 의존한다 |
| 표본은 용역 14일 창이다 | 최근 14일 용역 100공고만 봤다. 물품·공사, 14일 밖 공고는 제외 | 다른 업무구분·계절 공고에 일반화하려면 추가 표본이 필요하다 |
| 링크 없는 공고 제외 | 용역 11,423행 중 1,031행(9.03%)은 첨부 URL 이 없다 | 카드 02 대상에서 빠지는 공고가 9% 있다. 수집 실패율 분모 밖이다 |
| 정책 거부는 모집단 링크로만 셌다 | 거부된 링크는 DB 행이 없어 운영 기록에서 관측 불가 | 허용 호스트 밖 링크는 현재 0건이지만, 정책이 바뀌면 이 지표를 따로 계측해야 한다 |
| 최종 상태만 기록된다 | 재시도 횟수, `skipped`, 시도별 오류 이력이 테이블에 없다 | "재시도 3회 후 failed" 정책의 실제 재시도 분포는 측정하지 못했다 |
| 시점 스냅샷 | 2026-12-03 12:40~13:05 조회 결과다. 나라장터 첨부는 재공고·교체로 바뀔 수 있다 | 재실행 시 표본 파일 해시가 달라질 수 있다 |
| 레이턴시·정확도 미측정 | 카드 02 P95 20초, 조항 정밀도·재현율은 범위 밖이다 | 7.7 전체 판정은 이 보고서로 끝나지 않는다 |
| 파일명 인코딩 | 표본 파일명이 퍼센트 인코딩이라 사람이 읽기 어렵다 | 형식 판별·추출에는 영향 없음. 5.2 3번으로 분리 |

---

## 7. 재현 절차 요약

### 7.1 표본 재수집 실행

후보 파일은 3.1 질의로 만든 뒤, 아래 파이썬을 실행하면 `.cache/r18/sample_results.json` 에 파일별 결과가 남는다. 이 스크립트는 DB 세션을 열지 않고 다운로드·추출 함수만 호출한다.

```bash
uv run python - <<'PY'
import json, time, collections, httpx
from src.app.services.announcement_attachments import describe_announcement_links
from src.app.services.attachments.fetch import (MAX_NOTICE_ATTACHMENTS, AttachmentError,
    AttachmentHostError, AttachmentTooLargeError, ExecutableAttachmentError,
    download_attachment)
from src.app.services.attachments.store import _select_payload
from src.app.services.attachments.extract import extract_text

rows = json.load(open(".cache/r18/candidates.json"))
def rd(r): return json.loads(r["raw_data"]) if isinstance(r["raw_data"], str) else r["raw_data"]
def pext(d):
    for i in range(1, 11):
        n = (d.get(f"ntceSpecFileNm{i}") or "").strip()
        if n and "." in n: return n.lower().rsplit(".", 1)[-1]
    return "none"

quota = {"hwp": 30, "pdf": 30, "hwpx": 40}
picked, counts = [], collections.Counter()
for r in rows:
    d, e = rd(r), pext(rd(r))
    if counts[e] < quota.get(e, 0):
        picked.append((r, d)); counts[e] += 1
for r in rows:
    if len(picked) >= 100: break
    if any(p[0]["bid_ntce_no"] == r["bid_ntce_no"] and p[0]["bid_ntce_ord"] == r["bid_ntce_ord"] for p in picked): continue
    picked.append((r, rd(r)))
picked = picked[:100]

last = [0.0]
def wait():
    gap = 1.05 - (time.monotonic() - last[0])
    if gap > 0: time.sleep(gap)
    last[0] = time.monotonic()

out = []
with httpx.Client() as client:
    for r, d in picked:
        seqs = {}
        for n in range(1, MAX_NOTICE_ATTACHMENTS + 1):
            u = d.get(f"ntceSpecDocUrl{n}")
            if isinstance(u, str) and u and u not in seqs: seqs[u] = n
        item = {"notice": r["bid_ntce_no"], "ord": r["bid_ntce_ord"], "dt": str(r["bid_ntce_dt"]), "files": []}
        for i, link in enumerate(describe_announcement_links(d)["files"][:MAX_NOTICE_ATTACHMENTS], 1):
            fr = {"seq": seqs.get(link["url"], i), "name": link["name"], "format": "", "outcome": "", "error": ""}
            data = None
            for _ in range(3):
                wait()
                try:
                    data, _ct, fname = download_attachment(link["url"], client=client, retries=1); break
                except (AttachmentHostError, AttachmentTooLargeError, ExecutableAttachmentError) as e:
                    fr["outcome"] = "policy_rejected"; fr["error"] = str(e); break
                except AttachmentError as e:
                    fr["outcome"] = "download_failed"; fr["error"] = str(e)
            if data is not None:
                payload, fname, fmt = _select_payload(data, fname)
                fr["format"] = fmt
                try:
                    units = extract_text(payload, fname)
                except Exception as e:
                    fr["outcome"] = "extract_error"; fr["error"] = str(e)
                else:
                    fr["outcome"] = "stored" if any(u.text for u in units) else "extract_empty"
            item["files"].append(fr)
        out.append(item)

json.dump(out, open(".cache/r18/sample_results.json", "w"), ensure_ascii=False, indent=1)
f = [x for n in out for x in n["files"]]
print(len(out), "notices", len(f), "files", collections.Counter(x["outcome"] for x in f))
PY
```

### 7.2 집계 확인

```bash
uv run python - <<'PY'
import json, collections
r = json.load(open(".cache/r18/sample_results.json"))
f = [x for n in r for x in n["files"]]
print("files", len(f), collections.Counter(x["outcome"] for x in f))
print("formats", collections.Counter(x["format"] for x in f))
print("notice_fail", sum(1 for n in r if not any(x["outcome"] == "stored" for x in n["files"])))
PY
```

---

## 8. 검증

작성 시점(2026-12-03) 저장소에서 아래 명령을 실행했다. 첫 행은 이 보고서 외 문서·코드를 바꾸지 않은 상태의 전량 시험이고, 아래 두 행은 규칙·링크 검증이다.

| 명령 | 결과 |
| --- | --- |
| `uv run pytest tests/ -q -m "not data_assets"` | 12472 passed, 41 skipped, 4 deselected, 2 xfailed (716.49s) |
| `python3 scripts/validate_agent_rules.py --quiet` | 22/22 통과 (exit 0) |
| `python3 scripts/validate_doc_links.py --quiet` | 1192개 파일 링크 검증 통과 (exit 0) |
