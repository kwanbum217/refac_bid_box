import logging
import os
import re
import tomllib
from datetime import time
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Any, Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_VERSION_FALLBACK = "0.0.0+unknown"


def get_app_version() -> str:
    """패키지 메타데이터에서 버전을 읽습니다.

    정본은 pyproject.toml 의 version 하나입니다. 패키지가 설치되지 않은
    환경에서는 메타데이터가 없으므로 pyproject.toml 을 직접 읽어 같은 값을
    씁니다. 여기에 값을 하드코딩하면 정본이 둘로 갈립니다.

    두 경로가 모두 실패해도 기동을 막지 않고 표지가 분명한 값으로 떨어지되,
    그 사실을 경고 로그로 남깁니다.
    """
    try:
        return pkg_version("refac_bid_box")
    except PackageNotFoundError:
        pass

    pyproject = Path(__file__).resolve().parents[3] / "pyproject.toml"
    try:
        with pyproject.open("rb") as fh:
            return str(tomllib.load(fh)["project"]["version"])
    except (OSError, KeyError, tomllib.TOMLDecodeError) as exc:
        logging.getLogger(__name__).warning(
            "앱 버전을 확인하지 못해 %s 로 대체합니다: %s", _VERSION_FALLBACK, exc
        )
        return _VERSION_FALLBACK


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent

# 낙찰결과 적재 정체 판정 기준일(일 단위)입니다. bid_results 의 최신 collected_at 이
# 이 일수를 넘겨 뒤처지면 매칭률 감시가 "낙찰결과 적재 정체" 경고를 보내고 실행 이력을
# 실패로 남깁니다. 2026-11-18 이후 나라장터 조회 구간 상한이 7일로 줄어 낙찰 수집이
# 매일 조용히 실패했는데 감시가 매칭률만 보느라 알아채지 못한 일이 있어 두었습니다.
#
# api_collector 의 G2B_MAX_CONCURRENT 처럼 운영 환경변수로 조정하는 값이라 Settings
# 필드로 두지 않습니다(Settings 필드는 .env.example·환경변수 문서와의 정합 계약이 있어
# 운영 조정값과는 관리 주기가 다릅니다).
RESULT_COLLECTION_STALE_DAYS = int(os.getenv("RESULT_COLLECTION_STALE_DAYS", "3"))
# 용역 예비가격 일일 증분 수집(매일 06:00) 1회 최대 공고 조회 수입니다. 일일
# 개찰 최대 1,850건과 실패 재시도 500건을 함께 소화하도록 2,400건을 기본값으로
# 두고, 나라장터 호출 한도가 낮은 계정에서는 환경변수로 낮춰 실행합니다.
PREARNG_DAILY_MAX_NOTICES = int(os.getenv("PREARNG_DAILY_MAX_NOTICES", "2400"))
# 나라장터 예비가격 상세 호출 사이 최소 간격(초)입니다. 0.15초면 2,400건을
# 부를 때 약 360초가 걸려 순간 호출 제한(HTTP 429)을 피할 수 있습니다.
PREARNG_REQUEST_INTERVAL_SECONDS = max(
    0.0, float(os.getenv("PREARNG_REQUEST_INTERVAL_SECONDS", "0.15"))
)

# 챗봇 정형 통계 질의에 거는 MySQL 서버 실행 상한(밀리초)입니다. 한 질의가 DB 를
# 오래 붙잡지 않도록 SELECT 에 MAX_EXECUTION_TIME 힌트로 전달합니다. 0 이하면
# 상한을 걸지 않습니다. 야간 예열은 한 번에 넓은 구간을 집계하므로 별도 상한을
# 씁니다. 두 값 모두 운영 환경변수로 조정하는 값이라 Settings 필드로 두지 않습니다.
RAG_STATS_QUERY_MAX_EXECUTION_TIME_MS = int(
    os.getenv("RAG_STATS_QUERY_MAX_EXECUTION_TIME_MS", "60000")
)
RAG_STATS_WARM_MAX_EXECUTION_TIME_MS = int(
    os.getenv("RAG_STATS_WARM_MAX_EXECUTION_TIME_MS", "300000")
)

# 프로젝트 루트 기준으로 해석해야 하는 경로 설정 필드입니다.
_PROJECT_PATH_FIELDS = (
    "CHROMA_DB_PATH",
    "MODEL_FILES_DIR",
    "MODEL_BACKUPS_DIR",
    "MODEL_METRICS_DIR",
    "MODEL_REGISTRY_DIR",
    "JUDGE_DRIFT_STATE_PATH",
    "FEATURE_STORE_DIR",
    "DOCUMENT_OCR_MODEL_DIR",
)


