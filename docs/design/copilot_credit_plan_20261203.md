# 코파일럿 크레딧 차감 1차 구현 계획 (PG 없이)

> **작성일**: 2026-12-03
> **수정일**: 2026-12-04
> **근거 결정**: D4-5 우선순위 변경(2026-12-03, 코파일럿 요금은 크레딧 차감 방식을 우선 계획), D4-3(PG 선정·계약)은 대기
> **상위 설계**: [AI 입찰 코파일럿 1~4단계 설계](ai_bid_copilot_stages_design_20261130.md) 6.2, 8.4, 9.3
> **정본 사양**: 코디네이터 Task Capsule `task_755a8143215c`
> **버전**: 1.0
> **성격**: 설계 문서 전용. 이 문서는 코드·마이그레이션·운영 DB 를 바꾸지 않는다.

---

## 0. 결정 요약

| 항목 | 결정 |
| --- | --- |
| 결제 수단 | 1차는 크레딧 차감. PG 결제·구독 자동 갱신은 D4-3 뒤로 미룬다 |
| 크레딧 공급 | 관리자 수동 지급만. 가입 자동 지급은 하지 않는다(4.7 결정표) |
| 차감 대상 | `deep_report` 1종. 인쇄 리포트와 PDF 리포트가 같은 차감 단위를 공유한다. 2026-12-04 결정으로 `deep_report` 는 무료를 유지하므로 실제 차감은 유료 전환 시점에 시작한다 |
| 원장 | 신규 `billing_credit_ledger` 1개. 기존 `copilot_usage_ledger` 는 이용권 한도 전용으로 유지한다 |
| 잔액 | 원장 `delta` 합계. 별도 잔액 컬럼을 두지 않는다 |
| 동시성 | 사용자 행 `SELECT ... FOR UPDATE` 잠금 + 원장 `idempotency_key` 유일 제약 |
| 화면 | 마이페이지에 보유 크레딧과 최근 내역을 추가한다. 이용권 사용량 막대는 그대로 둔다 |
| 롤아웃 | `COPILOT_CREDITS_ENABLED=false` 기본. 지급·원장 배포 후 스모크 시험을 거쳐 켠다 |

1차 범위의 핵심은 **PG 없이도 지급·차감·조회·환원이 닫히는가**이다. 결제·가격·세금계산서·현금영수증은 이 문서의 범위가 아니다.

---

## 1. 현행 코드와 테이블

### 1.1 코파일럿 요금 관련 테이블

| 테이블 | 핵심 컬럼 | 현재 역할 | 근거 |
| --- | --- | --- | --- |
| `copilot_plans` | `code`, `monthly_quota`, `features`(JSON), `active` | 요금제별 월 이용 한도 정의 | `src/app/models/copilot.py:132` |
| `account_copilot_entitlements` | `user_id`, `plan_code`, `period_start`, `period_end`, `granted_by`, `note` | 회원에게 부여한 이용권 1구간 | `src/app/models/copilot.py:152` |
| `copilot_usage_ledger` | `user_id`, `period_start`, `bid_ntce_no`, `bid_ntce_ord`, `feature`, `units`, `created_at` | 이용권 한도 차감 기록. 같은 사용자·월·공고·차수·기능은 1건 | `src/app/models/copilot.py:179` |
| `copilot_plan_prices` | `plan_code`, `price_krw`, `billing_period`, `effective_from`, `effective_to`, `active` | 가격표. 현재 코드가 읽는 곳이 없다 | `src/app/models/copilot.py:275` |
| `copilot_usage_events` | `user_id`, `event`, `bid_ntce_no`, `bid_ntce_ord`, `card`, `dwell_ms`, `created_at` | 화면 동작 이용 기록. 차감과 무관 | `src/app/models/copilot.py:93` |

`copilot_plan_prices.billing_period` 는 `monthly`(구독)와 `single`(단건)을 구분한다(`src/app/models/copilot.py:70-72`, `:276-278`). 1차 크레딧은 이 테이블에 값을 쓰지 않는다. 가격 숫자는 D4-5 확정 전까지 코드·문서·화면 어디에도 확정값으로 두지 않는다.

### 1.2 현행 차감 규칙과 구현 위치

| 규칙 | 현재 동작 | 근거 |
| --- | --- | --- |
| 차감 대상 판정 | 기능 등록표에서 `tier_now == "paid"` 인 기능만 차감. 현재 6개 기능 모두 `tier_now` 가 `free` 라 실제 차감은 일어나지 않는다 | `src/app/services/copilot/features.py:47-54`, `src/app/services/copilot/entitlements.py:267-274` |
| 월 기준 | KST 달력 월 1일 00:00 을 UTC naive 로 환산. KST 1일 00:00~09:00 사용량이 전월로 새지 않는다 | `src/app/services/copilot/entitlements.py:120` |
| 적용 이용권 선택 | `period_start <= now < period_end` 중 가장 늦게 시작한 1건. 없으면 `free` 기본값 | `src/app/services/copilot/entitlements.py:110-155` |
| 월 한도 | 이번 달 `units` 합 + 이번 차감 단위가 `monthly_quota` 를 넘으면 거부 | `src/app/services/copilot/entitlements.py:216-221`, `:293-300` |
| 재열람 | 같은 사용자·월·공고·차수·기능 원장이 있으면 `already_charged` 로 통과 | `src/app/services/copilot/entitlements.py:193-213`, `:276-291` |
| 동시 요청 | 유일 제약 INSERT. `IntegrityError` 면 롤백 후 이미 차감된 것으로 처리 | `src/app/models/copilot.py:167-175`, `src/app/services/copilot/entitlements.py:302-322` |
| 무료 기능 | 원장에 쓰지 않고 항상 허용 | `src/app/services/copilot/entitlements.py:267-274` |
| 차감 시점 | 인쇄 라우트는 카드 조립 전, PDF 라우트는 PDF 생성 전에 차감한다 | `src/app/api/ui.py:508-516`, `:591-601` |
| 부족 화면(인쇄) | 리포트 본문 대신 `quota_blocked` 안내를 렌더한다 | `src/app/api/ui.py`, `src/app/templates/bids/notice_report_blocked.html` |
| 부족 응답(PDF) | 403 과 "이번 달 사용량을 모두 사용했습니다" 문구 | `src/app/api/ui.py:597-606` |
| 마이페이지 | 이번 달 `used / quota` 막대만 보여 준다 | `src/app/api/ui.py:788-790`, `src/app/templates/accounts/mypage.html:51-67` |
| 관리자 부여 | CLI 스크립트가 기본 dry-run, `--execute` 일 때 `grant_entitlement` 호출 | `scripts/copilot_grant_entitlement.py:69-109`, `src/app/services/copilot/entitlements.py:158-190` |
| 관리자 조회 | staff 전용 지표 API 와 크레딧 조회·지급·조정 API 가 있다 | `src/app/api/v1/copilot.py:212`, `:231`, `:275`, `src/app/api/v1/accounts.py:373-375` |

