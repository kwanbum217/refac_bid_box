# 환경변수 명세

> **작성일**: 2026-07-31
> **갱신일**: 2026-12-25
> **상태**: 운영 계약
> **관련**: [`.env.example`](../../.env.example)

---

## 1. 목적

refac_bid_box에서 사용하는 모든 환경변수의 **단일 명세**입니다. 실제 값은 `.env`에만 저장하며, 본 문서에는 키명과 용도만 기록합니다.

---

## 2. 환경변수 매트릭스

### 2.1 Application

| 변수 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- |
| `ENVIRONMENT` | 아니오 | `development` | 실행 환경 (`development` / `staging` / `production`) |
| `SECRET_KEY` | **예** | - | 32자 이상의 애플리케이션 시크릿 키 (랜덤값) |
| `DEBUG` | 아니오 | `false` | 디버그 모드 (운영은 `false` 강제) |
| `LOG_LEVEL` | 아니오 | `INFO` | 애플리케이션·워커 로그 레벨. `DEBUG`·`INFO`·`WARNING`·`ERROR`·`CRITICAL` 만 허용하며 그 외 값은 기동을 거부합니다 |
| `CSRF_PROTECTION_ENABLED` | 아니오 | `true` | SSR 상태 변경 폼의 CSRF 이중 제출 토큰 검증 여부 |
| `CHATBOT_UI_ENABLED` | 아니오 | `true` | 챗봇 화면 노출 여부. `false` 이면 메뉴·바로가기를 숨기고 `/chatbot/`·`/chat/` 페이지와 `/api/v1/chatbot` 하위 API 를 404 로 막습니다. 관리자(`is_staff`)는 `false` 에서도 접근할 수 있습니다. 운영 compose 기본값은 `false` 이며 관리자도 비밀번호 보호가 필요합니다 |
| `CHATBOT_BACKGROUND_ENABLED` | 아니오 | `true` | 챗봇 전용 배경 작업 스위치. `false` 이면 기동 벡터 예열, RAG 통계 예열 크론·수집 뒤 큐 적재, 야간 파이프라인의 `rag` 단계를 건너뜁니다. 개발 기본값 `true` 로 기존 동작을 유지하고 운영 compose 기본값은 `false` 입니다 |
| `COPILOT_PDF_FONT_PATH` | 아니오 | - | AI 입찰 코파일럿 PDF 리포트(설계서 8.6)에 임베딩할 한글 글꼴 파일(TTF/OTF) 경로. 절대 경로 또는 프로젝트 루트 기준 상대 경로이며 저장소에는 글꼴을 넣지 않습니다. 비어 있거나 파일이 없으면 `/bids/{pk}/strategy/report.pdf` 와 인쇄 화면의 PDF 내려받기 링크를 끄고 404 로 응답합니다 |
| `COPILOT_CREDITS_ENABLED` | 아니오 | `false` | 코파일럿 크레딧 차감 활성화 여부. 원장 배포 뒤 스모크 시험을 거쳐 켭니다. `false` 이면 차감 연결이 크레딧을 쓰지 않습니다 |
| `COPILOT_CREDIT_GRANT_MAX` | 아니오 | `1000` | 관리자 1회 크레딧 지급 상한(개). 1회 1~이 값이며 지급 사유가 필수입니다 |
| `COPILOT_CREDIT_DEEP_REPORT_UNITS` | 아니오 | `1` | 기능별 크레딧 차감 단가. `deep_report` 만 이 값이고 나머지 기능은 0(무료)입니다 |
| `COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED` | 아니오 | `false` | 서비스 4개 업종(파견·경비·위생관리·유료직업소개) 과업지시서의 불리한 조항 5개(인력 교체, 일방 해지, 대가 삭감, 책임 전가, 추가 변상)를 독소조항 스캐너 결과와 02 카드에 노출할지 여부. 정답 세트 채점 전까지 기본값은 `false` 이며, 꺼져 있으면 기존 5개 조항 결과만 나옵니다 |
| `MANUAL_EVAL_RECLASS_PIN_ENABLED` | 아니오 | `false` | 낙찰방법명이 '적격심사제-관리규정외 수기심사'(낙030001)인 용역 공고를, 첨부 판정이 qualification 과 함께 찾은 등록 규칙 키로 계산할지 여부. 기본값은 꺼짐이며, 꺼져 있으면 기존처럼 MANUAL_EVALUATION 으로 차단합니다. 켜져 있어도 규칙 키가 없거나 등록 규칙으로 해석되지 않거나 인용 별표의 추정가격 띠가 DB 값과 어긋나면 차단을 그대로 유지합니다. |
| `COPILOT_RISK_INDUSTRY_CLAUSES_VISIBLE` | 아니오 | `unilateral_termination,extra_compensation` | 업종 조항을 켰을 때 02 카드에 노출할 조항(쉼표 구분). 2026-12-04 사용자 검수 정답 세트에서 정밀도 0.95·재현율 0.85 를 넘은 일방 해지·추가 변상만 기본값이다. 나머지(인력 교체 정밀도 0.85, 대가 삭감 0.78, 책임 전가 재현율 0.20)는 스캔·저장하되 화면에서 숨긴다 |
| `COPILOT_RISK_PREANALYZE_ENABLED` | 아니오 | `true` | 입찰 중인 대상 업종 공고의 독소조항을 미리 분석하는 정기 작업(08:40, 13:40) 실행 여부 |
| `COPILOT_RISK_PREANALYZE_LIMIT` | 아니오 | `60` | 사전 분석 정기 작업 1회에 처리하는 공고 수 상한. 남은 공고는 다음 실행이 이어 갑니다 |
| `COPILOT_RISK_PREANALYZE_INTERVAL_SECONDS` | 아니오 | `5.0` | 사전 분석에서 공고 사이에 두는 대기 시간(초) |
| `CORS_ALLOWED_ORIGINS` | 운영·스테이징은 **예** | - | 자격증명 요청을 허용할 오리진 목록. 콤마 구분, 스킴 포함 |
| `CORS_DEV_ALLOW_ALL` | 아니오 | `false` | `development` 에서만 임의 오리진 허용 여부. `staging`·`production` 에서는 효력이 없고 `CORS_ALLOWED_ORIGINS` 명시가 필수입니다 |
| `TRUSTED_PROXY_IPS` | 운영 **예** | - | `X-Forwarded-For` 를 신뢰할 리버스 프록시 IP 또는 CIDR 목록 (콤마 구분). 비면 TCP 피어 주소를 클라이언트 IP 로 씁니다. 운영 compose 는 필수로 요구하며 `egress` 고정 서브넷 `172.30.0.0/24` 를 넣습니다 |
| `AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS` | 아니오 | `10` | IP 축 로그인 시도 최대 허용 횟수 |
| `AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS` | 아니오 | `5` | 계정 축 로그인 시도 최대 허용 횟수 |
| `AUTH_RATE_LIMIT_LOCKOUT_SECONDS` | 아니오 | `300` | 로그인 시도 초과 시 잠금 유지 시간 (초) |
| `MAX_REQUEST_BODY_SIZE` | 아니오 | `10485760` | HTTP 요청 본문 크기 상한 (바이트, 10MB) |
| `ANONYMOUS_API_RATE_LIMIT_MAX_REQUESTS` | 아니오 | `30` | 익명 API 요청 쿼터 (IP별 윈도우당 최대 횟수) |
| `ANONYMOUS_API_RATE_LIMIT_WINDOW_SECONDS` | 아니오 | `60` | 익명 API 요청 쿼터 윈도우 (초) |
| `RATE_LIMIT_EXEMPT_USERNAMES` | 아니오 | - | 로그인 사용자 API 한도에서 면제할 사용자 이름 목록 (콤마 구분). 성능 측정 전용이며 `ENVIRONMENT=production` 에서는 값이 있어도 무시합니다 |
| `READINESS_REQUIRE_WARMUP` | 아니오 | `false` | warmup 미완료를 503(`not_ready`)으로 승격할지 여부. 운영 compose 는 `true`. 예열이 끝난 뒤에는 선택 항목(`llm`·`vector_search`·`search`) 실패만 있으면 `degraded` 200 으로 통과하고 실패 항목을 응답에 남기며, predictor 실패는 계속 503 입니다. 예열이 300초를 넘기면 남은 작업을 실패로 간주합니다 |
| `READINESS_REQUIRE_LLM` | 아니오 | `false` | LLM 미가용을 503(`not_ready`)으로 승격할지 여부. 운영 compose 는 `false` 라 LLM 장애는 `degraded` 로 통과합니다 |
| `SIGNUP_RATE_LIMIT_MAX` | 아니오 | `10` | IP 축 회원가입 최대 허용 횟수 (고정 윈도우). Redis 장애 시 로그인·회원가입은 503, 익명 API 는 통과 |
| `SIGNUP_RATE_LIMIT_WINDOW_SECONDS` | 아니오 | `3600` | 회원가입 시도 제한 윈도우 시간 (초, 기본 3600초 = 1시간) |
| `WEB_CONCURRENCY` | 아니오 | `1` | Docker Compose app 서비스의 Uvicorn 워커 프로세스 수. FastAPI 설정 모델이 읽는 값이 아니라 `docker-compose.yml`의 `command`가 직접 소비합니다. 3워커 이상은 100ms 목표에 실패해 기본값에서 철회된 수동 실험 옵션입니다 |
| `APP_MEMORY_LIMIT` | 아니오 | `6G` | 운영 compose app 컨테이너 메모리 한도. 실측 최대 4.1GiB 보다 여유 있게 잡은 기본값이며 `docker-compose.prod.yml` 보간 변수입니다 |
| `WORKER_MEMORY_LIMIT` | 아니오 | `6G` | 운영 compose worker 컨테이너 메모리 한도. 재학습 최대 3.7GB 와 동시 작업을 고려한 기본값이며 `docker-compose.prod.yml` 보간 변수입니다 |
| `TZ` | 아니오 | `Asia/Seoul` | 컨테이너 OS 시간대. `docker-compose.yml`과 `docker-compose.prod.yml`의 app·worker·backup 서비스가 같은 값을 받습니다. `date.today()` 기반 마감 창을 KST 로 계산하기 위한 Compose 전용 값이며 애플리케이션 설정 모델은 읽지 않습니다 |

