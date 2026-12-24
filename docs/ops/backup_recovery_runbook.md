# 운영 데이터 통합 백업 및 복원 런북 (Backup & Recovery Runbook)

> **작성일**: 2026-09-02
> **상태**: 필수 자산 실패 종료 및 부분 백업 표기 적용
> **관련 문서**: [`docs/context/CURRENT_STATE.md`](../context/CURRENT_STATE.md), [`docs/migration/db_migration_runbook.md`](../migration/db_migration_runbook.md)

---

## 1. 목적 및 단일 복구 단위 원칙

본 문서는 `refac_bid_box`의 **MySQL 운영 DB**, **ChromaDB 지식베이스**, **서빙 모델 및 MLOps 레지스트리**를 **단일 복구 단위(Unified Recovery Unit)**로 묶어 안전하게 백업하고 무손실로 복원하기 위한 표준 운영 절차서입니다.

### 1.1 단일 복구 단위 필요성

과거 운영 환경에서는 DB 덤프와 ChromaDB, 모델 가중치가 서로 다른 시점에 별개로 관리되어 다음과 같은 정합성 위험이 존재했습니다:
1. **DB와 ML 모델 시점 불일치**: DB의 학습 데이터와 서빙 중인 모델 가중치의 버전이 어긋나 복원 후 예측 편향 및 Train/Serve skew가 발생할 수 있습니다.
2. **DB와 ChromaDB 지식베이스 불일치**: 공고 데이터(MySQL)와 벡터 색인(ChromaDB `bidding_kb`)의 시점이 다르면 챗봇 RAG가 존재하지 않거나 삭제된 공고를 인용하는 검색 정합성 결함이 발생합니다.

따라서 모든 백업과 복원은 세 가지 요소를 하나의 스냅샷 디렉토리와 단일 매니페스트(`backup_manifest.json`)로 결박하여 처리합니다.

### 1.2 필수 자산과 실패 기본값

코드의 `scripts.backup_recovery_core.REQUIRED_BACKUP_ASSETS` 상수는
`database`, `chroma_db`, `models`를 필수 백업 자산으로 정의합니다. 파일 자산의
정본 경로는 다음과 같습니다.

| 자산 | 정본 경로 및 조건 | 누락 시 기본 동작 |
| --- | --- | --- |
| `database` | `db_dump.sql.gz`가 생성되고 0바이트가 아니어야 함 | 백업 실패 |
| `chroma_db` | `CHROMA_DB_PATH` 또는 `chroma_db/`에 0바이트가 아닌 파일이 있어야 함 | 백업 실패 |
| `models` | `data/model_files/`에 0바이트가 아닌 모델 파일이 있어야 함 | 백업 실패 |

`data/model_backups`, `data/model_metrics`, `ml_registry`는 존재하는 경우 모델
아카이브에 함께 수집하지만, 위의 정본 모델 파일을 대신하지 않습니다. 자산이
없거나 내용이 0바이트인 상태에서 `--allow-partial` 없이 실행하면
`BackupAssetError`가 발생하며 매니페스트를 작성하지 않습니다. 이 기본값은
복구할 수 없는 백업을 성공으로 기록하지 않기 위한 실패 종료(fail closed) 계약입니다.

개발 머신이나 CI에서 자산이 의도적으로 없는 경우에만 백업 명령의 유일한
허용 플래그인 `--allow-partial`을 사용합니다. 이 플래그를 사용하면 누락 자산을
매니페스트에 기록하고 `partial_backup: true`, `recovery_trusted: false`를 남깁니다.
부분 백업은 복원 및 복원 리허설의 성공 대상으로 사용할 수 없습니다.

---

## 2. 목표 복구 수준 (RPO / RTO)

운영 서비스의 복구 목표 수준(RPO, RTO)은 2026-09-06에 정식 확정되었으며, 일 1회 정기 백업 스케줄과 분기 1회 복원 드릴(restore drill)을 통해 이를 준수합니다 ([`docs/context/CURRENT_STATE.md`](../context/CURRENT_STATE.md)).

