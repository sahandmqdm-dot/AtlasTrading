#!/usr/bin/env python3
"""Read-only inspection of exchange archive containers; never imports or extracts files."""
from __future__ import annotations
import argparse, gzip, json, tarfile, zipfile
from pathlib import Path


def inspect(path: str | Path, sample_lines: int = 8) -> dict:
    p = Path(path).expanduser()
    if not p.is_file():
        raise FileNotFoundError(p)
    result = {"file": str(p), "bytes": p.stat().st_size, "container": None, "members": [], "sample": []}
    def sample_stream(stream):
        for _ in range(sample_lines):
            line = stream.readline()
            if not line:
                break
            if isinstance(line, bytes):
                line = line.decode("utf-8-sig", "replace")
            result["sample"].append(line.rstrip("\r\n")[:1000])
    if zipfile.is_zipfile(p):
        result["container"] = "zip"
        with zipfile.ZipFile(p) as zf:
            for info in zf.infolist()[:100]:
                result["members"].append({"name": info.filename, "bytes": info.file_size, "compressed_bytes": info.compress_size})
            candidate = next((x for x in zf.infolist() if not x.is_dir() and x.filename.lower().endswith((".csv", ".jsonl", ".ndjson", ".txt"))), None)
            if candidate:
                with zf.open(candidate) as stream: sample_stream(stream)
    elif tarfile.is_tarfile(p):
        result["container"] = "tar"
        with tarfile.open(p, "r:*") as tf:
            for member in tf.getmembers()[:100]:
                result["members"].append({"name": member.name, "bytes": member.size, "type": "file" if member.isfile() else "other"})
            candidate = next((x for x in tf.getmembers() if x.isfile() and x.name.lower().endswith((".csv", ".jsonl", ".ndjson", ".txt"))), None)
            if candidate:
                stream = tf.extractfile(candidate)
                if stream: sample_stream(stream)
    elif p.name.lower().endswith(".gz"):
        result["container"] = "gzip"
        with gzip.open(p, "rb") as stream: sample_stream(stream)
    elif p.suffix.lower() in {".csv", ".jsonl", ".ndjson", ".txt"}:
        result["container"] = "text"
        with p.open("rb") as stream: sample_stream(stream)
    else:
        result["container"] = "unknown_or_binary"
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive")
    parser.add_argument("--sample-lines", type=int, default=8)
    args = parser.parse_args()
    if not 1 <= args.sample_lines <= 30:
        parser.error("--sample-lines must be between 1 and 30")
    print(json.dumps(inspect(args.archive, args.sample_lines), indent=2, ensure_ascii=False))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
