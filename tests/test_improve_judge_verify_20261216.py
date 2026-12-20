"""판정 엔진 단일 검증 명령(judge_verify) 시험 (2026-12-16).

합성 텍스트 저장소·기준 덤프·골든 정답표만 사용하며 운영 DB·네트워크·실제 모델은
호출하지 않습니다. 새 심볼 import 는 기준 코드에서 수집 오류가 나지 않도록 시험
함수 안에서 합니다.
"""

from __future__ import annotations

import gzip
import json
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_ROOT / "scripts" / "judge_verify.py"

# 2026-12-13 인용 조사 A1(적용 어구 40자 초과) 원문 문단. 판정 엔진이 시설분야
# 별표 2(현행 2026-05-26 판) 키로 확정하는 실제 양성 사례입니다.
A1_PARAGRAPH = (
    "낙찰자결정방법:적격심사가.본용역은「조달청일반용역적격심사세부기준"
    "(조달청공고제2025-257호,시행2025.9.1.)[별표2]시설분야용역적격심사"
    "(추정가격5억원미만)」에의하여적격심사를실시하여종합평점85점이상인자를낙찰자로결정합니다."
)
FACILITY_KEY = "SERVC_QUAL_POST_20260526_ATTACH_01"
NEGATIVE_PARAGRAPH = "이 공고문은 일반 안내 문구만 포함하고 적격심사 기준을 지목하지 않습니다."
KEY_A = "R26BK00000001_000"
KEY_B = "R26BK00000002_000"
GOLDEN_HEADER = (
    "번호\t공고번호_차수\t공고일\t공고명\t추정가격\t인용·선언 원문\t판정\t기대 키\t"
    "실패 코드\t실패 지점\t비고"
)


