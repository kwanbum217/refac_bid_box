# Git 브랜치 전략

> **작성일**: 2026-07-31
> **정정일**: 2026-08-01
> **갱신일**: 2026-12-22
> **버전**: v1.3.0
> **상태**: 운용 중

본 저장소는 **1인 작업**입니다. 리뷰어가 없어 Pull Request 와 `dev` 통합 브랜치를 두지 않습니다.
초판에 기술되어 있던 `dev` 기반 PR 모델은 실제로 운용된 적이 없어 정정했습니다.

---

## 1. 브랜치 모델

| 브랜치 | 용도 | 규칙 |
| --- | --- | --- |
| `main` | 운영 반영 가능 안정 버전 | 직접 작업·커밋 금지, 작업 브랜치 병합으로만 갱신 |
| `feature/*` | 개별 기능 개발 | `main`에서 분기 |
| `refactor/*` | 리팩토링 단위 작업 | `main`에서 분기 |
| `phase/*` | Phase 단위 작업 | `main`에서 분기 |
| `fix/*` | 버그 수정 | `main`에서 분기 |
| `docs/*` | 문서 작업 | `main`에서 분기 |

---

## 2. 브랜치 명명 규칙

```
feature/retraining-trainer
refactor/restore-original-parity
phase5/retraining-pipeline
fix/db-connection-timeout
docs/migration-runbook
```

---

## 3. 커밋 메시지 규칙

형식: `type: subject`

| type | 용도 |
| --- | --- |
| `feat` | 새 기능 |
| `fix` | 버그 수정 |
| `docs` | 문서 |
| `refactor` | 리팩토링 (기능 변경 없음) |
| `chore` | 빌드, 설정, 의존성 |
| `test` | 테스트 추가/수정 |
| `ci` | CI 구성 |
| `merge` | 브랜치 병합 |

예:
```
feat: LightGBM 기반 재학습 트레이너 추가
fix: features 모듈의 하드코딩된 DEFAULT_INST_RATE 제거
docs: Phase 5 재학습 파이프라인 설계서 추가
```

- 이모지 사용 금지.
- type은 영어 소문자 필수 (`feat`, `fix`, `docs`, `refactor`, `chore`, `test`, `ci`, `merge`).
- subject는 한국어 필수 (한글 음절 U+AC00~U+D7A3 최소 1자 포함).

---

## 4. 병합 프로세스 (PR 없음)

### 4.1 사전 준비: Git Hook 설치
`prepare-commit-msg` 훅이 활성화되어 있어야 `git merge` 시점에 게이트가 정상 동작하며, `commit-msg` 훅으로 커밋 메시지 규약 위반을 차단합니다.

> **설치 환경 주의사항**: Git 훅 설치는 반드시 **주 저장소(main repository) 루트**에서 실행해야 합니다. 격리 워크트리(worktree)에서 실행할 경우 생성되는 `.git/hooks/prepare-commit-msg` 내부의 `INSTALL_PYTHON` 경로가 워크트리의 가상환경(`.venv`)을 가리키게 되어, 작업 완료 후 워크트리를 삭제했을 때 훅이 깨지는 현상이 발생합니다.

```bash
# 주 저장소 루트에서 pre-commit, prepare-commit-msg, commit-msg 훅을 모두 설치
uv run pre-commit install --hook-type pre-commit --hook-type prepare-commit-msg --hook-type commit-msg
# 또는
python3 scripts/premerge_full_suite_gate.py --install-hooks
```

#### 훅 미설치 시 현상 및 자동 검출
- **미설치 시 현상**: `prepare-commit-msg` 훅이 설치되지 않으면 `merge_verified_branch.py` 헬퍼를 거치지 않고 수동으로 `git merge --no-ff`를 실행할 때 전량 테스트 증거 유무와 무관하게 병합이 통과(fail-open)됩니다.
- **자동 검출**: `scripts/validate_agent_rules.py`가 `.pre-commit-config.yaml`의 모든 `stages`를 읽어 대응하는 `.git/hooks/<stage>` 파일의 실존 및 실행 권한을 검사합니다. 실패 시 아래 설치 명령을 그대로 출력합니다.
  `uv run pre-commit install --hook-type pre-commit --hook-type prepare-commit-msg --hook-type commit-msg`
