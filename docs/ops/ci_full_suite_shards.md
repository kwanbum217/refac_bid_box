# 전량 시험 8조각 도구와 공식 CI 적용

> **작성일**: 2026-12-22
> **수정일**: 2026-12-24
> **상태**: 공식 `ci.yml` 적용 (ubuntu 3.11 전량 시험 조각화, ubuntu 3.12/3.13 전량 시험), Windows 시험은 `windows-daily.yml`, macOS·날짜 전진 시험은 각각 `macos-daily.yml`·`clock-forward-daily.yml` 하루 1회
> **워크플로**: [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml), [`windows-daily.yml`](../../.github/workflows/windows-daily.yml), [`macos-daily.yml`](../../.github/workflows/macos-daily.yml), [`clock-forward-daily.yml`](../../.github/workflows/clock-forward-daily.yml)
> **스크립트**: [`scripts/ci_shard_tests.py`](../../scripts/ci_shard_tests.py), [`scripts/orca_test_scope.py`](../../scripts/orca_test_scope.py)
> **가중치**: [`scripts/ci_shard_weights.json`](../../scripts/ci_shard_weights.json)
> **분류 목록**: [`config/orca_test_scope.json`](../../config/orca_test_scope.json)
> **회귀 시험**: [`tests/test_ci_shard_tests_20261222.py`](../../tests/test_ci_shard_tests_20261222.py),
> [`tests/test_ci_shards_official_20261222.py`](../../tests/test_ci_shards_official_20261222.py),
> [`tests/test_ci_macos_daily_20261224.py`](../../tests/test_ci_macos_daily_20261224.py),
> [`tests/test_orca_test_scope_20261222.py`](../../tests/test_orca_test_scope_20261222.py)

---

## 1. 목적과 현재 상태

main CI 의 Windows 작업은 전량 시험과 개별 재실행이 겹쳐 26분 가까이 걸렸고,
로컬 병합 게이트는 Mac 에서만 돌아 Windows 에서 자주 깨지는 `scripts/orca_*` 도구
시험이 병합 뒤에야 드러났습니다. 이제 공식 `.github/workflows/ci.yml` 이
`cross-platform-test` 의 ubuntu 3.11 전량 시험을 조각 matrix 로 나눠 빠르게
실행하고, 누락·중복 대조와 합산 커버리지 게이트까지 작업 브랜치 푸시마다 수행합니다.

2026-12-22 방침으로 Windows 시험은 병합 조건에서 뺐습니다. Windows 조각과 검증은
`.github/workflows/windows-daily.yml` 로 옮겨 하루 한 번 `schedule` 과
`workflow_dispatch` 로만 돌립니다(실패를 무시하는 `continue-on-error` 없음).
병합 전 Windows 회귀는 `windows-daily.yml` 의 브랜치 실행이나 로컬 전량 시험으로
확인합니다. 시험용으로 쓰던 `.github/workflows/full-suite-shards.yml` 은 공식 CI 로
옮긴 뒤 삭제했습니다. `scripts/ci_shard_tests.py` 는 두 가지 묶음을 지원합니다.

| 묶음 | 조각 | 대상 |
| --- | --- | --- |
| `full` (기본) | 8개 (`unit-0`~`unit-5`, `mysql`, `e2e`) | `pytest tests/ -m "not data_assets"` 전체 |
| `cross-platform` | 7개 (`unit-0`~`unit-5`, `mysql`) | `cross-platform-test` 와 같은 `-m "not data_assets and not e2e"` |

---

## 2. 트리거·권한·동시성

