"""Validate a public KGG ekey shard. No third-party dependencies."""
from __future__ import annotations

import base64
import json
import re
import struct
import sys
from pathlib import Path

MAX_BYTES = 256 * 1024
MAX_KEYS = 100
TEA_DELTA = 0x9E3779B9
TEA_ROUNDS = 16
_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_EKEY_RE = re.compile(r"^[A-Za-z0-9+/=_-]+$")


def _tea_mix(value: int, s: int, k1: int, k2: int) -> int:
    left = ((value << 4) & 0xFFFFFFFF) + k1
    right = (value >> 5) + k2
    mid = (s + value) & 0xFFFFFFFF
    return (left ^ mid ^ right) & 0xFFFFFFFF


def _tea_decrypt_block(block: int, kw: tuple[int, int, int, int]) -> int:
    hi = (block >> 32) & 0xFFFFFFFF
    lo = block & 0xFFFFFFFF
    s = (TEA_DELTA * TEA_ROUNDS) & 0xFFFFFFFF
    for _ in range(TEA_ROUNDS):
        lo = (lo - _tea_mix(hi, s, kw[2], kw[3])) & 0xFFFFFFFF
        hi = (hi - _tea_mix(lo, s, kw[0], kw[1])) & 0xFFFFFFFF
        s = (s - TEA_DELTA) & 0xFFFFFFFF
    return (hi << 32) | lo


def _tea_cbc_decrypt(ciphertext: bytes, key16: bytes) -> bytes:
    words = struct.unpack(">IIII", key16)
    if len(ciphertext) % 8 or len(ciphertext) < 10:
        raise ValueError("bad TEA ciphertext length")
    iv_prev = 0
    iv_cur = 0
    plain = bytearray()
    for i in range(0, len(ciphertext), 8):
        block = int.from_bytes(ciphertext[i:i + 8], "big")
        nxt = _tea_decrypt_block((block ^ iv_cur) & 0xFFFFFFFFFFFFFFFF, words)
        plain += ((nxt ^ iv_prev) & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "big")
        iv_prev = block
        iv_cur = nxt
    head_pad = 1 + (plain[0] & 0b111) + 2
    tail = len(ciphertext) - 7
    if any(plain[tail:]):
        raise ValueError("TEA tail check failed")
    return bytes(plain[head_pad:tail])


def decrypt_ekey(ekey: str) -> bytes:
    if not isinstance(ekey, str):
        raise ValueError("ekey must be text")
    s = ekey.strip()
    if not s or len(s) > 4096 or not _EKEY_RE.fullmatch(s):
        raise ValueError("ekey has invalid characters or is too long")
    s = s + "=" * ((4 - len(s) % 4) % 4)
    raw = base64.b64decode(s)
    if len(raw) < 16 or (len(raw) - 8) % 8 != 0:
        raise ValueError("ekey has invalid decoded length")
    k = [
        0x69005600 | (raw[0] << 16) | raw[1],
        0x46003800 | (raw[2] << 16) | raw[3],
        0x2B002000 | (raw[4] << 16) | raw[5],
        0x15000B00 | (raw[6] << 16) | raw[7],
    ]
    key16 = b"".join(struct.pack(">I", x) for x in k)
    dec = _tea_cbc_decrypt(raw[8:], key16)
    return raw[:8] + dec


def validate_mapping(keys) -> dict[str, str]:
    if not isinstance(keys, dict) or not 1 <= len(keys) <= MAX_KEYS:
        raise ValueError(f"keys must contain 1..{MAX_KEYS} entries")
    clean: dict[str, str] = {}
    for kid, ekey in keys.items():
        if not isinstance(kid, str) or not _ID_RE.fullmatch(kid):
            raise ValueError(f"invalid audio hash: {kid!r}")
        if not isinstance(ekey, str):
            raise ValueError(f"ekey for {kid} must be text")
        try:
            master = decrypt_ekey(ekey)
        except Exception as exc:
            raise ValueError(f"invalid ekey for {kid}: {exc}") from None
        if len(master) < 16:
            raise ValueError(f"ekey for {kid} is too short")
        clean[kid.lower()] = ekey.strip()
    if len(clean) != len(keys):
        raise ValueError("duplicate audio hash after normalization")
    return clean


def validate_submission_obj(obj) -> dict:
    if not isinstance(obj, dict):
        raise ValueError("submission must be a JSON object")
    if obj.get("schema") != 1:
        raise ValueError("schema must be 1")
    if "appVersion" in obj and (not isinstance(obj["appVersion"], str) or len(obj["appVersion"]) > 32):
        raise ValueError("appVersion is invalid")
    if "submittedAt" in obj and (not isinstance(obj["submittedAt"], str) or len(obj["submittedAt"]) > 64):
        raise ValueError("submittedAt is invalid")
    return validate_mapping(obj.get("keys"))


def validate_file(path: Path) -> dict[str, str]:
    path = Path(path)
    if path.stat().st_size <= 0 or path.stat().st_size > MAX_BYTES:
        raise ValueError(f"submission file size must be within 1..{MAX_BYTES} bytes")
    obj = json.loads(path.read_text(encoding="utf-8"))
    return validate_submission_obj(obj)


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: validate_submission.py <shard.json>", file=sys.stderr)
        return 2
    try:
        clean = validate_file(Path(sys.argv[1]))
    except Exception as exc:
        print(f"INVALID: {exc}")
        return 1
    print(f"OK: {len(clean)} keys")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
