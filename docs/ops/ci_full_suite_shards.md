# 전량 시험 GitHub Actions 8조각 시험 워크플로

> **작성일**: 2026-12-22
> **상태**: 시험용 (병합 게이트 미적용)
> **워크플로**: [`.github/workflows/full-suite-shards.yml`](../../.github/workflows/full-suite-shards.yml)
> **스크립트**: [`scripts/ci_shard_tests.py`](../../scripts/ci_shard_tests.py)
> **가중치**: [`scripts/ci_shard_weights.json`](../../scripts/ci_shard_weights.json)
> **회귀 시험**: [`tests/test_ci_shard_tests_20261222.py`](../../tests/test_ci_shard_tests_20261222.py)

---

## 1. 목적

이 Mac 에서 전량 시험을 없앨 수 있는지 판단하기 위한 시험용 워크플로입니다.
전량 시험을 GitHub Actions 에서 8개 조각으로 나눠 동시에 실행하고, 실행 시간과
로컬 전량 시험 대비 빠지거나 겹친 시험이 없는지를 측정합니다.

기존 `.github/workflows/ci.yml` 과 병합 게이트(`scripts/ci_main_status_gate.py`,
`scripts/premerge_full_suite_gate.py`)는 바꾸지 않습니다.

---

## 2. 트리거와 권한

| 항목 | 값 |
| --- | --- |
| 트리거 | `push` 의 `kwanbum217/ci-shard-trial-1222` 브랜치 하나만 |
| 권한 | `permissions: contents: read` (작업 단위 추가 권한 없음) |
| 비밀값 | 사용하지 않음 (`secrets.` 참조 없음) |
| 커버리지/개별 재실행 | 넣지 않음 |

외부 action 은 `ci.yml` 이 이미 쓰는 커밋 해시만 사용합니다. `actions/download-artifact`
는 `ci.yml` 에 없어 코디네이터 승인(2026-12-22)을 받아 `v4.3.0` 커밋 해시
`d3f86a106a0bac45b974a628896c90dbdf5c8093` 으로 고정했고 이 워크플로에서만 씁니다.

| action | 고정 커밋 해시 |
| --- | --- |
| `actions/checkout` | `fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09` (v5) |
| `actions/setup-python` | `a26af69be951a213d495a4c3e4e4022e16d87065` (v5) |
| `actions/setup-node` | `49933ea5288caeca8642d1e84afbd3f7d6820020` (v4) |
| `astral-sh/setup-uv` | `caf0cab7a618c569241d31dcd442f54681755d39` (v3) |
| `actions/upload-artifact` | `ea165f8d65b6e75b540449e92b4886f43607fa02` (v4) |
| `actions/download-artifact` | `d3f86a106a0bac45b974a628896c90dbdf5c8093` (v4.3.0) |

---

## 3. 8개 조각 구성

| 조각 | 실행 내용 | 비고 |
| --- | --- | --- |
| `unit-0` ~ `unit-5` | 가중치 균형 배분된 시험 파일 | 6개 조각, 각 조각 `-n 0` 직렬 |
| `mysql` | `MYSQL_TEST_URL` 스키마 통과가 확인된 7개 파일 | `ci.yml` `mysql-ngram-integration` 과 같은 MySQL 8 이미지·초기화 |
| `e2e` | `tests/e2e/` 시험 파일 전체 | Playwright Chromium + 프런트엔드 빌드 |

- 조각 수는 정확히 8개입니다(`SHARD_IDS`).
- 단위 조각은 `scripts/ci_shard_tests.py plan` 이 파일 단위로 결정적으로 배분합니다.
  무거운 순서(`-weight`, 대상 경로)로 정렬해 가장 적게 쌓인 조각에 넣고, 동률이면
  조각 ID 순서를 씁니다. 모든 시험 파일은 정확히 한 조각에 들어갑니다.
- `tests/test_retrain_pipeline_e2e.py` 만 시험 단위(`파일::함수`)로 나눕니다. 이 파일은
  CI 에서 한 파일이 2분을 넘습니다. 파일 안에 모듈 범위 픽스처가 없고 `isolated_db`
  같은 공용 픽스처는 함수 범위임을 확인했습니다(파일 자체는 고치지 않음).
