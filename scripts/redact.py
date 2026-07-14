#!/usr/bin/env python3
"""Redaction and truncation for tracecapture.

Pure library + CLI for unit testing. Never raises to callers in production paths
when used via safe wrappers in record.py — but test helpers may raise.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from typing import Any, Iterable, List, Optional, Sequence, Tuple, Union

# Marker format: «redacted:<kind>» and …«truncated N bytes, sha256=…»
REDACT_FMT = "«redacted:{kind}»"
TRUNC_FMT = "…«truncated {n} bytes, sha256={digest}»"

# Built-in pattern set: (kind, compiled regex)
# Order matters for overlapping matches — more specific first.
_DEFAULT_SPECS: Sequence[Tuple[str, str]] = (
    ("jwt", r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ("aws_key", r"\bAKIA[0-9A-Z]{16}\b"),
    ("openai_key", r"\bsk-[A-Za-z0-9]{20,}\b"),
    ("github_pat", r"\bghp_[A-Za-z0-9]{20,}\b"),
    ("github_pat", r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    ("slack_token", r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    ("bearer", r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{8,}"),
    ("basic_auth", r"(?i)\bBasic\s+[A-Za-z0-9+/=]{8,}"),
    ("authorization_header", r"(?i)(Authorization\s*:\s*)(\S+)"),
    ("email", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ("private_key_block", r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
)

_DEFAULT_SENSITIVE_FIELDS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "secret",
        "client_secret",
        "api_key",
        "apikey",
        "api-key",
        "authorization",
        "auth",
        "credential",
        "credentials",
        "private_key",
        "privatekey",
        "ssh_key",
        "session_token",
        "cookie",
        "set-cookie",
        "x-api-key",
        "x-auth-token",
    }
)


def _compile_specs(
    specs: Sequence[Tuple[str, str]],
    extra_patterns: Optional[Sequence[Union[str, dict]]] = None,
) -> List[Tuple[str, re.Pattern]]:
    out: List[Tuple[str, re.Pattern]] = []
    for kind, pat in specs:
        out.append((kind, re.compile(pat)))
    if extra_patterns:
        for item in extra_patterns:
            if isinstance(item, dict):
                kind = str(item.get("kind") or item.get("name") or "custom")
                pat = item.get("pattern") or item.get("regex") or ""
            else:
                kind, pat = "custom", str(item)
            if not pat:
                continue
            try:
                out.append((kind, re.compile(pat)))
            except re.error:
                continue
    return out


def _field_kind(key: str) -> Optional[str]:
    k = key.lower().replace("-", "_")
    if k in _DEFAULT_SENSITIVE_FIELDS:
        return k
    # suffix / contains heuristics
    for needle in ("password", "secret", "token", "api_key", "apikey", "credential", "private_key"):
        if needle in k:
            return needle
    return None


def redact_string(
    text: str,
    patterns: Optional[Sequence[Tuple[str, re.Pattern]]] = None,
) -> str:
    if not text:
        return text
    pats = patterns if patterns is not None else _compile_specs(_DEFAULT_SPECS)
    out = text
    for kind, cre in pats:
        if kind == "authorization_header":
            out = cre.sub(lambda m: m.group(1) + REDACT_FMT.format(kind="authorization"), out)
        else:
            out = cre.sub(REDACT_FMT.format(kind=kind), out)
    return out


def truncate_string(text: str, max_bytes: int) -> str:
    """Truncate by UTF-8 bytes; append size+sha256 marker when cut."""
    if max_bytes is None or max_bytes <= 0:
        return text
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return text
    digest = hashlib.sha256(raw).hexdigest()[:16]
    head = raw[:max_bytes]
    # avoid splitting multi-byte char
    while head and (head[-1] & 0xC0) == 0x80:
        head = head[:-1]
    marker = TRUNC_FMT.format(n=len(raw), digest=digest)
    return head.decode("utf-8", errors="replace") + marker


def redact_value(
    value: Any,
    *,
    max_bytes: int = 4096,
    extra_patterns: Optional[Sequence[Union[str, dict]]] = None,
    extra_fields: Optional[Iterable[str]] = None,
    patterns: Optional[Sequence[Tuple[str, re.Pattern]]] = None,
    _field: Optional[str] = None,
) -> Any:
    """Recursively redact and truncate a JSON-compatible value."""
    sensitive = set(_DEFAULT_SENSITIVE_FIELDS)
    if extra_fields:
        for f in extra_fields:
            if f:
                sensitive.add(str(f).lower().replace("-", "_"))

    if patterns is None:
        patterns = _compile_specs(_DEFAULT_SPECS, extra_patterns)

    if _field is not None:
        kind = _field_kind(_field)
        if kind is None and _field.lower().replace("-", "_") in sensitive:
            kind = _field.lower().replace("-", "_")
        if kind is not None:
            # Whole-field redaction for sensitive keys
            return REDACT_FMT.format(kind=kind)

    if value is None or isinstance(value, (bool, int, float)):
        return value

    if isinstance(value, str):
        return truncate_string(redact_string(value, patterns), max_bytes)

    if isinstance(value, list):
        return [
            redact_value(
                v,
                max_bytes=max_bytes,
                extra_patterns=extra_patterns,
                extra_fields=extra_fields,
                patterns=patterns,
            )
            for v in value
        ]

    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            sk = str(k)
            kind = _field_kind(sk)
            if kind is None and sk.lower().replace("-", "_") in sensitive:
                kind = sk.lower().replace("-", "_")
            if kind is not None and not isinstance(v, (dict, list)):
                out[k] = REDACT_FMT.format(kind=kind)
            else:
                out[k] = redact_value(
                    v,
                    max_bytes=max_bytes,
                    extra_patterns=extra_patterns,
                    extra_fields=extra_fields,
                    patterns=patterns,
                    _field=sk if kind is None else None,
                )
                if kind is not None and isinstance(v, (dict, list)):
                    # still walk nested but mark top? keep nested walk; field name alone
                    # doesn't wipe nested structure — nested keys still get checked.
                    pass
        return out

    # fallback: stringify then redact
    try:
        s = json.dumps(value, default=str)
    except Exception:
        s = str(value)
    return truncate_string(redact_string(s, patterns), max_bytes)


def process_payload(
    value: Any,
    *,
    max_bytes: int = 4096,
    extra_patterns: Optional[Sequence[Union[str, dict]]] = None,
    extra_fields: Optional[Iterable[str]] = None,
) -> Any:
    """Public entry: redact + truncate any payload."""
    return redact_value(
        value,
        max_bytes=max_bytes,
        extra_patterns=extra_patterns,
        extra_fields=extra_fields,
    )


def main(argv: List[str]) -> int:
    """CLI: read JSON from stdin, write redacted JSON to stdout.
    Usage: redact.py [--max-bytes N] [--extra-field name]*
    """
    max_bytes = 4096
    extra_fields: List[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--max-bytes" and i + 1 < len(argv):
            max_bytes = int(argv[i + 1])
            i += 2
        elif a == "--extra-field" and i + 1 < len(argv):
            extra_fields.append(argv[i + 1])
            i += 2
        else:
            i += 1
    raw = sys.stdin.read()
    try:
        data = json.loads(raw) if raw.strip() else None
    except json.JSONDecodeError:
        data = raw
    out = process_payload(data, max_bytes=max_bytes, extra_fields=extra_fields)
    if isinstance(out, str) and not isinstance(data, (dict, list)):
        sys.stdout.write(out)
    else:
        json.dump(out, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except Exception as exc:  # noqa: BLE001 — CLI best-effort
        sys.stderr.write("redact error: %s\n" % exc)
        raise SystemExit(0)