- **CI 예외**: CI는 훅을 설치하지 않으므로 표준 환경변수 `CI=true`인 경우에만 이 로컬 훅 검사를 건너뜁니다. 로컬 실행에서 임의 환경변수로 검사를 끄는 용도는 지원하지 않습니다.
- **워크트리 준비**: `scripts/orca_prepare_worktree.py`는 설정의 모든 stage를 확인·설치하며, 설치 명령은 주 저장소 루트에서 실행하여 워크트리 제거 후에도 훅이 깨지지 않게 합니다.

### 4.2 병합 단계
1. `main`에서 작업 브랜치 분기.
2. 작업 브랜치에서 커밋·푸시.
3. 작업 브랜치(또는 워크트리)에서 전량 테스트를 실행하여 증거를 기록합니다.
   ```bash
   python3 scripts/premerge_full_suite_gate.py --record
   ```
   이 명령은 `uv run pytest tests/ -q -m 'not data_assets'`를 실행하고 `git rev-parse --git-common-dir`를 기반으로 주 저장소의 공통 `.cache/premerge_full_suite_evidence.json`에 현재 커밋 SHA와 전량 테스트 통과 증거를 기록합니다. 워크트리에서 실행해도 주 저장소 공통 캐시에 기록되므로 주 저장소 병합 훅에서 즉시 공유됩니다. 개별 파일이나 하위 집합만 실행된 부분 테스트 증거는 게이트에서 기각됩니다.
   Level 1 strict 통과 증거도 같은 자리에서 기록합니다. `--strict` 판정이 `pass` 일 때만 기록되며, 검증 대상 커밋의 전체 SHA가 주 저장소 공통 `.cache/level1_strict_evidence.json`에 남습니다. 판정이 `fail`이면 파일을 쓰지 않으므로 기존 증거가 유지됩니다.
   ```bash
   python3 scripts/orca_level1_gate.py --base main --branch <작업브랜치> --repo <워크트리경로> --capsule <Capsule 경로> --strict --record-evidence
   ```
4. strict `finalize`와 Level 1 PASS가 기록된 JSON 증거를 생성합니다. 증거에는 `execution_mode: strict`, source/target branch, 그리고 검증한 source commit이 포함되어야 하며 helper는 현재 source ref와 대조한 뒤 검증된 불변 commit SHA를 `git merge` 인자로 사용합니다. 병합은 아래 helper로만 실행하며, 증거 누락·실패·재사용 시 helper는 `git merge`를 호출하지 않습니다.
   - 테스트 전량 통과 (`pytest`)
   - `python scripts/validate_agent_rules.py` 통과
   - 데이터 무손실 영향 시 [migration/](../migration/) 검증 결과 확인
5. 담당자 확인 후 `main`으로 병합. 작업 단위를 이력에 남기기 위해 helper가 `--no-ff`를 사용합니다.
   - `main` 브랜치 병합 커밋 생성 시 pre-commit의 `prepare-commit-msg` 훅인 [`scripts/premerge_full_suite_gate.py`](../../scripts/premerge_full_suite_gate.py)가 자동 실행됩니다.
   - 훅 내부에서는 commit source가 `merge`인지 확인하고, `MERGE_HEAD`로 대상 커밋을 확인하여 주 저장소 공통 `.cache/premerge_full_suite_evidence.json`을 검증합니다. 일반 커밋(`message`, `template`, `commit`, `squash` 등)은 즉시 통과하므로 개발 속도에 영향이 없습니다.
   - 전량 테스트 통과 증거가 없거나, 개별 파일만 돌린 부분 테스트 증거이거나, 증거의 커밋 해시가 병합 대상 커밋과 다르거나, 테스트 종료 코드가 0이 아닌 경우 fail-closed 방식으로 병합이 즉시 차단됩니다.
   - 같은 시점에 [`scripts/premerge_level1_gate.py`](../../scripts/premerge_level1_gate.py)가 Level 1 strict 증거의 `commit`을 `MERGE_HEAD`와 대조합니다. 증거가 없거나 다른 커밋의 증거이거나 `strict`가 `true`가 아니거나 `verdict`가 `pass`가 아니면 fail-closed 방식으로 병합이 즉시 차단됩니다.
   - 비상 시 단일 우회 수단으로 `BYPASS_PREMERGE_FULL_SUITE_GATE=1` 환경변수를 사용할 수 있으며 사용 시 stderr에 경고가 출력됩니다.
   - Level 1 게이트도 같은 방식으로 `BYPASS_PREMERGE_LEVEL1_GATE=1` 환경변수로만 우회할 수 있으며 사용 시 stderr에 경고가 출력됩니다.