- 가중치가 없는 새 시험 파일은 가중치 중앙값으로 배분합니다.
- MySQL·E2E 파일은 가중치 균형 대상이 아니라 각각 전용 조각으로 보냅니다.
- `mysql` 조각 파일은 `MYSQL_SHARD_FILES` 허용 목록으로 고정합니다. `mysql_integration`
  표지가 있어도 `MYSQL_TEST_URL` 초기 스키마에 필요한 열이 없어 실패하는
  `tests/test_rag_parallel_aggregates.py` 는 넣지 않고, 환경변수 없는 단위 조각에서
  건너뛰게 둡니다. 허용 목록에 없는 새 표지 파일도 단위 조각으로 보내 기본값을
  안전하게 유지합니다.
- 각 조각은 `CI_SHARD_RESULT_PATH` 로 결과 JSON 을 남기고, `if: always()` 로 artifact 에
  올립니다. 조각이 취소되거나 결과 파일이 없으면 artifact 가 없어집니다.

---

## 4. 가중치 출처와 갱신

`scripts/ci_shard_weights.json` 의 `weights` 값은 첫 CI 실행 실측값입니다.

| 출처 | 사용 방식 |
| --- | --- |
| GitHub Actions run `51007585936` 조각 artifact `file_durations` (2026-12-22, 읽기만) | 파일별 소요 시간(초)으로 `weights` 와 `split_nodes` 갱신 |
| `data_assets` 표지로 수집에서 제외된 파일 2건 | 이전 추정값 0.05초 유지 |

- `split_nodes` 에는 나눈 파일(`tests/test_retrain_pipeline_e2e.py`)의 21개 시험 단위
  실측값이 들어갑니다. 값이 없는 노드는 파일 가중치에서 알려진 노드 합을 뺀 나머지를
  균등 분배합니다.
- artifact 는 워크트리 안 `.orca/run51007585936/` 에 읽기 전용으로 내려받아
  `file_durations` 만 합산했습니다.
- 이 과업에서도 로컬 전량 시험은 돌리지 않았습니다(스왑 고갈 배경).

### 4.1 첫 실행 실측과 새 조각별 예상 시간

첫 CI 실행(`run 51007585936`) 실측입니다.

| 항목 | 실측 |
| --- | --- |
| 조각 최장 (e2e) | 3분 19초 (199초) |
| 단위 조각 최장 (unit-0) | 2분 58초 (178초) |
| 대기 포함 전체 | 6분 40초 (400초) |
| e2e pytest 세션 | 85.4초 |
| 단위 조각 pytest 세션 합 | 639.3초 (최장 unit-0 147.2초) |
| mysql pytest 세션 | 7.4초 (91 passed, 2 failed) |

실측 `file_durations` 로 가중치를 바꾼 새 계획의 조각별 예상 시간입니다.
가중치 합은 pytest 시험 실행 시간 기준이며, 작업 준비·의존성 설치·수집 시간은
첫 실행의 조각별 차이(단위 약 30초, e2e 약 114초)를 더해 추정했습니다.

| 조각 | 파일 수 | 가중치 합 (예상 pytest 초) | 첫 실행 실측 / 예상 작업 시간 |
| --- | --- | --- | --- |
| `unit-0` | 158 | 86.3 | 2분 58초 -> 약 2분 |
| `unit-1` | 160 | 86.3 | 약 2분 |
| `unit-2` | 162 | 86.3 | 약 2분 |
| `unit-3` | 162 | 86.3 | 약 2분 |
| `unit-4` | 159 | 86.3 | 약 2분 |
| `unit-5` | 164 | 86.3 | 약 2분 |
| `mysql` | 7 | 4.6 | 2건 실패 제거 후 약 30초 이내 추정 |
| `e2e` | 9 | 85.2 | 3분 19초 (준비 포함) |

- 단위 조각은 새 가중치로 86.3초씩 균등 배분되어 첫 실행의 83~147초 편차를 줄입니다.
- `tests/test_rag_parallel_aggregates.py` 는 mysql 조각에서 단위 조각으로 옮겨져
  환경변수 없이 건너뛰고, 요약의 건너뜀 목록과 사유에 드러납니다.
- 첫 실행에서 `verify` 는 매개변수 id 안의 백슬래시를 `/` 로 바꿔 비교해 정상 시험
  2,557건을 누락·초과로 잘못 보고했습니다. 이제 `normalize_node_id` 가 첫 `::` 앞의
  파일 경로만 정규화하고 시험 이름은 원문 그대로 양쪽에 적용합니다.

