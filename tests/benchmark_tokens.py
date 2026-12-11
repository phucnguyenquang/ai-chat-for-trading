"""Run with uv run --isolated --no-project --with tiktoken tests/benchmark_tokens.py."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import tiktoken
from test_xauusd import RAW, ROOT, request, x

enc = tiktoken.get_encoding("o200k_base")


def size(s):
    return len(s.encode()), len(enc.encode(s))


def candle_json(req, starts):
    return json.dumps(
        {
            p: [
                r
                for r in RAW[p]
                if starts[p] <= r["timestamp"]
                and r["timestamp"] + x.PERIOD[p] <= req["asof"]
            ]
            for p in x.PERIOD
        },
        separators=(",", ":"),
    )


def cli(folder, mode, req, *options):
    src = folder / "input.json"
    src.write_text(json.dumps(req))
    return subprocess.check_output(
        [sys.executable, ROOT / "scripts/xauusd.py", mode, src, *options], text=True
    ).rstrip("\n")


for start, end in [("08:15", "08:46"), ("09:51", "09:53")]:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        base = folder / "base.json"
        cli(folder, "check", request(start), "--save", base)
        old = json.loads(base.read_text())
        full = request(end)
        inc = request(end, baseline=old)
        overlap = {p: r[-1]["timestamp"] for p, r in old["bars"].items()}
        print(start, end, "bytes/tokens")
        for name, s in [
            ("full candles", candle_json(full, full["since"])),
            ("one-bar overlap", candle_json(inc, overlap)),
            ("fast revalidation", candle_json(inc, x.fetch_from(old, fast=True))),
            ("setup revalidation", candle_json(inc, x.fetch_from(old))),
            ("check stdout", cli(folder, "check", full)),
            ("update stdout", cli(folder, "update", inc, "--baseline", base)),
        ]:
            print(f"  {name:20} {size(s)}")