def _write_notice(root: Path, key: str, units: list[tuple[str, str]]) -> None:
    bid_no, order = key.rsplit("_", 1)
    path = root / "notices" / f"{bid_no}_{order}.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"units": [[location, text] for location, text in units]}
    path.write_bytes(gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8")))


def _make_store(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    store = tmp_path / "text_store"
    _write_notice(
        store,
        KEY_A,
        [
            ("공고문.hwp#문단 1", A1_PARAGRAPH),
            ("공고문.hwp#문단 2", "위 기준을 적용합니다."),
        ],
    )
    _write_notice(
        store,
        KEY_B,
        [
            ("공고문.hwp#문단 1", NEGATIVE_PARAGRAPH),
        ],
    )
    metas = {
        KEY_A: "2026-01-05",
        KEY_B: "2026-01-05",
        KEY_A.replace("_", ":"): "2026-01-05",
        KEY_B.replace("_", ":"): "2026-01-05",
    }
    meta_path = tmp_path / "meta.json"
    meta_path.write_text(
        json.dumps(
            {
                key: {
                    "notice_date": value,
                    "estimated_price": None,
                    "registration_standard": None,
                    "registration_method_name": None,
                }
                for key, value in metas.items()
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return store, meta_path


def _golden_tsv(tmp_path: Path, expected_key: str = FACILITY_KEY) -> Path:
    path = tmp_path / "golden.tsv"
    path.write_text(
        "\n".join(
            [
                GOLDEN_HEADER,
                f"1\t{KEY_A}\t2026-01-05\t시설분야 용역\t100000000\tA1 인용 문단\t확정\t"
                f"{expected_key}\t\t\t양성",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _gold_results(tmp_path: Path) -> Path:
    path = tmp_path / "gold_results.json"
    path.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "key": KEY_B.replace("_", ":"),
                        "expected": "undetermined",
                        "actual": "undetermined",
                        "source": "auto",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _population(tmp_path: Path, keys: list[str]) -> Path:
    path = tmp_path / "population.txt"
    path.write_text("\n".join(keys) + "\n", encoding="utf-8")
    return path


def _baseline(
    tmp_path: Path,
    rows: list[tuple[str, str, str]],
    *,
    name: str = "baseline.tsv",
) -> Path:
    path = tmp_path / name
    lines = ["key\tverdict\trule_key\trule_id"]
    lines.extend(f"{key}\t{verdict}\t{rule_key}\t" for key, verdict, rule_key in rows)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험 대상 스크립트를 호출합니다
        [sys.executable, str(SCRIPT), *args],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _common_args(
    tmp_path: Path, store: Path, meta: Path, golden: Path, baseline: Path
) -> list[str]:
    return [
        "--baseline",
        str(baseline),
        "--text-store",
        str(store),
        "--meta",
        str(meta),
        "--golden",
        str(golden),
        "--gold-results",
        str(_gold_results(tmp_path)),
        "--gold-store",
        str(tmp_path / "absent_gold_store"),
        "--population",
        str(_population(tmp_path, [KEY_A, KEY_B])),
    ]


def test_identity_baseline_passes_and_reports_three_sections(tmp_path: Path) -> None:
    store, meta = _make_store(tmp_path)
    golden = _golden_tsv(tmp_path)
    baseline = _baseline(
        tmp_path,
        [
            (KEY_A, "qualification", FACILITY_KEY),
            (KEY_B, "undetermined", ""),
        ],
    )
    report_path = tmp_path / "report.json"
    result = _run(
        tmp_path,
        *_common_args(tmp_path, store, meta, golden, baseline),
        "--json-out",
        str(report_path),
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert "골든 정확도" in result.stdout
    assert "4개 업종 키 커버리지" in result.stdout
    assert "기준 덤프 비교" in result.stdout
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["schema"] == "JUDGE_VERIFY_V1"
    assert report["golden"]["total"] == 2
    assert report["golden"]["correct"] == 2
    assert report["golden"]["accuracy"] == 1.0
    assert report["coverage"]["population"] == 2
    assert report["coverage"]["current_covered"] == 1
    assert report["coverage"]["baseline_covered"] == 1
    assert report["diff"]["shared"] == 2
    assert report["diff"]["changed"] == 0
    assert report["diff"]["outside_targets"] == 0
    assert report["regressions"] == []


def test_outside_target_change_exits_one_and_target_file_allows_it(tmp_path: Path) -> None:
    store, meta = _make_store(tmp_path)
    golden = _golden_tsv(tmp_path)
    baseline = _baseline(
        tmp_path,
        [
            (KEY_A, "qualification", FACILITY_KEY),
            (KEY_B, "not_qualification", ""),
        ],
    )
    base_args = _common_args(tmp_path, store, meta, golden, baseline)

    failed = _run(tmp_path, *base_args, "--json-out", str(tmp_path / "diff.json"))
    assert failed.returncode == 1, failed.stdout + failed.stderr
    diff = json.loads((tmp_path / "diff.json").read_text(encoding="utf-8"))
    assert diff["diff"]["outside_targets"] == 1
    assert diff["diff"]["changed_transitions"] == [
        {"from": "not_qualification", "to": "undetermined", "count": 1}
    ]
    assert diff["diff"]["changes"][0]["key"] == KEY_B
    assert [item["kind"] for item in diff["regressions"]] == ["outside_target_changes"]

    targets = tmp_path / "targets.txt"
    targets.write_text(KEY_B.replace("_", ":") + "\n", encoding="utf-8")
    passed = _run(tmp_path, *base_args, "--targets", str(targets))
    assert passed.returncode == 0, passed.stdout + passed.stderr


def test_coverage_loss_exits_one_even_when_change_is_targeted(tmp_path: Path) -> None:
    store, meta = _make_store(tmp_path)
    golden = _golden_tsv(tmp_path)
    baseline = _baseline(
        tmp_path,
        [
            (KEY_A, "qualification", FACILITY_KEY),
            (KEY_B, "undetermined", "SERVC_LOST_KEY"),
        ],
    )
    targets = tmp_path / "targets.txt"
    targets.write_text(KEY_B + "\n", encoding="utf-8")
    result = _run(
        tmp_path,
        *_common_args(tmp_path, store, meta, golden, baseline),
        "--targets",
        str(targets),
        "--json-out",
        str(tmp_path / "coverage.json"),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    report = json.loads((tmp_path / "coverage.json").read_text(encoding="utf-8"))
    assert report["coverage"]["baseline_covered"] == 2
    assert report["coverage"]["current_covered"] == 1
    assert report["coverage"]["lost_keys"] == [KEY_B]
    assert [item["kind"] for item in report["regressions"]] == ["coverage_drop"]


def test_golden_regression_exits_one(tmp_path: Path) -> None:
    store, meta = _make_store(tmp_path)
    expected_key = "SERVC_QUAL_POST_20260526_ATTACH_99"
    golden = _golden_tsv(tmp_path, expected_key=expected_key)
    baseline = _baseline(
        tmp_path,
        [
            (KEY_A, "qualification", expected_key),
            (KEY_B, "undetermined", ""),
        ],
    )
    targets = tmp_path / "targets.txt"
    targets.write_text(KEY_A + "\n", encoding="utf-8")
    result = _run(
        tmp_path,
        *_common_args(tmp_path, store, meta, golden, baseline),
        "--targets",
        str(targets),
        "--json-out",
        str(tmp_path / "golden.json"),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    report = json.loads((tmp_path / "golden.json").read_text(encoding="utf-8"))
    assert report["golden"]["baseline_correct"] == 2
    assert report["golden"]["correct"] == 1
    assert report["golden"]["regressed"] == [KEY_A]
    assert report["diff"]["outside_targets"] == 0
    assert [item["kind"] for item in report["regressions"]] == ["golden_regression"]


def test_baseline_only_key_exits_one(tmp_path: Path) -> None:
    """수집 변동(기준·현재 키 집합 차이)은 회귀가 아니므로 종료 코드 0 으로 별도 표기합니다."""
    store, meta = _make_store(tmp_path)
    key_c = "R26BK00000003_000"
    _write_notice(store, key_c, [("공고문.hwp#문단 1", NEGATIVE_PARAGRAPH)])
    golden = _golden_tsv(tmp_path)
    baseline = _baseline(
        tmp_path,
        [
            (KEY_A, "qualification", FACILITY_KEY),
            (KEY_B, "undetermined", ""),
            ("R26BK00000099_000", "qualification", "SERVC_OLD_KEY"),
        ],
    )
    report_path = tmp_path / "drift.json"
    result = _run(
        tmp_path,
        *_common_args(tmp_path, store, meta, golden, baseline),
        "--json-out",
        str(report_path),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "기준에만 있는 키" in result.stdout
    assert "수집 변동" in result.stdout
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["exit_code"] == 0
    assert report["regressions"] == []
    assert report["diff"]["baseline_only"] == ["R26BK00000099_000"]
    assert report["diff"]["current_only"] == [key_c]
    assert report["collection_drift"] == {
        "baseline_only": ["R26BK00000099_000"],
        "current_only": [key_c],
    }


def test_dump_out_round_trips_as_baseline(tmp_path: Path) -> None:
    store, meta = _make_store(tmp_path)
    golden = _golden_tsv(tmp_path)
    empty = _baseline(tmp_path, [], name="empty.tsv")
    dump_path = tmp_path / "current.tsv"
    first = _run(
        tmp_path,
        *_common_args(tmp_path, store, meta, golden, empty),
        "--dump-out",
        str(dump_path),
    )
    assert first.returncode == 0, first.stdout + first.stderr
    lines = dump_path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "key\tverdict\trule_key\trule_id"
    assert any(line.startswith(f"{KEY_A}\tqualification\t{FACILITY_KEY}") for line in lines)
    assert any(line.startswith(f"{KEY_B}\tundetermined\t") for line in lines)

    second = _run(tmp_path, *_common_args(tmp_path, store, meta, golden, dump_path))
    assert second.returncode == 0, second.stdout + second.stderr


def test_missing_baseline_argument_is_usage_error(tmp_path: Path) -> None:
    store, meta = _make_store(tmp_path)
    golden = _golden_tsv(tmp_path)
    result = _run(
        tmp_path,
        "--text-store",
        str(store),
        "--meta",
        str(meta),
        "--golden",
        str(golden),
        "--population",
        str(_population(tmp_path, [KEY_A, KEY_B])),
    )
    assert result.returncode == 2
    assert "기준 덤프" in result.stderr or "baseline" in result.stderr


def test_dump_and_coverage_modules_are_reusable(tmp_path: Path) -> None:
    from scripts.judge_coverage import load_population_file
    from scripts.judge_dump import normalize_key, read_dump

    assert normalize_key("R26BK00000001:000") == KEY_A
    assert normalize_key(f"notices/{KEY_A}.json.gz") == KEY_A

    path = tmp_path / "_tmp_unused_does_not_exist.tsv"
    try:
        read_dump(path)
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("없는 덤프 파일은 FileNotFoundError 여야 합니다.")

    population = tmp_path / "population.tsv"
    population.write_text(f"bid_ntce_no\tbid_ntce_ord\n{KEY_A[:-4]}\t000\n", encoding="utf-8")
    assert load_population_file(population) == [KEY_A]


def test_golden_regression_is_not_cancelled_by_improvement(tmp_path: Path) -> None:
    store, meta = _make_store(tmp_path)
    golden = _golden_tsv(tmp_path)
    results = tmp_path / "gold_results_boundary.json"
    results.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "key": KEY_B.replace("_", ":"),
                        "expected": "not_qualification",
                        "actual": "undetermined",
                        "source": "consensus",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    baseline = _baseline(
        tmp_path,
        [
            (KEY_A, "undetermined", ""),
            (KEY_B, "not_qualification", ""),
        ],
    )
    targets = tmp_path / "targets.txt"
    targets.write_text("\n".join([KEY_A, KEY_B]) + "\n", encoding="utf-8")
    args = _common_args(tmp_path, store, meta, golden, baseline)
    args[args.index(str(_gold_results(tmp_path)))] = str(results)
    report_path = tmp_path / "boundary.json"
    result = _run(
        tmp_path,
        *args,
        "--targets",
        str(targets),
        "--json-out",
        str(report_path),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["golden"]["total"] == 2
    assert report["golden"]["correct"] == 1
    assert report["golden"]["baseline_correct"] == 1
    assert report["golden"]["improved"] == [KEY_A]
    assert report["golden"]["regressed"] == [KEY_B]
    assert KEY_B in result.stdout
    assert [item["kind"] for item in report["regressions"]] == ["golden_regression"]
    regression = next(item for item in report["regressions"] if item["kind"] == "golden_regression")
    assert regression["keys"] == [KEY_B]


def test_coverage_denominator_excludes_user_decided_keys(tmp_path: Path) -> None:
    from scripts.judge_coverage import CORE4_USER_DECIDED_EXCLUSIONS, load_population_keys

    assert set(CORE4_USER_DECIDED_EXCLUSIONS) == {
        "R26BK01680099",
        "R26BK01726855",
        "R26BK01783484",
        "R26BK01809122",
        "R26BK01277917",
        "R26BK01882137",
    }
    population = _population(
        tmp_path,
        [
            KEY_A,
            "R26BK01680099_000",
            "R26BK01277917_001",
            "R26BK01882137_000",
            "R26BK01809122:000",
        ],
    )
    assert load_population_keys(population_path=population) == [KEY_A]

    store, meta = _make_store(tmp_path)
    golden = _golden_tsv(tmp_path)
    baseline = _baseline(tmp_path, [(KEY_A, "qualification", FACILITY_KEY)])
    report_path = tmp_path / "denominator.json"
    result = _run(
        tmp_path,
        "--baseline",
        str(baseline),
        "--text-store",
        str(store),
        "--meta",
        str(meta),
        "--golden",
        str(golden),
        "--gold-results",
        str(_gold_results(tmp_path)),
        "--gold-store",
        str(tmp_path / "absent_gold_store"),
        "--population",
        str(population),
        "--json-out",
        str(report_path),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["coverage"]["population"] == 1
    assert report["coverage"]["current_covered"] == 1


def test_canonical_denominator_population_rules(isolated_db) -> None:
    from datetime import datetime

    from scripts.reclass_batch import iter_core4_candidates
    from src.app.models.bids import BidAnnouncement

    def add(
        bid_no: str,
        order: str,
        *,
        kind: str = "공고",
        mthd_cd: str = "낙030001",
        mthd_nm: str = "적격심사",
    ) -> None:
        isolated_db.add(
            BidAnnouncement(
                bid_ntce_no=bid_no,
                bid_ntce_ord=order,
                bid_ntce_nm="청소 용역",
                bid_ntce_dt=datetime(2026, 12, 10, 1),
                ntce_kind_nm=kind,
                category="Servc",
                raw_data={"sucsfbidMthdCd": mthd_cd, "sucsfbidMthdNm": mthd_nm},
            )
        )
        isolated_db.flush()

    # 최신 차수가 취소공고 -> 취소 제외
    add("20261210-301", "000")
    add("20261210-301", "001", kind="취소공고")
    # 최신 차수가 적격심사가 아님 -> 적격심사 조건 미충족
    add("20261210-302", "000")
    add("20261210-302", "001", mthd_cd="낙030022", mthd_nm="제한경쟁")
    # 최신 차수가 적격심사 -> 최신 차수만 모집단
    add("20261210-303", "000")
    add("20261210-303", "001")

    targets = iter_core4_candidates(isolated_db, since=datetime(2026, 12, 7))
    assert [(target.bid_ntce_no, target.bid_ntce_ord) for target in targets] == [
        ("20261210-303", "001")
    ]


def test_judge_dump_and_coverage_cli_work(tmp_path: Path) -> None:
    store, meta = _make_store(tmp_path)
    dump_path = tmp_path / "dump.tsv"
    dumped = subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험 대상 스크립트를 호출합니다
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "judge_dump.py"),
            "--text-store",
            str(store),
            "--meta",
            str(meta),
            "--out",
            str(dump_path),
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert dumped.returncode == 0, dumped.stdout + dumped.stderr
    lines = dump_path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "key\tverdict\trule_key\trule_id"
    assert any(line.startswith(f"{KEY_A}\tqualification\t{FACILITY_KEY}") for line in lines)

    coverage_path = tmp_path / "coverage.json"
    covered = subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험 대상 스크립트를 호출합니다
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "judge_coverage.py"),
            "--text-store",
            str(store),
            "--meta",
            str(meta),
            "--population",
            str(_population(tmp_path, [KEY_A, KEY_B])),
            "--out",
            str(coverage_path),
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert covered.returncode == 0, covered.stdout + covered.stderr
    payload = json.loads(coverage_path.read_text(encoding="utf-8"))
    assert payload["population"] == 2
    assert payload["covered"] == 1
    assert payload["rate"] == 0.5
