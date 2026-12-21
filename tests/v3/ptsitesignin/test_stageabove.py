"""StageAbove 新版 API 登录与签到模块回归测试。"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests.v3.ptsitesignin.test_core import CORES, ROOT


class _Response:
    def __init__(self, status_code=200, payload=None, cookies=None, headers=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.cookies = dict(cookies or {})
        self.headers = dict(headers or {})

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
LOGIN_TOKEN = "eyJhbGciOiJIUzI1NiJ9.login.signature"
IMAGE = "data:image/png;base64," + base64.b64encode(b"captcha").decode()
COOKIE_SITE = {"url": "https://www.stageabove.top/",
               "cookie": f"stageabove_device=dev; stageabove_token={TOKEN}", "timeout": 15}
ACCOUNT_SITE = {"url": "https://www.stageabove.top/", "username": "demo-user",
                "password": "demo-pass", "timeout": 15}
STATUS_PENDING = _Response(200, {"code": 0, "data": {
    "enabled": True, "checked_today": False, "pow_enabled": True,
    "captcha_enabled": False, "current_streak": 3}})
STATUS_SIGNED = _Response(200, {"code": 0, "data": {
    "enabled": True, "checked_today": True, "pow_enabled": True,
    "captcha_enabled": False, "current_streak": 4}})
POW = _Response(200, {"code": 0, "data": {
    "challenge": "abc", "difficulty": 1, "pow_id": "pow-id"}})
SUCCESS = _Response(200, {"code": 0, "message": "ok", "data": {"reward": 80}})
LOGIN_CAPTCHA = _Response(200, {"code": 0, "data": {
    "captcha_id": "login-cap", "image": IMAGE, "expires_in": 300}})
LOGIN_CAPTCHA_2 = _Response(200, {"code": 0, "data": {
    "captcha_id": "login-cap-2", "image": IMAGE, "expires_in": 300}})
LOGIN_OK = _Response(200, {"code": 0, "data": {"token": LOGIN_TOKEN, "user": {"id": 1}}},
                     cookies={"stageabove_device": "login-device",
                              "stageabove_quick": "quick",
                              "stageabove_token": "cookie-login-token"})
LOGIN_CAPTCHA_ERROR = _Response(400, {"code": 400, "message": "验证码错误，请刷新后重试"})
LOGIN_BAD_PASSWORD = _Response(401, {"code": 401, "message": "用户名或密码错误"})


class StageAboveModuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modules = _modules()

    def _run(self, module, responses, site=COOKIE_SITE, **kwargs):
        ctx = _Context(responses, **kwargs)
        result = module.StageAbove().signin(site, ctx)
        return result, ctx

    def test_rule_and_module_discovery(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.resolve_rule({"url": COOKIE_SITE["url"], "cookie": "c=1"}, {})
                self.assertEqual(rule["engine"], "http")
                self.assertEqual(rule["path"], "/api/checkin")
                module = core.site_module_for(COOKIE_SITE["url"])
                self.assertIsNotNone(module)
                self.assertTrue(module.authoritative)
                self.assertTrue(module.handles_account_login)

    def test_already_signed_with_cookie_token(self):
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
        captcha = _Response(200, {"code": 0, "data": {
            "captcha_id": "cap-id", "image": IMAGE, "expires_in": 300}})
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

    def test_login_with_captcha_success(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                ctx = _Context([LOGIN_CAPTCHA, LOGIN_OK], ocr="AbC123")
                ok, message = module.StageAbove().login(ACCOUNT_SITE, ctx)
                self.assertTrue(ok)
                self.assertIn("登录成功", message)
                self.assertNotIn("AbC123", message)
                self.assertNotIn(LOGIN_TOKEN, message)
                self.assertEqual(ctx.calls[0][0], "GET")
                self.assertIn("/api/auth/captcha", ctx.calls[0][1])
                self.assertEqual(ctx.calls[1][0], "OCR")
                self.assertEqual(ctx.calls[2][0], "POST")
                self.assertEqual(ctx.calls[2][1], "https://www.stageabove.top/api/auth/login")
                self.assertEqual(ctx.calls[2][2]["json_body"], {
                    "username": "demo-user", "password": "demo-pass",
                    "captcha_id": "login-cap", "captcha_answer": "AbC123"})

    def test_account_signin_uses_login_token_and_cookie(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), ctx = self._run(
                    module, [LOGIN_CAPTCHA, LOGIN_OK, STATUS_SIGNED], site=ACCOUNT_SITE)
                self.assertTrue(ok)
                self.assertIn("今日已签到", message)
                status_call = ctx.calls[-1]
                self.assertEqual(status_call[0], "GET")
                self.assertEqual(status_call[1], "https://www.stageabove.top/api/checkin")
                self.assertEqual(status_call[2]["headers"]["Authorization"],
                                 f"Bearer {LOGIN_TOKEN}")
                self.assertIn("stageabove_device=login-device",
                              status_call[2]["headers"]["Cookie"])

    def test_account_signin_retries_captcha_once(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), ctx = self._run(
                    module,
                    [LOGIN_CAPTCHA, LOGIN_CAPTCHA_ERROR, LOGIN_CAPTCHA_2,
                     LOGIN_OK, STATUS_SIGNED],
                    site=ACCOUNT_SITE)
                self.assertTrue(ok)
                self.assertIn("今日已签到", message)
                captcha_calls = [call for call in ctx.calls
                                 if call[0] == "GET" and call[1].endswith("/api/auth/captcha")]
                self.assertEqual(len(captcha_calls), 2)

    def test_bad_password_does_not_retry(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), ctx = self._run(
                    module, [LOGIN_CAPTCHA, LOGIN_BAD_PASSWORD], site=ACCOUNT_SITE)
                self.assertFalse(ok)
                self.assertIn("账号或密码", message)
                login_posts = [call for call in ctx.calls
                               if call[0] == "POST" and call[1].endswith("/api/auth/login")]
                self.assertEqual(len(login_posts), 1)

    def test_two_factor_login_is_not_supported(self):
        response = _Response(200, {"code": 0, "data": {
            "two_factor_required": True, "challenge_token": "challenge"}})
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), _ = self._run(
                    module, [LOGIN_CAPTCHA, response], site=ACCOUNT_SITE)
                self.assertFalse(ok)
                self.assertIn("两步验证", message)

    def test_missing_credentials_points_to_dialog(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                ctx = _Context([])
                ok, message = module.StageAbove().signin(
                    {"url": COOKIE_SITE["url"], "cookie": "stageabove_device=dev"}, ctx)
                self.assertFalse(ok)
                self.assertIn("账号密码", message)
                self.assertIn("弹窗", message)

    def test_invalid_cookie_token(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                (ok, message), _ = self._run(module, [_Response(401, {})])
                self.assertFalse(ok)
                self.assertIn("Cookie", message)

    def test_module_accepts_account_credentials_without_cookie(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                captured = {}

                class FakeAPI:
                    class SignContext:
                        def __init__(self, site, *args, **kwargs):
                            captured.update(site)

                    @staticmethod
                    def domain_matches(url, site_url):
                        return True

                    @staticmethod
                    def sign_via_module(module, site, context):
                        return True, "签到成功"

                site = {"url": COOKIE_SITE["url"],
                        "note": json.dumps({"username": "demo-user", "password": "demo-pass"})}
                with mock.patch.object(core, "_sites_api", return_value=FakeAPI):
                    result = core.run_site_module(site, rule=core.resolve_rule(site, {}))
                self.assertIsNotNone(result)
                self.assertEqual(result.status, "success")
                self.assertEqual(captured.get("username"), "demo-user")
                self.assertEqual(captured.get("password"), "demo-pass")

    def test_ocr_consensus_ignores_case(self):
        class FakeEngine:
            def __init__(self, value):
                self.value = value

            def classification(self, data):
                return self.value

        for module in self.modules:
            with self.subTest(module=module.__name__):
                answer, agreed = module.StageAbove._recognize_login_captcha(
                    _Context([]), b"captcha", [FakeEngine("AbC123"), FakeEngine("abc123")])
                self.assertEqual(answer, "AbC123")
                self.assertTrue(agreed)
                answer, agreed = module.StageAbove._recognize_login_captcha(
                    _Context([]), b"captcha", [FakeEngine("AbC123"), FakeEngine("AbD123")])
                self.assertEqual(answer, "AbC123")
                self.assertFalse(agreed)

    def test_login_fetches_new_captcha_when_models_disagree(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                ctx = _Context([LOGIN_CAPTCHA, LOGIN_CAPTCHA_2, LOGIN_OK])
                with mock.patch.object(module.StageAbove, "_local_ocr_engines",
                                       return_value=[object()]), \
                        mock.patch.object(module.StageAbove, "_recognize_login_captcha",
                                          side_effect=[("bad", False), ("AbC123", True)]), \
                        mock.patch.object(module.time, "sleep"):
                    ok, message = module.StageAbove().login(ACCOUNT_SITE, ctx)
                self.assertTrue(ok, message)
                captcha_gets = [call for call in ctx.calls
                                if call[0] == "GET" and call[1].endswith("/api/auth/captcha")]
                login_posts = [call for call in ctx.calls
                               if call[0] == "POST" and call[1].endswith("/api/auth/login")]
                self.assertEqual(len(captcha_gets), 2)
                self.assertEqual(len(login_posts), 1)
                self.assertEqual(login_posts[0][2]["json_body"]["captcha_answer"], "AbC123")

    def test_pow_nonce(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                nonce = module.StageAbove._pow_nonce("abc", 1, timeout=5)
                self.assertIsNotNone(nonce)
                digest = hashlib.sha256(f"abc{nonce}".encode()).digest()
                self.assertEqual(digest[0] >> 4, 0)


if __name__ == "__main__":
    unittest.main()
