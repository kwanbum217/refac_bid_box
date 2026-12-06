# 4개 업종 독소조항 정답 세트 채점과 노출 범위 (2026-12-06)

> **작성일**: 2026-12-06
> **대상**: `src/app/services/copilot/risk_scan.py` 업종 조항 5개(규칙 v3)
> **정답 세트**: `data/gold/copilot_risk_industry_20261203/labels_reviewed_20261204.csv`(사용자 검수 반영, 100건, gitignore 대상)
> **판정**: 업종 조항을 켜되, 문턱을 넘은 일방 해지·추가 변상 2개만 화면에 노출한다

---

## 1. 채점 방법

검수 반영 정답 세트를 현재 규칙으로 오프라인 재스캔한 뒤 채점했습니다. 문턱은 채점 도구 기본값(정밀도 0.95, 재현율 0.85)입니다.

```bash
uv run python scripts/copilot_gold_rescan_industry.py --labels <검수 CSV> --label-input <label_input> --out <재스캔 CSV>
uv run python scripts/copilot_gold_score.py --labels <재스캔 CSV> --json
```

입력 텍스트가 없는 공고 2건은 재스캔에서 빠졌습니다.

---

## 2. 업종 조항 결과

| 조항 | 라벨 | TP | FP | FN | 정밀도 | 재현율 | 판정 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 일방 해지(`unilateral_termination`) | 82 | 16 | 0 | 0 | 1.00 | 1.00 | 노출 |
| 추가 변상(`extra_compensation`) | 29 | 12 | 0 | 1 | 1.00 | 0.92 | 노출 |
| 인력 교체(`staff_replacement`) | 25 | 11 | 2 | 0 | 0.85 | 1.00 | 숨김 |
| 대가 삭감(`payment_deduction`) | 75 | 7 | 2 | 1 | 0.78 | 0.88 | 숨김 |
| 책임 전가(`liability_shift`) | 21 | 1 | 0 | 4 | 1.00 | 0.20 | 숨김 |

숨긴 조항도 스캔·저장은 합니다. 규칙을 보강해 문턱을 넘으면 `COPILOT_RISK_INDUSTRY_CLAUSES_VISIBLE` 에 이름만 더하면 됩니다(재스캔 불필요).

---

## 3. 노출 범위 적용

| 경로 | 적용 |
| --- | --- |
| 02 카드 항목·높음 판정 | `displayed_risk_clauses()` |
| 목록 칩 '리스크 높음 N건'(일괄 경로 포함) | 같은 함수 |
| 3줄 요약 2번 줄, 공고분석 보고서 독소조항 | 같은 함수 |

숨긴 조항이 건수·요약에 새지 않는지는 `tests/test_copilot_industry_visible_20261206.py` 가 확인합니다.

---

## 4. 참고: 업종 외 조항

같은 채점에서 계약 조건 정보 조항(계약기간 재현율 0.05, 실적 제한 정밀도 0.07)과 일방 변경(재현율 0.17)도 문턱 미달입니다. 이 정답 세트는 업종 과업지시서 위주라 해당 조항 라벨 기준이 기존 세트와 다를 수 있어, 이번 변경 범위에서는 다루지 않습니다.
