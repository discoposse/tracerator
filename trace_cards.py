#!/usr/bin/env python3
"""Portable metadata cards for built-in and generated Tracerator traces."""

from __future__ import annotations

from array import array
from collections import Counter
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import struct
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from trace_profile import (
    INPUT_BINS,
    _histogram,
    _peak_per_second,
    _requests_per_minute,
    build_profile,
    percentile,
)
from trace_sources import (
    TraceSource,
    blocks_for_length,
    discover_trace_sources,
    iter_source_records,
)

SCHEMA_VERSION = "tracerator.trace_card.v2"
SAMPLE_LIMIT = 2_000
PROFILE_DIR = Path(__file__).resolve().parent / "site" / "data" / "traces"
KNOWN_REQUEST_COUNTS = {
    "conversation": 12_031,
    "toolagent": 23_608,
    "synthetic": 3_993,
    "ragpulse": 7_106,
    "sageserve-code": 8_819,
    "sageserve-conversation": 19_366,
}
ISL_BINS = [
    ("<=1K", 1, 1024),
    ("1-2K", 1025, 2048),
    ("2-4K", 2049, 4096),
    ("4-8K", 4097, 8192),
    ("8-16K", 8193, 16384),
    ("16-32K", 16385, 32768),
    ("32-64K", 32769, 65536),
    ("64-128K", 65537, 131072),
    (">128K", 131073, 10**12),
]
def _number(value: Any, fallback: float = 0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _percentile(values: Iterable[Any], quantile: float) -> int:
    ordered = sorted(int(_number(value)) for value in values)
    if not ordered:
        return 0
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * quantile))))
    return ordered[index]