요청 제한 정책: Redis 장애 시 로그인·회원가입은 503, 익명 API 는 통과합니다. 인증 보안을 위해 로그인 및 회원가입 시도 제한은 fail-closed 로 처리하며, 일반 서비스 가용성을 위해 익명 API 요청 제한은 fail-open 으로 통과시킵니다. 로그인 사용자에게는 별도의 인증 사용자 쿼터(사용자당 60초 120회)가 챗봇·예측·평가 API 에 적용되며, 이 한도는 코드 상수라 환경변수로 조정하지 않습니다.

현재 FastAPI 설정 모델이 읽는 애플리케이션 키는 위 항목들입니다. `APP_ENV`,
`APP_SECRET_KEY`, `APP_DEBUG`, `APP_ALLOWED_HOSTS`는 이전 Django 설계의 명칭이므로
이 프로젝트의 `.env`에 사용하지 않습니다. 허용 호스트 목록은 현재 설정 모델에
구현되어 있지 않아 별도 환경변수로 추가하지 않습니다.

`WEB_CONCURRENCY`는 위 애플리케이션 설정과 달리 애플리케이션 코드가 아니라
`docker-compose.yml`의 app 서비스 `command`가 `--workers` 인자로 그대로
전달하는 Compose 전용 변수입니다. Arq `worker` 서비스에는 적용되지 않습니다.
실제 Docker 실측치와 3·4워커 기각 판정, 안전 기본값 1의 근거는
[`docs/ops/uvicorn_worker_scaling_candidate_20260813.md`](uvicorn_worker_scaling_candidate_20260813.md)를 참조하십시오.

`TZ`도 `WEB_CONCURRENCY`와 같이 애플리케이션 코드가 아니라 Compose가 컨테이너 OS
시간대를 정하는 값입니다. app·worker·backup 세 서비스에 같은 값을 두어야 하며,
앱이 UTC로 남으면 KST 00~09시에 `date.today()`로 만드는 오늘·내일·이번 주 마감
창이 하루 밀립니다.

`ENVIRONMENT`는 표의 세 값만 허용합니다. 오타나 임의 값은 개발 환경으로 강등하지
않고 시동을 거부합니다. `SECRET_KEY`가 없거나 32자보다 짧아도 애플리케이션은
시작하지 않습니다. 또한 `ENVIRONMENT=production`과 `ENVIRONMENT=staging`에서는
예제 시크릿, `DEBUG=true`, 기본 DB 비밀번호를 똑같이 거부하고
`CORS_ALLOWED_ORIGINS` 명시를 요구합니다. staging 도 외부에 노출될 수 있고
`SECRET_KEY`가 CSRF·자동화 확인·워커 콜백 토큰 서명에 쓰이기 때문입니다
(2026-10-11 보안 검토 M3). Docker Compose도
`.env`에 `SECRET_KEY`가 없으면 구성 단계에서 실패하도록 동일한 계약을 사용합니다.
애플리케이션은 `.env`를 실행 위치가 아니라 프로젝트 루트에서 읽습니다.

`ENVIRONMENT`에 따라 갈리는 노출 정책은 다음과 같습니다.

| 항목 | development | staging | production |
| --- | --- | --- | --- |
| `/docs`, `/redoc`, `/openapi.json` | 노출 | 노출 | 세 경로 모두 404 |
| CORS 허용 오리진 | `CORS_ALLOWED_ORIGINS`가 비면 `CORS_DEV_ALLOW_ALL`에 따라 임의 오리진, 값이 있으면 그 목록 | `CORS_ALLOWED_ORIGINS` 목록만 | `CORS_ALLOWED_ORIGINS` 목록만 |
| `CORS_DEV_ALLOW_ALL` | 오리진이 비었을 때만 효력 | 무시 | 무시 |
| `CORS_ALLOWED_ORIGINS` 미설정 | 허용 | **시동 거부** | **시동 거부** |
| `CORS_ALLOWED_ORIGINS`에 `*` 포함 | 허용 | **시동 거부** | **시동 거부** |

CORS는 `allow_credentials=true`로 동작합니다. Starlette은 자격증명이 실린 요청에
와일드카드를 쓰면 `*` 대신 요청 `Origin`을 그대로 반사하고
`Access-Control-Allow-Credentials: true`를 붙이므로, 와일드카드는 사실상 임의
오리진 허용입니다. 운영과 스테이징에서 목록을 강제하는 이유입니다. 문서 경로는 `docs_url`만
닫으면 `/openapi.json`이 남아 스키마가 그대로 공개되므로 세 경로를 함께 닫습니다.