| 지표 | 정의 | 목표 기준선 (SLA) | 확정일 | 비고 및 근거 |
| --- | --- | --- | --- | --- |
| **RPO** (Recovery Point Objective) | 허용 가능한 최대 데이터 유실 시점 간격 | **24시간** | 2026-09-06 | 일 1회 정기 스냅샷 백업 스케줄(`backup_schedule_task`)로 충족 |
| **RTO** (Recovery Time Objective) | 장애 발생 시점부터 서비스 정상화까지 허용 시간 | **4시간** | 2026-09-06 | 덤프 다운로드, DB import, 파일 아카이브 해제, 사후 G1 무손실 검증 소요 시간 실측 기준선 충족 |

> **확정 근거**: `docs/context/CURRENT_STATE.md`의 `rpo_rto` 기계 사실에 근거하여 RPO 24시간, RTO 4시간이 확정되었습니다. 정기 백업 스케줄을 통해 RPO 24시간을 보장하고, 단일 복구 단위 기반 복원 파이프라인 및 분기 1회 복원 드릴(restore drill) 검증을 통해 RTO 4시간 이내의 안전한 서비스 정상화를 보장합니다.

정기 백업은 OS 크론이 아니라 `docker-compose.prod.yml`의 백업 전용 `backup`
서비스에서 돌아가는 Arq 워커의 `src/tasks/worker.py` `cron_jobs`에 등록된
`backup_schedule_task`가 담당합니다. `backup` 서비스는 `Dockerfile`의 `backup`
스테이지(mysql 클라이언트 포함)로 빌드하고 `BACKUP_SCHEDULE_ENABLED=true`로
백업 스케줄만 켜며, 나머지 스케줄 플래그는 전부 `false`로 둡니다. 백업 실행에
필요한 환경변수는 `DB_HOST=db`, `DB_PORT=3306`, `DB_USER`, `DB_PASSWORD`,
`DB_NAME`이며, 산출물이 컨테이너 밖에 남도록 `data`, `chroma_db`,
`ml_registry` 볼륨을 마운트합니다. 기존 `worker` 서비스는
`BACKUP_SCHEDULE_ENABLED=false`로 백업 역할을 맡지 않습니다.
정기 백업 스케줄(`BACKUP_SCHEDULE_ENABLED=true`)이 매일 1회 실행되어 RPO 24시간 목표를 충족합니다.

---

## 3. 백업 절차 (Backup Procedure)

백업 도구인 [`../../scripts/backup_recovery.py`](../../scripts/backup_recovery.py)는 **사전 점검(dry-run)이 기본값**이며, 실제 데이터 쓰기는 `--execute` 명시 플래그를 요구합니다.

절차는 실행 위치에 따라 둘로 나뉩니다. 운영은 `docker-compose.prod.yml`의 `backup` 서비스 컨테이너 안에서 실행하고, 개발 머신은 호스트에서 Make 타깃이나 스크립트를 직접 실행합니다. 운영 `db`는 `internal` 네트워크 전용이고 호스트 포트를 열지 않으므로, 호스트의 `DATABASE_URL=localhost`로 접속하는 명령은 운영에서 실패합니다.

### 3.1 사전 점검 (dry-run)

백업 대상 경로, DB 접속 설정, 아카이브 대상 디렉토리를 확인합니다:

```bash
# 개발 머신(호스트)
make backup-dry-run
# 또는 uv run python scripts/backup_recovery.py backup

# 운영 서버(backup 컨테이너 안)
docker compose -f docker-compose.prod.yml exec backup python3 scripts/backup_recovery.py backup
```

### 3.2 실제 백업 실행

#### 3.2.1 개발 머신

```bash
# Makefile 타깃 이용
make backup

# 또는 직접 실행
uv run python scripts/backup_recovery.py backup --execute

# 개발 머신 또는 CI에서 의도적으로 자산이 없는 경우에만 사용
uv run python scripts/backup_recovery.py backup --execute --allow-partial

# 특정 디렉토리에 스냅샷 저장 시
uv run python scripts/backup_recovery.py backup --execute --output-dir data/backups/snapshots/snapshot_custom
```

#### 3.2.2 운영 서버

정기 백업은 `backup` 서비스의 Arq 크론이 매일 03:00에 자동 수행합니다. 배포 직후나 복원 리허설 전에 즉시 1회 만들려면 백업 컨테이너 안에서 실행합니다. 호스트에서 `make backup`을 실행하면 `internal` 전용 DB에 접속하지 못합니다.

```bash
docker compose -f docker-compose.prod.yml exec backup \
  python3 scripts/backup_recovery.py backup --execute
```

