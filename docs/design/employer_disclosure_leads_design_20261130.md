# 고객사 찾기: 고용형태공시 기업정보 페이지 설계

> **작성일**: 2026-11-30
> **상태**: 설계안(구현 전, 사용자 결정 대기 항목 있음, 16장)
> **구현 상태**: 미구현(2026-12-23 기준). 이 문서의 신규 파일·경로는 전부 구현 예정이며 아직 저장소에 없다.
> **근거 조사**: `.orca/reports/gongsi_g1_page_20261130.md`, `gongsi_g2_api_20261130.md`, `gongsi_g3_match_20261130.md` (Orca Run `run_c40b52b5a554`)
> **범위**: 데이터 적재(새 테이블), 비드박스 입찰 데이터 연결, 회원용 조회 화면

---

## 0. 요약

| 항목 | 결정안 |
| --- | --- |
| 목적 | 4업종(공사·용역·물품·외자) 공급 기업인 회원에게, 그 서비스를 쓰는 규모 있는 기업(잠재 고객사) 정보를 제공한다 |
| 데이터원 | 공공데이터포털 「한국고용정보원_고용형태공시대상기업」(15119095) CSV. 공식 오픈API 는 없다 |
| 수집 방식 | 연 1회 CSV 적재. 화면 수집은 하지 않는다(결정 D1) |
| 저장 | 새 테이블 3개(공시 행, 적재 이력, 비드박스 연결). 기존 테이블 변경 없음 |
| 핵심 지표 | 소속외 근로자 수(파견·하도급·용역 인원)와 비율, 3개년 추이 |
| 4업종 연결 | 공시 기업명을 비드박스 공고 수요기관·공고기관·낙찰업체명과 정규화 매칭해 실제 발주·낙찰 이력을 붙인다 |
| 화면 | `/leads/` 목록, `/leads/{id}/` 상세. 로그인 회원 대상(결정 D2) |
| 개인정보 | CSV 는 법인 단위 집계 수치뿐이다. 대표자·담당자·전화는 수집하지 않는다 |

---

## 1. 배경과 목표

### 1.1 배경

회원은 공공조달 4업종의 공급 기업이다. 고용노동부 고용형태공시(상시근로자 300인 이상 사업주)는 기업별 소속 근로자와 소속외 근로자(파견·하도급·용역) 수를 공개한다. 소속외 근로자가 많은 기업은 외부 용역(시설관리·청소·경비·IT 운영 등)을 대규모로 쓰는 기업이고, 공시 대상에는 공공기관·지방공기업·대학·병원 등 나라장터 수요기관도 다수 포함된다.

### 1.2 목표

| 번호 | 목표 | 완료 판정 |
| --- | --- | --- |
| O1 | 공식 경로로만 받은 공시 데이터를 DB 에 무손실 적재 | 파일 행 수 = 적재 행 수(연도별), 재적재 시 중복 0 |
| O2 | 회원이 업종·지역·규모·소속외 인원으로 잠재 고객사를 찾는다 | 목록 필터·정렬·페이지 동작, 1만 2천 행 기준 P95 300ms 이하 |
| O3 | 공시 기업이 비드박스 데이터에서 실제로 무엇을 발주·낙찰했는지 보여 준다 | 연결 행에 근거(매칭 방식·신뢰도) 기록, 오매칭 표본 검수 통과 |
| O4 | 출처와 기준연도를 항상 표시한다 | 목록·상세 하단에 출처 문구와 기준일 |

### 1.3 하지 않는 것

- 고용24 화면 대량 수집(공식 API 아님, 이용약관 미확인)
- 대표자·담당자 성명·전화번호 수집과 노출
- 회원 사업자번호 수집, 회원과 공시 기업의 매칭(목적이 아님)
- 영업 연락 기능(메일·문자 발송)

---

## 2. 데이터원

### 2.1 공식 파일

| 항목 | 값 |
| --- | --- |
| 데이터명 | 한국고용정보원_고용형태공시대상기업 |
| 식별자 | 15119095, https://www.data.go.kr/data/15119095/fileData.do |
| 형식 | CSV, EUC-KR(CP949), 약 1.06MB |
| 범위 | 2023~2025, 12,120행(2023: 3,887 / 2024: 4,057 / 2025: 4,176) |
| 갱신 | 연 1회. 다음 등록 예정 2027-04-25(변동 가능) |
| 이용허락 | 이용허락범위 제한 없음(포털 표기) |
| 검증 | 2025년 행 수 4,176 = 고용노동부 2025년 공시 결과 보도자료 공시기업 수 |

