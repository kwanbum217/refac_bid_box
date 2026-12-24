# 운영 배포 절차 (신규 리눅스 서버 · 데이터 이관 · 되돌리기)

> **작성일**: 2026-12-25
> **상태**: 필수
> **관련 문서**: [`docs/ops/production_compose_runbook.md`](production_compose_runbook.md), [`docs/ops/backup_recovery_runbook.md`](backup_recovery_runbook.md), [`docs/ops/backup_least_privilege.md`](backup_least_privilege.md), [`docs/ops/production_rollout_checklist_20260916.md`](production_rollout_checklist_20260916.md), [`docs/ops/text_store.md`](text_store.md)
> **감사 증거**: [리눅스 배포 감사 보고서](../../.orca/evidence/audit_linux/audit_linux_deploy_20261225.md)
> **대상**: 처음 보는 사람이 새 리눅스 서버에 서비스를 올리고, 기존 데이터를 이관하고, 필요하면 되돌릴 수 있게 쓴다.
> **규칙**: 이 문서의 모든 명령은 저장소에 실제로 존재하는 스크립트와 옵션만 사용한다. 비밀 값(비밀번호·API 키·웹훅 URL)은 서버 관리자만 알고, 문서·로그·이메일에 기록하지 않는다. `.env.prod`는 커밋하지 않는다(`.gitignore`의 `.env.*` 패턴이 차단).
> **4대 핵심 업종 우선**: 파견·경비·위생관리·유료직업소개 공고 수집·예측 대상. 그 밖 업종은 `industry_scope` 게이트 후 사용자 승인을 받는다.

---

## 전제

- 새 리눅스 서버(x86_64 또는 arm64/aarch64)에 Docker Engine, Docker Compose 플러그인, `git`, `uv`, `python3`이 설치되어 있다.
- 작업 디렉터리는 저장소 루트(`refac_bid_box` 클론 경로)다.

---

## 사전 준비

### 1단계: 서버 사양 확인(감사 보고서 측정값 기준)

감사 보고서 실측: MySQL 볼륨 약 52GB + Meilisearch 인덱스 약 24GB ≈ 76GB(named volume). 이미지와 빌드 캐시, 7세대 백업 스냅샷, OOM 여유를 더하면 새 서버 디스크는 **최소 100GB, 권장 200GB** 이상이 필요하다. 메모리는 앱+DB+워커+Meilisearch+Redis 실측 합계 약 6.9GiB에 관측 스택과 OOM 여유를 더해 **최소 16GB, 권장 32GB** 이상이다(앱 실측 4.13GiB 등 측정값과 관측 스택 추가분의 추정치를 구분한다).

```bash
python3 scripts/check_prod_env.py --resources-only --cpu x86_64,aarch64
```

- 성공: `구성 검사 통과: 문제 없음`, 종료 코드 0.
- `.env.prod`가 아직 없으면 `환경 파일이 없습니다(건너뜀): .env.prod` 한 줄만 출력하고 디스크·메모리·CPU 점검만 계속한다(환경 파일 점검은 건너뜀).
- 디스크/메모리가 기준에 미달하면 사양을 올린 뒤 다시 점검한다.

### 2단계: Docker Compose 확인

`command -v docker compose`는 클라이언트 존재만 확인하므로, 플러그인 동작 여부는 `docker compose version`으로 확인한다.

```bash
docker compose version
docker --version
git --version
uv --version
python3 --version
```

### 3단계: 저장소 체크아웃

운영에 쓸 브랜치 또는 릴리스 태그를 체크아웃한다(`main` 또는 배포할 릴리스 태그; 임의 작업 브랜치는 배포하지 않는다).

```bash
git fetch --tags
git checkout <메인-브랜치-또는-릴리스-태그>
```

이관 대상 데이터 목록(원본 장비에서 저장소 루트의 같은 경로로 복사):
- `data/`, `data/text_store`, `data/model_files`, `data/model_backups`, `data/model_metrics`, `data/attachments`, `data/feature_store`, `chroma_db`, `ml_registry`
- 원본에 `data/text_store`나 `.cache/*/texts`가 있으면 [`docs/ops/text_store.md`](text_store.md)의 `scripts/migrate_text_caches.py` 이관 순서를 따른다.

### 4단계: 환경 파일 준비

```bash
cp .env.prod.example .env.prod
```

