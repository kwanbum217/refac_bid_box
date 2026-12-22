# 12-21 인수인계 5절: 흐름 지표 재계산과 자동 병합 실효 분석

> **작성일**: 2026-12-22
> **수정일**: 2026-12-22
> **상태**: active
> **관련**: `scripts/flow_metrics.py`, `docs/ops/flow_metrics.md`, `docs/analysis/merge_wait_breakdown_20261221.md`
> **입력 자료**: `.orca/evidence/flow_recalc_20261222/` 의 `ledger_row_original.json`, `flow_20261214_20261221.json`, `flow_20261221_20261222.json`, `auto_merge_events.json`

---

## 1. 요약

1. 옛 원장 행(`ledger_row_original.json`)과 같은 기간 재계산 행(`flow_20261214_20261221.json`)의 차이는 git 날짜 인자 결함 하나로 설명되지 않습니다. git 기간 결함은 12-21 UTC 하루(옛 행 수집 시각 이후 구간)를 옛 행에서 잘라낸 것이고, 그 밖에 수집 시점 뒤에 쌓인 Orca DB·CI·보고 기록 증가, `merge_wait_breakdown` 필드 추가, `main_ci_green_rate.elapsed_minutes_since_last_success` 의 수집 시각 의존 차이가 섞여 있습니다. 각 차이를 원인별로 나눌 수 있는 것만 나누고, 원시 시각이 없어 나눌 수 없는 부분은 나눌 수 없다고 적었습니다.
2. 바로잡은 병합 대기 기준값은 기간 12-14 ~ 12-21 (`--since 2026-12-14 --until 2026-12-21`)의 `branch_last_commit_to_main_merge` 117건, 중앙값 37.12분, p75 76.25분, p90 120.70분입니다(`flow_20261214_20261221.json` `speed.branch_last_commit_to_main_merge`). 옛 기준값 42.03분(87건)과 `merge_wait_breakdown_20261221.md` 의 42.1분은 쓰지 않습니다.
3. 자동 병합은 67회 실행 중 1건(`kwanbum217/merge-result-suite`)만 병합했고, 실패 3건, noop 61건(91.04%), dry_run 2건이었습니다(`auto_merge_events.json`). launchd 등록 뒤 구간의 `last_done_to_main_merge` 중앙값은 8.95분으로 이전 기간 38.55분보다 짧지만, 표본이 하루 30건이고 그 안에 자동 병합 실제 병합이 1건뿐이며 집계 창이 등록 전 시각을 포함하므로 자동 병합이 대기를 줄였다고 판정하지 않고 유보합니다.
4. 다음 병목으로 직렬 병합 대기와 검증 실패로 인한 자동 병합 정체를 제안합니다.

---

## 2. 과업 (1): 12-21 주간 흐름 지표 원장 재계산

### 2.1 옛 행과 재계산 행의 항목별 비교

옛 행은 `ledger_row_original.json`(period 12-14 ~ 12-21), 재계산 행은 `flow_20261214_20261221.json`(period 12-14 ~ 12-21)입니다. 값은 소수 둘째 자리까지 반올림했습니다.