기본 산출물 경로는 컨테이너 작업 디렉토리 기준 `data/backups/snapshots/`이며, `./data` 볼륨이 마운트되어 있어 호스트의 같은 경로에서 확인할 수 있습니다. `--output-dir`도 컨테이너 경로 기준입니다.

### 3.3 백업 스냅샷 산출물 구조

백업 완료 시 `data/backups/snapshots/snapshot_YYYYMMDD_HHMMSS/` 디렉토리에 다음 파일들이 생성됩니다:

| 파일명 | 대상 | 형식 | 내용 설명 |
| --- | --- | --- | --- |
| `db_dump.sql.gz` | MySQL 운영 DB | gzip 압축 SQL | `mysqldump` InnoDB 일관성 스냅샷 (`--single-transaction`) |
| `chroma_db.tar.gz` | ChromaDB | tar.gz 아카이브 | `chroma_db/` 디렉토리 전체 아카이브 |
| `models.tar.gz` | 모델 및 MLOps | tar.gz 아카이브 | `data/model_files`, `data/model_backups`, `data/model_metrics`, `ml_registry` |
| `backup_manifest.json` | 백업 매니페스트 | JSON | 생성 시각, Git HEAD, 필수 자산 상태, 컴포넌트별 크기/체크섬, DB 행 수 요약, 일관성 윈도우 |

### 3.4 백업 매니페스트 예시

```json
{
  "schema": "BACKUP_MANIFEST_V1",
  "created_at": "2026-09-02T15:30:00.000000+00:00",
  "head_commit": "5d8ad9760773d2a...",
  "partial_backup": false,
  "recovery_trusted": true,
  "required_assets": ["database", "chroma_db", "models"],
  "missing_assets": [],
  "row_count_status": "verified",
  "row_count_evidence": "verified",
  "consistency_window": {
    "db_dump_started_at": "2026-09-02T15:29:40.000000+00:00",
    "db_dump_finished_at": "2026-09-02T15:30:10.000000+00:00",
    "row_counts_queried_at": "2026-09-02T15:30:12.000000+00:00",
    "file_assets_collected_at": "2026-09-02T15:30:15.000000+00:00",
    "timing_note": "덤프 완료 후 별도 조회한 행 수는 쓰기 중인 DB 의 덤프 시점 행 수와 다를 수 있습니다."
  },
  "components": {
    "database": {
      "path": "db_dump.sql.gz",
      "size_bytes": 451238912,
      "sha256": "8d3e91146747b0a...",
      "row_counts": {
        "bid_announcements": 1839088,
        "bid_results": 3002254,
        "retrain_logs": 42
      },
      "row_count_status": "verified",
      "row_count_evidence": "verified",
      "timing_note": "덤프 완료 후 별도 조회한 행 수는 쓰기 중인 DB 의 덤프 시점 행 수와 다를 수 있습니다."
    },
    "chroma_db": {
      "path": "chroma_db.tar.gz",
      "size_bytes": 108520120,
      "sha256": "e3b0c44298fc1c1...",
      "status": "available",
      "source_path": "chroma_db"
    },
    "models": {
      "path": "models.tar.gz",
      "size_bytes": 84210984,
      "sha256": "a1b2c3d4e5f6071...",
      "source_paths": [
        "data/model_files",
        "data/model_backups",
        "data/model_metrics",
        "ml_registry"
      ]
    }
  }
}
```

부분 백업에서는 누락 자산 컴포넌트의 `path`, `size_bytes`, `sha256`가 각각
`null`로 기록되며 해당 아카이브를 생성하지 않습니다. 따라서 무결성 검증과
복원은 실패하고, 매니페스트의 `recovery_trusted: false` 표기가 유지됩니다.

매니페스트의 `consistency_window`는 동일 시점 스냅샷을 보장하는 값이 아닙니다.
DB 덤프 시작·종료 시각과 파일 자산 수집 시각을 기록하여 복원 시
DB와 파일 자산 사이에 발생할 수 있는 시점 차이를 판정할 수 있게 합니다.
`row_counts_queried_at`은 덤프 완료 후 행 수를 별도 조회한 시각입니다.

