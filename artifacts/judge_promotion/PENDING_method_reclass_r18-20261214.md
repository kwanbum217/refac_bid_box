# 판정 승격 증거 재생성 대기 (method_reclass r18-20261214)

> **기준일**: 2026-12-16
> **대상**: `artifacts/judge_promotion/method_reclass_r18-20261214.json`
> **사유**: r18 후보의 기존 증거 커밋(`ffe92174`, `b30573c0`)은 `negative_heading_decision_method` 제목 규칙이 들어간 코드를 평가한 결과입니다. 그 규칙을 뺀 지금 코드로 다시 평가해야 합니다.

## 재생성 절차

```console
uv run python scripts/judge_promote.py \
  --base-repo <main 체크아웃> \
  --candidate-repo <이 브랜치 체크아웃> \
  --domain method_reclass \
  --gold <정답 파일> \
  --expect <기대 변경 목록>
```

## 이 작업 트리에서 만들 수 없는 이유

평가 입력인 `data/judge_autopilot/` 정답·기대 자료와 기준(`main`) 체크아웃이 작업 트리 밖에 있습니다. 작업 트리 밖에 쓰는 것은 이 작업의 계약 위반이고, 기준 덤프·정답 파일을 임의로 만들면 증거의 `gold_files` 해시와 `candidate_tree` 검증이 성립하지 않습니다.

## 참고

- 이번 수정 내용과 판정 비교는 `docs/analysis/judge_r18_fix_20261216.md` 에 정리했습니다.
- `RULE_VERSION` 은 `r18-20261214` 를 유지합니다. 증거 파일 이름이 이 버전을 따릅니다.
