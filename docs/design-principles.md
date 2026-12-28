# 설계 원칙

> **작성일**: 2026-12-28
> **수정일**: 2026-12-28
> **버전**: v1.0.0
> **상태**: 운영 중
> **적용 범위**: 저장소 설계·변경 검토의 기준
> **정본 관계**: 이 문서는 저장소에 이미 있는 규칙을 설계 관점으로 요약한 것입니다. 충돌 시 [`AGENTS.md`](../AGENTS.md)와 각 근거 문서가 우선합니다.

---

## 사용법

설계 판정, 리뷰, 구현 전 검토에서 이 표를 기준선으로 씁니다. 표의 모든 항목은 실제 저장소 파일을 근거로 가지며, 근거가 없는 새 원칙을 여기에 추가하지 않습니다. 항목을 바꾸면 근거 파일과 이 문서를 같은 커밋에서 갱신합니다.

---

## 원칙

| 원칙 | 설계 시 지킬 것 | 근거 파일 |
| --- | --- | --- |
| 단일 진실 원천 | 규칙은 [`AGENTS.md`](../AGENTS.md), 현재 운영 상태는 [`CURRENT_STATE`](context/CURRENT_STATE.md), 문서 지도는 [`docs/README`](README.md)를 정본으로 삼고 같은 내용을 복제하지 않습니다. | [`AGENTS.md`](../AGENTS.md), [`docs/context/CURRENT_STATE.md`](context/CURRENT_STATE.md), [`docs/README.md`](README.md) |
| 데이터 무손실 | 기존 DB 테이블·컬럼 이름과 타입을 바꾸지 않습니다. 스키마 변경은 ORM 모델과 마이그레이션, 스키마 서명 시험을 함께 통과시킵니다. | [`AGENTS.md`](../AGENTS.md), [`src/app/core/db.py`](../src/app/core/db.py), [`migrations/env.py`](../migrations/env.py), [`tests/test_model_schema_parity.py`](../tests/test_model_schema_parity.py), [`tests/test_g1_schema_signature.py`](../tests/test_g1_schema_signature.py) |
| 특징 생성 단일화 | 학습과 추론의 특징 생성은 [`src/ml/features.py`](../src/ml/features.py) 한 곳만 씁니다. 소비자별로 특징을 다시 만들지 않습니다. | [`AGENTS.md`](../AGENTS.md), [`src/ml/features.py`](../src/ml/features.py), [`scripts/check_feature_single_source.py`](../scripts/check_feature_single_source.py), [`tests/test_serving_feature_parity.py`](../tests/test_serving_feature_parity.py), [`tests/test_feature_map_single_build.py`](../tests/test_feature_map_single_build.py) |
| 계약을 먼저 고정 | 병렬로 나누기 전에 HTTP API, DB, 특징, 캐시·큐·검색의 경계를 [인터페이스 계약](contracts.md)에 적습니다. 계약에 없는 내부 구현은 자유롭게 바꿀 수 있습니다. | [`docs/contracts.md`](contracts.md), [`docs/ops/orca_task_capsule_v2.md`](ops/orca_task_capsule_v2.md) |
| 반환 계약은 깔끔하게 바꾸기 | 반환 계약을 바꿀 때 하위 호환 래퍼를 남기지 않습니다. 검사하지 못한 값(`None`)과 측정값 `0`을 구분합니다. | [`docs/ops/orca_do_not_repeat.md`](ops/orca_do_not_repeat.md) |
| 계약 검증은 형과 값까지 | 판정을 사용자 표시 문구의 부분 일치로 고르지 않고, 계약 검증에서 타입과 값 집합을 함께 봅니다. | [`docs/ops/orca_do_not_repeat.md`](ops/orca_do_not_repeat.md) |
| 검사 불능은 실패 | 스캐너 실패·결과 파일 부재·검사 불능을 통과로 처리하지 않습니다. 근거가 없으면 fail-closed로 판정합니다. | [`docs/ops/supply_chain_policy.md`](ops/supply_chain_policy.md), [`docs/ops/orca_do_not_repeat.md`](ops/orca_do_not_repeat.md) |
| 실패 정책을 섞지 않기 | 일반 조회 캐시는 Redis 장애 시 프로세스 메모리로 degrade하고, 인증 세션 저장소는 fail-closed로 실패시킵니다. 두 저장소를 합치지 않습니다. | [`src/app/core/cache.py`](../src/app/core/cache.py), [`src/app/core/security.py`](../src/app/core/security.py) |
| 인증·세션 경계 | 세션 쿠키 이름과 CSRF 헤더 이름을 계약으로 유지하고, 상태 변경 요청은 출처 검사를 거칩니다. 익명 접근과 쿼터 정책은 정책 문서를 따릅니다. | [`src/app/core/security.py`](../src/app/core/security.py), [`src/app/core/origin_guard.py`](../src/app/core/origin_guard.py), [`docs/ops/api_access_policy.md`](ops/api_access_policy.md), [`tests/test_origin_guard.py`](../tests/test_origin_guard.py), [`tests/test_security_coverage.py`](../tests/test_security_coverage.py) |
| 모델 승격은 증거에 결속 | 승격 판정은 champion·challenger 체크섬, 표본 해시, 코드 커밋, 판정 시각을 모두 갖춰야 합니다. 기각과 증거 결속 실패는 우회할 수 없습니다. | [`docs/ops/model_promotion_evidence.md`](ops/model_promotion_evidence.md), [`docs/ops/model_promotion_runbook.md`](ops/model_promotion_runbook.md), [`src/ml/promotion.py`](../src/ml/promotion.py) |
| 드리프트 관측은 비파괴 | 드리프트 모니터링은 운영 학습 데이터셋을 덮어쓰지 않습니다. 표본 부족을 정상(`STABLE`)으로 오인하지 않고 명시적 상태로 남깁니다. | [`docs/ops/psi_drift_monitoring.md`](ops/psi_drift_monitoring.md), [`src/ml/monitoring.py`](../src/ml/monitoring.py), [`src/ml/drift_verdict.py`](../src/ml/drift_verdict.py) |
| 검색 읽기 모델 정합성 | Meilisearch는 목록 읽기 모델이며 정본은 DB입니다. 읽기 모델과 DB의 정합성은 동기화 코드와 정합성 시험으로 확인합니다. | [`src/app/services/search_index.py`](../src/app/services/search_index.py), [`src/app/services/search_index_parity.py`](../src/app/services/search_index_parity.py), [`tests/test_search_index_parity.py`](../tests/test_search_index_parity.py) |
| 측정 없이 성능을 주장하지 않기 | 레이턴시·성능 판정은 표본 수, 워밍업, 동시성, 측정 환경을 갖춘 규약으로만 합니다. 측정치를 계약 시험과 섞지 않습니다. | [`docs/ops/latency_gate_protocol.md`](ops/latency_gate_protocol.md), [`docs/ops/dev_principles.md`](ops/dev_principles.md) |
| 반복은 게이트로 닫기 | 같은 문제가 두 번 나오면 린트·게이트·시험으로 옮깁니다. 기존 시험 단언을 약화하거나 삭제해 통과시키지 않습니다. | [`docs/ops/dev_principles.md`](ops/dev_principles.md), [`scripts/orca_scope_guard.py`](../scripts/orca_scope_guard.py), [`scripts/validate_agent_rules.py`](../scripts/validate_agent_rules.py) |
| 의존성과 공급망 고정 | 새 라이브러리는 사전 합의 없이 추가하지 않습니다. 외부 의존성·워크플로 참조는 고정하고 공급망 스캔 차단 임계를 임의로 낮추지 않습니다. | [`AGENTS.md`](../AGENTS.md), [`docs/ops/supply_chain_policy.md`](ops/supply_chain_policy.md) |
| 판정은 파일로 남기기 | 설계 판정은 [ADR](adr/README.md)에 남기고, 되돌리기 비싼 변경은 [Astra 판정·리뷰 양식](orchestration/reviews/README.md)으로 검토합니다. | [`docs/adr/README.md`](adr/README.md), [`docs/orchestration/reviews/README.md`](orchestration/reviews/README.md) |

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
| 2026-12-28 | 최초 작성: 저장소 근거가 있는 설계 원칙 15개와 적용 순서 |