### 2.2 컬럼(15개)

| 원 컬럼 | 의미 | 저장 컬럼 |
| --- | --- | --- |
| 등록년도 | 공시연도 | `disclosure_year` |
| 사업장명 | 사업주(법인)명, 법인격 표기 포함 | `employer_name` |
| 지역명 | "서울 강남구" 형식 | `region_name` → `sido_name`, `sigungu_name` 파생 |
| 상시근로자총인원수 | 소속 근로자 합계 | `total_workers` |
| 기간정함없는 남/여 | 무기계약 | `perm_male`, `perm_female` |
| 기간정함있는 남/여 | 기간제 | `fixed_male`, `fixed_female` |
| 소속외 남/여 | 파견·하도급·용역 | `outsourced_male`, `outsourced_female` |
| 기간정함없는 단시간 남/여 | | `perm_part_male`, `perm_part_female` |
| 기간정함있는 단시간 남/여 | | `fixed_part_male`, `fixed_part_female` |
| 업종명 | 한국표준산업분류 세세분류 이름 | `industry_name` |

### 2.3 제약

| 제약 | 영향 | 설계 대응 |
| --- | --- | --- |
| 사업자등록번호 없음 | 기업 고유 키가 없다 | 자연키 `(연도, 사업장명, 지역명)`, 연도 간 동일 기업 묶음은 정규화 이름+시도(5.4) |
| 2026년분 미수록 | 최신 공시(기준일 2026-03-31, 4,208곳)가 2027-04 까지 비어 있다 | 화면에 "2025년 공시 기준" 명시, 파일 갱신 시 재적재 |
| 업종이 4업종과 1:1 아님 | KSIC 이름만 있다 | 4업종 연결은 업종명이 아니라 실제 입찰 이력으로 한다(6장) |
| 소속외 세부 구분 없음 | 파견·하도급·용역 비중을 모른다 | 합계만 표시하고 해석 문구에 명시 |

---

## 3. 전체 구조

```mermaid
flowchart LR
    A[공공데이터포털 CSV<br/>15119095] -->|연 1회 수동 다운로드| B[scripts/load_employer_disclosures.py]
    B --> C[(employer_disclosures)]
    B --> D[(employer_disclosure_loads)]
    C --> E[services/employer_leads_linker.py]
    F[(bid_announcements<br/>dminstt_nm / ntce_instt_nm)] --> E
    G[(bid_results<br/>bidwinnr_nm)] --> E
    E --> H[(employer_bid_links)]
    C --> I[services/employer_leads.py]
    H --> I
    I --> J[ui.py /leads/ 목록·상세]
    I --> K[api/v1/leads.py JSON]
```

| 층 | 파일(신규) | 책임 |
| --- | --- | --- |
| 모델 | `src/app/models/employer_disclosures.py` | 3개 테이블 ORM | <!-- command-reality-ignore: 미구현 설계 예정 파일 -->
| 마이그레이션 | `migrations/versions/<rev>_add_employer_disclosure_tables.py` | 새 테이블 생성만 |
| 적재 | `src/app/services/employer_disclosure_loader.py`, `scripts/load_employer_disclosures.py` | CSV 파싱·검증·upsert·이력 | <!-- command-reality-ignore: 미구현 설계 예정 파일 -->
| 연결 | `src/app/services/employer_leads_linker.py` | 이름 정규화, 수요기관·공고기관·낙찰업체 매칭, 집계 | <!-- command-reality-ignore: 미구현 설계 예정 파일 -->
| 조회 | `src/app/services/employer_leads.py` | 목록 필터·정렬·페이지, 상세 조립 | <!-- command-reality-ignore: 미구현 설계 예정 파일 -->
| 화면 | `src/app/templates/leads/list.html`, `leads/detail.html`, `src/app/api/ui.py` 라우트 | SSR | <!-- command-reality-ignore: 미구현 설계 예정 파일 -->
| API | `src/app/api/v1/leads.py` | 같은 서비스의 JSON 노출 | <!-- command-reality-ignore: 미구현 설계 예정 파일 -->

---

## 4. 데이터 모델

