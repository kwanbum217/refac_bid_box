# 운영 서버 배포 절차 (Linux)

새 리눅스 서버에 이 저장소를 올리고 데이터를 이관한 뒤, 필요하면 되돌리는 전체 절차입니다. 처음 보는 사람도 이 문서만 따라 진행할 수 있도록 작성했습니다.

## 메타데이터

| 항목 | 내용 |
| --- | --- |
| 대상 | 운영용 리눅스 서버(단일 인스턴스, Docker Compose) |
| 선행 조건 | root 또는 sudo 권한, Docker Engine, docker compose 플러그인 |
| 관련 문서 | [`production_compose_runbook.md`](production_compose_runbook.md), [`backup_recovery_runbook.md`](backup_recovery_runbook.md) |
| 환경 파일 템플릿 | 루트의 [`.env.prod.example`](../../.env.prod.example) (실제값 채워 `.env.prod` 로 사용) |
| 사전 점검 도구 | [`scripts/check_prod_env.py`](../../scripts/check_prod_env.py) |

## 배포 순서 요약

1. 서버 사양 확인
2. 명령 존재 확인 게이트
3. 저장소와 데이터 폴더 이관
4. 환경 파일
5. 인증서
6. 알림 비밀 파일
7. 구성 검사
8. 이미지 빌드와 태그
9. DB 기동
10. 백업 복원 또는 alembic
11. 백업 계정
12. 모델 파일 서명
13. 전체 기동
14. 검색 재색인
15. 무손실 확인
16. 방화벽
17. 백업 첫 실행 확인
18. 되돌리기(rollback)

---

## 1단계: 서버 사양 확인

운영 데이터 규모 기준(실측 감사 보고서): DB 덤프 볼륨 약 52GB, 검색 인덱스 약 24GB, 애플리케이션 2.4~4.1GiB, 재학습 약 3.7GB. 이보다 여유로운 사양을 권장합니다.

| 항목 | 최소 | 권장 |
| --- | --- | --- |
| CPU 아키텍처 | x86_64 또는 arm64 | x86_64 |
| vCPU | 2 | 4 이상 |
| 메모리 | 2GB | 8GB 이상 |
| 디스크 여유 | 30GB | 100GB 이상 |

### 실행 명령

```bash
python3 scripts/check_prod_env.py \
  --min-disk-gb 30 --min-memory-gb 2 \
  --cpu x86_64,aarch64
```

### 성공 확인 방법

- 출력: `구성 검사 통과: 문제 없음`
- 종료 코드: `0`

### 실패하면 할 일

- 디스크/메모리가 부족하면 서버 사양을 올리거나 불필요 데이터를 삭제한 뒤 재점검합니다.
- CPU 아키텍처가 지원 대상 외면 해당 이미지를 쓸 수 없으므로 인프라 팀에 문의합니다.

---

## 2단계: 명령 존재 확인 게이트

이 문서의 모든 명령은 저장소에 실제로 존재하는 스크립트와 옵션만 사용합니다. 배포 직전에 다음 도구가 PATH 에 있는지 확인합니다.

### 실행 명령

```bash
command -v docker
command -v docker compose
command -v uv
command -v python3
command -v git
command -v curl
```

docker compose 는 Docker 플러그인 형태여야 합니다(독립 `docker-compose` 바이너리도 허용).

### 성공 확인 방법

- 모든 `command -v` 가 경로를 출력하고 종료 코드가 `0` 이어야 합니다.

### 실패하면 할 일

- 누락된 도구를 설치한 뒤 이 단계를 다시 통과시킵니다. 존재하지 않는 명령을 문서에 그대로 두지 않습니다.

---

## 3단계: 저장소와 데이터 폴더 이관

원본 서버에서 작업 디렉터리 전체와 데이터 자산(ML 모델 파일, ChromaDB)을 이관합니다.

### 실행 명령

