# 2026-12-01 세션 인수인계 (AI 입찰 코파일럿 1~4단계 구현)

> **작성 시각**: 2026-12-01 KST 세션 종료 시
> **main HEAD**: `586123f7` (`merge: 코파일럿 서버 PDF 와 첨부 수집 트리거 통합 5를 병합한다`) 다음의 이 문서 병합 커밋
> **Orca Run**: `run_edc8dc8dc18d` (빌더 opencode Go `deepseek-v4.1-flash`, 리뷰어 opencode Go `glm-5.3-flash`)
> **상태**: 설계서 `docs/design/ai_bid_copilot_stages_design_20261130.md` 1~4단계 중 사용자 결정 없이 가능한 범위 구현·병합 완료. 워커 0대. Docker 프로젝트 컨테이너 실행 중(app, worker, db, redis, meilisearch)

---

## 0. 다음 세션 첫 할 일

| 순서 | 할 일 | 근거 |
| --- | --- | --- |
| 1 | 이 문서 병합 커밋의 CI 결과 확인(`d7b49853` 이후 공급망 보안 검증은 통과 확인됨) | 5.3 |
| 2 | 사용자 결정 대기 4건 확인 | 3장 |
| 3 | 운영 설정 4건 적용 여부 확인(챗봇 숨김, PDF 글꼴, 공공데이터 키 2개) | 4장 |
| 4 | 1단계 완료 기준(설계서 5.10) 실측: 최근 공고 50건 01 판정 원문 대조, 카드 API P95 300ms·칩 추가 지연 P95 50ms(무부하 측정 규칙) | 6장 |
| 5 | 화면 실기 확인: 목록 칩, 상세 AI 입찰 전략 영역, 인쇄 리포트, 마이페이지 보유 면허·사용량(계산 스타일 대조) | 6장 |

---

## 1. 병합한 것 (main)

| 병합 커밋 | 내용 | 검증 |
| --- | --- | --- |
| `b175e887` | 게이트 11 이 워크트리 venv editable finder 때문에 새 모듈 브랜치를 not_proven 으로 오판하던 결함 수정 | 리뷰 pass, strict, 전량 |
| `d3290927` | 1단계 W0 설계서 오기 수정·D1 결정 기록, A1 자격 판정 엔진, A2 발주처 성향 집계, A3 CHATBOT_UI_ENABLED | 각 리뷰 pass, 통합 strict |
| `9fd760de` | 3단계 C12 첨부 내려받기·PDF/HWPX 추출 순수 계층 | 리뷰 pass(반례 5건) |
| `a0609dbb` | 1단계 A4 3줄 요약·목록 칩·카드 API(성능 기준선 경로 56->59) | 리뷰 pass |
| `dc8d1d97` | frontend cross-spawn 7.1.2(GHSA-ghv9-86vm-4v8m CRITICAL) | audit 필터·프런트 시험·빌드 |
| `0c5b7f35` | 2~4단계 새 테이블 15개(리비전 e2f3a4b5c6d7->e3f4a5b6c7d8->e5f6a7b8c9d0), G1 스키마 서명 기준선 갱신 | 리뷰 pass, 운영 DB 적용(2장) |
| `abb6e9a2` | 통합 2: C4 독소조항 스캐너·법정 기준표, D12 사업자번호·국세청·조달청 클라이언트, A5 목록 칩·상세 전략 화면, B4 인쇄 리포트, B1 이용 이벤트·보존 크론, B3 보유 면허·실적 자기 신고 | 각 리뷰 pass(B4 생략), 통합 strict |
| `b2de9dc3` | B2 기능 등록표(9.3)·이용권·사용량 원장 | 리뷰 pass |
| `05b75899` | 통합 3: D2 제재 일 1회 수집, C2b HWP 5.x 해독기(olefile), C2c HWP 표 셀 감지, C5a 첨부 저장·90일 보존, B5 화면 이벤트 전송·인쇄 버튼 | 각 리뷰·재리뷰 pass |
| `8504c459` | 통합 4: E1 02 리스크 카드·요약·칩, G1 인쇄 이용량 차감·마이페이지 사용량 | 리뷰·재리뷰 pass |
| `42ac3e39` | H1 CI 시험 작업에서 actionlint-py 설치 제외(lint 그룹) | 리뷰 pass, 그러나 회귀 유발(5.3) |
| `d7b49853` | H1 회귀 수정: 운영 내보내기 `--no-default-groups` | 코디네이터 직접, strict(Docker 빌드 포함) |
| `586123f7` | 통합 5: D6 reportlab 서버 PDF, F1 02 카드 요청 시 첨부 수집·분석 Arq 작업·보존 크론 | 리뷰·재리뷰 pass |

---

## 2. 운영 DB 변경

| 항목 | 내용 |
| --- | --- |
| 백업 | `data/backups/snapshots/snapshot_20261201_042551` (DB 덤프 2.4GB, ChromaDB, 모델, 원문). 컨테이너 mysqldump(`MYSQL_CLIENT_CONTAINER=refac_bid_box-db-1`) |
| 적용 | `alembic upgrade head`: `c9d0e1f2a3b4` -> `e5f6a7b8c9d0` (사용자 승인 2026-12-01) |
| 결과 | 테이블 49 -> 64, 기존 49개 테이블 컬럼 정의 해시 변경 0건 |
| 기준선 | `data/backups/schema_signature_baseline.json` 재생성(기존 49개 서명 불변) |

---

## 3. 사용자 결정 대기

