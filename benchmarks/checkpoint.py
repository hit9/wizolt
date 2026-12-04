"""Checkpoint probe: snapshot marker/delta cost on a large retained-tool-output session.

Standalone probe, not part of run.py's suite. Workload: 400 tool records at the 6k-token
output cap (~24KB each) plus a ~512KB compacted conversation (100 messages). Metrics:
marker, empty delta, and one incremental save (append one record + one message, then
marker + delta). Nine samples per metric; medians and raw samples are recorded.

Usage: uv run --no-sync python benchmarks/checkpoint.py LABEL REVISION > result.json
"""

import hashlib
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from wizolt.config import Config
from wizolt.session import Session
from wizolt.session.codec import SessionSnapshotCodec as C

SAMPLES = 9
RECORDS = 400
OUTPUT = ("x" * 79 + "\n") * (24576 // 80)


def build():
    d = tempfile.mkdtemp()
    s = Session(cwd=d, config=Config(data_dir=d))
    for i in range(RECORDS):
        s.store_tool_result("Bash", [{"command": f"cmd {i}"}], OUTPUT)
    for i in range(50):
        s.messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": f"tool tr.{i + 1}\noutput:\n{OUTPUT[:10240]}"})
        s.messages.append({"role": "assistant", "content": "ok"})
    return s


def samples(fn):
    ts = []
    for _ in range(SAMPLES):
        t = time.perf_counter()
        fn()
        ts.append(round((time.perf_counter() - t) * 1000, 3))
    return ts


s = build()
saved = C.marker(s)
blobs = {}


def one_save():
    s.store_tool_result("Bash", [{"command": "cmd new"}], "y" * 24576)
    s.messages.append({"role": "tool", "tool_call_id": "cnew", "content": "tool tr.new\noutput:\n" + "y" * 24576})
    cur = C.marker(s)
    C.delta(s, saved, blobs, current=cur)


raw = {
    "checkpoint.marker_ms": samples(lambda: C.marker(s)),
    "checkpoint.delta_empty_ms": samples(lambda: C.delta(s, saved, blobs)),
    "checkpoint.incremental_save_ms": samples(one_save),
}
result = {
    "schema_version": 1,
    "recorded_at": datetime.now(UTC).isoformat(),
    "label": sys.argv[1],
    "revision": sys.argv[2],
    "environment": {
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "cpu_count": os.cpu_count(),
    },
    "workload": {"records": RECORDS, "record_output_bytes": len(OUTPUT), "messages": len(s.messages), "samples": SAMPLES},
    "source": {"sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()},
    "results": {name: {"median_ms": round(statistics.median(ts), 3), "samples_ms": ts} for name, ts in raw.items()},
}
print(json.dumps(result, indent=2))