6. 병합 후 `main` 푸시.

```bash
git checkout -b feature/example
# 작업, 커밋
git push origin feature/example

# 1) 전량 테스트 증거 기록 (워크트리에서도 주 저장소 공통 위치에 기록됨)
python3 scripts/premerge_full_suite_gate.py --record

# 2) main 체크아웃 및 검증 기반 병합 (prepare-commit-msg 게이트 자동 검증)
git checkout main
python3 scripts/merge_verified_branch.py \
  --source-branch feature/example \
  --target-branch main \
  --finalize-evidence <strict-finalize-evidence.json> \
  --message "merge: <요약>"
git push origin main
```

> Pull Request 는 생성하지 않습니다. 에이전트도 이 규칙을 따릅니다.

### 4.3 병합 묶기와 CI 비차단 확인 (2026-09-13 합의)

병합 한 번에 로컬 전량 테스트 약 2분과 GitHub CI 약 5.5분이 듭니다. 원격에는 `main` 만 푸시하므로 모든 병합이 전체 CI 를
돌립니다.

| 규칙 | 내용 |
| --- | --- |
| 병합 묶기 | 코드·문서·인수인계·`CURRENT_STATE` 의 `source_commit` 갱신을 작업 브랜치 하나에 넣고 한 번 병합합니다. 문서만의 별도 병합, `source_commit` 전용 병합을 만들지 않습니다 |
| `source_commit` | 병합 직전 `main` HEAD 값으로 **작업 브랜치에서** 갱신합니다. 병합 커밋을 `--amend` 로 고치지 않습니다(사전 병합 훅이 거부하고, 남은 스테이징이 로컬 규칙 검증을 속입니다) |
| 푸시 게이트 | `[ -z "$(git status --short)" ] && python3 scripts/validate_agent_rules.py --quiet && git push origin main` |
| CI 비차단 확인 | 푸시 뒤 CI 완료를 기다리지 않고 다음 작업을 진행합니다. **다음 병합 직전과 세션 종료 전에는 직전 `main` CI 결과를 반드시 확인**하고, 실패면 추가 병합을 멈추고 먼저 고칩니다 |

마지막 행의 확인을 건너뛰면 2026-09-11 처럼 `main` CI 가 확인 없이 연속 실패합니다(11회).

### 4.4 Windows 영향 변경의 사전 Windows CI 확인 (2026-12-22 합의)

CI 는 모든 브랜치 push 에서 돌므로(`.github/workflows/ci.yml` 의 `on.push.branches: ['**']`), Windows 실패가 `main` 에 들어가지 않도록 Windows 영향이 있는 변경은 `main` 병합 전에 작업 브랜치를 원격에 올려 Windows job 통과를 확인합니다.

**판단 기준(하나라도 해당하면 적용):**

| 기준 | 예 |
| --- | --- |
| 프로세스·신호 | `os.kill(pid, 0)` 생존 확인, 시그널 전달, 프로세스 종료 감지 |
| 경로 구분자 | `/` 하드코딩, `os.sep`·드라이브 문자·UNC 경로·대소문자 구분 |
| 파일 잠금 | 열린 파일 삭제·이름 변경·`NamedTemporaryFile` 재열기, 동시 읽기/쓰기 |
| subprocess | 실행 파일 이름, `shell=True`, 인자 인용, `creationflags`·드라이브 경로 |
| 셸 의존 | POSIX 셸 명령·유틸리티(`sh`, `sed`, `pgrep` 등), 파이프·리다이렉션·환경변수 문법 |

해당 변경은 작업 브랜치에서 커밋한 뒤 원격에 push 합니다(PR 은 만들지 않습니다).

