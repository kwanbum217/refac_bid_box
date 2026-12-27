# 기존 시험 보호 무결성 검사

## 개요

본 문서는 refac_bid_box 프로젝트에서 **기존 시험(test) 코드의 무결성을 보호**하기 위한 기계적 검사 체계를 설명합니다.

- **pre-commit 훅**: `scripts/orca_scope_guard.py` 가 staged diff 를 실시간 검사
- **수동 검사**: `scripts/test_integrity_check.py --base <ref>` 가 브랜치 전체 diff 를 검사
- **CI 실행 기록 비교**: `scripts/test_outcome_compare.py` 가 시험별 실행 기록을 이전 main 성공 실행과 비교 (아래 "CI 실행 기록 비교" 절)
- 앞의 두 검사는 CI 에서 실행하지 않습니다. CI 에 연결된 것은 실행 기록 비교입니다.

---

## CI 실행 기록 비교

소스 코드를 해석해 추측하지 않고, CI 가 남긴 시험별 실행 기록(`shard-result-*.json`)끼리 비교합니다. `ci.yml` 의 `cross-platform-test-verify` 작업이 조각 대조 다음에 실행합니다.

### 판정

| 항목 | 규칙 |
| --- | --- |
| 위반 | 기준에서 `passed` 인 시험이 현재 기록에 없거나 `skipped`, `xfailed` |
| 알림만 | `failed`, `error` (시험 단계가 이미 실패시킵니다) |
| 이름·매개변수 변경 | 사라진 것으로 보고 승인이 필요합니다. 비슷한 이름을 짝짓지 않습니다 |
| 불완전한 기록 | 조각 누락, `complete` 아님, 읽기 실패, 시험 0건이면 실패 |
| 기준 | `main` push 로 성공한 `ci.yml` 실행 중 HEAD 첫 부모 이력(HEAD 제외)에서 가장 가까운 것. 작업 브랜치는 조상 중 가장 가까운 것 |
| 실패 조건 | `main` push 만 실패. 그 밖의 브랜치와 `pull_request` 는 경고 |

중간 실행이 실패하거나 취소되면 그 앞의 성공 실행과 비교하므로, 승인 없는 위반은 다음 실행에서도 계속 실패합니다.

### 승인

기준 커밋 다음부터 HEAD 까지 첫 부모 이력의 **병합 커밋** 메시지 끝 트레일러만 인정합니다. 일반 커밋과 작업 브랜치 커밋의 트레일러, 폴더, 와일드카드는 인정하지 않습니다.

```text
Tests-Modified: tests/test_example.py
```

Capsule 에 `tests_modifiable` 을 선언하면 Level 1 strict 증거에 함께 기록되고, `main` 병합의 `prepare-commit-msg` 단계(`scripts/premerge_tests_modified_trailer.py`)가 그중 이번 병합이 바꾸거나 지운 파일만 트레일러로 더합니다. 이 훅은 시험이 약해졌는지 판정하지 않습니다.

### 기준을 받을 수 없을 때

기록 보관 기간(90일)이 지났거나 받지 못하면 실패합니다. 일시 오류면 작업을 다시 실행합니다. 복구할 수 없으면 HEAD 병합 커밋 메시지 끝에 다음을 적습니다. 기준이 있으면 이 트레일러는 효과가 없습니다. 조각 구성을 바꿔 이전 기록에 새 조각이 없을 때도 같습니다.

```text
Tests-Baseline-Reset: <이유>
```

### 로컬 비교

```bash
python3 scripts/test_outcome_compare.py compare --baseline <기준 폴더> --current <현재 폴더>
```

### 한계

