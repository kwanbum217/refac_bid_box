"""벡터 색인 압축 도구 계약 시험.

운영 chroma_db 대신 임시 폴더의 작은 합성 색인만 사용합니다.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_ROOT / "scripts" / "compact_vector_index.py"


def _run_cli(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd or PROJECT_ROOT),
        env=run_env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _flush_index(collection: object) -> None:
    from chromadb.segment.impl.vector.batch import Batch

    manager = collection._client._manager  # type: ignore[attr-defined]
    for instance in list(manager._instances.values()):
        batch = getattr(instance, "_curr_batch", None)
        if batch is None:
            continue
        if getattr(batch, "add_count", 0) or getattr(batch, "delete_count", 0):
            instance._apply_batch(batch)
            instance._curr_batch = Batch()
        if getattr(instance, "_index", None) is not None:
            instance._persist()


def _make_source(path: Path, *, space: str = "l2") -> dict[str, object]:
    import chromadb
    from chromadb.api.configuration import CollectionConfigurationInternal

    config_json = {
        "hnsw_configuration": {
            "space": space,
            "ef_construction": 40,
            "ef_search": 40,
            "num_threads": 2,
            "M": 8,
            "resize_factor": 1.2,
            "batch_size": 4,
            "sync_threshold": 4,
            "_type": "HNSWConfigurationInternal",
        },
        "_type": "CollectionConfigurationInternal",
    }
    metadata = {
        "hnsw:space": space,
        "hnsw:construction_ef": 40,
        "hnsw:search_ef": 40,
        "hnsw:M": 8,
        "hnsw:num_threads": 2,
        "hnsw:batch_size": 4,
        "hnsw:sync_threshold": 4,
        "source_marker": "keep-me",
    }
    client = chromadb.PersistentClient(path=str(path))
    collection = client.create_collection(
        "bidding_kb",
        configuration=CollectionConfigurationInternal.from_json(config_json),
        metadata=metadata,
    )
    import numpy as np

    rng = np.random.default_rng(20261224)
    ids = [f"doc-{i:03d}" for i in range(48)]
    embeddings = rng.normal(size=(len(ids), 16)).astype(np.float32)
    documents: list[str | None] = []
    metadatas: list[dict[str, object] | None] = []
    for i in range(len(ids)):
        if i % 7 == 0:
            documents.append(None)
        elif i % 11 == 0:
            documents.append("")
        else:
            documents.append(f"문서 본문 {i}")
        if i % 3 == 0:
            metadatas.append(None)
        else:
            metadatas.append(
                {
                    "category": ["위생", "경비", "파견"][i % 3],
                    "score": float(i) / 10.0,
                    "flag": bool(i % 2),
                    "count": i,
                }
            )
    collection.add(ids=ids, embeddings=embeddings, documents=documents, metadatas=metadatas)
    deleted = [ids[i] for i in range(0, len(ids), 4)]
    collection.delete(ids=deleted)
    _flush_index(collection)
    live = [item for item in ids if item not in set(deleted)]
    assert len(live) == 36
    assert set(live) & set(ids) == set(live)
    return {
        "client": client,
        "collection": collection,
        "live_ids": live,
        "metadata": metadata,
        "config": config_json,
    }


def _collection_snapshot(
    path: Path,
) -> tuple[dict[str, object], dict[str, object], dict[str, dict[str, object]]]:
    import chromadb
    import numpy as np

    client = chromadb.PersistentClient(path=str(path))
    collection = client.get_collection("bidding_kb")
    result = collection.get(include=["documents", "metadatas", "embeddings"])
    ids = list(result["ids"])
    embeddings = np.asarray(result["embeddings"], dtype=np.float32)
    records: dict[str, dict[str, object]] = {}
    for index, record_id in enumerate(ids):
        records[record_id] = {
            "document": result["documents"][index],
            "metadata": result["metadatas"][index],
            "embedding": embeddings[index].copy(),
        }
    assert collection.metadata is not None
    return dict(collection.metadata), dict(collection.configuration_json), records


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"심볼릭 링크를 만들 수 없는 환경입니다: {exc}")


def test_compaction_preserves_live_records_settings_and_hnsw_count(tmp_path: Path) -> None:
    import numpy as np

    source = tmp_path / "source_index"
    output = tmp_path / "output_index"
    report_file = tmp_path / "reports" / "compact_report.json"
    source_info = _make_source(source)

    proc = _run_cli(
        [
            "--source",
            str(source),
            "--output",
            str(output),
            "--report",
            str(report_file),
            "--query-count",
            "16",
            "--top-k",
            "5",
            "--seed",
            "77",
            "--batch-size",
            "5",
        ]
    )

    assert proc.returncode == 0, proc.stderr + proc.stdout
    report = json.loads(proc.stdout)
    assert report["passed"] is True
    assert report["failures"] == []
    assert report_file.exists()
    assert json.loads(report_file.read_text(encoding="utf-8")) == report

    counts = report["counts"]
    assert counts["source_documents"] == 36
    assert counts["output_documents"] == 36
    assert counts["output_hnsw_elements"] == 36
    assert counts["source_hnsw_elements"] >= 36
    assert report["data_match"]["id_set_match"] is True
    assert report["data_match"]["content_match"] is True
    assert report["collection_settings"]["metadata_match"] is True
    assert report["collection_settings"]["configuration_match"] is True
    assert report["queries"]["sample_count"] == 16
    assert report["queries"]["top_k"] == 5
    assert report["queries"]["seed"] == 77
    assert report["queries"]["source_recall"] >= report["queries"]["output_recall"] - 0.005
    assert "copy batch" in proc.stderr

    source_metadata, source_config, source_records = _collection_snapshot(source)
    output_metadata, output_config, output_records = _collection_snapshot(output)
    assert output_metadata == source_metadata == source_info["metadata"]
    assert output_config == source_config
    assert set(output_records) == set(source_records) == set(source_info["live_ids"])
    for record_id, record in source_records.items():
        copied = output_records[record_id]
        assert copied["document"] == record["document"]
        assert copied["metadata"] == record["metadata"]
        assert np.array_equal(copied["embedding"], record["embedding"])


def test_cosine_index_copy_verifies_with_ulp_tolerance(tmp_path: Path) -> None:
    source = tmp_path / "source_cosine"
    output = tmp_path / "output_cosine"
    _make_source(source, space="cosine")

    proc = _run_cli(
        [
            "--source",
            str(source),
            "--output",
            str(output),
            "--query-count",
            "8",
            "--top-k",
            "4",
            "--batch-size",
            "6",
        ]
    )

    assert proc.returncode == 0, proc.stderr + proc.stdout
    report = json.loads(proc.stdout)
    assert report["passed"] is True
    assert report["queries"]["space"] == "cosine"
    assert report["data_match"]["content_match"] is True
    assert report["data_match"]["vectors_close_match"] is True
    assert report["data_match"]["vector_tolerance"] == {"rtol": 1e-6, "atol": 1e-7}
    assert report["counts"]["output_hnsw_elements"] == 36


def test_rejects_operating_and_overlapping_paths(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    env_ops = tmp_path / "configured" / "chroma_db"
    env_ops.mkdir(parents=True)
    container = tmp_path / "container"
    container_ops = container / "chroma_db"
    container_ops.mkdir(parents=True)

    cases: list[tuple[str, list[str], dict[str, str]]] = [
        (
            "repo_chroma_db",
            ["--source", str(PROJECT_ROOT / "chroma_db"), "--output", str(tmp_path / "out_repo")],
            {},
        ),
        (
            "env_chroma_db",
            ["--source", str(env_ops), "--output", str(tmp_path / "out_env")],
            {"CHROMA_DB_PATH": str(env_ops)},
        ),
        (
            "relative_env_chroma_db",
            ["--source", "configured/chroma_db", "--output", "out_relative"],
            {"CHROMA_DB_PATH": str(env_ops)},
        ),
        (
            "existing_output",
            ["--source", str(source), "--output", str(env_ops / "existing")],
            {"CHROMA_DB_PATH": str(env_ops)},
        ),
        (
            "output_equals_source",
            ["--source", str(source), "--output", str(source)],
            {"CHROMA_DB_PATH": str(env_ops)},
        ),
        (
            "output_inside_source",
            ["--source", str(source), "--output", str(source / "nested" / "out")],
            {"CHROMA_DB_PATH": str(env_ops)},
        ),
        (
            "output_parent_of_source",
            ["--source", str(source), "--output", str(tmp_path)],
            {"CHROMA_DB_PATH": str(env_ops)},
        ),
        (
            "output_inside_operating",
            ["--source", str(source), "--output", str(env_ops / "nested" / "out")],
            {"CHROMA_DB_PATH": str(env_ops)},
        ),
        (
            "output_parent_of_operating",
            ["--source", str(source), "--output", str(container)],
            {"CHROMA_DB_PATH": str(container_ops)},
        ),
        (
            "source_inside_operating",
            ["--source", str(env_ops / "copy"), "--output", str(tmp_path / "out_nested_src")],
            {"CHROMA_DB_PATH": str(env_ops)},
        ),
    ]
    existing = env_ops / "existing"
    existing.mkdir()
    (env_ops / "copy").mkdir()

    for name, args, env in cases:
        proc = _run_cli(args, cwd=tmp_path, env=env)
        assert proc.returncode == 2, f"{name}: {proc.stderr} {proc.stdout}"
        assert proc.stdout.strip() == "", name

    output_dir = tmp_path / "out_not_created"
    assert not output_dir.exists()


def test_rejects_symlinked_source_and_output_parent(tmp_path: Path) -> None:
    ops = tmp_path / "ops" / "chroma_db"
    ops.mkdir(parents=True)
    source = tmp_path / "source"
    source.mkdir()

    link_to_ops = tmp_path / "link_to_ops"
    _symlink_or_skip(link_to_ops, ops)
    proc = _run_cli(
        ["--source", str(link_to_ops), "--output", str(tmp_path / "out_link_ops")],
        env={"CHROMA_DB_PATH": str(ops)},
    )
    assert proc.returncode == 2, proc.stderr
    assert not (tmp_path / "out_link_ops").exists()

    link_to_source = tmp_path / "link_to_source"
    _symlink_or_skip(link_to_source, source)
    proc = _run_cli(
        ["--source", str(source), "--output", str(link_to_source / "nested" / "out")],
        env={"CHROMA_DB_PATH": str(ops)},
    )
    assert proc.returncode == 2, proc.stderr
    assert not (source / "nested").exists()

    output_link = tmp_path / "output_link"
    _symlink_or_skip(output_link, tmp_path / "missing_target")
    proc = _run_cli(
        ["--source", str(source), "--output", str(output_link)],
        env={"CHROMA_DB_PATH": str(ops)},
    )
    assert proc.returncode == 2, proc.stderr


@pytest.mark.parametrize("tamper", ["vector", "metadata"])
def test_tampered_output_fails_verification(tmp_path: Path, tamper: str) -> None:
    import chromadb
    import numpy as np

    source = tmp_path / "source"
    output = tmp_path / "output"
    report_file = tmp_path / "verify_report.json"
    source_info = _make_source(source)
    live_ids: list[str] = list(source_info["live_ids"])  # type: ignore[arg-type]
    proc = _run_cli(
        [
            "--source",
            str(source),
            "--output",
            str(output),
            "--query-count",
            "8",
            "--top-k",
            "4",
            "--batch-size",
            "7",
        ]
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout

    client = chromadb.PersistentClient(path=str(output))
    collection = client.get_collection("bidding_kb")
    target = live_ids[1]
    if tamper == "vector":
        before = collection.get(ids=[target], include=["embeddings"])
        changed = np.asarray(before["embeddings"], dtype=np.float32)[0] + np.float32(0.5)
        collection.update(ids=[target], embeddings=[changed])
    else:
        collection.update(ids=[target], metadatas=[{"tampered": True}])

    verify = _run_cli(
        [
            "--source",
            str(source),
            "--output",
            str(output),
            "--verify-only",
            "--report",
            str(report_file),
            "--query-count",
            "8",
            "--top-k",
            "4",
        ]
    )
    assert verify.returncode == 1, verify.stderr + verify.stdout
    report = json.loads(verify.stdout)
    assert report["passed"] is False
    assert report["data_match"]["content_match"] is False
    assert any("content_mismatch" in item for item in report["failures"])
    assert report_file.exists()
    assert json.loads(report_file.read_text(encoding="utf-8"))["passed"] is False


def test_recall_drop_threshold_and_failure_code() -> None:
    from scripts import compact_vector_index as cvi

    assert cvi._recall_drop_exceeds(0.90, 0.894, 0.5) is True
    assert cvi._recall_drop_exceeds(0.90, 0.895, 0.5) is False
    assert cvi._recall_drop_exceeds(0.80, 0.805, 0.5) is False
