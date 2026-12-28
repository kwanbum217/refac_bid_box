# 시스템 기능 점검표 운영

> **작성일**: 2026-12-28
> **수정일**: 2026-12-28
> **목적**: `config/system_checklist.yaml` 의 기능·성능·데이터 무손실 항목을 병합 전 점검과 주간 전체 점검에 연결하는 방법을 정리합니다.

---

## 0. 세 시점 요약

| 시점 | 범위 | 실행 주체 | 실행 방식 |
| --- | --- | --- | --- |
| 병합 전 (`pre_merge`) | 고친 파일과 이어진 `command` 항목만 | `scripts/orca_merge_chain.py` | 병합 결과 트리에서 경고 전용 실행. `http`·`manual` 은 실행하지 않고 `배포 직후 확인할 항목`으로 남김 |
| 배포 직후 (`post_deploy`) | 핵심 화면·API (`http`·`manual`) | 사람 또는 `web-platform-launch` 스킬 절차 | 서버 기동 뒤 `run --stage post_deploy --all --json` |
| 주간 (`weekly`) | 전체 항목(느린 측정 포함) | LaunchAgent (`com.refacbidbox.system-checklist`) | 매주 월요일 10:00 `run --stage weekly --all --json` |

## 1. 구성

| 파일 | 역할 |
| --- | --- |
| `config/system_checklist.yaml` | 항목 목록 정본. `id`, `area`, `title`, `stages`, `paths`, `needs`, `kind`, `command`·`method`·`url`, `slow` 를 정의합니다. |
| `scripts/system_checklist.py` | 목록 검증, 고친 파일과 이어진 항목 선택, 단계별 실행과 기록을 담당합니다. |
| `scripts/orca_merge_chain.py` | 병합 결과 트리에서 `pre_merge` `command` 항목을 경고 전용으로 실행합니다. |
| `scripts/install_system_checklist_launchd.py` | plist 템플릿의 `__UV__`·`__REPO_ROOT__` 를 절대 경로로 채우고 로그 폴더를 만든 뒤 LaunchAgent 를 등록합니다. `--dry-run` 은 `launchctl` 을 부르지 않고 채운 plist 만 출력합니다. |
| `ops/launchd/com.refacbidbox.system-checklist.plist` | 매주 월요일 10:00 주간 전체 점검 LaunchAgent 템플릿입니다. |

## 2. 실행기 사용법

```sh
python3 scripts/system_checklist.py list
python3 scripts/system_checklist.py check
python3 scripts/system_checklist.py select --base main
python3 scripts/system_checklist.py run --stage pre_merge --base main --json
python3 scripts/system_checklist.py run --stage post_deploy --all --json
python3 scripts/system_checklist.py run --stage weekly --all --json
```

- `--kinds`(별칭 `--kind`)로 `http`, `command`, `manual` 중 실행할 종류를 고를 수 있습니다. 값을 주지 않은 기존 실행의 선택·결과·종료 코드는 그대로입니다.
- 항목 결과는 `pass`, `fail`, `undetermined`, `manual` 중 하나이며 기록은 `.cache/system_checklist/<시각>-<단계>.json` 에 남습니다.
- 종료 코드는 전부 통과 `0`, fail 있음 `1`, 입력·목록 오류 `2`, fail 없이 undetermined·manual·unmapped 가 남으면 `3` 입니다.
- 느린 측정 항목(`slow: true`)은 `pre_merge` 에서 실행하지 않고 주간 점검에서 실행합니다.
- `http`·`manual` 항목은 병합 전에 실행하지 않습니다. 병합 전 실행은 `command` 종류만 실행하며 항목별 120초, 합쳐서 120초가 제한입니다.

## 3. 병합 전 점검 연동

`scripts/orca_merge_chain.py` 는 병합 결과 트리에서 전량 시험을 실행하는 단계 옆에서 기능 점검표를 경고 전용으로 확인합니다.

