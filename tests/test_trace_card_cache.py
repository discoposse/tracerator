"""Disk cache, invalidation, and bounded memory for GET /trace-cards."""

from __future__ import annotations

import os
import tempfile
import tracemalloc
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from trace_cards import (
    _charts_from_profile,
    _stats_from_profile,
    list_builtin_trace_cards,
    profile_from_record_iter,
    source_fingerprint,
)
from trace_profile import build_profile
from trace_sources import TraceSource, iter_source_records, load_source_records, normalize_records


def _card_view(profile):
    stats = _stats_from_profile(profile)
    return {
        "stats": stats,
        "charts": _charts_from_profile(profile),
        "footer": profile.get("footer"),
    }


class TraceCardCacheTests(unittest.TestCase):
    def test_disk_cache_hit_and_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cards.json"
            with patch("trace_cards.trace_card_cache_path", return_value=cache):
                list_builtin_trace_cards.cache_clear()
                with patch("trace_cards.source_fingerprint", return_value="fingerprint-a"):
                    with patch(
                        "trace_cards._build_builtin_trace_cards",
                        return_value=[{"id": "a"}],
                    ) as build:
                        first = list_builtin_trace_cards()
                        self.assertEqual(first, [{"id": "a"}])
                        self.assertEqual(build.call_count, 1)
                        list_builtin_trace_cards.cache_clear()
                        second = list_builtin_trace_cards()
                        self.assertEqual(second, [{"id": "a"}])
                        self.assertEqual(build.call_count, 1)
                        self.assertTrue(cache.is_file())
                list_builtin_trace_cards.cache_clear()
                with patch("trace_cards.source_fingerprint", return_value="fingerprint-b"):
                    with patch(
                        "trace_cards._build_builtin_trace_cards",
                        return_value=[{"id": "b"}],
                    ) as rebuild:
                        third = list_builtin_trace_cards()
                        self.assertEqual(third, [{"id": "b"}])
                        self.assertEqual(rebuild.call_count, 1)

    def test_fingerprint_changes_when_a_trace_file_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"
            path.write_text('{"timestamp": 0}\n', encoding="utf-8")
            source = TraceSource(
                id="example",
                label="Example",
                family="Example",
                path=path,
                mode="mooncake",
                description="Example",
                cache_fidelity="block hash_ids",
                available=True,
                source_url="https://example.test/dataset",
                source_label="Example",
                license="Apache-2.0",
            )
            before = source_fingerprint([source])
            path.write_text('{"timestamp": 1}\n', encoding="utf-8")
            stamp = path.stat().st_mtime + 5
            os.utime(path, (stamp, stamp))
            after = source_fingerprint([source])
            self.assertNotEqual(before, after)

    def test_streamed_profile_matches_full_build(self):
        records = []
        for index in range(300):
            records.append({
                "timestamp": (index * 17) % 50_000,
                "input_length": 512 * (1 + (index % 5)),
                "output_length": 1 + (index % 7),
                "hash_ids": [1, 2, 3, 1000 + index, 1000 + (index % 11)],
            })
        records.append({
            "timestamp": 10,
            "input_length": 100,
            "output_length": 1,
            "hash_ids": [7],
        })
        ordered = sorted(records, key=lambda row: (row["timestamp"], row["input_length"]))
        full = build_profile(normalize_records([dict(row) for row in ordered]), trace_id="cmp")
        streamed = profile_from_record_iter((dict(row) for row in records), trace_id="cmp")
        self.assertEqual(_card_view(full), _card_view(streamed))

        real = load_source_records("conversation", max_records=600)
        real_profile = build_profile(real, trace_id="conversation")
        streamed_real = profile_from_record_iter(
            iter_source_records("conversation", max_records=600),
            trace_id="conversation",
        )
        self.assertEqual(_card_view(real_profile), _card_view(streamed_real))

    def test_cold_stream_peak_stays_under_a_small_budget(self):
        count = 8_000
        tail = 24

        def records():
            for index in range(count):
                yield {
                    "timestamp": (index * 17) % 3_600_000,
                    "input_length": (8 + tail) * 512,
                    "output_length": 4 + (index % 20),
                    "hash_ids": list(range(8)) + [1_000_000 + index * tail + offset for offset in range(tail)],
                }

        tracemalloc.start()
        profile = profile_from_record_iter(records(), trace_id="budget")
        _current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertEqual(profile["request_count"], count)
        self.assertGreater(profile["unique_blocks"], count)
        self.assertLess(peak, 80 * 1024 * 1024, f"tracemalloc peak {peak} bytes")

    def test_trace_cards_sends_validators_and_not_modified(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cards.json"
            with patch("trace_cards.trace_card_cache_path", return_value=cache):
                list_builtin_trace_cards.cache_clear()
                client = app.test_client()
                first = client.get("/trace-cards")
                self.assertEqual(first.status_code, 200)
                self.assertIn("public, max-age=300", first.headers["Cache-Control"])
                etag = first.headers["ETag"]
                self.assertTrue(etag)
                body = first.get_json()
                self.assertIn("conversation", {card["id"] for card in body["cards"]})
                cached = client.get("/trace-cards", headers={"If-None-Match": etag})
                self.assertEqual(cached.status_code, 304)
                self.assertEqual(cached.headers["ETag"], etag)


if __name__ == "__main__":
    unittest.main()
