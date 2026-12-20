# MySQL 8 방언 컴파일 게이트

> **작성일**: 2026-12-16
> **수정일**: 2026-12-16
> **버전**: v0.1.0
> **시험**: `tests/test_mysql_dialect_gate_20261216.py`

---

## 1. 목적

기본 시험은 SQLite in-memory 로 돌기 때문에 MySQL 8 에서만 컴파일이 깨지는 SQLAlchemy 문(예: `sqlite_insert` 의 `on_conflict_do_update`)을 잡지 못합니다. 기존 방언 컴파일 시험은 모듈 단위로만 덮었습니다.

| 기존 시험 | 범위 |
| --- | --- |
| `tests/test_stats_sql_20261122.py` | 통계 SQL 일부 |
| `tests/test_copilot_scope_union_collation_20261203.py` | 코파일럿 UNION 콜레이션 |
| `tests/test_paired_sample_filter.py` | 짝대조 표본 필터 |
| `tests/test_classify_band_regime.py` | 분류 밴드 장악 |

이 시험은 `src/` 전체에서 SQLAlchemy 문(`select`·`insert`·`update`·`delete`)을 정적으로 수집해 MySQL 8 dialect 로 컴파일만 해 보고, 컴파일이 깨지는 문이 있으면 실패합니다. 접속·DDL·DML 은 하지 않으므로 운영 DB(read-only)에 영향이 없습니다.

---

## 2. 실행

```sh
uv run pytest tests/test_mysql_dialect_gate_20261216.py -q
```

전량 시험(`uv run pytest tests/ -q -m 'not data_assets'`, `make check-tests`)에 자동 포함됩니다.

---

## 3. 수집 범위 (2026-12-16 기준)

| 구분 | 값 |
| --- | --- |
| `src/` 에서 문 생성자를 쓰는 모듈 | 58 |
| MySQL 8 컴파일까지 간 모듈 | 57 |
| 컴파일한 문 | 260 |
| 정적으로 재구성하지 못해 건너뛴 체인 | 29 |
| 수집 제외 모듈 | 1 (`src/app/services/negotiation_stats.py`) |
| MySQL 8 컴파일 실패 | 0 |

하한(`COVERAGE_FLOOR_MODULES=50`, `COVERAGE_FLOOR_STATEMENTS=220`)이 있어 수집기가 조용히 비면 시험이 먼저 실패합니다.

### 3.1 수집 방식

- 모듈이 `sqlalchemy`(또는 `sqlalchemy.dialects.mysql`/`sqlalchemy.dialects.sqlite`)에서 들여온 문 생성자 호출을 AST 로 찾고, 가장 바깥 체인(`select(...).where(...)`)을 수집 단위로 삼습니다.
- 체인 안의 지역 변수·함수 인자는 AST 변환으로 `literal_column` 자리표시자로 바꾼 뒤 모듈 전역 네임스페이스에서 평가합니다. 값은 다르지만 문 구조(테이블·조인·힌트·정렬·LIMIT·FOR UPDATE)는 보존됩니다.
- `in_`/`not_in` 인자 자리표시자는 SELECT 자리표시자로, `select_from` 인자 자리표시자는 table 자리표시자로 바꿉니다.

### 3.2 수집 제외

| 구분 | 사유 |
| --- | --- |
| 모듈 제외: `src/app/services/negotiation_stats.py` | 문 인자가 `db.get_bind().dialect.name` 분기(`_normalized_ord(db)`)와 지역 변수에 의존해 자리표시자 평가가 실패합니다. |
| 체인 제외: `AttributeError` | 지역 변수·세션 자리표시자에 실제 속성(`get_bind` 등)을 기대한 모듈 함수 호출 |
| 체인 제외: `TypeError` | 자리표시자 절의 참/거짓·길이 평가 |
| 체인 제외: `ArgumentError` | 자리표시자가 IN 목록·FROM·리터럴 값 자리를 대신할 수 없는 경우 |
| 체인 제외: `NotImplementedError` | 자리표시자 절에 지원되지 않는 연산자 적용 |

그 밖에 ① `stmt = select(...)` 뒤 `stmt = stmt.where(...)` 로 조금씩 조립하는 문의 뒤 체인, ② 업서트 행 목록(`chunk`)·조인 대상 서브쿼리(`.join(ranked, ...)`)처럼 함수 인자·메서드 호출 결과에만 있는 값은 정적으로 재구성하지 않고 건너뜁니다. 제외 사유는 `EXCLUDED_MODULES`·`SKIP_REASON_CATEGORIES` 에 상수로 남아 있고, 분류 밖의 새 사유가 생기면 `test_skipped_chains_are_explicit_dynamic_assembly_only` 가 실패합니다.

---

## 4. 결함 포착 확인

`test_gate_reports_sqlite_only_statement_as_mysql8_compile_failure` 가 같은 수집·컴파일 파이프라인에 `sqlite_insert(Model).on_conflict_do_nothing()` 을 먹여 아래를 단언합니다.

| 확인 | 결과 |
| --- | --- |
| 정상 `select(...).where(...)` 체인 컴파일 | 통과 |
| SQLite 전용 upsert 의 MySQL 8 컴파일 | `UnsupportedCompilationError` 로 실패 |

수동 변조 재현은 Capsule 허용 쓰기 범위가 `tests/`, `docs/ops/`, 보고서뿐이라 `src/` 파일을 임시로 고칠 수 없어, 같은 파이프라인에 변조 문을 주입하는 가드 시험과 하베스트 실패 경로 주입으로 대체했습니다.

---

## 5. 한계

- 이 게이트는 **컴파일 단계**만 봅니다. MySQL 8 에서 컴파일은 되지만 실행 시 의미가 깨지는 함수(`strftime`, `printf` 등)나 콜레이션 충돌(MySQL 오류 1271)은 잡지 못합니다. 그런 결함은 `tests/test_copilot_scope_union_collation_20261203.py` 와 MySQL 8 실연동 시험(`tests/test_mysql_integration_queries.py`)이 담당합니다.
- 여러 줄에 걸쳐 조금씩 조립하는 문의 뒤 체인과, 세션 상태에 의존하는 문은 수집 범위 밖입니다.
- 수집 제외 목록에 새 모듈을 등록할 때는 `EXCLUDED_MODULES` 만 수정하지 말고 그 모듈의 방언 의존 문을 직접 검사하는 모듈 단위 시험을 함께 추가합니다.
