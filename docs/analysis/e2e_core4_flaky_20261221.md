# E2E core4 여정 시험 불안정 분석

> **작성일**: 2026-12-21
> **수정일**: 2026-12-21
> **버전**: v1.0.0
> **범위**: `tests/e2e/test_core4_journey.py::test_core4_journey_seed_restores_state_after_teardown`, `tests/e2e/conftest.py`, `tests/e2e/test_ssr_bids.py`, `scripts/orca_contract.py` 게이트 6 재실행 상세

---

## 1. 증상

- 전량 시험(`uv run pytest tests/ -q -m "not data_assets"`, xdist `--dist loadfile`)에서 `test_core4_journey_seed_restores_state_after_teardown` 가 간헐적으로 `1 failed` 로 떨어졌다.
- 같은 tree 에서 단독 실행하면 통과했다.
- Level 1 게이트 6 재실행도 같은 실패를 만나 병합을 막았고, 상세에는 실패 노드 id 가 없어 원인 특정이 늦어졌다.

## 2. 근본 원인

| 항목 | 내용 |
| --- | --- |
| 공유 자원 | `tests/e2e/conftest.py` 의 세션 범위 `e2e_db_engine` 임시 SQLite 를 같은 xdist worker 의 모든 e2e 파일이 공유 |
| 누수 지점 | `tests/e2e/test_ssr_bids.py::test_ssr_bid_detail_three_amounts_autofilled` 가 공유 `e2e_test_user` 의 `AccountQualificationFact.credit_grade` 를 `BBB+` 로 커밋하고 복원하지 않음 |
| 취약 지점 | `test_core4_journey_seed_restores_state_after_teardown` 은 `e2e_test_user` 의 자격 행이 없다고 가정하고 `AccountQualificationFact(user_id=..., credit_grade="A0")` 를 새로 추가 |
| 충돌 | `account_qualification_facts.user_id` UNIQUE 제약 위반 (`UNIQUE constraint failed: account_qualification_facts.user_id`) |
| 간헐성 | `--dist loadfile` 로 파일 단위 배정이 달라져 `test_ssr_bids.py` 와 `test_core4_journey.py` 가 같은 worker 에 순서대로 배정될 때만 재현 |

`e2e_test_user` fixture 는 사용자 행을 재사용하면서 사용자 소유 자격·면허 행을 시험 사이에 초기화하지 않았고, `test_ssr_bids.py` 도 자신이 바꾼 자격 행을 복원하지 않았다. 시간 의존이나 잠금 경합은 원인이 아니었다.

## 3. 재현 조건

```sh
uv run pytest \
  tests/e2e/test_ssr_bids.py::test_ssr_bid_detail_three_amounts_autofilled \
  tests/e2e/test_core4_journey.py::test_core4_journey_seed_restores_state_after_teardown -q
```

| 상태 | 결과 |
| --- | --- |
| 수정 전 | `1 failed, 1 passed` - `AccountQualificationFact` UNIQUE 제약 위반, 단독 실행은 통과 |
| 수정 후 | `2 passed` |

증거는 `.orca/evidence/e2e_core4_flaky_before.txt`, `.orca/evidence/e2e_core4_flaky_after.txt` 에 남겼다.

## 4. 수정 내용

| 파일 | 변경 |
| --- | --- |
| `tests/e2e/conftest.py` | `e2e_test_user` 가 시험 시작과 종료 시 `_reset_user_qualification_state` 로 해당 사용자의 `AccountHeldLicense`, `AccountQualificationFact` 행을 비워 다른 e2e 파일의 잔여 상태가 새 시험에 새지 않게 함 |
| `tests/e2e/test_ssr_bids.py` | `AccountQualificationFact` 를 변경하기 전에 스냅샷을 떠 두고 `finally` 에서 원래 행으로 복원 |
| `tests/test_e2e_core4_flaky_20261221.py` | 잔여 자격·면허 상태를 남기는 시험 뒤 다음 시험이 깨끗한 상태에서 `test_core4_journey_seed_restores_state_after_teardown` 을 통과하는지 고정하는 회귀 시험 |
| `tests/test_gate6_failed_nodes_20261221.py` | 게이트 6 재실행 상세의 `failed_nodes` 동작(출력 우선, `lastfailed` 대체, 통과 시 빈 배열) 고정 |
| `scripts/orca_contract.py` | `verify_verification_truth` 재실행 실패 상세에 `_extract_failed_node_ids` 로 실패 노드 id 앞 5개를 `failed_nodes` 와 사유 문자열에 기록 |

단언은 약화하지 않았고 skip, xfail, 재시도는 추가하지 않았다.

## 5. 게이트 6 실패 노드 기록

- `-rf`/short test summary info 의 `FAILED`·`ERROR` 줄에서 노드 id 를 먼저 추출한다.
- 그런 줄이 없으면 `repo/.pytest_cache/v/cache/lastfailed` 의 키에서 앞 5개를 읽는다.
- 실행 실패, 명시 exit_code 불일치, 건수 불일치, 통과 상세 모두 `failed_nodes` 키를 가진다.

## 6. 검증

| 명령 | 결과 |
| --- | --- |
| `uv run pytest tests/test_e2e_core4_flaky_20261221.py tests/test_gate6_failed_nodes_20261221.py tests/e2e/test_core4_journey.py -q` | 통과 |
| `uv run pytest tests/e2e/test_ssr_bids.py::test_ssr_bid_detail_three_amounts_autofilled tests/e2e/test_core4_journey.py::test_core4_journey_seed_restores_state_after_teardown -q` | `2 passed` |
| `uv run pytest tests/ -q -m 'not data_assets'` | 통과 |