### 1.3 현행 구조의 한계

현행 원장은 **이용권 한도 소진 기록**이지 **잔액 원장**이 아니다.

1. 차감만 있고 충전·환불·조정 행이 없다. 잔액을 계산할 수 없다.
2. `units` 는 항상 양수이고, `monthly_usage()` 는 이 값을 그대로 합산한다(`src/app/services/copilot/entitlements.py:216-239`). 충전 행을 같은 테이블에 넣으면 사용량이 부풀려진다.
3. 유일 제약이 `(user_id, period_start, bid_ntce_no, bid_ntce_ord, feature)` 이고 `bid_ntce_no`·`bid_ntce_ord` 가 NOT NULL 이다(`src/app/models/copilot.py:167-196`). 공고와 무관한 충전 행을 넣을 수 없다.
4. 이용권은 기간이 끝나면 사라진다. 크레딧은 기간과 무관하게 잔액으로 남아야 한다.
5. PDF·인쇄는 차감 후 생성하므로, 생성이 실패하면 이용권만 소모되고 콘텐츠는 없다.

따라서 1차는 **기존 원장을 건드리지 않고 크레딧 원장을 하나 추가**하는 쪽이 데이터 보존과 구현 위험 모두에서 낫다.

---

## 2. 원장 두 안 비교

### 2.1 안 A: 신규 `billing_credit_ledger` (권장)

설계서 8.4 가 이미 이름을 정한 `billing_credit_ledger` 를 5개 결제 테이블 중 **하나만 먼저** 만든다. `billing_customers`, `billing_subscriptions`, `billing_payments`, `billing_invoices` 는 D4-3 전까지 만들지 않는다.

| 컬럼 | 타입 | NULL | 설명 |
| --- | --- | --- | --- |
| `id` | BIGINT PK | 아니오 | 자동 증가 |
| `user_id` | BIGINT FK | 아니오 | `accounts_customuser.id`, `ON DELETE CASCADE` |
| `kind` | VARCHAR(16) | 아니오 | `grant`, `spend`, `refund`, `adjust` |
| `delta` | INT | 아니오 | 부호 있는 증감. 지급·환불·양수 조정은 `+`, 차감·음수 조정은 `-` |
| `feature` | VARCHAR(20) | 예 | 차감 기능. 1차는 `deep_report` |
| `bid_ntce_no` | VARCHAR(40) | 예 | 차감·환불 대상 공고번호 |
| `bid_ntce_ord` | VARCHAR(10) | 예 | 차감·환불 대상 공고차수 |
| `source` | VARCHAR(20) | 아니오 | `admin`, `payment`, `promotion`, `system` |
| `source_ref` | VARCHAR(100) | 예 | 관리자 지급 요청 키, 향후 PG 결제 ID |
| `ref_ledger_id` | BIGINT FK | 예 | 환불이 가리키는 차감 행. `billing_credit_ledger.id`, `ON DELETE SET NULL` |
| `actor_user_id` | BIGINT FK | 예 | 지급·조정한 관리자. `accounts_customuser.id`, `ON DELETE SET NULL` |
| `memo` | VARCHAR(255) | 예 | 지급 사유·정정 사유 |
| `idempotency_key` | VARCHAR(100) | 아니오 | 유일 제약. 중복 지급·중복 환불 방지 |
| `created_at` | DATETIME | 아니오 | UTC naive |

인덱스와 제약:

| 이름 | 대상 | 종류 |
| --- | --- | --- |
| `uq_billing_credit_ledger_idempotency` | `idempotency_key` | UNIQUE |
| `ix_billing_credit_ledger_user_created` | `user_id`, `created_at` | INDEX |
| `ix_billing_credit_ledger_notice` | `user_id`, `feature`, `bid_ntce_no`, `bid_ntce_ord` | INDEX |

잔액은 항상 `SELECT COALESCE(SUM(delta), 0) FROM billing_credit_ledger WHERE user_id = :uid` 로 구한다. 잔액 컬럼을 두지 않으므로 원장과 잔액이 어긋날 수 없다.

장점:

- 기존 테이블·컬럼·제약을 하나도 바꾸지 않는다(G1).
- 지급·차감·환불·조정이 한 테이블에 남아 감사 추적이 단순하다.
- `source`·`source_ref` 로 PG 도입 뒤 결제 행을 같은 원장에 자연스럽게 연결할 수 있다.
- 운영 DB 에서 문제가 생기면 신규 테이블만 롤백할 수 있다.

단점:

- 심층 리포트 중복 차감 방지가 `copilot_usage_ledger`(이용권)와 `billing_credit_ledger`(크레딧) 두 곳에 존재한다. `entitlements.consume()` 한 곳에서 두 원장을 함께 판정해야 한다.
- 스키마 서명 시험과 테이블 목록 시험을 갱신해야 한다.
- 관리자 조회에서 이용권 사용량과 크레딧 사용량을 합쳐 보여 주려면 별도 집계가 필요하다. 1차는 두 지표를 분리 표시한다.

### 2.2 안 B: 기존 `copilot_usage_ledger` 확장

