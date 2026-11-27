"""SunnyPT 新版 API 签到模块回归测试。"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = next((parent for parent in Path(__file__).resolve().parents
             if (parent / "package.json").is_file() and (parent / "plugins.v2").is_dir()),
            Path(__file__).resolve().parents[1])


class _Response:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


class _Context:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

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


def _modules():
    modules = []
    for generation in ("v2", "v3"):
        path = ROOT / f"plugins.{generation}" / "ptsitesignin" / "sites" / "sunnypt.py"
        spec = importlib.util.spec_from_file_location(f"sunnypt_{generation}", path)
        if spec is None or spec.loader is None:
            raise AssertionError(f"无法加载 {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        modules.append(module)
    return modules


TOKEN = "eyJhbGciOiJIUzI1NiJ9.payload.signature"
SESSION = _Response(200, {"data": {"accessToken": TOKEN}})
NOT_SIGNED = _Response(200, {"code": 0, "data": {"checked_in": False, "days": 2}})
SIGNED = _Response(200, {"code": 0, "data": {"checked_in": True, "days": 3}})


class SunnyPTModuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modules = _modules()

    def _run(self, module, responses):
        ctx = _Context(responses)
        result = module.SunnyPT().signin(
            {"url": "https://www.sunnypt.top/", "cookie": "sid=1", "timeout": 15}, ctx)
        return result, ctx

    def test_already_signed(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), ctx = self._run(module, [SESSION, SIGNED])
                self.assertTrue(ok)
                self.assertIn("今日已签到", message)
                self.assertEqual(len(ctx.calls), 2)
                self.assertEqual(ctx.calls[0][1], "https://sunnypt.top/api/auth/session")
                self.assertEqual(ctx.calls[1][1],
                                 "https://api.sunnypt.top/api/v1/attendance/status")
                self.assertEqual(ctx.calls[0][2]["timeout"], 60)

    def test_checkin_success(self):
        payload = _Response(200, {"code": 0, "data": {"points": 12, "days": 3}})
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), ctx = self._run(module, [SESSION, NOT_SIGNED, payload])
                self.assertTrue(ok)
                self.assertIn("12", message)
                self.assertEqual(ctx.calls[2][0], "POST")
                self.assertEqual(ctx.calls[2][2]["json_body"], {})
                self.assertEqual(ctx.calls[2][2]["headers"]["Authorization"],
                                 f"Bearer {TOKEN}")

    def test_duplicate_is_success(self):
        payload = _Response(200, {"code": 400001, "msg": "今日已签到"})
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), _ = self._run(module, [SESSION, NOT_SIGNED, payload])
                self.assertTrue(ok)
                self.assertIn("今日已签到", message)

    def test_post_timeout_rechecks_without_resubmit(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), ctx = self._run(
                    module, [SESSION, NOT_SIGNED, None, SIGNED])
                self.assertTrue(ok)
                self.assertIn("今日已签到", message)
                self.assertEqual([call[0] for call in ctx.calls],
                                 ["GET", "GET", "POST", "GET"])

    def test_unauthorized_token(self):
        payload = _Response(200, {"code": 401000, "msg": "登录失效"})
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), _ = self._run(module, [SESSION, NOT_SIGNED, payload])
                self.assertFalse(ok)
                self.assertIn("令牌已失效", message)

    def test_session_403_is_not_cookie_invalid(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), _ = self._run(module, [_Response(403, {})])
                self.assertFalse(ok)
                self.assertIn("HTTP 403", message)
                self.assertNotIn("Cookie 已失效", message)

    def test_read_retry(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                with mock.patch.object(module.time, "sleep") as sleep:
                    (ok, _), ctx = self._run(module, [None, SESSION, SIGNED])
                self.assertTrue(ok)
                self.assertEqual([call[0] for call in ctx.calls],
                                 ["GET", "GET", "GET"])
                sleep.assert_called_once_with(3)


if __name__ == "__main__":
    unittest.main()
