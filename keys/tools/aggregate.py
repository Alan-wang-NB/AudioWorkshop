"""Merge keys/seed.json + keys/inbox/*.json into the public read-only key library."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from validate_submission import validate_file, validate_mapping

ROOT = Path(__file__).resolve().parents[2]
KEYS = ROOT / "keys"
REMOTE_REPO = "Alan-wang-NB/AudioWorkshop"
REMOTE_BRANCH = "main"


def _json_bytes(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=True, indent=2, sort_keys=True) + "\n").encode("utf-8")


def main() -> int:
    keydir = KEYS
    seed_path = keydir / "seed.json"
    merged: dict[str, str] = {}

    existing_path = keydir / "kugou-keys.json"
    if existing_path.exists():
        try:
            existing = validate_mapping(json.loads(existing_path.read_text(encoding="utf-8")))
        except Exception:
            existing = {}
        merged.update(existing)

    if seed_path.exists():
        seed = validate_file(seed_path)
        merged.update(seed)  # seed is maintainer-controlled and wins over generated/inbox data

    inbox = keydir / "inbox"
    files = sorted(inbox.glob("*.json")) if inbox.is_dir() else []
    accepted = 0
    skipped = 0
    conflicts = 0
    for path in files:
        try:
            shard = validate_file(path)
        except Exception as exc:
            skipped += 1
            print(f"skip invalid {path.name}: {exc}", file=sys.stderr)
            continue
        accepted += 1
        for kid, ekey in shard.items():
            if kid not in merged:
                merged[kid] = ekey
            elif merged[kid] != ekey:
                conflicts += 1

    data_bytes = _json_bytes(merged)
    changed = (not existing_path.exists()) or existing_path.read_bytes() != data_bytes
    if changed:
        existing_path.write_bytes(data_bytes)
    sha = hashlib.sha256(data_bytes).hexdigest()
    latest_path = keydir / "latest.json"
    if changed or not latest_path.exists():
        latest = {
            "schema": 1,
            "repo": REMOTE_REPO,
            "branch": REMOTE_BRANCH,
            "file": "kugou-keys.json",
            "count": len(merged),
            "sha256": sha,
            "updatedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        }
        latest_path.write_bytes(_json_bytes(latest))
    print(f"keys={len(merged)} inbox_files={len(files)} accepted={accepted} "
          f"skipped={skipped} conflicts={conflicts} data_changed={changed} sha256={sha[:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
