# MySQL 실제 스키마 시험 (`mysql_real` 표지)

> **작성일**: 2026-12-19
> **대상**: `tests/mysql_real/`, `tests/conftest.py`, `pyproject.toml`
> **관련**: [`docs/ops/ci_contract.md`](ci_contract.md), [`tests/test_mysql_concurrency.py`](../../tests/test_mysql_concurrency.py)

---

## 1. 목적

SQLite 인메모리로는 재현되지 않는 MySQL 8 고유 동작을 실제 MySQL 전용 스키마에서
검증합니다. 대표적으로 다음 두 가지입니다.

- `CAST(JSON AS CHAR)` 이 연결 기본 콜레이션을 받아 테이블의 `utf8mb4_unicode_ci`
  열과 `UNION ALL` 될 때 발생하는 `1271 Illegal mix of collations`
- `ON DUPLICATE KEY UPDATE` 의 `rowcount` 와 `ROW_NUMBER()` 창 함수, `tuple(...) IN`
  비교처럼 MySQL 방언에만 존재하는 질의 경로

기존 `mysql_integration` 표지 시험은 고정 SQL 픽스처(`tests/fixtures/ngram_mysql_init.sql`)
에서 읽기 전용 질의만 다룹니다. `mysql_real` 표지는 서비스 ORM 모델의 테이블 정의를
복제한 전용 스키마에 시험 행을 넣고 서비스 질의 함수를 직접 실행합니다.

---

## 2. 표지와 공용 픽스처

| 항목 | 내용 |
| --- | --- |
| 표지 | `mysql_real` (`pyproject.toml` `[tool.pytest.ini_options] markers`) |
| 전용 스키마 이름 | `test_mysql_real_<hex 12자리>` (매 시험마다 새로 생성) |
| 스키마 생성 | `CREATE DATABASE ... CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci` |
| 테이블 정의 | `Base.metadata.tables` 의 ORM 모델 DDL 을 그대로 실행 (`tests/conftest.py` `MYSQL_REAL_TABLES`) |
| 정리 | 테스트 종료 시 `DROP DATABASE` (접두·정규식 가드로 전용 스키마만 삭제) |
| 접속 환경 변수 | `MYSQL_TEST_URL` (예: `mysql+pymysql://root:password@127.0.0.1:3306/mysql`). 없으면 앱 설정 `DATABASE_URL` 이 로컬(`127.0.0.1`·`localhost`·`::1`) MySQL 일 때만 그 서버의 `mysql` 스키마로 접속합니다. |

공용 픽스처는 `tests/conftest.py` 에 있습니다.

- `mysql_real_server_engine`: `MYSQL_TEST_URL` 확인 후 MySQL 접속을 검사합니다.
  `MYSQL_TEST_URL` 이 없으면 로컬 MySQL `DATABASE_URL` 을 사용하고, 둘 다 없거나
  MySQL 방언이 아니거나 접속할 수 없으면 명시적 사유로 skip 합니다. SQLite URL 은
  대체 경로로 쓰지 않습니다.
- `mysql_real_schema_engine`: 전용 스키마를 만들고 테이블을 생성해 엔진을 돌려줍니다.
  종료 시 스키마를 DROP 합니다. 운영 스키마(`procurement`)는 조회·쓰기 모두 하지
  않습니다.
- `mysql_real_session` (`tests/mysql_real/conftest.py`): 전용 스키마 엔진에 묶인 세션.

---

## 3. 시험 파일

| 파일 | 검증 대상 |
| --- | --- |
| `tests/mysql_real/test_scope_union_mysql.py` | `load_notice_scope_bulk` 의 `UNION ALL` (면허제한·참여지역·관심조건 JSON 캐스트·보유면허·위험발견)이 실제 MySQL 에서 콜레이션 1271 없이 동작하고 값을 보존하는지 |
| `tests/mysql_real/test_method_reclass_mysql.py` | 적격심사 판정 저장·조회 질의: MySQL `ON DUPLICATE KEY UPDATE` 업서트, insert-only 의 기존 행 보존·삽입 건수(콜레이션상 동등한 키 포함), `row_number()` 최신 판정/적격 공고 키 조회, `lookup_method_reclassifications` 의 `DECIMAL`·한글 인용문 |

### 3.1 적격심사 판정 insert-only 의 MySQL 고유 결함과 수정

SQLite 시험은 `on_conflict_do_nothing` 의 `rowcount` 로 삽입 건수를 셉니다. MySQL
경로는 SQLAlchemy 가 `CLIENT_FOUND_ROWS` 를 항상 켜므로 `ON DUPLICATE KEY UPDATE`
의 `rowcount` 가 기존 중복 행도 1 로 셉니다. 그 결과
`insert_reclassifications_if_absent` 가 중복 배치에서도 입력 행 수를 반환해
"실제로 삽입된 행 수" 계약을 어겼습니다.

