"""저장소 수준 MySQL 8 방언 컴파일 게이트.

SQLite in-memory 로 도는 기본 시험은 MySQL 8 에서만 깨지는 SQLAlchemy 문을 잡지 못합니다.
이 시험은 ``src/`` 아래 SQLAlchemy 문(select·insert·update·delete)을 정적으로 수집해
MySQL 8 dialect 로 컴파일만 해 보고, 컴파일이 깨지는 문이 하나라도 있으면 실패합니다.
접속·DDL·DML 은 하지 않으므로 운영 DB(read-only)에 아무 영향이 없습니다.

수집 방식
- 모듈이 ``sqlalchemy``(또는 ``sqlalchemy.dialects.mysql``/``sqlalchemy.dialects.sqlite``)에서
  들여온 select·insert·update·delete 호출을 AST 로 찾고, 가장 바깥 체인
  (``select(...).where(...).order_by(...)``)을 수집 단위로 삼습니다.
- 체인 안의 지역 변수·함수 인자는 AST 변환으로 ``literal_column`` 자리표시자로 바꾼 뒤
  모듈 전역 네임스페이스에서 평가합니다. 값은 실제와 다르지만 문 구조(테이블·조인·힌트·
  정렬·LIMIT·FOR UPDATE·콜레이션 지정)는 보존되므로 MySQL 8 컴파일 가능성 판정에 충분합니다.

알려진 수집 한계(동적 조립 문은 수집하지 않음)
- ``stmt = select(...)`` 뒤 ``stmt = stmt.where(...)`` 처럼 여러 줄에 걸쳐 조금씩 조립하는
  문은 첫 체인만 수집되고 뒤 체인은 수집되지 않습니다.
- ``db.get_bind().dialect.name`` 분기처럼 세션 객체에 의존하는 식은 자리표시자로 평가할 수 없어
  그 체인을 건너뜁니다(``SkippedStatement``).
- 업서트 대상 행 목록(chunk), 조인 대상 서브쿼리(``.join(ranked, ...)``), ``tuple_.in_(pairs)``
  의 pairs 처럼 함수 인자·메서드 호출 결과에만 있는 값은 아래 자리표시자 규칙
  (``in_``/``not_in`` -> SELECT, ``select_from`` -> table) 밖이면 평가에 실패해 건너뜁니다.
- 수집 제외 모듈은 :data:`EXCLUDED_MODULES` 에 모듈 경로와 사유를 명시합니다. 수집 대상
  모듈 집합과 제외 목록의 합이 ``src/`` 에서 실제로 문 생성자를 쓰는 모듈 전부와 같아야
  하며, 이 대조는 :func:`test_statement_modules_are_collected_or_explicitly_excluded` 가 합니다.
- 게이트가 실제로 결함을 잡는지는 :func:`test_gate_reports_sqlite_only_statement_as_mysql8_compile_failure`
  가 같은 수집·컴파일 파이프라인에 SQLite 전용 upsert 문을 먹여 컴파일 실패로 잡히는지로 확인합니다.
"""

from __future__ import annotations

import ast
import builtins
import importlib
import re
import sys
import warnings
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

STATEMENT_CTORS = frozenset({"select", "insert", "update", "delete"})
SUBQUERY_METHODS = frozenset({"in_", "not_in"})
TABLE_METHODS = frozenset({"select_from"})

_VALUE_HELPER = "_placeholder_value"
_SUBQUERY_HELPER = "_placeholder_subquery"
_TABLE_HELPER = "_placeholder_table"
_HELPER_NAMES = frozenset({_VALUE_HELPER, _SUBQUERY_HELPER, _TABLE_HELPER})