새 테이블은 기본 콜레이션 차이를 피하기 위해 `utf8mb4` / `utf8mb4_unicode_ci` 를 명시한다(운영 스키마 기본이 `0900_ai_ci` 라 기존 테이블과 조인 시 콜레이션 충돌이 난다).

### 4.1 `employer_disclosures` (공시 행, 원본 보존)

| 컬럼 | 타입 | 제약 | 설명 |
| --- | --- | --- | --- |
| `id` | BIGINT | PK, auto | |
| `disclosure_year` | SMALLINT | not null | 등록년도 |
| `employer_name` | VARCHAR(300) | not null | 원문 그대로 |
| `employer_name_norm` | VARCHAR(300) | not null, index | 정규화 이름(5.4) |
| `region_name` | VARCHAR(100) | not null | 원문 |
| `sido_name` | VARCHAR(20) | index | 파생 |
| `sigungu_name` | VARCHAR(50) | null | 파생 |
| `industry_name` | VARCHAR(500) | not null, index(prefix) | 원문 |
| `total_workers` | INT | not null | |
| `perm_male` ~ `fixed_part_female` | INT | not null | 12개 수치 |
| `outsourced_total` | INT | not null | 소속외 남+여(적재 시 계산) |
| `outsourced_ratio` | DECIMAL(7,4) | null | 소속외 / (소속 + 소속외), 분모 0 이면 null |
| `fixed_ratio` | DECIMAL(7,4) | null | 기간제 / 소속 |
| `employer_group_key` | CHAR(40) | index | 연도 간 동일 기업 묶음 키(sha1(정규화 이름|시도)) |
| `source_dataset` | VARCHAR(50) | not null | `data.go.kr:15119095` |
| `source_file_sha256` | CHAR(64) | not null | 적재 파일 해시 |
| `raw_row` | JSON | not null | 원 CSV 행(헤더 키) |
| `loaded_at` | DATETIME | not null | |

- 유일 제약: `uq_employer_disclosures_natural (disclosure_year, employer_name, region_name)`.
- 조회 인덱스: `(disclosure_year, sido_name, outsourced_total)`, `(disclosure_year, total_workers)`, `(employer_group_key, disclosure_year)`.
- 같은 연도·이름·지역 중복 행이 원본에 있으면 적재를 실패시키고 보고한다(조용히 합치지 않는다).

### 4.2 `employer_disclosure_loads` (적재 이력)

| 컬럼 | 타입 | 설명 |
| --- | --- | --- |
| `id` | BIGINT PK | |
| `file_name` | VARCHAR(300) | 예: `한국고용정보원_고용형태공시대상기업_20251231.csv` |
| `file_sha256` | CHAR(64) | |
| `row_count` | INT | 헤더 제외 |
| `year_counts` | JSON | `{"2023": 3887, ...}` |
| `inserted` / `updated` / `unchanged` | INT | upsert 결과 |
| `status` | VARCHAR(20) | `success` / `failed` / `dry_run` |
| `error` | TEXT | 실패 사유 |
| `started_at` / `finished_at` | DATETIME | |

같은 해시 파일의 재적재는 허용하되 `unchanged` 로만 기록돼야 한다(멱등성 검증).

### 4.3 `employer_bid_links` (비드박스 연결)

| 컬럼 | 타입 | 설명 |
| --- | --- | --- |
| `id` | BIGINT PK | |
| `employer_group_key` | CHAR(40) | index |
| `link_role` | VARCHAR(20) | `demand`(수요기관), `notice`(공고기관), `winner`(낙찰업체) |
| `matched_name` | VARCHAR(300) | 비드박스 쪽 원 이름 |
| `match_method` | VARCHAR(20) | `exact_norm`, `alias`, `manual` |
| `confidence` | VARCHAR(10) | `high` / `medium` |
| `category` | VARCHAR(10) | `Cnstwk`/`Servc`/`Thng`/`Frgcpt` |
| `notice_count` | INT | 해당 역할·업종 공고(또는 낙찰) 건수 |
| `amount_sum` | DECIMAL(20,0) | 기초금액(낙찰은 낙찰금액) 합 |
| `last_date` | DATETIME | 최근 공고(개찰)일 |
| `window_start` / `window_end` | DATE | 집계 창(기본 최근 3년) |
| `computed_at` | DATETIME | |