### 2.2 Database

| 변수 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- |
| `DATABASE_URL` | 아니오 | `mysql+pymysql://root:rootpassword@localhost:3306/procurement` | 애플리케이션이 실제 연결에 사용하는 SQLAlchemy URL |
| `DB_HOST` | 아니오 | `localhost` | DB 호스트 보조 설정 |
| `DB_PORT` | 아니오 | `3306` | DB 포트 (기존 3307에서 표준 3306으로 표준화) |
| `DB_NAME` | 아니오 | `procurement` | DB 이름 (기존 유지) |
| `DB_USER` | 아니오 | `root` | DB 사용자 보조 설정 |
| `DB_PASSWORD` | 아니오 | `rootpassword` | DB 비밀번호 보조 설정과 운영 보안 검증 입력 |
| `MYSQL_ROOT_PASSWORD` | 아니오 | `rootpassword` | Docker Compose 개발용 MySQL root 비밀번호 (운영에서는 교체 필수) |
| `BACKUP_DB_USER` | 운영 backup 서비스 **예** | (없음, 미설정 시 `DB_USER` 사용) | 백업 덤프 전용 최소 권한 MySQL 사용자 계정 (`docker-compose.prod.yml` backup 서비스 필수) |
| `BACKUP_DB_PASSWORD` | 운영 backup 서비스 **예** | (없음, 미설정 시 `DB_PASSWORD` 사용) | 백업 덤프 전용 최소 권한 MySQL 계정 비밀번호 (`docker-compose.prod.yml` backup 서비스 필수) |
| `BACKUP_SCHEDULE_ENABLED` | 아니오 | `false` | 매일 03:00 정기 통합 백업 스케줄 여부. 운영 compose 의 `backup` 서비스만 `true` 로 고정하고 `worker` 는 `false` 입니다 |
| `BACKUP_RETENTION_COUNT` | 아니오 | `7` | 보존할 최대 스냅샷 개수. 정기 백업이 초과분을 안전 검증 후 자동 삭제합니다 |
| `BACKUP_DISK_MIN_FREE_GB` | 아니오 | `5.0` | 백업 전 최소 디스크 여유 공간 (GB). 미달이면 알림만 발송하고 백업을 막지는 않습니다 |

> 이중화 제거: 기존 `BIDBOX_DB_BACKEND=sqlite` fallback을 폐지하고 모든 환경에서 MySQL 통일.
> 백업 최소권한: `docker-compose.prod.yml`의 `backup` 서비스는 애플리케이션 공용 계정 대신 `BACKUP_DB_USER`와 `BACKUP_DB_PASSWORD`를 필수로 요구합니다. 로컬 CLI 실행 시에는 미설정 시 기존 `DB_USER`·`DB_PASSWORD`로 fallback 됩니다.

현재 애플리케이션 연결의 정본은 `DATABASE_URL`입니다. Docker Compose는
`MYSQL_ROOT_PASSWORD`로 `DATABASE_URL`을 구성하고 같은 값을 `DB_PASSWORD`에도
전달하므로 Compose에서는 `MYSQL_ROOT_PASSWORD`만 실제 운영값으로 교체하면 두
설정이 함께 바뀝니다. Compose 밖에서 직접 배포할 때는 `DATABASE_URL`과
`DB_PASSWORD`를 일치시켜야 하며, 둘 중 하나라도 기본 비밀번호가 남으면
애플리케이션이 시동을 거부합니다.

### 2.3 LLM (로컬 Ollama / Google Gemini / API)

| 변수 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- |
| `LLM_PROVIDER` | 아니오 | `ollama` | 생성 LLM 백엔드. `ollama`, `gemini`, `openai_compatible`, `anthropic` 중 하나입니다 |
| `OLLAMA_BASE_URL` | 아니오 | `http://localhost:11434` | Ollama 서버 주소 |
| `OLLAMA_MODEL` | 아니오 | `gemma4:e2b` | 로컬 생성 모델. 운영 compose 도 `gemma4:e2b` 를 기본값으로 넘깁니다 |
| `OLLAMA_KEEP_ALIVE` | 아니오 | `-1` | 모델을 메모리에 붙잡아 두는 시간. `-1` 무기한, `30m` 30분 |
| `LLM_WARMUP_ON_STARTUP` | 아니오 | `true` | 기동 시 모델을 미리 올립니다 |
| `VECTOR_WARMUP_ON_STARTUP` | 아니오 | `true` | 기동 시 ChromaDB 컬렉션과 임베딩 연결을 미리 예열합니다 |
| `SEARCH_WARMUP_ON_STARTUP` | 아니오 | `true` | 기동 시 Meilisearch 검색을 한 번 미리 실행해 색인 첫 적재 비용을 흡수합니다 |
| `LLM_THINKING` | 아니오 | `false` | 사고(thinking) 단계 사용 여부 |
| `LLM_TIMEOUT_SECONDS` | 아니오 | `120.0` | LLM 요청 타임아웃(초) |
| `LLM_API_BASE_URL` | 아니오 | - | OpenAI 호환·Anthropic API 백엔드의 기본 URL. 회사별 값은 `docs/ops/llm_api_backend.md` 1장 |
| `LLM_API_MODEL` | 아니오 | - | API 백엔드 모델 이름. 회사별 값은 `docs/ops/llm_api_backend.md` 1장 |
| `LLM_API_KEY` | 아니오 | - | API 백엔드 인증 키. 값을 저장소·문서·이미지에 기록하지 않습니다 |
| `LLM_API_TIMEOUT_SECONDS` | 아니오 | `120.0` | API 백엔드 요청 타임아웃(초). 보고서 요약은 이 값과 무관하게 8초를 넘기지 않습니다 |
| `LLM_TEMPERATURE` | 아니오 | `0.2` | 생성 온도 |
| `RAG_EXPOSE_SEGMENT_METRICS` | 아니오 | `false` | RAG 응답 메타데이터에 `sql_ms`·`vector_ms`·`lexical_ms`·`llm_ms` 등 구간 계측값을 노출할지 여부 |
| `NUMERIC_OMISSION_DETECTION` | 아니오 | `false` | RAG 답변의 낙찰금액·낙찰률 누락을 결정론적으로 검출해 로그로 남길지 여부 |
| `READ_PATH_PRELOAD_ANNOUNCEMENTS` | 아니오 | `true` | 낙찰 목록의 공고 정보를 일괄 선채움합니다. 읽기 경로 A/B 측정용 스위치이며 기본값은 운영 동작과 같습니다 |
| `CHATBOT_ENABLE_LLM_PLAN_DRAFT` | 아니오 | `false` | 챗봇 계획 수립에 Gemini 초안 단계를 쓸지 여부. `GEMINI_API_KEY` 가 없으면 초안을 건너뜁니다 |
| `CHATBOT_MAX_CONCURRENT_REQUESTS` | 아니오 | `2` | 챗봇 API(`/chat`, `/chat/stream`)의 프로세스 단위 동시 실행 상한. 넘치면 LLM 호출 없이 503 과 `Retry-After` 로 거절합니다. 사용자당 동시 1요청은 별도 고정이며, `WEB_CONCURRENCY` 가 1 보다 크면 전체 상한은 프로세스 수만큼 배수가 됩니다 |
| `GEMINI_MODEL` | 아니오 | `gemini-3.1-flash-lite-preview` | Gemini 모델명 (`LLM_PROVIDER=gemini`일 때만 사용) |
| `GEMINI_API_KEY` | 아니오 | - | Gemini API 키. `LLM_PROVIDER=gemini` 일 때만 필요 |
| `TYPESAFE_API_KEY` | 아니오 | - | TypeSafe Jev 판정 API 키. 판정 보류 그림자 검토(`scripts/judge_llm_review.py --provider jev`, 자동 실행기 `collect_provider: jev`)과 기준표 시험 모드의 Jev 투표자에서만 필요. compose 는 worker 에만 넘깁니다 |