| 항목 | 값 |
| --- | --- |
| 트리거 | 임의 브랜치 `push` (`branches: ['**']`), `main` 대상 `pull_request` |
| 권한 | 기본 `permissions: contents: read` (쓰기 권한이 필요한 잡만 잡 단위로 부여) |
| 비밀값 | 사용하지 않음 (`secrets.` 참조 없음) |
| 동시성 | `concurrency.group: ci-${{ github.workflow }}-${{ github.ref }}` |
| 취소 규칙 | `cancel-in-progress: ${{ github.ref != 'refs/heads/main' }}` — 같은 브랜치의 이전 실행만 취소하고 main 실행은 취소하지 않음 |
| Windows | 별도 워크플로 `windows-daily.yml` 이 `schedule`(매일 00:00 KST, 15:00 UTC)과 `workflow_dispatch` 로만 실행. `ci.yml` 에는 Windows 행렬이 없음 |
| macOS | 별도 워크플로 `macos-daily.yml` 이 `schedule`(매일 01:00 KST, 16:00 UTC)과 `workflow_dispatch` 로만 실행. `ci.yml` 에는 `macos-latest` 행렬이 없음 |
| 날짜 전진 | 별도 워크플로 `clock-forward-daily.yml` 이 `schedule`(매일 03:30 KST, 18:30 UTC)과 `workflow_dispatch` 로만 실행. UTC 시계를 30일 앞당겨 전량 시험을 실행 |

외부 action 은 모두 커밋 해시로 고정합니다. `actions/download-artifact` 는 코디네이터
승인(2026-12-22)을 받아 `v4.3.0` 커밋 해시를 씁니다.

| action | 고정 커밋 해시 |
| --- | --- |
| `actions/checkout` | `fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09` (v5) |
| `actions/setup-python` | `a26af69be951a213d495a4c3e4e4022e16d87065` (v5) |
| `actions/setup-node` | `49933ea5288caeca8642d1e84afbd3f7d6820020` (v4) |
| `astral-sh/setup-uv` | `caf0cab7a618c569241d31dcd442f54681755d39` (v3) |
| `actions/upload-artifact` | `ea165f8d65b6e75b540449e92b4886f43607fa02` (v4) |
| `actions/download-artifact` | `d3f86a106a0bac45b974a628896c90dbdf5c8093` (v4.3.0) |

---

## 3. 조각 구성

### 3.1 공식 CI 의 cross-platform 조각

`cross-platform-test-shards` 작업이 `ubuntu-latest` × python 3.11 × 7개 조각(`unit-0`~`unit-5`, `mysql`)으로 돕니다. 각 조각은 `-n 0` 직렬로 실행하고
`scripts/ci_shard_tests.py` pytest plugin 으로 결과 JSON(`shard-result-<조각>.json`)을
남깁니다. 실행 명령은 기존 `cross-platform-test` 와 같은
`-m "not data_assets and not e2e"` 이며, `tests/e2e/` 파일은 계획 단계에서 제외합니다.
`mysql` 조각은 기존과 같이 `MYSQL_TEST_URL` 없이 해당 파일을 실행해 환경 의존 시험을
건너뜁니다.

- 단위 조각은 `scripts/ci_shard_tests.py plan --suite cross-platform` 이 파일 단위로
  결정적으로 균형 배분합니다. 무거운 순서로 정렬해 가장 적게 쌓인 조각에 넣고, 모든
  시험 파일은 정확히 한 조각에 들어갑니다.
- `tests/test_retrain_pipeline_e2e.py` 만 시험 단위(`파일::함수`)로 나눕니다.
  `ci_shard_weights.json` 의 `split_nodes` 는 `시험 노드 ID -> 초` 딕셔너리이며 로더가
  같은 형식을 기대합니다.
- 가중치가 없는 새 시험 파일은 가중치 중앙값으로 배분합니다.
- 계획 출력·요약·결과 JSON 은 `newline="\n"` 으로 써서 Windows 에서도 LF 바이트입니다
  (CRLF 로 쓰면 bash `mapfile` 이 파일 이름 끝에 CR 을 남깁니다).
- 각 조각은 `--cov=src --cov-report= --cov-fail-under=0` 으로 커버리지 데이터
  (`coverage/shard-<조각>.coverage`)를 남기고 `if: always()` 로 결과·커버리지 artifact 를
  올립니다. 조각별 커버리지 하한은 적용하지 않고 아래 합산 게이트에서 판정합니다.

