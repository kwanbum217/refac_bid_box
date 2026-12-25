# 운영 배포 절차 (신규 리눅스 서버 · 데이터 이관 · 되돌리기)

> **작성일**: 2026-12-25
> **상태**: 필수
> **관련 문서**: [`docs/ops/production_compose_runbook.md`](production_compose_runbook.md), [`docs/ops/backup_recovery_runbook.md`](backup_recovery_runbook.md), [`docs/ops/backup_least_privilege.md`](backup_least_privilege.md), [`docs/ops/production_rollout_checklist_20260916.md`](production_rollout_checklist_20260916.md), [`docs/ops/text_store.md`](text_store.md)
> **측정 근거**: 이 문서의 용량과 메모리는 2026-12-25 개발 서버(macOS, Docker)에서 잰 값이다. 리눅스 서버에서 잰 값이 아니며 원본 기록은 저장소에 없다. 배포한 뒤 `docker system df -v`와 `docker stats --no-stream`으로 다시 잰다
> **대상**: 처음 보는 사람이 새 리눅스 서버에 서비스를 올리고, 기존 데이터를 이관하고, 필요하면 되돌릴 수 있게 쓴다.
> **규칙**: 이 문서의 모든 명령은 저장소에 실제로 존재하는 스크립트와 옵션만 사용한다. 비밀 값(비밀번호·API 키·웹훅 URL)은 서버 관리자만 알고, 문서·로그·이메일에 기록하지 않는다. `.env.prod`는 커밋하지 않는다(`.gitignore`의 `.env.*` 패턴이 차단).
> **4대 핵심 업종 우선**: 파견·경비·위생관리·유료직업소개 공고 수집·예측 대상. 그 밖 업종은 `industry_scope` 게이트 후 사용자 승인을 받는다.

---

## 전제

- 새 리눅스 서버(x86_64 또는 arm64/aarch64)에 Docker Engine, Docker Compose 플러그인, `git`, `uv`, `python3`이 설치되어 있다.
- 작업 디렉터리는 저장소 루트(`refac_bid_box` 클론 경로)다.
- 아래의 모든 운영 명령은 같은 앞부분을 쓴다. 셸을 새로 열 때마다 함수를 다시 정의한다. `--env-file`을 빠뜨리면 필수 변수 오류로 실패한다.

```bash
dcp() { docker compose -f docker-compose.prod.yml --env-file .env.prod "$@"; }
```

- 운영 DB·Redis·Meilisearch는 호스트에 포트를 열지 않는다. 그래서 `make migrate-up`, `uv run python scripts/verify_migration.py`처럼 **호스트에서 DB에 붙는 명령은 실패한다.** 앱·워커 이미지에 `alembic`, `migrations/`, `scripts/`, `mysql`이 들어 있으므로 컨테이너 안에서 실행한다.

---

## 사전 준비

### 1단계: 서버 사양 확인

개발 서버의 데이터는 MySQL 볼륨 약 52GB와 Meilisearch 인덱스 약 24GB를 합쳐 약 76GB다. 이미지와 빌드 캐시, 7세대 백업 스냅샷, OOM 여유를 더하면 새 서버 디스크는 **최소 100GB, 권장 200GB** 이상이 필요하다. 메모리는 앱, DB, 워커, Meilisearch, Redis를 합쳐 잴 때마다 약 7~7.5GiB였고(부하에 따라 달라진다) 관측 스택과 재학습 여유를 더해 **최소 16GB, 권장 32GB** 이상으로 잡았다.

```bash
python3 scripts/check_prod_env.py --resources-only --cpu x86_64,aarch64
```

