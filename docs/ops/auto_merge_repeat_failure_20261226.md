# 자동 병합 반복 실패 차단

> **작성일**: 2026-12-26
> **대상**: `scripts/orca_auto_merge.py`

---

## 1. 배경

화면 변경 브랜치를 화면 증거 없이 세 번 병합 시도했고, 매번 Level 1 게이트와 전량 시험을 돌린 뒤 마지막 커밋 훅에서 거부됐습니다. 실패 결과를 다음 실행에서 읽지 않는 것이 원인이었습니다.

---

## 2. 사전 검사

화면 변경 브랜치에 유효한 증거가 없으면 병합 체인을 부르지 않고 `frontend_evidence_missing` 으로 건너뜁니다. 판정은 `scripts/premerge_frontend_verify_gate.py` 의 함수를 그대로 씁니다. 판정이 불확실하거나 오류면 건너뛰지 않으며, 훅은 바뀌지 않았습니다.

화면 증거 거부로 기록된 브랜치의 보류 판정도 같습니다. 판정이 불확실하면 증거 지문과 무관하게 원래 병합 경로로 보내 훅이 판단하고, 유효하지 않으면 보류하며, 유효해도 지문이 실패 때와 같으면 보류를 유지합니다. 연속 3회 상한은 이 경우에도 적용됩니다.

---

## 3. 실패 기억

상태 파일은 `.cache/orca_auto_merge/state/failures.json` 이며 원자적으로 저장합니다. 브랜치 커밋, 기준 브랜치 커밋, 실패 종류, 시각, 연속 횟수(`count`), 일시 실패를 뺀 횟수(`hard_count`)를 남깁니다. 파일이 없거나 깨졌으면 기록이 없는 것으로 봅니다. 같은 브랜치 커밋이 보류 중이면 `repeat_failure_held` 로 건너뛰고 `release_condition` 에 풀리는 조건을 적습니다.

| 실패 종류 | 판별 | 풀리는 조건 |
| --- | --- | --- |
| `frontend_evidence` | 화면 증거 훅 거부 | 유효한 증거 파일이 새로 기록됨, 또는 증거 판정이 불확실함(2절) |
| `transient` | push, 시간 초과, 전량 시험 자리 대기, 디스크 부족, 네트워크, 저장소 상태(3.1) | 연속 3회 전에는 30분, 3회부터는 6시간 경과 |
| `deterministic` | 충돌, 시험 실패, 분류 불가 전부 | 기준 브랜치 커밋 변경 |

- 브랜치 커밋이 바뀌면 항상 풀리고 횟수를 새로 셉니다.
- 같은 브랜치 커밋의 결정적 실패와 화면 증거 실패가 합쳐 3회(`hard_count`)면 위 조건과 무관하게 보류합니다.
- 일시 실패는 영구 보류하지 않습니다. 3회까지는 30분 간격, 그 뒤에는 6시간마다 한 번 다시 시도합니다.
- 병합에 성공하면 기록을 지웁니다.

### 3.1 저장소 상태 실패

`scripts/orca_merge_chain.py` 가 실제로 내는 step 과 detail 입니다. 줄 번호는 2026-12-26 기준입니다. 같은 사유에 `N failed` 시험 실패 문구가 있으면 결정적 실패로 둡니다.

| 근거 | step | detail | 분류 문구 |
| --- | --- | --- | --- |
| `merge_branch` (883-885행) | `merge` | `merge 실패:` + git 출력 | `index.lock': File exists`, `Another git process seems to be running`, `would be overwritten by merge` |
| `merge_branch` (902-905행) | `merge` | `merge 커밋 실패:` + git 출력 | 위와 같음 |
| 묶음 시뮬레이션 (1532-1536행) | `merge`, reason `merge_conflict` | git 출력 | 위와 같음. 실제 충돌(`CONFLICT`)은 결정적 |
| `_publish_batch_evidence` (1774-1778행) | `evidence` | `묶음 전량 시험 작업 트리가 깨끗하지 않습니다 (worktree_clean).` | `작업 트리가 깨끗하지 않` |
| `scripts/premerge_full_suite_gate.py` (1135행) | `full_suite` | `묶음 증거의 worktree_clean 이 참이 아닙니다.` | `worktree_clean 이 참이 아닙니다` |

`dirty_worktree` 는 병합 체인이 내는 문구가 아니라 `scripts/orca_auto_merge.py` 의 사전 조건 코드입니다. 사전 조건에서 걸리면 병합 체인을 부르지 않아 실패 기록도 남지 않습니다. 사전 조건의 문구(`작업 트리가 dirty`)가 실패 사유로 들어오는 경우에도 일시 실패로 분류합니다.

---

## 4. 묶음 병합

- 다른 브랜치에서 멈춰 시도되지 않은 브랜치는 기록하지 않습니다.
- 묶음 상호작용 실패(`batch_full_suite_interaction`)는 순서상 마지막 브랜치만 기록합니다. 나머지가 먼저 병합되면 기준 브랜치가 바뀌어 마지막 브랜치가 다시 시도됩니다.
- `branch_head_changed`, `already_merged` 는 기록하지 않습니다.

---

## 5. 알림과 수동 해제

보류 알림은 같은 브랜치 커밋당 한 번만 보냅니다. 사람이 보류를 풀려면 다음을 실행합니다.

```bash
uv run python scripts/orca_auto_merge.py --run-id <run> --once --retry-branch <브랜치>
```
