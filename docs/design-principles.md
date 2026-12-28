# 설계 원칙

> **작성일**: 2026-12-28
> **수정일**: 2026-12-28
> **버전**: v1.1.0
> **상태**: 운영 중
> **적용 범위**: 저장소 설계·변경 검토의 기준
> **정본 관계**: 이 문서는 저장소에 이미 있는 규칙을 설계 관점으로 요약한 것입니다. 충돌 시 [`AGENTS.md`](../AGENTS.md)와 각 근거 문서가 우선합니다.

---

## 사용법

설계 판정, 리뷰, 구현 전 검토에서 이 문서를 기준선으로 씁니다. 각 항목은 저장소에 있는 규칙의 한 줄 요약과 근거 파일 링크만 둡니다. 규칙 본문을 길게 복사하지 않으며, 근거를 찾지 못한 항목은 `TODO(사용자 확정 필요)`로 표시합니다.

---

## 아키텍처

| 원칙 | 한 줄 요약 | 근거 파일 |
| --- | --- | --- |
| 단일 진실 원천 | 규칙·운영 상태·문서 지도는 각 정본 문서를 참조하고 복제하지 않습니다. | [`AGENTS.md`](../AGENTS.md), [`docs/context/CURRENT_STATE.md`](context/CURRENT_STATE.md), [`docs/README.md`](README.md) |
| 실패 정책 분리 | 조회 캐시는 Redis 장애 시 degrade하고 인증 세션 저장소는 fail-closed로 둡니다. | [`src/app/core/cache.py`](../src/app/core/cache.py), [`src/app/core/security.py`](../src/app/core/security.py) |
| 측정 우선 | 성능 주장은 정해진 측정 규약과 증거로만 합니다. | [`docs/ops/latency_gate_protocol.md`](ops/latency_gate_protocol.md), [`docs/ops/dev_principles.md`](ops/dev_principles.md) |
| 판정의 문서화 | 설계 판정은 ADR에, 되돌리기 비싼 변경은 Astra 판정·리뷰에 남깁니다. | [`docs/adr/README.md`](adr/README.md), [`docs/orchestration/reviews/README.md`](orchestration/reviews/README.md) |

---

## 인터페이스 계약

| 원칙 | 한 줄 요약 | 근거 파일 |
| --- | --- | --- |
| 계약 먼저 | 병렬 작업 전에 API·DB·특징·캐시·큐·검색 경계를 계약 문서에 고정합니다. | [`docs/contracts.md`](contracts.md), [`docs/ops/orca_task_capsule_v2.md`](ops/orca_task_capsule_v2.md) |
| 읽기 모델 정합성 | Meilisearch는 DB 원본의 목록 읽기 모델이며 정합성을 시험으로 확인합니다. | [`src/app/services/search_index.py`](../src/app/services/search_index.py), [`src/app/services/search_index_parity.py`](../src/app/services/search_index_parity.py), [`tests/test_search_index_parity.py`](../tests/test_search_index_parity.py) |

---

## 금지 패턴

| 원칙 | 한 줄 요약 | 근거 파일 |
| --- | --- | --- |
| 하위 호환 래퍼·값 혼동 금지 | 반환 계약을 바꿀 때 옛 계약 래퍼를 남기지 않고, 검사 불능 값(`None`)과 측정값 `0`을 구분합니다. | [`docs/ops/orca_do_not_repeat.md`](ops/orca_do_not_repeat.md) |
| 문구 부분 일치 판정 금지 | 표시 문구가 아니라 타입과 값 집합으로 계약을 검증합니다. | [`docs/ops/orca_do_not_repeat.md`](ops/orca_do_not_repeat.md) |
| 검사 불능을 통과로 처리 금지 | 스캐너 실패·결과 부재·검사 불능은 fail-closed로 처리합니다. | [`docs/ops/supply_chain_policy.md`](ops/supply_chain_policy.md), [`docs/ops/orca_do_not_repeat.md`](ops/orca_do_not_repeat.md) |
| 시험 단언 약화 금지 | 같은 문제는 린트·게이트·시험으로 닫고 기존 시험 단언을 약화하거나 삭제하지 않습니다. | [`docs/ops/dev_principles.md`](ops/dev_principles.md), [`scripts/orca_scope_guard.py`](../scripts/orca_scope_guard.py), [`scripts/validate_agent_rules.py`](../scripts/validate_agent_rules.py) |

---

## 데이터 정합성

