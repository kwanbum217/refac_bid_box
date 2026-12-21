# 전량 시험 xdist 병렬 기본화와 병렬 격리 수정 (2026-12-21)

> **작성일**: 2026-12-21
> **대상 명령**: `uv run pytest tests/ -q -m "not data_assets"` (`scripts/premerge_full_suite_gate.py:33` `CANONICAL_FULL_SUITE_CMD`)
> **수정 파일**: `tests/conftest.py`, `tests/test_predict_gc_mode.py`, `tests/test_attachment_fetch_extract_20261201.py`, `tests/test_full_suite_parallel_20261221.py`
> **결론**: 정본 명령 문자열을 유지한 채 `tests/conftest.py` 의 `pytest_configure` 에서 수집 대상 테스트 파일이 4개 이상이고 `-n` 을 명시하지 않은 실행에 xdist 병렬과 `--dist loadfile` 을 기본 적용했습니다. 기본 워커 수는 `min(코어 수, 4)` 로 상한을 두고 환경변수 `PYTEST_XDIST_WORKERS` 로 조정할 수 있습니다. 병렬에서 드러난 비결정적 수집 ID 와 모듈 캐시 오염을 격리로 고쳐 전량 시험을 3회 연속 통과시켰고, 상한 적용 후 벽시계는 직렬 681초에서 164.80~171.63초로 줄었습니다.

---

## 1. 원인

### 1.1 직렬 기본값

- `pyproject.toml` 의 `addopts` 에는 `--dist loadfile` 만 있고 워커 수 기본값이 없어, 정본 명령이 xdist 없이 1개 프로세스로 돌았습니다.
- 12-21 14코어 환경 직렬 전량 시험 실측은 681초였습니다.

### 1.2 병렬 수집 불일치: 현재 시각이 박힌 zip 바이트가 시험 ID 가 됨

- `tests/test_attachment_fetch_extract_20261201.py` 의 파라미터 목록이 수집 시점에 `_build_zip(...)` 을 호출했습니다.
- `zipfile.ZipFile.writestr(name, payload)` 은 기본 `ZipInfo.date_time` 을 현재 로컬 시각으로 채워, worker 마다 2초 경계가 다르면 parametrize ID 의 zip 바이트가 달라졌습니다.
- 실제로 `gw7` 과 `gw10~gw13` 사이에서 `PK\x03\x04...` ID 가 `\x00'd` 와 `\x00(d` 로 갈려 xdist 가 `Different tests were collected between gw7 and gw13` 로 수집 단계에서 중단했습니다.

### 1.3 모듈 캐시 오염: predictor 재임포트가 패키지 속성과 어긋남

- `tests/test_predict_gc_mode.py` 의 autouse fixture 가 `sys.modules.pop("src.ml.predictor", None)` 만 수행해 `src.ml` 패키지 속성이 이전 모듈 객체를 계속 가리켰습니다.
- 같은 worker 에서 다음 파일 `tests/test_accuracy_measure_20261122.py` 가 실행되면 dotted-path `monkeypatch.setattr("src.ml.predictor.SingletonPredictor", ...)` 는 `src.ml` 패키지의 낡은 모듈을 패치하고, `measure()` 내부 `from src.ml.predictor import SingletonPredictor` 는 `sys.modules` 에 새로 만든 모듈을 가져와 가짜 예측기가 적용되지 않았습니다. 그 결과 `RuntimeError: 예측이 한 건도 성공하지 않았습니다` 로 실패했습니다.
- 파일 단독 실행과 파일 순서가 다른 조합에서는 통과해, 병렬 worker 파일 배치에 따라 간헐적으로만 드러났습니다.

---

## 2. 수정

### 2.1 xdist 기본값 (`tests/conftest.py`)