- 성공: `구성 검사 통과: 문제 없음`, 종료 코드 0.
- `.env.prod`가 아직 없으면 `환경 파일이 없습니다(건너뜀)` 안내가 먼저 나오고 디스크·메모리·CPU만 점검한다.
- 디스크는 저장소가 있는 파티션만 본다. Docker 데이터 폴더(보통 `/var/lib/docker`)가 다른 파티션이면 `df -h /var/lib/docker`로 따로 확인한다. DB와 검색 색인은 그쪽에 쌓인다.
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
git checkout main   # 또는 배포할 릴리스 태그
```

이관 대상 데이터 목록(원본 장비에서 저장소 루트의 같은 경로로 복사):
- `data/`, `data/text_store`, `data/model_files`, `data/model_backups`, `data/model_metrics`, `data/attachments`, `data/feature_store`, `chroma_db`, `ml_registry`
- 컨테이너는 uid/gid 1000으로 실행된다. 복사한 뒤 소유자를 맞춘다: `sudo chown -R 1000:1000 data chroma_db ml_registry`. 소유자가 다르면 백업·재학습·복원이 권한 오류로 실패한다.
- `chroma_db`를 빈 폴더로 두면 챗봇 문서 검색이 동작하지 않는다. `app`은 이 폴더를 읽기 전용으로 연결하므로 파일을 만들 수 없다. 이때 준비 상태는 `degraded`이고 `chromadb` 항목이 `false`이다. 폴더를 복사하거나 `worker`가 색인을 만든 뒤 정상이 된다.
- 원본에 `data/text_store`나 `.cache/*/texts`가 있으면 [`docs/ops/text_store.md`](text_store.md)의 `scripts/migrate_text_caches.py` 이관 순서를 따른다.

### 4단계: 환경 파일 준비

```bash
cp .env.prod.example .env.prod
```

`.env.prod`의 **1. 필수** 항목 전체를 운영 서버의 실제 값으로 채운다(비워 두면 compose 기동 시 실패). `DATABASE_URL`, `REDIS_URL`, `MEILI_URL`은 Compose가 직접 만들므로 적지 않는다. 기존 데이터를 옮길 때 `BIZNO_ENCRYPTION_KEY`는 원본 서버와 같은 값이어야 이미 저장된 사업자번호를 읽을 수 있다. 파일 권한은 `chmod 600 .env.prod`로 제한한다.

**6. 화면과 계산 기능** 항목은 그대로 둔다. 지금 개발 서버와 같은 값이다. 지우면 compose 기본값인 꺼짐이 적용돼, 예를 들어 기준표를 판정한 공고가 수기심사로 막히고 4개 업종 전용 예측 모델이 쓰이지 않는다. **7. 자동 작업** 항목은 주석으로 적혀 있다. 운영에서 켤 작업을 정한 뒤 해당 줄의 `#`을 지운다. 개찰 결과 수집과 예측 모델 재학습은 켜지 않으면 돌지 않는다.

### 5단계: TLS 인증서 준비

`TLS_CERT_DIR`는 절대 경로나 `./`로 시작하는 경로로 적는다. `certs`처럼 적으면 Compose가 볼륨 이름으로 해석해 기동하지 않는다. 그 폴더 아래에 `fullchain.pem`과 `privkey.pem`을 둔다(`TLS_DOMAIN`과 일치). 인증서 발급 자체는 이 절차 범위 밖이다.

### 6단계: 알림 시크릿 파일 렌더링

```bash
uv run python scripts/render_alertmanager_secret.py --env-file .env.prod
```

`.env.prod`의 `ALERTMANAGER_SLACK_WEBHOOK_URL`과 `ALERTMANAGER_SLACK_WARNING_WEBHOOK_URL`을 읽어 `docker/secrets/alertmanager_slack_url`과 `docker/secrets/alertmanager_slack_warning_url`을 생성한다. `ALERTMANAGER_SLACK_WEBHOOK_URL`은 **반드시 채운다.** 비어 있으면 이 명령은 안내만 하고 성공으로 끝나지만 파일이 만들어지지 않아 7단계 점검에서 실패하고, Alertmanager도 정상으로 뜨지 않는다. `ALERTMANAGER_SLACK_WARNING_WEBHOOK_URL`은 비워 두면 앞의 주소를 함께 쓴다.

성공 확인: `ls -l docker/secrets`에 두 파일이 보인다. 비밀 파일 내용은 화면에 출력하거나 셸 이력에 남기지 않는다.

### 7단계: 구성 검사

```bash
dcp config -q
python3 scripts/check_prod_env.py --env-file .env.prod
uv run pytest tests/test_prod_compose_topology.py -q
python3 scripts/validate_agent_rules.py --quiet
```

- `config -q` 실패: `.env.prod` 필수 변수와 Compose 보간 오류를 먼저 수정한 뒤 다시 점검한다.
- `check_prod_env.py` 실패: 출력된 문제 목록을 모두 수정한 뒤 다시 점검한다(종료 코드 1).
- `test_prod_compose_topology.py` 실패: 운영 Compose 토폴로지(네트워크·환경변수 전달)를 고친다.
- `validate_agent_rules.py` 실패: 에이전트 규칙 위반을 수정한다.

---

## 배포

### 8단계: 되돌리기 태그 기록과 이미지 빌드

서비스별 이미지 이름은 추측하지 말고 확인한다.

```bash
dcp config --images | sort -u
```

**재배포일 때만** 빌드 **전에** 현재 이미지를 보관한다. 빌드 뒤에 붙이면 새 이미지가 직전 이미지로 기록된다. 첫 배포는 직전 이미지가 없으므로 건너뛴다.

```bash
PREV=before-$(date +%Y%m%d-%H%M)
for image in <app-이미지> <worker-이미지> <backup-이미지>; do
  docker tag "$image:latest" "$image:$PREV"
done
echo "$PREV"   # 18단계에서 쓰므로 배포 기록에 적는다
```

```bash
dcp build
```

성공 확인: `docker images`에 새 `latest`와 보관한 태그가 함께 보인다. 빌드가 실패하면 오류를 고치고 다시 빌드한다. 실행 중인 서비스는 13단계 전까지 이전 이미지로 계속 동작한다.

### 9단계: DB 기동

```bash
dcp up -d db
```

성공 확인: `dcp ps`에서 `db`가 `healthy`.

### 10단계: DB 준비(둘 중 하나만)

**분기 A. 데이터가 없는 새 서버(빈 DB)**

```bash
dcp run --rm --no-deps app python -m alembic upgrade head
dcp run --rm --no-deps app python -m alembic current
```

성공 확인: `current` 출력에 `(head)`가 붙는다. 2026-12-25에 빈 MySQL 8.0에서 실제로 실행해 끝까지 성공했고 표 50개가 생겼다. 개발 서버의 표는 67개인데, 차이는 옛 Django 관리용 표와 검증 작업용 표(`servc_inst_verify`)이며 서비스는 쓰지 않는다. 새 DB의 문자 정렬 기본값은 운영 compose가 `utf8mb4_unicode_ci`로 정한다. 이 값이 없으면 표 50개 가운데 16개가 다른 정렬로 만들어져 홈 화면 집계가 오류 1267로 실패한다. 빈 DB는 기존 데이터 건수를 확인하는 15단계를 통과할 수 없으므로 15단계를 건너뛴다.

**분기 B. 기존 데이터를 옮기는 서버(백업 복원)**

복원은 대상 DB를 덮어쓴다. 새 서버의 빈 볼륨이 아니면 담당자 확인 없이 진행하지 않는다.

`backup` 서비스로는 복원할 수 없다. DB 계정이 읽기 전용이고 `chroma_db`와 `ml_registry`도 읽기 전용으로 연결된다. 쓰기가 가능한 `worker` 서비스로 실행한다.

```bash
# 1) 스냅샷을 data/backups/snapshots/ 아래에 복사하고 소유자를 맞춘 뒤 무결성 확인
dcp run --rm --no-deps worker python3 scripts/backup_recovery.py verify \
  --snapshot-dir data/backups/snapshots/<스냅샷>

# 2) 덮어쓸 대상만 출력(쓰기 없음)
dcp run --rm --no-deps worker python3 scripts/backup_recovery.py restore \
  --snapshot-dir data/backups/snapshots/<스냅샷>

# 3) 앱이 DB를 쓰지 않게 멈춘 뒤 복원
dcp stop app worker backup
dcp run --rm --no-deps worker python3 scripts/backup_recovery.py restore \
  --snapshot-dir data/backups/snapshots/<스냅샷> --execute --confirm

# 4) 스키마 버전 확인, head 가 아니면 upgrade head 실행
dcp run --rm --no-deps app python -m alembic current
```

- **미검증**: 이 복원 명령은 권한과 연결 구성을 코드로 확인했을 뿐, 전체 데이터(약 52GB)로 실행해 보지 않았다. 본 이관 전에 새 서버에서 한 번 연습한다.
- `docker-compose.restore.yml`은 운영 구성과 함께 쓰지 않는다. InnoDB 버퍼를 6GB로 잡는데 운영 `db`의 메모리 상한은 4GB라 강제 종료될 수 있다.

**`alembic stamp`는 표를 만들지 않고 버전만 적는다.** 빈 DB에 쓰면 표가 없는데 최신으로 표시된다. Django 표만 있고 `alembic_version`이 없는 옛 DB는 `alembic stamp 0001_django_baseline` 다음에 `alembic upgrade head`를 실행한다. `make migrate-stamp`는 곧바로 head로 표시해 그사이 마이그레이션을 빠뜨리므로 쓰지 않는다.

### 11단계: 백업 계정 생성

`scripts/create_backup_db_user.sql`에는 자리표시자 비밀번호(`CHANGE_ME_BACKUP_PASSWORD`), 계정 이름(`bidbox_backup`), DB 이름(`procurement`)이 적혀 있다. 저장소 파일은 고치지 않고, 권한을 제한한 임시 사본에서 `.env.prod`의 `BACKUP_DB_PASSWORD`, `BACKUP_DB_USER`, `DB_NAME`과 같게 바꾼다.

```bash
umask 077
SQL_COPY=$(mktemp)
cp scripts/create_backup_db_user.sql "$SQL_COPY"
"${EDITOR:-vi}" "$SQL_COPY"   # 비밀번호·계정·DB 이름 수정
dcp exec -T db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot' < "$SQL_COPY"
rm -f "$SQL_COPY"
```

관리자 비밀번호는 `db` 컨테이너 안의 환경변수에서 읽으므로 명령줄과 셸 이력에 남지 않는다. 권한 확인:

```bash
dcp exec -T db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -e "SELECT user, host FROM mysql.user"'
```

최소 권한의 근거는 [`backup_least_privilege.md`](backup_least_privilege.md)를 따른다.

### 12단계: 모델 파일 이관과 서명

모델 파일을 이미 옮겼으면(3단계에서 `data/model_files`를 복사했거나 10단계 분기 B로 복원) 묶음은 필요 없다. 이 단계 끝의 **서명 명령만** 실행한다.

운영 환경은 `MODEL_MANIFEST_SIGNING_KEY`가 비어 있거나 모델 서명이 맞지 않으면 모델을 불러오지 않는다. 키는 `openssl rand -hex 32`로 만들어 `.env.prod`에만 둔다.

원본 장비에서 묶음을 만든다.

```bash
uv run python scripts/sync_model_files.py export --output dist/model_files_bundle.tar.gz
```

함께 만들어지는 `model_files_bundle.tar.gz`와 `model_files_bundle.tar.gz.sha256` **두 파일을 모두** 새 서버의 `data/` 아래로 복사한 뒤 확인하고 들여온다. `.sha256`이 없으면 확인 명령이 실패한다. 호스트에서 실행하면 `.env.prod`의 서명 키가 적용되지 않으므로 컨테이너에서 실행한다.

```bash
dcp run --rm --no-deps worker python3 scripts/sync_model_files.py verify --input data/model_files_bundle.tar.gz
dcp run --rm --no-deps worker python3 scripts/sync_model_files.py import --input data/model_files_bundle.tar.gz --force
```

저장소를 받으면 `data/model_files`에 설명 파일이 이미 들어 있어 `--force` 없이는 중단된다. `--force`는 묶음에 있는 파일을 같은 이름 위에 덮어쓴다. **이미 운영 중인 서버**에서는 실행하기 전에 `data/model_files`, `data/model_backups`, `data/model_metrics`를 다른 폴더에 복사해 둔다(셋 다 덮어쓰기 대상이다).

모델에 운영 키로 서명한다. 모든 서버에서 실행한다.

```bash
dcp run --rm --no-deps worker python3 scripts/write_model_manifests.py --model-files-dir data/model_files
```

성공 확인: 13단계 뒤 앱 로그에 모델 무결성 오류가 없고 예측 API가 503을 내지 않는다.

### 13단계: 전체 기동

```bash
dcp up -d
```

성공 확인: `dcp ps`에서 모든 서비스가 `healthy`(`starting` 후 `healthy`).

참고: 호스트에는 443만 게시되며(`proxy`만), 8000/7700/3306/6379는 호스트 포트가 없다. 기동 후 확인은 컨테이너 내부에서 하거나 `https://<TLS_DOMAIN>`로 수행한다(14단계 참조). 비밀 키와 웹훅 URL을 명령어나 화면에 남기지 않는다.

### 14단계: 검색 재색인(Meilisearch)

Meilisearch 색인은 백업 대상이 아니므로, 복원 후 MySQL 데이터에서 다시 만든다.

```bash
dcp exec app \
  env MEILI_TIMEOUT_SECONDS=30 python3 scripts/sync_search_index.py
```

완료 확인은 스크립트 종료가 아니라 미완료 작업이 0이 될 때까지:

```bash
dcp exec meilisearch sh -c \
  'curl -s -H "Authorization: Bearer $MEILI_MASTER_KEY" "http://localhost:7700/tasks?statuses=enqueued,processing&limit=1"'
```

`total`이 0이면 재색인 완료. `$MEILI_MASTER_KEY`는 컨테이너 환경변수에 이미 주입되어 있으므로 호스트 셸에서 `.env`를 다시 읽지 않으며, 키를 화면이나 셸 이력에 남기지 않는다.

### 15단계: 무손실 확인(데이터를 옮긴 서버만)

```bash
dcp run --rm --no-deps worker python3 scripts/verify_migration.py
```

여섯 가지(ML 가중치 체크섬, ChromaDB 컬렉션, DB 필수 테이블, DB 스키마 서명, 데이터 행 수 하한, 이관 기준선과의 행 수 대조)를 검증한다. 실패 시 복원 결과를 검토하고 다시 시도한다.

### 16단계: 방화벽

호스트는 443만 연다. `ufw`가 있으면 SSH를 먼저 허용한 뒤 443을 열고 3306/6379/7700은 거부한다(`ufw enable`은 SSH 허용 **후**에 실행). Docker가 게시하는 포트는 `ufw`를 우회할 수 있으므로, 보안 그룹·클라우드 방화벽과 함께 확인한다.

```bash
if command -v ufw >/dev/null 2>&1; then
  sudo ufw allow 22/tcp   # SSH 먼저(접속 끊김 방지). SSH 포트를 바꿨으면 그 번호를 쓴다
  sudo ufw allow 443/tcp
  sudo ufw deny 3306/tcp   # MySQL
  sudo ufw deny 6379/tcp   # Redis
  sudo ufw deny 7700/tcp   # Meilisearch
  sudo ufw enable
fi
```

확인: `sudo ufw status numbered`로 22와 443만 허용, 3306/6379/7700 거부. `ufw`가 없으면 클라우드 콘솔 보안 그룹 설정을 캡처해 보관한다. 80/tcp는 Compose가 게시하지 않으므로 허용 대상에서 뺀다.

### 17단계: 백업 첫 실행 확인

배포 직후 한 번만 즉시 백업을 만든다(운영 서버의 `backup` 컨테이너 안에서만 실행; 개발 머신의 `make backup`은 내부 전용 DB에 접속하지 못해 실패한다).

```bash
dcp exec backup python3 scripts/backup_recovery.py backup --execute
dcp exec backup python3 scripts/backup_recovery.py list
```

성공 확인: `data/backups/snapshots/snapshot_YYYYMMDD_HHMMSS/`에 `db_dump.sql.gz`, `chroma_db.tar.gz`, `models.tar.gz`, `backup_manifest.json`이 생성되고 `list` 출력에 `[정상]`으로 표시된다. 2026-12-25 시험에서 3.1GB `chroma_db`를 포함해 약 3분 30초 걸렸다(빈 DB 기준이며 실제 데이터가 있으면 더 걸린다).

### 18단계: 되돌리기(rollback)

**앱/워커/백업 이미지 되돌리기**: 8단계에서 적어 둔 태그(`$PREV`)를 `latest`로 되돌린 뒤 빌드 없이 다시 띄운다.

```bash
for image in <app-이미지> <worker-이미지> <backup-이미지>; do
  docker tag "$image:$PREV" "$image:latest"
done
dcp up -d --no-build --force-recreate app worker backup
```

새 배포에 DB 마이그레이션이 들어 있었다면 이전 코드가 새 스키마에서 동작하는지 먼저 확인한다.

**DB/파일 되돌리기**: 10단계 분기 B의 직전 스냅샷을 다시 복원한다. 복원 시점 이후에 생긴 DB 행과 파일은 사라지므로, 되돌리기 전 해당 데이터를 별도로 보관할지 결정한다.

성공 확인: 13~15단계와 동일하게 헬스체크와 `verify_migration.py`를 다시 통과해야 완료된다.

---

## 롤백 요약

| 대상 | 되돌리기 명령 | 주의 |
| --- | --- | --- |
| 앱/워커/백업 이미지 | 직전 태그 → `latest` + `up -d --no-build --force-recreate` | 8단계 태그 기록이 없으면 최초 배포는 이미지 되돌릴 대상이 없음 |
| DB/파일 | 직전 스냅샷 다시 복원(10단계 분기 B) | 복원 시점 이후 데이터는 소실 |
