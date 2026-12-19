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
| 기준 키 목록 | `method_baseline_window.tsv` 의 공고 키를 `method_baseline_keys.tsv` 로 기록 | 기준 덤프 키 집합 |
| 기준 덤프 | 기준 창 덤프를 `method_baseline.tsv` 로 사용 | 기준 키 집합 |
| 후보 덤프 | `judge_snapshot_diff.py dump --keys-input method_baseline_keys.tsv --output method_candidate.tsv` (후보 저장소) | **기준 덤프와 같은 공고 키 집합** |
| 후보 신규 키 | 후보 창 키에서 기준 키를 뺀 차집합을 `method_new_candidate_keys.tsv` 로 기록 | 후보에만 새로 생긴 공고 키 |
| 후보 신규 덤프 | `judge_snapshot_diff.py dump --keys-input method_new_candidate_keys.tsv --output method_new_candidate_only.tsv` (후보 저장소) | 후보 신규 공고 키 (비어 있으면 머리글만 있는 TSV) |
| 비교 | `judge_snapshot_diff.py diff method_baseline.tsv method_candidate.tsv --expect ... --json` | 두 덤프의 행 차이 |

- `--keys-input` 은 공고 키 목록 TSV 를 읽습니다. 머리글에 `bid_ntce_no`·`bid_ntce_ord`
  열이 있으면 스냅샷 TSV 처럼 다른 열이 섞여도 열 이름으로 꺼냅니다.
- 기준 checkout 은 `--keys-input` 을 지원하지 않는 이전 CLI 일 수 있으므로 기준 저장소에는
  창 덤프만 실행합니다. 기준·후보 공고 집합은 후보 저장소 덤프를 기준 키 목록으로 고정해
  맞춥니다.
- 기준 창에는 없고 후보 창에만 있는 신규 공고는 `method_new_candidate_only.tsv` 로 따로
  덤프해 감사합니다. 이 공고들은 기준 판정이 없어 `snapshot_diff` 거부 사유는 아니지만,
  `evaluate` 가 건수와 판정 분포(`scope`·`rule_id`·`block_code`)를 승격 증거 JSON 의
  `data_variation.new_candidate_only` 에 기록합니다.
- 후보 신규 공고가 정답 세트(gold)에 있고 후보 규칙이 틀리면 `new_candidate_gold_regression`
  체크로 거부합니다. 이는 기준·후보 모두 틀린 기존 미정답이더라도 신규 공고 오판을
  놓치지 않기 위해서입니다.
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
| `new_candidate_gold_regression` | 후보 신규 공고 중 정답 세트에서 후보가 틀린 건수 |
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
