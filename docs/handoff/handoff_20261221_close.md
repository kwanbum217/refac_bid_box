# 2026-12-21 세션 종료 인수인계

> **작성일**: 2026-12-21 KST
> **작성자**: 코디네이터(Claude Opus 5.5)
> **Run**: `run_cee81021662d`
> **이전 문서**: [`handoff_20261220_evening_close.md`](handoff_20261220_evening_close.md)
> **main**: `dfe13d5f` 기준, 원격 반영. main CI 는 `47f9bf2b` 에서 Windows 포함 전부 성공

---

## 1. 결과 요약

밤사이 판정 엔진 작업(독소조항·적격심사·배정)을 마치고, 낮에는 "브랜치 마지막 커밋 → main 병합" 대기를 줄이는 작업을 했다. 리뷰 pass 브랜치를 10분 간격으로 자동 병합하는 launchd 작업이 등록되어 돌고 있다.

### 1.1 판정 엔진(12-20 밤 ~ 12-21 새벽)

| 갈래 | 결과 | 커밋 |
| --- | --- | --- |
| 업종 독소조항 미탐 3건 | 10조항 1.00 | `ec0567f9` |
| 적격심사 판정 오류 10건, P1 오탐 필터 | 218/240, 오탐 0. 남은 22건은 원문 신호 없음(상한) | `d7ca1ab5`, `d28d8803`, `c5f3c7b4` |
| 계약기간 값 추출 | 68/68 | `2294793e` |
| 충북문화재단 정정 공고 분모 제외 | 사용자 결정. 키 배정 100% | `89be3aab` |

### 1.2 병합 경로 개선(12-21 낮)

| 갈래 | 효과 | 커밋 |
| --- | --- | --- |
| 전량 시험 xdist 병렬 기본(상한 4) | 681초 → 약 165~210초 | `e41bfdca` |
| 병합 대기 단계 분해, Task 연결 보강 | 병목은 리뷰 완료 → main 병합(중앙값 47.8분) | `21925c29`, `5cdf22bb` |
| 워커 완료 가드(검증 실패·tree 변경 시 전송 거부) | Stop 훅 대신 채택 | `537477e2` |
| e2e 공유 사용자 자격 상태 누수 | 병합 게이트 간헐 실패 제거 | `1acaeca5` |
| 게이트 6 전량 시험 기록 재사용, 병합 단계별 계측 | 병합 1건 11~13분 → 재사용 시 25~67초 | `c81ff9e8` |
| 리뷰 pass 자동 병합(`scripts/orca_auto_merge.py`) | 브랜치·커밋은 빌더 보고서 값, 리뷰 뒤 커밋 있으면 제외 | `33ffa0de`, `cb7b5125` |
| 자동 병합 launchd, 실행 중 판정 오탐 수정 | `ops/launchd/com.refacbidbox.auto-merge.plist` | `22b87fc7` |
| launchd 게이트 Capsule 오판 수정, 게이트 실패 JSON 저장 | `.cache/merge_chain/` | `80212e87` |
| Windows 잠금 수정, 흐름 지표 git 기간 해석 수정 | main CI 복구 | `32858811`, `47f9bf2b` |
| 자동 병합 알림 축소, worker-start 워커 완료 전송 지원 | 상태 변화·병합·실패 때만 알림 | `dfe13d5f` |

---

## 2. 결정과 이유

| 결정 | 이유 |
| --- | --- |
| 병합 대기 100배 단축은 불가, 5배 목표 | 병목은 사람 확인 대기(리뷰 완료 → 병합)라 자동화가 유일한 큰 축 |
| Stop 훅 대신 워커 완료 전송 가드 | 워커 CLI 가 여럿이라 훅을 공통으로 걸 수 없다. 전송 지점 하나를 막는 편이 확실 |
| 리뷰 pass 자동 병합을 launchd 10분 간격으로 등록(사용자 승인) | 한 회차 최대 1건, 실패 시 정지, 판정 승격 경로 제외 |
| 리뷰 뒤 새 커밋이 있는 브랜치는 자동 병합 제외 | 리뷰 없이 재작업한 브랜치가 예전 pass 로 병합되는 것을 막는다. 리뷰 뒤 main 을 합친 브랜치는 코디네이터가 직접 병합 |
| Windows 잠금 시험 수정의 TDD 면제는 승인받았으나 쓰지 않음 | 같은 브랜치의 흐름 지표 수정이 기준 코드에서 실패하는 시험을 가져 게이트 11 을 면제 없이 통과 |

---

## 3. 실패한 시도와 함정