다음 네 변수(`OLLAMA_KEEP_ALIVE`, `LLM_WARMUP_ON_STARTUP`, `LLM_THINKING`, `LLM_TIMEOUT_SECONDS`)는 **첫 토큰 지연을 직접 좌우합니다.** 2026-08-05 실측입니다.

| 조건 | 첫 토큰 |
| --- | ---: |
| 사고 켜짐 (모델 기본값) | 9.73초 |
| 사고 끔 (`LLM_THINKING=false`) | **0.41초** |
| 모델이 내려가 있을 때 추가 비용 (`OLLAMA_KEEP_ALIVE` 만료 시) | +11.78초 |

`gemma4` 는 사고를 끝낸 뒤에야 답변 본문을 내보내므로, 사고를 켜면 그동안 화면에 아무것도 뜨지 않습니다. 품질이 중요한 용도라면 켜되 첫 토큰이 10초 가까이 걸린다는 점을 감수해야 합니다. 상세는 [`docs/design/sse_first_token_20260805.md`](../design/sse_first_token_20260805.md).

### 2.4 G2B / 공공데이터 API

| 변수 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- |
| `G2B_SERVICE_KEY` | **예** | - | 나라장터 공공데이터 serviceKey. 기존 `serviceKey` 와 `SERVICE_KEY` 도 하위 호환으로 읽습니다 |
| `G2B_USRINFO_SERVICE_KEY` | 아니오 | - | 수요기관 기준정보 수집 전용 키. 일반 `G2B_SERVICE_KEY` 와 별도이며 비면 해당 수집을 건너뜁니다. 부정당제재 조회도 이 키를 재사용합니다 |
| `NTS_BIZ_STATUS_SERVICE_KEY` | 아니오 | - | 국세청 사업자등록 상태조회 API 키. 비면 상태조회 기능이 꺼지고 사업자번호 체크섬 검증만 동작합니다 (결정 D4-2) |
| `BIZNO_ENCRYPTION_KEY` | 운영 **예** | - | 사업자번호 암호화 키(Fernet, urlsafe base64 32바이트). 비면 마이페이지 사업자번호 등록을 끄고 화면에 관리자 설정 안내를 표시합니다 (설계서 8.1, 결정 D4-1). 조회용 해시 비밀은 이 키에서 파생하므로 교체하면 기존 등록을 복호화할 수 없습니다 |
| `G2B_MAX_CONCURRENT` | 아니오 | `16` | G2B OpenAPI 동시 요청 상한. 수집 처리량과 외부 API 차단 위험을 함께 조절합니다 |
| `PREARNG_DAILY_MAX_NOTICES` | 아니오 | `2400` | 용역 예비가격 일일 증분(매일 06:00 KST) 1회 최대 공고 조회 수. 일일 개찰 1,850건과 실패 재시도 500건을 함께 소화하는 상한이며, 작업 시간은 3,000초(50분)에서 먼저 멈추고 남은 건수를 별도 기록합니다. 나라장터 호출 한도가 낮은 계정은 500~1,000으로 낮춰 실행합니다 |

### 2.5 Vector DB / RAG

| 변수 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- |
| `CHROMA_DB_PATH` | 아니오 | `chroma_db` | ChromaDB 저장 경로 |
| `EMBEDDING_PROVIDER` | 아니오 | `ollama` | 임베딩 제공자. `ollama` 기본, `default` 는 ChromaDB 내장 all-MiniLM-L6-v2 |
| `EMBEDDING_MODEL` | 아니오 | `bge-m3` | 임베딩 모델명. `EMBEDDING_PROVIDER=ollama`일 때 사용 |
| `KB_MAX_DOCUMENTS` | 아니오 | `520000` | KB 색인 1회 처리 상한 건수. 비우거나 0 이하이면 코드 기본값 520,000 을 씁니다 |
| `RAG_STATS_QUERY_MAX_EXECUTION_TIME_MS` | 아니오 | `60000` | 챗봇 정형 통계 질의 SELECT 에 거는 MySQL `MAX_EXECUTION_TIME` 상한(밀리초). 상한에 걸리면 남은 집계를 멈추고 사용자에게 조건을 좁혀 달라고 안내합니다. 0 이하면 상한을 걸지 않습니다 |
| `RAG_STATS_WARM_MAX_EXECUTION_TIME_MS` | 아니오 | `300000` | 야간 RAG 통계 예열(`warm_rag_region_stats`)처럼 오래 걸려도 되는 호출에 따로 쓰는 실행 상한(밀리초). 0 이하면 상한을 걸지 않습니다 |

> `default` 제공자(all-MiniLM-L6-v2)는 영어 전용이라 한국어 검색 적중률이 top-5에서 4%에 그칩니다 (2026-08-06 실측, bge-m3는 100%). 임베딩 모델 교체는 보존된 `bidding_kb` 임베딩과의 정합성 때문에 금지됩니다 (G1 데이터 무손실).

### 2.6 Cache / Broker

| 변수 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- |
| `REDIS_URL` | **예** | `redis://localhost:6379/0` | Redis 연결 (캐시 + 브로커) |
| `WORKER_HEARTBEAT_INTERVAL_SECONDS` | 아니오 | `30` | Arq 워커가 `bidbox:worker:heartbeat` 를 갱신하는 주기 (초) |
| `WORKER_HEARTBEAT_MAX_AGE_SECONDS` | 운영 **예** (compose 전달) | `90` (운영 compose) | 운영 healthcheck 가 heartbeat 를 유효하다고 인정하는 최대 경과 시간 (초). heartbeat 주기의 3배 이상을 권장합니다 |

### 2.7 Search / Meilisearch

| 변수 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- |
| `MEILI_ENABLED` | 아니오 | `false` | 공고·낙찰 목록 조회를 Meilisearch 읽기 모델로 전환합니다 |
| `MEILI_URL` | 전환 시 예 | `http://localhost:7700` | Meilisearch API 주소. Compose 내부에서는 `http://meilisearch:7700`입니다 |
| `MEILI_MASTER_KEY` | 전환 시 예 | - | Meilisearch 관리자 키. `.env`와 배포 시크릿에만 저장합니다 |
| `MEILI_TIMEOUT_SECONDS` | 아니오 | `5.0` | Meilisearch 요청 타임아웃(초) |
| `NGRAM_PREFILTER_ENABLED` | 아니오 | `false` | 집계 쿼리에 MySQL ngram FULLTEXT 선행필터를 결합할지 여부. 운영에서는 false 로 고정합니다. 기각된 선행필터의 영구 차단 스위치이며 FULLTEXT 인덱스도 제거되어 있습니다 |

