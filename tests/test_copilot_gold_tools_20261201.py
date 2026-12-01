"""AI 입찰 코파일럿 정답 세트 후보·채점 도구 시험.

운영 DB·네트워크를 쓰지 않습니다. 공고 선정은 isolated_db(SQLite) 픽스처로,
내려받기는 httpx.MockTransport 로 대신하며, 출력은 tmp_path 에만 씁니다.
새 심볼은 기준 코드에서 수집 오류가 아니라 단언 실패로 떨어지도록 시험 함수
안에서 import 합니다.
"""

from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

G2B = "https://www.g2b.go.kr"
NOW = datetime(2026, 12, 1, 12, 0, 0)
LONG_KOREAN_NAME = "가" * 190 + ".hwpx"


def _raw_data(name: str) -> dict[str, str]:
    return {"ntceSpecFileNm1": name, "ntceSpecDocUrl1": f"{G2B}/{name}"}


def _notice_no(index: int) -> str:
    return f"R26BK{index:08d}"


def _add_notice(session, index: int, file_name: str, when: datetime = NOW) -> None:
    from src.app.models.bids import BidAnnouncement

    session.add(
        BidAnnouncement(
            bid_ntce_nm=f"용역 공고 {index}",
            bid_ntce_no=_notice_no(index),
            bid_ntce_ord="000",
            category="Servc",
            raw_data=_raw_data(file_name),
            bid_ntce_dt=when - timedelta(days=1),
            collected_at=when,
        )
    )


def _paragraph(text: str) -> str:
    return f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>"


def _build_hwpx(paragraphs: list[str]) -> bytes:
    body = "".join(_paragraph(text) for text in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<hs:sec xmlns:hs="urn:hs" xmlns:hp="urn:hp">'
        f"{body}</hs:sec>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr("Contents/section0.xml", xml)
    return buffer.getvalue()


def _hwpx_response(request: httpx.Request) -> httpx.Response:
    data = _build_hwpx(
        [
            "지체상금은 계약금액의 1.5/1000 에 해당하는 금액을 부과한다.",
            "하자담보책임기간은 완료일로부터 2년으로 한다.",
        ]
    )
    return httpx.Response(
        200,
        content=data,
        headers={"content-disposition": 'attachment; filename="terms.hwpx"'},
    )


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def test_mix_helpers_and_files_exist() -> None:
    assert Path("scripts/copilot_gold_candidates.py").exists()
    assert Path("scripts/copilot_gold_score.py").exists()

    from scripts.copilot_gold_candidates import (
        attachment_format,
        parse_mix,
        scale_quotas,
    )

    assert parse_mix("hwp=60,pdf=30,hwpx=10") == {"hwp": 60, "pdf": 30, "hwpx": 10}
    assert attachment_format("계약서.HWP") == "hwp"
    assert attachment_format("제안요청서.pdf") == "pdf"
    assert attachment_format("붙임.docx") == ""
    with pytest.raises(ValueError):
        parse_mix("hwp=1,docx=1")

    quotas = scale_quotas({"hwp": 60, "pdf": 30, "hwpx": 10}, 10)
    assert sum(quotas.values()) == 10
    assert quotas == {"hwp": 6, "pdf": 3, "hwpx": 1}


def test_select_notices_matches_mix_without_db_writes(isolated_db, monkeypatch) -> None:
    from scripts.copilot_gold_candidates import select_notices

    formats = ("hwp", "pdf", "hwpx")
    for index in range(1, 13):
        file_format = formats[index % len(formats)]
        _add_notice(isolated_db, index, f"terms{index}.{file_format}")
    # 최근 기간 밖 공고와 Servc 가 아닌 공고는 빠져야 합니다.
    _add_notice(isolated_db, 99, "old.hwp", when=NOW - timedelta(days=200))
    from src.app.models.bids import BidAnnouncement

    isolated_db.add(
        BidAnnouncement(
            bid_ntce_nm="물품 공고",
            bid_ntce_no="R26TH00000001",
            bid_ntce_ord="000",
            category="Thng",
            raw_data=_raw_data("goods.hwp"),
            bid_ntce_dt=NOW - timedelta(days=1),
            collected_at=NOW,
        )
    )
    isolated_db.commit()

    writes: list[str] = []
    monkeypatch.setattr(isolated_db, "commit", lambda *a, **k: writes.append("commit"))
    monkeypatch.setattr(isolated_db, "flush", lambda *a, **k: writes.append("flush"))

    selections = select_notices(
        isolated_db,
        limit=6,
        mix="hwp=3,pdf=2,hwpx=1",
        days=60,
        seed=7,
        now=NOW,
    )
    formats_in_result = [item.format for item in selections]
    assert formats_in_result.count("hwp") == 3
    assert formats_in_result.count("pdf") == 2
    assert formats_in_result.count("hwpx") == 1
    assert len(selections) == 6
    for item in selections:
        assert item.attachment_name.endswith(f".{item.format}")
        assert item.bid_ntce_no in {_notice_no(index) for index in range(1, 13)}
    # 같은 데이터·같은 seed 면 같은 순서가 나옵니다.
    again = select_notices(isolated_db, limit=6, mix="hwp=3,pdf=2,hwpx=1", days=60, seed=7, now=NOW)
    assert again == selections
    assert writes == []


def test_dry_run_does_not_download_or_write(isolated_db, tmp_path: Path) -> None:
    from scripts.copilot_gold_candidates import run

    _add_notice(isolated_db, 1, "terms.hwp")
    _add_notice(isolated_db, 2, "terms.pdf")
    isolated_db.commit()

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=b"%PDF-1.4")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    summary = run(
        isolated_db,
        out_dir=tmp_path,
        limit=2,
        mix="hwp=1,pdf=1",
        days=60,
        now=NOW,
        dry_run=True,
        client=client,
    )
    client.close()

    assert summary["dry_run"] is True
    assert summary["selected"] == 2
    assert requests == []
    assert not (tmp_path / "notices.csv").exists()
    assert not (tmp_path / "labels.csv").exists()
    assert not (tmp_path / "files").exists()