`.env.prod`의 **1. 필수** 항목 전체를 운영 서버의 실제 값으로 채운다(비워 두면 compose 기동 시 실패). `DATABASE_URL`, `REDIS_URL`, `MEILI_URL`은 Compose가 서비스 간 연결로 직접 구성하므로 이 템플릿에 채울 필요 없다.

### 5단계: TLS 인증서 준비

`TLS_CERT_DIR` 아래에 `fullchain.pem`과 `privkey.pem`을 둔다(`TLS_DOMAIN`과 일치). 인증서 발급 자체는 이 절차 범위 밖이다.

### 6단계: 알림 시크릿 파일 렌더링

```bash
uv run python scripts/render_alertmanager_secret.py --env-file .env.prod
```

`.env.prod`의 `ALERTMANAGER_SLACK_WEBHOOK_URL`과 `ALERTMANAGER_SLACK_WARNING_WEBHOOK_URL`을 읽어 `docker/secrets/alertmanager_slack_url`과 `docker/secrets/alertmanager_slack_warning_url`을 생성한다. 사전 점검 도구는 웹훅 값 여부와 무관하게 두 파일이 존재하는지 점검한다. 비밀 파일 내용은 화면에 출력하거나 셸 이력에 남기지 않는다.

### 7단계: 구성 검사

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod config -q
python3 scripts/check_prod_env.py --env-file .env.prod
uv run pytest tests/test_prod_compose_topology.py -q
python3 scripts/validate_agent_rules.py --quiet
```

- `config -q` 실패: `.env.prod` 필수 변수와 Compose 보간 오류를 먼저 수정한 뒤 다시 점검한다.
- `check_prod_env.py` 실패: 출력된 문제 목록을 모두 수정한 뒤 다시 점검한다(종료 코드 1).
- `test_prod_compose_topology.py` 실패: 운영 Compose 토폴리(네트워크·환경변수 전달)를 고친다.
- `validate_agent_rules.py` 실패: 에이전트 규칙 위반을 수정한다.

---

## 배포

### 8단계: 이미지 빌드와 되돌리기 태그 기록

되돌릴 수 있도록 이미지 빌드 **직전**에 현재 운영 이미지를 직전 릴리스 태그로 기록한다. 최초 배포(이전 이미지 없음)는 이 태그 기록을 건너뛴다.

이미지 이름은 `docker compose -f docker-compose.prod.yml config`의 빌드 이미지 블록에서 서비스별로 확인한다(빌드 이미지는 기본적으로 `<프로젝트이름>-<서비스>`).

```bash
# 예: 이전 운영 이미지가 있을 때만 직전 릴리스 태그로 기록
docker tag <앱-이미지>:latest <앱-이미지>:<직전-릴리스-태그>
docker tag <워커-이미지>:latest <워커-이미지>:<직전-릴리스-태그>
docker tag <백업-이미지>:latest <백업-이미지>:<직전-릴리스-태그>
```

빌드:

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod build
```

성공 확인: `docker images`에 새 이미지와 직전 태그 이미지가 모두 표시되며, `docker compose config`의 이미지 이름과 대조된다.

실패 조치: Dockerfile 또는 빌드 컨텍스트 오류를 수정하고 다시 빌드한다. 이미지나 볼륨을 삭제하는 명령(`docker builder prune`, `docker volume rm` 등)은 데이터 손실 위험이 있어 이 문서에서 권장하지 않는다.

