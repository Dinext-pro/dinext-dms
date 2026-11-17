"""Stable values for an approval snapshot and for a retried request."""

import hashlib
import json


def canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(value) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def operation_key(actor: str, operation: str, request_id: str) -> str:
    return fingerprint([actor, operation, request_id])