- 유일 제약: `(employer_group_key, link_role, matched_name, category)`.
- 연결 테이블은 파생 집계다. 매번 전체 재계산 후 교체(트랜잭션 내 delete+insert)하며 원천이 아니다.

---

## 5. 적재 파이프라인

### 5.1 흐름

```mermaid
sequenceDiagram
    participant Op as 운영자
    participant S as load_employer_disclosures.py
    participant DB as MySQL
    Op->>Op: 포털에서 CSV 다운로드(연 1회)
    Op->>S: --file <csv> --dry-run
    S->>S: 인코딩 판별(CP949 우선, UTF-8 BOM 허용)
    S->>S: 헤더 15개 정확 일치 검사
    S->>S: 행 검증(연도, 정수, 음수 없음, 자연키 중복 없음)
    S-->>Op: 연도별 행 수, 신규·변경·동일 예상치
    Op->>S: --file <csv> --execute
    S->>DB: 연도 단위 트랜잭션 upsert
    S->>DB: employer_disclosure_loads 기록
    S->>DB: 연결 재계산(employer_bid_links)
    S-->>Op: 결과 요약, 종료 코드
```

### 5.2 다운로드를 자동화하지 않는 이유

포털 다운로드는 2단계 요청(`selectFileDataDownload.do` → `fileDownload.do`)이고 반복 시 캡차가 요구될 수 있다. 연 1회 1MB 파일이므로 운영자가 받아 `data/external/employer_disclosures/` 에 두고 스크립트를 돌린다. 이 폴더는 `.gitignore` 대상으로 둔다. 파일 갱신 여부 확인만 연 1회 알림으로 둔다(5.6). <!-- command-reality-ignore: 미구현 설계 예정 파일 -->

### 5.3 검증 규칙(실패 시 종료 코드 1, 부분 적재 없음)

| 규칙 | 기준 |
| --- | --- |
| 헤더 | 15개 컬럼명·순서 정확 일치 |
| 연도 | 2015~(현재 연도) 정수 |
| 수치 | 12개 모두 0 이상 정수, 빈 값은 오류 |
| 일관성 | `total_workers` 와 소속 6개 합의 차이는 경고로만 기록(원자료 정의 차이 가능) |
| 자연키 | 파일 내 `(연도, 사업장명, 지역명)` 중복 0 |
| 행 수 | 연도별 행 수가 직전 적재 대비 30% 이상 줄면 `--allow-shrink` 없이는 거부 |

### 5.4 이름 정규화

연도 간 묶음과 비드박스 매칭에 같은 함수를 쓴다(단일 함수 원칙).

| 단계 | 예 |
| --- | --- |
| NFKC, 공백 정리 | 전각 괄호·연속 공백 통일 |
| 법인격 표기 제거 | `(주)`, `주식회사`, `㈜`, `(유)`, `유한회사`, `(재)`, `재단법인`, `(사)`, `사단법인`, `(복)`, `(복지법인)`, `(법무법인)`, `(학)`, `학교법인`, `(의)`, `의료법인` |
| 괄호 내 부가어 제거 | `(본사)`, `(서울)` 등 지점 표기 |
| 소문자·기호 제거 | 영문 소문자화, `·`, `-`, `.` 제거 |

정규화로 서로 다른 기업이 같은 키가 되는 충돌은 적재 시 집계해 보고한다(같은 연도에 같은 정규화 이름+시도가 2건 이상이면 묶음 키에 원 이름 해시를 덧붙인다).

### 5.5 지역 분해

`지역명` 첫 토큰을 시도로, 나머지를 시군구로 둔다. 시도 표기("서울", "경기", "세종" 등)는 비드박스 `bid_queries.region_groups_payload()` 의 지역 그룹과 같은 이름 체계로 매핑해 화면 필터를 공유한다. 매핑 실패는 `sido_name=NULL` 로 두고 적재 결과에 건수를 보고한다.

### 5.6 갱신 주기

| 시점 | 할 일 |
| --- | --- |
| 매년 5월 1일 | 포털 회차 확인 알림(기존 MLOps 알림 경로 재사용). 새 회차면 운영자가 받아 적재 |
| 적재 직후 | 연결 재계산, Redis 캐시 `leads:*` 삭제 |
| 매일 | 연결 재계산만(새 공고·낙찰이 들어오므로). Arq 크론, 1만 2천 기업 × 3역할 집계는 인덱스로 수십 초 이내 목표 |

---

## 6. 4업종 연결 설계

