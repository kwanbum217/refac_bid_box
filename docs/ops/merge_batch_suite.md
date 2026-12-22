# 묶음 병합 전량 시험 운영

리뷰를 통과한 브랜치가 2건 이상이면 `scripts/orca_merge_chain.py --batch` 로 묶어
병합 결과 트리에서 전량 시험을 한 번만 실행합니다. 브랜치별 Level 1 게이트와
`--no-ff` 병합 커밋은 기존 단일 병합과 동일하게 남습니다.

## 절차

1. 후보 브랜치마다 Level 1 게이트를 실행하고 실패한 브랜치를 제외합니다.
2. 임시 워크트리에서 `main` 위에 남은 브랜치를 순서대로 병합해 단계별 결과 트리를 기록합니다. 충돌한 브랜치는 제외합니다.
3. 마지막 결과 트리에서 전량 시험을 한 번 실행하고 묶음 증거를 기록합니다.
4. 시험이 실패하면 후보를 반씩 나눠 다시 확인해 원인 브랜치를 가려내고 통과한 조합만 병합합니다.
5. 실제 `main` 에 같은 순서로 `--no-ff` 병합하며 단계별 결과 트리를 기록과 대조합니다. 최종 트리가 시험 트리와 같을 때만 규칙 검증 뒤 한 번에 푸시합니다.

## 증거와 게이트

- 묶음 증거는 `.cache/premerge_full_suite_evidence.batch.json` 에 기록합니다.
- 증거에는 `kind=batch`, `steps`(브랜치별 `merge_head` 와 결과 트리), `final_tree`, `exit_code=0`, `worktree_clean=true` 가 포함되어야 합니다.
- `scripts/premerge_full_suite_gate.py` 는 묶음 증거의 정확한 단계(병합 대상과 결과 트리 일치)만 허용하고, 실패 묶음이나 작업 트리가 깨끗하지 않은 증거는 거부합니다.
- `scripts/orca_merge_chain.py` 는 증거 파일이 없거나 `exit_code`, 최종 트리, `worktree_clean` 이 맞지 않으면 병합하지 않습니다.
- Level 1 strict 통과 증거는 기존 단일 파일 `.cache/level1_strict_evidence.json` 과 함께 커밋 SHA 별 `.cache/level1_strict_evidence/<commit>.json` 에도 기록합니다. 준비 후크 `scripts/premerge_level1_gate.py` 는 `MERGE_HEAD` 와 같은 커밋의 커밋별 증거를 먼저 검사하고, 없을 때만 기존 단일 파일을 읽습니다. 두 경우 모두 스키마, `strict`, `verdict`, `commit` 검사를 동일하게 적용하고 실패하면 닫힙니다(fail-closed).
- 병합 커밋 제목은 `scripts/validate_commit_message.py` 규칙으로 전량 시험 전에 검사합니다. 자동으로 만든 제목이 `type: 한국어 제목` 규칙을 어기면 그 브랜치를 사유와 함께 멈춥니다.

## 실패 처리와 되돌리기

- 푸시 전 단계(병합 커밋 거부, 단계 트리 불일치, `main` 변경, 최종 트리 불일치, 규칙 검증 실패)가 실패하면 이번 실행이 만든 커밋만 `git reset --keep <base_head>` 로 되돌립니다.
- 되돌릴 시점의 `HEAD` 가 이번 실행의 마지막 생성 커밋과 다르면 되돌리지 않고, `stopped.detail` 과 결과 JSON 에 남은 커밋을 기록합니다.
- 되돌린 브랜치는 결과 JSON 의 `rolled_back` 과 단계 목록의 `rolled_back` 상태로 표시합니다. 푸시 실패는 되돌리지 않습니다.
- 시험하지 않은 트리나 기록과 다른 트리는 푸시하지 않습니다.

## 자동 병합 연동

`scripts/orca_auto_merge.py` 는 병합 후보가 2건 이상이면 `--once` 여부와 관계없이
체인을 `--batch` 로 한 번 호출하고, 후보 전부의 병합 결과를 기록합니다.
후보가 1건이면 기존 단일 병합 경로를 사용합니다.