- 시험은 통과하지만 안의 단언이 약해진 것(단언 삭제, 느슨한 비교, 함수 첫머리 `return`)은 알 수 없습니다. 커밋 훅이 맡습니다.
- `data_assets`, `e2e` 표시 시험은 이 기록에 없습니다.
- 같은 파일을 승인한 다른 병합이 비교 범위에 있으면 그 파일의 모든 위반이 통과합니다.
- 통과하는 시험에 비엄격 `xfail` 만 붙이면 기록이 `passed` 로 남아, 그 시험이 실제로 실패해 `xfailed` 가 되는 시점에 드러납니다.
- 비교 도구나 워크플로 자체를 고친 변경은 막지 못합니다. 리뷰가 맡습니다.

---

## 보호 대상

다음과 같은 기존 `tests/` 파일 변경을 **자동 거부**합니다.

| 위반 유형 | 설명 | 탐지 방식 |
|-----------|------|-----------|
| **assert 줄 순감소** | `assert` 줄이 추가보다 많이 삭제되어 단언이 약화됨. 단언 교체/강화(`assert a` → `assert a and b`)는 허용 | diff `-` / `+` assert 줄 개수 비교 |
| **단언 약화(의미상)** | 줄 수가 같아도 같은 시험 함수에서 구체적 단언(`assert result == 3`)이 상수·이름 단언(`assert True`, `assert result`)이나 더 약한 비교식(`assert result > 0`)으로 바뀜. 더 강한 비교식으로의 교체는 허용 | AST 로 시험 함수별 assert 식을 비교해 사라진 구체적 단언과 새 사소·약한 비교 단언을 함께 탐지 |
| **pytest.mark.skip / 본문 skip 추가** | `@pytest.mark.skip`, `skipif`, `xfail` 데코레이터 또는 시험 함수 본문에 `pytest.skip(...)` / `pytest.xfail(...)` 호출이 추가됨. `from pytest import skip as 별칭` 후 별칭 호출도 포함 | AST 로 skip/xfail 호출·마크와 import 별칭을 정규화해 이전 본문과 비교 |
| **시험 함수 실삭제** | 시험 함수가 삭제되고 같은 본문의 함수가 새 이름으로 추가되지 않음. 본문이 동일한 이름 변경은 허용 | 삭제/추가 함수명 + Git blob AST 본문 동일성 비교 |

---

## 허용 예외: `tests_modifiable`

Capsule (`capsule.yaml`) 에 다음 필드로 허용 경로를 선언하면 해당 파일은 위 검사에서 **제외**됩니다.

```yaml
tests_modifiable:
  - "tests/test_specific_file.py"
  - "tests/unit/test_module.py"
```

- 경로는 저장소 루트 기준 상대 경로 (`tests/...`)
- 와일드카드 미지원: 정확한 경로만 허용
- 리뷰어·리팩토링 Task 등에서 의도적으로 시험을 수정할 때만 사용

---

## 사용 방법

### 1. Pre-commit 훅 (자동 실행)

`.pre-commit-config.yaml` 에 다음 항목이 등록되어 있어야 합니다.

```yaml
- repo: local
  hooks:
    - id: orca-scope-guard
      name: Orca Scope Guard
      entry: python3 scripts/orca_scope_guard.py
      language: system
      types: [python]
      always_run: true
```

작동 원리:
1. `git config orca.capsule` 로 활성 Capsule 경로 조회
2. Capsule 이 없으면 일반 커밋으로 통과
3. Capsule 이 있으면 `allowed_write_files`, `tests_modifiable` 읽기
4. staged 파일 검사 (규칙 1~7 모두 적용)

### 병합 커밋 예외 (규칙 7)

작업 브랜치에서 `main` 을 병합할 때는 `main` 에서 들어온 파일이 함께 staged 됩니다. 이 파일은 Capsule 의 `allowed_write_files` 범위 밖이지만 작업자가 수정한 것이 아니므로 그대로 거부하면 병합 커밋을 만들 수 없습니다.