공시 업종명(KSIC)은 4업종과 대응하지 않으므로, **실제 입찰 데이터에 그 기업이 나타나는지**로 연결한다.

### 6.1 연결 역할

| 역할 | 비드박스 쪽 키 | 의미 | 회원에게 주는 정보 |
| --- | --- | --- | --- |
| `demand` | `bid_announcements.dminstt_nm`, `bid_results.dminstt_nm` | 그 기업이 수요기관으로 발주 | 업종별 발주 건수·금액·최근 공고, 해당 공고 목록 링크 |
| `notice` | `bid_announcements.ntce_instt_nm` | 그 기업이 직접 공고 | 위와 같음 |
| `winner` | `bid_results.bidwinnr_nm` | 그 기업이 낙찰자 | 경쟁사 성격 표시(영업 대상이 아니라 경쟁자일 수 있음) |

### 6.2 매칭 규칙

| 방식 | 조건 | 신뢰도 |
| --- | --- | --- |
| `exact_norm` | 정규화 이름 완전 일치 + (수요기관 테이블에 지역이 있으면) 시도 일치 | high |
| `exact_norm` 지역 미확인 | 정규화 이름 완전 일치, 지역 비교 불가 | medium |
| `alias` | 수동 별칭 표(`data/reference/employer_aliases.csv`)로 일치 | high | <!-- command-reality-ignore: 미구현 설계 예정 파일 -->
| 유사도 매칭 | 하지 않는다. 오매칭이 영업 정보 신뢰를 깨뜨린다 | - |

- 화면에는 high 만 기본 노출하고 medium 은 "이름 일치(지역 미확인)" 표지와 함께 접어서 보여 준다.
- 적재 후 무작위 50건 표본을 사람이 검수해 high 정밀도 95% 이상을 확인한다(검수 기록은 `docs/analysis/`).

### 6.3 업종 관련성 표지

연결이 없는 기업(대다수 민간 기업)도 영업 대상이므로, 공시 수치로 신호를 둔다. 판정이 아니라 **필터용 표지**이며 화면 문구도 "가능성" 으로 쓴다.

| 표지 | 규칙(초기값, 운영 후 조정) |
| --- | --- |
| 외주 인력 많음 | `outsourced_total >= 100` 또는 `outsourced_ratio >= 0.2` |
| 외주 확대 | 최근 2개년 `outsourced_total` 증가율 10% 이상 |
| 공공 발주 이력 | `demand`/`notice` 연결 high 1건 이상 |

---

## 7. 화면 설계

### 7.1 메뉴와 경로

| 항목 | 값 |
| --- | --- |
| 좌측 메뉴 | "고객사 찾기" (낙찰 결과 아래). `active_nav='leads'`, 데스크톱·모바일 메뉴 둘 다 |
| 목록 | `GET /leads/` |
| 상세 | `GET /leads/{group_key}/` (연도 간 묶음 단위) |
| 권한 | 로그인 필수(`get_current_user`, 미로그인 시 `_login_redirect`). 등급 제한은 결정 D2 |

`/leads/{group_key}/` 는 다른 문자열 경로보다 뒤에 등록한다(기존 `/bids/{pk}` 422 사례).

### 7.2 목록 `/leads/`

| 영역 | 내용 |
| --- | --- |
| 필터 | 공시연도(기본 최신), 시도(다중), 업종명 검색어, 상시근로자 구간(300~499 / 500~999 / 1,000~4,999 / 5,000 이상), 소속외 인원 최소값, 표지(외주 인력 많음·외주 확대·공공 발주 이력), 기업명 검색 |
| 정렬 | 소속외 인원 많은순(기본), 소속외 비율 높은순, 상시근로자 많은순, 외주 증가율, 기업명 |
| 열 | 기업명, 지역, 업종, 상시근로자, 소속외(비율), 전년 대비, 표지, 공공 발주 업종 아이콘(공사·용역·물품·외자) |
| 페이지 | 30건, 최대 페이지 상한은 기존 `MAX_LIST_PAGE` 정책 따름 |
| 하단 | 출처 문구(7.4) |

### 7.3 상세 `/leads/{group_key}/`