`row_count_status`는 `scripts/backup_recovery_core.py`의 `evaluate_row_counts`가
행 수 조회 결과를 평가하여 기록하는 값이며, 다음 세 가지 중 하나입니다.
`verified`는 모든 대상 테이블의 행 수가 정상 확인된 상태,
`table_query_failed`는 일부 테이블의 조회만 실패한 상태,
`connection_failed`는 DB 접속 실패 등으로 전체 조회가 실패한 상태입니다.
`verified`가 아닐 경우 매니페스트 최상위와 `components.database`에
`row_count_evidence: unverified`가 함께 기록되고 `recovery_trusted: false`가 되어
복원 및 복원 리허설의 성공 대상으로 사용할 수 없습니다.

### 3.5 스냅샷 무결성 검증 및 목록 조회

```bash
# 백업 스냅샷 목록 조회
make backup-list
# 또는 uv run python scripts/backup_recovery.py list

# 최신 또는 특정 스냅샷 무결성 검증 (SHA256 체크섬 대조)
uv run python scripts/backup_recovery.py verify --snapshot-dir data/backups/snapshots/snapshot_20260902_153000
```

---

## 4. 복원 절차 (Recovery Procedure)

복원은 기존 운영 데이터를 덮어쓰는 고위험 작업이므로, **덮어쓸 대상을 먼저 화면에 출력**하고 명시적 확인 없이는 절대 진행되지 않도록 안전장치가 내장되어 있습니다.

### 4.1 복원 전 사전 점검 (dry-run)

```bash
# 개발 머신(호스트): 최신 스냅샷 기준 점검
make restore-dry-run

# 개발 머신(호스트): 특정 스냅샷 지정 점검
uv run python scripts/backup_recovery.py restore --snapshot-dir data/backups/snapshots/snapshot_20260902_153000

# 운영 서버(worker 서비스): 덮어쓸 대상을 먼저 확인
docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm --no-deps worker \
  python3 scripts/backup_recovery.py restore --snapshot-dir data/backups/snapshots/snapshot_20260902_153000
```

### 4.2 실제 복원 실행

실제 복원을 수행하려면 `--execute`와 함께 `--confirm` 플래그(또는 대화형 터미널에서 `yes` 입력)를 지정해야 합니다. 운영 복원은 `db`가 `internal` 전용이므로 컨테이너 안에서 실행하며, 쓰기 권한이 있는 `worker` 서비스를 씁니다.

```bash
# 개발 머신(호스트): 특정 스냅샷으로 복원 실행
uv run python scripts/backup_recovery.py restore \
  --snapshot-dir data/backups/snapshots/snapshot_20260902_153000 \
  --execute \
  --confirm

# 운영 서버(worker 서비스): 비대화형이므로 --confirm 을 반드시 붙입니다
docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm --no-deps worker \
  python3 scripts/backup_recovery.py restore \
  --snapshot-dir data/backups/snapshots/snapshot_20260902_153000 \
  --execute \
  --confirm
```

복원은 덤프와 달리 대상 DB에 쓰기 권한이 필요합니다. `backup` 서비스의 계정은 덤프 전용 최소권한(`BACKUP_DB_USER`)이고 `chroma_db`·`ml_registry`도 읽기 전용이라 복원에 쓸 수 없습니다. 복원 전에 `app`, `worker`, `backup`을 멈추고, 전체 순서는 [`production_deployment.md`](production_deployment.md) 10단계 분기 B를 따릅니다.

### 4.3 복원 후 자동 무손실 검증

복원이 완료되면 스크립트는 기존 무손실 검증 도구인 [`../../scripts/verify_migration.py`](../../scripts/verify_migration.py)를 자동으로 호출하여 다음 5단계를 전량 검증합니다:
1. **[1/5] ML 가중치 4종 무결성**: SHA256 체크섬 대조
2. **[2/5] ChromaDB 컬렉션 무결성**: 컬렉션 존재 및 실제 클라이언트 질의 검증
3. **[3/5] DB 필수 테이블 존재**: 11개 핵심 테이블 연결 검증
4. **[4/5] DB 전 테이블 스키마 서명 정합성**: 컬럼명, 타입, nullable, PK, FK, 인덱스 일치 여부
5. **[5/5] 데이터 행 수 하한 검증**: 기준선 대비 데이터 보존율 검증

검증 실패 시 즉시 에러를 반환하고 복원 결과를 검토할 수 있도록 로그를 남깁니다.

### 4.3.1 Meilisearch 읽기 모델 재색인