- `git rev-parse --git-path MERGE_HEAD` 로 병합 중인지 확인합니다 (`MERGE_HEAD` 파일 존재).
- `MERGE_HEAD` 가 가리키는 커밋이 `refs/heads/main` 과 같거나 그 조상(`git merge-base --is-ancestor`)일 때만 예외를 적용합니다. 작업자가 만든 임의 커밋이나 `MERGE_HEAD` 파일을 고쳐 쓴 경우에는 예외를 끄고 기존 검사를 그대로 적용합니다.
- 각 staged 파일의 인덱스 상태와 `MERGE_HEAD:<경로>` 트리를 `git diff-index --cached` 로 비교해 내용과 파일 모드가 모두 같으면 범위 검사와 시험 무결성 검사에서 제외합니다.
- 삭제는 인덱스와 `MERGE_HEAD` 양쪽에 항목이 없고 병합 기준(`git merge-base HEAD MERGE_HEAD`) 트리에 있던 파일만 `main` 쪽 삭제로 인정합니다. 작업 브랜치에만 있던 파일의 삭제는 예외로 보지 않습니다.
- 내용이나 모드가 다르면(충돌 해소 등으로 손댄 파일) 기존대로 범위 검사와 시험 무결성 검사를 적용합니다.
- `.orca/` gitignore 강제 추가 검사는 병합 예외 파일에도 그대로 적용합니다.
- 병합이 아닌 일반 커밋에서는 규칙 7 이 적용되지 않아 기존 동작과 같습니다.

### 2. 브랜치 전체 검사 (수동)

```bash
# main 브랜치 대비 변경 사항 검사
python3 scripts/test_integrity_check.py --base main

# JSON 출력 (파이프라인 파싱용)
python3 scripts/test_integrity_check.py --base main --json
```

작동 원리:
1. `git diff main...HEAD` 로 변경된 파일 목록 조회
2. `tests/` 아래 `.py` 파일만 필터링
3. `tests_modifiable` 에 없는 파일에 대해 위 3가지 위반 검사
4. 위반 시 종료 코드 1 반환

### 3. 로컬에서 직접 실행

```bash
# 현재 브랜치의 main 대비 변경 사항 검사
python3 scripts/test_integrity_check.py --base main

# 특정 Capsule 지정
python3 scripts/test_integrity_check.py --base main --capsule .orca/capsules/task_xxx/capsule.yaml
```

---

## 우회 시도와 대응

| 우회 시도 | pre-commit 훅 | 수동 검사를 실행한 경우 |
|-----------|---------------|---------|
| `git commit --no-verify` | 우회 가능 | **차단** |
| `git add -f` 로 강제 추가 | **차단** (`.orca/` gitignored) | **차단** |
| 셸에서 직접 파일 편집 후 커밋 | **차단** (staged diff 검사) | **차단** (전체 diff 검사) |
| `tests_modifiable` 조작 | Capsule 파싱 검증으로 차단 | 동일 |

**결론**: 훅을 우회한 커밋의 단언 약화는 수동 검사를 실행해야 드러납니다. 시험이 사라지거나 건너뛰어진 것은 CI 실행 기록 비교가 막습니다.

---

## 탐지 한계

본 검사는 휴리스틱 기반의 기계적 방어선으로, 모든 의미상 약화를 잡지 못합니다. `assert` 줄 수와 구체 단언의 사소·약한 비교식 치환(`==`/`is` → `>`/`>=`/`<`/`<=`/`!=`, 상수 경계 완화 등)은 탐지하지만, 헬퍼 함수를 통한 우회, 여러 단계를 거친 산술·불리언 재작성, fixture·monkeypatch·mock 설정 변경, `getattr` 등 동적 호출로 숨긴 skip/xfail, 테스트가 호출하는 프로덕션 코드 쪽의 약화는 잡지 못하는 경우가 있습니다. 따라서 이 검사는 사람 리뷰와 테스트 통과 결과를 대체하지 않으며, 경계를 벗어난 의미상 약화는 여전히 리뷰어 판단에 의존합니다.

---