수정 방식은 다음과 같습니다.

1. 배치마다 `ON DUPLICATE KEY UPDATE` 로 키 열만 자기 대입하는 원자적 insert-only
   SQL 은 그대로 유지합니다. 동시 적재가 같은 키를 먼저 넣어도 기존 행은 바뀌지
   않습니다.
2. 적재 전과 적재 후에 그 배치의 키에 매칭되는 행 수를 DB 에서 각각 `SELECT
   COUNT(*)` 로 셉니다. 두 조회 모두 MySQL `utf8mb4_unicode_ci` 콜레이션 비교를
   쓰므로 대소문자·후행 공백처럼 콜레이션상 동등한 키도 같은 키로 셉니다.
3. 반환 건수는 `적재 후 매칭 행 수 - 적재 전 매칭 행 수` 입니다. 이전처럼
   Python 문자열 튜플로 고유 키를 센 뒤 `고유 키 수 - 기존 키 수` 를 계산하면
   콜레이션상 동등한 서로 다른 문자열 키를 다른 키로 세어 실제 삽입 건수보다 크게
   반환하는 결함이 있었습니다. `tests/mysql_real/test_method_reclass_mysql.py` 의
   `test_insert_if_absent_counts_collation_equivalent_keys_on_mysql` 이 대소문자와
   후행 공백 사례를 실제 MySQL 에서 고정합니다.
4. SQLite 경로는 기존 `on_conflict_do_nothing` `rowcount` 계산을 그대로 둡니다.

**동시 실행 시 한계**: 적재 전 조회와 1번 적재 사이에 다른 세션이 같은 키를 먼저
넣으면 그 키는 실제로 이번 적재가 삽입하지 않았지만 반환 건수에 포함될 수 있습니다
(과대 계산). 기존 행 보존은 `ON DUPLICATE KEY UPDATE` 트랜잭션으로 보장됩니다.
`INSERT IGNORE` 는 중복 외 오류까지 삼키므로 사용하지 않습니다.

**호출부 영향**: 저장소 함수를 호출하는 곳은 `scripts/load_method_reclass.py` 의
`apply_payloads`, `apply_judge_results` 두 곳과 시험들뿐입니다. 두 곳 모두 반환값을
"새로 적재한 행 수" 요약(`written`)으로 쓰므로 MySQL 에서 중복 행을 과대 계산하던
기존 동작이 계약대로 줄어드는 방향이며 호출 의미가 바뀌지 않습니다.

---

## 4. 실행 방법

로컬 MySQL 8 이 준비된 경우:

```sh
MYSQL_TEST_URL='mysql+pymysql://root:password@127.0.0.1:3306/mysql' \
  uv run pytest tests/mysql_real -m mysql_real -q
```

skip 조건은 다음과 같습니다. 리뷰 환경에서 5건이 skip 된 것은 `MYSQL_TEST_URL`
환경 변수와 로컬 MySQL `DATABASE_URL` 설정이 모두 없어 접속 정보를 찾지 못한
경우입니다.

- `MYSQL_TEST_URL` 이 없고 앱 설정 `DATABASE_URL` 도 없거나 SQLite 이거나 원격
  호스트를 가리킬 때
- 접속 URL 방언이 MySQL 이 아닐 때
- MySQL 인스턴스에 접속할 수 없을 때(connect_timeout 3초)

skip 은 통과가 아니므로 MySQL 검증을 주장할 때는 `MYSQL_TEST_URL` 을 주고
`skipped` 0건으로 통과한 출력을 남깁니다.

CI `mysql-ngram-integration` Job 은 현재 고정 파일 3개만 실행합니다. 새 표지를 CI
게이트에 넣으려면 같은 MySQL 8 컨테이너에서 다음 명령을 추가합니다.

```sh
uv run pytest tests/mysql_real -m mysql_real -q
```

---

## 5. 운영 스키마 보호

- 테스트는 `CREATE DATABASE test_mysql_real_*` 와 그 스키마의 테이블만 다룹니다.
- 스키마 DROP 은 이름 정규식 `^test_mysql_real_[0-9a-f]{12}$` 가 일치할 때만 실행합니다.
- `MYSQL_TEST_URL` 은 운영 스키마 대신 `mysql` 같은 무관 스키마를 가리켜도 됩니다.
  전용 스키마 이름은 URL 의 데이터베이스와 무관하게 새로 만들어집니다.
- 다른 세션의 연결을 끊거나 `KILL` 하지 않습니다.