기존 테이블에 `kind`, `source`, `ref_ledger_id`, `actor_user_id` 등을 추가하고, `bid_ntce_no`·`bid_ntce_ord` 를 NULL 허용으로 바꾸며, 유일 제약을 `(user_id, period_start, feature, kind, ...)` 로 재정의하는 안이다.

| 비교 항목 | 안 A(신규 원장) | 안 B(기존 확장) |
| --- | --- | --- |
| 기존 테이블 변경 | 없음 | 컬럼 추가, NULL 허용 변경, 유일 제약 재정의 |
| 기존 행 보존 | 그대로 | 의미 재해석 필요. `units` 양수 합이 사용량이라는 가정이 깨짐 |
| 충전 행 표현 | 자연스러움 | `bid_ntce_no` NULL 허용과 제약 변경 필요 |
| 환불 | 상쇄 행 추가 | 음수 `units` 또는 상태 컬럼 필요. `monthly_usage` 합산 깨짐 |
| 잔액 | `SUM(delta)` | `kind` 별 부호 계산. 기존 행 backfill 필요 |
| 마이그레이션 위험 | 신규 테이블 생성만 | 운영 테이블 ALTER + 제약 변경 + backfill |
| G1 데이터 무손실 | 위반 없음 | 스키마 변경과 의미 변경으로 검증 부담 큼 |
| PG 연결 | `source`·`source_ref` 로 확장 | 결국 `billing_credit_ledger` 를 또 만들어야 함 |
| 구현량 | 원장 1개 + 서비스 1개 | 기존 서비스 전면 수정 + 마이그레이션 + 회귀 위험 |

### 2.3 추천

**안 A 를 채택한다.** 이유는 세 가지다.

1. 기존 `copilot_usage_ledger` 는 "이번 달 이용권을 몇 번 썼는가"라는 단일 의미를 유지해야 한다. 여기에 충전·환불을 섞으면 `monthly_usage()` 와 마이페이지 막대, 기존 시험이 모두 흔들린다.
2. G1 원칙상 운영 테이블의 제약 변경과 backfill 은 피하는 편이 낫다. 신규 테이블은 기존 행 수·스키마를 건드리지 않는다.
3. 안 B 도 PG 도입 시점에는 결국 `billing_credit_ledger` 가 필요하다. 지금 안 A 로 가면 나중에 원장을 옮기는 이중 작업이 없다.

이름은 설계서 8.4 와 맞춰 `billing_credit_ledger` 로 한다. 다만 1차에는 결제 행이 없고 `source='admin'` 지급만 들어간다. 테이블 자체는 PG 에 의존하지 않는다.

---

## 3. 1차 범위 (PG 없음)

### 3.1 전체 흐름

```mermaid
flowchart TD
    A[심층 리포트 요청<br/>인쇄 또는 PDF] --> B[preview<br/>이용권 한도·크레딧 잔액 판정]
    B -- 불가 --> F[부족 안내<br/>이용권 N/M + 크레딧 잔액]
    B -- 가능 --> C[카드·PDF 생성]
    C -- 예외 --> H[차감 없음<br/>오류 응답]
    C -- 성공 --> D[consume<br/>이용권 원장 또는 크레딧 원장 1건]
    D -- 경합으로 불가 --> F
    D -- 성공 --> E[콘텐츠 응답]
```

차감을 생성 **뒤**로 옮기는 것이 이 흐름의 핵심이다. 생성 실패 시 차감 자체가 없으므로 환원할 것이 없다. `preview` 는 비용이 큰 PDF 생성을 막기 위한 읽기 전용 사전 판정이고, 최종 판정은 `consume` 이 한다.

### 3.2 지급

| 항목 | 1차 구현 |
| --- | --- |
| 지급 경로 | staff 전용 API + 운영 CLI 스크립트 |
| 지급 단위 | 정수 크레딧. 1회 1~1000개, 요청마다 `idempotency_key` 필수 |
| 지급 원장 | `kind='grant'`, `delta=+N`, `source='admin'`, `actor_user_id=staff.id`, `memo` |
| 가입 자동 지급 | 하지 않음. D4-5 무료 범위 확정 전에는 운영자가 필요한 회원에게만 지급 |
| 중복 지급 | 같은 `idempotency_key` 는 새 행을 만들지 않고 기존 행을 돌려준다 |
| 회수·정정 | `kind='adjust'`, 음수 `delta`. 결과 잔액이 0 미만이면 거부 |

바꿀 파일:

- `src/app/models/copilot.py`: `BillingCreditLedger` 추가, `CREDIT_KIND_*`·`CREDIT_SOURCE_*` 상수 추가
- `src/app/models/__init__.py`: 모델 import·`__all__` 추가
- `src/app/services/copilot/credits.py`(신규): `balance`, `grant`, `spend`, `refund`, `adjust`, `history`
- `migrations/versions/<신규 리비전>_add_billing_credit_ledger.py`(신규)
- `src/app/api/v1/copilot.py`: staff 지급·조회 엔드포인트
- `scripts/copilot_grant_credits.py`(신규): 기본 dry-run, `--execute` 로 지급
- `.env.example`: `COPILOT_CREDITS_ENABLED=false` 추가
- `src/app/core/config.py`: `COPILOT_CREDITS_ENABLED: bool = False` 추가

### 3.3 차감 지점

| 후보 | 1차 포함 | 근거 |
| --- | --- | --- |
| 인쇄 리포트 `GET /bids/{pk}/strategy/print` | 포함 | 이미 `deep_report` 로 `consume()` 을 호출한다(`src/app/api/ui.py:508-516`). 설계서 6.4 도 같은 기능으로 과금한다 |
| PDF 리포트 `GET /bids/{pk}/strategy/pdf` | 포함 | 같은 `deep_report` 로 `consume()` 을 호출한다(`src/app/api/ui.py:591-601`). 설계서 8.4 의 "공고 1건 심층 리포트 = 크레딧 1" 과 대응한다 |
| 02 카드 원문 리스크 상세 | 제외 | `features.py:52` 에서 `tier_now=free`(3단계 시범)이고, 카드 API 는 차감 훅이 없다(`src/app/api/v1/copilot.py:167-185`). 4단계 tier 전환(D4-5) 전에는 손대지 않는다 |
| 03 카드 발주처 성향 상세 | 제외 | `tier_stage4` 가 `summary_free_detail_paid` 이지만(`features.py:51`), 요약·상세 분리 과금은 D4-5 확정이 필요하다 |
| 목록 칩·3줄 요약·01 카드 | 제외 | `tier_now=free` 이며 무료 기능으로 유지한다(`features.py:48-50`) |