def test_run_writes_outputs_and_never_commits(isolated_db, tmp_path: Path, monkeypatch) -> None:
    from scripts.copilot_gold_candidates import label_columns, run

    _add_notice(isolated_db, 1, "terms.hwpx")
    isolated_db.commit()

    writes: list[str] = []
    monkeypatch.setattr(isolated_db, "commit", lambda *a, **k: writes.append("commit"))
    monkeypatch.setattr(isolated_db, "flush", lambda *a, **k: writes.append("flush"))

    client = httpx.Client(transport=httpx.MockTransport(_hwpx_response))
    summary = run(
        isolated_db,
        out_dir=tmp_path,
        limit=1,
        mix="hwpx=1",
        days=60,
        now=NOW,
        client=client,
        sleep=lambda _seconds: None,
        min_positive=1,
    )
    client.close()

    assert writes == []
    assert summary["selected"] == 1
    assert summary["extracted"] == 1
    assert summary["positive"] == 1

    notices = _read_csv(tmp_path / "notices.csv")
    assert list(notices[0].keys()) == [
        "공고번호",
        "차수",
        "공고명",
        "첨부 파일명",
        "형식",
        "추출 단위 수",
        "추출 오류",
        "positive",
        "선정 경로",
    ]
    assert notices[0]["형식"] == "hwpx"
    assert notices[0]["추출 오류"] == ""
    assert int(notices[0]["추출 단위 수"]) >= 1
    assert notices[0]["positive"] == "Y"
    assert notices[0]["선정 경로"] == "sampled"

    with (tmp_path / "labels.csv").open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == label_columns()
        labels = list(reader)
    row = labels[0]
    assert row["공고번호"] == _notice_no(1)
    assert "지체상금" in row["delay_penalty_scanner_quote"]
    assert row["delay_penalty_scanner_value"] == "1.5"
    assert row["delay_penalty_gold_value"] == ""
    assert row["delay_penalty_gold_present"] == ""
    assert row["delay_penalty_note"] == ""
    assert row["defect_liability_scanner_value"] == "24"

    evidence_path = tmp_path / "evidence" / f"{_notice_no(1)}_000.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["bid_ntce_no"] == _notice_no(1)
    assert evidence["units"]
    assert {finding["clause"] for finding in evidence["findings"]} >= {
        "delay_penalty",
        "defect_liability",
    }
    saved_files = list((tmp_path / "files").iterdir())
    assert len(saved_files) == 1
    assert saved_files[0].name.startswith(f"{_notice_no(1)}_000_1_")
    assert saved_files[0].suffix == ".hwpx"


