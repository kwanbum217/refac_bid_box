# main CI 실패 원인 분류와 macOS·날짜 의존 시험 대응 (2026-12-24)

> **작성일**: 2026-12-24
> **범위**: 2026-12-22 16:33Z 부터 2026-12-24 08:06Z 까지 `ci.yml` 실행
> **원천**: `gh run view <id> --log-failed`, `gh run view <id> --json jobs` 직접 조회
> **관련 문서**: [`docs/ops/ci_full_suite_shards.md`](../ops/ci_full_suite_shards.md), [`docs/ops/cross_platform_guide.md`](../ops/cross_platform_guide.md)

---

## 1. 실패 21회 원인 분류표

| 원인 | 횟수 | 실행 ID | 판정 근거 |
| --- | ---: | --- | --- |
| GitHub macOS 러너 장비 미배정 취소 | 16 | `51531235254`, `51524662046`, `51439556233`, `51384270272`, `51354497387`, `51346404441`, `51342425474`, `51337690076`, `51272045116`, `51261352211`, `51250014767`, `51248751181`, `51229290874`, `51149241912`, `51144679109`, `51112289404` | `Test (macos-latest, py3.11)` 만 `cancelled` 이고 실패한 시험 작업이 없습니다. 작업 주석은 `The job was not acquired by Runner of type hosted even after multiple attempts` 와 `Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times` 입니다. |
| 날짜에 기대는 시험 실패 | 1 | `51502434141` | `tests/test_core4_prospective_20261223.py::test_run_predict_isolates_single_bid_failure_and_cli_reports_partial_failure` 가 `assert 0 == 2` 로 실패했습니다(3.11 조각 `unit-3`, ubuntu 3.12, ubuntu 3.13). 같은 시각 같은 원인의 `51502434287` 은 중복 실행으로 한 건만 셉니다. |
| orca 커버리지 목록 누락 | 1 | `51374391474` | `902702cc` 가 추가한 게이트 13 시험 파일이 `ci.yml` 의 orca 커버리지 pytest 목록에 빠져 `orca_level1_gate` 커버리지가 `68.09 < 74` 로 실패했습니다. ubuntu 3.12, 3.13, 3.11 shard verify 의 `Run orca scripts individual coverage gate` 가 함께 실패했습니다. |
| 보안 검사(Bandit) 실패 | 1 | `51327120618` | `lint-and-validate` 의 `Run Bandit Security Scan` 이 `B105 hardcoded password string` 로 실패했습니다. 위치는 `scripts/eval_servc_core4_training_scope.py:854:12`, Severity Low Confidence Medium 입니다. |
| pytest 경고 예산 초과 | 2 | `51133561777`, `51126658778` | `pytest 경고 예산 검증` 이 `3 warnings, exceeding the budget of 0` 으로 실패했습니다. 각각 `15592 passed, 3 warnings` 와 `15577 passed, 3 warnings` 이었습니다. |
| **합계** | **21** | | |

### 1.1 재조회 메모

- 기준 구간에서 main 브랜치 `ci.yml` 실행은 60회, 그중 실패는 20회입니다(장비 미배정 16, 커버리지 목록 1, 보안 검사 1, 경고 예산 2). 여기에 같은 시각 날짜 의존 시험 실패를 낸 브랜치 푸시 실행 중 대표 1건을 더해 위 21회 표를 구성했습니다.
- `51502434287`(handoff 브랜치)은 `51502434141`(worker-kill-alert 브랜치)과 같은 시각 같은 `test_core4_prospective_20261223.py` 실패를 냈습니다.
- `51438633303`(retrain-peak 브랜치)은 macOS 장비 미배정 취소만 있고 시험 실패가 없었습니다.
- 조회 시점의 `ci.yml` 최신 main 실행 `51542078037` 은 macOS 작업이 장시간 대기한 뒤 전부 성공했습니다. 장비 배정 자체가 지연된다는 점이 취소 실패와 같은 원인입니다.

### 1.2 날짜 의존 시험이 막은 경로

`test_core4_prospective_20261223.py` 는 실패 시각을 고정하지 않아 2026-12-24 10:00 KST 가 지나자 `predicted_count` 가 기대 2 대신 0 이 되었습니다.
이후 `062f65d7` 이 해당 시험에 `kst_now` 고정을 넣었지만, 같은 형태의 날짜 기대 시험이 앞으로 다시 생기면
병합 전에 알아차려야 하므로 `.github/workflows/clock-forward-daily.yml` 이 매일 UTC 시계를 30일 앞당겨
전량 시험을 돌립니다.

### 1.3 로컬 Docker 검증 결과