Meilisearch는 원본 MySQL 테이블의 검색 인덱스를 바꾸지 않습니다. 초기 전체 색인은
`uv run python scripts/sync_search_index.py`, 일일 증분 반영은 수집 직후 Arq의
`search` 단계가 수행합니다. 활성화 후에는 빈 검색어 목록도 Meilisearch가 담당하며,
검색 엔진 장애 시 API와 SSR 목록은 빈 결과나 느린 `LIKE` 폴백 대신 HTTP 503을 반환합니다.

### 2.8 MLOps / Automation (Arq)

원본의 Harness 관련 변수(`HARNESS_ACCOUNT_ID`, `HARNESS_API_KEY`, `HARNESS_PIPELINE_ID`)는 실행 백엔드를 Arq 로 교체하면서 사용하지 않습니다.

| 변수 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- |
| `AUTOMATION_WORKER_SHARES_DB` | 아니오 | `true` | 워커가 앱과 같은 DB 를 보는지 여부. 기본 docker-compose 구성은 공유합니다 |
| `AUTOMATION_CALLBACK_BASE_URL` | 아니오 | (없음) | 워커를 별도 배포해 DB 를 공유하지 않을 때 결과를 되돌려 보낼 API 주소 |
| `AUTOMATION_REUSE_RECENT` | 아니오 | `true` | 고비용 작업(`full_validation`)의 최근 72시간 성공 이력 재사용 |
| `AUTOMATION_DATA_REFRESH_SCHEDULE_ENABLED` | 아니오 | `true` | 매일 02:00 KST 개발 DB 수집·최근 24시간 KB 델타 upsert·집계 최신화. 예측 검증·재학습은 제외 |
| `INTRADAY_COLLECT_ENABLED` | 아니오 | `true` | 평일 07~20시 매시 10분, 주말 12:10 에 오늘(KST) 공고 4종과 면허제한·참가가능지역만 수집하는 낮 시간 증분 수집 크론 사용 여부 |
| `INTRADAY_SEARCH_INDEX_SYNC_TIMES` | 아니오 | (빈 값) | 낮 시간 증분 수집 뒤 검색 색인 반영을 묶을 KST 시각 목록(`HH:MM`, 쉼표 구분, 예: `10:10,15:10,20:10`). 비면 매 회차 색인합니다. 평일에는 마지막 성공 색인 뒤 지난 예정 시각이 있을 때만 색인하고, 주말 12:10 회차는 항상 색인합니다. 잘못된 형식·중복 시각은 설정 로드에서 거부합니다 |
| `AUTOMATION_NIGHTLY_SCHEDULE_ENABLED` | 아니오 | `false` | 매일 02:00 야간 번들 크론 사용 여부 (운영 compose 기본 true, 개발 기본 false) |
| `AUTOMATION_SCHEDULE_CATCHUP_ENABLED` | 아니오 | `false` | 워커 기동 시 누락된 일일 정기 수집을 1회 따라잡을지 여부 (운영 compose worker 기본 true) |
| `AUTOMATION_SCHEDULE_CATCHUP_THRESHOLD_HOURS` | 아니오 | `24` | 마지막 수집 이후 이 시간을 넘겼을 때만 따라잡기를 실행합니다 |
| `AUTOMATION_SCHEDULE_CATCHUP_COOLDOWN_HOURS` | 아니오 | `6` | 따라잡기 재실행을 막는 최소 쿨다운 (시간) |
| `AUTOMATION_STALE_CLEANUP_ENABLED` | 아니오 | `false` | 워커 기동 시 강제 종료로 running 에 남은 오래된 자동화 실행을 failed 로 정리할지 여부 |
| `AUTOMATION_STALE_CLEANUP_GRACE_SECONDS` | 아니오 | `1800` | 실행 종류별 최대 실행 시간에 더해 정리 대상으로 볼 여유 시간 (초) |
| `OPENG_RESULT_COLLECTION_ENABLED` | 아니오 | `false` | 정기 수집(collect_bids)에서 개찰결과(유찰 포함)를 `bid_openg_results` 에 적재할지 여부. 코드·compose 기본 false |
| `BAND_REGIME_SCHEDULE_ENABLED` | 아니오 | `false` | 매일 06:10 `2억미만 1억이상` 띠 용역 공고 첨부를 판별해 `bid_announcement_regime` 을 채우는 크론 사용 여부. 최근 14일·외부 호출 60회 상한. 코드·compose 기본 false |
| `ML_DRIFT_MONITOR_ENABLED` | 아니오 | `true` | 매일 04:00 PSI 드리프트 감시 크론 사용 여부 |
| `ML_AUTO_PROMOTION_ENABLED` | 아니오 | `false` | 매일 05:30 자동 승격 워커 작업 사용 여부. 꺼져 있으면 승격·복구 판정과 파일 쓰기를 하지 않습니다. 코드·개발·운영 compose 기본 false |
| `JUDGE_DRIFT_MONITOR_ENABLED` | 아니오 | `true` | 매주 화요일 04:20 판정 엔진 승격 버전의 주간 분포 드리프트 감시 크론 사용 여부. 겹치지 않는 2개 창 연속으로 기준을 넘을 때만 운영 알림을 보냅니다 |
| `JUDGE_DRIFT_STATE_PATH` | 아니오 | `data/judge_drift/windows.json` | 판정 엔진 주간 드리프트 창 이력을 저장하는 런타임 JSON 경로. DB 판정 행은 변경하지 않습니다 |
| `RESULT_COVERAGE_EXCLUDE_LATER_CANCELLED` | 아니오 | `false` | 낙찰결과 매칭률에서 같은 공고번호·분류의 더 큰 차수 취소공고가 있는 비취소 공고 미매칭 건을 분모에서 뺄지 여부 |
| `RESULT_COVERAGE_EXCLUDE_OFFLINE_BIDS` | 아니오 | `false` | 전자입찰이 아닌 직찰·우편 계열 공고를 매칭률 분모와 분자에서 뺄지 여부 |
| `RESULT_COVERAGE_ALERT_SUPPRESS` | 아니오 | (없음) | 매칭률 경고 임시 억제 목록. 쉼표로 구분한 `분류:규모:만료일` (규모는 `large` 만). 만료일 이하는 알림에서 빠집니다 |

`AUTOMATION_CALLBACK_BASE_URL` 은 **워커가 도달할 수 있는 주소**여야 합니다. 컨테이너를 분리했다면 `http://app:8000` 처럼 서비스명을 쓰십시오. `http://localhost:8000` 은 워커 컨테이너 자기 자신을 가리키므로 거부됩니다.

결과 수신 경로는 다음과 같이 결정됩니다.

| `AUTOMATION_CALLBACK_BASE_URL` | `AUTOMATION_WORKER_SHARES_DB` | 모드 | 동작 |
| --- | --- | --- | --- |
| 없음 | `true` | `direct` | 워커가 DB 에 직접 기록 (기본 구성) |
| 없음 | `false` | `polling` | 되돌릴 경로 없음, 화면이 상태를 조회 |
| 정상 주소 | 무관 | `callback` | 워커가 HTTP 로 보고 |
| 루프백/형식 오류 | `true` | `direct` | 안내 문구와 함께 DB 기록으로 강등 |
| 루프백/형식 오류 | `false` | `polling` | 안내 문구와 함께 폴링으로 강등 |

### 2.9 ML / Retraining

