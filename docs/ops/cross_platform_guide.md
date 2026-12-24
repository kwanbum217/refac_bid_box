# 크로스 플랫폼 호환 가이드 (macOS / Windows)

> **작성일**: 2026-07-31
> **갱신일**: 2026-12-24
> **상태**: 2026-09-05 원격 CI run `33947859707` (`fa1202f`) 에서 ubuntu·macOS·windows 전부 green / Windows Docker Desktop 실기 미수행 (G2 판정: 보류)
> **관련**: [`docs/design/REFACTORING_DESIGN.md`](../design/REFACTORING_DESIGN.md) 6장

---

## 1. 목적

macOS와 Windows에서 **동일한 환경**으로 개발하고 실행하기 위한 가이드입니다. 기존 프로젝트의 플랫폼 종속 문제를 해결합니다.

---

## 2. 기존 플랫폼 종속 문제와 해결

| 문제 | 원인 | 해결 |
| --- | --- | --- |
| `mysqlclient` 빌드 실패 | macOS에서 C 확장 빌드 의존성 | Docker MySQL + PyMySQL(순수 파이썬) |
| `hc.exe` Windows 바이너리 | Harness CLI Windows 전용 | Git 제거, CI 다운로드 또는 REST API |
| `.ps1` 스케줄러 | Windows 작업 스케줄러 | Arq 크론 (크로스플랫폼) |
| 환경 차이 | 로컬 직접 설치 | Docker + Makefile 표준화 |
| 경로 구분자 | `\` vs `/` | `pathlib.Path` 전면 사용 |
| 인코딩 | 시스템 기본 인코딩 차이 | UTF-8 강제 |
| 체크섬 매니페스트 키 | `str(Path)` 가 Windows 에서 `\` 를 냄 | `as_posix()` 고정 (2026-08-06) |
| 줄바꿈 | `core.autocrlf=true` 가 Makefile 을 CRLF 로 체크아웃 | `.gitattributes` 로 `eol=lf` 고정 (2026-08-06) |

---

## 3. 표준 실행 환경 (Docker)

### 3.1 전체 스택 (docker-compose)

정본은 루트의 `docker-compose.yml`입니다. 기본 서비스는 FastAPI `app`, Arq
`worker`, MySQL 8 `db`, Redis 7 `redis`, Meilisearch `meilisearch`입니다. React
스캐폴드는 `legacy` 프로필에서만 기동합니다. 개발용 worker는 매일 02:00 KST에
수집·KB·집계 최신화만 수행하며, 전체 야간 검증과 주간 재학습은 기본
비활성화합니다.

`app`과 `worker`는 MySQL·Redis·Meilisearch가 모두 `healthy`가 된 뒤 시작합니다.
`legacy` 프로필의 `frontend`도 `app`의 `/api/v1/health` 응답이
`{"status":"healthy"}` 계약을 만족한 뒤 시작합니다. 단순 프로세스 시작 상태를
준비 완료로 간주하지 않습니다.

### 3.2 실행 명령

| 작업 | 명령 |
| --- | --- |
| 전체 스택 기동 | `make up` 또는 `docker compose up -d` |
| DB + Redis만 | `make db-up` |
| 개발 서버 | `make dev` |
| Alembic 상태 확인 | `make migrate-current` |
| 기존 DB 스키마 점검 | `make migrate-check` |
| 신규 빈 DB 스키마 생성 | `make migrate-up` |
| 테스트 | `make test` |
| 중지 | `make down` |

`make up` 전 `.env.example`을 `.env`로 복사하고 `SECRET_KEY`와
`MEILI_MASTER_KEY`를 실제 개발용 무작위 값으로 교체하십시오. `SECRET_KEY`는 32자
미만이거나 누락되면 애플리케이션이 시동하지 않고, 두 값이 비어 있으면 Compose
구성 단계에서도 실패합니다. 예제 값은 운영 환경에서 사용할 수 없습니다.

---

## 4. Makefile 진입점

macOS와 Windows(Git Bash) 모두에서 동작하는 단일 진입점입니다.

실제 타깃은 루트 `Makefile`을 사용합니다. Windows에서는 `.venv/Scripts/python.exe`,
macOS에서는 `.venv/bin/python`을 자동 선택합니다.

기존 Django 운영 DB에 `make migrate-up`을 실행하지 마십시오. 기존 DB는
`make migrate-current`와 `make migrate-check`로 읽기 전용 확인하며, 신규 빈
Docker DB에만 `make migrate-up`을 사용합니다.

Windows에서는 Docker Desktop을 Linux 컨테이너 모드로 실행하고 Git Bash의
`make` 또는 GNU Make를 설치합니다.

모델 가중치와 ChromaDB는 Git으로 관리하지 않습니다. 따라서 가중치 없는 새 체크아웃의 make test는 외부 자산 의존 G1 테스트를 제외하고 실행합니다. 자산을 복원한 환경에서는 make test-data-assets, make migrate-verify, make model-verify를 추가로 실행해 G1 무결성과 모델 호환성을 확인하십시오.

### 4.1 `make check-all` 구성 (CI 필수 검사 정합)

`make check-all` 은 CI 의 `lint-and-validate` 잡과 `cross-platform-test` 잡 판정을 로컬에서 같은 도구·같은 플래그로 수행합니다. 로컬에서 초록을 확인하고 병합했는데 CI 가 붉어지는 차이를 없애기 위한 구성입니다.

| 타깃 | 검사 내용 | CI 대응 단계 |
| --- | --- | --- |
| `frontend-check` | `npm ci`, `tsc --noEmit`, `npm run test`, `npm run build` | Install Frontend Dependencies / Type Check / Tests / Build |
| `lint` | Ruff 린트·포맷, 프런트 eslint | Run Ruff Lint / Run Ruff Format Check / Run Frontend Lint |
| `security` | Bandit | Run Bandit Security Scan |
| `typecheck` | mypy | Run mypy Type Check |
| `dup-check` | jscpd 중복 코드 | Run Duplicate Code Check |
| `check-rules` | 다중 에이전트 규칙 정합성 | Validate Multi-Agent Rules Consistency |
| `check-tests` | pytest 전량 (커버리지 하한 80%) | Run pytest (SQLite in-memory with coverage) |
| `lint-workflows` | actionlint | Lint GitHub Actions Workflows |
| `check-docs` | 문서 상대 링크 | Validate Markdown Doc Links |
| `secret-scan` | gitleaks 작업 트리·전체 이력 | Scan for leaked secrets / Scan git history |
| `css-check` | Tailwind CSS 재생성 드리프트 | Verify Tailwind CSS Reproducibility |

`secret-scan` 은 gitleaks 실행 파일이 필요합니다. macOS 는 `brew install gitleaks`, Windows(Git Bash)는 `scoop install gitleaks` 로 설치합니다. 설치돼 있지 않으면 조용히 건너뛰지 않고 실패합니다(CI 와 같은 fail-closed). CI 는 8.30.1 고정본의 체크섬을 검증한 뒤 사용합니다.

로컬에서 실행할 수 없어 `check-all` 에 넣지 않은 CI 게이트는 다음과 같습니다.

| CI 게이트 | 로컬 제외 사유 |
| --- | --- |
| `supply-chain` (Docker 이미지, Trivy, pip-audit, npm audit) | 컨테이너 러너와 네트워크가 필요 |
| `e2e-browser-test` | Playwright 브라우저 설치가 필요하며 `make test-e2e` 로 별도 실행 |
| `docker-build` | Docker 데몬 필요 |
| `mysql-ngram-integration`, `g1-schema-signature` | MySQL 서비스 컨테이너 필요 |
| pytest 경고 예산 | CI 가 Python 3.12 러너 한 곳에서만 판정하며 로컬 인터프리터 버전별 경고 수가 다름 |

---

## 5. 인코딩 가드

- 모든 파일 입출력에 `encoding="utf-8"` 명시.
- CSV/parquet 로드 시 인코딩·구분자 자동 감지 로직 유지.
- DB 연결 charset `utf8mb4` 고정.

---

## 5.1 새 장비 셋업: 모델 가중치 배포

**저장소 클론만으로는 예측 API 가 뜨지 않습니다.** 가중치 바이너리는 Git 추적
대상이 아니어서(`.gitignore` 의 `*.bin`, `*.joblib`) 새 장비에는 `metadata.json`
만 도착합니다. `metadata.json` 이 있다고 모델이 있는 것으로 판단하지 마십시오.

기존 장비에서 번들을 만듭니다.

```bash
uv run python scripts/sync_model_files.py export
# dist/model_files_bundle.tar.gz 와 .sha256 사이드카가 생깁니다
```

번들과 사이드카를 함께 새 장비로 옮긴 뒤 들여옵니다.

```bash
uv run python scripts/sync_model_files.py verify   # 배치 없이 무결성만 확인
uv run python scripts/sync_model_files.py import   # 검증 통과 시에만 배치
```

`import` 는 배치 전에 검증을 먼저 수행하며, 실패하면 아무것도 쓰지 않습니다.
기존 가중치가 있는 경로에는 `--force` 없이 덮어쓰지 않습니다.

배치 후 반드시 확인합니다.

```bash
uv run python scripts/verify_migration.py     # 1/4 항목이 G1 무결성입니다
uv run python scripts/promote_model.py status
```

| 항목 | 내용 |
| --- | --- |
| 번들 구성 | `model_files/`, `model_backups/`, `model_metrics/` |
| 크기 | 82MB -> 압축 29.8MB (2026-08-06 실측) |
| 무결성 | 파일별 SHA256 + 번들 사이드카 |
| 제외 | `__pycache__` (장비마다 파이썬 버전이 다릅니다) |

`model_backups/` 를 빼면 안 됩니다. 승격된 모델은 서빙본이 원본과 달라지므로
`verify_migration.py` 가 원본 기준선을 백업 쪽에서 대조합니다. 백업 없이 실측한
결과 G1 검증이 체크섬 불일치로 실패했습니다.

경로를 외부 볼륨으로 옮기려면 `MODEL_FILES_DIR`, `MODEL_BACKUPS_DIR`,
`MODEL_METRICS_DIR` 을 함께 바꾸십시오. 셋은 함께 움직여야 합니다.

`scripts/import_data_assets.py` 는 원본 `bid_box` 저장소가 옆에 있을 때 쓰는
최초 이관용이며 새 장비에서는 동작하지 않습니다. 또한 그 스크립트는 체크섬
매니페스트를 재생성하므로, 승격이 일어난 뒤 실행하면 G1 기준선이 현재
서빙본으로 덮여 무손실 검증이 의미를 잃습니다.

---

## 6. Windows 전체 스택 검증

PowerShell에서 다음을 실행합니다.

```powershell
powershell -ExecutionPolicy Bypass -File scripts/validate_windows.ps1
```

스크립트는 `uv sync`, `make test`, `make dev` 진입점 확인, Docker Compose
빌드·기동을 수행하고 서비스가 `healthy`가 될 때까지 최대 300초 기다립니다. 이어서
신규 격리 DB의 Alembic 적용, 스키마 드리프트 검사, FastAPI 헬스 응답의
`status=healthy` 계약을 검증합니다. 시크릿이 없는 새 체크아웃에서는 스크립트
프로세스에만 검증 전용 값을 주입합니다. 검증용 Compose 프로젝트만 중지하고
볼륨은 삭제하지 않습니다.

---

## 7. CI 크로스 플랫폼 검증

GitHub Actions 는 ubuntu·Windows·macOS 의 Python 테스트를 수행합니다. GitHub 호스팅
Windows 러너는 Linux 컨테이너 기반 전체 Compose 스택 검증을 대신하지 않습니다.

2026-12-24 방침으로 병합 조건인 `.github/workflows/ci.yml` 에는 ubuntu 작업만 둡니다.
Windows 시험은 `.github/workflows/windows-daily.yml`(매일 00:00 KST), macOS 전량
시험은 `.github/workflows/macos-daily.yml`(매일 01:00 KST)이 맡으며 각각 `schedule` 과
`workflow_dispatch` 로만 실행합니다. macOS 전량 시험은 기존 `ci.yml` 의 macOS 단계
(`brew install libomp`, pytest, 커버리지·파일별 게이트)를 그대로 옮겼습니다. macOS
러너 장비 미배정으로 작업이 취소되어도 병합 조건 CI 는 붉어지지 않습니다. 날짜에
기대는 시험은 `.github/workflows/clock-forward-daily.yml` 이 UTC 시계를 30일 앞당겨
미리 찾습니다.

```yaml
# .github/workflows/ci.yml (개념): 병합 조건은 ubuntu 만 실행
strategy:
  matrix:
    os: [ubuntu-latest]
    python-version: ['3.12', '3.13']