Meilisearch 색인은 백업 대상이 아닙니다. Meilisearch 는 MySQL 에서 파생되는 공고·낙찰 목록 읽기 모델이므로, 복원 후 MySQL 데이터에서 다시 만들어야 합니다. 재색인이 끝나기 전에는 검색·목록 조회가 정상 결과를 내지 않습니다.

완료 판정은 스크립트 종료가 아니라 Meilisearch 의 미완료 작업이 0 이 되는 것입니다. 클라이언트 적재가 끝나 스크립트가 종료된 뒤에도 서버 색인은 계속 진행되므로, `enqueued`·`processing` 작업이 0 인지까지 확인합니다.

#### 4.3.1.1 개발 머신

개발 compose 는 Meilisearch 호스트 포트를 게시하므로 재색인은 앱 컨테이너에서, 완료 확인은 호스트에서 할 수 있습니다.

```bash
docker compose exec app env MEILI_TIMEOUT_SECONDS=30 python3 scripts/sync_search_index.py
```

`MEILI_MASTER_KEY` 는 `.env` 에만 있고 호스트 셸에는 기본으로 없으므로 저장소 루트에서 값을 먼저 읽어 오며, 읽은 값은 화면에 출력하거나 문서·셸 이력에 남기지 않습니다:

```bash
export MEILI_MASTER_KEY="$(grep '^MEILI_MASTER_KEY=' .env | cut -d= -f2-)"
```

```bash
curl -s -H "Authorization: Bearer $MEILI_MASTER_KEY" \
  "http://127.0.0.1:7700/tasks?statuses=enqueued,processing&limit=1"
```

응답의 `total` 이 0 이면 재색인이 완료된 것입니다.

#### 4.3.1.2 운영 서버

운영 `meilisearch` 는 호스트 포트를 열지 않습니다. 재색인과 완료 확인을 모두 `-f docker-compose.prod.yml` 컨테이너 안에서 실행합니다. 마스터 키는 두 컨테이너의 환경변수에 이미 주입되어 있으므로 호스트 셸에서 `.env` 를 다시 읽지 않습니다.

```bash
docker compose -f docker-compose.prod.yml exec app \
  env MEILI_TIMEOUT_SECONDS=30 python3 scripts/sync_search_index.py
```

```bash
docker compose -f docker-compose.prod.yml exec meilisearch sh -c \
  'curl -s -H "Authorization: Bearer $MEILI_MASTER_KEY" "http://localhost:7700/tasks?statuses=enqueued,processing&limit=1"'
```

응답의 `total` 이 0 이면 재색인이 완료된 것입니다.

#### 4.3.1.3 원본에서 사라진 색인 문서 정리

재색인은 upsert 만 하므로 원본에서 삭제된 행의 문서가 색인에 남습니다. 야간 건수 대조가 불일치(`diff` 양수)를 알리면 잔존 문서를 정리합니다. 삭제는 되돌리는 데 전체 재색인이 필요하므로 자동화하지 않으며, 아래 스크립트를 사람이 직접 실행합니다.

```bash
docker compose exec app python3 scripts/sync_search_index_deletions.py
docker compose exec app python3 scripts/sync_search_index_deletions.py --execute
```

기본은 dry-run 이며 후보 건수와 표본 20건만 출력합니다. 후보가 데이터셋 색인 건수의 1% 를 넘으면 아무것도 지우지 않고 종료 코드 2 로 끝납니다. 원본 데이터나 색인 상태를 먼저 확인하고, 의도한 규모일 때만 `--max-ratio 0.05` 처럼 상한을 명시 상향하십시오. 삭제 후 4.3.1.1 의 `/tasks` 로 반영을 확인하고 `python3 scripts/sync_search_index.py` 로 누락분을 다시 채웁니다.

전제: [`docs/ops/rpo_rto_policy.md`](rpo_rto_policy.md) 3장의 재색인 실측(2026-09-22 839.3초, 2026-09-25 951.2초)은 모두 `MEILI_TIMEOUT_SECONDS=30` 에서 측정한 값입니다. 기본값 5초로 전체 재색인이 배치 실패 없이 끝나는지는 확인하지 않았으므로, 복구에서는 반드시 30을 지정합니다.

### 4.4 복원 리허설 (Restore Drill)