1차 차감 단가는 `deep_report=1` 하나다. `features.FeatureSpec.units` 를 그대로 읽어 기능별 단가를 바꿀 수 있게 둔다(`src/app/services/copilot/features.py:32-44`). 다만 02·03 카드를 유료로 바꾸는 일은 이 문서의 범위가 아니다.

### 3.4 차감 순서와 재열람

> **2026-12-04 사용자 결정**: 심층 리포트(`deep_report`)는 무료(`tier_now=free`)를 유지한다.
> 그래서 현재 크레딧 차감은 일어나지 않으며(`src/app/services/copilot/features.py:53`,
> `src/app/services/copilot/entitlements.py:307-316`), 차감 경로(`deep_report=1`)는 유료 전환 시점에
> tier 를 바꾸면 동작하도록 준비만 되어 있다. 아래 1단계의 무료 분기가 현재 동작과 일치한다.

`entitlements.consume()` 을 다음 순서로 확장한다.

| 순서 | 판정 | 기록 |
| --- | --- | --- |
| 1 | 기능이 `tier_now != paid` | 무료. 원장 없음 |
| 2 | 같은 사용자·월·공고·차수·기능의 `copilot_usage_ledger` 가 이미 있음 | `already_charged`. 추가 기록 없음 |
| 3 | 같은 사용자·공고·차수·기능의 **환불되지 않은** 크레딧 차감 행이 이미 있음 | `already_charged`. 추가 기록 없음 |
| 4 | 이번 달 이용권 사용량 + 단위 <= `monthly_quota` | `copilot_usage_ledger` 1건. 크레딧 차감 없음 |
| 5 | 크레딧 잔액 >= 단위 | `billing_credit_ledger` 에 `kind='spend'`, `source='system'`, `delta=-단위` 1건 |
| 6 | 둘 다 부족 | 거부. 기존 `quota_exceeded` 사유를 유지하고 `credit_balance`·`credit_required` 를 함께 돌려준다 |

- **이용권 우선**: 구독·시범 이용권의 월 한도를 먼저 소진하고, 남은 공고만 크레딧으로 넘긴다. 월말에 사라지는 이용권을 먼저 쓰는 편이 사용자에게 유리하고, 기존 무료 이용권 동작도 그대로 유지된다.
- **재열람**: 설계서 6.2 의 "같은 공고 같은 기간 재열람은 1회만 차감"을 유지한다. 기준 기간은 KST 달력 월이다. 인쇄 후 PDF 를 내려받아도 같은 달·같은 공고면 추가 차감이 없다. 영구 무료로 바꾸는 안은 기존 유일 제약과 `period_start` 의미를 바꾸므로 1차에서 제외한다.
- **크레딧 차감은 `copilot_usage_ledger` 에 쓰지 않는다.** 크레딧 사용량을 이용권 사용량에 더하면 마이페이지 막대와 `monthly_usage()` 가 부풀려진다. 크레딧 사용은 `billing_credit_ledger` 와 마이페이지 크레딧 내역에서만 보인다.
- **환불된 차감**: `refund` 행이 `ref_ledger_id` 로 차감 행을 가리키면 그 차감은 "활성 차감"이 아니다. 같은 공고를 다시 열면 새 차감 행을 만들 수 있다.

바꿀 파일:

- `src/app/services/copilot/entitlements.py`: `ConsumePreview` 추가, `preview()` 추가, `consume()` 에 크레딧 분기와 `source`·`credit_balance`·`credit_required` 추가
- `src/app/services/copilot/credits.py`: `spend()` 의 활성 차감 조회와 잔액 검사
- `src/app/core/config.py`: `COPILOT_CREDITS_ENABLED` 가 꺼져 있으면 4·5·6 분기를 건너뛰고 현행과 똑같이 동작

`ConsumeResult` 는 기존 필드를 유지하고 끝에 `source: str = "quota"`, `credit_balance: int = 0`, `credit_required: int = 0`, `credit_entry_id: int | None = None` 을 더한다. `credit_entry_id` 는 크레딧 차감 행의 `id` 이며, 차감 성공 후 응답 직전 예외가 났을 때 `credits.refund(credit_entry_id)` 로 되돌리는 데 쓴다. 기존 호출부와 시험이 필드명으로만 비교하므로 호환된다. `ConsumePreview` 는 같은 값에서 `charged`·`credit_entry_id` 를 뺀 읽기 전용 판정이다.

크레딧 차감 행의 `idempotency_key` 는 `spend:{user_id}:{uuid4}` 로 요청마다 새로 만든다. 같은 공고 재차감 방지는 키가 아니라 3.7 의 사용자 행 잠금과 "환불되지 않은 활성 차감" 조회가 담당한다. 키를 `공고·기간` 으로 고정하면 환불 뒤 재차감이 유일 제약에 막히므로 고정 키를 쓰지 않는다. 지급은 `grant:{요청 키}`, 환불은 `refund:{차감 id}`, 조정은 `adjust:{요청 키}` 로 고정해 중복 요청을 막는다.

### 3.5 잔액 부족 화면