| 원칙 | 한 줄 요약 | 근거 파일 |
| --- | --- | --- |
| 데이터 무손실 | DB 테이블·컬럼 이름·타입과 행 수를 보존하고 스키마 시험을 함께 통과시킵니다. | [`AGENTS.md`](../AGENTS.md), [`src/app/core/db.py`](../src/app/core/db.py), [`migrations/env.py`](../migrations/env.py), [`tests/test_model_schema_parity.py`](../tests/test_model_schema_parity.py), [`tests/test_g1_schema_signature.py`](../tests/test_g1_schema_signature.py) |
| 드리프트 관측 비파괴 | 드리프트 모니터링은 운영 학습 데이터셋을 덮어쓰지 않고 표본 부족을 정상으로 표시하지 않습니다. | [`docs/ops/psi_drift_monitoring.md`](ops/psi_drift_monitoring.md), [`src/ml/monitoring.py`](../src/ml/monitoring.py), [`src/ml/drift_verdict.py`](../src/ml/drift_verdict.py) |

---

## 보안

| 원칙 | 한 줄 요약 | 근거 파일 |
| --- | --- | --- |
| 인증·세션 경계 | 세션 쿠키·CSRF 헤더 이름을 계약으로 유지하고 상태 변경 요청은 출처 검사를 거칩니다. | [`src/app/core/security.py`](../src/app/core/security.py), [`src/app/core/origin_guard.py`](../src/app/core/origin_guard.py), [`docs/ops/api_access_policy.md`](ops/api_access_policy.md), [`tests/test_origin_guard.py`](../tests/test_origin_guard.py), [`tests/test_security_coverage.py`](../tests/test_security_coverage.py) |
| 익명 접근·쿼터 | 익명 허용 경로와 IP 쿼터, 로그인 사용자 쿼터, 429 응답 정책을 유지합니다. | [`docs/ops/api_access_policy.md`](ops/api_access_policy.md) |
| 의존성·공급망 고정 | 새 라이브러리는 사전 합의 없이 추가하지 않고 외부 참조와 스캔 차단 임계를 고정합니다. | [`AGENTS.md`](../AGENTS.md), [`docs/ops/supply_chain_policy.md`](ops/supply_chain_policy.md) |

---

## ML 누수 방지

| 원칙 | 한 줄 요약 | 근거 파일 |
| --- | --- | --- |
| 특징 생성 단일화 | 학습과 추론의 특징 생성은 [`src/ml/features.py`](../src/ml/features.py) 한 곳만 씁니다. | [`AGENTS.md`](../AGENTS.md), [`src/ml/features.py`](../src/ml/features.py), [`scripts/check_feature_single_source.py`](../scripts/check_feature_single_source.py), [`tests/test_serving_feature_parity.py`](../tests/test_serving_feature_parity.py), [`tests/test_feature_map_single_build.py`](../tests/test_feature_map_single_build.py) |
| 기준 시점(as-of) 이력 | 학습·추론 이력 특징은 기준 시점 이전 관측만 사용하고 운영 판정에는 as-of 이력을 주입합니다. | [`src/ml/institution_history.py`](../src/ml/institution_history.py), [`src/ml/repeat_history.py`](../src/ml/repeat_history.py), [`src/ml/auto_promotion.py`](../src/ml/auto_promotion.py), [`docs/ops/model_promotion_runbook.md`](ops/model_promotion_runbook.md) |
| 시계열 분할·폴드 누수 탐지 | 시간 기준으로 분할하고 어느 폴드도 R2 0.99를 넘지 않아야 합니다. | [`src/ml/splitters.py`](../src/ml/splitters.py), [`src/ml/promotion.py`](../src/ml/promotion.py), [`src/ml/trainer.py`](../src/ml/trainer.py), [`tests/test_attached_period_split.py`](../tests/test_attached_period_split.py) |
| 모델 승격은 증거에 결속 | 승격은 체크섬·표본·커밋·판정 시각 증거를 요구하고 기각·증거 실패의 우회를 막습니다. | [`docs/ops/model_promotion_evidence.md`](ops/model_promotion_evidence.md), [`docs/ops/model_promotion_runbook.md`](ops/model_promotion_runbook.md), [`src/ml/promotion.py`](../src/ml/promotion.py) |

---

## 적용 순서

1. 변경이 어느 계약 경계를 건드리는지 [인터페이스 계약](contracts.md)에서 확인합니다.
2. 위 표에서 관련 원칙의 근거 파일을 엽니다.
3. 선택지가 2개 이상이고 되돌리기 비싸면 [Astra 설계 판정 요청](orchestration/reviews/design_request_template.md)을 씁니다.
4. 고위험 영역(DB 스키마와 데이터 변환, ML 피처와 모델 교체, 인증과 보안)이면 [리뷰 요청](orchestration/reviews/gate_request_template.md)을 씁니다.
5. 확정된 판정은 [ADR](adr/README.md)로 남기고 색인에 등록합니다.

---

## 변경 이력

| 날짜 | 변경 내용 |
| --- | --- |
| 2026-12-28 | 최초 작성: 저장소 근거가 있는 설계 원칙 19개를 6개 분야로 나눔 |
