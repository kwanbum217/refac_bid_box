"""벡터 색인 복사본에서 지워진 자리를 없앤 새 색인을 만들고 검증합니다.

운영 chroma_db 와 지정된 CHROMA_DB_PATH 경로는 원본으로도 출력으로도 쓰지 않습니다.
컬렉션 설정과 문서, 메타데이터(None 포함), 벡터를 묶음 단위로 복사하고
묶음 해시와 표본 질의 재현율로 결과를 검증합니다.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import pickle  # nosec B403 - 로컬 Chroma 인덱스 메타데이터 읽기 전용
import random
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_COLLECTION = "bidding_kb"
DEFAULT_BATCH_SIZE = 1000
DEFAULT_QUERY_COUNT = 64
DEFAULT_TOP_K = 10
DEFAULT_SEED = 20261224
NOISE_RATIO = 0.05
RECALL_DROP_LIMIT_PP = 0.5
_PATH_HASH_MODULUS = 1 << 256
TextPath = str | os.PathLike[str]


class PathRejected(ValueError):
    """경로 계약 위반으로 작업을 시작하지 않습니다."""


def _log(message: str) -> None:
    print(f"[compact_vector_index] {message}", file=sys.stderr, flush=True)


def _configured_chroma_paths() -> list[Path]:
    paths = [PROJECT_ROOT / "chroma_db"]
    raw = os.environ.get("CHROMA_DB_PATH")
    if raw:
        path = Path(raw)
        if not path.is_absolute() and not path.root:
            path = PROJECT_ROOT / path
        paths.append(path)
    try:
        from src.app.core.config import settings

        paths.append(Path(settings.CHROMA_DB_PATH))
    except Exception as exc:
        _log(f"설정의 CHROMA_DB_PATH 를 읽지 못해 환경변수 기준으로 판별합니다: {exc}")
    return paths


def _resolved(path: Path) -> Path:
    return path.expanduser().resolve(strict=False)


def _norm_path(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _contains_path(parent: Path, child: Path) -> bool:
    parent_norm = _norm_path(parent)
    child_norm = _norm_path(child)
    if child_norm == parent_norm:
        return True
    trimmed = parent_norm.rstrip("\\/")
    return child_norm.startswith(trimmed + os.sep)


def _paths_overlap(left: Path, right: Path) -> bool:
    return _contains_path(left, right) or _contains_path(right, left)


def _validate_paths(
    source: TextPath, output: TextPath, *, require_output_absent: bool
) -> tuple[Path, Path]:
    source_path = _resolved(Path(source))
    output_path = _resolved(Path(output))
    operating_paths = [_resolved(path) for path in _configured_chroma_paths()]

    for operating in operating_paths:
        if _paths_overlap(source_path, operating):
            raise PathRejected(
                f"원본이 운영 경로와 겹칩니다: source={source_path} operating={operating}"
            )
    for operating in operating_paths:
        if _paths_overlap(output_path, operating):
            raise PathRejected(
                f"출력이 운영 경로와 겹칩니다: output={output_path} operating={operating}"
            )
    if _paths_overlap(output_path, source_path):
        raise PathRejected(f"출력이 원본과 겹칩니다: source={source_path} output={output_path}")

    if require_output_absent:
        if os.path.lexists(Path(output)):
            raise PathRejected(f"출력이 이미 있습니다: {output_path}")
    else:
        if not Path(output).exists() or not output_path.is_dir():
            raise PathRejected(f"검증할 출력 폴더가 없습니다: {output_path}")

    if not Path(source).exists() or not source_path.is_dir():
        raise PathRejected(f"원본 폴더가 없습니다: {source_path}")
    return source_path, output_path


def _segment_manager(client: Any) -> Any:
    for holder in (client, getattr(client, "_server", None), getattr(client, "_client", None)):
        manager = getattr(holder, "_manager", None)
        if manager is not None:
            return manager
    return None


def _open_collection(client: Any, name: str) -> Any:
    try:
        from src.rag.embeddings import get_collection

        return get_collection(client, name)
    except Exception as exc:
        _log(f"get_collection 대신 기본 조회로 엽니다: {type(exc).__name__}: {exc}")
        return client.get_collection(name=name)


def _resolve_collection_name(client: Any, requested: str | None) -> str:
    names = [str(item) for item in client.list_collections()]
    if requested:
        if requested not in names:
            raise PathRejected(f"컬렉션이 없습니다: {requested} (있는 이름: {names})")
        return requested
    if len(names) == 1:
        return names[0]
    if DEFAULT_COLLECTION in names:
        return DEFAULT_COLLECTION
    if not names:
        raise PathRejected("색인에 컬렉션이 없습니다.")
    raise PathRejected(f"컬렉션이 여러 개입니다. --collection 으로 지정하세요: {names}")


def _flush_chroma_index(client: Any) -> None:
    manager = _segment_manager(client)
    if manager is None:
        return
    from chromadb.segment.impl.vector.batch import Batch

    for instance in list(getattr(manager, "_instances", {}).values()):
        batch = getattr(instance, "_curr_batch", None)
        if batch is None:
            continue
        if getattr(batch, "add_count", 0) or getattr(batch, "delete_count", 0):
            instance._apply_batch(batch)
            instance._curr_batch = Batch()
        if getattr(instance, "_index", None) is not None:
            instance._persist()


def _fetch_page(collection: Any, offset: int, limit: int) -> dict[str, Any]:
    return collection.get(
        limit=limit,
        offset=offset,
        include=["documents", "metadatas", "embeddings"],
    )


def _iter_pages(
    collection: Any, total: int, batch_size: int
) -> Iterator[tuple[int, dict[str, Any]]]:
    offset = 0
    while offset < total:
        page = _fetch_page(collection, offset, batch_size)
        if not page["ids"]:
            break
        yield offset, page
        offset += len(page["ids"])


COSINE_RTOL = 1e-6
COSINE_ATOL = 1e-7


def _text_digest(record_id: str, document: str | None, metadata: Any) -> bytes:
    h = hashlib.sha256()
    id_bytes = record_id.encode("utf-8")
    h.update(b"id")
    h.update(len(id_bytes).to_bytes(8, "little"))
    h.update(id_bytes)
    if document is None:
        h.update(b"doc:none")
    else:
        doc_bytes = str(document).encode("utf-8")
        h.update(b"doc:str")
        h.update(len(doc_bytes).to_bytes(8, "little"))
        h.update(doc_bytes)
    if metadata is None:
        h.update(b"meta:none")
    else:
        meta_bytes = json.dumps(
            metadata, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        h.update(b"meta:json")
        h.update(len(meta_bytes).to_bytes(8, "little"))
        h.update(meta_bytes)
    return h.digest()


def _vector_digest(embedding: Any) -> bytes:
    import numpy as np

    emb_bytes = np.asarray(embedding, dtype="<f4").tobytes()
    h = hashlib.sha256()
    h.update(b"emb:float32")
    h.update(len(emb_bytes).to_bytes(8, "little"))
    h.update(emb_bytes)
    return h.digest()


def _add_to_sum(accumulator: int, digest: bytes) -> int:
    return (accumulator + int.from_bytes(digest, "big")) % _PATH_HASH_MODULUS


def _record_map(
    ids: list[str],
    documents: list[str | None],
    metadatas: list[Any],
    embeddings: Any,
    *,
    keep_vectors: bool,
) -> tuple[dict[str, bytes], dict[str, bytes], dict[str, bytes], dict[str, Any] | None]:
    import numpy as np

    embeddings_array = np.asarray(embeddings)
    content: dict[str, bytes] = {}
    texts: dict[str, bytes] = {}
    vectors_hashes: dict[str, bytes] = {}
    kept_vectors: dict[str, Any] | None = {} if keep_vectors else None
    for index, record_id in enumerate(ids):
        text_digest = _text_digest(record_id, documents[index], metadatas[index])
        vector_digest = _vector_digest(embeddings_array[index])
        texts[record_id] = text_digest
        vectors_hashes[record_id] = vector_digest
        content[record_id] = hashlib.sha256(
            b"vector-index-record:" + text_digest + vector_digest
        ).digest()
        if kept_vectors is not None:
            kept_vectors[record_id] = np.array(embeddings_array[index], dtype=np.float32, copy=True)
    return content, texts, vectors_hashes, kept_vectors


def _id_digest(record_id: str) -> bytes:
    return hashlib.sha256(b"vector-index-id:" + record_id.encode("utf-8")).digest()


def _batch_digest(record_digests: dict[str, bytes]) -> str:
    ordered = sorted(record_digests.values())
    return hashlib.sha256(b"".join(ordered)).hexdigest()


def _combined_digest(text_sum: int, vector_sum: int) -> str:
    payload = text_sum.to_bytes(32, "big") + vector_sum.to_bytes(32, "big")
    return hashlib.sha256(payload).hexdigest()


def _compare_and_sample(
    source_collection: Any,
    output_collection: Any,
    *,
    source_total: int,
    output_total: int,
    batch_size: int,
    query_count: int,
    seed: int,
    space: str,
) -> tuple[dict[str, Any], list[Any], list[str], int | None]:
    import numpy as np

    reservoir_rng = random.Random(seed)  # noqa: S311  # nosec B311 - 고정 시드 표본 추출
    samples: list[Any] = []
    sample_ids: list[str] = []
    source_seen = 0
    output_seen = 0
    source_id_sum = 0
    output_id_sum = 0
    source_text_sum = 0
    output_text_sum = 0
    source_vector_sum = 0
    output_vector_sum = 0
    batches_compared = 0
    semantic_mismatched_batches = 0
    exact_mismatched_batches = 0
    vectors_close_all = True
    mismatch_samples: list[str] = []
    dims: int | None = None
    keep_vectors = space == "cosine"

    source_iter = iter(_iter_pages(source_collection, source_total, batch_size))
    output_iter = iter(_iter_pages(output_collection, output_total, batch_size))
    while True:
        source_item = next(source_iter, None)
        output_item = next(output_iter, None)
        if source_item is None and output_item is None:
            break
        batches_compared += 1
        source_page = source_item[1] if source_item is not None else None
        output_page = output_item[1] if output_item is not None else None
        source_content: dict[str, bytes] = {}
        output_content: dict[str, bytes] = {}
        source_text: dict[str, bytes] = {}
        output_text: dict[str, bytes] = {}
        source_vectors: dict[str, bytes] = {}
        output_vectors: dict[str, bytes] = {}
        source_kept: dict[str, Any] | None = None
        output_kept: dict[str, Any] | None = None
        if source_page is not None:
            source_embeddings = np.asarray(source_page["embeddings"])
            if source_embeddings.ndim == 2 and source_embeddings.shape[1] > 0:
                dims = int(source_embeddings.shape[1])
            (source_content, source_text, source_vectors, source_kept) = _record_map(
                source_page["ids"],
                source_page["documents"],
                source_page["metadatas"],
                source_embeddings,
                keep_vectors=keep_vectors,
            )
            for index, record_id in enumerate(source_page["ids"]):
                source_seen += 1
                source_id_sum = _add_to_sum(source_id_sum, _id_digest(record_id))
                source_text_sum = _add_to_sum(source_text_sum, source_text[record_id])
                source_vector_sum = _add_to_sum(source_vector_sum, source_vectors[record_id])
                vector = np.array(source_embeddings[index], dtype=np.float32, copy=True)
                if len(samples) < query_count:
                    samples.append(vector)
                    sample_ids.append(record_id)
                elif query_count > 0:
                    chosen = reservoir_rng.randrange(source_seen)
                    if chosen < query_count:
                        samples[chosen] = vector
                        sample_ids[chosen] = record_id
        if output_page is not None:
            output_embeddings = np.asarray(output_page["embeddings"])
            (output_content, output_text, output_vectors, output_kept) = _record_map(
                output_page["ids"],
                output_page["documents"],
                output_page["metadatas"],
                output_embeddings,
                keep_vectors=keep_vectors,
            )
            for record_id in output_page["ids"]:
                output_seen += 1
                output_id_sum = _add_to_sum(output_id_sum, _id_digest(record_id))
                output_text_sum = _add_to_sum(output_text_sum, output_text[record_id])
                output_vector_sum = _add_to_sum(output_vector_sum, output_vectors[record_id])

        batch_bad_ids: set[str] = set()
        keys_equal = source_page is not None and output_page is not None
        keys_equal = keys_equal and set(source_content) == set(output_content)
        exact_equal = keys_equal and _batch_digest(source_content) == _batch_digest(output_content)
        text_equal = keys_equal and _batch_digest(source_text) == _batch_digest(output_text)
        vectors_ok = keys_equal
        if source_page is None or output_page is None or not keys_equal:
            if source_content or output_content:
                batch_bad_ids.update(set(source_content) ^ set(output_content))
                for record_id in set(source_content) & set(output_content):
                    if source_content[record_id] != output_content[record_id]:
                        batch_bad_ids.add(record_id)
        elif keep_vectors:
            common_ids = sorted(set(source_content) & set(output_content))
            for record_id in common_ids:
                if source_text[record_id] != output_text[record_id]:
                    batch_bad_ids.add(record_id)
            if len(common_ids) != len(source_content) or len(common_ids) != len(output_content):
                vectors_ok = False
            if common_ids:
                source_stack = np.stack([source_kept[record_id] for record_id in common_ids])
                output_stack = np.stack([output_kept[record_id] for record_id in common_ids])
                close = np.all(
                    np.isclose(
                        source_stack,
                        output_stack,
                        rtol=COSINE_RTOL,
                        atol=COSINE_ATOL,
                    ),
                    axis=1,
                )
                for index in np.flatnonzero(~close):
                    vectors_ok = False
                    batch_bad_ids.add(common_ids[int(index)])
        else:
            for record_id in set(source_content) & set(output_content):
                if source_content[record_id] != output_content[record_id]:
                    batch_bad_ids.add(record_id)
        if not exact_equal:
            exact_mismatched_batches += 1
        if keep_vectors:
            batch_semantic_match = text_equal and vectors_ok and keys_equal
            if not (keys_equal and vectors_ok):
                vectors_close_all = False
        else:
            batch_semantic_match = exact_equal
        if not batch_semantic_match:
            semantic_mismatched_batches += 1
            if batch_bad_ids:
                for record_id in sorted(batch_bad_ids):
                    if record_id not in mismatch_samples and len(mismatch_samples) < 5:
                        mismatch_samples.append(record_id)
        _log(
            f"compare batch={batches_compared} source_rows={source_seen}/{source_total} "
            f"output_rows={output_seen}/{output_total}"
        )

    base_ok = (
        source_total == output_total
        and source_seen == output_seen
        and source_id_sum == output_id_sum
    )
    id_set_match = base_ok
    text_match = base_ok and source_text_sum == output_text_sum
    vectors_exact_match = base_ok and source_vector_sum == output_vector_sum
    if keep_vectors:
        vectors_close_match = base_ok and vectors_close_all
        content_match = text_match and vectors_close_match
    else:
        vectors_close_match = vectors_exact_match
        content_match = text_match and vectors_exact_match
    data_match = {
        "id_set_match": id_set_match,
        "content_match": content_match,
        "text_match": text_match,
        "vectors_exact_match": vectors_exact_match,
        "vectors_close_match": vectors_close_match,
        "vector_tolerance": ({"rtol": COSINE_RTOL, "atol": COSINE_ATOL} if keep_vectors else None),
        "batch_count": batches_compared,
        "batch_mismatch_count": semantic_mismatched_batches,
        "batch_exact_mismatch_count": exact_mismatched_batches,
        "batch_hashes_match": semantic_mismatched_batches == 0 and base_ok,
        "source_id_set_digest": f"{source_id_sum:064x}",
        "output_id_set_digest": f"{output_id_sum:064x}",
        "source_content_digest": _combined_digest(source_text_sum, source_vector_sum),
        "output_content_digest": _combined_digest(output_text_sum, output_vector_sum),
        "mismatch_samples": mismatch_samples,
    }
    return data_match, samples, sample_ids, dims


def _collection_space(metadata: Any, configuration: Any) -> str:
    if isinstance(metadata, dict) and metadata.get("hnsw:space"):
        return str(metadata["hnsw:space"])
    if isinstance(configuration, dict):
        hnsw = configuration.get("hnsw_configuration")
        if isinstance(hnsw, dict) and hnsw.get("space"):
            return str(hnsw["space"])
    return "l2"


def _vector_segment_id(chroma_path: Path, collection_name: str) -> str | None:
    sqlite_path = chroma_path / "chroma.sqlite3"
    if not sqlite_path.exists():
        return None
    uri = sqlite_path.resolve().as_uri() + "?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True)
        try:
            row = connection.execute(
                "SELECT s.id FROM segments AS s "
                "JOIN collections AS c ON s.collection = c.id "
                "WHERE c.name = ? AND s.scope = 'VECTOR' ORDER BY s.id LIMIT 1",
                (collection_name,),
            ).fetchone()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        _log(f"벡터 세그먼트 조회 실패: {exc}")
        return None
    return str(row[0]) if row else None


def _disk_hnsw_element_count(
    chroma_path: Path, segment_id: str | None, space: str, dim_hint: int | None
) -> int | None:
    if not segment_id:
        return 0
    folder = chroma_path / segment_id
    if not (folder / "header.bin").exists():
        return 0
    metadata_file = folder / "index_metadata.pickle"
    dimensions = dim_hint
    total_added = 0
    if metadata_file.exists():
        with metadata_file.open("rb") as handle:
            persist_data = pickle.load(handle)  # noqa: S301  # nosec B301 - 로컬 인덱스 메타데이터
        dimensions = int(getattr(persist_data, "dimensionality", dimensions or 0)) or dimensions
        total_added = int(getattr(persist_data, "total_elements_added", 0) or 0)
    if not dimensions:
        return None
    try:
        import hnswlib

        index = hnswlib.Index(space=space, dim=int(dimensions))
        try:
            index.load_index(
                str(folder),
                max_elements=max(1024, total_added * 2 + 16),
                is_persistent_index=True,
            )
            return int(index.element_count)
        finally:
            index.close_file_handles()
    except Exception as exc:
        _log(f"hnsw 원소 수 확인 실패 ({chroma_path}): {exc}")
        return None


def _hnsw_element_count(
    client: Any, chroma_path: Path, collection_name: str, space: str, dim_hint: int | None
) -> int | None:
    manager = _segment_manager(client)
    segment_id = _vector_segment_id(chroma_path, collection_name)
    if manager is not None and segment_id:
        for key, instance in getattr(manager, "_instances", {}).items():
            if str(key) != segment_id and str(getattr(instance, "id", "")) != segment_id:
                continue
            index = getattr(instance, "_index", None)
            if index is not None:
                return int(index.element_count)
    return _disk_hnsw_element_count(chroma_path, segment_id, space, dim_hint)


def _make_queries(samples: list[Any], seed: int) -> Any:
    import numpy as np

    rng = np.random.default_rng(seed)
    queries = []
    for sample in samples:
        vector = np.asarray(sample, dtype=np.float64)
        norm = float(np.linalg.norm(vector))
        scale = (NOISE_RATIO * (norm if norm > 0 else 1.0)) / math.sqrt(max(len(vector), 1))
        noise = rng.normal(0.0, scale, size=len(vector))
        queries.append((vector + noise).astype(np.float32))
    return np.asarray(queries, dtype=np.float32)


def _exact_top_k(
    collection: Any,
    queries: Any,
    *,
    total: int,
    batch_size: int,
    top_k: int,
    space: str,
) -> list[list[str]]:
    import numpy as np

    nx = int(queries.shape[0])
    k = min(top_k, total)
    best_scores = np.empty((nx, 0), dtype=np.float64)
    best_ids = np.empty((nx, 0), dtype=object)
    for offset, page in _iter_pages(collection, total, batch_size):
        embeddings = np.asarray(page["embeddings"], dtype=np.float64)
        q = np.asarray(queries, dtype=np.float64)
        if space == "cosine":
            q_norm = np.linalg.norm(q, axis=1, keepdims=True)
            v_norm = np.linalg.norm(embeddings, axis=1, keepdims=True)
            qn = q / np.where(q_norm == 0.0, 1.0, q_norm)
            vn = embeddings / np.where(v_norm == 0.0, 1.0, v_norm)
            scores = qn @ vn.T
        elif space == "ip":
            scores = q @ embeddings.T
        else:
            norms_sq = np.einsum("ij,ij->i", embeddings, embeddings)
            scores = 2.0 * (q @ embeddings.T) - norms_sq[None, :]
        take = min(k, embeddings.shape[0])
        if take <= 0:
            continue
        if embeddings.shape[0] > take:
            candidate_idx = np.argpartition(scores, -take, axis=1)[:, -take:]
        else:
            candidate_idx = np.tile(np.arange(embeddings.shape[0]), (nx, 1))
        candidate_scores = np.take_along_axis(scores, candidate_idx, axis=1)
        ids_array = np.asarray(page["ids"], dtype=object)
        candidate_ids = ids_array[candidate_idx]
        combined_scores = np.concatenate([best_scores, candidate_scores], axis=1)
        combined_ids = np.concatenate([best_ids, candidate_ids], axis=1)
        order = np.argsort(-combined_scores, axis=1)[:, :k]
        best_scores = np.take_along_axis(combined_scores, order, axis=1)
        best_ids = np.take_along_axis(combined_ids, order, axis=1)
        _log(f"exact batch offset={offset} rows={len(page['ids'])}/{total}")
    return [[str(item) for item in row if item is not None] for row in best_ids.tolist()]


def _query_top_k(collection: Any, queries: Any, n_results: int) -> list[list[str]]:
    if n_results <= 0:
        return [[] for _ in range(int(queries.shape[0]))]
    result = collection.query(
        query_embeddings=queries,
        n_results=n_results,
        include=[],
    )
    return [[str(item) for item in row] for row in result["ids"]]


def _recall_drop_exceeds(source_recall: float, output_recall: float, threshold_pp: float) -> bool:
    return (source_recall - output_recall) * 100.0 > threshold_pp + 1e-12


def _evaluate_queries(
    source_collection: Any,
    output_collection: Any,
    *,
    samples: list[Any],
    source_total: int,
    output_total: int,
    batch_size: int,
    top_k: int,
    seed: int,
    space: str,
) -> dict[str, Any]:
    query_count = len(samples)
    if query_count == 0 or source_total == 0:
        return {
            "sample_count": query_count,
            "top_k": top_k,
            "seed": seed,
            "space": space,
            "source_recall": 1.0,
            "output_recall": 1.0,
            "recall_drop_pp": 0.0,
            "recall_drop_limit_pp": RECALL_DROP_LIMIT_PP,
            "top1_match_rate": 1.0,
            "topk_overlap_rate": 1.0,
            "topk_exact_match_rate": 1.0,
        }
    queries = _make_queries(samples, seed)
    exact_ids = _exact_top_k(
        source_collection,
        queries,
        total=source_total,
        batch_size=batch_size,
        top_k=top_k,
        space=space,
    )
    source_ids = _query_top_k(source_collection, queries, min(top_k, source_total))
    output_ids = _query_top_k(output_collection, queries, min(top_k, output_total))
    _log(f"queries sample={query_count} top_k={top_k} seed={seed} space={space}")

    source_recall_total = 0.0
    output_recall_total = 0.0
    top1_matches = 0
    overlap_total = 0.0
    exact_match_total = 0.0
    for index in range(query_count):
        exact_set = set(exact_ids[index])
        source_row = source_ids[index] if index < len(source_ids) else []
        output_row = output_ids[index] if index < len(output_ids) else []
        if exact_set:
            source_recall_total += len(exact_set & set(source_row)) / len(exact_set)
            output_recall_total += len(exact_set & set(output_row)) / len(exact_set)
        else:
            source_recall_total += 0.0
            output_recall_total += 0.0
        if source_row and output_row and source_row[0] == output_row[0]:
            top1_matches += 1
        denominator = max(len(source_row), len(output_row), 1)
        overlap_total += len(set(source_row) & set(output_row)) / denominator
        if set(source_row) == set(output_row):
            exact_match_total += 1
    source_recall = source_recall_total / query_count
    output_recall = output_recall_total / query_count
    drop_pp = (source_recall - output_recall) * 100.0
    return {
        "sample_count": query_count,
        "top_k": top_k,
        "seed": seed,
        "space": space,
        "source_recall": source_recall,
        "output_recall": output_recall,
        "recall_drop_pp": drop_pp,
        "recall_drop_limit_pp": RECALL_DROP_LIMIT_PP,
        "top1_match_rate": top1_matches / query_count,
        "topk_overlap_rate": overlap_total / query_count,
        "topk_exact_match_rate": exact_match_total / query_count,
    }


def _verify_collections(
    source_collection: Any,
    output_collection: Any,
    *,
    source_client: Any,
    output_client: Any,
    source_path: Path,
    output_path: Path,
    collection_name: str,
    batch_size: int,
    query_count: int,
    top_k: int,
    seed: int,
) -> dict[str, Any]:
    source_total = int(source_collection.count())
    output_total = int(output_collection.count())
    source_metadata = copy.deepcopy(source_collection.metadata)
    output_metadata = copy.deepcopy(output_collection.metadata)
    source_configuration = copy.deepcopy(source_collection.configuration_json)
    output_configuration = copy.deepcopy(output_collection.configuration_json)
    metadata_match = source_metadata == output_metadata
    configuration_match = source_configuration == output_configuration
    space = _collection_space(source_metadata, source_configuration)

    data_match, samples, _sample_ids, dims = _compare_and_sample(
        source_collection,
        output_collection,
        source_total=source_total,
        output_total=output_total,
        batch_size=batch_size,
        query_count=query_count,
        seed=seed,
        space=space,
    )
    source_hnsw = _hnsw_element_count(source_client, source_path, collection_name, space, dims)
    output_hnsw = _hnsw_element_count(output_client, output_path, collection_name, space, dims)
    queries = _evaluate_queries(
        source_collection,
        output_collection,
        samples=samples,
        source_total=source_total,
        output_total=output_total,
        batch_size=batch_size,
        top_k=top_k,
        seed=seed,
        space=space,
    )

    failures: list[str] = []
    if source_total != output_total:
        failures.append(
            f"count_mismatch: source_documents={source_total} output_documents={output_total}"
        )
    if not data_match["id_set_match"]:
        failures.append("id_set_mismatch: 문서 id 집합이 다릅니다")
    if not data_match["content_match"]:
        failures.append("content_mismatch: 문서 본문, 메타데이터 또는 벡터가 다릅니다")
    if not metadata_match:
        failures.append("collection_metadata_mismatch: 컬렉션 메타데이터가 다릅니다")
    if not configuration_match:
        failures.append("collection_configuration_mismatch: 컬렉션 HNSW 설정이 다릅니다")
    if output_hnsw != output_total:
        failures.append(
            f"hnsw_element_count_mismatch: output_hnsw_elements={output_hnsw} "
            f"output_documents={output_total}"
        )
    recall_drop_pp = float(queries["recall_drop_pp"])
    if _recall_drop_exceeds(
        float(queries["source_recall"]), float(queries["output_recall"]), RECALL_DROP_LIMIT_PP
    ):
        failures.append(
            f"recall_drop: source_recall={queries['source_recall']:.4f} "
            f"output_recall={queries['output_recall']:.4f} drop_pp={recall_drop_pp:.4f} "
            f"limit_pp={RECALL_DROP_LIMIT_PP}"
        )

    return {
        "schema": "vector_index_compaction_v1",
        "passed": not failures,
        "failures": failures,
        "source": str(source_path),
        "output": str(output_path),
        "collection": collection_name,
        "counts": {
            "source_documents": source_total,
            "output_documents": output_total,
            "source_hnsw_elements": source_hnsw,
            "output_hnsw_elements": output_hnsw,
        },
        "collection_settings": {
            "metadata_match": metadata_match,
            "configuration_match": configuration_match,
            "source_metadata": source_metadata,
            "output_metadata": output_metadata,
            "source_configuration": source_configuration,
            "output_configuration": output_configuration,
        },
        "data_match": data_match,
        "queries": queries,
    }


def _validate_options(batch_size: int, query_count: int, top_k: int) -> None:
    if batch_size <= 0:
        raise PathRejected("--batch-size 는 1 이상이어야 합니다.")
    if query_count < 0:
        raise PathRejected("--query-count 는 0 이상이어야 합니다.")
    if top_k <= 0:
        raise PathRejected("--top-k 는 1 이상이어야 합니다.")


def verify_indexes(
    source: TextPath,
    output: TextPath,
    *,
    collection_name: str | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    query_count: int = DEFAULT_QUERY_COUNT,
    top_k: int = DEFAULT_TOP_K,
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    _validate_options(batch_size, query_count, top_k)
    source_path, output_path = _validate_paths(source, output, require_output_absent=False)
    import chromadb

    source_client = chromadb.PersistentClient(path=str(source_path))
    output_client = chromadb.PersistentClient(path=str(output_path))
    name = _resolve_collection_name(source_client, collection_name)
    source_collection = _open_collection(source_client, name)
    output_collection = _open_collection(output_client, name)
    return _verify_collections(
        source_collection,
        output_collection,
        source_client=source_client,
        output_client=output_client,
        source_path=source_path,
        output_path=output_path,
        collection_name=name,
        batch_size=batch_size,
        query_count=query_count,
        top_k=top_k,
        seed=seed,
    )


def compact_index(
    source: TextPath,
    output: TextPath,
    *,
    collection_name: str | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    query_count: int = DEFAULT_QUERY_COUNT,
    top_k: int = DEFAULT_TOP_K,
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    _validate_options(batch_size, query_count, top_k)
    source_path, output_path = _validate_paths(source, output, require_output_absent=True)
    import chromadb
    from chromadb.api.configuration import CollectionConfigurationInternal

    output_path.mkdir(parents=True, exist_ok=False)
    source_client = chromadb.PersistentClient(path=str(source_path))
    output_client = chromadb.PersistentClient(path=str(output_path))
    name = _resolve_collection_name(source_client, collection_name)
    source_collection = _open_collection(source_client, name)
    source_metadata = copy.deepcopy(source_collection.metadata)
    source_configuration = copy.deepcopy(source_collection.configuration_json)

    configuration = None
    if source_configuration is not None:
        configuration = CollectionConfigurationInternal.from_json(source_configuration)
    output_client.create_collection(
        name=name,
        metadata=source_metadata,
        configuration=configuration,
    )
    output_collection = _open_collection(output_client, name)

    total = int(source_collection.count())
    offset = 0
    written = 0
    batches = 0
    while offset < total:
        page = _fetch_page(source_collection, offset, batch_size)
        ids = list(page["ids"])
        if not ids:
            break
        output_collection.add(
            ids=ids,
            embeddings=page["embeddings"],
            documents=page["documents"],
            metadatas=page["metadatas"],
        )
        offset += len(ids)
        written += len(ids)
        batches += 1
        _log(f"copy batch={batches} rows={written}/{total} offset={offset}")
    _flush_chroma_index(output_client)

    report = _verify_collections(
        source_collection,
        output_collection,
        source_client=source_client,
        output_client=output_client,
        source_path=source_path,
        output_path=output_path,
        collection_name=name,
        batch_size=batch_size,
        query_count=query_count,
        top_k=top_k,
        seed=seed,
    )
    report["copy"] = {
        "batch_size": batch_size,
        "batches_written": batches,
        "records_written": written,
    }
    return report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "ChromaDB 벡터 색인 복사본에서 삭제된 자리를 제거한 새 색인을 만들고 "
            "원본과 비교 검증합니다. 운영 경로는 원본으로도 출력으로도 거부합니다."
        )
    )
    parser.add_argument("--source", required=True, help="원본 색인 폴더 (운영 경로 금지)")
    parser.add_argument(
        "--output", required=True, help="새 색인 폴더 또는 --verify-only 시 검증 대상"
    )
    parser.add_argument("--report", help="검증 JSON 보고서를 저장할 경로")
    parser.add_argument(
        "--collection", help="컬렉션 이름. 생략 시 하나 또는 bidding_kb 를 고릅니다."
    )
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument(
        "--query-count",
        "--sample-queries",
        dest="query_count",
        type=int,
        default=DEFAULT_QUERY_COUNT,
    )
    parser.add_argument("--top-k", "--k", dest="top_k", type=int, default=DEFAULT_TOP_K)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="새로 복사하지 않고 이미 있는 출력 색인을 원본과 비교 검증합니다.",
    )
    return parser


def _write_report(report: dict[str, Any], report_path: str | None) -> None:
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if report_path:
        path = Path(report_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload + "\n", encoding="utf-8")
    print(payload)


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception as exc:
        _log(f"출력 인코딩 설정 실패: {exc}")
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.verify_only:
            report = verify_indexes(
                args.source,
                args.output,
                collection_name=args.collection,
                batch_size=args.batch_size,
                query_count=args.query_count,
                top_k=args.top_k,
                seed=args.seed,
            )
        else:
            report = compact_index(
                args.source,
                args.output,
                collection_name=args.collection,
                batch_size=args.batch_size,
                query_count=args.query_count,
                top_k=args.top_k,
                seed=args.seed,
            )
    except PathRejected as exc:
        _log(f"거부: {exc}")
        return 2
    except Exception as exc:
        _log(f"실패: {type(exc).__name__}: {exc}")
        return 1
    _write_report(report, args.report)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