### 3.2 유지되는 `cross-platform-test`

`ci.yml` 의 `cross-platform-test` 작업은 `ubuntu-latest`(3.12, 3.13)만 전량 실행하며
기존 `Run pytest (SQLite in-memory with coverage)`, `--cov-fail-under=80`, 파일별
커버리지 게이트를 유지합니다. ubuntu 3.11 전량 시험과 누락 대조는
`cross-platform-test-shards` 와 `cross-platform-test-verify` 가 담당하고,
`lint-and-validate`, `supply-chain`, `pytest-warning-budget`, `e2e-browser-test`,
`docker-build`, `mysql-ngram-integration`, `g1-schema-signature` 는 모두 병합 조건으로
남습니다.

### 3.3 `windows-daily.yml` 의 Windows 조각

`.github/workflows/windows-daily.yml` 이 Windows 조각
(`windows-test-shards`, `windows-latest` × python 3.11 × 7조각)과 검증
(`windows-test-verify`)을 매일 00:00 KST 와 수동 실행으로 돌립니다.
조각 계획·결과 JSON·누락 대조·합산 커버리지 80%·파일별 커버리지 게이트 명령은
`ci.yml` 과 같고, `continue-on-error` 로 실패를 무시하지 않습니다.

### 3.4 `macos-daily.yml` 과 `clock-forward-daily.yml`

`.github/workflows/macos-daily.yml` 은 기존 `ci.yml` 의 macOS 전량 시험 단계를
빠짐없이 옮긴 `cross-platform-test`(`macos-latest` × python 3.11) 작업입니다.
`brew install libomp` 단계, ubuntu 3.11 전량 시험과 같은 `Run pytest (SQLite
in-memory with coverage)`, `--cov-fail-under=80`, 파일별 커버리지 게이트를 그대로
가지며 `continue-on-error` 는 없습니다. macOS 장비 미배정으로 취소된 작업은 실패로
기록되지만 병합 조건은 아닙니다.

`.github/workflows/clock-forward-daily.yml` 은 ubuntu 러너에서 의존성을 설치한 뒤
apt 패키지 `faketime` 을 설치하고, `faketime -m --exclude-monotonic -f '+30d'` 로
UTC 벽시계만 30일 앞당겨 `uv run pytest tests/ -q -m 'not data_assets'
--ignore=tests/e2e` 전량 시험을 실행합니다. 단조 시계는 `--exclude-monotonic` 과
`FAKETIME_DONT_FAKE_MONOTONIC=1` 로 바꾸지 않습니다. Ubuntu 24.04 의 libfaketime
0.9.10 은 파일 stat 계열에도 +30일을 적용해 `os.utime`/`shutil.copy2` 로 고정한
mtime 시험이 날짜 결함 없이 실패하므로 `NO_FAKE_STAT=1` 로 파일 시각 가짜 처리만
끄고 벽시계 이동은 유지합니다. 또한 단조 시계를 보존해도
`clock_nanosleep(TIMER_ABSTIME)` 에서 음수 시각을 넘겨 Python `time.sleep` 을
`EINVAL` 로 실패시키므로, 워크플로가 상대 대기 `select` 로 `time.sleep` 만 우회하는
shim 을 `RUNNER_TEMP` 에 만들고 venv site-packages 의 `.pth` 로 불러옵니다.
`PYTHONPATH` 의 `sitecustomize.py` 는 시험이 하위 프로세스 `PYTHONPATH` 맨 앞에 자기
`sitecustomize` 를 끼우면 가려지므로 쓰지 않습니다. `-m` 은 README 가 pthread 동기화를
위해 제공하는 `libfaketimeMT.so.1` 을 선택합니다. 새 Python 라이브러리는 추가하지
않습니다. `Verify clock shift and monotonic clock` 단계가 벽시계 이동, 실제 단조 경과,
고정 mtime/`copy2`/상대 age 보존을 함께 검증합니다.