| 항목 | 옛 행 | 재계산 행 | 차이(재계산 - 옛) |
| --- | --- | --- | --- |
| `speed.builder_dispatch_to_complete.count` | 306 | 355 | +49 |
| `speed.builder_dispatch_to_complete.median_minutes` | 8.38 | 9.26 | +0.88 |
| `speed.builder_dispatch_to_complete.p75_minutes` | 22.00 | 25.57 | +3.57 |
| `speed.builder_dispatch_to_complete.p90_minutes` | 47.32 | 55.19 | +7.87 |
| `speed.builder_complete_to_review_dispatch.count` | 51 | 85 | +34 |
| `speed.builder_complete_to_review_dispatch.median_minutes` | 4.01 | 2.52 | -1.49 |
| `speed.builder_complete_to_review_dispatch.p75_minutes` | 22.10 | 20.09 | -2.01 |
| `speed.builder_complete_to_review_dispatch.p90_minutes` | 40.88 | 46.70 | +5.82 |
| `speed.review_dispatch_to_complete.count` | 118 | 158 | +40 |
| `speed.review_dispatch_to_complete.median_minutes` | 6.24 | 4.91 | -1.33 |
| `speed.review_dispatch_to_complete.p75_minutes` | 22.93 | 15.47 | -7.46 |
| `speed.review_dispatch_to_complete.p90_minutes` | 40.05 | 33.77 | -6.28 |
| `speed.branch_last_commit_to_main_merge.count` | 87 | 117 | +30 |
| `speed.branch_last_commit_to_main_merge.median_minutes` | 42.03 | 37.12 | -4.92 |
| `speed.branch_last_commit_to_main_merge.p75_minutes` | 76.56 | 76.25 | -0.31 |
| `speed.branch_last_commit_to_main_merge.p90_minutes` | 128.52 | 120.70 | -7.83 |
| `speed.merge_wait_breakdown` | 없음 | 있음 | 필드 추가 |
| `speed.weekly_main_merges` | 87 | 117 | +30 |
| `quality.rework_rate` | 71/368 (19.29%) | 82/457 (17.94%) | 건수 +11, 분모 +89 |
| `quality.review_fail_rate` | 3/34 (8.82%) | 3/34 (8.82%) | 변화 없음 |
| `quality.main_ci_green_rate` (건수/분모) | 22/84 (26.19%) | 36/114 (31.58%) | 건수 +14, 분모 +30 |
| `quality.main_ci_green_rate.elapsed_minutes_since_last_success` | 148.03 | 238.09 | +90.06 |
| `quality.revert_commits` | 0 | 0 | 변화 없음 |
| `quality.merges_with_same_file_fix_within_7d` | 0/87 | 0/117 | 분모 +30 |
| `quality.judge_vote_tasks.count` | 0 | 0 | 변화 없음 |

재계산 행의 `speed.merge_wait_breakdown` 요약(`flow_20261214_20261221.json` `speed.merge_wait_breakdown`): `linked_merges` 89, `unlinked_merges` 28, `reviewed_merges` 49, `unreviewed_merges` 40, `baseline_median_minutes` 37.12, `linkage_methods` = `sha` 66, `subject` 3, `archive` 13, `db` 7, `unlinked` 28.

### 2.2 원인별 분리

#### 2.2.1 git 기간 인자 결함 (옛 행 수집 시각 이후 구간 절단)

`scripts/flow_metrics.py` 현재 코드의 `_date()` 는 날짜 문자열(`len(value) == 10`)에 `end=True` 면 `timedelta(days=1) - timedelta(microseconds=1)` 을 더해 종료일 끝까지 포함합니다. `_git_data()` 는 `start`/`end` 를 `%Y-%m-%dT%H:%M:%S+00:00` UTC 전체 시각으로 `--since`/`--until` 에 넘깁니다. 수정 커밋 `8c55c5bf` 이전에는 `%Y-%m-%d` 날짜만 넘겼고, git 은 날짜만 받으면 그날의 실행 시각으로 해석합니다.

옛 행은 12-21 09:00(현지 시각)에 수집되었습니다. 이때 `--since=2026-12-14` 는 12-14 09:00 현지(= 00:00 UTC)로 해석되어 시작일 경계는 UTC 00:00 과 같았고, `--until=2026-12-21` 은 12-21 09:00 현지(= 12-21 00:00 UTC)로 해석되어 **12-21 00:00 UTC 이후 기록이 옛 행에서 전부 빠졌습니다**. 재계산 행은 `_date("2026-12-21", end=True)` 로 종료가 12-21 23:59:59.999999 UTC 까지 늘어나 12-21 UTC 하루를 포함합니다.

- main 병합 건수 차이 +30(`weekly_main_merges` 87 -> 117)은 12-21 ~ 12-22 행의 `weekly_main_merges` 30(`flow_20261221_20261222.json`)과 정확히 같습니다. 12-21 UTC 하루가 더해진 것과 일치하지만, 집계 JSON 만으로는 개별 병합 시각을 검증할 수 없으므로 확정은 아닙니다.
- 12-14 시작일 절단은 없었던 것으로 계산되지만, 옛 행 수집 시각이 09:00 정각이 아니었다면 그 차이만큼 시작일이 잘렸을 수 있고 입력 JSON 에는 수집 초 단위 시각이 없어 분리할 수 없습니다.