| 번호 | 결정 | 막힌 구현 |
| --- | --- | --- |
| D4-1 | 사업자번호 암호화 저장용 `cryptography` 직접 의존성 승인(현재 간접 설치만) | D1 사업자번호 저장, D3 낙찰 실적 자동 산출(2025-01 이후 raw_data 만 가능) |
| D4-3 | PG 선정·계약 | D4 결제·크레딧·구독, billing_* 5개 테이블 |
| D4-5 | 요금·무료 범위 | 4단계 tier 전환(features.py 의 tier_stage4), D5 조직 단위 이용량 공유 |
| D1-4 운영 | 운영 챗봇 숨김 적용 시점(결정은 '1단계 배포와 동시') | 4장 |

결정 기록: `docs/design/ai_bid_copilot_stages_design_20261130.md` 13장(D1-1~D1-4 확정), 사용자 승인 olefile·reportlab, D4-2 국세청 상태조회 우선.

---

## 4. 운영 설정 (적용 전)

| 설정 | 현재 | 필요한 조치 |
| --- | --- | --- |
| `CHATBOT_UI_ENABLED` | True(기본) | 운영 .env 에 false (D1-4). 관리자는 계속 접근 가능 |
| `COPILOT_PDF_FONT_PATH` | 빈 값 -> PDF 내려받기 꺼짐 | 운영 컨테이너에 한글 TTF(OFL 등 라이선스 확인) 경로 지정 |
| `G2B_USRINFO_SERVICE_KEY` | 기존 키 | 공공데이터포털 15129466(조달청 사용자정보 서비스) 활용신청 승인 확인 후 제재 수집 실동작 확인 |
| `NTS_BIZ_STATUS_SERVICE_KEY` | 빈 값 -> 비활성 | 국세청 15081808 활용신청 후 지정 |

---

## 5. 운영 교훈 (메모리에 기록함)

### 5.1 Capsule 사양 오류가 리뷰 결함의 절반

리뷰 fail 4건 중 3건(C2b HWP 제어 문자 폭, C5a 해시 비교 모순, E1 category 'Goods')의 원인 일부가 코디네이터 Capsule ground_truth 오기였다. 실데이터·명세를 먼저 확인하고 적을 것(category 값은 운영 DB 로 확인: Cnstwk, Servc, Thng, Frgcpt).

### 5.2 런처 preamble 300초 제한

미리 띄운 opencode 런처는 300초 뒤 죽고, 뒤늦은 dispatch 는 exit 0 이어도 무인이었다(C2b 재작업 몇 시간 정체). 런처는 dispatch 직전에 만들고 dispatch 뒤 화면을 확인한다.

### 5.3 GitHub 릴리스 다운로드 HTTP 618 과 uv 그룹 누출

- 하루 4회 CI 가 GitHub 릴리스 자산 다운로드 `HTTP Error 618: jwt:expired` 로 실패(actionlint-py 빌드 3회, syft 설치 1회). 재실행으로 통과.
- H1 로 actionlint-py 를 기본 그룹 lint 로 옮기자 `uv export --no-dev` 가 lint 를 남겨 운영 이미지에 Go 바이너리가 들어갔고 Trivy 가 Go stdlib HIGH CVE 로 실패했다. `d7b49853` 로 수정. 의존성 그룹 변경 Task 는 Dockerfile 포함 모든 `uv export|sync` 사용처를 체크리스트에 넣는다.
- syft 설치 실패는 아직 근본 대응 없음(후속).

### 5.4 게이트 11 오판 수정

새 하위 모듈을 추가하는 브랜치를 not_proven 으로 오판하던 결함을 `b175e887` 로 고쳤다(부트스트랩이 editable finder 제거).

### 5.5 의존성 변경 병합 뒤 이미지 재빌드

olefile·reportlab 이 들어간 병합 뒤 `docker compose restart app` 만 하자 app 이 `ModuleNotFoundError: olefile` 로 재시작을 반복했다. `docker compose build app worker && docker compose up -d app worker` 로 복구했다(이미지에 olefile·reportlab 설치, actionlint 없음 확인). worker 시간대는 `TZ=Asia/Seoul` 로 크론 KST 전제가 맞다.

### 5.6 통합 브랜치 병합

리뷰 통과 브랜치를 통합 브랜치로 묶어 strict 게이트·전량 시험을 한 번에 받는 방식으로 CI 대기를 줄였다. 새 워크트리에서 템플릿이 바뀐 통합본을 판정할 때는 `npm ci` 를 먼저 한다(CSS 빌드 능력).

---

## 6. 남은 과업

| 과업 | 상태 | 비고 |
| --- | --- | --- |
| 1단계 완료 기준 실측(5.10) | 미착수 | 50건 원문 대조, P95 측정(`--wait-quiet 2400`) |
| 화면 실기 확인 | 미착수 | 템플릿 변경 다수. 계산 스타일 대조 규칙 |
| 3단계 정답 세트(7.5) | 미착수 | 용역 공고 100건 조항 값 수작업 기록(사용자 참여). 미달 조항 화면 끄기 |
| 9.4 관측 | 미착수 | 카드 API 지연·오류율, 판정 분포 일별 기록(메트릭 모듈 부재) |
| D1·D3·D4·D5 | 결정 대기 | 3장 |
| syft 설치 다운로드 실패 대응 | 후속 | 5.3 |
| 관리규정외 수기심사 첨부 인용 조사(11-30 인수인계 2장) | 대기 | 이번 3단계 첨부 수집·HWP 추출 계층을 재사용할 수 있다 |