| 변수 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- |
| `MODEL_REGISTRY_DIR` | 아니오 | `ml_registry` | 모델 레지스트리 경로 |
| `FEATURE_STORE_DIR` | 아니오 | `data/feature_store` | 피처 스토어 경로 |
| `MODEL_FILES_DIR` | 아니오 | `data/model_files` | 서빙 가중치 위치. 경로 정본이며 `model_registry.py`, `promotion.py`, `verify_migration.py` 가 함께 따릅니다 |
| `MODEL_BACKUPS_DIR` | 아니오 | `data/model_backups` | 승격 시 직전 서빙본 보관 위치. G1 원본 기준선 대조에 쓰이므로 서빙 경로와 함께 옮겨야 합니다 |
| `MODEL_METRICS_DIR` | 아니오 | `data/model_metrics` | 서빙 모델 실측 지표 사이드카. 승격 게이트가 champion 지표를 읽습니다 |
| `MODEL_MANIFEST_SIGNING_KEY` | staging·production은 **예** | (없음) | 서빙 모델 무결성 manifest(`artifact_manifest.json`)의 HMAC-SHA256 서명 키. 비면 서명 없이 기록됩니다 |
| `ML_WEEKLY_RETRAIN_ENABLED` | 아니오 | `true` | 매주 월요일 03:00 재학습 크론 사용 여부 |
| `ML_WEEKLY_RETRAIN_CATEGORIES` | 아니오 | (없음) | 주간 재학습 대상 카테고리 (콤마 구분). 비면 전체 카테고리입니다 |
| `ML_RETRAIN_FRESHNESS_MAX_AGE_DAYS` | 아니오 | `7` | 직전 재학습 이후 새 낙찰 표본이 없거나 최근 개찰일이 이 일수보다 오래되면 재학습을 건너뜁니다. 두 compose 파일의 worker 가 `${ML_RETRAIN_FRESHNESS_MAX_AGE_DAYS:-7}` 로 전달하며, 바꾼 뒤에는 이미지를 다시 만들지 않고 worker 컨테이너만 다시 만듭니다 |
| `ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB` | 아니오 | `5000` | 재학습 시작 전 `/proc/meminfo` `MemAvailable` 이 이 값(MB)보다 적으면 데이터를 읽기 전에 건너뜁니다. `0` 이면 확인하지 않습니다. 두 compose 파일의 worker 가 `${ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB:-5000}` 로 전달하며, 바꾼 뒤에는 이미지를 다시 만들지 않고 worker 컨테이너만 다시 만듭니다. 리눅스 운영 이미지 실측(실데이터 948,725행, 각 1회)에서 DB 적재 단계 최고 3,039MB(464초, 끝난 뒤 1,075MB), 학습 단계 최고 3,664MB(운영 하이퍼파라미터, 5폴드, 200초)였고 두 단계는 따로 잰 값입니다. 학습 최고값에 약 1.3GB 여유를 더해 5000MB 를 기준으로 삼습니다. 실행 도중 다른 작업이 메모리를 쓰면 부족할 수 있고 시작할 때 한 번만 확인합니다. `/proc/meminfo` 를 읽을 수 없는 macOS·Windows 에서는 막지 않고 경고 로그만 남깁니다 |
| `ML_DRIFT_AUTO_RETRAIN_ENABLED` | 아니오 | `false` | 드리프트 감지 시 다음 주를 기다리지 않고 재학습 작업을 큐에 요청할지 여부. 기본 꺼짐 |
| `ML_CORE4_FLOOR_MODEL_ENABLED` | 아니오 | `false` | 4개 업종·하한율 보유 용역 공고의 기본 예측을 `servc_core4_floor_v1`(하한율 초과분 모델)로 보낼지 여부. 꺼져 있으면 모델 목록·예측 응답·질의 횟수가 이전과 같습니다. 개발·운영 compose app·worker 가 기본 false 로 전달하며 `.env.example` 은 주석 처리된 예시만 둡니다 |
| `ML_CORE4_FLOOR_RETRAIN_ENABLED` | 아니오 | `false` | 4개 업종·하한율 모델의 정기 재학습 작업 사용 여부. 꺼져 있으면 `core4_floor_retrain_task` 가 선점 획득·엔진 실행·알림 없이 `disabled` 로 끝나 재학습과 후보 평가가 함께 멈춥니다. 교체 구조가 바뀔 때까지 꺼 둡니다. 두 compose 파일은 이 값을 worker 로 전달하지 않으므로 컨테이너에서는 항상 꺼짐이며, 다시 켜는 작업에서 compose 전달을 추가합니다. `.env.example` 은 주석 처리된 예시만 둡니다 |
| `ML_DRIFT_AUTO_RETRAIN_MIN_INTERVAL_DAYS` | 아니오 | `3` | 드리프트 재학습 요청을 억제하는 최소 재학습 간격(일) |
| `MLOPS_WEBHOOK_URL` | 아니오 | (없음) | 재학습 실패·승격 권고를 보낼 **Slack Incoming Webhook** 주소. 비면 알림을 보내지 않습니다 |
| `LATENCY_SEGMENT_LOGGING` | 아니오 | `false` | 구간별 지연 구조화 로그 활성화. 진단 전용이며 정식 레이턴시 게이트에서는 기본 끔 |
| `PREDICTION_GC_MODE` | 아니오 | (없음) | 예측기의 GC 동작 모드. 정본 측정 설정은 `freeze` 이며 운영 compose 가 기본으로 전달합니다 |
| `SKIP_MODEL_LOAD` | 아니오 | `false` | 기동 시 모델 로드를 건너뜁니다. 시험·진단 전용이며 운영에서 켜면 예측 기능이 비어 있습니다 |
| `JUDGE_KEY_SHADOW_ENABLED` | 아니오 | `true` | 기준표 시험 모드(일일 판정 뒤 rule_key 가 빈 적격심사 공고에 AI 투표로 기준표를 골라 기록만 남김). 개발 compose 기본 `true`, 운영 compose 기본 `false` |
| `JUDGE_KEY_SHADOW_VOTERS` | 아니오 | `jev,ollama` | 투표 AI 목록(콤마 구분). 배정 후보에는 서로 다른 AI 둘 이상의 일치가 필요합니다 |
| `JUDGE_KEY_SHADOW_MAX_NOTICES` | 아니오 | `40` | 한 회차에 새로 묻는 공고 수 상한 |
| `JUDGE_KEY_SHADOW_MIN_CONFIDENCE` | 아니오 | `0.90` | 배정 후보에 필요한 Jev 확신도 하한. 확신도가 없으면 미달입니다 |
| `JUDGE_KEY_SHADOW_TIME_BUDGET_SECONDS` | 아니오 | `600.0` | 회차 시간 예산(초) |
| `JUDGE_KEY_SHADOW_TIMEOUT_SECONDS` | 아니오 | `900.0` | 일일 판정이 시험 단계를 기다리는 상한(초) |
| `JUDGE_KEY_SHADOW_DIR` | 아니오 | `data/judge_key_shadow` | 시험 기록 위치 |