def _isl_distribution(records: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    counts = Counter()
    for record in records:
        length = max(1, int(_number(record.get("input_length"), 1)))
        for name, low, high in ISL_BINS:
            if low <= length <= high:
                counts[name] += 1
                break
    total = max(1, len(records))
    return {
        name: {"count": counts[name], "share": round(counts[name] / total, 6)}
        for name, _low, _high in ISL_BINS
    }


def _normalize_distribution(value: Any) -> Dict[str, Dict[str, Any]]:
    if not isinstance(value, dict):
        return {}
    result: Dict[str, Dict[str, Any]] = {}
    for name, _low, _high in ISL_BINS:
        bucket = value.get(name, {})
        if isinstance(bucket, dict):
            result[name] = {
                "count": int(_number(bucket.get("count"))),
                "share": round(_number(bucket.get("share")), 6),
            }
        else:
            result[name] = {"count": 0, "share": round(_number(bucket), 6)}
    return result


def _record_stats(
    records: List[Dict[str, Any]],
    manifest: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    manifest = manifest or {}
    timestamps = [int(_number(record.get("timestamp"))) for record in records]
    inputs = [int(_number(record.get("input_length"))) for record in records]
    outputs = [int(_number(record.get("output_length"))) for record in records]
    duration_ms = max(timestamps) - min(timestamps) if timestamps else 0
    seen = set()
    reused = 0
    total_blocks = 0
    for record in records:
        hashes = record.get("hash_ids")
        if not isinstance(hashes, list):
            continue
        total_blocks += len(hashes)
        for block_id in hashes:
            if block_id in seen:
                reused += 1
            else:
                seen.add(block_id)
    measured_hit = reused / total_blocks if total_blocks else 0
    distribution = _normalize_distribution(manifest.get("isl_distribution"))
    if not distribution:
        distribution = _isl_distribution(records)
    request_count = int(_number(manifest.get("n_requests"), len(records)))
    return {
        "request_count": request_count,
        "sample_count": len(records),
        "duration_ms": int(_number(manifest.get("duration_ms"), duration_ms)),
        "avg_rps": round(
            _number(
                manifest.get("avg_rps"),
                len(records) / (duration_ms / 1000) if duration_ms > 0 else 0,
            ),
            2,
        ),
        "max_concurrency": int(
            _number(
                manifest.get("max_concurrency"),
                max(Counter(timestamps).values()) if timestamps else 0,
            )
        ),
        "median_input": int(_number(manifest.get("median_input"), _percentile(inputs, 0.5))),
        "p95_input": int(_number(manifest.get("p95_input"), _percentile(inputs, 0.95))),
        "median_output": int(_number(manifest.get("median_output"), _percentile(outputs, 0.5))),
        "cache_hit_ratio": round(
            _number(
                manifest.get("approx_cache_hit_ratio", manifest.get("reused_token_fraction")),
                measured_hit,
            ),
            4,
        ),
        "unique_blocks": int(_number(manifest.get("unique_block_ids"), len(seen))),
        "isl_distribution": distribution,
    }


def _traits(family: str, description: str, stats: Dict[str, Any], available: bool) -> List[str]:
    text = f"{family} {description}".lower()
    traits: List[str] = []
    if not available:
        traits.append("REFERENCE")
    if re.search(r"\b(agent|agentic|code|tool-use|tool agent|toolagent)\b", text):
        traits.append("AGENTIC")
    elif "rag" in text:
        traits.append("RETRIEVAL")
    elif "conversation" in text or "chat" in text:
        traits.append("DIALOGUE")
    else:
        traits.append("MIXED")
    p95 = int(_number(stats.get("p95_input")))
    if p95 >= 32_768:
        traits.append("LONG TAIL")
    elif p95 >= 8_192:
        traits.append("LONG CONTEXT")
    else:
        traits.append("COMPACT")
    hit = _number(stats.get("cache_hit_ratio"))
    if hit >= 0.5:
        traits.append("HIGH REUSE")
    elif hit >= 0.15:
        traits.append("PREFIX REUSE")
    if int(_number(stats.get("max_concurrency"))) >= 16:
        traits.append("BURSTY")
    return traits[:4]


def load_saved_profile(trace_id: str) -> Optional[Dict[str, Any]]:
    path = PROFILE_DIR / trace_id / "profile.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _charts_from_profile(profile: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not profile or not profile.get("rpm"):
        return None
    histogram = profile.get("input_histogram") or []
    return {
        "rpm": profile.get("rpm") or [],
        "input_shares": [round(_number(bucket.get("share")), 6) for bucket in histogram],
        "input_labels": [bucket.get("label") for bucket in histogram],
        "duration_min": int(_number(profile.get("duration_min"))),
    }


def _stats_from_profile(profile: Dict[str, Any], manifest: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    manifest = manifest or {}
    return {
        "request_count": int(_number(manifest.get("n_requests"), profile.get("request_count"))),
        "sample_count": int(_number(profile.get("request_count"))),
        "duration_ms": int(_number(manifest.get("duration_ms"), profile.get("duration_ms"))),
        "avg_rps": round(_number(manifest.get("avg_rps"), profile.get("avg_rps")), 2),
        "max_concurrency": int(_number(manifest.get("max_concurrency"), profile.get("peak_per_second"))),
        "median_input": int(_number(manifest.get("median_input"), profile.get("median_input"))),
        "p95_input": int(_number(manifest.get("p95_input"), profile.get("p99_input"))),
        "median_output": int(_number(manifest.get("median_output"), profile.get("median_output"))),
        "cache_hit_ratio": round(_number(profile.get("blocks_reused")), 4),
        "blocks_reused": round(_number(profile.get("blocks_reused")), 4),
        "unique_blocks": int(_number(profile.get("unique_blocks"))),
        "peak_per_second": int(_number(profile.get("peak_per_second"))),
        "duration_min": int(_number(profile.get("duration_min"))),
        "request_count_is_sample": False,
    }


def _source_line(label: Optional[str], license_name: Optional[str]) -> str:
    text = label or "Tracerator"
    if license_name:
        return f"{text}, {license_name}"
    return text


def _build_card(
    *,
    card_id: str,
    title: str,
    family: str,
    description: str,
    stats: Dict[str, Any],
    available: bool,
    status: str,
    provenance: Dict[str, Any],
    cache_fidelity: str,
    category: Optional[str] = None,
    charts: Optional[Dict[str, Any]] = None,
    footer: Optional[str] = None,
    reference: bool = False,
    reference_note: Optional[str] = None,
    trace_url: Optional[str] = None,
    run_url: Optional[str] = None,
) -> Dict[str, Any]:
    distribution = stats.pop("isl_distribution", {})
    return {
        "artifact_type": "trace_card",
        "schema_version": SCHEMA_VERSION,
        "id": card_id,
        "title": title,
        "family": family,
        "description": description,
        "category": category,
        "source_line": _source_line(provenance.get("label"), provenance.get("license")),
        "availability": {
            "available": available,
            "status": status,
            "cache_fidelity": cache_fidelity,
            "reference": reference,
        },
        "provenance": provenance,
        "stats": stats,
        "distribution": distribution,
        "charts": charts,
        "footer": footer,
        "reference_note": reference_note,
        "traits": _traits(f"{family} {title}", description, stats, available),
        "links": {
            "trace": trace_url,
            "run": run_url,
            "original": provenance.get("url"),
        },
    }


# Bump when the card JSON shape changes without a source-file change.
CACHE_BUILDER_VERSION = 1
_MEMO: Optional[tuple] = None
_BUILD_LOCK = threading.Lock()
_FRESH_HASH = 10_000_000_000


def trace_card_cache_path() -> Path:
    env = (os.environ.get("TRACERATOR_TRACE_CARD_CACHE") or "").strip()
    if env:
        return Path(env).expanduser()
    return Path(__file__).resolve().parent / "artifacts" / "cache" / "builtin-trace-cards.json"


def _file_tag(path: Path) -> str:
    try:
        if not path.is_file():
            return "missing"
        stat = path.stat()
    except OSError:
        return "missing"
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def source_fingerprint(sources: Optional[List[TraceSource]] = None) -> str:
    """Changes when a trace file, saved profile, or card builder changes."""
    sources = list(sources) if sources is not None else discover_trace_sources()
    parts = [str(CACHE_BUILDER_VERSION), SCHEMA_VERSION]
    for path in (
        Path(__file__).resolve(),
        Path(trace_profile_path()),
        Path(trace_sources_path()),
    ):
        parts.append(f"code:{path.name}:{_file_tag(path)}")
    for source in sources:
        parts.append(
            "|".join((
                source.id,
                source.mode,
                source.status,
                "1" if source.available else "0",
                str(source.path),
                _file_tag(source.path),
                _file_tag(PROFILE_DIR / source.id / "profile.json"),
            ))
        )
    parts.append(f"wall-clock-win:{_file_tag(PROFILE_DIR / 'wall-clock-win' / 'profile.json')}")
    parts.append(f"wall-clock-win-trace:{_file_tag(PROFILE_DIR / 'wall-clock-win' / 'trace.jsonl')}")
    digest = hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()
    return digest


def trace_profile_path() -> Path:
    return Path(__file__).resolve().parent / "trace_profile.py"


def trace_sources_path() -> Path:
    return Path(__file__).resolve().parent / "trace_sources.py"


def _pack_hashes(hashes: List[int]) -> bytes:
    try:
        return b"I" + struct.pack(f"<{len(hashes)}q", *hashes)
    except struct.error:
        return b"J" + json.dumps(hashes).encode("utf-8")


def _unpack_hashes(blob: bytes) -> List[int]:
    if not blob:
        return []
    kind = blob[:1]
    payload = blob[1:]
    if kind == b"J":
        return [int(value) for value in json.loads(payload.decode("utf-8"))]
    count = len(payload) // 8
    if count == 0:
        return []
    return list(struct.unpack(f"<{count}q", payload))


def profile_from_record_iter(records: Iterable[Dict[str, Any]], *, trace_id: str) -> Dict[str, Any]:
    """Card profile with the same stats as ``build_profile``, without holding every record.

    Records are the loader shape: unsorted and not yet padded to a full block list.
    Hash lists are spilled to a small SQLite file, scanned in the same order as
    ``load_source_records`` + ``build_profile``, then discarded.
    """
    timestamps = array("q")
    inputs = array("q")
    outputs = array("q")
    seen = set()
    reused = 0
    total_blocks = 0
    fresh = _FRESH_HASH
    with tempfile.TemporaryDirectory(prefix="tracerator-cards-") as tmp:
        db_path = Path(tmp) / "order.sqlite"
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")
            conn.execute("PRAGMA temp_store=FILE")
            conn.execute("PRAGMA cache_size=-2048")
            conn.execute("PRAGMA mmap_size=0")
            conn.execute(
                "CREATE TABLE rec (seq INTEGER PRIMARY KEY, ts INTEGER, ilen INTEGER, olen INTEGER, hashes BLOB)"
            )
            batch: List[tuple] = []
            for seq, row in enumerate(records):
                raw_hashes = row.get("hash_ids") or []
                hashes = [int(value) for value in raw_hashes]
                batch.append((
                    seq,
                    int(row.get("timestamp", 0)),
                    int(row.get("input_length", 0)),
                    int(row.get("output_length", 1)),
                    _pack_hashes(hashes),
                ))
                if len(batch) >= 1000:
                    conn.executemany("INSERT INTO rec VALUES (?,?,?,?,?)", batch)
                    batch.clear()
            if batch:
                conn.executemany("INSERT INTO rec VALUES (?,?,?,?,?)", batch)
            conn.execute("CREATE INDEX idx_rec_order ON rec(ts, ilen, seq)")
            conn.commit()
            cursor = conn.execute("SELECT ts, ilen, olen, hashes FROM rec ORDER BY ts, ilen, seq")
            for ts, ilen, olen, blob in cursor:
                input_length = max(1, int(ilen))
                output_length = max(1, int(olen))
                needed = blocks_for_length(input_length)
                hashes = _unpack_hashes(blob)
                if len(hashes) > needed:
                    hashes = hashes[:needed]
                missing = needed - len(hashes)
                if missing > 0:
                    hashes.extend(range(fresh, fresh + missing))
                    fresh += missing
                for block_id in hashes:
                    total_blocks += 1
                    if block_id in seen:
                        reused += 1
                    else:
                        seen.add(block_id)
                timestamps.append(int(ts))
                inputs.append(input_length)
                outputs.append(output_length)
        finally:
            conn.close()
    unique_blocks = len(seen)
    del seen
    request_count = len(timestamps)
    duration_ms = (max(timestamps) - min(timestamps)) if request_count else 0
    duration_min = int(round(duration_ms / 60000)) if duration_ms else 0
    avg_rps = request_count / (duration_ms / 1000) if duration_ms else 0
    peak = _peak_per_second(timestamps)
    reuse_ratio = (reused / total_blocks) if total_blocks else 0
    unit = "request" if peak == 1 else "requests"
    return {
        "schema_version": "tracerator.trace_profile.v1",
        "id": trace_id,
        "request_count": request_count,
        "duration_ms": duration_ms,
        "duration_min": duration_min,
        "avg_rps": round(avg_rps, 2),
        "peak_per_second": peak,
        "median_input": int(percentile(inputs, 0.5)) if request_count else 0,
        "p99_input": int(percentile(inputs, 0.99)) if request_count else 0,
        "median_output": int(percentile(outputs, 0.5)) if request_count else 0,
        "blocks_reused": round(reuse_ratio, 4),
        "unique_blocks": unique_blocks,
        "rpm": _requests_per_minute(timestamps),
        "input_histogram": _histogram(inputs, INPUT_BINS),
        "footer": f"Peak {peak:,} {unit} in one second",
    }


def _profile_for_source(source: TraceSource) -> Optional[Dict[str, Any]]:
    saved = load_saved_profile(source.id)
    if saved:
        return saved
    if not source.available or source.mode in {"lightinferra_golden", "unsupported"}:
        return None
    return profile_from_record_iter(iter_source_records(source.id), trace_id=source.id)


def build_source_trace_card(source: TraceSource) -> Dict[str, Any]:
    status = source.status
    profile = None
    try:
        profile = _profile_for_source(source)
    except (OSError, ValueError, KeyError) as exc:
        status = f"adapter error: {exc}"
    charts = _charts_from_profile(profile)
    reference = (not source.available) or source.mode == "unsupported"
    if profile:
        stats = _stats_from_profile(profile)
        known_count = KNOWN_REQUEST_COUNTS.get(source.id)
        if known_count and not load_saved_profile(source.id):
            stats["request_count"] = known_count
        footer = profile.get("footer")
        available = True
    else:
        stats = _record_stats([])
        footer = None
        available = source.available and source.mode == "lightinferra_golden"
    if reference and source.mode == "unsupported":
        reference_note = "Not bundled. This release has no prefix hashes, so it stays reference-only."
    elif reference:
        reference_note = "Not bundled. Fetch it once with the import script and it replays like the others."
    elif source.mode == "lightinferra_golden":
        reference_note = (
            "Generated when you start a run. Pick a model and context, and Tracerator writes the Turn-1 warm and Turn-2 resume pair."
        )
        footer = "Open a run to generate it"
    else:
        reference_note = None
    return _build_card(
        card_id=source.id,
        title=source.label,
        family=source.family,
        description=source.description,
        stats=stats,
        available=available and not reference,
        status="ready" if available and not reference else status,
        provenance={
            "label": source.source_label or source.family,
            "url": source.source_url,
            "license": source.license,
            "adapter": source.mode,
            "citation": source.citation,
            "citation_url": source.citation_url,
        },
        cache_fidelity=source.cache_fidelity,
        category=source.category,
        charts=None if reference else charts,
        footer=footer,
        reference=reference,
        reference_note=reference_note,
        trace_url=f"/traces/{source.id}",
    )


def build_run_trace_card(
    run_id: str,
    title: str,
    records: List[Dict[str, Any]],
    manifest: Dict[str, Any],
) -> Dict[str, Any]:
    base = manifest.get("base_source") or {}
    integrity = manifest.get("integrity") or {}
    source_url = base.get("source_url")
    source_label = base.get("source_label") or base.get("family") or "Tracerator"
    profile = build_profile(records, trace_id=f"run-{run_id}")
    stats = _stats_from_profile(profile, manifest)
    return _build_card(
        card_id=f"run:{run_id}",
        title=title or base.get("label") or run_id,
        family=base.get("family") or "Tracerator run",
        description=base.get("description") or manifest.get("note") or "Generated Tracerator workload trace.",
        stats=stats,
        available=True,
        status="AIPerf ready" if integrity.get("aiperf_ready", True) else "review integrity",
        provenance={
            "label": source_label,
            "url": source_url,
            "license": base.get("license"),
            "adapter": base.get("mode"),
            "generated_from": base.get("id"),
        },
        cache_fidelity=base.get("cache_fidelity") or "not specified",
        category=None,
        charts=_charts_from_profile(profile),
        footer=profile.get("footer"),
        trace_url=f"/runs/{run_id}/view",
        run_url=f"/runs/{run_id}/view",
    )


def build_scenario_trace_card() -> Dict[str, Any]:
    profile = load_saved_profile("wall-clock-win")
    description = "Long prompts that come back after a delay, sized so the working set spills past GPU memory."
    if profile:
        stats = _stats_from_profile(profile)
        charts = _charts_from_profile(profile)
        footer = profile.get("footer") or "Seeded, so every run matches"
    else:
        stats = _record_stats([])
        charts = None
        footer = "Seeded, so every run matches"
    return _build_card(
        card_id="wall-clock-win",
        title="KV Reuse Stress",
        family="Tracerator",
        description=description,
        stats=stats,
        available=True,
        status="seeded",
        provenance={
            "label": "Built-in scenario, generated",
            "url": "https://github.com/discoposse/tracerator",
            "license": "Apache-2.0",
            "adapter": "scenario",
            "citation": "Tracerator KV reuse stress scenario",
            "citation_url": "https://github.com/discoposse/tracerator",
        },
        cache_fidelity="deterministic 512-token block hash_ids",
        category="long-context",
        charts=charts,
        footer=footer,
        trace_url="/traces/wall-clock-win",
    )


def _build_builtin_trace_cards() -> List[Dict[str, Any]]:
    cards = [build_source_trace_card(source) for source in discover_trace_sources()]
    scenario = build_scenario_trace_card()
    ordered = []
    for card in cards:
        if card["id"] == "synthetic":
            ordered.append(card)
            ordered.append(scenario)
        else:
            ordered.append(card)
    if scenario not in ordered:
        ordered.append(scenario)
    return ordered


def _read_card_cache(path: Path, fingerprint: str) -> Optional[List[Dict[str, Any]]]:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if payload.get("version") != CACHE_BUILDER_VERSION or payload.get("fingerprint") != fingerprint:
        return None
    cards = payload.get("cards")
    if not isinstance(cards, list):
        return None
    return cards


def _write_card_cache(path: Path, fingerprint: str, cards: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": CACHE_BUILDER_VERSION,
        "fingerprint": fingerprint,
        "cards": cards,
    }
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    os.replace(temporary, path)


def list_builtin_trace_cards() -> List[Dict[str, Any]]:
    """Built-in cards, served from a disk cache after the first build.

    The cache key is the trace files, saved profiles, and builder sources.
    A cold build streams each trace instead of keeping the rows and the
    prefix trie in memory.
    """
    global _MEMO
    fingerprint = source_fingerprint()
    memo = _MEMO
    if memo is not None and memo[0] == fingerprint:
        return memo[1]
    with _BUILD_LOCK:
        memo = _MEMO
        if memo is not None and memo[0] == fingerprint:
            return memo[1]
        path = trace_card_cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(".lock")
        with lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                cached = _read_card_cache(path, fingerprint)
                if cached is None:
                    cached = _build_builtin_trace_cards()
                    _write_card_cache(path, fingerprint, cached)
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        _MEMO = (fingerprint, cached)
        return cached


def _clear_trace_card_memo() -> None:
    global _MEMO
    _MEMO = None


list_builtin_trace_cards.cache_clear = _clear_trace_card_memo


def trace_cards_etag() -> str:
    """Opaque validator for the card list currently in memory, or the files on disk."""
    memo = _MEMO
    if memo is not None:
        return memo[0]
    return source_fingerprint()
