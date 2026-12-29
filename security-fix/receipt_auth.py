"""Shared-key receipt signing (HMAC-SHA256). Standard library only.

The key proves a receipt came from someone who holds receipt.key. R5 and the
verifiers share it, so it does not prove which key holder wrote a receipt.
"""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets

MAX_RECEIPT = 4096
MAX_TIME = 4102444800  # 2100-01-01 UTC
KEY_NAME = "receipt.key"
DOMAIN = b"G4-R6-receipt-v1\n"

class BadSignature(ValueError):
    pass

class SetupError(ValueError):
    """Safe to show: the message never contains the key."""

def create_key(path):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise SetupError("receipt.key already exists. Keep it, or move it away first") from None
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(secrets.token_hex(32) + "\n")
    return load_key(path)

def load_key(path):
    try:
        text = Path(path).read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError):
        raise SetupError("Cannot read receipt.key. Run keygen on R5 and hand the same file to R6") from None
    if not re.fullmatch(r"[0-9a-f]{64}", text):
        raise SetupError("receipt.key must hold 64 lowercase hex characters")
    return bytes.fromhex(text)

def fingerprint(key):
    """Short value both people can read out to confirm they hold the same key."""
    return hashlib.sha256(b"G4-R6-fingerprint\n" + key).hexdigest()[:12]

def keep_key_out_of(key_path, folder):
    if Path(key_path).resolve().is_relative_to(Path(folder).resolve()):
        raise SetupError("receipt.key is inside the receipt folder. Move it out before syncing")

def signature(key, fields):
    body = {k: v for k, v in fields.items() if k != "sig"}
    text = json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hmac.new(key, DOMAIN + text.encode("ascii"), hashlib.sha256).hexdigest()

def sign(key, fields):
    return {**fields, "sig": signature(key, fields)}

def valid_time(t):
    return type(t) in (int, float) and 0 <= t < MAX_TIME

def read_receipt(path, key):
    """Return a receipt only if its size, signature and times are acceptable."""
    with Path(path).open("rb") as f:
        raw = f.read(MAX_RECEIPT + 1)
    if len(raw) > MAX_RECEIPT:
        raise ValueError("receipt too large")
    r = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(r, dict):
        raise ValueError("receipt is not an object")
    given = r.get("sig")
    if not isinstance(given, str) or not re.fullmatch(r"[0-9a-f]{64}", given):
        raise BadSignature("missing signature")
    if not hmac.compare_digest(given, signature(key, r)):
        raise BadSignature("signature mismatch")
    if not valid_time(r.get("started")) or not valid_time(r.get("at")):
        raise ValueError("invalid timestamp")
    return r
