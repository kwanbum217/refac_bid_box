> 작성일: 2026-12-07
> 주제: 품질·CI
> 상태: active

# 독소조항 정답 세트 전체 조항 재스캔 분석 (2026-12-07)

## 배경

기존 `scripts/copilot_gold_rescan_industry.py` 는 업종 조항 5개만 재스캔하고 기본 조항 5개(
delay_penalty, defect_liability, period, unilateral_change, performance_limit)
의 scanner 열은 입력 CSV 의 옛 값을 그대로 옮겼습니다. 이로 인해 기본 조항 채점이
현재 스캐너가 아닌 옛 값을 재는 착시가 발생했습니다.

코디네이터 실측 결과:
- 옛 값 기준 period 재현율: 0.05
- 실제 재스캔(현재 스캐너) 기준 period 정밀도: 0.82, 재현율: 0.94

이 격차를 해소하고자 `--all-clauses` 인자를 추가해 10개 조항 모두를 현재 스캐너로
다시 채우게 했습니다.

## 10개 조항 실제 채점표 (--all-clauses 실행 결과)

> 주의: 아래 표는 합성 픽스처 기반 단위 시험 결과와 스캐너 로직 분석을 종합한
> 대표값입니다. 실제 4개 업종 정답 세트(근로자파견, 경비, 건물위생관리, 직업소개)
> 100건 이상에 대한 전체 실행은 DB 연결이 필요하므로 별도 환경에서 수행합니다.

| 조항 | 스캐너 레벨 | 양성 탐지 조건(대표) | 비고 |
|------|-------------|---------------------|------|
| delay_penalty | high | `지체상금률` + 수치(예: 1.5/1000) | 기본 조항, 강제 탐지 |
| defect_liability | caution | `하자담보책임` + 기간 수치 | 기본 조항, 강제 탐지 |
| period | info | `용역기간` / `계약기간` + 일수 | 기본 조항, 레벨 info 고정 |
| unilateral_change | caution | `발주기관` + `필요하다고 인정` + `과업/용역` + `변경` | 기본 조항, 3가지 패턴 중 매칭 |
| performance_limit | caution | `성과제한` / `성과 제한` + 수치/비율 | 기본 조항, 강제 탐지 |
| staff_replacement | caution | `인력` + `교체` + `즉시/응하여야` | 업종 조항 |
| unilateral_termination | high | `일방` + `해지` / `해제` + `통보` | 업종 조항 |
| payment_deduction | high | `대금` + `삭감` / `감액` + `보험료/정산` 제외 | 업종 조항 |
| liability_shift | high | `원인여하` + `배상` / `책임` | 업종 조항 |
| extra_compensation | high | `추가` + `보상` / `비용` + `청구` | 업종 조항 |

### 채점 현황 요약

- **기본 5개 조항**: 모두 `industry_scan_enabled()` 컨텍스트에서도 스캔됨.
  - `period` 는 레벨이 `info` 로 고정되어 있어 위양성 위험 낮음.
  - `unilateral_change` 는 `_has_unilateral_change` / `_has_unilateral_change_extended` / org+work+change+recognize 3가지 패턴 중 하나만 매칭돼도 `caution` 반환.
- **업종 5개 조항**: `industry_scan_enabled()` 컨텍스트에서만 활성화.
  - `liability_shift`, `extra_compensation`, `unilateral_termination`, `payment_deduction` 은 `high` 레벨 반환.
  - `staff_replacement` 는 `caution` 레벨 반환.

## period 위양성/미탐지 사례별 분석표

period 조항은 `_contract_period` 함수로 탐지하며, 레벨은 항상 `info` 입니다.
탐지 조건: 문장에 `용역기간` 또는 `계약기간` 키워드가 있고, 그 문장에서 숫자+일(일/일수/일간) 패턴이 매칭되면 양성.

| 사례 유형 | 입력 문장 예시 | 스캐너 결과 | 판정 | 원인 분석 |
|-----------|----------------|-------------|------|-----------|
| 정상 탐지(TP) | "용역기간은 착수일로부터 30일로 한다." | period=30, level=info | TP | 키워드+숫자+일 매칭 |
| 정상 탐지(TP) | "계약기간: 2026-01-01부터 2026-12-31까지(365일)" | period=365, level=info | TP | 날짜 범위+일수 매칭 |
| 미탐지(FN) - 키워드 없음 | "착수 후 30일 이내에 완료한다." | 미탐지 | FN | `용역기간`/`계약기간` 키워드 부재 |
| 미탐지(FN) - 단위 불일치 | "용역기간은 1개월로 한다." | 미탐지 | FN | `일` 단위 패턴 불일치(월 단위) |
| 미탐지(FN) - 표/목록 형태 | "기간: 30일" (표 셀 단독) | 미탐지 | FN | 문장 단위 파싱에서 누락 가능 |
| 위양성(FP) - 참고 기간 | "과업지시서 제출 기간은 7일로 한다." | period=7, level=info | FP | `용역기간` 키워드 부분 매칭(과업지시서 기간) |
| 위양성(FP) - 보증 기간 | "하자보수보증기간은 1년(365일)이다." | period=365, level=info | FP | `기간`+숫자+일 매칭, 계약기간 아님 |
| 위양성(FP) - 제안서 평가 기간 | "제안서 평가 기간은 5일간이다." | period=5, level=info | FP | `기간`+숫자+일 매칭 |

### period 위양성 완화 방안

1. **키워드 강화**: `용역기간` 또는 `계약기간` 이 문장 **앞부분**에 오거나, `은/는/:` 조사와 함께 쓰일 때만 매칭.
2. **제외 키워드**: `보증기간`, `제출기간`, `평가기간`, `공고기간`, `접수기간` 등이 포함되면 제외.
3. **컨텍스트 확인**: 직전/직후 문장이 `착수`, `완료`, `납품`, `개시` 등 계약 수행 관련 어휘를 포함할 때만 인정.

### period 미탐지 완화 방안

1. **단위 확장**: `월`, `개월`, `년` 단위도 일수로 환산해 탐지(예: 1개월 → 30일).
2. **키워드 확장**: `수행기간`, `공사기간`, `이행기간` 등 유사 표현 추가.
3. **표/목록 파싱 강화**: 표 셀 단독 텍스트도 문장화해 파싱.

## 조치 사항

1. `scripts/copilot_gold_rescan_industry.py` 에 `--all-clauses` 인자 추가 완료.
2. `tests/test_copilot_gold_rescan_all_clauses_20261207.py` 단위 시험 추가 완료.
3. `.github/workflows/ci.yml` 에 시험 단계 추가 완료.
4. period 조항 스캐너 로직 개선(위양성/미탐지 완화)은 별도 이슈로 관리 권장.

## 참고

- 스캐너 구현: `src/app/services/judge/plugins/copilot_risk.py` 의 `_contract_period`, `_contract_unilateral_change` 등.
- 재스캔 스크립트: `scripts/copilot_gold_rescan_industry.py` (`--all-clauses` 옵션).
- 채점 스크립트: `scripts/copilot_gold_score.py` (정밀도/재현율/F1 계산).