runs-on: ${{ matrix.os }}
steps:
  - uses: actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09 # v5
  - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5
  - uses: astral-sh/setup-uv@caf0cab7a618c569241d31dcd442f54681755d39 # v3
  - run: uv sync --no-group lint
  - run: uv run pytest -q
```

---

## 8. 체크리스트

- [x] Dockerfile 작성 (파이썬 슬림 이미지)
- [x] docker-compose.yml 작성 (`app`, `worker`, `db`, `redis`, `meilisearch`)
- [x] Makefile 작성
- [x] macOS에서 `make up` 실행 검증 (macOS 실기 PASS)
- [x] Ubuntu CI / macOS CI 통과
- [x] Windows CI 통과 (2026-08-24 run `32703096829`, `bd6212c`. `os.getloadavg` 부재·Capsule 경로 역슬래시·테스트 기대값 역슬래시를 수정한 뒤 green)
- [x] `.gitattributes` 줄바꿈 가드 (데이터 자산은 변환 제외)
- [ ] Windows Docker Desktop에서 `scripts/validate_windows.ps1` 전체 통과 (실기 미수행)

### 2026-08-06 정적 감사 결과

Windows 장비가 없어 실행 검증 대신 정적 감사와 CI 로 확인했습니다.

| 점검 항목 | 결과 |
| --- | --- |
| `open()` 인코딩 누락 | 없음 (바이너리 모드 2건만) |
| 하드코딩 `/tmp`, `.exe`, `fcntl`/`pwd`/`os.fork` | 없음 |
| 문자열 `+ "/"` 경로 조합 | 없음 |
| `os.symlink`/`chmod`, 로케일 의존 | 없음 |
| 대소문자만 다른 동일 경로 | 없음 |
| 빌드 진입점 줄바꿈 | Dockerfile/Makefile/compose 모두 LF |
| **체크섬 매니페스트 경로** | **결함 발견 후 수정** (`as_posix`) |

CI 의 windows-latest 작업은 이 결함으로 실패하고 있었으며, 수정 후 당시 3개 작업
(macOS / Windows / lint) 전량 통과를 확인했습니다.

남은 미검증 영역은 **Windows 호스트의 Docker Compose 전체 스택**입니다. GitHub
호스팅 Windows 러너는 Linux 컨테이너 스택을 대신하지 못하므로 실제 장비가
필요합니다.

### 2026-08-11 계약 보강 결과

`SECRET_KEY` 필수화와 운영 보안 검증, Redis·Meilisearch·FastAPI 헬스체크,
`service_healthy` 의존성, Windows 헬스 응답 계약을 코드와 회귀 테스트에
반영했습니다. macOS에서는 Docker Desktop 번들 CLI로 `docker compose config
--quiet` 정적 검증을 통과했습니다. PowerShell과 Windows 호스트가 없어 변경된
`scripts/validate_windows.ps1`과 전체 스택은 실기 실행하지 못했으므로, 위
체크리스트의 Windows Docker Desktop 항목은 계속 미완료입니다.

### 2026-08-24 현행 CI 및 검증 상태

- **직전 감사 기준 main SHA**: `896e1d5`
- **코드 상태**: Windows에 없는 `os.fork()` 사용을 제거하고 subprocess 기반 테스트로 교체했습니다.
- **원격 상태**: 위 수정이 포함된 브랜치의 Windows CI green은 아직 확인하지 않았습니다. 코드 수정만으로 PASS를 추론하지 않습니다.
- **현행 상태 요약**: 2026-08-24 run `32703096829` 에서 windows-latest green 을 실측 확인했습니다. Windows Docker Desktop 실기는 장비 부재로 미수행입니다.