2026-12-24 에 Ubuntu 24.04 컨테이너(Docker Desktop arm64 및 Rosetta x86_64, Python 3.11.18,
`uv sync --no-group lint`, 저장소와 분리된 `.git` 사본)에서 워크플로와 같은 절차를 실행했습니다.

- `faketime -m --exclude-monotonic -f '+30d'` 의 벽시계 이동은 `2592000`초(30일)였고 단조 시계는 보존됐습니다.
- 같은 py3.11 에서 `NO_FAKE_STAT` 없이 `os.utime`/`copy2` 로 고정한 mtime 을 쓰면 stat 결과가 `+2592000`초 이동해 대표 6개 파일 81개 시험 중 9건이 실패했습니다. `NO_FAKE_STAT=1` 에서는 고정 epoch(`1000000000`), 상대 mtime age(`3600`초), `os.utime`·`shutil.copy2` 가 모두 보존돼 81개 시험이 0건 실패했습니다.
- Python 3.11 standalone 의 `time.sleep` 은 `faketime` 아래에서 `OSError EINVAL` 을 내므로 venv site-packages 에 `.pth` 로 `select` 기반 shim 을 설치했습니다. `PYTHONPATH` 의 `sitecustomize.py` 방식은 하위 프로세스 `PYTHONPATH` 맨 앞에 자기 `sitecustomize` 를 끼우는 시험이 shim 을 가려 `tests/test_refresh_index_memory_20261224.py::test_cli_sigterm_handler_cleans_up_inflight_rebuild` 가 깨집니다. `.pth` 는 site 초기화 때 실행돼 가려지지 않습니다.
- `faketime -m`(README 의 pthread 동기화 `libfaketimeMT.so.1`)을 씁니다. 기본 `libfaketime.so.1` 은 시간 캐시 접근이 pthread 동기화되지 않는다고 README 가 경고합니다.
- 독립 `.git` 사본에서 3묶음으로 전량 시험을 실행했을 때 미래 시계(+30일, 2027-01-23)에서 실제로 실패한 날짜 의존 시험은 7건입니다.
  1. `tests/test_copilot_usage_wiring_20261201.py` 3건: 2026-12 기간으로 고정한 사용량과 현재 월(2027-01)이 달라져 월간 사용량이 리셋됩니다.
  2. `tests/test_copilot_credit_wiring_20261203.py` 3건: 같은 고정 기간 사용량 때문에 크레딧/이용권 소진 조건이 성립하지 않습니다.
  3. `tests/test_backend_rest_fixes.py::test_bid_ntce_dt_feeds_time_features`: 현재 월(1월)과 `2024-01-02` 의 월이 같아져 `month` 특징이 달라져야 한다는 가정이 깨집니다(1월에 재현).
- 같은 사본에서 로컬 컨테이너 한정 현상도 확인했습니다. `/.dockerenv` 가 있어 `test_meili_ranking_rules_20261124.py` 가 호스트 부하 측정을 거부했고(파일 제거 시 통과), `faketime` 아래 xdist worker 세그폴트 2건은 해당 시험을 단독 재실행하면 통과했습니다. 나머지 비-날짜 실패는 없었습니다.
- 기존 32건은 `.git` 메타데이터가 없는 사본에서 `NO_FAKE_STAT` 없이 돌린 기록입니다. 이번에 확인한 재현 가능한 실패는 `utime` 상호작용 9건과 미래 날짜 결함 7건으로 합계 16건이며, 나머지 16건은 독립 `.git` 사본에서 재현되지 않았습니다.
- 날짜 전진 작업은 종료 코드 1을 그대로 드러내 미래 깨짐을 알리는 신호로 쓰며 `continue-on-error` 로 숨기지 않습니다.

### 1.4 이번 변경으로 막은 지점

- macOS 시험을 `.github/workflows/macos-daily.yml` 로 옮겨 장비 미배정 취소가 main 병합 조건 CI 실패로 이어지지 않게 했습니다.
- `scripts/ci_main_status_gate.py` 는 `failure` 실행에 실패 작업이 없고 취소 작업만 있으면 시험 실패로 세지 않고, 취소 작업 이름과 경과 시간을 출력합니다. 실패 작업이 하나라도 있거나 `gh run view` 조회·해석이 실패하면 계속 병합을 막습니다.
- orca 커버리지 목록은 `ci.yml`, `windows-daily.yml`, `macos-daily.yml` 의 목록이 서로 같은지, 목록의 파일이 존재하는지, `tests/test_gate13_*.py` 가 모두 들어 있는지 로컬 전량 시험에서 확인합니다.