| 화면 | 현재 | 1차 |
| --- | --- | --- |
| 인쇄 `notice_report_blocked.html` | `quota_blocked` 이면 이용권 N/M 안내만 표시 | 이용권이 부족하고 크레딧도 부족하면 "이번 달 이용량 N/M, 보유 크레딧 K개, 필요 1개"와 마이페이지 링크를 표시한다. 크레딧이 있으면 정상 리포트를 보여 준다 |
| PDF 라우트 | 403 + 이용권 문구(`src/app/api/ui.py:597-606`) | 403 을 유지하되 문구에 보유 크레딧과 필요 수량을 넣는다. 결제 페이지가 없으므로 "관리자에게 크레딧 지급을 요청" 안내로 끝낸다 |
| 마이페이지 | 이용권 막대만(`mypage.html:51-67`) | 이용권 막대 아래에 "보유 크레딧 N개"와 최근 10건 내역(일시, 증감, 사유, 공고번호)을 추가한다 |

바꿀 파일:

- `src/app/api/ui.py`: 인쇄·PDF 라우트의 `preview`/`consume` 순서, 부족 문맥, 마이페이지 크레딧 문맥
- `src/app/templates/bids/notice_report_blocked.html`: 부족 안내에 크레딧 값 추가
- `src/app/templates/accounts/mypage.html`: 크레딧 카드와 내역 표 추가

### 3.6 생성 실패와 환원

| 상황 | 동작 |
| --- | --- |
| 카드 조립·PDF 생성이 예외 | `consume()` 전이므로 차감 없음. 500 을 돌려주고 원장은 그대로다 |
| `consume()` 의 INSERT/COMMIT 실패 | 트랜잭션 롤백. 부분 차감 없음 |
| 차감 성공 후 응답 직전 예외 | 크레딧이면 `credits.refund(result.credit_entry_id)` 로 상쇄 행을 남긴다. 이용권이면 해당 요청이 만든 `copilot_usage_ledger` 행을 삭제하지 않고, 같은 달 재시도 시 `already_charged` 로 통과시켜 사용자가 두 번 내지 않게 한다 |
| 운영자 실수로 잘못 지급 | `kind='adjust'` 음수 행으로 회수한다. 원장 행은 지우지 않는다 |
| PDF 생성 실패 후 재시도 | 차감 전 실패였으므로 첫 성공 요청에서만 1건 차감된다 |

`refund` 는 `idempotency_key='refund:{spend_id}'` 유일 제약으로 두 번 환불되지 않는다. 환불 행은 `ref_ledger_id` 로 원차감을 가리키고 `delta=+단위` 다.

### 3.7 동시 요청과 이중 차감

| 경합 | 방지 |
| --- | --- |
| 같은 사용자·같은 공고의 인쇄와 PDF 동시 요청 | `copilot_usage_ledger` 유일 제약(이용권) 또는 크레딧 활성 차감 조회(크레딧). 두 번째는 `already_charged` |
| 같은 사용자의 서로 다른 공고 동시 차감 | `SELECT id FROM accounts_customuser WHERE id=:uid FOR UPDATE` 로 사용자 단위 직렬화. 잔액 합산과 INSERT 를 같은 트랜잭션에서 수행 |
| 관리자 지급 버튼 중복 클릭 | `idempotency_key` 유일 제약. `IntegrityError` 면 기존 행을 반환 |
| 환불 중복 요청 | `refund:{spend_id}` 유일 제약 |
| 잔액 음수 | 잠금 안에서 `balance >= units` 확인. `adjust` 음수도 결과 잔액 0 이상일 때만 허용 |

사용자 행 잠금은 MySQL InnoDB 에서 동작한다. SQLite 시험은 `FOR UPDATE` 를 무시하므로 동시성 자체는 MySQL 통합 시험(`mysql_integration`)에서 확인하고, SQLite 에서는 순차 중복·멱등 시험으로 계약을 고정한다.

### 3.8 관리자 지급·조회 API

기존 staff 가드(`src/app/api/v1/accounts.py:373-375`)와 코파일럿 라우터(`src/app/api/v1/copilot.py:233-246`)를 그대로 쓴다.

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| GET | `/api/v1/copilot/admin/credits?user_id=&limit=` | `limit` 1~100, 기본 20 | `user_id`, `balance`, `entries[]` |
| POST | `/api/v1/copilot/admin/credits/grant` | `user_id`, `units`(1~1000), `memo`, `idempotency_key` | `entry`, `balance`, `duplicated` |
| POST | `/api/v1/copilot/admin/credits/adjust` | `user_id`, `delta`(0 제외, -1000~1000), `memo`(필수), `idempotency_key` | `entry`, `balance`, `duplicated` |

- staff 가 아니면 403, 없는 회원이면 404, `units`/`delta` 범위 밖이면 422 다.
- `entries[]` 는 `id`, `kind`, `delta`, `feature`, `bid_ntce_no`, `bid_ntce_ord`, `memo`, `created_at` 을 담는다.
- 1차에는 화면을 만들지 않는다. Swagger 와 CLI 로 운영한다. 관리자 화면은 별도 Task 로 미룬다.

### 3.9 설정 플래그와 롤아웃

| 단계 | 동작 |
| --- | --- |
| 1 | 마이그레이션 적용 전 `COPILOT_CREDITS_ENABLED=false` 로 배포한다. 이 상태에서는 `consume()` 이 현행과 완전히 같다 |
| 2 | 신규 테이블·서비스·API·스크립트를 배포하고, staff 가 소수 회원에게 크레딧을 지급해 원장·잔액을 확인한다 |
| 3 | 스모크 시험(지급, 인쇄, PDF, 잔액 부족, 마이페이지) 통과 후 `COPILOT_CREDITS_ENABLED=true` 로 켠다 |
| 4 | 문제가 생기면 플래그를 끈다. 테이블은 남겨 두고 차감 분기만 끈다 |

`COPILOT_CREDITS_ENABLED` 는 `.env.example` 과 `src/app/core/config.py:229` 인근에 추가한다.

---

## 4. 변경 파일 목록

