# launchd 자동 병합 Level 1 게이트 오판 원인과 수정

> **작성일**: 2026-12-21
> **수정일**: 2026-12-21
> **상태**: active
> **관련**: `scripts/orca_auto_merge.py`, `scripts/orca_merge_chain.py`,
> `scripts/orca_level1_gate.py`, `scripts/orca_contract.py`,
> `ops/launchd/com.refacbidbox.auto-merge.plist`

---

## 1. 증상

2026-12-21 17:01 KST 에 `launchd`(`com.refacbidbox.auto-merge`)가 실행한
`scripts/orca_auto_merge.py --once` 가 리뷰 pass 브랜치
`kwanbum217/auto-merge-busy` 를 `scripts/orca_merge_chain.py` 로 병합하다
Level 1 게이트에서 멈췄다.

- 소요 시간: `level1_gate` 190.644초
- 실패 게이트: `gate2_scope`, `gate6_worker_done`
- `gate2_scope`: 허용 범위 초과 파일 5건 (브랜치 변경 파일 5건 전부)
- `gate6_worker_done`: 위반 14건
- 같은 브랜치·같은 원 빌더 Capsule 로 코디네이터가
  `scripts/orca_level1_gate.py` 를 직접 실행하면 pass 였고,
  `scripts/orca_merge_chain.py` 도 코디네이터 셸에서는 50초 만에 병합에 성공했다.
- merge_chain 은 게이트 JSON 을 보존하지 않아 실패 시점에는
  `stopped.detail` 한 줄만 남았다.

---

## 2. 원인

### 2.1 병합 체인이 워크트리 `orca.capsule` 설정을 신뢰함

`scripts/orca_auto_merge.py` 는 리뷰 대상 Task 의 원 빌더 보고서에서
`builder_capsule`(주 저장소 `.orca/capsules/<builder>/capsule.yaml`)을 이미
계산해 `candidates` 에 남기고 있었지만, `scripts/orca_merge_chain.py` 에는
`--capsule` 을 넘기지 않았다.

`orca_merge_chain.py` 의 `resolve_capsule()` 은 명시 Capsule 이 없으면
워크트리의 `git config --worktree orca.capsule` 를 읽는다. 리뷰어 Task 가 같은
워크트리에서 실행되면 이 값이 리뷰 Capsule 로 덮일 수 있다. 그 상태에서는
다음 두 실패가 동시에 설명된다.

1. `gate2_scope`: Capsule 의 `allowed_write_files` 가 비어 있어 브랜치 변경
   파일 5건이 전부 범위 초과로 잡힌다.
2. `gate6_worker_done`: Capsule 의 `report_path` 가 원 빌더의
   `ORCA_WORKER_DONE_V2` 보고서가 아닌 다른 JSON 을 가리켜 필수 필드 누락,
   변경 파일 불일치, blocked 격하가 합산되어 위반 14건이 된다. 검증 명령도
   다시 실행되어 190초가 걸렸다.

코디네이터가 직접 실행한 게이트와 병합 체인은 같은 브랜치·같은 **원 빌더
Capsule** 을 명시해 pass 였으므로, launchd 고유의 환경 변수만의 문제가 아니라
**launchd 경로에서 Capsule 을 워크트리 가변 설정으로 다시 해석한 것**이
직접 원인이다. 다만 launchd 는 로그인 셸의 `VIRTUAL_ENV`, `UV_*`, `GIT_*`,
`PYTHONPATH`, 로케일을 물려주지 않고 부모 `uv run` 이 남긴 값도 자식에게
그대로 전달되므로, 아래 환경 정규화를 함께 적용해 어느 실행 경로에서도 같은
판정이 나오게 했다.

### 2.2 게이트·병합 체인 자식 프로세스 환경이 호출자에 따라 달라짐

`orca_merge_chain.py`, `orca_level1_gate.py`, `orca_contract.py` 는
`subprocess.run()` 에 환경을 명시하지 않아 다음 값이 그대로 전달되었다.

- `VIRTUAL_ENV`, `UV_RUN_RECURSION_DEPTH` (바깥 `uv run` 이 주입)
- `GIT_DIR`, `GIT_WORK_TREE`, `GIT_CONFIG_*` (상위 셸이 git 설정을 오염시킬 수 있음)
- `PYTHONPATH`, `PYTHONHOME` (워크트리 밖 모듈이 섞일 수 있음)
- `LANG`/`LC_*` (launchd 는 `ko_KR.UTF-8`, 코디네이터는 `en_US.UTF-8`)

---

## 3. 수정 내용

