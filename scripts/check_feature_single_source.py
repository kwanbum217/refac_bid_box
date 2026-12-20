"""
scripts/check_feature_single_source.py

src/ 와 scripts/ 의 모든 Python 파일에서 특징 생성 로직이
src/ml/features.py 밖에 새로 정의되지 않았는지 검사합니다.
의도적으로 특징을 덧붙이는 경로는 파일과 사유를 명시해 허용 목록에 둡니다.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FEATURES_REL_PATH = "src/ml/features.py"
TRAINING_CONFIG_PATH = Path("src/ml/training_config.py")

FEATURE_KEY_CONSTANTS = (
    "NUMERIC_FEATURES",
    "REPEAT_FEATURES",
    "CATEGORICAL_FEATURES",
    "SERVC_EXTRA_FEATURES",
)
SCAN_ROOTS = ("src", "scripts")

# src/ml 안에서 특징 파생을 하지 않고 원천 이력 값만 공급하는 모듈입니다.
RAW_INPUT_PROVIDERS: dict[str, str] = {
    "src/ml/institution_history.py": (
        "기관별 낙찰 이력 원천 값(inst_hist_rate, inst_sample_cnt, inst_ewm_rate)을 "
        "학습 프레임에 붙이는 입력 공급 모듈이며 파생 특징 계산은 features.py가 합니다."
    ),
    "src/ml/repeat_history.py": (
        "반복 발주 이력 원천 값을 학습 프레임에 붙이는 입력 공급 모듈이며 "
        "특징 조합과 범주 인코딩은 features.py가 합니다."
    ),
}

# 오프라인 실험·진단 스크립트처럼 의도적으로 특징을 덧붙이는 경로입니다.
FEATURE_ALLOWLIST: dict[str, str] = {
    "scripts/build_servc_flag_dataset.py": (
        "기관 유형 플래그 특징 3종을 실험용 파생 parquet 에 덧붙이는 오프라인 "
        "데이터셋 빌더이며 운영 특징 계약에는 넣지 않습니다."
    ),
    "scripts/eval_servc_flag_features.py": (
        "기관 유형 플래그 특징 3종의 효과를 비교하는 오프라인 실험 스크립트라서 "
        "플래그 컬럼을 직접 붙입니다."
    ),
    "scripts/compare_servc_inst_fallback_paired.py": (
        "기관 이력 대체 정의를 쌍대 비교하는 오프라인 실험으로 "
        "특징 dict의 기관 이력 세 값을 의도적으로 덮어씁니다."
    ),
    "scripts/diagnose_serving_vs_holdout_model.py": (
        "서빙 모델과 홀드아웃 모델을 진단하려고 요일 주기 특징을 직접 재구성합니다."
    ),
    "scripts/ablation_servc_features.py": (
        "용역 특징 묶음의 제거 효과를 측정하는 오프라인 ablation 스크립트로 "
        "로그 가격·월·요일 특징을 직접 만듭니다."
    ),
    "scripts/eval_servc_year_holdout.py": (
        "연도 홀드아웃을 재현하는 오프라인 평가 스크립트로 필요한 특징을 직접 만듭니다."
    ),
    "scripts/segment_servc_models.py": (
        "용역 세그먼트별 모델을 비교하는 오프라인 실험 스크립트로 "
        "세그먼트별 특징을 직접 계산합니다."
    ),
    "scripts/eval_cnstwk_year_holdout.py": (
        "연도 홀드아웃을 재현하는 오프라인 평가 스크립트로, 공급원이 만든 "
        "특징 프레임에 정렬 기준 컬럼 openg_dt 만 되돌려 붙입니다."
    ),
}

DELEGATE_CALLS = {
    "build_feature_frame",
    "build_feature_dict",
    "build_default_feature_map",
    "prepare_features",
    "prepare_input_frame",
    "_build_feature_frame_chunked",
}
FEATURE_CONTAINER_PATTERN = re.compile(
    r"(^|_)(features|features_dict|feature_map|feature_dict|feature_row|feature_values)$"
)
FEATURE_BUILDER_PATTERN = re.compile(
    r"^(build|make|derive|compute|engineer|assemble|augment|attach|add)_?.*feature",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    reason: str

    def format(self) -> str:
        return f"{self.path}:{self.line}: {self.reason}"


def _literal_strings(node: ast.AST, known: dict[str, list[str]]) -> list[str]:
    if isinstance(node, (ast.List, ast.Tuple)):
        values: list[str] = []
        for element in node.elts:
            if isinstance(element, ast.Constant) and isinstance(element.value, str):
                values.append(element.value)
            elif isinstance(element, ast.Starred) and isinstance(element.value, ast.Name):
                values.extend(known.get(element.value.id, []))
        return values
    return []


def load_feature_keys(root: Path = PROJECT_ROOT) -> set[str]:
    """학습 특징 계약에서 모델 특징 키 집합을 읽어옵니다."""
    known: dict[str, list[str]] = {}
    for relative in (TRAINING_CONFIG_PATH, Path(FEATURES_REL_PATH)):
        path = root / relative
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in FEATURE_KEY_CONSTANTS:
                    known[target.id] = _literal_strings(node.value, known)
    keys: set[str] = set()
    for name in FEATURE_KEY_CONSTANTS:
        keys.update(known.get(name, []))
    return keys


def _string_constant(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _subscript_keys(target: ast.AST) -> list[str]:
    if not isinstance(target, ast.Subscript):
        return []
    simple = _string_constant(target.slice)
    if simple is not None:
        return [simple]
    if isinstance(target.slice, ast.Tuple) and target.slice.elts:
        last = _string_constant(target.slice.elts[-1])
        if last is not None:
            return [last]
    return []


def _subscript_key(target: ast.AST) -> tuple[str, str] | None:
    keys = _subscript_keys(target)
    if not keys or not isinstance(target, ast.Subscript):
        return None
    if _string_constant(target.slice) is None:
        return None
    return ast.unparse(target.value), keys[0]


def _assignment_targets(node: ast.AST) -> list[ast.AST]:
    if isinstance(node, ast.Assign):
        return list(node.targets)
    if isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        return [node.target]
    return []


def _dict_keys(node: ast.AST) -> list[str]:
    if not isinstance(node, ast.Dict):
        return []
    return [
        key.value
        for key in node.keys
        if isinstance(key, ast.Constant) and isinstance(key.value, str)
    ]


def _is_dataframe_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    return name == "DataFrame"


def _contains_delegate_call(node: ast.AST) -> bool:
    for inner in ast.walk(node):
        if not isinstance(inner, ast.Call):
            continue
        func = inner.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name in DELEGATE_CALLS:
            return True
    return False


def _added_keys(node: ast.AST) -> list[tuple[str, int]]:
    """대입·update·assign·insert 로 컨테이너에 넣는 문자열 키를 모읍니다."""
    found: list[tuple[str, int]] = []
    lineno = getattr(node, "lineno", 0)
    for target in _assignment_targets(node):
        for key in _subscript_keys(target):
            found.append((key, lineno))
    if not isinstance(node, ast.Call):
        return found
    func = node.func
    method = func.attr if isinstance(func, ast.Attribute) else None
    if method in {"update", "assign"}:
        for keyword in node.keywords:
            if keyword.arg:
                found.append((keyword.arg, lineno))
        if method == "update":
            for argument in node.args:
                for key in _dict_keys(argument):
                    found.append((key, lineno))
    elif method == "insert":
        column: str | None = None
        for keyword in node.keywords:
            if keyword.arg == "column":
                column = _string_constant(keyword.value)
        if column is None and len(node.args) >= 2:
            column = _string_constant(node.args[1])
        if column:
            found.append((column, lineno))
    return found


def _calls_delegate(function: ast.AST) -> bool:
    for node in ast.walk(function):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name in DELEGATE_CALLS:
            return True
    return False


def find_violations(
    root: Path,
    feature_keys: set[str],
    allowlist: dict[str, str] | None = None,
    raw_providers: dict[str, str] | None = None,
    paths: list[Path] | None = None,
) -> list[Violation]:
    allowlist = FEATURE_ALLOWLIST if allowlist is None else allowlist
    raw_providers = RAW_INPUT_PROVIDERS if raw_providers is None else raw_providers
    exempt = {*allowlist.keys(), *raw_providers.keys(), FEATURES_REL_PATH}
    files = _candidate_files(root, paths)
    violations: list[Violation] = []
    for path in files:
        try:
            relative = path.relative_to(root).as_posix()
        except ValueError:
            relative = path.as_posix()
        if relative in exempt:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError) as exc:
            violations.append(Violation(relative, 0, f"구문을 분석할 수 없습니다: {exc}"))
            continue
        violations.extend(_scan_tree(relative, tree, feature_keys))
    return violations


def _candidate_files(root: Path, paths: list[Path] | None) -> list[Path]:
    if paths:
        selected: list[Path] = []
        for path in paths:
            resolved = path if path.is_absolute() else root / path
            if resolved.is_dir():
                selected.extend(sorted(resolved.rglob("*.py")))
            elif resolved.suffix == ".py":
                selected.append(resolved)
        return selected
    files: list[Path] = []
    for directory in SCAN_ROOTS:
        base = root / directory
        if base.exists():
            files.extend(sorted(base.rglob("*.py")))
    return files


def _scan_tree(relative: str, tree: ast.AST, feature_keys: set[str]) -> list[Violation]:
    violations: list[Violation] = []
    for node in ast.walk(tree):
        for target in _assignment_targets(node):
            parsed = _subscript_key(target)
            if parsed is None:
                continue
            base, key = parsed
            if key in feature_keys:
                violations.append(
                    Violation(
                        relative,
                        getattr(node, "lineno", 0),
                        f"특징 키 '{key}' 값을 {FEATURES_REL_PATH} 밖에서 직접 생성/덮어씀",
                    )
                )
            elif FEATURE_CONTAINER_PATTERN.search(base):
                violations.append(
                    Violation(
                        relative,
                        getattr(node, "lineno", 0),
                        f"특징 컨테이너 '{base}'에 새 키 '{key}'를 직접 정의함",
                    )
                )
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not FEATURE_BUILDER_PATTERN.search(node.name):
            continue
        delegates = _calls_delegate(node)
        for inner in ast.walk(node):
            for key, lineno in _added_keys(inner):
                if delegates and key.startswith("_"):
                    continue
                if delegates:
                    if key in feature_keys:
                        reason = (
                            f"특징 생성 함수 '{node.name}'이 {FEATURES_REL_PATH}를 거친 뒤 "
                            f"계약 키 '{key}'를 직접 덮어씀"
                        )
                    else:
                        reason = (
                            f"특징 생성 함수 '{node.name}'이 {FEATURES_REL_PATH}를 거친 뒤 "
                            f"계약에 없는 키 '{key}'를 직접 추가함"
                        )
                else:
                    reason = (
                        f"특징 생성 함수 '{node.name}'이 {FEATURES_REL_PATH}를 거치지 않고 "
                        f"'{key}'를 직접 만듦"
                    )
                violations.append(Violation(relative, lineno, reason))
            if isinstance(inner, ast.Return) and inner.value is not None:
                returned_keys = _dict_keys(inner.value)
                if returned_keys:
                    violations.append(
                        Violation(
                            relative,
                            inner.lineno,
                            f"특징 생성 함수 '{node.name}'이 {FEATURES_REL_PATH}를 거치지 않고 "
                            f"dict 리터럴({', '.join(returned_keys)})을 직접 반환함",
                        )
                    )
                elif _is_dataframe_call(inner.value) and not (
                    delegates and _contains_delegate_call(inner.value)
                ):
                    violations.append(
                        Violation(
                            relative,
                            inner.lineno,
                            f"특징 생성 함수 '{node.name}'이 {FEATURES_REL_PATH}를 거치지 않고 "
                            "DataFrame을 직접 반환함",
                        )
                    )
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT)
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    contract_root = root if (root / TRAINING_CONFIG_PATH).exists() else PROJECT_ROOT
    violations = find_violations(
        root,
        load_feature_keys(contract_root),
        paths=args.paths or None,
    )
    if violations:
        for violation in violations:
            print(f"특징 단일 공급원 위반: {violation.format()}", file=sys.stderr)
        return 1
    print("특징 단일 공급원 검사 통과")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