| 구분 | 파일 | 작업 |
| --- | --- | --- |
| 모델 | `src/app/models/copilot.py` | `BillingCreditLedger`·상수 추가. 기존 클래스는 수정하지 않는다 |
| 모델 | `src/app/models/__init__.py` | import·`__all__` 추가 |
| 마이그레이션 | `migrations/versions/<신규>_add_billing_credit_ledger.py` | 신규 테이블 1개. `down_revision='b3c4d5e6f7a8'` |
| 서비스 | `src/app/services/copilot/credits.py` | 신규. 잔액·지급·차감·환불·조정·내역 |
| 서비스 | `src/app/services/copilot/entitlements.py` | `preview()`·크레딧 분기·`ConsumeResult` 확장 |
| 설정 | `src/app/core/config.py` | `COPILOT_CREDITS_ENABLED` 추가 |
| 설정 | `.env.example` | `COPILOT_CREDITS_ENABLED=false` 추가 |
| API | `src/app/api/v1/copilot.py` | staff 지급·조회·조정 엔드포인트 |
| 화면 | `src/app/api/ui.py` | 인쇄·PDF 차감 순서, 부족 문맥, 마이페이지 크레딧 문맥 |
| 화면 | `src/app/templates/bids/notice_report_blocked.html` | 부족 안내에 크레딧 표시 |
| 화면 | `src/app/templates/accounts/mypage.html` | 잔액·내역 카드 |
| 운영 | `scripts/copilot_grant_credits.py` | 신규. 기본 dry-run |
| 시험 | `tests/test_copilot_credits_20261203.py` | 신규. 원장·서비스 |
| 시험 | `tests/test_copilot_credit_wiring_20261203.py` | 신규. 라우트·화면·환원 |
| 시험 | `tests/test_copilot_credit_admin_20261203.py` | 신규. 관리자 API·스크립트 |
| 시험 | `tests/test_copilot_schema_20261201.py` | 신규 테이블·리비전 반영, 15개를 16개로 |
| 시험 | `tests/test_g1_schema_signature.py` | 신규 모델을 서명 대상에 추가 |
| 시험 | `tests/test_openg_results_collector.py` | `LATER_TABLES` 에 신규 테이블 추가 |
| 시험 | `tests/test_copilot_usage_wiring_20261201.py` | 부족 문구·마이페이지 크레딧 단언 보강 |
| 시험 | `tests/test_copilot_credit_wiring_20261203.py` | 403 문구에 크레딧 값 반영 |

---

## 5. 사용자 결정이 필요한 항목

| 번호 | 결정 | 권장안 | 이유 |
| --- | --- | --- | --- |
| C-1 | 가입 시 무료 크레딧 지급 여부와 수량 | 1차는 자동 지급 없음. 필요 시 관리자 수동 지급 | D4-5 무료 범위가 아직 대기다. 자동 지급은 회수·유효기간 정책을 함께 요구한다 |
| C-2 | 크레딧 유효기간 | 1차는 없음(영구) | 만료를 넣으면 만료 배치·잔액 재계산·약관이 필요하다. 파일럿 규모에서는 수동 회수로 충분하다 |
| C-3 | 기능별 차감 단가 | `deep_report=1`, 02·03 카드·요약·칩은 0 | 현행 코드에서 차감 훅이 있는 기능이 `deep_report` 하나다. 나머지는 D4-5 의 4단계 tier 전환과 함께 결정한다 |
| C-4 | 같은 공고 재열람 | 같은 KST 달 1회만 차감. 인쇄·PDF 공유 | 설계서 6.2 와 현행 유일 제약을 그대로 따른다. 영구 무료는 별도 마이그레이션이 필요하다 |
| C-5 | 이용권과 크레딧의 우선순위 | 월 이용권 한도 먼저, 소진 후 크레딧 | 월말에 사라지는 이용권을 먼저 쓰는 편이 사용자에게 유리하고 기존 무료 동작을 보존한다 |
| C-6 | 크레딧 판매·가격 표시 | 1차는 판매하지 않음. 가격은 `copilot_plan_prices` 에서만 읽고 하드코딩 금지 | D4-5·D4-3 이 확정되지 않았다. 가격 숫자를 코드·화면·문서에 확정값으로 두지 않는다 |
| C-7 | 관리자 1회 지급 상한 | 1회 1~1000개, 사유 필수 | 오입력 피해를 줄이고 감사 추적을 남긴다. 총 보유량 상한은 두지 않는다 |
| C-8 | 잘못 지급한 크레딧 회수 | `adjust` 음수 행. 원장 행 삭제 금지 | 감사 추적을 보존하고 잔액 합계를 유지한다 |

C-1·C-2·C-6 은 운영 정책이므로 구현 전에 확정하는 편이 좋다. 확정 전에도 권장안으로 구현하고, 값은 코드 상수나 설정으로 두어 나중에 바꿀 수 있게 한다.

---

## 6. PG 연동 후속 (D4-3 뒤)

이 절은 구현 계획이 아니라 경계다. 1차 코드에는 PG·웹훅·결제 테이블을 넣지 않는다.

설계서 8.4 의 흐름을 그대로 인용한다.

| 항목 | 설계서 8.4 내용 |
| --- | --- |
| PG | 국내 PG 1곳 선정(정기결제·단건결제·현금영수증·세금계산서 지원). 외부 계약 필요(D4-3) |
| 테이블 | `billing_customers`, `billing_subscriptions`, `billing_payments`, `billing_credit_ledger`, `billing_invoices` |
| 흐름 | 결제 완료 웹훅 → 서명 검증 → `account_copilot_entitlements` 부여(`granted_by=payment`) → 사용량 원장 연동 |
| 단건 구매 | 공고 1건 심층 리포트 = 크레딧 1 차감. 비구독자는 결제 후 1크레딧 부여 즉시 차감 |
| 환불 | 미사용 크레딧 비례 환불 규칙은 약관 결정 후 |
| 보안 | 카드 정보는 PG 에만, 서버는 토큰만 저장. 결제 관련 화면은 기존 CSRF·세션 정책 |

1차에서 만든 `billing_credit_ledger` 는 PG 도입 시 다음처럼 연결한다.

