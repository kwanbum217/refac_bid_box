# 판정 승격 게이트 기준

> **작성일**: 2026-12-19
> **버전**: v1.0.0
> **근거**: r18 승격 거부(`snapshot_unexpected` 158건: `content_changed` 0, `only_before` 21, `only_after` 141)와
> 정답 회귀 오탐(R25BK00788552: r17·r18 모두 hold) 분석
> **코드**: `scripts/judge_promote.py`, `scripts/judge_snapshot_diff.py`, `src/app/services/judge/evaluate.py`
> **시험**: `tests/test_judge_gate_criteria_20261219.py`

적격심사 재분류 규칙(r버전)을 승격할 때 판정이 달라지는지 판단하는 게이트의 두 기준을
정리합니다. 게이트는 `scripts/judge_promote.py --domain method_reclass` 가 호출합니다.

---

## 1. 공고 집합 고정

| 단계 | 실행 | 공고 집합 |
| --- | --- | --- |
| 기준 창 덤프 | `judge_snapshot_diff.py dump --as-of ... --output method_baseline_window.tsv` (기준 저장소) | 기준 기간 창의 공고 키 |
| 후보 창 덤프 | `judge_snapshot_diff.py dump --as-of ... --output method_candidate_window.tsv` (후보 저장소) | 후보 기간 창의 공고 키 |
| 키 합집합 | `method_baseline_window.tsv`·`method_candidate_window.tsv` 키의 합집합을 `method_union_keys.tsv` 로 기록 | 기준 키 + 후보 신규 키 |
| 기준 덤프 | `judge_snapshot_diff.py dump --keys-input method_union_keys.tsv --output method_baseline.tsv` (기준 저장소) | **합집합 공고 키 집합** |
| 후보 덤프 | `judge_snapshot_diff.py dump --keys-input method_union_keys.tsv --output method_candidate.tsv` (후보 저장소) | **기준 덤프와 같은 공고 키 집합** |
| 비교 | `judge_snapshot_diff.py diff method_baseline.tsv method_candidate.tsv --expect ... --json` | 두 덤프의 행 차이 |

- `--keys-input` 은 공고 키 목록 TSV 를 읽습니다. 머리글에 `bid_ntce_no`·`bid_ntce_ord`
  열이 있으면 스냅샷 TSV 처럼 다른 열이 섞여도 열 이름으로 꺼냅니다.
- 키가 주어지면 기간 창 대신 키 조건으로만 조회하므로 덤프 시점이 달라도 같은 집합을
  다시 계산합니다. 판정은 후보 저장소의 규칙으로 다시 계산합니다.
- 기준 창에는 없고 후보 창에만 있는 신규 공고 키도 합집합에 넣어 양쪽 저장소에서 같은
  키로 판정을 다시 계산합니다. 신규 공고의 판정 변경·오류가 `snapshot_diff` 와 승격 증거에서
  빠지지 않습니다. 비교 결과에는 `candidate_window.new_keys`·`new_count` 메타데이터를
  기록하고 `evaluate` 는 `candidate_new_notices` 체크로 신규 공고 감사 건수를 남깁니다.
- 두 덤프 사이에 공고가 추가·삭제돼 `only_before`·`only_after` 가 생기면 **데이터
  변동**으로 봅니다. `evaluate.snapshot_data_drift` 가 이 공고번호를 따로 꺼내
  `snapshot_data_drift` 체크(항상 `ok`)로 증거에 남기고, `snapshot_unexpected` 의 거부
  사유에서 뺍니다.
- `content_changed` 에 있는 공고는 데이터 변동으로 빼지 않습니다. 내용이 바뀐 공고는
  `only_before`·`only_after` 목록에 섞여 있어도 `--expect` 밖 변경으로 그대로 셉니다.

---

## 2. 정답 회귀 기준

기준·후보 각각의 평가 결과(`method_base_eval_*.json`, `method_candidate_eval_*.json`)를
정답과 비교해 만든 정답 비교 파일 쌍을 `gold_comparison_paths` 로 넘깁니다.

| 범주 | 조건 | 체크 id | 거부 사유 |
| --- | --- | --- | --- |
| 회귀 | 기준 정답, 후보 오답 | `gold_regression` | 예 (`GOLD_MAX_REGRESSIONS = 0`) |
| 수정 | 기준 오답, 후보 정답 | `gold_fixed` | 아니오 |
| 기존 미정답 | 기준·후보 모두 오답 | `pre_existing_gold_miss` | 아니오 |

- `gold_regression` 은 `gold_regression_analysis(base, candidate)` 가 센 회귀 건수만
  사용합니다. 후보 비교 결과의 `expected != actual` 전체를 세지 않습니다.
- 기준·후보 비교 파일의 키 집합이 서로 다르거나 정답 파일 키 집합과 다르면
  `sample_mismatch` 로 거부합니다.
- 하위 호환: `gold_comparison_paths` 에 쌍이 아닌 단일 경로가 주어지면 기존처럼
  `gold_regressions(path)` 로 불일치 건수를 셉니다. 이 경로에서는 `gold_fixed`·
  `pre_existing_gold_miss` 체크를 따로 붙이지 않습니다.

---

## 3. 증거 체크 목록

| 체크 id | 내용 |
| --- | --- |
| `gold_regression` | 기준이 맞힌 정답 사례를 후보가 틀린 건수 |
| `gold_fixed` | 기준이 틀렸고 후보가 맞힌 건수 (쌍 입력일 때) |
| `pre_existing_gold_miss` | 기준·후보 모두 틀린 건수 (쌍 입력일 때) |
| `snapshot_unexpected` | `--expect` 밖 내용 변경 건수 (데이터 변동 제외) |
| `snapshot_data_drift` | 한쪽 덤프에만 있는 공고 수 (거부 사유 아님) |
| `candidate_new_notices` | 후보 창에만 새로 추가돼 합집합으로 감사한 공고 수 (`candidate_window` 메타데이터가 있을 때) |
| `confusion_confirmed_errors` | 확정 판정 오답 증가 건수 |

`result` 가 `not_met` 인 체크 id 만 `rejection_reasons` 에 들어갑니다.

---

## 4. 검증 명령

```sh
uv run pytest tests/test_judge_gate_criteria_20261219.py -q
uv run pytest tests/ -q -k 'judge_promote or judge_evaluate or snapshot_diff' -m 'not data_assets'
uv run mypy src
python3 scripts/validate_agent_rules.py --quiet
```