```bash
# 1) 작업 브랜치 push 후 현재 커밋의 CI 실행 찾기 (push 뒤 반영까지 잠시 걸릴 수 있음)
branch=$(git branch --show-current)
run_id=$(gh run list --workflow CI --branch "$branch" --commit "$(git rev-parse HEAD)" --event push --limit 1 --json databaseId --jq '.[0].databaseId')
echo "$run_id"

# 2) 실행 완료 대기(실패 시 비정상 종료)
gh run watch "$run_id" --exit-status --compact

# 3) Windows job 상태 확인 (job 이름은 Test (windows-latest, py3.11))
gh run view "$run_id" --json jobs --jq '.jobs[] | select(.name | contains("windows-latest")) | "\(.name)\t\(.status)\t\(.conclusion)"'
```

**실패 시 처리:**

1. Windows job 실패는 병합 차단 사유로 기록하고 `main` 에 병합하지 않습니다.
2. 실패 step 로그를 확인합니다: `gh run view "$run_id" --log-failed`.
3. 작업 브랜치에서 수정·커밋한 뒤 다시 push 하여 새 CI 실행의 Windows job 이 `success` 가 될 때까지 반복합니다.
4. 이 호스트에서 Windows 실기 검증이 아니라 CI 결과만으로 확인한 경우, 테스트 자체가 플랫폼 차이를 재현하도록 고치고 macOS 만 통과한 상태로 병합하지 않습니다.

---

## 5. 작업 완료 시

- [changelogs/work_log.md](../changelogs/work_log.md)에 엔트리 추가.
- 관련 문서 갱신 여부 확인.
- 병합한 작업 브랜치가 원격·로컬에 남아 있지 않은지 확인합니다(5.1).

### 5.1 병합된 작업 브랜치 정리 규칙 (2026-12-21 합의)

| 규칙 | 내용 |
| --- | --- |
| 병합 직후 삭제 | `main` 에 병합된 작업 브랜치는 원격(`origin`)과 로컬 모두 병합 직후 삭제합니다 |
| 미병합 브랜치는 삭제 금지 | `origin/main` 의 조상(`git merge-base --is-ancestor`)이 아닌 브랜치는 원격·로컬 어느 쪽도 지우지 않습니다 |
| 보호 브랜치 | `main`·`master`·기준(`--base`) 브랜치와 다른 워크트리에 체크아웃된 활성 브랜치는 절대 지우지 않습니다 |
| 감사 도구로 0 유지 | `scripts/branch_hygiene_audit.py` 가 병합 후 잔존 브랜치 수를 보고하고, 하나라도 남아 있으면 종료 코드 1 로 실패합니다 |

자동 병합(`scripts/orca_merge_chain.py`, `scripts/orca_auto_merge.py`)은 푸시 단계가
성공한 뒤에만 `git fetch --prune origin` 으로 갱신한 `origin/<base>` 의 조상임을 확인하고
병합이 확인된 원격 작업 브랜치만 `git push origin --delete <branch>` 로 지웁니다. 원격에
브랜치가 없거나 미병합이면 건너뛰고, 삭제가 실패해도 병합은 성공으로 유지하며 결과 JSON
`remote_branch_cleanup` 에 사유를 남깁니다. 원격 삭제를 끄려면 `--keep-remote-branch` 를
줍니다.

```bash
# 감사: 남은 병합 브랜치의 수와 목록. 하나라도 있으면 종료 코드 1
python3 scripts/branch_hygiene_audit.py --repo <주 저장소> --json
# 수정: 병합 확인분만 삭제(로컬은 git branch -d 만 사용, -D 금지)
python3 scripts/branch_hygiene_audit.py --repo <주 저장소> --fix --json
```

호출 지점:

- `scripts/orca_auto_merge.py` 한 회차가 끝난 뒤 감사를 호출해 `ok` 와
  `remaining.total` 이 0 인지 확인합니다.
- 세션 종료 점검에서 같은 감사를 호출해 원격·로컬 모두 잔존 0 을 유지합니다.
- 감사가 1 을 반환하면 `--fix` 로 병합 확인분만 지운 뒤 다시 감사해 0 을 확인합니다.