## Capsule 작성 가이드

Task Capsule 작성 시 의도적으로 시험 파일을 수정해야 하는 경우:

```yaml
schema: ORCA_TASK_CAPSULE_V2
version: "2.1.0"
task_id: "task_xxx"
role: "builder"
allowed_write_files:
  - "src/some_module.py"
  - "tests/test_some_module.py"  # 시험 파일도 쓰기 범위에 포함
tests_modifiable:
  - "tests/test_some_module.py"  # 무결성 검사 예외 선언
```

- `allowed_write_files` 에 시험 파일을 포함 **하고**
- `tests_modifiable` 에도 같은 경로 선언 필요
- 둘 중 하나만 선언하면 검사 실패

---

## 에러 메시지 예시

### assert 줄 삭제
```
오류 [orca_scope_guard]: 기존 시험 파일 무결성 위반이 감지되었습니다.
  위반 사항 (1개):
  tests/test_example.py: assert 줄 삭제 감지 - 'assert result == expected'
  Capsule 에 tests_modifiable: [경로] 로 선언한 파일만 수정 가능합니다.
```

### pytest.mark.skip 추가
```
tests/test_example.py: pytest.mark.skip/skipif/xfail 추가 감지 - '@pytest.mark.skip(reason="임시 비활성화")'
```

### pytest.skip/skipif/xfail 추가
```
tests/test_example.py: pytest.skip/xfail 호출 추가 감지 - 'pytest.skip("임시")'
```

### 시험 함수 삭제
```
tests/test_example.py: 시험 함수 'test_edge_case' 삭제 감지
```

---

## 관련 파일

| 파일 | 역할 |
|------|------|
| `scripts/orca_scope_guard.py` | Pre-commit 훅 (staged diff 검사) |
| `scripts/test_integrity_check.py` | 수동 검사 (base...HEAD diff 검사, CI 미연결) |
| `scripts/test_outcome_compare.py` | CI 시험 실행 기록 비교 |
| `scripts/premerge_tests_modified_trailer.py` | 병합 커밋 승인 트레일러 기록 |
| `tests/test_test_outcome_compare_20261227.py` | 실행 기록 비교 시험 |
| `tests/test_premerge_tests_modified_trailer_20261227.py` | 트레일러 훅 시험 |
| `tests/test_orca_scope_guard_ignored_20261218.py` | Scope guard 시험 |
| `tests/test_test_integrity_20261219.py` | Test integrity 시험 |

---

## 변경 이력

| 날짜 | 버전 | 변경 내용 |
|------|------|-----------|
| 2026-12-19 | 1.0.0 | 최초 작성 (orca_scope_guard.py, test_integrity_check.py 통합) |
| 2026-12-19 | 1.1.0 | 단언 강화·함수 이름 변경 오탐 제거, 본문 pytest.skip 호출 탐지 추가 |
| 2026-12-19 | 1.2.0 | 줄 수가 같은 의미상 단언 약화(`assert x == 3` → `assert True`) 탐지 추가 |
| 2026-12-19 | 1.3.0 | 비교식 약화(`assert x == 3` → `assert x > 0`)와 import 별칭 skip/xfail 호출 탐지 추가 |
| 2026-12-19 | 1.4.0 | 탐지 한계(휴리스틱 미탐 범위) 단락 추가 |
| 2026-12-19 | 1.5.0 | 병합 중(MERGE_HEAD 존재) MERGE_HEAD 와 같은 파일을 범위 검사·시험 무결성 검사에서 제외하는 규칙 7 추가 |
| 2026-12-19 | 1.6.0 | 규칙 7 보강: MERGE_HEAD 의 main 이력 출처 검증, 파일 모드 비교, 병합 기준 기반 삭제 판정, `.orca/` 강제 추가 검사 유지 |
| 2026-12-27 | 2.0.0 | CI 시험 실행 기록 비교와 승인 트레일러 추가 |