기본 Docker Compose worker는 개발 DB 최신화를 위해
`AUTOMATION_DATA_REFRESH_SCHEDULE_ENABLED=true`로 둡니다. 이 작업은
`collect → rag → inspect`와 순위·기관 집계만 수행합니다. `rag`는 최근 24시간 수집분과
새 낙찰 결과에 연결되는 공고만 upsert하므로 50만 건 KB 전체를 워커 메모리에 올리지
않습니다. 예측 검증이 포함된 운영
야간 번들은 운영 compose 기본 true, 개발 기본 false 로 설정되며, 주간 재학습은 false 로 유지합니다. 두 야간 스케줄을 함께 켜면 개발
최신화 작업이 건너뛰어 중복 수집을 막습니다.

발신 페이로드는 `{"text": ...}` 로 고정돼 있어 **Slack 전용**입니다. Discord 로 바꾸려면 `{"content": ...}` 를 요구하므로 `src/tasks/notifier.py:60` 수정이 함께 필요합니다. 발신 실패는 예외를 삼키고 로그만 남기므로 형식이 틀려도 조용히 실패합니다.

`MLOPS_WEBHOOK_URL` 이 비어 있으면 알림 발신이 통째로 생략됩니다. 개발 장비의 기본 동작이며, `ML_WEEKLY_RETRAIN_ENABLED` 와 같은 규약입니다. 알림 발신 실패는 재학습을 되돌리지 않고 로그만 남깁니다. 무엇을 보내고 무엇을 보내지 않는지는 [`docs/design/mlops_notification_20260805.md`](../design/mlops_notification_20260805.md) 4장을 참조하십시오.

가중치 3종 경로(`MODEL_FILES_DIR`, `MODEL_BACKUPS_DIR`, `MODEL_METRICS_DIR`)는 **함께 움직여야 합니다.** 서빙 경로만 옮기고 백업을 두고 오면, 승격된 모델의 원본 기준선을 대조할 곳이 없어 `verify_migration.py` 가 체크섬 불일치로 실패합니다(G1). 옮길 때는 `scripts/sync_model_files.py` 로 세 경로를 한 번에 내보내고 들여오십시오.

`MODEL_MANIFEST_SIGNING_KEY` 는 서빙 모델 무결성 manifest(`artifact_manifest.json`)에 HMAC-SHA256 서명을 더합니다. 서명 대상은 `signature` 필드를 뺀 `{schema, files}` 의 정규 JSON(키 정렬, 최소 구분자, UTF-8)이며, manifest 를 쓰는 `scripts/write_model_manifests.py` 와 승격·롤백 경로가 키가 있을 때 서명을 함께 기록합니다. `production`·`staging` 은 키가 없거나 manifest 에 서명이 없거나 서명이 틀리면 모델 로드를 거부하고, `development` 는 키나 서명이 없으면 경고 후 기존 해시 검증만 수행합니다. **키를 바꾸면 write_model_manifests.py 로 manifest 를 다시 써야 합니다.** 서명이 옛 키로 남으면 해시가 맞아도 서명 검증에서 거부됩니다. `production` 은 키 없이 기동하면 모델 로드를 전부 거부합니다. 값 생성은 `python -c "import secrets; print(secrets.token_hex(32))"` 이며 `.env` 와 배포 시크릿에만 둡니다.

재학습 시각 자체는 환경 변수가 아니라 `src/tasks/worker.py` 의 `cron_jobs` 에 고정되어 있습니다. 원본 Airflow DAG 의 `schedule_interval='0 3 * * 1'` 을 그대로 옮긴 값이므로, 바꿀 때는 원본과의 차이를 인지하고 변경하십시오.

### 2.10 문서 추출 (Document Extraction)

| 변수 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- |
| `DOCUMENT_EXTRACTION_ENABLED` | 아니오 | `false` | 신용평가등급확인서 PDF 에서 등급·평가일을 추출하는 `POST /api/v1/documents/extract` 활성화 여부. 꺼져 있으면 404 이며 화면의 업로드 블록도 나오지 않습니다 |
| `DOCUMENT_OCR_ENABLED` | 아니오 | `false` | 텍스트 추출로 등급을 찾지 못한 스캔본(이미지) PDF 를 로컬 OCR 로 한 번 더 읽을지 여부 |
| `DOCUMENT_OCR_MODEL_DIR` | 아니오 | `data/ocr_models` | OCR 인식 모델 파일 위치. 상대 경로는 프로젝트 루트 기준으로 해석합니다 |

OCR 은 `rapidocr`(onnxruntime)로 로컬에서만 수행합니다. 인식 모델은 실행 중에 내려받지 않으며, `uv run python scripts/fetch_ocr_models.py` 로 고정 URL 에서 미리 받아 해시를 대조합니다(불일치면 실패). Docker 이미지는 빌드 단계에서 이 스크립트를 실행해 모델을 굽고 `DOCUMENT_OCR_MODEL_DIR=/opt/ocr_models` 로 읽습니다. compose 가 `./data` 를 `/app/data` 로 덮어써서 이미지에 구운 `data/ocr_models` 가 가려지기 때문입니다. 모델 파일이 없거나 해시가 다르면 `DOCUMENT_OCR_ENABLED` 가 켜져 있어도 OCR 을 건너뛰고 경고 로그만 남기며, API 는 그대로 `status=unrecognized` 를 돌려줍니다. OCR 로 얻은 값의 `confidence` 는 `medium` 을 넘지 않고, 앞쪽 최대 3쪽만 읽습니다. 업로드 원본·렌더링 이미지·인식 텍스트는 디스크·Redis·DB·로그 어디에도 남기지 않습니다.

### 2.11 Alertmanager (알람 라우팅)

| 변수 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- |
| `ALERTMANAGER_SLACK_WEBHOOK_URL` | 운영 알람 발송 시 **예** | (없음) | `severity=critical` 알람용 Slack Incoming Webhook URL. `make render-alertmanager-secret` 이 `docker/secrets/alertmanager_slack_url` 로 렌더링합니다 |
| `ALERTMANAGER_SLACK_WARNING_WEBHOOK_URL` | 아니오 | (없음) | `severity=warning` 알람용 Slack Incoming Webhook URL. 비어 있으면 critical 웹훅 값으로 `docker/secrets/alertmanager_slack_warning_url` 을 대신 만들고 경고를 출력합니다 |

두 키는 애플리케이션이 아니라 호스트의 `scripts/render_alertmanager_secret.py` 만 읽는 인프라 전용 값입니다. 파일 경로·권한·마운트 규약은 [`docs/ops/alerting.md`](alerting.md) 3장을 참조하십시오. 실제 값은 `.env` 와 배포 시크릿에만 두고 문서·코드에 기록하지 않습니다.

### 2.12 관측성 (OpenTelemetry)

| 변수 | 필수 | 기본값 | 설명 |
| --- | --- | --- | --- |
| `OTEL_ENABLED` | 아니오 | `false` | 분산 추적·메트릭 계측 활성화 여부. 운영 compose 는 `true` 를 기본으로 전달합니다 |
| `OTEL_SERVICE_NAME` | 아니오 | `refac_bid_box` | 추적 상에 표시될 서비스 이름 |
| `OTEL_EXPORTER_TYPE` | 아니오 | `none` | 내보내기 대상 (`none` / `console` / `otlp`). 운영 compose 는 `otlp` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | 아니오 | (없음) | OTLP HTTP 수집기 엔드포인트. 운영 compose 는 `http://otel-collector:4318/v1/traces` |
| `OTEL_SAMPLING_RATIO` | 아니오 | `1.0` | 트레이스 헤드 샘플링 비율 (0.0 ~ 1.0). 운영 compose 는 `0.1` |
| `OTEL_METRICS_ENABLED` | 아니오 | (없음) | 메트릭 계측만 따로 끌 때 사용합니다. 비면 `OTEL_ENABLED` 를 따릅니다 |
| `OTEL_METRIC_EXPORT_INTERVAL_MILLIS` | 아니오 | `60000` | 메트릭 내보내기 주기 (밀리초) |
| `GF_SECURITY_ADMIN_PASSWORD` | 운영 **예** | (없음) | Grafana 관리자 비밀번호. 운영 compose grafana 서비스가 필수로 요구합니다 |