| 블록 | 내용 |
| --- | --- |
| 개요 | 기업명(원문), 지역, 업종, 최신 공시연도 |
| 고용 구성 | 최신 연도 소속(무기·기간제·단시간)·소속외 막대, 성별 분해 |
| 추이 | 2023~2025 상시근로자·소속외 꺾은선 |
| 공공 조달 이력 | 6.1 역할별·업종별 건수·금액·최근일, 공고 목록으로 가는 링크(`/bids/?q=<기관명>`) |
| 외부 링크 | 고용24 고용형태공시 검색 화면(사업장명 검색 파라미터) |
| 해석 안내 | "소속외 근로자는 파견·하도급·용역 합계이며 세부 구분은 공시되지 않습니다." |

### 7.4 출처 표기(목록·상세 공통)

"출처: 한국고용정보원 고용형태공시대상기업(공공데이터포털, 2025년 공시 기준). 공시 대상은 상시근로자 300인 이상 사업주입니다."

### 7.5 스타일

기존 `bids/results.html` 의 표·필터 패턴과 Tailwind 클래스를 재사용한다. 템플릿 변경 병합 시 `build:css` 재빌드와 계산 스타일 대조를 수행한다(기존 운영 규칙).

---

## 8. API

| 메서드 | 경로 | 응답 |
| --- | --- | --- |
| GET | `/api/v1/leads` | 목록(필터·정렬 파라미터는 7.2 와 동일), `total`, `page`, `items[]` |
| GET | `/api/v1/leads/{group_key}` | 상세(연도별 행, 연결 집계) |
| GET | `/api/v1/leads/meta` | 최신 적재 연도, 적재 시각, 출처 문구, 필터 선택지 |

인증은 기존 v1 API 와 같다. 대량 내려받기 방지를 위해 페이지 크기 상한 50, 기존 사용자별 요청 한도를 적용한다.

---

## 9. 성능

| 항목 | 설계 |
| --- | --- |
| 데이터 규모 | 공시 1만 2천 행, 연결 수만 행. MySQL 인덱스만으로 충분, Meilisearch 색인 불필요 |
| 목록 질의 | 최신 연도 + 필터 → 인덱스 `(disclosure_year, sido_name, outsourced_total)` |
| 전년 대비 | 적재 시 미리 계산해 컬럼으로 두지 않고, 목록 질의에서 `employer_group_key` self join(연도-1) 1회. 실측 후 느리면 파생 컬럼화 |
| 캐시 | 필터 선택지·meta 는 Redis `leads:meta` 1일 |
| 목표 | 목록 P95 300ms 이하, 상세 P95 200ms 이하(무부하, `--wait-quiet` 측정 규칙) |

---

## 10. 법·이용 조건

| 항목 | 판단 |
| --- | --- |
| 데이터 이용 | 포털 표기 "이용허락범위 제한 없음". 상업 서비스 재제공 가능으로 판단하되 출처 표기는 유지 |
| 개인정보 | 적재 컬럼은 법인 단위 집계 수치·사업장명·지역·업종뿐. 개인사업자 이름이 사업장명인 경우가 있을 수 있어 적재 시 법인격 표기가 없는 행 수를 보고하고 결정 D4 로 노출 여부를 정한다 |
| 화면 수집 | 하지 않는다(robots.txt 는 `/gongsi/` 를 막지 않지만 이용약관 미확인) |
| 영업 연락 | 이 기능은 연락 수단을 제공하지 않는다. 회원이 공시 기업에 연락하는 것은 회원 책임이며 화면에 안내 문구를 둔다 |

---

## 11. 시험

| 대상 | 시험 |
| --- | --- |
| 파서 | CP949·UTF-8 BOM 파일, 헤더 불일치 거부, 음수·빈 값 거부, 자연키 중복 거부 |
| upsert | 같은 파일 2회 적재 시 `unchanged` = 행 수, 신규 연도 추가 시 기존 연도 불변 |
| 정규화 | 법인격 표기 표 전체, 충돌 처리 |
| 지역 분해 | 17개 시도 표기, 세종, 매핑 실패 보고 |
| 연결 | 정규화 일치 high, 지역 불일치 제외, 유사 이름 비매칭(반례 고정) |
| 화면 | 미로그인 리다이렉트, 필터·정렬 조합, 빈 결과, 출처 문구 존재 |
| API | 페이지 크기 상한, 잘못된 group_key 404 |
| 픽스처 | 실제 CSV 를 저장소에 넣지 않는다. 원문 행 형식의 합성 20행 픽스처를 둔다 |