과거 복원 리허설은 계획 검증과 체크섬 확인만 수행하고 실제 아카이브 해제나 DB import를 수행하지 않던 결함이 있었습니다. 2026-09-03 리팩토링을 통해 **실제로 아카이브를 풀고, 격리된 임시 DB에 import한 후, `scripts/verify_migration.py`를 재사용해 G1 무손실 검증까지 완결하는 실측 도구**로 고도화되었습니다.

#### 4.4.1 격리 안전 가드 (Isolation Guard)
1. **경로 격리 가드**:
   - 대상 디렉토리(`--target-dir`)는 필수이며 프로젝트 루트, 루트 상위/하위 경로, 현재 작업 디렉토리(cwd)를 절대 지정할 수 없습니다.
   - 비정상 경로(`.`, `..`, `/`)나 격리되지 않은 경로가 지정되면 작업을 시작하지 않고 거부합니다.
2. **DB 격리 가드**:
   - 리허설 대상 DB(`--db-name`, 기본값: `<운영DB>_restore_drill`)는 운영 DB와 이름이나 접속 대상(host/port)이 동일할 수 없습니다.
   - 운영 DB 침범 가능성이 감지되면 즉시 실패 종료(fail-closed)합니다.
3. **정리 안전 보장 (Cleanup Safety)**:
   - 리허설 성공 또는 실패 시 생성된 임시 DB(`DROP DATABASE`)와 임시 디렉토리는 자동으로 삭제 정리됩니다.
   - 정리 함수(`cleanup_drill_target_dir`, `drop_mysql_database`)에도 동일한 경로/DB 가드가 결박되어 운영 파일이나 DB가 삭제되는 사고를 원천 차단합니다.
   - 실패 원인 분석 등을 위해 산출물을 유지해야 할 때만 `--keep-artifacts` 플래그를 명시합니다.

#### 4.4.2 계측 및 RPO 산출 지표
- **단계별 소요 시간 측정**: 스냅샷 검증, 아카이브 해제, DB import, G1 검증, 정리 각각의 시작·종료 시각과 소요 시간(초)을 기록합니다.
- **G1 파일 검증 세부 구간 기록**: 파일 G1 보고서의 계측값(`step_timings`, `segments`)을 drill 보고서의 `g1_file_breakdown` 으로 옮겨, 해시한 파일의 저장소 상대 경로와 읽은 바이트, 파일·ChromaDB sqlite 집계·조회 구간별 소요 시간을 남깁니다. 계측값이 없는 구버전 보고서에는 필드를 만들지 않습니다.
- **RPO 관측값 산출**: 스냅샷 매니페스트의 일관성 윈도우(`consistency_window`: DB 덤프 완료 시각, 파일 수집 시각) 및 생성 시각과 리허설 시작 시각 간의 시차(초)를 정량 계산하여 기록합니다.
- **목표값 대조 및 실측 판정**: 확정된 목표 기준(RTO 4시간, RPO 24시간)과 비교하여 실측 소요 시간(`total_duration_seconds`) 및 일관성 윈도우 시차를 판정합니다. 도구 레벨에서는 실측 데이터를 JSON 보고서에 기록하며, 분기 복구 드릴 절차서의 합격 기준에 따라 코디네이터가 최종 합격 여부를 판정합니다.

호스트의 `mysql` 클라이언트가 서버 인증 플러그인과 맞지 않으면 `MYSQL_CLIENT_CONTAINER=$(docker inspect -f '{{.Name}}' $(docker compose ps -q db) | tr -d /)` 를 먼저 지정해 컨테이너 안의 클라이언트를 씁니다. 2026-09-25 리허설에서는 호스트 클라이언트(26.7)에 `mysql_native_password` 플러그인이 없어 실제로 이 지정이 필요했으며, 같은 안내가 [`docs/ops/restore_drill_procedure_20260911.md`](restore_drill_procedure_20260911.md) 3.2 절에도 있습니다.

```bash
# 기본 실행: 격리 디렉토리 및 격리 DB로 실제 복원 리허설 후 자동 정리
uv run python scripts/backup_recovery.py drill \
  --snapshot-dir data/backups/snapshots/snapshot_20260902_153000 \
  --target-dir /tmp/refac_bid_box_restore_drill \
  --report-path data/backups/restore_drill_report.json

# 커스텀 격리 DB 지정 및 조사용 산출물 보존 시
uv run python scripts/backup_recovery.py drill \
  --snapshot-dir data/backups/snapshots/snapshot_20260902_153000 \
  --target-dir /tmp/refac_bid_box_restore_drill \
  --db-name procurement_drill_manual \
  --keep-artifacts \
  --report-path data/backups/restore_drill_report.json
```