로컬 Docker 검증(2026-12-24, Ubuntu 24.04 arm64·Rosetta x86_64, Python 3.11.18, 독립
`.git` 사본)에서 `NO_FAKE_STAT=1` 로 대표 6개 파일 81개 시험의 utime 실패 9건이 0건이
됐고, 전량 시험을 미래 시계로 돌려 7건의 실제 날짜 결함(고정 2026-12 기간 사용량 시험
6건과 1월에 깨지는 `month` 특징 시험 1건)을 분류했습니다. 세부 결과와 기존 32건 분류는
`docs/analysis/ci_failure_causes_20261224.md` 1.3절에 기록했습니다. 날짜 전진 작업은
이 실패를 숨기지 않고 미래 깨짐 신호로 보고합니다.

macOS 일일 시험과 날짜 전진 시험은 **자동 재시도하지 않습니다.** GitHub Actions 는
"러너를 배정받지 못해 취소된 작업"만 골라 같은 워크플로 안에서 재실행하는 공식
기능을 제공하지 않습니다. `gh run rerun --failed` 는 시험 실패 작업까지 함께
재실행하므로 "시험 실패는 재시도하지 않는다"는 요구와 충돌해 넣지 않았습니다.
수동으로는 `gh run rerun <id> --job <macos-job-id>` 처럼 작업을 지정할 수 있습니다.

### 3.5 `full` 8조각 계획

| 조각 | 실행 내용 | 비고 |
| --- | --- | --- |
| `unit-0` ~ `unit-5` | 가중치 균형 배분된 시험 파일 | 6개 조각, 각 조각 `-n 0` 직렬 |
| `mysql` | `MYSQL_TEST_URL` 스키마 통과가 확인된 7개 파일 | `MYSQL_SHARD_FILES` 허용 목록 |
| `e2e` | `tests/e2e/` 시험 파일 전체 | 공식 CI 에서는 별도 `e2e-browser-test` 가 담당 |

`full` 묶음은 시험 도구의 기본값으로 남아 있고, 로컬 계획 확인과 회귀 시험에서 씁니다.
`tests/test_rag_parallel_aggregates.py` 는 `ngram_mysql_init.sql` 에 없는 열을 요구해
`mysql` 허용 목록에서 빠져 있고 환경변수 없는 단위 조각에서 건너뜁니다.

---

## 4. 누락·중복 대조와 커버리지 합산

`cross-platform-test-verify`(`ci.yml`)와 `windows-test-verify`(`windows-daily.yml`)
작업이 각각 `needs` 와 `if: always()` 로 실행됩니다.

1. 해당 플랫폼의 `shard-result-<플랫폼>-*` artifact 를 모두 내려받습니다.
2. `uv run pytest tests/ -q -m "not data_assets and not e2e" --collect-only` 로 전체
   시험 ID 를 수집합니다.
3. `scripts/ci_shard_tests.py verify --shard-ids unit-0 ... mysql` 이 결과와 전체 목록을
   대조합니다. 결과 파일이 없거나 `complete != true`, 빠진 시험, 중복 실행, 목록 밖
   시험이 하나라도 있으면 작업이 실패합니다.
4. `shard-coverage-<플랫폼>-*` artifact 를 `coverage/.coverage.<조각>` 로 모아
   `coverage combine coverage` 후 `coverage report --fail-under=80 --show-missing` 으로
   기존과 같은 총 커버리지 80% 기준을 검사합니다.
5. 기존 파일별 커버리지 게이트(`Run G1 scripts individual coverage gate`,
   `Run orca scripts individual coverage gate`, `Run history registry scripts coverage gate`)를
   `cross-platform-test` 와 같은 명령·같은 하한으로 실행합니다. Linux 성능 게이트는
   `ci.yml` 의 같은 조건(`runner.os == 'Linux'`)으로 유지합니다.