- `pytest_configure` 에서 `-n` 이 명시되지 않아 `config.option.numprocesses is None` 이고, xdist worker 자신(`config.workerinput` 존재)이 아니며, 인자로 지정한 대상의 `test_*.py` 파일 수가 4개 이상일 때만 `pytest_xdist_auto_num_workers` 훅(없으면 `os.cpu_count()`)으로 워커 수를 정해 `config.option.numprocesses` 와 `config.option.tx` 를 채웠습니다.
- 워커 수는 `min(자동 계산값, 상한)` 으로 제한합니다. 기본 상한은 4 이고, 환경변수 `PYTEST_XDIST_WORKERS` 에 양의 정수를 주면 그 값이 상한이 됩니다. 이 Mac 에서 워크트리 3개와 병합 게이트가 전량 시험을 동시에 돌 때 `-n auto`(14) 를 각자 쓰면 12-21 실측으로 load 46, 스왑 19.8/21.5G 고갈이 났기 때문입니다. 상한 4 는 14코어에서 3개 작업이 동시에 돌아도 12 worker 로 코어를 넘지 않게 합니다.
- 병렬 실행 시 분배는 기존처럼 `config.option.dist = "loadfile"` 로 강제합니다.
- `-n 0` / `-n 2` 같은 명시값은 건드리지 않으며, 단일 파일(`tests/test_x.py`)이나 노드 ID 는 파일 수가 1로 세어져 직렬로 남습니다. 정본 명령과 `pyproject.toml`, `scripts/premerge_full_suite_gate.py` 는 변경하지 않았습니다.
- 새 회귀 시험 `tests/test_full_suite_parallel_20261221.py` 는 기본 병렬 상한(4), 환경변수 조정, 단일 파일 직렬 유지, 명시 `-n` 존중, 실제 하위 pytest 가 worker 2개로 도는지를 검증합니다. 수정 전 기준 코드에서 상한·환경변수 단언이 실패하는 것을 확인한 뒤 수정했습니다.

### 2.2 수집 ID 고정 (`tests/test_attachment_fetch_extract_20261201.py`)

- `_build_zip` 이 `ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))` 로 고정 시각을 사용하도록 바꿨습니다.
- `test_unsupported_formats_are_classified` 파라미터에 명시 `ids=["docx-zip", "xlsx-zip", "plain-zip", "unknown"]` 를 붙여 수집 ID 를 결정적으로 만들었습니다.
- 고정 시각을 단언하는 `test_zip_fixture_bytes_are_deterministic_across_workers` 를 추가했습니다. 형식 판별 단언은 그대로 유지했습니다.

### 2.3 모듈 캐시 원복 (`tests/test_predict_gc_mode.py`)

- autouse fixture 가 테스트 시작 시 원래 `src.ml.predictor` 모듈 객체를 잡아 두고, 종료 시 `sys.modules["src.ml.predictor"]` 와 `src.ml.predictor` 패키지 속성을 함께 원복하도록 `_restore_predictor_module` 을 추가했습니다.
- `sys.modules` 와 패키지 속성이 같은 객체인지 확인하는 `TestModuleIsolation.test_predictor_module_cache_and_package_attribute_match` 를 추가했습니다. 수정 전 파일 순서 조합(`test_predict_gc_mode.py` 뒤 `test_accuracy_measure_20261122.py`)에서 실패하고 수정 뒤 통과함을 확인했습니다.

---

## 3. 검증 기록

### 3.1 정본 전량 시험 연속 3회 (기본 상한 4 적용 후)

모두 `PYTEST_XDIST_WORKERS` 를 설정하지 않은 정본 명령 그대로 실행했고, 각 실행 직전·직후 `pgrep -fl pytest | wc -l` 로 다른 pytest 프로세스 수를 기록했습니다.

| 회차 | 시작 시각 | 결과 | pytest 시간 | 벽시계(`real`) | `pgrep -fl pytest` 전→후 | 시작→종료 load average |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 12:44:11 | 15129 passed, 43 skipped, 2 xfailed | 162.99s | 164.80s | 6 → 5 | 13.03 → 12.36 |
| 2 | 12:46:55 | 15129 passed, 43 skipped, 2 xfailed | 164.87s | 167.27s | 5 → 5 | 12.36 → 7.70 |
| 3 | 12:49:43 | 15129 passed, 43 skipped, 2 xfailed | 169.57s | 171.63s | 5 → 3 | 7.70 → 7.20 |

- 3회 모두 실패 0건입니다. 최대 벽시계 171.63초로 목표 4분(240초) 이하를 만족합니다.
- 직렬 681초 대비 벽시계 164.80~171.63초로 약 4.0~4.1배 단축입니다.
- 로그: `.orca/evidence/parallel_run1.log`, `.orca/evidence/parallel_run2.log`, `.orca/evidence/parallel_run3.log`.

### 3.2 상한 적용 전 측정값과 과부하 오염 가능성

상한을 넣기 전 `-n auto`(14 worker) 기본값으로 정본 명령을 3회 연속 통과시킨 기록도 남아 있습니다.

| 회차 | 시작 시각 | 결과 | pytest 시간 | 벽시계(`real`) | `pgrep -fl pytest` 전→후 | 시작→종료 load average |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 12:33:42 | 15128 passed, 43 skipped, 2 xfailed | 108.93s | 110.81s | 4 → 9 | 12.53 → 25.48 |
| 2 | 12:35:35 | 15128 passed, 43 skipped, 2 xfailed | 113.70s | 116.00s | 9 → 8 | 25.48 → 25.00 |
| 3 | 12:37:31 | 15128 passed, 43 skipped, 2 xfailed | 116.63s | 118.89s | 8 → 7 | 25.00 → 62.60 |