운영 데이터로 리허설하려면 격리 DB를 만들 수 있는 DB 접근이 필요하므로 drill 도 `backup` 컨테이너 안에서 실행합니다. `backup` 스테이지에는 `mysql` 클라이언트가 들어 있어 위 `MYSQL_CLIENT_CONTAINER` 우회가 필요 없습니다. `--target-dir`은 컨테이너 안의 빈 경로(예: `/tmp/refac_bid_box_restore_drill`)를 쓰고, 스냅샷과 보고서 경로는 마운트된 `data/` 아래를 씁니다.

```bash
docker compose -f docker-compose.prod.yml exec backup \
  python3 scripts/backup_recovery.py drill \
  --snapshot-dir data/backups/snapshots/snapshot_20260902_153000 \
  --target-dir /tmp/refac_bid_box_restore_drill \
  --report-path data/backups/restore_drill_report.json
```


### 4.5 보존 정책 및 디스크 관리 (Retention Policy & Disk Management)

스냅샷 디렉토리가 무제한 증식하여 디스크가 고갈되는 위험(R-08)을 방지하기 위해 개수 기준 보존 정책과 안전 삭제 메커니즘을 적용합니다.

#### 4.5.1 설정값이 강제하는 것과 강제하지 않는 것

| 설정 / 도구 | 동작 및 강제 범위 | 미강제 (예외 사항) |
| --- | --- | --- |
| **정기 백업 크론** (`backup_schedule_task`) | `BACKUP_SCHEDULE_ENABLED=true` 활성화 시, 백업 완료 후 `BACKUP_RETENTION_COUNT`(기본 7개)를 초과하는 오래된 스냅샷을 실제로 자동 삭제(`delete=True`)하여 **디스크상 최대 스냅샷 개수를 강제**합니다. | `BACKUP_SCHEDULE_ENABLED=false`(기본값)인 경우 정기 작업이 돌지 않으므로 디스크 상한이 강제되지 않습니다. |
| **수동 백업 CLI** (`make backup`) | 명령 실행 시 새로운 스냅샷을 1건 생성합니다. | 수동 백업 명령은 보존 정리를 자동 호출하지 않으므로 디스크 상한을 강제하지 않습니다. 수동 백업 후 필요 시 `prune`을 실행해야 합니다. |
| **수동 정리 CLI** (`prune`) | `scripts/backup_recovery.py prune --retain-count 7 --delete`로 명시적 플래그 지정 시 초과분을 즉시 삭제합니다. | `--delete` 플래그가 없으면 조회(dry-run)만 수행하며 실제 삭제를 강제하지 않습니다. |
| **디스크 여유 경보** (`BACKUP_DISK_MIN_FREE_GB`) | 백업 실행 전 스토리지 여유 디스크가 설정값(기본 5.0GB) 미만이면 기존 `src/tasks/notifier.py`를 통해 경보를 발송합니다. | 경보는 알림만 수행하며, 백업 작업을 강제로 차단하지는 않습니다. |

#### 4.5.2 다중 안전장치 (Fail-Closed Guard)

스냅샷 삭제는 비가역적 조작이므로 다음 안전장치가 충족될 때만 삭제를 진행합니다:
1. **최소 보존 수량 보장**: `retain_count`는 1 이상이어야 하며, 삭제 후에도 잔여 스냅샷이 최소 보존 개수 미만으로 떨어지는 경로를 원천 차단합니다.
2. **보존 대상 무결성 검증**: 보존할 최신 스냅샷들에 매니페스트가 존재하는 경우 `verify_snapshot`을 통해 손상 여부를 검증합니다. 보존 대상이 손상되어 있으면 삭제 판정 실패로 처리하고 **아무것도 삭제하지 않습니다(fail-closed)**.
3. **경로 격리 검증**: 삭제 대상이 스냅샷 디렉토리의 직계 하위인지 확인하며, 심볼릭 링크나 경로 이탈(`..` 등)은 삭제 대상에서 제외합니다.