```bash
# 1. 저장소 클론
git clone <저장소 URL> refac_bid_box
cd refac_bid_box
git checkout <작업 브랜치>

# 2. Python 의존성 설치
uv sync --all-groups

# 3. 데이터 자산 이관(원본 루트 경로를 --source 에 지정)
uv run python scripts/import_data_assets.py --source <원본 루트 경로>

# 4. 컨테이너가 쓰기 권한을 가지도록 소유자 조정(필요 시)
sudo chown -R 1000:1000 data chroma_db ml_registry
```

`make setup` 은 `uv sync --all-groups` 와 동일하고, `make import-assets` 는 `scripts/import_data_assets.py` 기본 동작과 동일합니다.

### 성공 확인 방법

- `uv run python scripts/import_data_assets.py` 가 `manifest:` 라인으로 체크섬 파일을 생성하며 종료 코드 `0`.
- `data/model_files`, `chroma_db` 가 존재하고 0 바이트 파일이 없습니다.
- `data/backups/data_assets_checksums.json` 이 생성되었습니다.

### 실패하면 할 일

- 원본 경로와 읽기 권한을 확인한 뒤 `import_data_assets.py` 를 다시 실행합니다.
- 모델 파일이 누락되면 `data/model_files` 하위 디렉터리와 `scripts/write_model_manifests.py` 출력을 비교합니다.

---

## 4단계: 환경 파일

### 실행 명령

```bash
cp .env.prod.example .env.prod
chmod 600 .env.prod
```

`.env.prod.example` 의 각 섹션(필수·선택·비용 발생)을 참고해 운영 서버의 실제 값으로 채웁니다. `.env.prod` 는 `.gitignore` 의 `.env.*` 패턴으로 이미 커밋이 차단되어 있으므로, 이 파일이 저장소에 올라가지 않도록 주의합니다. 실제 비밀번호·API 키는 이 파일에만 두고 문서·로그·이메일에 기록하지 않습니다.

### 성공 확인 방법