- 실행기 `scripts/system_checklist.py` 와 목록 `config/system_checklist.yaml` 은 병합 결과 트리에서 먼저 찾고, 없으면 주 저장소의 것을 씁니다. 둘 중 하나가 없거나 목록이 깨져 있으면 이유를 `WARN` 으로 남기고 병합은 계속합니다.
- 고친 파일은 주 저장소에서 `git diff --name-only <base>...<branch>` 로 구한 뒤 `--stage pre_merge --files ... --kinds command --json` 으로 넘깁니다. `--batch` 병합은 포함된 모든 브랜치의 고친 파일을 합쳐 한 번만 실행하고 `branches` 에 포함된 브랜치 이름을 모두 적습니다.
- `http` 와 `manual` 항목은 실행하지 않고 `배포 직후 확인할 항목`으로 이름과 실행 명령을 경고 줄과 결과에 남깁니다.
- 명령 항목은 항목별 120초, 합쳐서 120초를 넘기면 남은 항목을 판정 불가로 남기고 병합을 막지 않습니다. 결과를 정리할 시간 15초를 더 주고, 그 뒤에도 끝나지 않으면 강제 종료합니다.
- 결과는 병합 결과 JSON 의 `system_checklist` 칸, 사람이 읽는 출력의 `WARN 기능 점검표: ...` 줄, 주 저장소 `.cache/system_checklist/merge_warnings.jsonl` 한 줄에 남습니다. 세 곳의 칸 이름은 `checked_at`, `branch`(묶음은 `branches`), `base`, `branch_commit`, `merge_tree`, `status`, `reason`, `items`, `post_deploy`, `warnings`, `elapsed_seconds` 로 같습니다. 점검 시점에는 병합 커밋이 없으므로 `merge_commit` 대신 브랜치 커밋 `branch_commit` 과 병합 결과 트리 `merge_tree` 를 씁니다.
- 점검 기록은 주 저장소에 저장하고 병합 결과 임시 작업 트리에는 남기지 않습니다. 기록 저장이 실패해도 경고만 남기고 병합을 막지 않습니다. 전량 시험과 병합 증거 기록은 기능 점검표 점검 때문에 바뀌지 않습니다.

## 4. 주간 자동 실행

`ops/launchd/com.refacbidbox.system-checklist.plist` 는 매주 월요일 10:00(기기 현지 시간)에 `uv run python scripts/system_checklist.py run --stage weekly --all --json` 을 한 번 실행하고 결과와 로그를 `.cache/system_checklist/` 에 남깁니다.

### 4.1 등록

```sh
uv run python scripts/install_system_checklist_launchd.py --dry-run
uv run python scripts/install_system_checklist_launchd.py
```

설치 스크립트는 `uv` 절대 경로와 저장소 절대 경로로 `__UV__`·`__REPO_ROOT__` 를 채우고 `.cache/system_checklist` 로그 폴더를 만든 뒤 `launchctl bootout` 과 `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.refacbidbox.system-checklist.plist` 를 실행합니다. `--dry-run` 은 `launchctl` 을 부르거나 LaunchAgents 에 쓰지 않고 채운 plist 만 출력합니다. `WorkingDirectory` 와 `StandardOutPath`·`StandardErrorPath` 도 실제 저장소 절대 경로로 채워집니다. 결과 기록은 실행기가 `.cache/system_checklist/<시각>-weekly.json` 에 남깁니다.

### 4.2 해제

```sh
launchctl bootout gui/$(id -u)/com.refacbidbox.system-checklist
rm -f ~/Library/LaunchAgents/com.refacbidbox.system-checklist.plist
```

### 4.3 수동 실행

```sh
launchctl kickstart -k gui/$(id -u)/com.refacbidbox.system-checklist
uv run python scripts/system_checklist.py run --stage weekly --all --json
```

- 서버가 필요한 `http`·`manual` 항목은 Docker 서버를 띄운 뒤 실행합니다. 절차는 `.agents/skills/web-platform-launch/SKILL.md` 를 따릅니다.
- 주간 항목은 느린 측정 항목을 포함합니다. 조용하지 않은 호스트에서 측정 보류 종료 코드가 나면 `undetermined` 로 남고 통과로 세지 않습니다.

## 5. 경고에서 차단으로 바꿀 때 볼 숫자

병합 전 점검은 처음 1~2주 동안 경고만 남깁니다. 차단으로 바꿀지는 아래 숫자를 `.cache/system_checklist/merge_warnings.jsonl` 과 병합 결과 JSON 의 `system_checklist` 칸에서 확인해 정합니다.

| 볼 숫자 | 보는 곳 | 판단 기준 예시 |
| --- | --- | --- |
| 점검 줄 수와 `status: warn` 비율 | `merge_warnings.jsonl` 의 `status`, `warnings` | 경고가 거의 없는 동안은 경고 전용 유지 |
| 실행기 오류·목록 오류·기록 실패 건수 | `warnings` 의 `실행기 없음`·`목록 파일`·`점검 기록 저장 실패` 문구 | 환경 문제가 반복되면 차단 전 인프라 정리 |
| `fail`·`undetermined`·시간 초과 항목 수와 id | `items[].status`, `items[].reason`, `warnings` | 같은 항목이 반복 실패할 때만 `command` 항목 차단 후보로 검토 |
| 이어진 항목 없음 횟수 | `warnings` 의 `고친 파일과 이어진 항목 없음` | 매핑 누락이 잦으면 목록 `paths` 보강 |
| 배포 직후 확인 항목 누락 여부 | `post_deploy`, `warnings` 의 `배포 직후 확인할 항목` | 배포 후 확인 절차가 지켜지는지 점검 |
| 병합 전 점검 걸린 시간 | `elapsed_seconds` | 120초 제한에 가깝게 반복되면 실행 항목 정리 |

## 6. 관련 문서

- `.agents/skills/platform-health-checklist/SKILL.md`
- `.agents/skills/web-platform-launch/SKILL.md`
- `docs/ops/multi_agent_setup.md`