런타임에 쓰는 조각 계획 출력 파일은 항상 LF 바이트여야 합니다. 2026-12-22 Windows
실행(51079608014)에서 CRLF 때문에 `mapfile` 이 남긴 CR 로 조각 7개가 모두
`file or directory not found` 로 실패한 뒤 `scripts/ci_shard_tests.py` 가
`newline="\n"` 으로 쓰도록 고쳤고, 바이트 단위 회귀 시험이 이를 고정합니다.

---

## 5. 병합 조건과 Windows·macOS 시험

**병합 게이트의 정본은 로컬 전량 시험(`scripts/premerge_full_suite_gate.py`)입니다.**
Windows 에서 자주 깨지는 `scripts/orca_*` 도구 시험
(`tests/test_orca_merge_chain.py`, `tests/test_merge_chain_merge_tree_suite_20261221.py`,
`tests/test_orca_auto_merge_20261221.py`, `tests/test_orca_process_tree_20261222.py`,
`tests/test_full_suite_parallel_20261221.py` 등)은 병합 전 로컬 전량 시험과
`windows-daily.yml` 실행으로 잡습니다.

- `ci.yml`(ubuntu 조각, 누락 대조, 커버리지 기준)은 작업 브랜치 푸시마다 병합 전에 돕니다.
- `windows-daily.yml`, `macos-daily.yml`, `clock-forward-daily.yml` 은 하루 한 번
  `schedule` 과 `workflow_dispatch` 로만 돌고 병합 조건이 아닙니다.
  `scripts/ci_main_status_gate.py` 의 `NON_GATING_WORKFLOWS` 와 설명에 세 워크플로를
  명시했고, 이 스크립트는 main 의 `ci.yml` 결과만 봅니다. 세 워크플로 실패로 기능 병합을
  막지 않습니다.
- `ci.yml` 의 main 실행이 `failure` 여도 실제 `failure` 작업이 없고 `cancelled` 작업만
  있으면 `scripts/ci_main_status_gate.py` 는 시험 실패로 세지 않고 통과하며, 통과 출력에
  취소 작업 이름과 마지막 성공 이후 시간을 밝힙니다. `failure` 작업이 하나라도 있거나
  실행 결과 조회(`gh run list`)로 CI 복구·24시간 경과를 확인했는데 `gh run view` 실패,
  JSON 해석 실패, 작업 목록이 비어 있으면 막습니다. `gh run list` 자체가 불가능한 오프라인
  판정은 기존처럼 통과합니다.
- Windows·macOS 회귀가 의심되면 브랜치를 지정해 각 일일 워크플로를 수동 실행하거나 로컬
  전량 시험으로 확인합니다.
- 로컬 전량 시험은 조율 도구 시험만 골라 빼고 실행할 수 있으며, 자세한 조건과 기록 구분은
  10장을 따릅니다. GitHub CI 의 ubuntu 조각은 계속 전량 시험을 실행합니다.

---

## 6. GitHub 전량 시험 증거 수용 경로(기본 꺼짐)

`scripts/premerge_full_suite_gate.py` 에 로컬 전량 시험 증거 대신 GitHub 조각 CI 결과를
받아들이는 경로를 준비했습니다.

| 항목 | 값 |
| --- | --- |
| 환경변수 | `PREMERGE_GITHUB_FULL_SUITE_EVIDENCE` |
| 기본값 | 꺼짐. 꺼져 있으면 기존 동작과 호출 명령이 완전히 같습니다 |
| 켠 경우 | 병합 대상 커밋 SHA 로 `ci.yml` 실행을 찾아 아래를 모두 만족할 때만 통과 |
| 현재 브랜치 연결 | 없음. `scripts/orca_merge_chain.py` 연결도 하지 않음. 켜는 것은 사용자 승인 뒤 별도 과업 |

켜면 다음을 검증하고, 하나라도 어긋나면 거부합니다.

