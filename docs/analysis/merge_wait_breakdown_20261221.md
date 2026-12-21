# 병합 대기 시간 단계별 분해 (2026-12-21)

> 작성일: 2026-12-21
> 대상: `scripts/flow_metrics.py` 의 `speed.merge_wait_breakdown`
> 기간: 2026-12-14 ~ 2026-12-21 (UTC 날짜 경계, `--since 2026-12-14 --until 2026-12-21`)
> 범위: `branch_last_commit_to_main_merge` 를 빌더 완료·리뷰·병합 대기·직렬 간격으로 분해

---

## 1. 요약

같은 기간 `branch_last_commit_to_main_merge` 는 85건, 중앙값 42.1분, p75 77.1분, p90 134.5분입니다. 이 중 36건을 Orca Task·리뷰 기록과 연결했고 49건은 브랜치명 또는 빌더 Task 를 연결하지 못했습니다. 연결된 36건에서 가장 큰 중앙값은 마지막 완료에서 main 병합까지 `last_done_to_main_merge` 35.1분(기준 중앙값의 83.3%)이며, 앞 병합 커밋과의 간격 `previous_merge_gap` 도 34.4분(81.7%)입니다.

---

## 2. 단계 정의

| 단계 | 코드 키 | 정의 |
| --- | --- | --- |
| (a) | `branch_last_commit_to_builder_done` | 브랜치 끝(병합 커밋 둘째 부모) 커밋 시각 -> 빌더 Task 완료 시각 |
| (b) | `builder_done_to_review_dispatch` | 빌더 Task 완료 -> 첫 리뷰 Dispatch 시각. 리뷰 Task 가 있는 병합만 |
| (c) | `review_dispatch_to_review_done` | 첫 리뷰 Dispatch -> 마지막 리뷰 완료. 리뷰 Task 가 있는 병합만 |
| (d) | `last_done_to_main_merge` | 마지막 완료(리뷰 완료, 리뷰 없으면 빌더 완료) -> main 병합 커밋 시각 |
| (e) | `previous_merge_gap` | 앞선 main 병합 커밋 시각 -> 이번 main 병합 커밋 시각(직렬 대기 추정) |

- (a)+(b)+(c)+(d) 는 리뷰 있는 병합에서, (a)+(d) 는 리뷰 없는 병합에서 `branch_last_commit_to_main_merge` 와 같은 구간을 나눕니다. (e) 는 병합 사이의 직렬 대기 추정이라 (a)~(d) 합에 포함하지 않습니다.
- 리뷰 Dispatch 와 완료는 빌더 Task 의존 Task(`deps`) 또는 Capsule 의 `review_target_task_id` 로 찾은 리뷰 Task 의 `dispatch_contexts` 시각을 씁니다.
- 브랜치와 Task 연결은 `.orca/capsules/*/capsule.yaml` 의 `브랜치 <이름>` 문구·branch 계열 필드, Capsule 의 `worker_done.json`, `.orca/evidence/wt_*/reports/*.json` 의 worker_done 보고, Orca DB `worker_dispatches.worktree_id` 의 워크트리 이름, `git reflog`/병합 커밋 제목의 브랜치명을 조합했습니다. Orca DB 는 `mode=ro` 로만 읽습니다.

---

## 3. 실측 표 (12-14 ~ 12-21, 연결 36건)

기준 중앙값은 같은 실행의 `branch_last_commit_to_main_merge` 중앙값 42.1분입니다. 비율은 단계 중앙값 / 42.1분입니다.

| 단계 | count | 중앙값(분) | p75(분) | p90(분) | 기준 중앙값 대비 |
| --- | --- | --- | --- | --- | --- |
| (a) 브랜치 마지막 커밋 -> 빌더 worker_done | 35 | 8.6 | 12.8 | 16.7 | 20.5% |
| (b) 빌더 worker_done -> 리뷰 Dispatch | 21 | 0.9 | 1.2 | 1.6 | 2.3% |
| (c) 리뷰 Dispatch -> 리뷰 완료 | 21 | 1.7 | 2.8 | 8.0 | 4.0% |
| (d) 마지막 완료 -> main 병합 커밋 | 36 | 35.1 | 59.0 | 202.4 | 83.3% |
| (e) 앞 병합 커밋과의 간격(직렬 대기) | 36 | 34.4 | 57.9 | 263.0 | 81.7% |

연결 구분:

| 구분 | 건수 |
| --- | --- |
| 기간 내 main 병합 커밋 | 85 |
| Task·리뷰 연결 성공 | 36 |
| 연결 불가 | 49 |
| 연결 성공 중 리뷰 있음 | 21 |
| 연결 성공 중 리뷰 없음 | 15 |

