# 인터페이스 계약

> **작성일**: 2026-12-28
> **수정일**: 2026-12-28
> **버전**: v1.0.0
> **상태**: 운영 중
> **적용 범위**: 병렬 작업 전에 동결하는 저장소 내부·외부 접점
> **관련 문서**: [설계 원칙](design-principles.md), [ADR 색인](adr/README.md), [Astra 판정·리뷰 양식](orchestration/reviews/README.md)

---

## 목적

작업을 여러 갈래로 나누기 전에 서로 맞물리는 접점을 고정합니다. 계약 문서는 구현 세부나 필드 목록을 그대로 베끼지 않고 **정본 파일, 소비자, 고정한 약속, 검증 시험, 변경 절차**를 가리킵니다. 계약에 없는 내부 구현은 각 작업자가 자유롭게 바꿀 수 있습니다.

---

## 계약 기록 양식

새 계약을 추가하거나 기존 계약의 약속을 바꿀 때 아래 칸을 채웁니다.

| 칸 | 내용 |
| --- | --- |
| 이름 | 계약 경계를 식별하는 짧은 이름 |
| 정본 경로 | 그 계약을 정의하는 실제 파일 또는 디렉터리 |
| 소비자 | 계약을 읽거나 호출하는 쪽 |
| 고정한 약속 | 바뀌면 소비자가 깨지는 최소 성질 |
| 검증 | 계약을 확인하는 시험·스크립트 |
| 변경 절차 | 깨는 변경을 할 때 선행하는 판정·리뷰·갱신 |

---

## 현재 계약 색인

| 이름 | 정본 경로 | 소비자 | 고정한 약속 | 검증 |
| --- | --- | --- | --- | --- |
| 공개 HTTP API | [`src/app/main.py`](../src/app/main.py), [`src/app/api/v1/`](../src/app/api/v1/), [`src/app/schemas/`](../src/app/schemas/) | 화면·클라이언트, 내부 도구 | `/api/v1` 경로와 요청·응답 스키마, 상태 코드, 인증·쿼터 정책 | [`tests/test_origin_guard.py`](../tests/test_origin_guard.py), [`tests/test_security_coverage.py`](../tests/test_security_coverage.py) |
| 익명 접근과 쿼터 | [`docs/ops/api_access_policy.md`](ops/api_access_policy.md), [`src/app/core/security.py`](../src/app/core/security.py) | 공개 API 라우트, 클라이언트 | 익명 허용 경로와 IP 쿼터, 로그인 사용자 쿼터, 429 응답, Redis 장애 시 정책 | [`docs/ops/api_access_policy.md`](ops/api_access_policy.md) |
| DB 스키마 | [`src/app/core/db.py`](../src/app/core/db.py), [`src/app/models/`](../src/app/models/), [`migrations/env.py`](../migrations/env.py), [`migrations/versions/`](../migrations/versions/) | 백엔드, 수집·학습 태스크, 마이그레이션 | 테이블·컬럼 이름과 타입, 인덱스·제약, 마이그레이션 순서 | [`tests/test_model_schema_parity.py`](../tests/test_model_schema_parity.py), [`tests/test_g1_schema_signature.py`](../tests/test_g1_schema_signature.py) |
| ML 특징 | [`src/ml/features.py`](../src/ml/features.py) | [`src/ml/trainer.py`](../src/ml/trainer.py), [`src/ml/predictor.py`](../src/ml/predictor.py), [`src/app/api/v1/predictions.py`](../src/app/api/v1/predictions.py) | 학습·추론 공통 특징 이름과 생성 규칙, 결측 표현 | [`tests/test_serving_feature_parity.py`](../tests/test_serving_feature_parity.py), [`tests/test_feature_map_single_build.py`](../tests/test_feature_map_single_build.py), [`scripts/check_feature_single_source.py`](../scripts/check_feature_single_source.py) |
| 모델 레지스트리 승격 | [`src/ml/promotion.py`](../src/ml/promotion.py), [`docs/ops/model_promotion_evidence.md`](ops/model_promotion_evidence.md) | 재학습 태스크, 운영 모델 로더 | 승격 판정의 체크섬·표본·커밋 결속, 기각·실패의 우회 불가 | [`docs/ops/model_promotion_evidence.md`](ops/model_promotion_evidence.md), [`docs/ops/model_promotion_runbook.md`](ops/model_promotion_runbook.md) |
| 조회 캐시와 인증 세션 저장소 | [`src/app/core/cache.py`](../src/app/core/cache.py), [`src/app/core/security.py`](../src/app/core/security.py) | API 핸들러, 세션 인증 | 캐시 장애 시 degrade, 세션 저장소 장애 시 fail-closed, 세션 키와 만료 | [`tests/test_cache_reconnect_and_session_store.py`](../tests/test_cache_reconnect_and_session_store.py) |
| 세션 쿠키·CSRF·출처 검사 | [`src/app/core/security.py`](../src/app/core/security.py), [`src/app/core/origin_guard.py`](../src/app/core/origin_guard.py) | 브라우저, 상태 변경 API | 세션 쿠키 `bidbox_session`, CSRF 쿠키·헤더 이름, 동일 출처와 허용 목록 검사 | [`tests/test_origin_guard.py`](../tests/test_origin_guard.py), [`tests/test_security_coverage.py`](../tests/test_security_coverage.py) |
| 비동기 작업 큐 | [`src/tasks/worker.py`](../src/tasks/worker.py), [`src/tasks/`](../src/tasks/) | API·스케줄러, Arq 워커 | 등록된 작업 함수 이름과 인자, cron 등록, 재시도·중복 방지 규약 | [`tests/test_worker_compose.py`](../tests/test_worker_compose.py) |
| 검색 읽기 모델 | [`src/app/services/search_index.py`](../src/app/services/search_index.py), [`src/app/services/search_index_parity.py`](../src/app/services/search_index_parity.py) | 공고 검색 화면, 동기화 태스크 | Meilisearch 문서 키와 필드, 정본 DB와의 동기화·정합성 | [`tests/test_search_index_parity.py`](../tests/test_search_index_parity.py) |