# 수집 제외 모듈. 키는 저장소 루트 기준 경로, 값은 제외 사유입니다.
# 제외는 "문이 없다" 가 아니라 "정적 수집으로 문을 재구성할 수 없다" 는 뜻이며, 새 모듈이
# 생겨 수집도 제외도 되지 않으면 수집 범위 대조 시험이 실패합니다.
EXCLUDED_MODULES: dict[str, str] = {
    "src/app/services/negotiation_stats.py": (
        "문 인자가 db.get_bind().dialect.name 분기 결과(_normalized_ord(db) 함수 호출)와 "
        "지역 변수 method 에 의존해 자리표시자 평가가 모듈 함수 내부에서 실패합니다. "
        "이 모듈의 문은 tests/test_stats_sql_20261122.py 계열이 아니라 방언 분기를 "
        "런타임에 타므로 운영 MySQL 경로 실검증이 필요한 별도 범위입니다."
    ),
}

# 수집기가 조용히 비어 통과하지 않도록 두는 하한입니다. 실제 수집량(57모듈/260문)보다
# 여유를 둔 값이며, 수집 범위가 크게 줄면 이 하한이 먼저 실패합니다.
COVERAGE_FLOOR_MODULES = 50
COVERAGE_FLOOR_STATEMENTS = 220

# 자리표시자 평가로 수집하지 못한 체인(동적 조립 문)의 사유 분류입니다.
# 수집 루프는 reason 앞에 예외 타입을 붙이고, 아래 시험이 이 분류 밖의 새 사유를 막습니다.
SKIP_REASON_CATEGORIES: dict[str, str] = {
    "AttributeError": "지역 변수·세션 자리표시자에 실제 속성(get_bind 등)을 기대한 모듈 함수 호출",
    "TypeError": "자리표시자 절의 참/거짓·길이 평가",
    "ArgumentError": "자리표시자가 IN 목록·FROM·리터럴 값 자리를 대신할 수 없는 경우",
    "NotImplementedError": "자리표시자 절에 지원되지 않는 연산자 적용",
    "SQLAlchemy 문 객체가 아님": "동명이지만 select·insert·update·delete 문 생성자가 아닌 호출",
}

# MySQL 8 에서만 의미가 있고 기본 SQLite 시험이 보지 못하는 절입니다.
# 수집 결과가 이 절들을 실제로 담고 있어야 방언 민감 문이 검사 대상에 남아 있음을 보장합니다.
REQUIRED_MYSQL_CLAUSES = ("FORCE INDEX", "LIMIT", "FOR UPDATE")


def _safe_placeholder_name(text: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_]+", "_", text).strip("_")
    return cleaned[:40] or "value"


def _placeholder_value(text: str) -> Any:
    return sa.literal_column(_safe_placeholder_name(text))


def _placeholder_subquery(text: str) -> Any:
    return sa.select(sa.literal_column(_safe_placeholder_name(text)))


def _placeholder_table(text: str) -> Any:
    return sa.table(_safe_placeholder_name(text))


_HELPERS: dict[str, Any] = {
    _VALUE_HELPER: _placeholder_value,
    _SUBQUERY_HELPER: _placeholder_subquery,
    _TABLE_HELPER: _placeholder_table,
}


@dataclass(frozen=True)
class CompiledStatement:
    module: str
    lineno: int
    sql: str


@dataclass(frozen=True)
class SkippedStatement:
    module: str
    lineno: int
    reason: str


@dataclass(frozen=True)
class CompileFailure:
    module: str
    lineno: int
    error: str


CompileOutcome = CompiledStatement | SkippedStatement | CompileFailure


@dataclass(frozen=True)
class Harvest:
    statements: tuple[CompiledStatement, ...]
    skipped: tuple[SkippedStatement, ...]
    failures: tuple[CompileFailure, ...]
    modules: tuple[str, ...]

    def compiled_modules(self) -> frozenset[str]:
        return frozenset(item.module for item in self.statements)


def _module_imports(tree: ast.AST) -> tuple[set[str], set[str]]:
    """모듈이 sqlalchemy 에서 들여온 문 생성자 로컬 이름과 sqlalchemy 모듈 별칭을 돌려줍니다."""
    ctor_names: set[str] = set()
    sa_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if not node.module or node.module.split(".")[0] != "sqlalchemy":
                continue
            for alias in node.names:
                if alias.name in STATEMENT_CTORS:
                    ctor_names.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sqlalchemy":
                    sa_modules.add(alias.asname or alias.name)
    return ctor_names, sa_modules