#### 2.2.2 수집 시점 이후 누적된 기록 (옛 행에 없음)

옛 행은 12-21 09:00 수집이므로 그 뒤에 생성·완료된 Task·Dispatch·병합·CI 실행·리뷰 보고가 옛 행에 없습니다. 재계산 행의 builder Dispatch 표본 +49(306 -> 355), 빌더 완료->리뷰 Dispatch 표본 +34(51 -> 85), 리뷰 Dispatch->완료 표본 +40(118 -> 158), 재작업률 분모 +89(368 -> 457), CI 완료 표본 +30(84 -> 114)이 이 범주와 12-21 하루 확대가 겹칩니다. 두 입력 JSON 은 집계값만 담고 원시 타임스탬프가 없으므로, 각 증가분 중 git 기간 확대분과 단순 수집 지연분을 정확히 나눌 수 없습니다.

#### 2.2.3 집계 종료일 처리와 창 겹침

현재 `_date(until, end=True)` 는 종료일을 그날 끝까지 포함합니다. 그래서 12-14 ~ 12-21 행과 12-21 ~ 12-22 행은 **12-21 UTC 하루를 공유**합니다. 두 행의 건수를 합산하지 않습니다. 12-21 ~ 12-22 행은 `period.since` 2026-12-21, `period.until` 2026-12-22 이고 `branch_last_commit_to_main_merge.count` 30, `weekly_main_merges` 30 입니다(`flow_20261221_20261222.json`).

#### 2.2.4 코드 기능 추가로 생긴 필드 차이

옛 행에는 `speed.merge_wait_breakdown` 키가 없습니다. `scripts/flow_metrics.py` 의 병합 대기 분해는 커밋 `1fc6257e`(2026-12-21 12:51 KST)와 `65f90f65`(2026-12-21 14:00 KST)에서 추가·보강되었고 옛 행 수집(12-21 09:00)보다 뒤입니다. 이 필드 부재는 git 기간 결함이 아니라 기능 추가 전 수집 차이입니다.

#### 2.2.5 수집 시각 의존 지표

`collect_metrics()` 는 `elapsed_minutes_since_last_success` 를 `(current - last_success)` 로 계산하며 `current` 는 수집 시각입니다. 같은 기간인데 148.03분 -> 238.09분으로 90.06분 늘어난 것은 기간 확대가 아니라 수집 시각 차이로 생긴 값입니다. 입력 JSON 에 `last_success` 시각이 없어 마지막 성공이 바뀌지 않았다는 것까지는 확인하지 못합니다.

### 2.3 바로잡은 병합 대기 기준값

| 구분 | 기준 중앙값(분) | p75(분) | p90(분) | 출처 |
| --- | --- | --- | --- | --- |
| 옛 기준값(폐기) | 42.03 (87건) | 76.56 | 128.52 | `ledger_row_original.json` `speed.branch_last_commit_to_main_merge` |
| 바로잡은 12-14 ~ 12-21 기준값 | 37.12 (117건) | 76.25 | 120.70 | `flow_20261214_20261221.json` `speed.branch_last_commit_to_main_merge` |
| 참고: 12-21 ~ 12-22 창 | 13.48 (30건) | 71.24 | 117.08 | `flow_20261221_20261222.json` `speed.branch_last_commit_to_main_merge` |

바로잡은 기준값 37.12분을 분모로 한 단계별 비율(`flow_20261214_20261221.json` `speed.merge_wait_breakdown.stages`)입니다.

| 단계 | count | 중앙값(분) | p75(분) | p90(분) | 기준 중앙값 대비 |
| --- | --- | --- | --- | --- | --- |
| `branch_last_commit_to_builder_done` | 88 | 4.10 | 12.27 | 15.01 | 11.06% |
| `builder_done_to_review_dispatch` | 49 | 0.54 | 1.09 | 1.93 | 1.46% |
| `review_dispatch_to_review_done` | 49 | 1.81 | 2.86 | 7.32 | 4.88% |
| `last_done_to_main_merge` | 89 | 38.55 | 66.93 | 140.74 | 103.87% |
| `previous_merge_gap` | 89 | 28.90 | 54.35 | 113.79 | 77.86% |