표준 검증: `uv run pytest tests/ -q -m 'not data_assets'`, `python3 scripts/validate_agent_rules.py --quiet`, mypy, 템플릿 변경분 `build:css` 무차이.

---

## 12. 작업 분할(Orca Task)

빌더 opencode Go `deepseek-v4.1-flash`, 리뷰어 opencode Go `glm-5.3-flash`. 동시 쓰기 3대 상한 안에서 의존성대로 진행한다.

```mermaid
flowchart TD
    T1[T1 모델·마이그레이션] --> T2[T2 적재기·스크립트]
    T1 --> T3[T3 이름 정규화·연결 서비스]
    T2 --> T4[T4 조회 서비스·API]
    T3 --> T4
    T4 --> T5[T5 화면·메뉴]
    T2 --> T6[T6 운영 적재·검수]
    T3 --> T6
```

| Task | 산출물 | 위험도 | effort | 비고 |
| --- | --- | --- | --- | --- |
| T1 | 모델 3개, 마이그레이션, 모델 시험 | medium | high | 운영 DB 적용은 리뷰 후 별도 승인 |
| T2 | 파서·검증·upsert·이력, 스크립트, 시험 | medium | high | T3 와 병렬 가능(파일 겹침 없음) |
| T3 | 정규화 함수, 연결 집계, 별칭 표, 시험 | high | max | 오매칭 반례 시험 필수 |
| T4 | 목록·상세 조회, v1 API, 시험 | medium | high | |
| T5 | 템플릿 2개, 메뉴 2곳, 라우트, CSS 재빌드 | medium | high | 계산 스타일 대조 |
| T6 | 운영 적재, 표본 50건 검수, 성능 측정 | - | - | 코디네이터 직접, 운영 DB 쓰기 승인 필요 |

---

## 13. 위험

| 위험 | 영향 | 대응 |
| --- | --- | --- |
| 이름 오매칭 | 잘못된 발주 이력 표시로 신뢰 하락 | 정확 일치만, 표본 검수, medium 표지 |
| 파일 형식 변경 | 적재 실패 | 헤더 정확 일치 검사로 즉시 실패, 이력에 사유 |
| 2026년분 공백 | 최신성 불만 | 기준연도 명시, 2027-04 재적재 알림 |
| 공시 대상 한정 | 중소 고객사 누락 | 화면에 대상 범위 명시. 확대는 후속(국민연금 사업장 등, 별도 결정) |
| 콜레이션 충돌 | 연결 조인 오류·성능 저하 | 새 테이블 `utf8mb4_unicode_ci` 명시 |

---

## 14. 후속 확장(이번 범위 밖)

| 확장 | 조건 |
| --- | --- |
| 국민연금 가입 사업장(월간 파일)으로 중소 기업 확대 | 사용자 결정, 별도 설계 |
| 나라장터 사용자정보서비스 조달업체 기본정보(종업원수) | 활용신청 후 |
| 관심 고객사 저장·알림(새 공고 발주 시) | 화면 사용량 확인 후 |

---

## 15. 완료 기준

| 항목 | 기준 |
| --- | --- |
| 적재 | 12,120행, 연도별 행 수 일치, 재적재 멱등 |
| 연결 | high 표본 정밀도 95% 이상 |
| 화면 | 목록·상세·필터·정렬 동작, 출처 표기, 모바일 메뉴 |
| 성능 | 9장 목표 충족(무부하 실측) |
| 검증 | 전체 시험 통과, 규칙 검사 통과, CI 성공 |

---

## 16. 결정 대기

| 번호 | 결정 | 권장안 |
| --- | --- | --- |
| D1 | 2026년분 화면 수집 여부 | 하지 않음. 2027-04 파일 공개 때 적재 |
| D2 | 페이지 공개 범위 | 로그인 회원 전체. 유료 등급 제한은 과금 결정(회의 자료 항목) 뒤 |
| D3 | 메뉴 이름 | "고객사 찾기" |
| D4 | 법인격 표기 없는 사업장명(개인사업자 가능성) 노출 | 적재 결과 건수 확인 후 결정, 기본은 노출 |
| D5 | 연결 역할 중 `winner`(낙찰자) 노출 | 노출하되 "경쟁사 가능" 표지 |
| D6 | 새 테이블 3개 생성(스키마 추가) | 승인 요청. 기존 테이블 변경 없음 |