def _is_statement_ctor_call(node: ast.AST, ctor_names: set[str], sa_modules: set[str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in ctor_names
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id in sa_modules and func.attr in STATEMENT_CTORS
    return False


def _statement_chain_root(
    node: ast.AST, ctor_names: set[str], sa_modules: set[str]
) -> ast.AST | None:
    """노드가 문 생성자 체인이면 그 시작 생성자 노드를, 아니면 None 을 돌려줍니다."""
    current: ast.AST = node
    while True:
        if _is_statement_ctor_call(current, ctor_names, sa_modules):
            return current
        if isinstance(current, ast.Call) and isinstance(current.func, ast.Attribute):
            current = current.func.value
            continue
        if isinstance(current, ast.Attribute):
            current = current.value
            continue
        return None


def _collect_statement_chains(
    tree: ast.AST, ctor_names: set[str], sa_modules: set[str]
) -> list[ast.AST]:
    """가장 바깥 문 체인만 모읍니다. 체인 안쪽 호출은 따로 모으지 않습니다."""
    chains: list[ast.AST] = []

    def visit(node: ast.AST) -> None:
        if _statement_chain_root(node, ctor_names, sa_modules) is not None:
            chains.append(node)
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    chains.sort(key=lambda item: getattr(item, "lineno", 0))
    return chains


def _root_name(node: ast.AST) -> str | None:
    current = node
    while True:
        if isinstance(current, ast.Name):
            return current.id
        if isinstance(current, ast.Attribute):
            current = current.value
            continue
        if isinstance(current, ast.Call):
            current = current.func
            continue
        if isinstance(current, ast.Subscript):
            current = current.value
            continue
        return None


def _helper_call(helper_id: str, text: str, template: ast.AST) -> ast.AST:
    return ast.copy_location(
        ast.Call(
            func=ast.Name(id=helper_id, ctx=ast.Load()),
            args=[ast.Constant(text)],
            keywords=[],
        ),
        template,
    )


def _swap_helper(arg: ast.AST, helper_id: str) -> ast.AST:
    if (
        isinstance(arg, ast.Call)
        and isinstance(arg.func, ast.Name)
        and arg.func.id == _VALUE_HELPER
    ):
        return ast.copy_location(
            ast.Call(func=ast.Name(id=helper_id, ctx=ast.Load()), args=arg.args, keywords=[]),
            arg,
        )
    return arg


class _PlaceholderTransformer(ast.NodeTransformer):
    """모듈 전역에서 해석되지 않는 이름을 자리표시자 호출로 바꿉니다."""

    def __init__(self, resolved: set[str]) -> None:
        self._resolved = resolved

    def visit_Name(self, node: ast.Name) -> ast.AST:
        if not isinstance(node.ctx, ast.Load) or node.id in self._resolved:
            return node
        return _helper_call(_VALUE_HELPER, node.id, node)

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        if not isinstance(node.ctx, ast.Load):
            return node
        root = _root_name(node)
        if root is not None and root not in self._resolved:
            return _helper_call(_VALUE_HELPER, ast.unparse(node), node)
        return self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
        if not isinstance(node.ctx, ast.Load):
            return node
        root = _root_name(node)
        if root is not None and root not in self._resolved:
            return _helper_call(_VALUE_HELPER, ast.unparse(node), node)
        return self.generic_visit(node)

    def visit_Starred(self, node: ast.Starred) -> ast.AST:
        root = _root_name(node.value)
        if root is not None and root not in self._resolved:
            return _helper_call(_VALUE_HELPER, ast.unparse(node.value), node)
        return self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> ast.AST:
        root = _root_name(node.func)
        if root is not None and root not in self._resolved:
            return _helper_call(_VALUE_HELPER, ast.unparse(node), node)
        visited = self.generic_visit(node)
        if not isinstance(visited, ast.Call) or not isinstance(visited.func, ast.Attribute):
            return visited
        method = visited.func.attr
        if method in SUBQUERY_METHODS:
            helper_id = _SUBQUERY_HELPER
        elif method in TABLE_METHODS:
            helper_id = _TABLE_HELPER
        else:
            return visited
        visited.args = [_swap_helper(arg, helper_id) for arg in visited.args]
        return visited


def _module_paths() -> dict[str, list[ast.AST]]:
    """src/ 에서 문 생성자를 쓰는 모듈 경로와 수집 체인 목록을 돌려줍니다."""
    found: dict[str, list[ast.AST]] = {}
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        ctor_names, sa_modules = _module_imports(tree)
        if not ctor_names and not sa_modules:
            continue
        chains = _collect_statement_chains(tree, ctor_names, sa_modules)
        if chains:
            found[path.relative_to(ROOT).as_posix()] = chains
    return found


def _import_statement_module(rel_path: str) -> Any:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    module_name = rel_path[: -len(".py")].replace("/", ".")
    return importlib.import_module(module_name)


def _evaluate_chain(rel_path: str, module: Any, node: ast.AST) -> Any:
    expression = ast.parse(ast.unparse(node), mode="eval")
    namespace = {**vars(module), **_HELPERS}
    resolved = set(namespace) | set(dir(builtins)) | set(_HELPER_NAMES)
    transformed = _PlaceholderTransformer(resolved).visit(expression)
    ast.fix_missing_locations(transformed)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return eval(compile(transformed, rel_path, "eval"), namespace)  # noqa: S307 - src 문 체인만 평가


def _compile_mysql(statement: Any) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return str(statement.compile(dialect=mysql.dialect()))


def _compile_chain(rel_path: str, module: Any, node: ast.AST) -> CompileOutcome:
    """체인 하나를 평가해 MySQL 8 로 컴파일한 결과를 돌려줍니다."""
    lineno = getattr(node, "lineno", 0)
    try:
        value = _evaluate_chain(rel_path, module, node)
    except Exception as exc:  # 자리표시자 평가 실패는 동적 조립 문으로 분류합니다
        return SkippedStatement(rel_path, lineno, f"{type(exc).__name__}: {exc}"[:160])
    if not isinstance(value, sa.sql.ClauseElement):
        return SkippedStatement(
            rel_path, lineno, f"SQLAlchemy 문 객체가 아님: {type(value).__name__}"
        )
    try:
        sql = _compile_mysql(value)
    except Exception as exc:  # MySQL 8 컴파일 실패는 시험 실패로 모읍니다
        return CompileFailure(rel_path, lineno, f"{type(exc).__name__}: {exc}"[:400])
    return CompiledStatement(rel_path, lineno, sql)


@lru_cache(maxsize=1)
def _harvest() -> Harvest:
    statements: list[CompiledStatement] = []
    skipped: list[SkippedStatement] = []
    failures: list[CompileFailure] = []
    modules: list[str] = []

    for rel_path, chains in sorted(_module_paths().items()):
        modules.append(rel_path)
        try:
            module = _import_statement_module(rel_path)
        except Exception as exc:  # 모듈 import 실패는 분류 시험이 걸러 냅니다
            for node in chains:
                skipped.append(
                    SkippedStatement(
                        rel_path,
                        getattr(node, "lineno", 0),
                        f"모듈 import 실패: {type(exc).__name__}",
                    )
                )
            continue
        for node in chains:
            outcome = _compile_chain(rel_path, module, node)
            if isinstance(outcome, CompiledStatement):
                statements.append(outcome)
            elif isinstance(outcome, SkippedStatement):
                skipped.append(outcome)
            else:
                failures.append(outcome)

    return Harvest(
        statements=tuple(statements),
        skipped=tuple(skipped),
        failures=tuple(failures),
        modules=tuple(modules),
    )


def test_all_collected_statements_compile_on_mysql8() -> None:
    harvest = _harvest()
    assert harvest.statements, "MySQL 방언 컴파일 대상 문을 하나도 수집하지 못했습니다"
    assert not harvest.failures, "\n".join(
        f"{item.module}:{item.lineno} MySQL 8 컴파일 실패 - {item.error}"
        for item in harvest.failures
    )


def test_gate_reports_sqlite_only_statement_as_mysql8_compile_failure() -> None:
    """방언 의존 문을 SQLite 전용 upsert 로 바꾸면 게이트가 컴파일 실패로 잡아야 합니다."""
    rel_path = "src/app/services/method_reclass_store.py"
    module = _import_statement_module(rel_path)
    tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"), filename=rel_path)
    ctor_names, sa_modules = _module_imports(tree)
    chains = _collect_statement_chains(tree, ctor_names, sa_modules)
    original = next(
        node
        for node in chains
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "where"
    )
    assert isinstance(_compile_chain(rel_path, module, original), CompiledStatement)

    mutated = ast.parse(
        "sqlite_insert(NoticeMethodReclassification).on_conflict_do_nothing()", mode="eval"
    ).body
    assert _statement_chain_root(mutated, ctor_names, sa_modules) is not None, (
        "변이 문이 수집 대상으로 잡히지 않으면 컴파일 게이트가 방언 의존 문을 놓칩니다"
    )
    broken = _compile_chain(rel_path, module, mutated)
    assert isinstance(broken, CompileFailure), (
        f"SQLite 전용 upsert 가 MySQL 8 컴파일 실패로 잡히지 않았습니다: {broken}"
    )
    assert "UnsupportedCompilationError" in broken.error


def test_statement_modules_are_collected_or_explicitly_excluded() -> None:
    harvest = _harvest()
    all_modules = set(harvest.modules)
    collected = set(harvest.compiled_modules())
    excluded = set(EXCLUDED_MODULES)

    assert all_modules, "src/ 에서 SQLAlchemy 문 생성자를 쓰는 모듈을 찾지 못했습니다"
    assert not (collected & excluded), (
        f"수집도 되고 제외 목록에도 있는 모듈: {sorted(collected & excluded)}"
    )
    assert all_modules - collected == excluded, (
        "수집되지 않은 모듈과 제외 목록이 어긋납니다. "
        f"목록 누락: {sorted(all_modules - collected - excluded)}, "
        f"쓸모없는 제외: {sorted(excluded - (all_modules - collected))}"
    )
    assert all(EXCLUDED_MODULES.values()), "제외 모듈마다 사유가 있어야 합니다"


def test_skipped_chains_are_explicit_dynamic_assembly_only() -> None:
    unknown = sorted(
        {
            item.reason.split(":", 1)[0]
            for item in _harvest().skipped
            if item.reason.split(":", 1)[0] not in SKIP_REASON_CATEGORIES
        }
    )
    assert not unknown, (
        f"분류되지 않은 수집 제외 사유: {unknown}. "
        "동적 조립 문이면 SKIP_REASON_CATEGORIES 에 사유를, 모듈 전체면 EXCLUDED_MODULES 에 등록하세요"
    )


def test_collection_keeps_repository_level_coverage() -> None:
    harvest = _harvest()
    compiled_modules = harvest.compiled_modules()
    assert len(compiled_modules) >= COVERAGE_FLOOR_MODULES, (
        f"컴파일된 모듈 {len(compiled_modules)}개가 하한 {COVERAGE_FLOOR_MODULES}개 미만입니다"
    )
    assert len(harvest.statements) >= COVERAGE_FLOOR_STATEMENTS, (
        f"컴파일된 문 {len(harvest.statements)}개가 하한 {COVERAGE_FLOOR_STATEMENTS}개 미만입니다"
    )


def test_collected_sql_keeps_mysql_specific_clauses() -> None:
    corpus = "\n".join(item.sql for item in _harvest().statements)
    for clause in REQUIRED_MYSQL_CLAUSES:
        assert clause in corpus, (
            f"수집된 MySQL 8 컴파일 결과에 {clause!r} 절이 없습니다. "
            "방언 민감 문이 수집 범위에서 빠졌는지 확인하세요"
        )