`last_done_to_main_merge` 비율이 100%를 넘는 이유는 분자(연결된 병합 89건)와 분모(전체 병합 117건)의 표본이 다르기 때문이며, 연결된 부분집합의 중앙값이 전체 중앙값보다 깁니다. 병합 대기 기준값은 `branch_last_commit_to_main_merge` 37.12분으로 두고, 단계별 수치는 연결 표본 기준으로만 해석합니다.

---

## 3. 과업 (2): 자동 병합 실효 측정

입력은 `auto_merge_events.json` 과 위 흐름 지표 JSON 두 개입니다. Orca DB 와 주 저장소 git 을 직접 읽지 않았으므로 JSON 에 없는 개별 병합 시각·리뷰 완료 시각은 자료 부족으로 남깁니다.

### 3.1 실행 상태와 noop 비율

`auto_merge_events.json` `runs` 67, `status_counts`:

| 상태 | 건수 | 비율 |
| --- | --- | --- |
| `noop` | 61 | 91.04% |
| `failed` | 3 | 4.48% |
| `dry_run` | 2 | 2.99% |
| `completed` | 1 | 1.49% |
| 합계 | 67 | 100.00% |

자동 병합이 실제로 병합한 건수는 1건(`status_counts.completed` 1, `events` 의 completed 1건)입니다. noop 비율은 61/67 = 91.04% 입니다.

### 3.2 실제 병합·실패 이벤트

`auto_merge_events.json` `events` 에는 4건(completed 1, failed 3)만 상세가 있습니다. dry_run 2건과 noop 61건의 개별 시각·소요는 자료에 없습니다.

| 이벤트 키 | 상태 | 시작 ~ 종료 (UTC) | 소요 | 대상 브랜치 | 결과 |
| --- | --- | --- | --- | --- | --- |
| `.cache/orca_auto_merge/20261221T080120Z.json` | `failed` | 07:57:35Z ~ 08:01:20Z | 225초 | `kwanbum217/auto-merge-busy` | `level1_gate` 실패, `exit_code` 1, `verdict=fail`, 실패 게이트 `gate2_scope`, `gate6_worker_done` |
| `.cache/orca_auto_merge/20261221T112758Z.json` | `completed` | 11:24:51Z ~ 11:27:58Z | 187초 | `kwanbum217/merge-result-suite` | 병합 완료, `exit_code` 0, `cleanup_pending` false |
| `.cache/orca_auto_merge/20261221T115532Z.json` | `failed` | 11:37:59Z ~ 11:55:32Z | 1053초 | `kwanbum217/worker-launcher-tool` | `full_suite` 실패, 2 failed / 15247 passed / 43 skipped / 2 xfailed, 테스트 856.99초 |
| `.cache/orca_auto_merge/20261221T124523Z.json` | `failed` | 12:25:41Z ~ 12:45:23Z | 1182초 | `kwanbum217/worker-launcher-tool` | `full_suite` 실패, 2 failed / 15247 passed / 43 skipped / 2 xfailed, 테스트 962.74초 |

- completed 1건의 Task 연결: `builder_task_id` `task_5eb6a9933b49`, `review_task_id` `task_1419dbbe473e` (`events[...].merged[0]`).
- failed 3건의 실패 사유: `full_suite` 실패 2건(같은 브랜치 `kwanbum217/worker-launcher-tool`, 같은 `builder_task_id` `task_da19da627506`, 같은 `review_task_id` `task_7d37b8174a03`의 재시도), `level1_gate` 실패 1건(`kwanbum217/auto-merge-busy`, `builder_task_id` `task_8a4f303c53d9`, `review_task_id` `task_2299d0a92fe1`).
- 실패 2건의 `full_suite` 이전 단계 `level1_gate` 는 통과(`status=ok`)했고 `premerge` 누적 시간은 907.559초, 1013.617초였습니다.

### 3.3 리뷰 완료에서 병합까지 시간