| 파일 | 변경 |
| --- | --- |
| `scripts/orca_auto_merge.py` | `merge_chain_capsule(candidate)` 로 원 빌더 Capsule 을 고정하고 `run_merge_chain(..., capsule=...)` 가 `--capsule` 으로 전달. git·병합 체인 자식에 정규화 환경 전달 |
| `scripts/orca_merge_chain.py` | Level 1 게이트 실패 시 게이트 JSON 전문을 주 저장소 `.cache/merge_chain/<UTC>_<브랜치 slug>_level1.json` 에 저장하고 `stopped.level1_gate_json` 과 `detail` 에 경로 기록. 성공 시에는 남기지 않음. `_run` 에 정규화 환경 적용 |
| `scripts/orca_contract.py` | `normalized_subprocess_env()` 추가. `VIRTUAL_ENV`, `UV_RUN_RECURSION_DEPTH`, `GIT_*` 설정, `PYTHONPATH`, `LC_*` 를 제거하고 `LANG=LC_ALL=en_US.UTF-8`, `PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8` 을 고정. git 호출과 검증 명령 재실행에 적용 |
| `scripts/orca_level1_gate.py` | 모든 하위 프로세스(테스트·린터·규칙 검증·게이트 11)에 `normalized_subprocess_env()` 적용 |
| `ops/launchd/com.refacbidbox.auto-merge.plist` | `LC_ALL=en_US.UTF-8`, `PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8` 추가 |

실패 JSON 파일 이름 예:

```text
.cache/merge_chain/20261221T080120Z_kwanbum217-auto-merge-busy_level1.json
```

결과 JSON 의 정지 정보 예:

```json
{
  "stopped": {
    "branch": "kwanbum217/auto-merge-busy",
    "step": "level1_gate",
    "detail": "exit=1; verdict=fail; ...; gate_json=/.../.cache/merge_chain/..._level1.json",
    "level1_gate_json": "/.../.cache/merge_chain/..._level1.json"
  }
}
```

---

## 4. 재현과 검증

### 4.1 직접 게이트 환경 비교

이 작업 브랜치를 대상으로 같은 인자에 대해 두 환경에서
`scripts/orca_level1_gate.py` 를 실행해 판정을 비교했다.

```bash
# 코디네이터 환경
.venv/bin/python scripts/orca_level1_gate.py \
  --base main --branch kwanbum217/auto-merge-env --repo . \
  --capsule .orca/capsules/task_auto_merge_launchd_env_20261221/capsule.yaml \
  --tests tests/test_auto_merge_launchd_env_20261221.py \
  --tests tests/test_orca_merge_chain.py \
  --verify "uv run mypy src" --strict --json

# launchd 최소 환경
env -i \
  PATH="/Applications/Orca.app/Contents/Resources/bin:/opt/homebrew/bin:/usr/local/bin:/Users/kwanbum/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
  HOME="$HOME" LANG="ko_KR.UTF-8" \
  .venv/bin/python scripts/orca_level1_gate.py \
  --base main --branch kwanbum217/auto-merge-env --repo . \
  --capsule .orca/capsules/task_auto_merge_launchd_env_20261221/capsule.yaml \
  --tests tests/test_auto_merge_launchd_env_20261221.py \
  --tests tests/test_orca_merge_chain.py \
  --verify "uv run mypy src" --strict --json
```

수정 전에는 같은 Capsule 을 명시하면 두 환경 모두 같은 판정이었고, launchd
경로에서만 Capsule 이 워크트리 설정으로 바뀌며 불일치가 재현되었다. 수정 뒤에는
`--capsule` 을 자동 병합이 명시적으로 고정하고 자식 환경이 정규화되어 두 실행
경로가 같은 판정을 낸다.

### 4.2 추가 시험

- `tests/test_orca_merge_chain.py`: 워크트리 `orca.capsule` 이 다른 Capsule 을
  가리켜도 명시 Capsule 을 쓰는지, Level 1 실패 시 `.cache/merge_chain` 에
  JSON 전문·`stopped.level1_gate_json` 을 남기고 성공 시 남기지 않는지,
  자식 환경에서 `VIRTUAL_ENV`·`UV_RUN_RECURSION_DEPTH`·`GIT_*`·`PYTHONPATH`
  가 제거되는지 확인한다.
- `tests/test_auto_merge_launchd_env_20261221.py`: `merge_chain_capsule()` 이
  원 빌더 Capsule 을 고정하는지, `run_merge_chain()` 이 `--capsule` 과 정규화
  환경을 전달하는지 확인한다.

### 4.3 남은 운영 조치

- 변경된 plist 를 `~/Library/LaunchAgents/` 로 다시 복사하고
  `launchctl bootout` -> `bootstrap` 으로 재등록해야 새 환경 변수가 반영된다.
- 다음 launchd 실행에서 Level 1 이 실패하면 이제
  `.cache/merge_chain/` 의 Level 1 JSON 으로 실패 게이트 원문을 바로 확인할 수 있다.
