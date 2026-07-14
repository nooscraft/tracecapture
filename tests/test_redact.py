#!/usr/bin/env python3
"""Unit tests for redact.py — run: python3 tests/test_redact.py"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from redact import process_payload, redact_string, truncate_string  # noqa: E402


class TestRedact(unittest.TestCase):
    def test_openai_key(self):
        s = redact_string("key=sk-abcdefghijklmnopqrstuvwxyz0123456789")
        self.assertIn("«redacted:openai_key»", s)
        self.assertNotIn("sk-abcdef", s)

    def test_aws_key(self):
        s = redact_string("AKIAIOSFODNN7EXAMPLE")
        self.assertIn("«redacted:aws_key»", s)

    def test_jwt(self):
        jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
        s = redact_string("token=" + jwt)
        self.assertIn("«redacted:jwt»", s)

    def test_email(self):
        s = redact_string("contact me at alice@example.com please")
        self.assertIn("«redacted:email»", s)
        self.assertNotIn("alice@example.com", s)

    def test_bearer(self):
        s = redact_string("Authorization: Bearer abcdefghijklmnop")
        self.assertTrue("«redacted:bearer»" in s or "«redacted:authorization»" in s)

    def test_sensitive_field(self):
        out = process_payload({"password": "hunter2", "user": "bob"})
        self.assertEqual(out["password"], "«redacted:password»")
        self.assertEqual(out["user"], "bob")

    def test_nested_token(self):
        out = process_payload({"auth": {"api_key": "secret-value", "ok": True}})
        # api_key field redacted
        self.assertEqual(out["auth"]["api_key"], "«redacted:api_key»")
        self.assertEqual(out["auth"]["ok"], True)

    def test_truncate(self):
        big = "x" * 5000
        out = truncate_string(big, 100)
        self.assertTrue(out.startswith("x" * 100) or out.startswith("x"))
        self.assertIn("«truncated", out)
        self.assertIn("sha256=", out)
        self.assertIn("5000 bytes", out)

    def test_process_truncates_string(self):
        out = process_payload("y" * 10000, max_bytes=64)
        self.assertIn("«truncated", out)
        self.assertNotIn("y" * 200, out[64 + 50 :])  # body not fully present after marker area


if __name__ == "__main__":
    unittest.main()