### 9단계: DB 기동

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d db
```

성공 확인: `docker compose -f docker-compose.prod.yml ps`에서 `db`가 `healthy`.

### 10단계: 백업 복원 또는 Alembic 스키마 적용(이관 분기)

새 서버 상태에 따라 한 가지 분기만 선택한다. 두 분기를 섞지 않는다.

**분기 A — 신규 서버(빈 DB 볼륨): 실제 스키마 경로**

```bash
make migrate-up   # alembic upgrade head
```

성공 확인: `make migrate-current`(`alembic current`)가 `head` 버전을 표시한다. 이미 Django로 구축된 DB에는 이 명령을 절대 쓰지 않는다(기존 DB에는 `migrate-stamp`를 쓴다).

**분기 B — 기존 데이터 이관: 백업 복원 + alembic current**

1. `docker compose -f docker-compose.prod.yml -f docker-compose.restore.yml config -q`로 복원 오버레이를 검증한다(개발용 `docker-compose.yml`은 섞지 않는다).
2. `docker compose -f docker-compose.prod.yml -f docker-compose.restore.yml up -d db`로 복원 전용 DB만 기동한다(백업 컨테이너는 아직 띄우지 않는다).
3. 스냅샷 무결성 검증:
   ```bash
   uv run python scripts/backup_recovery.py verify --snapshot-dir data/backups/snapshots/<스냅샷>
   ```
4. 복원 실행(비대화형이므로 `--confirm` 필수):
   ```bash
   docker compose -f docker-compose.prod.yml -f docker-compose.restore.yml run --rm backup \
     python3 scripts/backup_recovery.py restore \
     --snapshot-dir /backups/snapshots/<스냅샷> \
     --execute --confirm
   ```
   복원은 DB에 쓰기 권한이 필요한 고위험 작업이다. [`docs/ops/backup_least_privilege.md`](backup_least_privilege.md) 5.3 절에 따라 복원 전에 스키마 변경과 대량 INSERT 권한을 가진 계정으로 백업 컨테이너의 DB 접속 환경을 맞춘다(`BACKUP_DB_USER`는 덤프 전용 최소권한이므로 복원에는 부족하다).
5. `docker compose -f docker-compose.prod.yml -f docker-compose.restore.yml down`으로 복원 전용 DB를 내리고, 일반 운영 스택으로 원복한다.
6. `make migrate-current`(`alembic current`)가 `head` 버전을 표시하는지 확인한다.

**`alembic stamp`는 예외적으로만 사용한다**: 기존 Django DB에 스키마 테이블은 있으나 `alembic_version` 테이블만 없을 때만 `make migrate-stamp`(기준선 버전만 기록, DDL 미실행)를 쓴다. 검증하지 못한 항목(예: 데이터 행 수 보존)은 `unverified`로 기록하고 덮어쓰지 않는다.

두 분기 모두 15단계(`verify_migration.py`)로 무손실 검증을 완료해야 배포를 마무리한다.

### 11단계: 백업 계정 생성

운영 DB는 호스트 포트를 열지 않으므로, `db` 컨테이너 안에서 계정을 만든다([`docs/ops/backup_least_privilege.md`](backup_least_privilege.md)의 최소권한 SQL과 [`docs/ops/production_rollout_checklist_20260916.md`](production_rollout_checklist_20260916.md) 체크리스트를 따른다).

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod exec -T db \
  mysql -uroot -p"${MYSQL_ROOT_PASSWORD}" < scripts/create_backup_db_user.sql
```

비밀번호는 명령줄에 직접 쓰지 않고 컨테이너 환경변수를 읽어 쓴다(예: `MYSQL_PWD` 또는 `.env.prod`의 `BACKUP_DB_PASSWORD`). `SHOW GRANTS FOR 'bidbox_backup'@'%';`로 최소 권한(덤프에 필요한 읽기 중심 권한)을 확인한다.

### 12단계: 모델 파일 이관과 서명 키 적용

원본 장비의 `data/model_files`, `data/model_backups`, `data/model_metrics`, `ml_registry`를 이관한다([`scripts/sync_model_files.py`](../../scripts/sync_model_files.py)).

```bash
uv run python scripts/sync_model_files.py
```

운영 키로 매니페스트를 재봉인한다. `MODEL_MANIFEST_SIGNING_KEY`는 `.env.prod`의 필수 항목으로 채워야 한다(미설정 시 predictor가 모델 로드를 거부하고 503이 발생). 키는 `openssl rand -hex 32` 등으로 생성해 서버 관리자만 보관한다.

```bash
uv run python scripts/write_model_manifests.py --model-files-dir data/model_files
```

성공 확인: `data/model_files` 아래 `artifact_manifest.json`이 생성되고, 앱 기동 후 모델 로드 실패 로그가 없다.

### 13단계: 전체 기동

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d
```

성공 확인: `docker compose -f docker-compose.prod.yml ps`에서 모든 서비스가 `healthy`(`starting` 후 `healthy`).

참고: 호스트에는 443만 게시되며(`proxy`만), 8000/7700/3306/6379는 호스트 포트가 없다. 기동 후 확인은 컨테이너 내부에서 하거나 `https://<TLS_DOMAIN>`로 수행한다(14단계 참조). 비밀 키와 웹훅 URL을 명령어나 화면에 남기지 않는다.

