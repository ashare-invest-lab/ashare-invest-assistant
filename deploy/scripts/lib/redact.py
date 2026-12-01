#!/usr/bin/env python3
"""Ops log / stdout redaction filter (stdlib only).

Replaces, in this order:
  1) caller-supplied literals (usernames etc.; no built-in real values)
  2) tokens (Bearer / Authorization / JWT / URL userinfo / key-like assignments)
  3) certificate / generic UUIDs
  4) A-share security codes NNNNNN.(SH|SZ|BJ)

Literals come from argv, AIA_REDACT_LITERALS, and AIA_TERM_USERNAME.
None of those variables has a default real value.

Usage:
  python3 deploy/scripts/lib/redact.py [--literal NAME]... < logfile
  python3 deploy/scripts/lib/redact.py --selftest
"""
from __future__ import annotations

import argparse
import os
import re
import sys

UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
# 6-digit code with exchange suffix only (do not strip bare 6-digit runs in SHAs / timestamps).
CODE_RE = re.compile(r"\b\d{6}\.(?:SH|SZ|BJ)\b")
BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-+=/]+")
AUTH_HDR_RE = re.compile(r"(?i)\bauthorization:\s*\S+")
JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
URL_CREDS_RE = re.compile(r"(://[^:/?#\s]+):([^@/?#\s]+)@")
# assignment / header style secrets; value stops at whitespace or common delimiters.
ASSIGN_RE = re.compile(
    r"(?i)\b(access_token|refresh_token|id_token|api[_-]?key|secret|passwd|password|token)"
    r"\s*[:=]\s*([^\s,;]+)"
)


def literals_from_env(*extra: str) -> list[str]:
    out: list[str] = []
    for raw in (
        os.environ.get("AIA_TERM_USERNAME", ""),
        os.environ.get("AIA_REDACT_LITERALS", ""),
    ):
        out.extend(x for x in raw.split(",") if x)
    out.extend(x for x in extra if x)
    # longest first so a longer secret is not partially eaten by a shorter one
    uniq = list(dict.fromkeys(out))
    uniq.sort(key=len, reverse=True)
    return uniq


def redact_text(text: str, literals: list[str] | None = None) -> str:
    if not text:
        return text
    if literals is None:
        literals = literals_from_env()
    for lit in literals:
        if lit:
            text = text.replace(lit, "<USER>")
    text = BEARER_RE.sub("Bearer <token>", text)
    text = AUTH_HDR_RE.sub("Authorization: <token>", text)
    text = JWT_RE.sub("<token>", text)
    text = URL_CREDS_RE.sub(r"://<user>:<token>@", text)
    text = ASSIGN_RE.sub(lambda m: f"{m.group(1)}=<token>", text)
    text = UUID_RE.sub("<uuid>", text)
    text = CODE_RE.sub("<6d>", text)
    return text


def _selftest() -> int:
    lit = literals_from_env("alice_example")
    # env has no defaults
    assert "alice_example" in lit
    sample = (
        "user=alice_example "
        "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abc_def "
        "Authorization: secretvalue "
        "token=super-secret "
        "postgres://alice_example:s3cret@localhost/db "
        "code=000001.SZ also 688981.SH "
        "cert=12345678-1234-1234-1234-123456789abc "
        "sha=e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )
    out = redact_text(sample, lit)
    assert "alice_example" not in out, out
    assert "s3cret" not in out, out
    assert "super-secret" not in out, out
    assert "secretvalue" not in out, out
    assert "000001.SZ" not in out and "688981.SH" not in out, out
    assert "12345678-1234-1234-1234-123456789abc" not in out, out
    assert "<USER>" in out and "<token>" in out and "<uuid>" in out and "<6d>" in out, out
    # bare 6-digit / sha256 must survive
    assert "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855" in out, out
    # no built-in default username: empty env yields only explicit literals
    empty = redact_text("hello", literals_from_env())
    assert empty == "hello"
    print("selftest_ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Redact usernames, tokens, security codes and UUIDs from a log stream.")
    ap.add_argument("--literal", action="append", default=[], help="Extra literal to replace with <USER> (no default).")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args(argv)
    if args.selftest:
        return _selftest()
    data = sys.stdin.read()
    sys.stdout.write(redact_text(data, literals_from_env(*args.literal)))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except Exception:
            pass
        raise SystemExit(0)