| 사실 | 대처 |
| --- | --- |
| 전량 시험 동시 실행으로 스왑 고갈(load 46), Chrome·Orca 먹통 | 재부팅. 전량 시험은 겹치지 않게 1대씩. 병합 전 `pgrep -f "[p]ytest tests/ -q"` 확인 |
| 같은 워크트리에서 리뷰어가 `orca.capsule` 을 리뷰 Capsule 로 덮음 → launchd 자동 병합이 리뷰 Capsule 로 게이트를 돌려 실패 | 자동 병합이 빌더 Capsule 을 명시. 수동 병합도 항상 `--capsule` 에 빌더 Capsule |
| git `--since=YYYY-MM-DD` 는 그날의 현재 시각으로 해석 → KST 18:37 이후 흐름 지표 시험 실패, 실제 지표도 시작일 병합 누락 | 시각·시간대 포함 인자로 수정(`8c55c5bf`). **12-21 09:00 주간 원장 값은 이 결함의 영향을 받았을 수 있다** |
| Windows `msvcrt.locking` 은 현재 위치 바이트를 잠그고 잠긴 바이트는 같은 프로세스도 읽기·쓰기 불가 | 잠금·해제 전 위치 0, 메타데이터는 `.info` 파일 |
| 실행 중 판정이 명령줄 문자열만 보고 셸·조상 프로세스를 잡음 | python 이 스크립트를 실제 실행할 때만 차단, 조상 제외 |
| worker-start 감독 경로에는 dispatch capability 토큰이 없어 완료 가드가 거부 | `dfe13d5f` 에서 worker-show 로 감독 Dispatch 확인 시 토큰 없이 전송 |
| 병합 체인 전량 시험은 병합 결과가 아니라 **브랜치 트리**에서 돈다 | main 보다 뒤처진 브랜치의 결합 상태는 병합 후 main CI 가 처음 검증한다. 다음 개선 후보 |
| 대기 스크립트를 `&` 로 띄움, 대기 스크립트 중복 기동 | 그 프로세스만 종료하고 run_in_background 로 재기동 |
| 빌더 터미널을 Task 완료 전에 닫아 "워커 유실" 경보 | worker_done 대체 보고(handoff)면 task-update completed 뒤에 닫는다 |

---

## 4. 운영 중인 자동화

| 대상 | 내용 |
| --- | --- |
| `com.refacbidbox.auto-merge` | 10분 간격 `scripts/orca_auto_merge.py --run-id run_cee81021662d --once --notify <핸들>`. 로그·결과·알림 상태는 `.cache/orca_auto_merge/` |
| `com.refacbidbox.judge-autopilot` | 기존 그대로 |
| `com.refacbidbox.flow-metrics` | 기존 그대로(월요일 09:00) |

**새 코디네이터 세션에서 할 일**: 알림 핸들은 세션마다 바뀐다. `ops/launchd/com.refacbidbox.auto-merge.plist` 의 `--notify` 다음 값을 새 `ORCA_TERMINAL_HANDLE` 로 바꾸고 아래를 실행한다. 바꾸지 않아도 병합은 계속되고 알림만 도달하지 않는다.

```bash
launchctl bootout gui/$(id -u)/com.refacbidbox.auto-merge
cp ops/launchd/com.refacbidbox.auto-merge.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.refacbidbox.auto-merge.plist
```

Run 을 바꾸면 `--run-id` 도 함께 바꾼다. 일시 중지는 `bootout` 한 줄이다.

---

## 5. 다음 과업 후보

- 병합 체인 전량 시험을 병합 결과 트리에서 돌리기(현재는 브랜치 트리).
- 12-21 주간 흐름 지표 원장을 수정된 `flow_metrics.py` 로 다시 계산해 병합 대기 기준값을 바로잡기.
- 자동 병합 실효 측정: 다음 리뷰 pass 브랜치부터 리뷰 완료 → main 병합 시간을 원장으로 확인.
- 워커 런처(`.cache/coord_20261218/launch_pi_cp.sh`)를 저장소 도구로 옮기기.
- `docs/context/CURRENT_STATE.md` 의 "4개 업종 기관 기준 E 26건 중 10건 미등록" 문구를 실제 상태와 대조.

---

## 6. 정리 상태

| 대상 | 상태 |
| --- | --- |
| 워커 | 0대. 모두 회수 |
| 워크트리 | 이 인수인계 브랜치 하나만 남음(병합 뒤 제거) |
| 제거한 워크트리 증거 | `.orca/evidence/wt_*`, `.cache/worktree_archive_20261220/` |
| 다른 프로젝트 세션 | 건드리지 않음 |