### 14단계: 검색 재색인(Meilisearch)

Meilisearch 색인은 백업 대상이 아니므로, 복원 후 MySQL 데이터에서 다시 만든다.

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod exec app \
  env MEILI_TIMEOUT_SECONDS=30 python3 scripts/sync_search_index.py
```

완료 확인은 스크립트 종료가 아니라 미완료 작업이 0이 될 때까지:

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod exec meilisearch sh -c \
  'curl -s -H "Authorization: Bearer $MEILI_MASTER_KEY" "http://localhost:7700/tasks?statuses=enqueued,processing&limit=1"'
```

`total`이 0이면 재색인 완료. `$MEILI_MASTER_KEY`는 컨테이너 환경변수에 이미 주입되어 있으므로 호스트 셸에서 `.env`를 다시 읽지 않으며, 키를 화면이나 셸 이력에 남기지 않는다.

### 15단계: 무손실 확인

```bash
uv run python scripts/verify_migration.py
```

5단계(ML 가중치 체크섬, ChromaDB 컬렉션, DB 필수 테이블, DB 스키마 서명, 데이터 행 수 하한)를 전량 검증한다. 실패 시 복원 결과를 검토하고 다시 시도한다.

### 16단계: 방화벽

호스트는 443만 연다. `ufw`가 있으면 SSH를 먼저 허용한 뒤 443을 열고 3306/6379/7700은 거부한다(`ufw enable`은 SSH 허용 **후**에 실행). Docker가 게시하는 포트는 `ufw`를 우회할 수 있으므로, 보안 그룹·클라우드 방화벽과 함께 확인한다.

```bash
if command -v ufw >/dev/null 2>&1; then
  sudo ufw allow 22/tcp   # SSH 먼저(잠김 방지)
  sudo ufw allow 443/tcp
  sudo ufw deny 3306/tcp   # MySQL
  sudo ufw deny 6379/tcp   # Redis
  sudo ufw deny 7700/tcp   # Meilisearch
  sudo ufw enable
fi
```

확인: `sudo ufw status numbered`로 443만 허용, 3306/6379/7700 거부. `ufw`가 없으면 클라우드 콘솔 보안 그룹 설정을 캡처해 보관한다. 80/tcp는 Compose가 게시하지 않으므로 허용 대상에서 뺀다.

### 17단계: 백업 첫 실행 확인

배포 직후 한 번만 즉시 백업을 만든다(운영 서버의 `backup` 컨테이너 안에서만 실행; 개발 머신의 `make backup`은 내부 전용 DB에 접속하지 못해 실패한다).

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod exec backup \
  python3 scripts/backup_recovery.py backup --execute
```

성공 확인: `data/backups/snapshots/snapshot_YYYYMMDD_HHMMSS/`에 `db_dump.sql.gz`, `chroma_db.tar.gz`, `models.tar.gz`, `backup_manifest.json`이 생성되고 `make backup-list`에 표시된다.

### 18단계: 되돌리기(rollback)

**앱/워커/백업 이미지 되돌리기**: 8단계에서 기록한 직전 태그를 다시 `latest`로 덮어쓴 뒤, 빌드하지 않고 재기동한다.

```bash
docker tag <앱-이미지>:<직전-릴리스-태그> <앱-이미지>:latest
docker tag <워커-이미지>:<직전-릴리스-태그> <워커-이미지>:latest
docker tag <백업-이미지>:<직전-릴리스-태그> <백업-이미지>:latest
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --no-build --force-recreate app worker backup
```

**DB/파일 되돌리기**: 10단계 분기 B의 직전 스냅샷을 다시 복원한다. 복원 시점 이후에 생긴 DB 행과 파일은 사라지므로, 되돌리기 전 해당 데이터를 별도로 보관할지 결정한다.

성공 확인: 13~15단계와 동일하게 헬스체크와 `verify_migration.py`를 다시 통과해야 완료된다.

---

## 롤백 요약

| 대상 | 되돌리기 명령 | 주의 |
| --- | --- | --- |
| 앱/워커/백업 이미지 | 직전 태그 → `latest` + `up -d --no-build --force-recreate` | 8단계 태그 기록이 없으면 최초 배포는 이미지 되돌릴 대상이 없음 |
| DB/파일 | 직전 스냅샷 다시 복원(10단계 분기 B) | 복원 시점 이후 데이터는 소실 |
