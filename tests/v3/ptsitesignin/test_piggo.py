"""猪猪本地 CloakBrowser 签到模块回归测试。"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.v3.ptsitesignin.test_core import CORES, ROOT


class _FakeLocator:
    def __init__(self, page, kind="", visible=True, href="", form_action="", on_click=None):
        self.page = page
        self.kind = kind
        self.visible = visible
        self.href = href
        self.form_action = form_action
        self.on_click = on_click

    @property
    def first(self):
        return self

    def wait_for(self, state="visible", timeout=0):
        if not self.visible:
            raise RuntimeError("not visible")

    def is_visible(self):
        return self.visible

    def inner_text(self, timeout=0):
        if self.kind == "pill":
            return self.page.pill_text
        if self.kind == "body":
            return self.page.body_text
        raise RuntimeError("no text")

    def input_value(self, timeout=0):
        if self.kind == "turnstile":
            return self.page.turnstile_value
        raise RuntimeError("no value")

    def click(self, timeout=0):
        if callable(self.on_click):
            self.on_click()

    def fill(self, value, timeout=0):
        self.page.filled.append((self.kind, value))

    def press(self, key, timeout=0):
        self.page.pressed.append((self.kind, key))

    def evaluate(self, script, timeout=0):
        return self.form_action

    def get_attribute(self, name, timeout=0):
        if name == "href":
            return self.href
        if name == "formaction":
            return self.form_action
        if name == "class" and self.kind == "pill":
            return self.page.pill_classes
        return ""


class _FakeContext:
    def __init__(self, page):
        self.page = page
        self.cookies = []
        self.tabs = []

    def add_cookies(self, cookies):
        if getattr(self, "fail_add_cookies", False):
            raise RuntimeError("cookie import failed")
        self.cookies.extend(cookies)

    def new_page(self):
        tab = _FakeTab()
        self.tabs.append(tab)
        return tab


class _FakeTab:
    def __init__(self):
        self.url = "about:blank"
        self.closed = False
        self.html = "<html><body>ad</body></html>"

    def goto(self, url, **kwargs):
        self.url = url
        return SimpleNamespace(status=200)

    def wait_for_timeout(self, ms):
        pass

    def content(self):
        return self.html

    def close(self):
        self.closed = True


def _modules():
    modules = []
    for generation in ("v2", "v3"):
        path = ROOT / f"plugins.{generation}" / "ptsitesignin" / "sites" / "piggo.py"
        spec = importlib.util.spec_from_file_location(f"piggo_{generation}", path)
        if spec is None or spec.loader is None:
            raise AssertionError(f"无法加载 {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        modules.append(module)
    return modules


class _FakePage:
    def __init__(self, rule=None):
        self.url = "about:blank"
        self.html = "<html><body>日历</body></html>"
        self.rule = rule or {}
        self.context = _FakeContext(self)
        self.filled = []
        self.pressed = []
        self.sign_visible = True
        self.sign_clicked = False
        self.verification_visible = False
        self.prev_visible = False
        self.auth_submit_visible = False
        self.auth_submit_action = ""
        self.auth_clicked = False
        self.username_visible = False
        self.password_visible = False
        self.password_form_action = ""
        self.ad_href = ""
        self.goto_hook = None
        self.sign_on_click = None
        self.auth_on_click = None
        self.pill_visible = False
        self.pill_text = ""
        self.pill_classes = "cal-att-pill"
        self.captcha_visible = False
        self.captcha_after_wait_calls = 0
        self.turnstile_value = ""
        self.body_text = ""
        self.wait_calls = 0

    def goto(self, url, **kwargs):
        self.url = url
        if callable(self.goto_hook):
            self.goto_hook(url)
        return None

    def content(self):
        return self.html

    def wait_for_timeout(self, ms):
        self.wait_calls += 1
        if self.captcha_after_wait_calls \
                and self.wait_calls >= self.captcha_after_wait_calls:
            self.captcha_visible = False
            self.turnstile_value = "turnstile-token"
            self.pill_visible = True
            self.pill_text = "已签到 · +10"
            self.pill_classes = "cal-att-pill"
            self.captcha_after_wait_calls = 0

    def evaluate(self, script, timeout=0):
        if "cf-turnstile-response" in str(script):
            return bool(self.turnstile_value)
        return ""

    def set_default_timeout(self, ms):
        pass

    def get_by_role(self, role, name=None, exact=False):
        if isinstance(name, re.Pattern):
            if name.pattern.startswith("^签到"):
                return _FakeLocator(self, "sign", self.sign_visible,
                                    on_click=self.sign_on_click)
            if name.pattern.startswith("^(?:解锁"):
                return _FakeLocator(self, "auth_submit", self.auth_submit_visible,
                                    form_action=self.auth_submit_action,
                                    on_click=self.auth_on_click)
        if name == "取消人机验证":
            return _FakeLocator(
                self, "verification", self.verification_visible or self.captcha_visible)
        if name == "上一月":
            return _FakeLocator(self, "prev", self.prev_visible)
        return _FakeLocator(self, "missing", False)

    def locator(self, selector):
        if selector.startswith(":is(input[autocomplete='username']") \
                or "input[name='username']" in selector:
            return _FakeLocator(self, "username", self.username_visible)
        if "password" in selector:
            return _FakeLocator(self, "password", self.password_visible,
                                form_action=self.password_form_action)
        if selector == "#adtools a[href]":
            return _FakeLocator(self, "ad", True, href=self.ad_href)
        if selector == ".cal-att-pill":
            return _FakeLocator(self, "pill", self.pill_visible)
        if selector in (".site-cap", ".site-cap-root", ".site-cap-x"):
            return _FakeLocator(self, "captcha", self.captcha_visible)
        if "cf-turnstile-response" in selector:
            return _FakeLocator(self, "turnstile", True)
        if selector == "body":
            return _FakeLocator(self, "body", True)
        return _FakeLocator(self, "missing", False)


class PiggoModuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modules = _modules()

    def _calendar_page(self, html="<html><body>日历</body></html>"):
        page = _FakePage()

        def goto_hook(url):
            page.url = url
            page.html = html

        page.goto_hook = goto_hook

        def sign_clicked():
            page.sign_clicked = True
            page.html = "<html><body>签到成功</body></html>"

        page.sign_on_click = sign_clicked
        return page

    def test_rule_and_module_discovery(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.resolve_rule({"url": "https://piggo.me/", "cookie": "c=1"}, {})
                self.assertEqual(rule["engine"], "playwright")
                self.assertEqual(rule["path"], "/calendar")
                self.assertEqual(rule["ad_selector"], "#adtools a[href]")
                self.assertTrue(rule["browserless_fallback"] is False)
                self.assertFalse(bool(rule.get("skip_activity")))
                self.assertEqual(rule["activity_engine"], "playwright")
                self.assertEqual(rule["activity_path"], "/user?tab=home")
                self.assertFalse(bool(rule.get("browser_auth_mode")))
                self.assertEqual(rule["activity_auth_mode"], "login")
                self.assertEqual(rule["challenge_wait"], 60)
                self.assertEqual(rule["cloudflare_wait"], 40)
                self.assertEqual(rule["activity_wait"], 12000)
                module = core.site_module_for("https://piggo.me/calendar")
                self.assertIsNotNone(module)
                self.assertTrue(module.authoritative)
                self.assertTrue(module.handles_account_login)
                self.assertEqual(module._browser_timeout, 240)

    def test_classify_requires_strict_piggo_keywords(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                self.assertEqual(
                    module._classify_page("<html><body>签到成功，获得奖励</body></html>",
                                          module.DEFAULT_RULE)[0], "success")
                self.assertEqual(
                    module._classify_page("<html><body>今日已签到</body></html>",
                                          module.DEFAULT_RULE)[0], "already")
                # 只有裸「已签到」不够，避免日历历史日期误判
                self.assertEqual(
                    module._classify_page("<html><body>已签到</body></html>",
                                          module.DEFAULT_RULE)[0], "failed")

    def test_cookie_parsing_and_proxy_conversion(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                items = module._cookie_items("a=1; b=two=three; empty=")
                self.assertEqual([item["name"] for item in items], ["a", "b", "empty"])
                self.assertEqual(items[0]["url"], "https://piggo.me/")
                proxy = module._browser_proxy_config(
                    {"https": "http://user:p%40ss@proxy.example:8080"})
                self.assertEqual(proxy, {
                    "server": "http://proxy.example:8080",
                    "username": "user", "password": "p@ss"})

    def test_calendar_success_clicks_and_confirms(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = self._calendar_page()
                rule = dict(module.DEFAULT_RULE, ad_selector="")
                status, message = module._browser_flow(
                    page, {"site": {}, "rule": rule, "action": "signin"})
                self.assertEqual(status, "success")
                self.assertIn("签到成功", message)
                self.assertTrue(page.sign_clicked)

    def test_calendar_already_signed_does_not_click(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = self._calendar_page("<html><body>今日已签到</body></html>")
                rule = dict(module.DEFAULT_RULE, ad_selector="")
                status, message = module._browser_flow(
                    page, {"site": {}, "rule": rule, "action": "signin"})
                self.assertEqual(status, "already")
                self.assertIn("今日已签到", message)
                self.assertFalse(page.sign_clicked)

    def test_calendar_already_pill_does_not_click(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = self._calendar_page()
                page.pill_visible = True
                page.pill_text = "已签到 · +10"
                page.pill_classes = "cal-att-pill"
                rule = dict(module.DEFAULT_RULE, ad_selector="")
                status, message = module._browser_flow(
                    page, {"site": {}, "rule": rule, "action": "signin"})
                self.assertEqual(status, "already")
                self.assertIn("今日已签到", message)
                self.assertFalse(page.sign_clicked)

    def test_calendar_pending_pill_clicks_and_confirms(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = self._calendar_page()
                page.pill_visible = True
                page.pill_text = "签到 · +10"
                page.pill_classes = "cal-att-pill act"

                def sign_click():
                    page.sign_clicked = True
                    page.html = "<html><body>签到成功</body></html>"

                page.sign_on_click = sign_click
                rule = dict(module.DEFAULT_RULE, ad_selector="")
                status, message = module._browser_flow(
                    page, {"site": {}, "rule": rule, "action": "signin"})
                self.assertEqual(status, "success", message)
                self.assertTrue(page.sign_clicked)

    def test_calendar_waits_for_turnstile_and_detects_already_pill(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = self._calendar_page()
                page.pill_visible = True
                page.pill_text = "签到 · +10"
                page.pill_classes = "cal-att-pill act"

                def sign_click():
                    page.sign_clicked = True
                    page.captcha_visible = True
                    page.captcha_after_wait_calls = page.wait_calls + 2

                page.sign_on_click = sign_click
                rule = dict(module.DEFAULT_RULE, ad_selector="", challenge_wait=5)
                status, message = module._browser_flow(
                    page, {"site": {}, "rule": rule, "action": "signin"})
                self.assertEqual(status, "success", message)
                self.assertIn("签到成功", message)
                self.assertTrue(page.sign_clicked)
                self.assertEqual(page.wait_calls, 2)
                self.assertEqual(page.turnstile_value, "turnstile-token")
                self.assertTrue(module._turnstile_token_ready(page))

    def test_calendar_turnstile_timeout_is_explicit(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = self._calendar_page()
                page.pill_visible = True
                page.pill_text = "签到 · +10"
                page.pill_classes = "cal-att-pill act"

                def sign_click():
                    page.sign_clicked = True
                    page.captcha_visible = True

                page.sign_on_click = sign_click
                rule = dict(module.DEFAULT_RULE, ad_selector="", challenge_wait=2)
                status, message = module._browser_flow(
                    page, {"site": {}, "rule": rule, "action": "signin"})
                self.assertEqual(status, "failed")
                self.assertIn("Turnstile", message)
                self.assertTrue(page.sign_clicked)

    def test_hidden_captcha_markup_does_not_count_as_visible(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = _FakePage()
                page.captcha_visible = False
                html = '<div class="site-cap">请完成人机验证</div>'
                self.assertFalse(module._site_captcha_visible(page, html))
                page.captcha_visible = True
                self.assertTrue(module._site_captcha_visible(page, html))

    def test_failed_cookie_import_falls_back_to_account_login(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = _FakePage()
                page.url = "https://piggo.me/calendar"
                page.html = "<html><body>日历</body></html>"
                page.context.fail_add_cookies = True

                def goto_hook(url):
                    if url.endswith("/calendar") and not page.auth_clicked:
                        page.url = "https://piggo.me/login"
                        page.html = "<html><body>用户登录</body></html>"
                    else:
                        page.url = url
                        page.html = "<html><body>日历</body></html>"

                def auth_click():
                    page.auth_clicked = True
                    page.url = "https://piggo.me/calendar"
                    page.html = "<html><body>今日已签到</body></html>"

                page.goto_hook = goto_hook
                page.username_visible = True
                page.password_visible = True
                page.password_form_action = "https://piggo.me/login"
                page.auth_submit_visible = True
                page.auth_on_click = auth_click
                rule = dict(module.DEFAULT_RULE, ad_selector="")
                status, message = module._browser_flow(
                    page,
                    {"site": {"cookie": "bad=1", "username": "demo-user",
                              "password": "demo-pass"},
                     "rule": rule, "action": "signin"})
                self.assertEqual(status, "already", message)
                self.assertTrue(page.auth_clicked)
                self.assertIn(("username", "demo-user"), page.filled)
                self.assertIn(("password", "demo-pass"), page.filled)

    def test_login_page_fills_credentials_and_enters_calendar(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = _FakePage()
                page.url = "https://piggo.me/calendar"
                page.html = "<html><body>日历</body></html>"

                def goto_hook(url):
                    if url.endswith("/calendar") and not page.auth_clicked:
                        page.url = "https://piggo.me/login"
                        page.html = "<html><body>用户登录</body></html>"
                    else:
                        page.url = url
                        page.html = "<html><body>日历</body></html>"

                def auth_click():
                    page.auth_clicked = True
                    page.url = "https://piggo.me/calendar"
                    page.html = "<html><body>日历</body></html>"

                page.goto_hook = goto_hook
                page.username_visible = True
                page.password_visible = True
                page.password_form_action = "https://piggo.me/login"
                page.auth_submit_visible = True
                page.auth_on_click = auth_click
                def sign_click():
                    page.sign_clicked = True
                    page.html = "<html><body>签到成功</body></html>"

                page.sign_on_click = sign_click
                rule = dict(module.DEFAULT_RULE, ad_selector="")
                status, message = module._browser_flow(
                    page,
                    {"site": {"username": "demo-user", "password": "demo-pass"},
                     "rule": rule, "action": "signin"})
                self.assertEqual(status, "success", message)
                self.assertIn(("username", "demo-user"), page.filled)
                self.assertIn(("password", "demo-pass"), page.filled)
                self.assertTrue(page.auth_clicked)
                self.assertTrue(page.sign_clicked)

    def test_locked_page_requires_password_only(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = _FakePage()
                page.url = "https://piggo.me/calendar"
                page.html = "<html><body>日历</body></html>"

                def goto_hook(url):
                    if url.endswith("/calendar") and not page.auth_clicked:
                        page.url = "https://piggo.me/locked"
                        page.html = "<html><body>页面已锁定</body></html>"
                    else:
                        page.url = url
                        page.html = "<html><body>日历</body></html>"

                def auth_click():
                    page.auth_clicked = True
                    page.url = "https://piggo.me/calendar"
                    page.html = "<html><body>今日已签到</body></html>"

                page.goto_hook = goto_hook
                page.password_visible = True
                page.auth_submit_visible = True
                page.auth_on_click = auth_click
                rule = dict(module.DEFAULT_RULE, ad_selector="")
                status, message = module._browser_flow(
                    page,
                    {"site": {"password": "demo-pass"}, "rule": rule, "action": "signin"})
                self.assertEqual(status, "already", message)
                self.assertIn(("password", "demo-pass"), page.filled)

    def test_challenge_returns_clear_failure(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = self._calendar_page("<html><body>Just a moment...</body></html>")
                rule = dict(module.DEFAULT_RULE, ad_selector="", challenge_wait=1)
                status, message = module._browser_flow(
                    page, {"site": {}, "rule": rule, "action": "signin"})
                self.assertEqual(status, "failed")
                self.assertIn("安全验证", message)

    def test_confirmed_calendar_opens_one_same_origin_ad(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = self._calendar_page()
                page.ad_href = "https://piggo.me/adredir.php?ad=1"
                rule = dict(module.DEFAULT_RULE)
                status, message = module._browser_flow(
                    page, {"site": {}, "rule": rule, "action": "signin"})
                self.assertEqual(status, "success")
                self.assertIn("广告已打开", message)
                self.assertEqual(len(page.context.tabs), 1)
                self.assertTrue(page.context.tabs[0].closed)

    def test_external_ad_link_is_not_opened(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                page = self._calendar_page("<html><body>今日已签到</body></html>")
                page.ad_href = "https://evil.example/adredir.php"
                rule = dict(module.DEFAULT_RULE)
                status, message = module._browser_flow(
                    page, {"site": {}, "rule": rule, "action": "signin"})
                self.assertEqual(status, "already")
                self.assertIn("未找到或不符合", message)
                self.assertEqual(page.context.tabs, [])

    def test_core_module_runner_passes_piggo_account_and_rule(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                captured = {}

                class FakeAPI:
                    class SignContext:
                        def __init__(self, site, timeout=30, proxies=None, logger=None, rule=None):
                            captured["site"] = dict(site)
                            captured["rule"] = dict(rule or {})

                    @staticmethod
                    def domain_matches(url, site_url):
                        return str(site_url or "").lower() == "piggo.me"

                    @staticmethod
                    def sign_via_module(module, site, context):
                        captured["module"] = module.__name__
                        return True, "本地浏览器：签到成功"

                site = {"url": "https://piggo.me/", "domain": "piggo.me",
                        "username": "demo-user", "password": "demo-pass"}
                with mock.patch.object(core, "_sites_api", return_value=FakeAPI):
                    result = core.run_site_module(site, rule=core.resolve_rule(site, {}))
                self.assertIsNotNone(result)
                self.assertEqual(result.status, "success")
                self.assertEqual(captured["module"], "Piggo")
                self.assertEqual(captured["site"]["username"], "demo-user")
                self.assertEqual(captured["site"]["password"], "demo-pass")
                self.assertEqual(captured["rule"]["path"], "/calendar")
                self.assertFalse(bool(captured["rule"].get("skip_activity")))
                self.assertEqual(captured["rule"]["activity_engine"], "playwright")
                self.assertEqual(captured["rule"]["activity_path"], "/user?tab=home")

    def test_piggo_signin_requires_cookie_or_credentials(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                class Ctx:
                    timeout = 30
                    proxies = None
                    logger = None
                    rule = {}
                ok, message = module.Piggo().signin(
                    {"url": "https://piggo.me/"}, Ctx())
                self.assertFalse(ok)
                self.assertIn("Cookie", message)

    def test_isolated_worker_receives_credentials_via_stdin_only(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                captured = {}

                class FakeProcess:
                    pid = 12345
                    stdin = None
                    stdout = None

                    def __init__(self, args, **kwargs):
                        captured["args"] = list(args)
                        captured["kwargs"] = kwargs
                        self.returncode = 0

                    def communicate(self, data=None, timeout=None):
                        captured["input"] = data
                        output = "\n".join([
                            'PIGGO_BROWSER:{"stage":"启动浏览器","result":null}',
                            'PIGGO_BROWSER:{"stage":"签到及广告处理结束","result":'
                            '{"status":"success","message":"本地浏览器：签到成功"}}',
                            'PIGGO_BROWSER:{"stage":"完成","result":'
                            '{"status":"success","message":"本地浏览器：签到成功"}}',
                        ])
                        return output, ""

                    def poll(self):
                        return 0

                    def wait(self, timeout=None):
                        return 0

                    def kill(self):
                        pass

                payload = {"site": {"password": "secret-pass", "cookie": "c=1"},
                           "rule": {"path": "/calendar"}, "action": "signin"}
                with mock.patch.object(module.subprocess, "Popen", FakeProcess), \
                        mock.patch.object(module, "_kill_process_tree"):
                    status, message = module._run_isolated(payload, timeout=180)
                self.assertEqual(status, "success")
                self.assertIn("签到成功", message)
                self.assertIn("--piggo-browser-worker", captured["args"])
                self.assertNotIn("secret-pass", " ".join(captured["args"]))
                self.assertIn("secret-pass", captured["input"])

    def test_timeout_preserves_confirmed_success(self):
        for module in self.modules:
            with self.subTest(module=module.__name__):
                class FakeProcess:
                    pid = 12345
                    stdin = None
                    stdout = None

                    def __init__(self, *args, **kwargs):
                        self.returncode = 0
                        self.calls = 0

                    def communicate(self, data=None, timeout=None):
                        self.calls += 1
                        if self.calls == 1:
                            raise subprocess.TimeoutExpired("worker", timeout)
                        output = ('PIGGO_BROWSER:{"stage":"签到及广告处理结束",'
                                  '"result":{"status":"success","message":"本地浏览器：签到成功"}}')
                        return output, ""

                    def poll(self):
                        return 0

                    def wait(self, timeout=None):
                        return 0

                    def kill(self):
                        pass

                with mock.patch.object(module.subprocess, "Popen", FakeProcess), \
                        mock.patch.object(module, "_kill_process_tree"):
                    status, message = module._run_isolated({}, timeout=1)
                self.assertEqual(status, "success")
                self.assertIn("整体超时", message)
                self.assertIn("魔力到账未核实", message)


if __name__ == "__main__":
    unittest.main()