```bash
# 수동 점검 (dry-run): 삭제 후보 목록만 출력
uv run python scripts/backup_recovery.py prune --retain-count 7

# 승인된 수동 삭제 실행
uv run python scripts/backup_recovery.py prune --retain-count 7 --delete
```

---

## 5. 보안 및 자격 증명 관리

1. **시크릿 평문 노출 금지**: 본 문서 및 코드 내에 실제 DB 비밀번호, API 키, 시크릿 키 문자열을 절대 기록하지 않습니다 ([`../../src/app/core/config.py`](../../src/app/core/config.py) 및 환경 변수 사용).
2. **안전한 프로세스 실행**: `mysqldump` 및 `mysql` 클라이언트 실행 시 `MYSQL_PWD` 환경 변수를 프로세스 격리 환경으로 전달하여 `ps` 명령 등 프로세스 목록에서 비밀번호가 노출되지 않도록 합니다.
3. **매니페스트 보호**: `backup_manifest.json`에는 파일 체크섬과 메타데이터만 기록되며, 자격 증명은 일절 포함되지 않습니다.

---

## 6. 후속 과업 (Future Work / Out of Scope)

본 작업 범위에서는 단일 복구 단위 도구와 표준 절차를 구현하였으며, 다음 항목은 외부 인프라 연동이 필요하여 미결 상태로 남깁니다. 이 런북의 구현 범위에는 포함하지 않습니다:

1. **백업 아카이브 암호화 미결**:
   - GPG 대칭키 또는 비대칭키(AES-256) 암호화 레이어와 키 관리 방식을 결정해야 합니다.
   - 사내 KMS(Key Management Service) 또는 HashiCorp Vault 연동 여부를 결정해야 합니다.
2. **오프사이트 원격 사본 보관 미결**:
   - AWS S3, Google Cloud Storage 등 보관 위치와 자동 복제 방식을 결정해야 합니다.
   - 불변(WORM) 스토리지 잠금 및 보관 기간 정책을 결정해야 합니다.

---

## 7. 운영 점검 체크리스트

- [ ] 개발 머신은 `make backup-dry-run`, 운영 서버는 `docker compose -f docker-compose.prod.yml exec backup python3 scripts/backup_recovery.py backup`으로 백업 대상 경로 및 설정 사전 점검
- [ ] 개발 머신은 `make backup`, 운영 서버는 `docker compose -f docker-compose.prod.yml exec backup python3 scripts/backup_recovery.py backup --execute`로 통합 백업 스냅샷 정상 생성 확인
- [ ] 실행 환경에서 ChromaDB와 `data/model_files` 필수 자산이 존재하고 0바이트가 아닌지 확인
- [ ] `backup_manifest.json` 내 `partial_backup: false`, `recovery_trusted: true` 확인
- [ ] `backup_manifest.json` 내 컴포넌트 체크섬, DB 행 수, `consistency_window` 기록 확인
- [ ] `make backup-verify`로 생성된 스냅샷 아카이브 무결성 검증 (운영은 `docker compose -f docker-compose.prod.yml exec backup python3 scripts/backup_recovery.py verify --snapshot-dir <스냅샷 경로>`)
- [ ] 복원 모의 훈련 시 `restore-dry-run`으로 덮어쓸 대상 목록 확인 (운영은 `docker compose -f docker-compose.prod.yml exec backup python3 scripts/backup_recovery.py restore --snapshot-dir <스냅샷 경로>`)
- [ ] 복원 완료 후 `scripts/verify_migration.py` 5단계 검증 전량 통과 확인
- [ ] 복원 후 4.3.1절 재색인을 `MEILI_TIMEOUT_SECONDS=30` 으로 실행하고 `/tasks` 의 enqueued·processing 이 0 인지 확인

## 8. 운영 배포 단계와의 연계

새 서버에 올리거나 이전 버전으로 되돌릴 때의 순서는 [`production_deployment.md`](production_deployment.md)를 따릅니다.

- **운영 복원은 `worker` 서비스로 실행합니다.** `backup` 서비스는 DB 계정이 읽기 전용이고 `chroma_db`·`ml_registry`도 읽기 전용으로 연결되어 복원할 수 없습니다. 명령은 배포 절차 10단계 분기 B에 있습니다.
- **배포 뒤 첫 백업**은 배포 절차 17단계에서 만들고 `verify`로 무결성을 확인합니다.