- 시험한 커밋(`gh run list --workflow ci.yml --commit <SHA>`)의 tree 가 병합 결과
  tree(`git write-tree`)와 같음
- 최신 실행이 `completed` 이고 `conclusion == success`
- ubuntu 조각 job 7개와 누락 대조 job(`Test shard verify (ubuntu-latest, py3.11)`)이
  모두 존재하고 각각 `completed`·`success`. Windows 조각은 병합 조건에서 빠졌으므로
  필수 job 목록에 포함하지 않습니다.
- 조회 실패, 진행 중, 일부 성공, 필수 job 누락은 모두 거부

병합 결과 tree 를 그대로 시험하는 흐름은 코디네이터가 병합 결과 커밋을 임시 브랜치
(`ci-merge/<이름>` 등)로 푸시해 조각 CI 를 돌리고, 증거 조회는 커밋 SHA 로 실행을
찾아 tree 일치를 확인하는 형태입니다. 이 경로는 기본 꺼짐이며, 병합 증거의 정본은
로컬 전량 시험입니다.

---

## 7. 전량 시험 슬롯 우선순위와 메모리 대기

`scripts/full_suite_slot.py` 는 로컬 전량 시험을 시작할 때 프로세스 우선순위를
낮추고(nice), 가용 메모리 여유가 기준 미만이면 사유를 출력하고 시작을 미룹니다.
대기 상한(`FULL_SUITE_SLOT_TIMEOUT_SECONDS`, 기본 1500초)을 넘기면
`FullSuiteSlotTimeout` 을 올려 pytest 가 0 이 아닌 코드로 끝납니다. 메모리 기준은
`FULL_SUITE_SLOT_MIN_AVAILABLE_MEMORY_BYTES`(기본 512MiB, 0 이면 검사 끔)로 조정합니다.
Windows 와 CI(`CI`/`GITHUB_ACTIONS` 환경)에서는 nice·메모리 대기를 적용하지 않습니다.

---

## 8. 로컬 확인 명령

```sh
# 전체 배분 계획 확인 (full 8조각 / cross-platform 7조각)
uv run python scripts/ci_shard_tests.py plan-json
uv run python scripts/ci_shard_tests.py plan-json --suite cross-platform

# 한 조각 대상 목록 생성
uv run python scripts/ci_shard_tests.py plan --suite cross-platform --shard unit-0 --output shard-targets.txt

# 조각 결과 대조
uv run python scripts/ci_shard_tests.py verify \
  --collection-file collected-tests.txt \
  --results-dir shard-results \
  --shard-ids unit-0 unit-1 unit-2 unit-3 unit-4 unit-5 mysql \
  --summary-file shard-summary.md

# 관련 회귀 시험
uv run pytest tests/test_ci_shard_tests_20261222.py tests/test_ci_shards_official_20261222.py \
  tests/test_ci_macos_daily_20261224.py tests/test_full_suite_slot_20261222.py \
  tests/test_premerge_full_suite_gate.py -q
```

---

## 9. 한계와 확인 사항

- 각 조각은 결과 파일 하나를 정확히 한 프로세스가 쓰도록 `-n 0` 직렬로 실행합니다.
- 조각별 커버리지 기준은 적용하지 않으며, 기존 80% 총 커버리지와 파일별 게이트는
  합산·검증 작업에서 지금과 같은 기준으로 판정합니다.
- GitHub 증거 수용 경로는 설계와 부정 시험만 준비되어 있고 기본 꺼짐입니다. 실제 활성화는
  브랜치 병합과 조각 CI 통과 뒤 별도 과업으로 진행합니다.
- Windows·macOS 시험과 날짜 전진 시험은 각각 하루 1회 일일 워크플로이므로 작업 브랜치
  푸시 CI 의 병합 조건이 아닙니다. 병합 전 판정은 로컬 전량 시험이 정본입니다.