| 구간/지표 | 12-14 ~ 12-21 (`flow_20261214_20261221.json`) | 12-21 ~ 12-22 (`flow_20261221_20261222.json`) |
| --- | --- | --- |
| `speed.merge_wait_breakdown.stages.last_done_to_main_merge` count | 89 | 23 |
| 중앙값(분) | 38.55 | 8.95 |
| p75(분) | 66.93 | 65.39 |
| p90(분) | 140.74 | 110.77 |
| `speed.branch_last_commit_to_main_merge` count / 중앙값(분) | 117 / 37.12 | 30 / 13.48 |
| `reviewed_merges` / `unreviewed_merges` | 49 / 40 | 18 / 5 |
| `review_dispatch_to_review_done` count / 중앙값(분) | 49 / 1.81 | 18 / 1.91 |
| `previous_merge_gap` count / 중앙값(분) | 89 / 28.90 | 23 / 19.37 |

한계:

- `last_done_to_main_merge` 는 리뷰가 있는 병합은 리뷰 완료에서, 리뷰가 없는 병합은 빌더 완료에서 병합까지를 합친 값입니다. 12-21 ~ 12-22 창은 23건 중 `reviewed_merges` 18건, `unreviewed_merges` 5건이 섞여 있고 JSON 에 리뷰 있는 병합만의 통계가 없어 리뷰 완료->병합 시간만 따로 낼 수 없습니다.
- 12-21 ~ 12-22 창은 12-21 00:00 UTC 부터 시작하지만 첫 자동 병합 실행은 12-21 07:57:35Z 에 시작했습니다. 등록 전 12-21 00:00 ~ 07:57 구간의 병합이 창에 포함되어 있어 자동 병합 등록 뒤 병합만 따로 분리할 수 없습니다.
- 두 창은 12-21 UTC 하루를 공유하므로 서로 독립 표본이 아닙니다.
- 자동 병합 실제 병합은 1건뿐이고 창 전체 병합도 30건(하루)입니다.

### 3.4 판정

현 자료만으로는 자동 병합이 병합 대기를 줄였다고 판정하지 않고 결론을 유보합니다. 관측 중앙값은 `last_done_to_main_merge` 38.55분 -> 8.95분, `branch_last_commit_to_main_merge` 37.12분 -> 13.48분으로 줄어드는 방향이지만, (a) 12-21 ~ 12-22 창에 자동 병합 등록 전 00:00 ~ 07:57 UTC 구간이 포함되고, (b) 리뷰 완료만의 값이 아니라 리뷰 없는 병합 5건이 섞였으며, (c) 표본이 하루 30건, 자동 병합 실제 병합 1건뿐이고, (d) p75·p90 은 `last_done_to_main_merge` 65.39분·110.77분, `branch_last_commit_to_main_merge` 71.24분·117.08분으로 꼬리가 크게 남아 있기 때문입니다. 같은 등록 후 구간만의 리뷰 있는 병합 표본을 확보하기 전에는 인과 효과로 단정하지 않습니다.

---

## 4. 다음 병목 제안

다음 병목으로 **직렬 병합 대기와 자동 병합 검증 실패로 인한 정체**를 제안합니다.

근거:

- 12-21 ~ 12-22 창에서 `previous_merge_gap` 중앙값 19.37분은 같은 창 `branch_last_commit_to_main_merge` 기준 중앙값 13.48분의 143.63%이고, `last_done_to_main_merge` 도 8.95분(66.37%)으로 남아 있습니다(`flow_20261221_20261222.json` `speed.merge_wait_breakdown.stages`).
- 자동 병합 67회 중 noop 이 61회(91.04%)로 대부분 할 일이 없었고, 실패 3건 중 2건은 같은 브랜치의 `full_suite` 실패로 각각 테스트 856.99초, 962.74초(`premerge` 907.559초, 1013.617초)를 쓰고도 병합하지 못했습니다(`auto_merge_events.json` `status_counts`, `events`). 이 실패 동안 해당 브랜치와 뒤 병합이 직렬로 대기했을 수 있습니다.

다음 과업은 launchd 실행 주기와 noop 91.04% 의 관계, `full_suite` 실패 2건의 실패 테스트가 어떤 것인지, 자동 병합 등록 뒤 병합만의 리뷰 완료->병합 분포를 원시 시각으로 측정해 직렬 대기와 검증 비용 중 어디를 먼저 줄일지 정하는 것입니다.