---

## 5. 누락·중복 대조

마지막 `verify-shards` 작업이 `needs` 와 `if: always()` 로 실행됩니다.

1. 각 조각 결과 artifact(`shard-result-<조각>.json`)를 모두 내려받습니다.
2. `uv run pytest tests/ -q -m "not data_assets" --collect-only -p no:cacheprovider` 로
   전체 시험 ID 를 한 번에 수집합니다.
3. `scripts/ci_shard_tests.py verify` 가 조각 결과의 시험 ID 와 전체 목록을 대조합니다.

다음 중 하나라도 있으면 작업이 실패합니다.

- 8개 조각 중 결과 파일이 없는 조각이 있음(취소·업로드 누락·조각 사라짐)
- 결과 파일이 `complete != true` 이거나 JSON 형식이 잘못됨
- 전체 목록에 있는 시험이 실행 결과에 빠짐
- 같은 시험이 두 조각 이상에서 실행됨(중복)
- 전체 목록에 없는 시험이 실행됨

요약(`shard-summary.md`)은 GitHub Step Summary 에도 남습니다. 조각별 통과·실패·건너뜀·오류
수, 건너뛴 시험 ID 와 사유, 오래 걸린 파일 상위 15개를 적습니다. 로컬에서는 통과하지만
CI 에서 건너뛴 시험은 이 건너뛴 시험 목록의 사유로 드러납니다.

`data_assets` 표지 시험은 로컬 정본(`-m "not data_assets"`)과 같은 기준으로 제외하며,
수집 목록과 조각 실행 모두 같은 `-m "not data_assets"` 를 씁니다.

---

## 6. MySQL·E2E 조각

- `mysql` 조각은 `ci.yml` 의 `mysql-ngram-integration` 과 같은 MySQL 8 이미지
  다이제스트, 서비스 환경변수, `tests/fixtures/ngram_mysql_init.sql` 초기화,
  `MYSQL_TEST_URL` 을 씁니다. `mysql_integration` 뿐 아니라 `mysql_real` 표지 시험도
  같은 MySQL 인스턴스에서 실행됩니다.
- `MYSQL_SHARD_FILES` 허용 목록은 첫 실행에서 실제로 통과한 7개 파일뿐입니다.
  `tests/test_rag_parallel_aggregates.py` 는 `ngram_mysql_init.sql` 에 없는
  `bid_results.sucsf_bid_rate` 열을 요구해 mysql 조각에서 실패했으므로, `main` 의
  기본 단위 시험과 같은 환경변수 없는 조건(단위 조각)에서 실행되어 건너뜁니다.
  시험 파일과 스키마 fixture 는 고치지 않았습니다.
- `e2e` 조각은 `ci.yml` 의 `e2e-browser-test` 와 같은 순서로 Playwright Chromium 설치,
  Node.js 22, `frontend` 의 `npm ci` + `npm run build` 를 수행한 뒤 `tests/e2e/` 의
  모든 파일을 실행합니다.
- 환경 준비가 어려워 건너뛴 시험은 숨기지 않고 요약의 건너뛴 시험 목록과 사유에
  남습니다.

---

## 7. 로컬 확인 명령

```sh
# 전체 배분 계획 확인
uv run python scripts/ci_shard_tests.py plan-json

# 한 조각 대상 목록 생성
uv run python scripts/ci_shard_tests.py plan --shard unit-0 --output shard-targets.txt

# 조각 결과 대조(예: 내려받은 결과 디렉터리)
uv run python scripts/ci_shard_tests.py verify \
  --collection-file collected-tests.txt \
  --results-dir shard-results \
  --summary-file shard-summary.md

# 관련 회귀 시험
uv run pytest tests/test_ci_shard_tests_20261222.py -q
```

---

## 8. 한계와 확인 사항

- 이 워크플로는 시험용이며 기존 `ci.yml` 의 필수 작업이나 병합 게이트에 연결하지 않습니다.
- 각 조각은 결과 파일 하나를 정확히 한 프로세스가 쓰도록 `-n 0` 직렬로 실행합니다.
- 실제 소요 시간과 로컬 전량 시험 대비 누락 여부는 코디네이터가 브랜치를 푸시한 뒤
  Actions 실행 시간과 `verify-shards` 요약으로 판단합니다.