- `.env.prod` 가 존재하고 소유자만 읽고 쓸 수 있습니다(`-rw-------`).
- 필수 항목(`ENVIRONMENT`, `SECRET_KEY`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`, `MYSQL_ROOT_PASSWORD`, `REDIS_PASSWORD`, `MEILI_MASTER_KEY`, `TRUSTED_PROXY_IPS`, `BACKUP_DB_USER`, `BACKUP_DB_PASSWORD`, `GF_SECURITY_ADMIN_PASSWORD`, `TLS_DOMAIN`, `TLS_CERT_DIR`) 값이 모두 비어 있지 않습니다.
- `DB_USER` 가 `root` 가 아니고, `ENVIRONMENT` 가 `development` 가 아닙니다.

### 실패하면 할 일

- 누락된 값을 `.env.prod` 에 보충한 뒤 6단계 구성 검사를 다시 실행합니다.

---

## 5단계: 인증서

Caddy 프록시는 `TLS_CERT_DIR` 에 마운트된 인증서를 사용합니다(`docker-compose.prod.yml` 참조).

### 실행 명령

```bash
# 운영 인증서/개인키를 TLS_CERT_DIR(예: deploy/certs)에 배치
sudo cp fullchain.pem privkey.pem deploy/certs/
sudo chmod 644 deploy/certs/fullchain.pem
sudo chmod 600 deploy/certs/privkey.pem
```

### 성공 확인 방법

- `deploy/certs/fullchain.pem` 과 `deploy/certs/privkey.pem` 이 존재합니다.
- 7단계 `docker compose config -q` 가 오류 없이 끝납니다.

### 실패하면 할 일

- 인증서 발급 기관에서 다시 발급받고, `TLS_CERT_DIR` 경로와 파일 이름을 `.env.prod` 에 맞춥니다.

---

## 6단계: 알림 비밀 파일

슬랙 알림 웹훅 URL 은 평문 환경 변수가 아니라 `docker/secrets/` 파일을 통해 주입합니다.

### 실행 명령

```bash
uv run python scripts/render_alertmanager_secret.py
```

### 성공 확인 방법

- `docker/secrets/alertmanager_slack_url` 이 생성되었고 소유자만 읽을 수 있습니다(`-r--------` 또는 `0600`).
- 경고 웹훅이 필요하면 `docker/secrets/alertmanager_slack_warning_url` 도 생성됩니다.

### 실패하면 할 일

- `.env.prod` 의 `ALERTMANAGER_SLACK_WEBHOOK_URL` 값을 확인한 뒤 스크립트를 다시 실행합니다.

---

## 7단계: 구성 검사

배포 직전에 환경과 구성을 한 번 더 점검합니다.

### 실행 명령

```bash
# 1. compose 구성이 정당한지 읽기 전용 검사
docker compose -f docker-compose.prod.yml --env-file .env.prod config -q

# 2. 환경 구성 사전 점검
python3 scripts/check_prod_env.py \
  --env-file .env.prod \
  --min-disk-gb 30 --min-memory-gb 2 \
  --cpu x86_64,aarch64

# 3. compose 토폴로지 시험
uv run pytest tests/test_prod_compose_topology.py -q

# 4. 다중 에이전트 규칙 정합성
python3 scripts/validate_agent_rules.py --quiet
```

### 성공 확인 방법

- 1~4 번 모두 종료 코드 `0`.
- `check_prod_env.py` 출력: `구성 검사 통과: 문제 없음`.
- 출력에 실제 비밀번호·키 값이 포함되지 않습니다.

### 실패하면 할 일

- `check_prod_env.py` 에서 지적한 항목(필수 값 누락, 개발 기본값 잔여, 인증서·비밀 파일 부족, 디스크/메모리/CPU 부족)을 `.env.prod` 또는 서버 환경에서 수정한 뒤 이 단계를 다시 실행합니다.

---

## 8단계: 이미지 빌드와 태그

### 실행 명령

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod build
docker tag refac_bid_box-app:latest refac_bid_box-app:<직전-릴리스-태그>
```

`<직전-릴리스-태그>` 는 18단계 되돌리기를 위해 기록해 둡니다.

### 성공 확인 방법

- `docker images` 에 `refac_bid_box-app:<직전-릴리스-태그>` 와 최신 이미지가 모두 표시됩니다.

### 실패하면 할 일

- Dockerfile 또는 빌드 컨텍스트 오류 메시지를 확인하고, 필요하면 `docker builder prune` 으로 캐시를 정리한 뒤 재빌드합니다.

---

## 9단계: DB 기동

### 실행 명령

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d db
docker compose -f docker-compose.prod.yml --env-file .env.prod ps db
docker compose -f docker-compose.prod.yml --env-file .env.prod exec db mysqladmin ping
```

### 성공 확인 방법

- `docker compose ps` 의 `db` 상태가 `healthy`(또는 `running`).
- `mysqladmin ping` 응답이 `mysqld is alive` 입니다.

### 실패하면 할 일

- `docker compose -f docker-compose.prod.yml logs db` 로 MySQL 오류 로그를 확인합니다.
- 디스크 여유 공간과 메모리가 1단계 기준을 충족하는지 확인합니다.

---

## 10단계: 백업 복원 또는 alembic

신규 서버라면 alembic 기준선만 기록하고, 기존 데이터를 쓰려면 백업에서 복원합니다.

### 실행 명령 (신규 서버 - 기존 Django DB 기준선 기록, DDL 미실행)

```bash
uv run python -m alembic stamp head
uv run python -m alembic current
```

### 실행 명령 (백업에서 복원)

```bash
# 1. 복원 전용 DB 기동(재실행 시 안전하게 처음부터 시작)
docker compose -f docker-compose.yml -f docker-compose.restore.yml up -d db

# 2. 스냅샷 무결성 먼저 검증
uv run python scripts/backup_recovery.py verify --snapshot-dir <스냅샷 경로>

# 3. 복원 실행
docker compose -f docker-compose.prod.yml --env-file .env.prod exec backup \
  python3 scripts/backup_recovery.py restore \
  --snapshot-dir <스냅샷 경로> --execute --confirm
```

### 성공 확인 방법

- alembic: `alembic current` 가 기준선 버전을 출력하고 오류 없이 종료.
- 복원: `backup_recovery.py restore` 가 `복원 완료` 유사 메시지와 함께 종료 코드 `0`, `verify` 가 아카이브 무결성을 통과.

### 실패하면 할 일

- 복원 실패 시 `scripts/backup_recovery.py verify` 로 스냅샷 손상 여부를 먼저 확인하고, 다른 스냅샷을 사용합니다.
- `docker compose -f docker-compose.yml -f docker-compose.restore.yml down` 후 db 볼륨을 정리하고 처음부터 다시 시도합니다.

---

## 11단계: 백업 계정

백업/복원 도구가 쓰는 DB 사용자가 스키마 변경과 대량 INSERT 권한을 가지는지 확인합니다.

### 실행 명령

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod exec db \
  mysql -u "${DB_USER}" -p"${DB_PASSWORD}" "${DB_NAME}" \
  -e "SHOW GRANTS FOR '${BACKUP_DB_USER}'@'%';"
```

비밀번호가 프로세스 목록(`ps`)에 노출되지 않도록 `MYSQL_PWD` 환경 변수로 전달하는 방식을 함께 고려합니다(런북의 보안 절차 참조).

### 성공 확인 방법

- `SHOW GRANTS` 결과에 백업 대상 스키마에 대한 변경 권한이 포함됩니다.

### 실패하면 할 일

- MySQL에서 `BACKUP_DB_USER`에 필요한 권한을 grant한 뒤 다시 확인합니다.

---

## 12단계: 모델 파일 서명

서빙 모델 파일의 무결성 manifest를 생성(봉인)합니다. `import_data_assets.py` 실행 직후에도 한 번 더 수행해 배치된 파일 기준으로 manifest를 갱신합니다.

### 실행 명령

```bash
uv run python scripts/write_model_manifests.py --model-files-dir data/model_files
```

### 성공 확인 방법

- 출력: `완료: 모델 N 개 / 파일 M 개, 건너뜀 K 개` 와 함께 종료 코드 `0`.
- `data/model_files` 하위 각 모델 디렉터리에 manifest 파일이 생성됩니다.

### 실패하면 할 일

- `data/model_files` 경로와 파일 존재 여부를 확인한 뒤 다시 실행합니다.

---

## 13단계: 전체 기동

### 실행 명령

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d
```

### 성공 확인 방법

- `docker compose -f docker-compose.prod.yml --env-file .env.prod ps` 의 모든 서비스가 `running`/`healthy`.
- 애플리케이션 헬스 엔드포인트(예: `GET /api/v1/health`)가 `200 OK`와 함께 `status: healthy` 또는 `degraded`를 반환:
  ```bash
  curl -fsS http://localhost:8000/api/v1/health
  ```

### 실패하면 할 일

- `docker compose -f docker-compose.prod.yml logs app worker` 로 애플리케이션 오류를 확인합니다.
- 의존성 서비스(db, redis, meilisearch) 상태를 9단계와 6단계에서 다시 확인합니다.

---

## 14단계: 검색 재색인

Meilisearch 인덱스를 운영 데이터로 재구축합니다.

### 실행 명령

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod exec app \
  env MEILI_TIMEOUT_SECONDS=30 python3 scripts/sync_search_index.py
```

재색인 완료 확인:

```bash
curl -s "http://localhost:7700/tasks?statuses=enqueued,processing&limit=1" | \
  python3 -c "import json, sys; print('remaining:', json.load(sys.stdin).get('total', 0))"
```

### 성공 확인 방법

- `sync_search_index.py` 가 오류 없이 종료.
- Meilisearch `/tasks` 에 `enqueued` 또는 `processing` 상태의 작업이 `0` 건입니다.

### 실패하면 할일

- `docker compose -f docker-compose.prod.yml logs meilisearch` 로 마스터 키(`MEILI_MASTER_KEY`) 주입 여부를 확인합니다.
- 네트워크 내 `meilisearch:7700` 도달 가능성을 확인합니다.

---

## 15단계: 무손실 확인

데이터 이관 전후 행 수와 체크섬이 일치하는지 5단계 검증으로 확인합니다(G1 데이터 무손실).

### 실행 명령

```bash
uv run python scripts/verify_migration.py
```

### 성공 확인 방법

- 5단계 검증 전부가 통과하고 종료 코드 `0`.

### 실패하면 할 일

- 원본 스냅샷과 복원 아카이브 체크섬을 대조한 뒤, 불일치하는 구성 요소만 다시 복원합니다.

---

## 16단계: 방화벽

애플리케이션 포트만 공개하고 데이터베이스·캐시·검색 포트는 공용망에서 차단합니다.

### 실행 명령

```bash
if command -v ufw >/dev/null 2>&1; then
  sudo ufw allow 80/tcp
  sudo ufw allow 443/tcp
  sudo ufw deny 3306/tcp   # MySQL
  sudo ufw deny 6379/tcp   # Redis
  sudo ufw deny 7700/tcp   # Meilisearch
  sudo ufw enable
fi
```

`ufw` 가 없는 환경(클라우드 인스턴스 등)에는 동등한 보안 그룹 규칙을 적용합니다.

### 성공 확인 방법

- `sudo ufw status numbered` 로 80/443만 허용, 3306/6379/7700은 거부되었는지 확인.
- `ufw` 가 없으면 클라우드 콘솔의 보안 그룹 설정을 캡처해 보관.

### 실패하면 할 일

- 규칙을 재입력하고, 데이터베이스·캐시 포트가 공용망에 열려 있지 않은지 다시 확인합니다.

---

## 17단계: 백업 첫 실행 확인

운영 서버에서 첫 통합 백업이 정상적으로 생성되는지 확인합니다.

### 실행 명령

```bash
# 개발 머신
uv run python scripts/backup_recovery.py backup --execute

# 운영 서버(backup 스테이지 안에서 실행)
docker compose -f docker-compose.prod.yml --env-file .env.prod exec backup \
  python3 scripts/backup_recovery.py backup --execute

# 생성된 최신 스냅샷 무결성 검증
uv run python scripts/backup_recovery.py verify --snapshot-dir <최신 스냅샷 경로>
```

### 성공 확인 방법

- `backup --execute` 가 스냅샷을 생성하고 종료 코드 `0`.
- `backup_manifest.json` 의 `partial_backup: false`, `recovery_trusted: true`.
- `verify` 가 아카이브 무결성을 통과.

### 실패하면 할 일

- 자산 경로(`data/model_files`, `chroma_db`)와 읽기 권한을 확인한 뒤 `backup`을 다시 실행합니다.
- 디스크 여유가 `BACKUP_DISK_MIN_FREE_GB` 미만이면 공간을 확보합니다.

---

## 18단계: 되돌리기(rollback)

문제가 발생하면 직전 정상 상태로 되돌립니다.

### 앱 이미지 되돌리기

7단계에서 기록한 직전 릴리스 태그로 서비스만 교체합니다:

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod \
  up -d --force-recreate app worker
```

이미지를 직전 태그로 고치려면 `docker-compose.prod.yml`의 `image:` 또는 `.env.prod`의 이미지 태그를 수정한 뒤 위 명령을 다시 실행합니다.

### DB·파일 되돌리기

직전 정상 스냅샷에서 복원합니다:

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod exec backup \
  python3 scripts/backup_recovery.py restore \
  --snapshot-dir <직전 정상 스냅샷 경로> --execute --confirm
```

### 성공 확인 방법

- 헬스 엔드포인트가 정상을 반환.
- `scripts/verify_migration.py` (make migrate-verify) 전 단계 통과.

### 실패하면 할 일

- 이전 스냅샷 계열로 계속 회귀시키고, 그래도 해결되지 않으면 인프라 팀에 에스컬레이션합니다.

---

## 운영 서버에서 적용하지 않는 항목

개발 머신의 `launchd` 자동화 3개 항목(수집 따라잡기, 백업 정산, 알림 재시도)은 운영 서버에 등록하지 않습니다. 개발 머신에 그대로 두며, 운영 서버에서는 본 문서의 Docker Compose 절차와 `scripts/backup_recovery.py`만 사용합니다.