- 위 12:33~12:39 측정은 다른 워커·병합 게이트의 pytest 프로세스가 4~9개 동시에 돌던 시점이고 load average 가 62.60 까지 올라간 상태였습니다. 3회 통과 자체는 유효하지만 소요 시간 값은 과부하로 오염됐을 수 있습니다. 직렬 681초 대비 배수 계산에는 상한 4 적용 후의 최종 측정값(3.1)을 사용합니다.
- 로그: `.orca/evidence/parallel_uncapped_run1.log`, `.orca/evidence/parallel_uncapped_run2.log`, `.orca/evidence/parallel_uncapped_run3.log`.

### 3.3 durations 상위 (병렬 `--dist loadfile`, 14코어)

동일 병렬 설정에서 `--durations=30` 으로 측정한 상위 항목입니다(기준선 15121 passed, 130.02s, `.orca/evidence/parallel_baseline.log`).

| 시간 | 단계 | 시험 |
| --- | --- | --- |
| 16.31s | call | `tests/test_flow_metrics_20261218.py::test_cli_dry_run_does_not_append_and_orca_database_is_read_only` |
| 15.63s | call | `tests/test_flow_metrics_20261218.py::test_cli_collects_paired_metrics_and_excludes_judge_votes` |
| 15.36s | call | `tests/test_flow_metrics_20261218.py::test_revert_count_excludes_seven_day_followup_window` |
| 15.19s | call | `tests/e2e/test_ssr_auth.py::test_ssr_auth_login_invalid_credentials` |
| 11.62s | call | `tests/test_audit_model_inventory.py::test_corrupt_state_file_non_dict` |
| 10.14s | call | `tests/test_verification_reuse_20261218.py::test_xdist_keeps_fixed_schema_module_on_one_worker` |
| 9.53s | call | `tests/test_trainer_memory.py::test_candidate_and_fold_models_are_released_before_refit` |
| 7.54s | setup | `tests/test_document_extraction_ocr.py::test_scanned_pdf_is_unrecognized_without_ocr_toggle` |
| 7.51s | call | `tests/test_kb_builder.py::test_memory_bound_announcements_query_streaming` |
| 7.39s | call | `tests/test_retrain_pipeline_e2e.py::test_versions_do_not_collide_within_a_second` |

### 3.4 단일 파일 실행

`/usr/bin/time -p uv run pytest tests/test_attachment_fetch_extract_20261201.py -q` 는 31 passed, pytest 6.00s, 벽시계 7.87s 로 직렬 실행되었습니다(`bringing up nodes` 없음). 대상 파일 수가 4개 미만이면 xdist 기본값을 켜지 않아 기존 단일 파일 실행 기동 경로를 유지합니다.

### 3.5 회귀 시험과 영향 범위

- `uv run pytest tests/test_full_suite_parallel_20261221.py -q`: 6 passed
- `uv run pytest tests/test_predict_gc_mode.py tests/test_accuracy_measure_20261122.py::test_interval_gets_same_features_as_point_prediction -q`: 15 passed
- `uv run pytest tests/test_attachment_fetch_extract_20261201.py -q`: 31 passed
- 운영 코드(`src/`)와 정본 명령/게이트 스크립트는 변경하지 않았습니다.

---

## 4. 남은 위험

- 기본 상한 4 는 14코어에서 동시 작업 3개까지 코어를 넘지 않게 하려는 값입니다. 단일 실행만 있을 때는 14 worker 보다 벽시계가 다소 길지만(상한 전 110.81~118.89초, 상한 후 164.80~171.63초) 동시 실행 시 스왑 고갈과 과부하를 피하고 4분 이하를 유지합니다. 더 빠른 단독 실행이 필요하면 `PYTEST_XDIST_WORKERS=8 uv run pytest tests/ -q -m "not data_assets"` 처럼 환경변수로 조정합니다.
- 상한 전 측정값은 다른 pytest 프로세스 4~9개와 load average 62.60 까지 오른 과부하 시점에 기록되어 소요 시간이 오염됐을 수 있습니다.
- `pytest tests/ -q -k ...` 처럼 디렉터리를 대상으로 한 소수 선택은 파일 수 기준이라 병렬로 뜹니다. 단일 파일/노드 ID 실행은 직렬로 유지됩니다.