class Settings(BaseSettings):
    ENVIRONMENT: Literal["development", "staging", "production"] = "development"
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    CSRF_PROTECTION_ENABLED: bool = True
    SECRET_KEY: str
    # 고비용 자동화는 최근 성공 이력이 있으면 재실행하지 않습니다 (원본 동일 기본값 on).
    AUTOMATION_REUSE_RECENT: bool = True
    # 워커가 앱과 같은 DB 를 보는지 여부. 기본 docker-compose 구성은 공유합니다.
    AUTOMATION_WORKER_SHARES_DB: bool = True
    # 워커를 별도 배포해 DB 를 공유하지 않을 때 결과를 되돌려 보낼 API 주소입니다.
    # 워커가 도달할 수 있는 주소여야 하며, 컨테이너 분리 시 서비스명(http://app:8000)을 씁니다.
    AUTOMATION_CALLBACK_BASE_URL: str = ""
    # 개발 DB 최신화 전용 크론(매일 02:00). 수집·KB·집계를 수행하며 기본값은 활성(True)입니다.
    AUTOMATION_DATA_REFRESH_SCHEDULE_ENABLED: bool = True
    # 낮 시간 증분 수집 크론. 평일 07~20시 매시 10분, 주말 12시 10분에 오늘(KST)
    # 공고만 수집하고 이번 회차 적재분만 검색 색인에 반영합니다. 기본값은 활성(True)입니다.
    INTRADAY_COLLECT_ENABLED: bool = True
    # 검색 색인 반영을 묶을 KST 시각 목록(쉼표 구분 HH:MM). 비면 매 회차 색인합니다.
    INTRADAY_SEARCH_INDEX_SYNC_TIMES: str = ""
    # 입찰 중인 대상 업종 공고의 독소조항 사전 분석 크론(매일 08:40, 13:40).
    COPILOT_RISK_PREANALYZE_ENABLED: bool = True
    COPILOT_RISK_PREANALYZE_LIMIT: int = 60
    COPILOT_RISK_PREANALYZE_INTERVAL_SECONDS: float = 5.0
    # 원본 Harness 야간 트리거(매일 02:00) 대체. 전체 예측 검증·재학습을 포함하며 기본값은 비활성(False)입니다.
    AUTOMATION_NIGHTLY_SCHEDULE_ENABLED: bool = False
    # 기동 시 스케줄 따라잡기(catch-up) 활성화 여부.
    # 워커 오프라인 중 누락된 일일 정기 수집을 프로세스 기동 시점에 1회 따라잡습니다.
    # 기동 시 무거운 작업이 자동으로 도는 것을 방지하기 위해 기본값은 비활성(False)입니다.
    AUTOMATION_SCHEDULE_CATCHUP_ENABLED: bool = False
    # 스케줄 따라잡기 판정 임계 시간(시간 단위).
    # 최신 공고 수집 시각(collected_at)으로부터 경과한 시간이 이 임계를 초과하면 따라잡기를 실행합니다.
    # 일일 스케줄 주기(24시간)에 맞추어 기본값은 24시간입니다.
    AUTOMATION_SCHEDULE_CATCHUP_THRESHOLD_HOURS: int = 24
    # 스케줄 따라잡기 재시도 방지 쿨다운 시간(시간 단위).
    # 워커 재시작 루프나 수집 실패 시 반복 실행을 방지하기 위한 최소 재시도 간격입니다.
    AUTOMATION_SCHEDULE_CATCHUP_COOLDOWN_HOURS: int = 6
    # 워커 강제 종료 뒤 running 으로 남은 자동화 실행 정리 여부.
    # 꺼져 있으면 미리보기 대상 건수만 로그에 남기고 어떤 행도 바꾸지 않습니다.
    AUTOMATION_STALE_CLEANUP_ENABLED: bool = False
    # 정리 대상 판정에 더하는 여유 시간(초). 실행 종류별 최대 실행 시간에 더합니다.
    AUTOMATION_STALE_CLEANUP_GRACE_SECONDS: int = 1800
    # 원본 Airflow narabid_weekly_retrain(매주 월요일 03:00) 대체.
    ML_WEEKLY_RETRAIN_ENABLED: bool = True
    # 주간 재학습 대상 카테고리. 콤마로 구분하며 비우면 CATEGORY_MODEL_NAMES 전체입니다.
    # 모델 고도화가 용역 우선이라 개발 Compose 는 Servc 만 돌립니다.
    ML_WEEKLY_RETRAIN_CATEGORIES: str = ""
    # 직전 재학습 이후 새 낙찰 표본이 없거나 최근 개찰일이 이 일수보다 오래되면
    # 주간·수동 재학습을 건너뜁니다.
    ML_RETRAIN_FRESHNESS_MAX_AGE_DAYS: int = 7
    # 재학습 시작 전에 확인하는 최소 가용 메모리(MB). 0 이면 확인하지 않습니다.
    # 리눅스 운영 이미지 실측(실데이터 948,725행, 각 1회)에서 DB 적재 단계 최고
    # 3,039MB(끝난 뒤 1,075MB), 학습 단계 최고 3,664MB 였습니다. 두 단계는 따로 잰
    # 값이며 한 프로세스로 이어서 잰 값이 아닙니다. 학습 최고값에 약 1.3GB 여유를
    # 더한 5000MB 를 기준으로 삼습니다. 시작할 때 한 번만 확인하므로 실행 도중 다른
    # 작업이 메모리를 쓰면 부족할 수 있습니다.
    # 리눅스 /proc/meminfo MemAvailable 을 읽으며, 읽을 수 없는 환경은 막지 않습니다.
    ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB: int = 5000
    # 드리프트 감지 시 다음 주를 기다리지 않고 재학습 작업을 큐에 요청할지 여부입니다.
    # 기본값은 꺼짐이며, 켜더라도 대상 카테고리의 최근 재학습 간격을 지킵니다.
    ML_DRIFT_AUTO_RETRAIN_ENABLED: bool = False
    # 드리프트 재학습 요청을 억제하는 최소 재학습 간격(일)입니다.
    # 주간 재학습 주기(7일)보다 짧아야 다음 주 슬롯을 기다리지 않고 요청할 수 있습니다.
    ML_DRIFT_AUTO_RETRAIN_MIN_INTERVAL_DAYS: int = 3
    # 자동 승격 엔진을 매일 도는 워커 작업(05:30)으로 실행할지 여부입니다.
    # 기본값은 꺼짐이며, 꺼져 있으면 승격·복구 판단과 파일 쓰기를 하지 않습니다.
    ML_AUTO_PROMOTION_ENABLED: bool = False
    # PSI 드리프트 모니터링 정기 검사(매일 04:00) 활성화 여부.
    # Servc baseline(b_20260906_servc_post_regime)이 있어 기본값은 활성(True)입니다.
    # baseline이 없는 모델(예: Thng quantum_leap_v25_pro)은 drift_monitor_task에서
    # 예외 없이 건너뛰고 INSUFFICIENT_DATA로 기록하므로 오경보가 나지 않습니다.
    ML_DRIFT_MONITOR_ENABLED: bool = True
    # 판정 엔진 주간 드리프트 감시 활성화 여부.
    JUDGE_DRIFT_MONITOR_ENABLED: bool = True
    # 판정 드리프트 창 이력을 저장하는 런타임 JSON 파일입니다.
    JUDGE_DRIFT_STATE_PATH: str = "data/judge_drift/windows.json"
    # 낙찰결과 매칭률 경고 임시 억제 목록입니다. 쉼표로 구분한 '분류:규모:만료일' 항목이며
    # 규모는 large 만 허용합니다(예: 'Servc:large:2026-11-30'). 만료일 이하는 알림에서 빠지고
    # 다음 날부터 다시 알립니다. 판정 결과에는 억제 사실이 suppressed 로 남습니다.
    # 형식 오류 항목은 경고 로그를 남기고 무시합니다. 비어 있으면 억제하지 않습니다.
    RESULT_COVERAGE_ALERT_SUPPRESS: str = ""
    # 낙찰결과 매칭률에서 같은 공고번호·분류의 더 큰 정규화 차수에 취소공고 행이 있는
    # 비취소 공고 행의 미매칭 건을 분모에서 뺄지 여부입니다. 현재 주와 전년 기저에
    # 대칭 적용합니다. 기본값은 꺼짐이며, 플래그와 무관하게 비교 필드
    # (later_cancelled_excluded, cancel_adjusted_*)는 결과 행에 남습니다.
    RESULT_COVERAGE_EXCLUDE_LATER_CANCELLED: bool = False
    # 낙찰결과 매칭률에서 나라장터 전자입찰이 아닌 공고(입찰방식이 '전자' 로 시작하지
    # 않는 직찰·우편 계열)를 매칭 여부와 무관하게 분모와 분자에서 뺄지 여부입니다.
    # 현재 주와 전년 기저에 대칭 적용합니다. 기본값은 꺼짐이며, 플래그와 무관하게 비교
    # 필드(offline_excluded, offline_adjusted_*)는 결과 행에 남습니다.
    RESULT_COVERAGE_EXCLUDE_OFFLINE_BIDS: bool = False
    # '2억미만 1억이상' 띠 용역 공고 첨부 판별 크론(매일 06:10) 사용 여부입니다.
    # 첨부 원문을 외부에서 내려받는 작업이라 기본값은 비활성(False)입니다.
    BAND_REGIME_SCHEDULE_ENABLED: bool = False
    # 통합 백업 크론(매일 03:00). 디스크·DB 부하가 있으므로 기본값은 비활성입니다.
    BACKUP_SCHEDULE_ENABLED: bool = False
    # 유지할 스냅샷 개수. 정기 백업 시 이 개수를 초과하는 오래된 스냅샷은 안전 검증 후 자동 정리됩니다.
    BACKUP_RETENTION_COUNT: int = 7
    # 백업 스토리지 최소 디스크 여유 공간 (GB 단위).
    # 단일 통합 백업(DB 덤프, ChromaDB, ML 아카이브) 1회 생성 시 소요되는 용량(약 1GB)과
    # 임시 압축 생성 공간 및 OS 기본 안전 마진을 감안하여 기본 5.0GB로 설정합니다.
    # 여유 공간이 이 임계값 미만으로 떨어지면 기존 notifier 경로로 경보를 발송합니다.
    BACKUP_DISK_MIN_FREE_GB: float = 5.0
    # 구간별 지연 구조화 로그는 진단 전용입니다. 정식 레이턴시 게이트에서는
    # 로그 포매팅·출력 오버헤드를 배제하기 위해 기본적으로 끕니다.
    LATENCY_SEGMENT_LOGGING: bool = False
    # RAG 질의 처리 구간별 계측 지표(sql_ms, vector_ms, lexical_ms, llm_ms, total_ms 등)를
    # 응답 메타데이터에 노출할지 여부입니다. 기본값은 False (비노출)입니다.
    RAG_EXPOSE_SEGMENT_METRICS: bool = False
    # RAG 답변에서 검색 컨텍스트의 낙찰금액·낙찰률 누락 여부를 결정론적으로 검출해 로깅합니다.
    NUMERIC_OMISSION_DETECTION: bool = False
    # 읽기 경로 동시성 측정 및 A/B 실험을 위한 낙찰 목록 공고 일괄 선채움 스위치입니다.
    # 진단·측정 전용 플래그이며 기본값은 활성(True)이라 운영 동작은 변경되지 않습니다.
    READ_PATH_PRELOAD_ANNOUNCEMENTS: bool = True
    # MLOps 알림 웹훅(Slack/Discord). 비면 알림을 보내지 않습니다.
    # 실제 URL 은 .env 에만 둡니다.
    MLOPS_WEBHOOK_URL: str = ""

    # CORS 허용 오리진. 콤마로 구분한 문자열입니다.
    # list[str] 필드로 두면 pydantic-settings 가 환경변수를 JSON 으로만 해석해
    # .env 에 ["https://a","https://b"] 를 요구합니다. 운영자가 손으로 쓰는 값이라
    # 콤마 구분을 받고 cors_allowed_origins 프로퍼티에서 나눕니다.
    # development 에서만 비어 있어도 되며, 그 경우 아래 CORS_DEV_ALLOW_ALL
    # 정책이 적용됩니다. staging 과 production 에서 비면 validator 가 기동을 거부합니다.
    CORS_ALLOWED_ORIGINS: str = ""
    # development 에서만 임의 오리진(*) 을 허용할지 여부입니다. 기본값은 False 이며,
    # True 로 켜면 쿠키가 실린 교차 출처 요청에 임의 Origin 을 반사하므로
    # (allow_origins=["*"] + allow_credentials=True) 보안 위험이 있습니다.
    # 로컬 개발 편의가 필요한 경우에만 명시적으로 켜십시오.
    # staging 과 production 에서는 이 값과 무관하게 항상 목록만 허용합니다.
    CORS_DEV_ALLOW_ALL: bool = False

    # 인증 보안 및 DoS 방어 설정
    # 로그인 시도 제한: IP 축 최대 허용 횟수 (기본 10회)
    # 신뢰 프록시 목록 (쉼표 구분 IP 또는 CIDR). 비어 있으면 X-Forwarded-For 를
    # 일절 신뢰하지 않고 TCP 피어 주소를 그대로 씁니다.
    #
    # 이 값을 비운 채 리버스 프록시 뒤에 두면 모든 요청이 프록시 IP 하나로 보여
    # IP 축 시도 제한이 전체 사용자 잠금으로 바뀝니다. 반대로 검증 없이 헤더를
    # 믿으면 공격자가 헤더를 위조해 제한을 우회하거나 타인을 잠글 수 있습니다.
    # 그래서 직접 연결한 피어가 이 목록에 있을 때만 헤더를 해석합니다.
    TRUSTED_PROXY_IPS: str = ""
    AUTH_RATE_LIMIT_IP_MAX_ATTEMPTS: int = 10
    # 로그인 시도 제한: 계정 축 최대 허용 횟수 (기본 5회)
    AUTH_RATE_LIMIT_ACCOUNT_MAX_ATTEMPTS: int = 5
    # 로그인 시도 제한: 초과 시 잠금 유지 시간 (초, 기본 300초 = 5분)
    AUTH_RATE_LIMIT_LOCKOUT_SECONDS: int = 300
    # 요청 본문 크기 상한 (바이트, 기본 10MB = 10,485,760 bytes)
    MAX_REQUEST_BODY_SIZE: int = 10 * 1024 * 1024
    # 익명 챗봇 API 요청 쿼터(기본 IP별 60초당 30회)
    ANONYMOUS_API_RATE_LIMIT_MAX_REQUESTS: int = 30
    ANONYMOUS_API_RATE_LIMIT_WINDOW_SECONDS: int = 60
    # 로그인 사용자 API 한도 면제 목록 (쉼표 구분). 측정 전용 계정만 넣습니다.
    # 기본값은 빈 문자열이며, ENVIRONMENT=production 이면 값이 있어도 무시합니다.
    RATE_LIMIT_EXEMPT_USERNAMES: str = ""
    # 회원가입 시도 제한: IP 축 고정 윈도우 (기본 3600초당 10회)
    SIGNUP_RATE_LIMIT_MAX: int = 10
    SIGNUP_RATE_LIMIT_WINDOW_SECONDS: int = 3600

    # DB 설정
    DATABASE_URL: str = "mysql+pymysql://root:rootpassword@localhost:3306/procurement"
    # 수요기관 기준정보 수집 API 전용 키입니다. 일반 G2B_SERVICE_KEY 와 별도입니다.
    G2B_USRINFO_SERVICE_KEY: str = ""
    # 국세청 사업자등록 상태조회 API 키입니다. 비면 상태조회 기능이 꺼지고
    # 체크섬 검증만 동작합니다(결정 D4-2).
    NTS_BIZ_STATUS_SERVICE_KEY: str = ""
    # 사업자번호 암호화 키입니다. Fernet 키(urlsafe base64 32바이트)이며 비면
    # 마이페이지 등록 기능을 끕니다(설계서 8.1, 결정 D4-1).
    BIZNO_ENCRYPTION_KEY: str = ""
    DB_HOST: str = "localhost"
    DB_PORT: int = 3306
    DB_USER: str = "root"
    DB_PASSWORD: str = "rootpassword"
    DB_NAME: str = "procurement"

    # Redis 설정
    REDIS_URL: str = "redis://localhost:6379/0"
    # Arq 워커 생존 기록 주기입니다. 관측 실패가 워커 실행에 영향을 주지 않습니다.
    WORKER_HEARTBEAT_INTERVAL_SECONDS: int = 30

    # MySQL ngram FULLTEXT 선행필터 활성화 여부입니다.
    # dminstt_nm, bidwinnr_nm 집계 쿼리에 MATCH AGAINST 선행필터를 AND 로 결합합니다.
    # 기본값은 False 이며, 운영 DB 에 FULLTEXT 인덱스가 없거나 비활성화 시 기존 LIKE 로 동작합니다.
    NGRAM_PREFILTER_ENABLED: bool = False

    # 검색 전용 Meilisearch 인덱스입니다. 원본 MySQL 테이블에는 검색용 DDL을 추가하지
    # 않고 별도 읽기 모델로 복제합니다. 기본값은 기존 개발 환경 호환을 위해 비활성입니다.
    MEILI_ENABLED: bool = False
    MEILI_URL: str = "http://localhost:7700"
    MEILI_MASTER_KEY: str = ""
    MEILI_TIMEOUT_SECONDS: float = 5.0

    # 낙찰방법명이 '적격심사제-관리규정외 수기심사'(낙030001)인 용역 공고의 재분류 고정
    # 여부입니다. 첨부 판정 엔진이 qualification 과 등록된 규칙 키를 함께 찾은 공고만
    # 무조건 수기심사 차단 대신 그 규칙으로 점수를 계산합니다. 기본값은 비활성(False)이며,
    # 키가 없거나 해석 실패·추정가격 띠 충돌이면 기존 MANUAL_EVALUATION 차단을 유지합니다.
    MANUAL_EVAL_RECLASS_PIN_ENABLED: bool = False

    # 적격심사로 판정됐지만 기준표(rule_key)가 비어 계산할 수 없는 4개 업종 공고를
    # 일일 판정 뒤에 훑어 기준표 배정 후보를 고르는 시험 모드입니다. 화면·예측·운영
    # DB 에 쓰지 않고 `data/judge_key_shadow/` 아래 기록과 알림만 남깁니다. 사용자 결정
    # (2026-12-24)에 따라 코드 기본값은 활성이고, 운영 compose 기본값은 false 입니다.
    JUDGE_KEY_SHADOW_ENABLED: bool = True
    # 투표에 쓸 AI 목록입니다. `jev` 는 TypeSafe Jev(TYPESAFE_API_KEY 필요), 그 밖의
    # 이름은 `src/rag/llm.py` 의 build_backend 가 아는 공급자 이름(ollama, gemini 등)입니다.
    JUDGE_KEY_SHADOW_VOTERS: str = "jev,ollama"
    # 한 회차에 새로 물을 공고 수와 시간 예산입니다. 넘으면 다음 회차로 넘깁니다.
    JUDGE_KEY_SHADOW_MAX_NOTICES: int = 40
    # 배정 후보에 필요한 Jev 확신도 하한.
    JUDGE_KEY_SHADOW_MIN_CONFIDENCE: float = 0.90
    JUDGE_KEY_SHADOW_TIME_BUDGET_SECONDS: float = 600.0
    # 일일 판정이 시험 단계를 기다리는 최대 시간입니다.
    JUDGE_KEY_SHADOW_TIMEOUT_SECONDS: float = 900.0
    # 결과 기록 위치입니다. 커밋 대상이 아니며 .gitignore 가 디렉터리를 뺍니다.
    JUDGE_KEY_SHADOW_DIR: str = "data/judge_key_shadow"

    # 신용평가등급확인서 텍스트 PDF 에서 등급·평가일을 추출하는 API 활성화 여부입니다.
    # 기본값은 비활성(False)이며, 켜야 POST /api/v1/documents/extract 가 열립니다.
    DOCUMENT_EXTRACTION_ENABLED: bool = False
    # 텍스트 추출로 등급을 찾지 못한 스캔본(이미지) PDF 를 로컬 OCR 로 읽을지 여부입니다.
    # OCR 인식 모델이 DOCUMENT_OCR_MODEL_DIR 에 없거나 해시가 다르면 켜져 있어도 건너뜁니다.
    DOCUMENT_OCR_ENABLED: bool = False
    # OCR 인식 모델 파일 위치입니다. scripts/fetch_ocr_models.py 로 미리 받아 두며,
    # 실행 중에는 이 디렉터리만 읽고 인터넷에서 내려받지 않습니다.
    DOCUMENT_OCR_MODEL_DIR: str = str(PROJECT_ROOT / "data" / "ocr_models")

    # 챗봇 화면 노출 여부입니다. False 이면 메뉴·바로가기를 숨기고
    # /chatbot/·/chat/ 페이지와 /api/v1/chatbot 하위 API 를 404 로 막습니다.
    # 관리자(is_staff)는 재개 전 검증을 위해 False 에서도 접근할 수 있습니다.
    CHATBOT_UI_ENABLED: bool = True
    # 챗봇 전용 배경 작업(벡터 예열, RAG 통계 예열, 야간 RAG 색인) 스위치입니다.
    # 개발 기본값은 True 로 기존 동작을 유지하고, 운영 compose 에서 false 로 끕니다.
    CHATBOT_BACKGROUND_ENABLED: bool = True

    # AI 입찰 코파일럿 PDF 리포트(설계서 8.6)에 임베딩할 한글 글꼴 파일 경로입니다.
    # TTF/OTF 절대 경로 또는 프로젝트 루트 기준 상대 경로이며 저장소에는 글꼴을
    # 넣지 않습니다. 비어 있거나 파일이 없으면 PDF 내려받기를 끄고 404 를 돌려줍니다.
    COPILOT_PDF_FONT_PATH: str = ""

    # 코파일럿 크레딧 차감 활성화 여부입니다. 기본값은 꺼짐이며, 원장 배포 뒤
    # 스모크 시험을 거쳐 켭니다. 꺼져 있으면 차감 연결(C2)은 크레딧을 쓰지 않습니다.
    COPILOT_CREDITS_ENABLED: bool = False
    # 관리자 1회 지급 상한입니다(C-7). 1회 1~이 값이며 사유가 필수입니다.
    COPILOT_CREDIT_GRANT_MAX: int = 1000
    # 기능별 크레딧 차감 단가입니다(C-3). deep_report 만 1이고 나머지는 0 입니다.
    COPILOT_CREDIT_DEEP_REPORT_UNITS: int = 1
    # 서비스 4개 업종(근로자파견·경비·건물위생관리·직업소개) 과업지시서의 불리한 조항
    # 5개를 독소조항 스캐너 결과와 02 카드에 노출할지 여부입니다. 정답 세트 채점
    # 전까지 기본값은 비활성(False)이며, 꺼져 있으면 기존 5개 조항 결과가 그대로
    # 유지되고 켜야 새 조항이 결과·카드에 나타납니다.
    COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED: bool = False
    # 업종 조항 중 화면(02 카드)에 노출할 조항입니다. 쉼표로 구분합니다. 4개 업종
    # 정답 세트(2026-12-04 사용자 검수) 채점에서 정밀도 0.95·재현율 0.85 를 넘은
    # 조항만 기본값에 둡니다. 나머지는 스캔·저장은 하되 화면에서 숨깁니다.
    COPILOT_RISK_INDUSTRY_CLAUSES_VISIBLE: str = "unilateral_termination,extra_compensation"

    # LLM & RAG
    # 생성 LLM 백엔드: "ollama"(기본, 로컬 gemma4:e2b), "gemini", "openai_compatible", "anthropic"
    LLM_PROVIDER: str = "ollama"
    LLM_TIMEOUT_SECONDS: float = 120.0
    # OpenAI 호환/Anthropic 등 HTTP API 백엔드의 공통 접속 정보입니다.
    LLM_API_BASE_URL: str = ""
    LLM_API_MODEL: str = ""
    LLM_API_KEY: str = ""
    LLM_API_TIMEOUT_SECONDS: float = 120.0
    LLM_TEMPERATURE: float = 0.2
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "gemma4:e2b"
    # 모델을 메모리에 붙잡아 두는 시간. 내려가면 다음 질의가 로드 비용을 전부
    # 냅니다(실측 11.78초). "-1" 은 무기한, "30m" 은 30분입니다.
    OLLAMA_KEEP_ALIVE: str = "-1"
    # 기동 시 모델을 미리 올려 첫 질의가 로드 비용을 내지 않게 합니다.
    LLM_WARMUP_ON_STARTUP: bool = True
    VECTOR_WARMUP_ON_STARTUP: bool = True
    # 기동 시 Meilisearch 검색을 한 번 미리 실행해 인덱스 첫 적재 비용을 흡수합니다.
    # 2026-11-29 실측: Docker Desktop 재시작 뒤 첫 검색 1,454ms, 이후 최대 357ms.
    SEARCH_WARMUP_ON_STARTUP: bool = True
    # 챗봇 API(POST /chat, POST /chat/stream)의 프로세스 단위 동시 실행 상한입니다.
    # 상한을 넘으면 LLM 을 호출하지 않고 즉시 503 과 Retry-After 로 거절합니다.
    # 프로세스마다 따로 세므로 WEB_CONCURRENCY 가 1 보다 크면 전체 상한은
    # 이 값의 프로세스 수 배가 됩니다.
    CHATBOT_MAX_CONCURRENT_REQUESTS: int = 2
    # Readiness 헬스체크 게이트 승격 설정입니다.
    # 기본값은 False (미완료/미가용 시 degraded)이며, True 로 설정 시 not_ready (503)로 승격합니다.
    READINESS_REQUIRE_WARMUP: bool = False
    READINESS_REQUIRE_LLM: bool = False
    # 사고(thinking) 단계 사용 여부. gemma4 는 사고를 끝낸 뒤에야 답변 본문을
    # 내보내므로, 켜 두면 첫 토큰이 9.73초, 끄면 0.41초입니다 (2026-08-05 실측).
    LLM_THINKING: bool = False
    GEMINI_MODEL: str = "gemini-3.1-flash-lite-preview"
    GEMINI_API_KEY: str = ""
    # TypeSafe Jev 판정 API 키. 판정 보류 그림자 검토(--provider jev)에서만 씁니다.
    TYPESAFE_API_KEY: str = ""
    CHROMA_DB_PATH: str = str(PROJECT_ROOT / "chroma_db")
    # 임베딩 제공자. "ollama" 가 기본이며 "default" 는 ChromaDB 내장
    # all-MiniLM-L6-v2 로 되돌립니다. 그 모델은 영어 전용이라 한국어 검색
    # 적중률이 top-5 에서 4% 에 그칩니다 (2026-08-06 실측, bge-m3 는 100%).
    EMBEDDING_PROVIDER: str = "ollama"
    EMBEDDING_MODEL: str = "bge-m3"
    # 가중치 저장 위치의 정본입니다. src/ml/model_registry.py 와
    # src/ml/promotion.py 가 이 값을 읽습니다. 외부 볼륨이나 다른 디스크로
    # 옮길 때는 이 환경변수만 바꾸면 되며, 코드 수정은 필요하지 않습니다.
    MODEL_FILES_DIR: str = str(PROJECT_ROOT / "data" / "model_files")
    # 승격 시 직전 서빙본을 옮겨 두는 곳입니다. verify_migration.py 가 원본
    # 기준선을 여기서 대조하므로(G1) 서빙 경로와 함께 옮겨야 합니다.
    MODEL_BACKUPS_DIR: str = str(PROJECT_ROOT / "data" / "model_backups")
    # 서빙 모델 실측 지표 사이드카. 승격 게이트가 champion 지표를 여기서
    # 읽으므로 가중치와 한 묶음으로 배포해야 합니다.
    MODEL_METRICS_DIR: str = str(PROJECT_ROOT / "data" / "model_metrics")

    # ML MLOps Directory
    MODEL_REGISTRY_DIR: str = str(PROJECT_ROOT / "ml_registry")
    FEATURE_STORE_DIR: str = str(PROJECT_ROOT / "data" / "feature_store")
    # 서빙 모델 무결성 manifest(artifact_manifest.json)의 HMAC-SHA256 서명 키입니다.
    # 비어 있으면 서명 없이 기록됩니다. staging·production 은 키가 없거나 manifest 에
    # 서명이 없으면 모델 로드를 거부하므로 배포 시 반드시 주입해야 합니다.
    # 값을 바꾸면 기존 manifest 는 서명이 어긋나므로 다시 써야 합니다.
    MODEL_MANIFEST_SIGNING_KEY: str = ""

    # OpenTelemetry 관측성 설정
    # 기본값은 비활성(False)이며 플래그 하나로 제어됩니다. 비활성 시 계측 비용이 발생하지 않습니다.
    OTEL_ENABLED: bool = False
    OTEL_SERVICE_NAME: str = "refac_bid_box"
    # OTLP HTTP 수집기 엔드포인트 (예: http://localhost:4318 또는 http://collector:4318/v1/traces)
    # 분산 추적은 /v1/traces 로 내보내며, 메트릭 익스포터는 같은 엔드포인트를 재사용하되 메트릭 규약(/v1/metrics)으로 변환하여 내보냅니다.
    OTEL_EXPORTER_OTLP_ENDPOINT: str = ""
    # Exporter 유형: "none"(내보내지 않음), "console"(디버그용 stdout), "otlp"(표준 OTLP HTTP)
    OTEL_EXPORTER_TYPE: Literal["none", "console", "otlp"] = "none"
    # 트레이스 샘플링 비율 (0.0 ~ 1.0)
    OTEL_SAMPLING_RATIO: float = 1.0
    # 메트릭 개폐 설정. None 일 경우 OTEL_ENABLED 설정을 따르며, False 로 설정 시 분산 추적만 켜고 메트릭을 비활성화할 수 있습니다.
    OTEL_METRICS_ENABLED: bool | None = None
    # 메트릭 내보내기 주기 (밀리초 단위, 기본 60000ms = 60초)
    OTEL_METRIC_EXPORT_INTERVAL_MILLIS: int = 60000

    # env_file 을 실행 위치가 아니라 프로젝트 루트 기준 절대 경로로 고정합니다.
    # 상대 경로 ".env" 는 프로세스 CWD 를 따라가므로, 다른 디렉터리에서 기동하면
    # .env 를 못 읽어 기본값으로 조용히 흘러갑니다. 기동 위치와 무관하게 같은
    # 설정을 읽도록 PROJECT_ROOT 를 기준으로 삼습니다.
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    @property
    def cors_allowed_origins(self) -> list[str]:
        """CORS_ALLOWED_ORIGINS 를 오리진 목록으로 변환합니다."""
        return [origin.strip() for origin in self.CORS_ALLOWED_ORIGINS.split(",") if origin.strip()]

    @property
    def intraday_search_index_sync_times(self) -> list[time]:
        """INTRADAY_SEARCH_INDEX_SYNC_TIMES 를 KST 시각 목록으로 변환합니다."""
        return [
            time(hour=int(part[:2]), minute=int(part[3:]))
            for part in self.INTRADAY_SEARCH_INDEX_SYNC_TIMES.split(",")
            if part
        ]

    @property
    def weekly_retrain_categories(self) -> list[str]:
        """ML_WEEKLY_RETRAIN_CATEGORIES 를 카테고리 코드 목록으로 변환합니다."""
        return [
            code.strip() for code in self.ML_WEEKLY_RETRAIN_CATEGORIES.split(",") if code.strip()
        ]

    @property
    def docs_enabled(self) -> bool:
        """OpenAPI 스키마와 문서 UI 노출 여부입니다.

        production 에서는 전체 API 표면이 공개되지 않도록 닫습니다.
        """
        return self.ENVIRONMENT != "production"

    @property
    def is_metrics_enabled(self) -> bool:
        """메트릭 계측 활성화 여부를 판정합니다.

        OTEL_ENABLED 가 False 이면 메트릭도 항상 비활성화되어 런타임 오버헤드를 0으로 유지합니다.
        OTEL_ENABLED 가 True 일 때 OTEL_METRICS_ENABLED 가 False 로 명시되지 않은 한 활성화됩니다.
        """
        if not self.OTEL_ENABLED:
            return False
        if self.OTEL_METRICS_ENABLED is not None:
            return self.OTEL_METRICS_ENABLED
        return self.OTEL_ENABLED

    @field_validator("INTRADAY_SEARCH_INDEX_SYNC_TIMES", mode="before")
    @classmethod
    def validate_intraday_search_index_sync_times(cls, v: Any) -> str:
        if v is None:
            return ""
        if not isinstance(v, str):
            raise ValueError(
                "INTRADAY_SEARCH_INDEX_SYNC_TIMES 는 쉼표로 구분한 HH:MM KST 시각 문자열이어야 합니다."
            )
        raw = v.strip()
        if not raw:
            return ""
        normalized: list[str] = []
        seen: set[str] = set()
        for token in raw.split(","):
            item = token.strip()
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", item):
                raise ValueError(
                    f"INTRADAY_SEARCH_INDEX_SYNC_TIMES 에 유효하지 않은 시각이 있습니다: {token!r}"
                )
            if item in seen:
                raise ValueError(
                    f"INTRADAY_SEARCH_INDEX_SYNC_TIMES 에 중복된 시각이 있습니다: {item!r}"
                )
            seen.add(item)
            normalized.append(item)
        return ",".join(normalized)

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def validate_log_level(cls, v: Any) -> str:
        if isinstance(v, str):
            v_upper = v.strip().upper()
            if v_upper in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
                return v_upper
        elif isinstance(v, int) and not isinstance(v, bool):
            name = logging.getLevelName(v)
            if isinstance(name, str) and name in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
                return name
        raise ValueError(
            f"유효하지 않은 LOG_LEVEL 입니다: {v}. (DEBUG, INFO, WARNING, ERROR, CRITICAL 중 하나여야 합니다)"
        )

    @field_validator(*_PROJECT_PATH_FIELDS, mode="after")
    @classmethod
    def normalize_project_paths(cls, value: str) -> str:
        """경로 설정값을 프로젝트 루트 기준 절대 경로로 정규화합니다.

        상대 경로 값은 프로세스 CWD 가 아니라 PROJECT_ROOT 기준으로 해석합니다.
        실행 위치가 달라져도 같은 디렉터리를 보게 하기 위함입니다. Docker
        compose 처럼 절대 경로를 넘기는 경우에는 값을 그대로 둡니다.
        """
        if not value:
            return value
        path = Path(value)
        # Windows 에서는 드라이브 문자 없는 "/app/x" 가 is_absolute() 가 아니지만
        # 루트에서 시작하는 경로라 그대로 둬야 합니다(compose 가 넘기는 컨테이너 경로).
        if path.is_absolute() or path.root:
            return value
        return str(PROJECT_ROOT / path)

    def _require_explicit_cors_origins(self, environment: str) -> None:
        """명시 오리진이 필수인 환경에서 빈 목록과 와일드카드를 거부합니다.

        staging 과 production 이 같은 판정을 공유합니다. 두 환경 모두 목록을
        비워 두면 임의 오리진 허용으로 흐를 수 있으므로 기동 시점에
        fail-closed 로 막습니다.
        """
        label = "운영" if environment == "production" else environment
        origins = self.cors_allowed_origins
        if not origins:
            raise ValueError(
                f"{label} 환경에서는 CORS_ALLOWED_ORIGINS 에 허용 오리진을 명시해야 합니다."
            )
        if "*" in [origin.rstrip("/") for origin in origins]:
            raise ValueError(
                f"{label} 환경에서는 CORS_ALLOWED_ORIGINS 에 와일드카드를 사용할 수 없습니다."
            )

    @model_validator(mode="after")
    def validate_security_settings(self):
        secret_key = self.SECRET_KEY.strip()
        if len(secret_key) < 32:
            raise ValueError("SECRET_KEY는 32자 이상의 무작위 값이어야 합니다.")

        if self.ENVIRONMENT == "development":
            return self

        # staging 과 production 은 같은 fail-closed 검증을 공유합니다. staging 만
        # 완화해 두면 운영에 가까운 환경에서 예제 키·DEBUG·기본 DB 비밀번호가
        # 그대로 통과해 배포 사고로 이어집니다. CORS 명시 검사도 두 환경이
        # 동일하게 수행합니다.
        label = "운영" if self.ENVIRONMENT == "production" else "staging"

        if self.DEBUG:
            raise ValueError(f"{label} 환경에서는 DEBUG를 활성화할 수 없습니다.")

        insecure_secret_keys = {
            "change-this-in-production-to-a-secure-random-key",
            "default-insecure-secret-key-change-me",
        }
        if secret_key in insecure_secret_keys:
            raise ValueError(f"{label} 환경에서는 예제 SECRET_KEY를 사용할 수 없습니다.")

        if self.DB_PASSWORD == "rootpassword" or "rootpassword" in self.DATABASE_URL:  # nosec B105 - 기본 비밀번호 사용을 거부하는 검사 문자열입니다
            raise ValueError(f"{label} 환경에서는 기본 데이터베이스 비밀번호를 사용할 수 없습니다.")

        self._require_explicit_cors_origins(self.ENVIRONMENT)

        return self


settings = Settings()


class _Core4FloorModelFlag(BaseSettings):
    """하한율 초과분 모델 플래그. 운영 조정값이라 Settings 정합 계약과 분리합니다."""

    ML_CORE4_FLOOR_MODEL_ENABLED: bool = False
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )


# 기본값은 꺼짐이며, 꺼져 있으면 예측 응답과 질의 횟수가 이전과 완전히 같습니다.
ML_CORE4_FLOOR_MODEL_ENABLED = bool(_Core4FloorModelFlag().ML_CORE4_FLOOR_MODEL_ENABLED)


class _Core4FloorRetrainFlag(BaseSettings):
    """하한율 초과분 모델 정기 재학습 스위치. 서빙 스위치와 분리한 운영 조정값입니다."""

    ML_CORE4_FLOOR_RETRAIN_ENABLED: bool = False
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )


# 기본값은 꺼짐이며, 꺼져 있으면 정기 재학습 작업이 아무것도 하지 않습니다.
ML_CORE4_FLOOR_RETRAIN_ENABLED = bool(_Core4FloorRetrainFlag().ML_CORE4_FLOOR_RETRAIN_ENABLED)