1. `billing_payments` 행을 만든다.
2. 웹훅 서명을 검증한다.
3. `billing_credit_ledger` 에 `kind='grant'`, `source='payment'`, `source_ref=<payment_id>`, `idempotency_key='payment:{payment_id}'` 행을 넣는다. 웹훅 재전송은 유일 제약으로 멱등이다.
4. 구독 상품이면 `account_copilot_entitlements` 에 `granted_by='payment'` 행을 함께 넣는다.
5. 단건 상품이면 지급 직후 같은 공고의 `deep_report` 를 차감한다. 차감 규칙은 3.4 와 같다.

나머지 4개 billing 테이블, 세금계산서, 현금영수증, 환불 자동화는 D4-3 계약 뒤 별도 설계로 다룬다.

---

## 7. 구현 분할

동시 쓰기 3대 상한과 파일 겹침을 고려해 3개 과업으로 나눈다. C1 완료 후 C2·C3 를 병렬로 보낼 수 있다.

```mermaid
flowchart LR
    C1[C1 원장·마이그레이션·서비스] --> C2[C2 차감 연결·화면]
    C1 --> C3[C3 관리자 API·스크립트]
    C2 --> C4[C4 통합 검증]
    C3 --> C4
```

### 7.1 C1: 크레딧 원장과 서비스

| 항목 | 내용 |
| --- | --- |
| 범위 파일 | `src/app/models/copilot.py`, `src/app/models/__init__.py`, `migrations/versions/<신규>_add_billing_credit_ledger.py`, `src/app/services/copilot/credits.py`, `src/app/core/config.py`, `.env.example` |
| 마이그레이션 | 있음. 신규 테이블 1개, `down_revision='b3c4d5e6f7a8'` |
| 시험 | `tests/test_copilot_credits_20261203.py`, `tests/test_copilot_schema_20261201.py`, `tests/test_g1_schema_signature.py`, `tests/test_openg_results_collector.py` |
| 수용 기준 | 잔액이 원장 합계와 같다. 지급·차감·환불·조정이 각각 1행씩 남는다. 같은 `idempotency_key` 는 2행이 되지 않는다. 잔액보다 큰 차감과 0 미만 조정은 거부된다. upgrade head 가 테이블을 만들고 downgrade 가 그 테이블만 지운다. 기존 테이블 정의·행 수가 바뀌지 않는다 |
| 겹치는 파일 | `models/copilot.py` 는 C2·C3 가 읽기만 한다. schema 시험 3종은 C1 만 수정한다 |

세부 순서:

1. 모델과 상수를 추가한다. `COLLATION_ARGS` 를 그대로 쓴다(`src/app/models/copilot.py:74`).
2. 마이그레이션을 추가한다. 기존 `e2f3a4b5c6d7` 의 멱등 패턴(`_existing_tables`)을 따른다.
3. `credits.py` 에 `balance`, `grant`, `spend`, `refund`, `adjust`, `history` 를 만든다.
4. 모든 잔액 변경 전에 사용자 행을 `with_for_update()` 로 잠근다.
5. `pytest tests/test_copilot_credits_20261203.py tests/test_copilot_schema_20261201.py tests/test_g1_schema_signature.py -q` 를 통과시킨다.

### 7.2 C2: 차감 연결과 화면

| 항목 | 내용 |
| --- | --- |
| 범위 파일 | `src/app/services/copilot/entitlements.py`, `src/app/api/ui.py`, `src/app/templates/bids/notice_report_blocked.html`, `src/app/templates/accounts/mypage.html`, `tests/test_copilot_credit_wiring_20261203.py`, `tests/test_copilot_usage_wiring_20261201.py`, `tests/test_copilot_credit_e2e_20261203.py` |
| 마이그레이션 | 없음 |
| 시험 | `tests/test_copilot_credit_wiring_20261203.py`, 기존 `tests/test_copilot_usage_wiring_20261201.py`, `tests/test_copilot_credit_e2e_20261203.py`, `tests/test_copilot_entitlements_20261201.py` |
| 수용 기준 | 이용권 한도가 남아 있으면 크레딧 행이 생기지 않는다. 이용권이 부족하고 잔액이 있으면 크레딧 1행만 생긴다. 둘 다 부족하면 기존 `quota_exceeded` 와 크레딧 값이 함께 돌아온다. 같은 공고 인쇄+PDF 는 1행이다. 생성 예외 시 원장 행이 0건이다. 마이페이지에 잔액과 최근 내역이 보인다 |
| 겹치는 파일 | `entitlements.py`·`ui.py`·템플릿은 C2 만 쓴다. C3 는 `api/v1/copilot.py` 만 쓴다 |

세부 순서:

1. `entitlements.py` 에 `ConsumePreview` 와 `preview()` 를 추가하고, 기존 판정 로직을 `_evaluate()` 로 뽑아 `consume()` 과 공유한다.
2. `COPILOT_CREDITS_ENABLED` 가 참일 때만 4·5·6 분기를 탄다.
3. `consume()` 에 `credits.spend()` 를 연결하고 `ConsumeResult` 필드를 확장한다.
4. 인쇄·PDF 라우트를 `preview → 생성 → consume → 응답` 순서로 바꾼다.
5. 부족 문맥과 마이페이지 크레딧 문맥을 템플릿에 연결한다.
6. 위 시험을 통과시킨다.

### 7.3 C3: 관리자 지급·조회와 스크립트

| 항목 | 내용 |
| --- | --- |
| 범위 파일 | `src/app/api/v1/copilot.py`, `scripts/copilot_grant_credits.py`, `tests/test_copilot_credit_admin_20261203.py`, `tests/test_copilot_api_20261201.py` |
| 마이그레이션 | 없음 |
| 시험 | `tests/test_copilot_credit_admin_20261203.py`, `tests/test_copilot_api_20261201.py` |
| 수용 기준 | 비staff 는 403, staff 는 지급·조회·조정이 된다. 같은 `idempotency_key` 재요청은 `duplicated=true` 이고 행이 1개다. 같은 키에 다른 `units`·`delta` 를 보내면 409 다. 잔액을 음수로 만드는 조정은 422 다. 스크립트는 기본 dry-run 이고 `--execute` 때만 1행을 쓴다 |
| 겹치는 파일 | `api/v1/copilot.py` 는 C2 와 겹치지 않는다. C1 의 `credits.py` 를 import 만 한다 |

