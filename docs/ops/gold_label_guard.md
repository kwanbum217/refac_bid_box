# 확정 정답 라벨(data/gold) 변경 차단

> 작성일: 2026-12-29
> 관련 스크립트: `scripts/check_gold_labels.py`, `config/gold_labels_manifest.json`

---

## 목적

`data/gold` 는 사용자가 확정한 정답 라벨이며 `.gitignore` 대상이라 git 이 변경을 보지 못합니다.
승인 없이 라벨이 바뀐 채 커밋·병합되는 것을 막기 위해 파일 해시 목록을 추적하고
커밋과 병합 시점에 대조합니다.

---

## 구성

| 요소 | 역할 |
| --- | --- |
| `config/gold_labels_manifest.json` | `data/gold` 기준 상대 경로와 SHA-256 목록, 승인 날짜·근거 |
| `scripts/check_gold_labels.py` | 목록과 실제 폴더를 읽기 전용으로 대조, `--record` 로 목록만 갱신 |
| `.pre-commit-config.yaml` | `pre-commit` 과 `prepare-commit-msg` 두 단계에서 매 커밋 실행 |

---

## 동작

- `data/gold` 폴더가 없는 작업 트리와 CI 에서는 건너뛰고 종료 코드 0 입니다.
- 폴더가 있으면 목록과 대조해 바뀐 파일, 없어진 파일, 목록에 없는 새 파일, 심볼릭 링크를
  각각 출력하고 종료 코드 1 로 실패합니다.
- 폴더가 있는데 비어 있으면 어긋남으로 보고 종료 코드 1 입니다.
- `.DS_Store` 와 `__pycache__` 는 대조에서 뺍니다.
- 목록 파일이 없거나 형식이 깨졌으면 종료 코드 2 입니다.
- 대조와 `--record` 모두 `data/gold` 내용과 수정 시각을 바꾸지 않습니다.

---

## 승인된 변경 반영

사용자가 라벨 변경을 승인한 경우에만 근거를 적어 목록을 다시 씁니다.
근거가 비어 있으면 거부합니다.

```sh
python3 scripts/check_gold_labels.py --record --reason "사용자 승인 근거"
```

자동 판정 흐름은 `data/judge_gold` 를 쓰므로 이 검사와 무관합니다.