- GitHub Actions 의 공식 기능만으로 "장비 미배정 취소 작업만" 재시도하는 방법은 없어
  넣지 않았습니다(3.4절).
- orca 커버리지 게이트 목록 누락은 `tests/test_ci_macos_daily_20261224.py` 가
  `ci.yml`·`windows-daily.yml`·`macos-daily.yml` 목록이 같은지, 목록의 시험 파일이
  존재하는지, `tests/test_gate13_*.py` 가 모두 들어 있는지 로컬 전량 시험에서 검사합니다.
  모든 시험 파일을 모듈 import 여부로 자동 분류하는 규칙은 기존 시험 다수가 커버리지
  목록 밖에서 같은 모듈을 간접 호출해 오탐이 커지고 연결 근거가 불확실하므로 넣지
  않았습니다. 새 게이트 시험을 목록에 넣을 때는 파일명 규칙이나 명시 목록을 함께
  갱신해야 합니다.
- 실제 소요 시간과 누락 여부는 브랜치를 푸시한 뒤 Actions 실행 시간과 verify 작업 요약으로
  판단합니다.

---

## 10. 로컬 병합 전 조율 도구 시험 분리

`scripts/premerge_full_suite_gate.py --record` 는 병합 전 로컬 전량 시험에서 AI 워커 조율 도구
시험만 빼고 실행할 수 있습니다. 판정은 `scripts/orca_test_scope.py` 가 단일 책임지고,
제외 대상은 저장소에 추적되는 `config/orca_test_scope.json` 의 `excluded_tests` 명시 목록만
사용합니다. 새 시험 파일은 목록에 없으므로 기본으로 전량 시험에 포함되며, 목록이 없거나
손상되거나 판단이 애매하면 전량 시험으로 되돌아갑니다(fail-closed).

목록에는 `scripts/orca_*.py`, `scripts/premerge_*.py` 같은 조율 도구만 호출하거나 import 하는
시험만 올립니다. `src/` 를 import 하거나 서비스 스크립트를 시험하는 파일은 넣지 않습니다.

### 10.1 전량 실행 조건

다음 중 하나라도 해당하면 조율 도구 시험까지 전부 실행합니다.

- 병합 결과 diff 에 조율 도구(`scripts/orca_*.py`, `scripts/premerge_*.py`), 그 제외 시험,
  `config/orca_test_scope.json`, `pyproject.toml`, `tests/conftest.py`, `.orca/`, `.agents/`
  변경이 있습니다.
- 병합 결과의 변경 파일을 확인할 수 없습니다.
- `main` 이력의 tree 에 최근 24시간 안에 조율 도구 시험까지 포함한 전량 통과 검증 기록이
  없습니다. 검증 기록은 `.cache/verification_records` 의 서명·tree 검증을 그대로 쓰고,
  `exit_code` 가 0 이 아닌 실패 기록은 인정하지 않습니다.
- 묶음 병합 계획의 단계별 diff 중 하나라도 위 조율 도구 경로를 바꿉니다.

### 10.2 축소 실행 기록의 구분

축소 실행은 기본 명령 `uv run pytest tests/ -q -m not data_assets` 에 정확히 분류 목록만큼의
`--ignore=tests/...py` 를 붙여 실행하고, 증거·검증 기록의 `command` 문자열이 전량 통과 기록과
다르게 남습니다. 증거에는 `scope: "reduced"`, `excluded_tests`, `excluded_test_count`,
`scope_reason` 이 함께 남고, 실행 전에 제외한 시험 수와 사유를 출력합니다. 기록 재사용,
묶음 병합, 증거 검증은 이 축소 기록을 전량 통과로 보지 않고, 축소 증거를 검증할 때도
변경 파일·24시간 전량 기록 조건을 다시 확인합니다.

### 10.3 로컬 확인

```sh
uv run pytest tests/test_orca_test_scope_20261222.py tests/test_premerge_full_suite_gate.py -q
python3 scripts/premerge_full_suite_gate.py --record
```
