"""StageAbove 新版 API 签到模块回归测试。"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests.v3.ptsitesignin.test_core import CORES, ROOT


class _Response:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


class _Context:
    def __init__(self, responses, ocr="1234"):
        self.responses = list(responses)
        self.calls = []
        self.ocr = ocr

    def _next(self, method, url, **kwargs):
        self.calls.append((method, url, dict(kwargs)))
        return self.responses.pop(0) if self.responses else None

    def get(self, url, **kwargs):
        return self._next("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self._next("POST", url, **kwargs)

    @staticmethod
    def response_json(response, default=None):
        return response.json() if response is not None else ({} if default is None else default)

    def ocr_bytes(self, data):
        self.calls.append(("OCR", data))
        return self.ocr


def _modules():
    modules = []
    for generation in ("v2", "v3"):
        path = ROOT / f"plugins.{generation}" / "ptsitesignin" / "sites" / "stageabove.py"
        spec = importlib.util.spec_from_file_location(f"stageabove_{generation}", path)
        if spec is None or spec.loader is None:
            raise AssertionError(f"无法加载 {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        modules.append(module)
    return modules


TOKEN = "eyJhbGciOiJIUzI1NiJ9.payload.signature"
SITE = {"url": "https://www.stageabove.top/", "cookie": f"stageabove_device=dev; stageabove_token={TOKEN}", "timeout": 15}
STATUS_PENDING = _Response(200, {"code": 0, "data": {
    "enabled": True, "checked_today": False, "pow_enabled": True,
    "captcha_enabled": False, "current_streak": 3}})
STATUS_SIGNED = _Response(200, {"code": 0, "data": {
    "enabled": True, "checked_today": True, "pow_enabled": True,
    "captcha_enabled": False, "current_streak": 4}})
POW = _Response(200, {"code": 0, "data": {
    "challenge": "abc", "difficulty": 1, "pow_id": "pow-id"}})
SUCCESS = _Response(200, {"code": 0, "message": "ok", "data": {"reward": 80}})


class StageAboveModuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modules = _modules()

    def _run(self, module, responses, **kwargs):
        ctx = _Context(responses, **kwargs)
        result = module.StageAbove().signin(SITE, ctx)
        return result, ctx

    def test_rule_and_module_discovery(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.resolve_rule({"url": SITE["url"], "cookie": "c=1"}, {})
                self.assertEqual(rule["engine"], "http")
                self.assertEqual(rule["path"], "/api/checkin")
                module = core.site_module_for(SITE["url"])
                self.assertIsNotNone(module)
                self.assertTrue(module.authoritative)

    def test_already_signed(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), ctx = self._run(module, [STATUS_SIGNED])
                self.assertTrue(ok)
                self.assertIn("今日已签到", message)
                self.assertEqual(len(ctx.calls), 1)
                self.assertEqual(ctx.calls[0][1], "https://www.stageabove.top/api/checkin")
                self.assertEqual(ctx.calls[0][2]["timeout"], 60)

    def test_pow_checkin_success(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                with mock.patch.object(module.StageAbove, "_pow_nonce", return_value="7"):
                    (ok, message), ctx = self._run(module, [STATUS_PENDING, POW, SUCCESS])
                self.assertTrue(ok)
                self.assertIn("80", message)
                post = ctx.calls[-1]
                self.assertEqual(post[0], "POST")
                self.assertEqual(post[1], "https://www.stageabove.top/api/checkin")
                self.assertEqual(post[2]["json_body"],
                                 {"pow_id": "pow-id", "pow_nonce": "7"})
                self.assertEqual(post[2]["headers"]["Authorization"], f"Bearer {TOKEN}")

    def test_captcha_checkin_success(self):
        status = _Response(200, {"code": 0, "data": {
            "enabled": True, "checked_today": False, "pow_enabled": False,
            "captcha_enabled": True}})
        image = "data:image/png;base64," + base64.b64encode(b"captcha").decode()
        captcha = _Response(200, {"code": 0, "data": {
            "captcha_id": "cap-id", "image": image, "expires_in": 300}})
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, _), ctx = self._run(module, [status, captcha, SUCCESS], ocr="abcd")
                self.assertTrue(ok)
                post = ctx.calls[-1]
                self.assertEqual(post[2]["json_body"],
                                 {"captcha_id": "cap-id", "captcha_answer": "abcd"})

    def test_post_timeout_rechecks_without_resubmit(self):
        status = _Response(200, {"code": 0, "data": {
            "enabled": True, "checked_today": False, "pow_enabled": False,
            "captcha_enabled": False}})
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), ctx = self._run(module, [status, None, STATUS_SIGNED])
                self.assertTrue(ok)
                self.assertIn("已签到", message)
                self.assertEqual([call[0] for call in ctx.calls], ["GET", "POST", "GET"])

    def test_missing_or_invalid_token(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                ctx = _Context([])
                ok, message = module.StageAbove().signin(
                    {"url": SITE["url"], "cookie": "stageabove_device=dev"}, ctx)
                self.assertFalse(ok)
                self.assertIn("stageabove_token", message)
                (ok, message), _ = self._run(module, [_Response(401, {})])
                self.assertFalse(ok)
                self.assertIn("Cookie", message)

    def test_pow_nonce(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                nonce = module.StageAbove._pow_nonce("abc", 1, timeout=5)
                self.assertIsNotNone(nonce)
                digest = hashlib.sha256(f"abc{nonce}".encode()).digest()
                self.assertEqual(digest[0] >> 4, 0)


if __name__ == "__main__":
    unittest.main()