전체 수집 파이프라인과 개발용 관측성 프로파일은 [`docs/ops/observability.md`](observability.md)를 참조하십시오.

### 2.13 용역 기초금액·예비가격 범위 수집

새 환경변수는 없습니다. 나라장터 인증은 기존 `G2B_SERVICE_KEY`(또는
`src/app/services/api_collector.py` 의 `get_service_key()` 가 읽는 `.env` 값)를
그대로 쓰며, 키 값은 문서·로그·오류 메시지에 남기지 않습니다.

수집 주기와 기간은 환경변수가 아니라 `src/tasks/basis_amount_task.py` 의 상수로
고정되어 있습니다. arq 크론은 컨테이너 `TZ=Asia/Seoul` 을 따르는 KST 기준이며 평일·주말 모두 매시 `23`분에 최근 2일,
매일 `00:27` KST 에 최근 7일을 조회합니다(매시 10분 증분 수집·5분 배수 예열·
판정·야간 수집과 겹치지 않는 시각). 두 실행은 같은 Redis claim 키로 중복 실행을
막고, 실패 결과는 `status=failed` 로 남깁니다.

과거 구간 소급 수집은 `scripts/backfill_basis_amounts.py` 에
`--from YYYY-MM-DD --to YYYY-MM-DD` 를 넘겨 실행하며 기본은 예행입니다.
실제 저장은 `--apply` 를 붙입니다.

---

## 3. 기본값 차이 각주

> **중요**: 아래 변수는 코드(`src/app/core/config.py`)의 기본값과 `.env.example`의 값이 다릅니다. 이는 의도된 배포 예시 차이이며, 어느 한쪽을 임의로 고쳐 맞추지 않습니다.

| 변수 | 코드 기본값 | `.env.example` 값 | 사유 |
| --- | --- | --- | --- |
| `AUTOMATION_DATA_REFRESH_SCHEDULE_ENABLED` | `true` | `true` | 동일 (명시적 표기). 두 야간 스케줄이 함께 켜지면 개발 최신화가 건너뛰어 중복 수집을 막습니다 |
| `AUTOMATION_NIGHTLY_SCHEDULE_ENABLED` | `false` | `false` | 동일. 코드·개발 예시는 false, 운영 compose 기본 true |
| `OPENG_RESULT_COLLECTION_ENABLED` | `false` | `false` | 동일. 운영자가 `.env` 로 켜면 두 compose worker 가 전달 |
| `ML_WEEKLY_RETRAIN_ENABLED` | `true` | `false` | 코드 기본값은 주간 재학습 활성, 개발 예시는 끔 |
| `ML_AUTO_PROMOTION_ENABLED` | `false` | `false` | 동일. 코드·개발·운영 compose 모두 기본 비활성 |
| `ML_CORE4_FLOOR_MODEL_ENABLED` | `false` | `# ML_CORE4_FLOOR_MODEL_ENABLED=false`(주석 예시) | 코드·개발·운영 compose 모두 기본 비활성. `.env.example` 은 주석 처리된 예시만 둡니다. 감사 근거는 [코어4 하한율 모델 활성화 감사](core4_floor_activation_audit_20261223.md) |
| `ML_CORE4_FLOOR_RETRAIN_ENABLED` | `false` | `# ML_CORE4_FLOOR_RETRAIN_ENABLED=false`(주석 예시) | 코드 기본 비활성. compose 가 값을 전달하지 않으므로 컨테이너에서는 항상 꺼짐이며, 다시 켜는 작업에서 compose 전달을 추가합니다. `.env.example` 은 주석 처리된 예시만 둡니다 |
| `MEILI_ENABLED` | `false` | `false` | 동일 (명시적 표기) |
| `CORS_DEV_ALLOW_ALL` | `false` | `false` | 동일. `development` 에서만 효력이 있으며 `staging`·`production` 은 `CORS_ALLOWED_ORIGINS` 명시 필수 |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `""` | `http://localhost:4318/v1/traces` | 코드는 비어 있고 예시는 로컬 수집기를 가리킵니다. 컨테이너에서는 서비스명 `otel-collector` 를 써야 합니다 |
| `WEB_CONCURRENCY` | (설정 모델에 없음) | `1` | Compose 전용 변수. 코드는 읽지 않음 |
| `MYSQL_ROOT_PASSWORD` | (설정 모델에 없음) | `rootpassword` | Compose 전용 변수. 코드는 `DB_PASSWORD` 사용 |

---

## 4. 로드 패턴

- `.env` 파일은 `.gitignore`로 제외됩니다.
- 개발 환경: Pydantic Settings가 `.env` 파일을 UTF-8로 로드합니다.
- 운영 환경: 환경변수 주입 (Docker Compose `environment` 또는 오케스트레이터 시크릿).
- 누락된 필수 변수는 애플리케이션 시작 시 검증하고 명확한 에러를 발생시킵니다.

개발용 `docker-compose.yml`은 외부 노출 보안 감사를 준수하기 위해 모든 서비스 포트(DB, Redis, Meilisearch, 앱, 관측 스택 등)를 로컬 루프백(`127.0.0.1`)으로 한정하여 바인딩합니다. 동일 머신의 다른 가상머신/디바이스 또는 사내 LAN 환경에서 개발 서버에 접속해야 할 경우, 원본 `docker-compose.yml`을 직접 수정하지 말고 `docker-compose.override.yml` 파일을 생성하여 필요한 서비스의 포트를 `0.0.0.0` 등으로 오버라이드하여 사용하십시오.

---

## 5. 보안 주의사항

- 어떤 환경변수의 **실제 값도 문서에 기록하지 않습니다.**
- 시크릿 순환 정책을 운영 환경에 적용합니다.
- 상세는 [`src/app/core/security.py`](../../src/app/core/security.py) 참조.

---

## 6. 로컬 검증용 Makefile 변수

애플리케이션 런타임이 아니라 루트 `Makefile` 의 대상을 실행할 때만 쓰는 값입니다. `.env` 에 넣지 않으며, 필요하면 명령행에서 덮어씁니다.

| 변수 | 기본값 | 설명 |
| --- | --- | --- |
| `PYTHON` | `.venv` 인터프리터, 없으면 `python3` | Makefile 이 pytest·스크립트를 실행할 때 쓰는 인터프리터 |
| `UV` | `uv` | 의존성 동기화와 `actionlint` 실행에 쓰는 uv 실행 파일 |
| `GITLEAKS` | `gitleaks` | `make secret-scan` 이 실행할 gitleaks 실행 파일. CI 는 8.30.1 고정본의 체크섬을 검증한 뒤 사용합니다 |

`make check-all` 의 전체 구성과 CI 대응 관계는 [`docs/ops/cross_platform_guide.md`](cross_platform_guide.md) 4.1 절을 참조하십시오.