세부 순서:

1. 요청·응답 Pydantic 모델을 추가한다.
2. `require_staff_user` 가드를 단 3개 엔드포인트를 추가한다.
3. 스크립트는 기존 `scripts/copilot_grant_entitlement.py` 의 인자·dry-run·종료 코드 패턴을 따른다.
4. 위 시험을 통과시킨다.

### 7.4 C4: 통합 검증

| 항목 | 내용 |
| --- | --- |
| 범위 | 코드 수정 없음. 마이그레이션·전량 시험·스모크 |
| 검증 | `alembic upgrade head` → 지급 1건 → 인쇄 1회 → PDF 1회 → 같은 공고 재열람 → 잔액 부족 → 마이페이지 순서 |
| 수용 기준 | 같은 공고에서 크레딧이 2번 차감되지 않는다. 잔액이 원장 합계와 일치한다. `COPILOT_CREDITS_ENABLED=false` 로 되돌리면 기존 동작과 동일하다 |
| 운영 DB | 리뷰·승인 뒤 적용한다. 적용 전 백업과 `alembic current` 확인을 한다 |

---

## 8. 시험 계획

### 8.1 원장·서비스

| 시험 | 확인 |
| --- | --- |
| `test_balance_is_sum_of_deltas` | 지급 3, 차감 1, 환불 1 이면 잔액 3 |
| `test_grant_is_idempotent` | 같은 키 2회 → 1행, `duplicated` |
| `test_spend_insufficient_leaves_no_row` | 잔액 0 에서 차감 → 거부, 행 0 |
| `test_spend_then_refund_restores_balance` | 차감 1 → 잔액 -1, 환불 → 0 |
| `test_refund_is_idempotent` | 같은 차감 2회 환불 → 1행 |
| `test_adjust_rejects_negative_balance` | 잔액 1 에서 -2 조정 → 거부 |
| `test_active_spend_blocks_second_charge` | 같은 공고 2회 → 차감 1행 |
| `test_refunded_spend_allows_recharge` | 환불 뒤 같은 공고 다시 차감 → 새 차감 1행 |

### 8.2 라우트·화면

| 시험 | 확인 |
| --- | --- |
| `test_quota_still_first` | 이용권 한도가 있으면 크레딧 행 0 |
| `test_credit_used_after_quota` | 이용권 0/1, 크레딧 2 → 성공, 크레딧 -1 |
| `test_print_blocked_shows_credit_balance` | 둘 다 부족 → 안내에 보유·필요 수량 |
| `test_pdf_blocked_returns_403_with_credit` | 403 문구에 크레딧 값 |
| `test_print_and_pdf_charge_once` | 같은 공고 2요청 → 차감 1 |
| `test_generation_failure_leaves_no_charge` | 카드 조립 예외 → 원장 0 |
| `test_mypage_shows_credit_history` | 잔액과 최근 10건 |

### 8.3 관리자

| 시험 | 확인 |
| --- | --- |
| `test_admin_requires_staff` | 일반 회원 403 |
| `test_admin_grant_and_history` | 지급 후 잔액·내역 일치 |
| `test_admin_grant_duplicate_key` | 2회 요청 → 1행 |
| `test_admin_adjust_negative_rejected` | 422 |
| `test_grant_script_dry_run` | DB 행 0 |
| `test_grant_script_execute` | DB 행 1 |

### 8.4 스키마·마이그레이션

| 시험 | 확인 |
| --- | --- |
| `test_revisions_chain_in_stage_order` | 신규 리비전이 `b3c4d5e6f7a8` 뒤, head 1개 |
| `test_upgrade_head_creates_all_new_tables` | 신규 테이블 포함 16개, 기존 테이블 불변 |
| `test_downgrade...` | 신규 테이블만 삭제 |
| `test_g1_schema_signature` | 신규 모델이 서명 대상에 포함 |
| `test_openg_results_collector` | `LATER_TABLES` 집합 일치 |

---

## 9. 운영 적용과 롤백

| 항목 | 규칙 |
| --- | --- |
| 적용 시점 | 리뷰 통과 뒤. 운영 DB 마이그레이션은 별도 승인 절차를 따른다 |
| 적용 전 | `alembic current` 가 `b3c4d5e6f7a8` 인지 확인하고 DB 백업을 남긴다 |
| 적용 | `alembic upgrade head`. 신규 테이블만 만들고 기존 테이블은 건드리지 않는다 |
| 확인 | `SHOW CREATE TABLE billing_credit_ledger`, 원장 0건, 기존 15개 테이블 행 수 불변 |
| 기능 켜기 | `COPILOT_CREDITS_ENABLED=true` 는 스모크 시험 뒤에 한다 |
| 롤백 | 먼저 플래그를 끈다. 원장 데이터를 보존해야 하면 `mysqldump` 로 `billing_credit_ledger` 를 내보낸 뒤 `alembic downgrade -1` 한다. 지급 데이터가 있으면 downgrade 는 데이터 손실이므로 승인 없이 하지 않는다 |
| 금지 | 운영 DB 에 직접 INSERT/UPDATE, 기존 `copilot_usage_ledger` backfill, `copilot_plans`·`copilot_plan_prices` 값 변경 |

---

## 10. 이 문서에서 하지 않은 것

- 코드·마이그레이션 작성과 운영 DB 변경. 이 문서는 계획만 담는다.
- PG 선정·계약·웹훅·결제 테이블 4종. D4-3 뒤로 미룬다.
- 가격 확정과 `copilot_plan_prices` 값 입력. D4-5 확정 전에는 숫자를 두지 않는다.
- 02·03 카드의 유료 전환과 4단계 tier 변경. D4-5 확정 뒤 별도 문서로 다룬다.
- 관리자 웹 화면. 1차는 staff API 와 CLI 로 운영한다.
- 가입 자동 지급, 크레딧 만료, 자동 환불. 5장 결정표의 권장안대로 1차에서 제외한다.