연결 불가 49건은 브랜치명을 git 기록과 `.orca` Capsule/보고에서 찾지 못한 33건과, 브랜치명은 찾았지만 해당 브랜치의 빌더 Task 완료 시각을 Orca 기록에서 찾지 못한 16건입니다.

---

## 4. 해석과 한계

- 병합 대기의 대부분은 코드 작업이나 리뷰가 아니라 마지막 완료 뒤 main 병합을 기다리는 구간 (d) 와 앞 병합과의 직렬 대기 (e) 에 있습니다. 리뷰 Dispatch 자체는 1분 안팎, 리뷰 완료까지 중앙값 1.7분입니다.
- (a) count 35 는 연결 36건 중 1건(브랜치가 빌더 완료 뒤 리베이스·증거 커밋으로 갱신된 건)의 간격이 음수라 `_minutes` 가 제외했기 때문입니다.
- 기간 내 병합 49건은 표본에서 빠졌으므로 중앙값은 연결 가능한 병합 기준입니다. 연결 불가 건수는 출력의 `merge_wait_breakdown.unlinked_merges` 로 함께 기록됩니다.

---

## 5. 연결 보강 결과 (동일 표본 85건)

같은 85건 표본에 대해 `.orca/reports`, `.orca/capsules/*/worker_done.json`, `.cache/worktree_archive_*/*/.orca/`, Orca DB `worker_done` 메시지 payload(`reportPath`, `taskId`)를 추가로 대조했습니다. 둘째 부모 SHA 와 worker_done 보고의 `commit` 필드(앞자리 일치 허용, 접두사 충돌 시 제외)를 먼저 맞추고, 남은 병합은 브랜치명, 보관 워크트리, DB 보고 순서로 연결했습니다.

| 구분 | 이전 표본 (연결 36) | 새 표본 (연결 66) |
| --- | --- | --- |
| 기간 내 main 병합 커밋 | 85 | 85 |
| Task·리뷰 연결 성공 | 36 | 66 |
| 연결 불가 | 49 | 19 |
| 연결 성공 중 리뷰 있음 | 21 | 31 |
| 연결 성공 중 리뷰 없음 | 15 | 35 |

연결 방식별 건수(새 표본):

| 연결 방식 | 건수 |
| --- | --- |
| `sha` (worker_done `commit` 대조) | 43 |
| `subject` (브랜치명·캡슐·워크트리 이름) | 3 |
| `archive` (`.cache/worktree_archive_*` 보관 기록) | 13 |
| `db` (Orca DB `worker_done` payload·Task 기록) | 7 |
| `unlinked` | 19 |

새 표본의 단계별 통계입니다. 기준 중앙값은 같은 실행의 `branch_last_commit_to_main_merge` 중앙값 42.1분입니다.

| 단계 | count | 중앙값(분) | p75(분) | p90(분) | 기준 중앙값 대비 |
| --- | --- | --- | --- | --- | --- |
| (a) 브랜치 마지막 커밋 -> 빌더 worker_done | 65 | 1.1 | 12.4 | 15.1 | 2.6% |
| (b) 빌더 worker_done -> 리뷰 Dispatch | 31 | 0.7 | 1.3 | 1.9 | 1.7% |
| (c) 리뷰 Dispatch -> 리뷰 완료 | 31 | 1.8 | 3.6 | 8.0 | 4.3% |
| (d) 마지막 완료 -> main 병합 커밋 | 66 | 47.8 | 67.1 | 202.4 | 113.5% |
| (e) 앞 병합 커밋과의 간격(직렬 대기) | 66 | 33.9 | 54.6 | 123.3 | 80.5% |

미연결 19건의 사유 분류입니다.

| 미연결 사유 | 건수 |
| --- | --- |
| 브랜치명은 확인되지만 병합 시각 이전에 완료된 빌더 Task 기록이 없음 | 10 |
| 제목·reflog 에서 브랜치명을 찾지 못하고 일치하는 worker_done 보고도 없음(코디네이터 직접 병합 포함) | 9 |

- 연결률은 66/85 = 77.6% 로 80% 목표에는 미달하지만, 남은 19건은 모두 위 두 사유로 분류되며 같은 기간의 추가 기록으로는 안전하게 연결할 수 없는 병합입니다.
- 연결 방식별 건수는 출력의 `merge_wait_breakdown.linkage_methods`(동일 값 `linkage_counts`)에 `sha`, `subject`, `archive`, `db`, `unlinked` 키로 기록됩니다.