---

## 경계별 고정 사항

### HTTP API

- 경로 접두사와 라우터 등록은 [`src/app/main.py`](../src/app/main.py)와 [`src/app/api/v1/`](../src/app/api/v1/)가 정본입니다.
- 요청·응답 형식은 [`src/app/schemas/`](../src/app/schemas/)의 스키마가 정본입니다. 필드 목록을 이 문서에 복제하지 않습니다.
- 익명 허용 경로, 쿼터, 429 응답은 [`docs/ops/api_access_policy.md`](ops/api_access_policy.md)를 따릅니다.
- 상태 코드나 응답 필드를 깨는 변경은 [ADR](adr/README.md)과 이 색인을 함께 갱신합니다.

### DB 스키마

- SQLAlchemy 모델은 [`src/app/models/`](../src/app/models/), 연결과 세션은 [`src/app/core/db.py`](../src/app/core/db.py)가 정본입니다.
- 마이그레이션은 [`migrations/versions/`](../migrations/versions/)에 두고 [`migrations/env.py`](../migrations/env.py)의 설정을 따릅니다.
- 테이블·컬럼 이름과 타입은 데이터 무손실 원칙에 따라 보존하며, 스키마 서명 시험을 통과해야 합니다.

### ML 특징과 모델

- 특징 생성은 [`src/ml/features.py`](../src/ml/features.py)만 사용합니다. 학습 쪽과 추론 쪽에서 같은 특징을 다시 정의하지 않습니다.
- 모델 승격은 `paired_verdict.json`의 `verdict`가 `approved`일 때 `champion_checksum`, `challenger_checksum`, `sample_hash`, `code_commit`, `decided_at` 다섯 필드가 모두 비어 있지 않아야 합니다. `rejected` 판정과 `approved` 증거 결속 실패는 `--force`로 우회할 수 없습니다. 상세는 [`docs/ops/model_promotion_evidence.md`](ops/model_promotion_evidence.md)를 따릅니다.
- ML 변경의 리뷰 요청은 [리뷰 요청 양식](orchestration/reviews/gate_request_template.md)의 ML 변경 확인 절을 채웁니다.

### 캐시·세션·보안

- 조회 캐시와 인증 세션 저장소의 실패 정책을 섞지 않습니다. 캐시는 degrade, 세션은 fail-closed입니다.
- 세션 쿠키 이름, CSRF 쿠키·헤더 이름, 출처 검사 규칙은 [`src/app/core/security.py`](../src/app/core/security.py)와 [`src/app/core/origin_guard.py`](../src/app/core/origin_guard.py)가 정본입니다.
- 비밀값은 문서와 코드에 실제 값을 노출하지 않고 환경변수·비밀 저장소로만 다룹니다.

### 작업 큐

- 작업 함수와 cron 등록은 [`src/tasks/worker.py`](../src/tasks/worker.py)가 정본입니다.
- 작업 인자나 반환 형식을 바꾸면 생산자와 소비자를 같은 커밋에서 갱신합니다.

### 검색 읽기 모델

- Meilisearch는 목록 읽기 모델이며 원본 정본은 DB입니다.
- 문서 키·필드·동기화 규칙은 [`src/app/services/search_index.py`](../src/app/services/search_index.py)에 두고 정합성 시험을 함께 갱신합니다.

---

## 변경 절차

1. 계약을 깨는 변경은 먼저 [설계 원칙](design-principles.md)과 관련 ADR을 확인합니다.
2. 되돌리기 비싼 선택은 [Astra 설계 판정 요청](orchestration/reviews/design_request_template.md)으로 판정을 받고 [ADR](adr/README.md)로 남깁니다.
3. DB 스키마와 데이터 변환, ML 피처와 모델 교체, 인증과 보안 변경은 [리뷰 요청](orchestration/reviews/gate_request_template.md)을 거칩니다.
4. 정본 경로, 소비자, 시험, 이 색인 표를 같은 커밋에서 갱신합니다.
5. 반환 계약을 바꿀 때 하위 호환 래퍼를 남기지 않고, 호출부와 시험을 함께 고칩니다.
6. 계약을 확정하지 않은 채 병렬 작업을 나누지 않습니다. 확정한 계약과 판정만 작업 지시에 싣습니다.

---

## 변경 이력

| 날짜 | 변경 내용 |
| --- | --- |
| 2026-12-28 | 최초 작성: 계약 기록 양식, 현재 계약 색인, 경계별 고정 사항, 변경 절차 |