def test_long_korean_attachment_name_is_saved_short(isolated_db, tmp_path: Path) -> None:
    from scripts.copilot_gold_candidates import run

    assert len(LONG_KOREAN_NAME.encode("utf-8")) > 255
    _add_notice(isolated_db, 1, LONG_KOREAN_NAME)
    isolated_db.commit()

    client = httpx.Client(transport=httpx.MockTransport(_hwpx_response))
    summary = run(
        isolated_db,
        out_dir=tmp_path,
        limit=1,
        mix="hwpx=1",
        days=60,
        now=NOW,
        client=client,
        sleep=lambda _seconds: None,
    )
    client.close()

    assert summary["extracted"] == 1
    assert summary["failed"] == 0
    saved_files = list((tmp_path / "files").iterdir())
    assert len(saved_files) == 1
    name = saved_files[0].name
    assert len(name.encode("utf-8")) <= 255
    assert name.startswith(f"{_notice_no(1)}_000_1_")
    assert name.endswith(".hwpx")
    assert "가" not in name

    notices = _read_csv(tmp_path / "notices.csv")
    assert notices[0]["첨부 파일명"] == LONG_KOREAN_NAME
    assert notices[0]["추출 오류"] == ""


def test_failed_notice_is_recorded_and_others_continue(isolated_db, tmp_path: Path) -> None:
    from scripts.copilot_gold_candidates import run

    _add_notice(isolated_db, 1, "bad.hwpx")
    _add_notice(isolated_db, 2, "good.hwpx")
    isolated_db.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        if "bad.hwpx" in str(request.url):
            return httpx.Response(404, content=b"missing")
        return _hwpx_response(request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    summary = run(
        isolated_db,
        out_dir=tmp_path,
        limit=2,
        mix="hwpx=2",
        days=60,
        now=NOW,
        client=client,
        sleep=lambda _seconds: None,
    )
    client.close()

    assert summary["selected"] == 2
    assert summary["extracted"] == 1
    assert summary["failed"] == 1
    notices = _read_csv(tmp_path / "notices.csv")
    assert len(notices) == 2
    assert notices[0]["추출 오류"] != ""
    assert notices[1]["추출 오류"] == ""
    assert len(_read_csv(tmp_path / "labels.csv")) == 2


def test_csv_survives_unexpected_notice_failure(isolated_db, tmp_path: Path, monkeypatch) -> None:
    import scripts.copilot_gold_candidates as module

    _add_notice(isolated_db, 1, "first.hwpx")
    _add_notice(isolated_db, 2, "second.hwpx")
    isolated_db.commit()

    original = module.process_notice
    calls = {"count": 0}

    def flaky(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("예상하지 못한 실패")
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "process_notice", flaky)

    client = httpx.Client(transport=httpx.MockTransport(_hwpx_response))
    summary = module.run(
        isolated_db,
        out_dir=tmp_path,
        limit=2,
        mix="hwpx=2",
        days=60,
        now=NOW,
        client=client,
        sleep=lambda _seconds: None,
    )
    client.close()

    assert summary["selected"] == 2
    notices = _read_csv(tmp_path / "notices.csv")
    assert len(notices) == 2
    assert notices[0]["추출 오류"] == ""
    assert "RuntimeError" in notices[1]["추출 오류"]
    labels = _read_csv(tmp_path / "labels.csv")
    assert len(labels) == 2


def test_enrichment_adds_positives_and_keeps_limit(isolated_db, tmp_path: Path) -> None:
    from scripts.copilot_gold_candidates import run

    for index in range(1, 9):
        _add_notice(isolated_db, index, f"terms{index}.hwpx")
    isolated_db.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        name = str(request.url).rsplit("/", 1)[-1]
        number = int(name[len("terms") : -len(".hwpx")])
        text = (
            "지체상금은 계약금액의 1.2/1000 로 한다."
            if number in (5, 6)
            else f"일반 용역 수행 지침 {number}."
        )
        return httpx.Response(
            200,
            content=_build_hwpx([text]),
            headers={"content-disposition": f'attachment; filename="terms{number}.hwpx"'},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    summary = run(
        isolated_db,
        out_dir=tmp_path,
        limit=4,
        mix="hwpx=4",
        days=60,
        now=NOW,
        client=client,
        sleep=lambda _seconds: None,
        min_positive=2,
        max_scan=10,
    )
    client.close()

    assert summary["selected"] == 4
    assert summary["positive"] == 2
    assert summary["enrichment_scanned"] == 2
    notices = _read_csv(tmp_path / "notices.csv")
    assert len(notices) == 4
    assert sum(1 for row in notices if row["positive"] == "Y") == 2
    enriched = [row for row in notices if row["선정 경로"] == "enriched"]
    assert {row["공고번호"] for row in enriched} == {_notice_no(5), _notice_no(6)}
    assert len(_read_csv(tmp_path / "labels.csv")) == 4
    # 보충으로 밀려난 음성 공고의 파일·근거는 남기지 않습니다.
    assert len(list((tmp_path / "files").iterdir())) == 4
    assert len(list((tmp_path / "evidence").iterdir())) == 4


def test_positive_notice_keywords_and_scanner() -> None:
    from scripts.copilot_gold_candidates import positive_notice
    from src.app.services.attachments.extract import TextUnit
    from src.app.services.copilot.risk_scan import DELAY_PENALTY, RiskFinding

    assert positive_notice([TextUnit("para", 1, "하자보수보증 기간은 2년")], []) is True
    assert positive_notice([TextUnit("para", 1, "일반 문구")], []) is False
    finding = RiskFinding(
        clause=DELAY_PENALTY,
        value=None,
        unit="per_mille_per_day",
        baseline=None,
        level="normal",
        location={},
        quote="지체상금",
    )
    assert positive_notice([], [finding]) is True


def test_score_precision_recall_and_value_match(tmp_path: Path) -> None:
    assert Path("scripts/copilot_gold_score.py").exists()
    from scripts.copilot_gold_score import load_labels, score_labels

    header = [
        "공고번호",
        "차수",
        "delay_penalty_scanner_value",
        "delay_penalty_scanner_level",
        "delay_penalty_scanner_quote",
        "delay_penalty_gold_value",
        "delay_penalty_gold_present",
        "delay_penalty_note",
    ]
    rows = [
        ["N1", "000", "1.5", "high", "q1", "1.5/1000", "Y", ""],
        ["N2", "000", "", "", "", "2/1000", "Y", ""],
        ["N3", "000", "0.5", "normal", "q3", "", "N", ""],
        ["N4", "000", "", "", "", "", "N", ""],
        ["N5", "000", "1.0", "normal", "q5", "", "", ""],
    ]
    path = tmp_path / "labels.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)

    report = score_labels(load_labels(path))
    clauses = report["clauses"]
    delay = clauses["delay_penalty"]
    assert delay["labelled"] == 4
    assert (delay["tp"], delay["fp"], delay["fn"], delay["tn"]) == (1, 1, 1, 1)
    assert delay["precision"] == 0.5
    assert delay["recall"] == 0.5
    assert delay["value_checked"] == 1
    assert delay["value_match_rate"] == 1.0
    assert delay["passed"] is False
    assert "delay_penalty" in report["below"]
    assert clauses["period"]["insufficient"] is True


def test_normalize_value_units() -> None:
    from scripts.copilot_gold_score import normalize_value

    assert normalize_value("delay_penalty", "1/1000") == 1
    assert normalize_value("delay_penalty", "0.1%") == 1
    assert normalize_value("delay_penalty", "1.5") == 1.5
    assert normalize_value("defect_liability", "2년") == 24
    assert normalize_value("defect_liability", "24개월") == 24
    assert normalize_value("period", "90일") == 90
    assert normalize_value("performance_limit", "3억원") == 300000000
    assert normalize_value("performance_limit", "5,000만원") == 50000000
    assert normalize_value("unilateral_change", "해당") is None
    assert normalize_value("delay_penalty", "") is None
