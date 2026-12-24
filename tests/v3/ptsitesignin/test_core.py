"""core.py 回归测试：不依赖 MoviePilot 运行时。"""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = next((parent for parent in Path(__file__).resolve().parents
              if (parent / "package.json").is_file() and (parent / "plugins.v2").is_dir()),
             Path(__file__).resolve().parents[1])
# 本仓库 V2/V3 两份都有；提交官方仓库时只有 plugins.v3，所以按实际存在的目录取
PLUGIN_DIRS = tuple(directory for directory in (
    ROOT / "plugins.v2" / "ptsitesignin",
    ROOT / "plugins.v3" / "ptsitesignin",
) if directory.is_dir())


def load_core(directory: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, directory / "core.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


CORES = [load_core(directory, f"ptsignin_core_{index}")
         for index, directory in enumerate(PLUGIN_DIRS)]


# Cloudflare「Just a moment...」交互挑战页（真实抓取自 audiences.me/attendance.php）
CF_INTERSTITIAL_HTML = (
    "<html><head><title>Just a moment...</title></head><body>"
    "<script>window._cf_chl_opt={cvId:'3'};var s='/cdn-cgi/challenge-platform"
    "/h/b/orchestrate/chl_page/v1';</script></body></html>")
# 挑战放行后的真实签到页（GET 即完成签到，页面同时含「签到成功」与「已连续签到 N 天」）
REAL_ATTENDANCE_HTML = (
    "<html><body>签到成功！您已连续签到 3 天，获得 22 粒爆米花</body></html>")
# 观众签到页未签到状态（正文取自站点实际页面：每日签到卡片 + Turnstile 人机验证）
AUDIENCES_PENDING_HTML = (
    "<html><head><title>Audiences :: 签到 - Powered by NexusPHP</title></head><body>"
    "<div>每日签到</div><p>完成人机验证即可领取今日爆米花奖励</p>"
    "<div>人机验证</div><p>验证通过后将自动完成签到</p>"
    "<div class=\"cf-turnstile\" data-sitekey=\"0x4AAAAAA\"></div>"
    "<script src=\"https://challenges.cloudflare.com/turnstile/v0/api.js\"></script>"
    "</body></html>")
# 签到完成状态
AUDIENCES_SIGNED_HTML = (
    "<html><head><title>Audiences :: 签到 - Powered by NexusPHP</title></head><body>"
    "<div>今日已签到</div><p>已获得 22 粒爆米花</p></body></html>")
# 签到成功后站点可能跳转到的首页（正文取自插件日志）
AUDIENCES_HOME_HTML = (
    "<html><head><title>Audiences - Powered by NexusPHP</title></head><body>"
    "上一页 下一页 返回顶部 签到 收件箱 发件箱</body></html>")
# Cookie 失效时 NexusPHP 会把 attendance.php 302 到 login.php?returnto=attendance.php
LOGIN_PAGE_HTML = (
    "<html><head><title>Audiences :: 登录 - Powered by NexusPHP</title></head><body>"
    "<form action=\"takelogin.php\" method=\"post\">"
    "<input name=\"username\"><input name=\"password\" type=\"password\">"
    "<a href=\"login.php?returnto=attendance.php\">登录</a></form></body></html>")
AUDIENCES_SITE = {"url": "https://audiences.me", "cookie": "a=1; b=2", "ua": ""}


def make_stub_signer(core, responses):
    """返回一个不联网的 BrowserlessSigner，按顺序吐出预置响应。"""
    class _StubSigner(core.BrowserlessSigner):
        def __init__(self):
            # 不联网：只补齐 request_timeout() 需要的属性，_request 由下面的桩接管
            self.endpoint = "https://example.test/bql"
            self.token = "token"
            self.timeout = 100
            self.responses = list(responses)
            self.calls = []
            self.queries = []
            self.endpoints = []

        def _request(self, variables, operation, query, **kwargs):
            self.calls.append((operation, dict(variables)))
            self.queries.append(query)
            self.endpoints.append(kwargs.get("endpoint"))
            return self.responses.pop(0)

    return _StubSigner()


def inject_payload(after_html, verify_html=None, diag=None, goto=200):
    """第二段（CheckInSubmit）的预置响应：注入脚本现场诊断 + 提交后的页面。

    第二段一定会重新 goto 打开签到页（复用会话拿到的也是新页面），所以这里默认带上导航状态。
    """
    state = {"token": True, "src": "solve", "len": 1180, "cb": None, "cands": [],
             "called": None, "form": False, "act": "callback-absent", "post": None,
             "still": True, "turnstile": True, "inputs": 0, "widget": True, "frames": 2,
             "text": "每日签到 完成人机验证即可领取今日爆米花奖励"}
    if diag:
        state.update(diag)
    body = json.dumps(state, ensure_ascii=False)
    payload = {
        "submit": {"value": body},
        "autoDiag": {"value": body},
        "response": {"value": None},
        "after": {"html": after_html},
    }
    if goto is not None:
        payload["goto"] = {"status": goto}
    if verify_html is not None:
        payload["verify"] = {"status": 200}
        payload["verifyPage"] = {"html": verify_html}
    return payload


def browser_flow_state(*, actionable=False, already=False, skip=False, login=False,
                       step_up=False, locked=False, disabled=False, present=True,
                       text="签到 · +10", url="https://signin.example.test/calendar",
                       calendar=None):
    state = {
        "url": url,
        "title": "示例站点",
        "login": login,
        "locked": locked,
        "stepUp": step_up,
        "control": {
            "found": present,
            "present": present,
            "disabled": disabled,
            "text": text,
            "already": already,
            "skip": skip,
            "actionable": actionable,
        },
    }
    if calendar is not None:
        state["calendar"] = dict(calendar)
    return state


def browser_flow_value(payload):
    return json.dumps(payload, ensure_ascii=False)


DEDICATED_BROWSER_FLOW_RULE = {
    "engine": "playwright",
    "cookie_mode": "browser",
    "path": "/calendar",
    "submit_method": "dom_click",
    "submit_selector": ".cal-att-pill.act",
    "submit_text": "签到",
    "playwright_state_selector": ".cal-att-pill",
    "playwright_already_texts": ["已签到", "今日已签到", "今天已签到", "已簽到"],
    "playwright_skip_texts": ["补签", "補簽"],
    "captcha_response_path": "/v1/web/calendar/attendance",
    "playwright_captcha_token_selector": "input[name='cf-turnstile-response']",
    "playwright_captcha_wait": 30000,
    "playwright_wait_for_ready": True,
    "playwright_ready_wait": 20000,
    "playwright_calendar_selector": ".cal-wrap",
    "playwright_calendar_loading_selector": ".cal-wrap[aria-busy='true']",
    "playwright_page_ready_selector": (
        ".cal-att-pill, .cal-wrap:not([aria-busy='true']), "
        "input[name='username'], form.step-up input[name='password'], "
        ".denied-page, #idle-lock-title"
    ),
    "browser_auth_mode": "login_and_unlock",
    "browser_login_url": "/login?redirect=/calendar",
    "browser_login_username_selector": "input[name='username']",
    "browser_login_password_selector": "input[name='password']",
    "browser_login_submit_selector": "button.btn",
    "browser_unlock_password_selector": "form.step-up input[name='password']",
    "browser_unlock_submit_selector": "form.step-up button[type='submit']",
    "browserless_fallback_mode": "piggo",
    "browserless_auth_wait": 12000,
    "browserless_click_wait": 8000,
    "browserless_calendar_wait": 20000,
    "solve_timeout": 60000,
    "reconnect_wait": 60000,
    "auto_wait": 30000,
}


class CoreRegressionTests(unittest.TestCase):
    def setUp(self):
        self.core = CORES[0]
        self.audiences = self.core.DEFAULT_RULES["audiences.me"]

    def test_v2_and_v3_core_load(self):
        for core in CORES:
            self.assertIn("audiences.me", core.DEFAULT_RULES)
            self.assertEqual(core.DEFAULT_RULES["audiences.me"]["engine"], "browserless")

    def test_audiences_success_not_misreported_as_already(self):
        html = "<html><body>签到成功！您已连续签到 3 天，获得 22 粒爆米花</body></html>"
        result = self.core.judge_http(html, self.audiences)
        self.assertEqual(result.status, "success")
        self.assertIn("22", result.message)

    def test_audiences_already_message(self):
        result = self.core.judge_http("<html><body>您今天已经签到过了</body></html>",
                                      self.audiences)
        self.assertEqual(result.status, "already")

    def test_audiences_preset_waits_for_page_auto_submit(self):
        # 打开 /attendance.php 后一次 solve 处理进站 Cloudflare 挑战；solve 只生成 token，
        # 不会触发站点回调，所以 submit_method=auto 补一次显式提交把签到真正发出去。
        self.assertEqual(self.audiences["mode"], "cloudflare")
        self.assertEqual(self.audiences["submit_method"], "auto")
        self.assertEqual(self.audiences["auto_wait"], 30000)
        self.assertEqual(self.audiences["solve_count"], 1)
        self.assertEqual(self.audiences["solve_timeout"], 40000)
        self.assertEqual(self.audiences["cloudflare_wait"], 15)
        self.assertEqual(self.audiences["wait"], 15000)
        self.assertNotIn("solve2_timeout", self.audiences)
        self.assertNotIn("solve2_wait", self.audiences)
        self.assertEqual(self.audiences["verify_success_path"], "/attendance.php")
        self.assertEqual(self.audiences["verify_wait"], 15000)
        self.assertNotIn("submit_selector", self.audiences)
        self.assertIn("签到成功", self.audiences["success_keywords"])
        self.assertIn("已签到", self.audiences["already_keywords"])
        self.assertTrue(self.audiences["pending_keywords"])

    def test_success_is_checked_before_default_already_pattern(self):
        result = self.core.judge_http("<html><body>签到成功，您已连续签到 12 天</body></html>", {})
        self.assertEqual(result.status, "success")

    def test_visible_already_wins_over_script_success_branch(self):
        html = ("<html><body>您今天已经签到过了</body>"
                "<script>function f(){return '签到成功';} var state='success';</script></html>")
        result = self.core.judge_http(html, {})
        self.assertEqual(result.status, "already")

    def test_script_only_state_success_fallback(self):
        html = "<html><head><script>var state='success';</script></head><body>loading</body></html>"
        result = self.core.judge_http(html, {})
        self.assertEqual(result.status, "success")

    def test_cloudflare_page(self):
        result = self.core.judge_http("<html><title>Just a moment...</title></html>", {})
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.challenge, "cloudflare")

    def test_turnstile_page_asks_for_browser_engine(self):
        result = self.core.judge_http(AUDIENCES_PENDING_HTML, {})
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.challenge, "cloudflare")

    def test_turnstile_page_with_success_text_wins(self):
        html = ("<html><body>签到成功<div class=\"cf-turnstile\"></div>"
                "<script src=\"https://challenges.cloudflare.com/turnstile/v0/api.js\"></script>"
                "</body></html>")
        result = self.core.judge_http(html, {})
        self.assertEqual(result.status, "success")

    def test_page_hint_includes_snippet_for_long_page(self):
        filler = "页头" * 80
        hint = self.core.page_hint("<html><body>" + filler
                                   + " 验证通过后将自动完成签到</body></html>")
        self.assertIn("片段「", hint)
        self.assertIn("自动完成签到", hint)

    def test_captcha_page(self):
        result = self.core.judge_http("<html><body>请输入验证码</body></html>", {})
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.challenge, "captcha")

    def test_cookie_invalid_page(self):
        result = self.core.judge_http("<html><body>请先登录</body></html>", {})
        self.assertEqual(result.status, "failed")
        self.assertIn("Cookie", result.message)

    def test_json_success_already_and_failure(self):
        success = self.core.judge_http('{"state":"success","message":"签到成功"}', {})
        self.assertEqual(success.status, "success")
        already = self.core.judge_http('{"state":"fail","message":"您今天已经签到过了"}', {})
        self.assertEqual(already.status, "already")
        failed = self.core.judge_http('{"state":"fail","message":"服务器繁忙"}', {})
        self.assertEqual(failed.status, "failed")

    def test_extract_bonus(self):
        self.assertIn("22", self.core.extract_bonus("签到成功，获得 22 粒爆米花", {}))
        self.assertIn("30", self.core.extract_bonus("签到已得 30 魔力值", {}))

    def test_message_bonus_skips_trailing_operational_notes(self):
        cases = (
            ("签到成功（获得 65 魔力值）（已自动改用 Browserless 通过未匹配到签到结果）",
             "获得 65 魔力值"),
            ("签到成功（获得 20 粒爆米花）（/index.php?action=addbonus）",
             "获得 20 粒爆米花"),
            ("签到成功（65,）（回读签到页确认）", "获得 65"),
            ("签到成功（+10）（签到入口 /signin.php）", "获得 10"),
            ("签到成功（获得 65 魔力值）；已自动改用 Browserless 通过验证",
             "获得 65 魔力值"),
            ("签到成功（获得 20 粒爆米花）；签到入口 /index.php?action=addbonus",
             "获得 20 粒爆米花"),
        )
        for core in CORES:
            with self.subTest(core=core.__name__):
                for message, expected in cases:
                    self.assertEqual(core.message_bonus(message), expected)

    def test_message_bonus_accepts_normalized_stored_value(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                self.assertEqual(core.message_bonus("获得 65 魔力值"), "获得 65 魔力值")
                self.assertEqual(core.message_bonus("已自动改用 Browserless"), "")

    def test_classify_browserless_keywords(self):
        rule = {"success_keywords": ["签到成功"], "already_keywords": ["已签到"]}
        success = self.core.classify("<html><body>签到成功，获得 5 魔力值</body></html>", rule)
        self.assertEqual(success.status, "success")
        already = self.core.classify("<html><body>今天已签到</body></html>", rule)
        self.assertEqual(already.status, "already")

    def test_resolve_rule_host_and_site_id(self):
        site = {"id": "5", "url": "https://www.audiences.me"}
        preset = self.core.resolve_rule(site, {})
        self.assertEqual(preset["engine"], "browserless")
        self.assertEqual(preset["path"], "/attendance.php")
        self.assertEqual(self.core.resolve_rule(site, {"audiences.me": {"path": "/signin.php"}})["path"],
                         "/signin.php")
        self.assertEqual(self.core.resolve_rule(site, {"5": {"path": "/id.php"}})["path"], "/id.php")

    def test_validate_rule_rejects_external_path(self):
        with self.assertRaises(ValueError):
            self.core.validate_rule({"engine": "http", "path": "https://evil.example/"})
        with self.assertRaises(ValueError):
            self.core.validate_rule({"engine": "browserless", "mode": "open_page", "path": "//evil"})

    def test_cookie_objects_and_bql_endpoint(self):
        cookies = self.core.cookie_objects("a=1; b=2", "https://audiences.me/attendance.php")
        self.assertEqual([cookie["name"] for cookie in cookies], ["a", "b"])
        self.assertTrue(all(cookie["secure"] for cookie in cookies))
        self.assertEqual(self.core.bql_endpoint("https://example.com", "tok"),
                         "https://example.com/stealth/bql?token=tok")
        with self.assertRaises(ValueError):
            self.core.bql_endpoint("", "tok")
        # 私有部署：根地址自动补 /stealth/bql；完整端点原样保留；Token 可留空
        self.assertEqual(self.core.bql_endpoint("http://192.168.1.10:3000"),
                         "http://192.168.1.10:3000/stealth/bql")
        self.assertEqual(self.core.bql_endpoint("http://192.168.1.10:3000/chromium/bql", "k"),
                         "http://192.168.1.10:3000/chromium/bql?token=k")
        self.assertEqual(self.core.bql_endpoint("https://self.host:3000/stealth"),
                         "https://self.host:3000/stealth/bql")
        # 自建无鉴权：会话地址原样返回，不追加空 token
        self.assertEqual(self.core.session_endpoint("http://192.168.1.10:3000/e/abc/bql", ""),
                         "http://192.168.1.10:3000/e/abc/bql")

    def test_parse_rules(self):
        rules = self.core.parse_rules('{"Audiences.ME": {"path": "/x"}}')
        self.assertIn("audiences.me", rules)
        with self.assertRaises(ValueError):
            self.core.parse_rules("{bad json")


    def test_cloudflare_interstitial_detection(self):
        interstitial = ("<html><head><title>Just a moment...</title></head><body>"
                        "<script>window._cf_chl_opt={cvId:'3'};var s='/cdn-cgi/"
                        "challenge-platform/h/b/orchestrate/chl_page/v1';</script></body></html>")
        # 正常页面里的 Turnstile 组件（含 challenge-platform）不能当成卡在挑战页
        turnstile = ("<html><body><div class='cf-turnstile' data-sitekey='k'></div>"
                     "<script src='https://challenges.cloudflare.com/turnstile/v0/api.js'>"
                     "</script></body></html>")
        real = "<html><body>签到成功！您已连续签到 3 天</body></html>"
        self.assertTrue(self.core.cloudflare_pending(interstitial))
        self.assertFalse(self.core.cloudflare_pending(turnstile))
        self.assertFalse(self.core.cloudflare_pending(real))
        self.assertFalse(self.core.cloudflare_pending(""))

    def test_cloudflare_wait_ms_defaults_and_clamps(self):
        self.assertEqual(self.core.cloudflare_wait_ms({"mode": "cloudflare"}), 10000)
        self.assertEqual(self.core.cloudflare_wait_ms({"cloudflare_wait": "20"}), 20000)
        self.assertEqual(self.core.cloudflare_wait_ms({"cloudflare_wait": 1}), 3000)
        self.assertEqual(self.core.cloudflare_wait_ms({"cloudflare_wait": 999}), 45000)
        self.assertEqual(self.core.cloudflare_wait_ms({"cloudflare_wait": "bad"}), 10000)

    def test_navigation_ok_handles_cloudflare_challenge_status(self):
        interstitial = "<html><title>Just a moment...</title>_cf_chl_opt</html>"
        real = "<html><body>签到成功</body></html>"
        self.assertTrue(self.core.navigation_ok("cloudflare", 200, real))
        self.assertFalse(self.core.navigation_ok("cloudflare", 403, interstitial))
        # 挑战已自动放行：goto 记录的仍是挑战页的 403，但页面已是真实页面
        self.assertTrue(self.core.navigation_ok("cloudflare", 403, real))
        self.assertTrue(self.core.navigation_ok("cloudflare", 503, real))
        self.assertFalse(self.core.navigation_ok("open_page", 403, real))
        self.assertFalse(self.core.navigation_ok("cloudflare", None, real))

    def test_activity_text_unescapes_html_entities(self):
        # 站点源码里常把 < 写成 &lt;：「2026-10-17 03:52:21 ( &lt; 1分前 )」
        html = ("<html><body><div>最近动向：2026-10-17 03:52:21 "
                "(&lt; 1分前)</div></body></html>")
        found = self.core.extract_activity(html)
        self.assertIn("2026-10-17 03:52:21", found["last_seen"])
        self.assertNotIn("&lt;", found["last_seen"])
        self.assertEqual(self.core.plain_text("&lt;1分前&gt; &amp; &quot;签到成功&quot;"),
                         '<1分前> & "签到成功"')
        self.assertEqual(self.core.page_text("<div>a &lt; b &amp; c</div>"), "a < b & c")

    def test_btschool_preset_two_step(self):
        # 学校：和 thsrite 的站点模块一致——先看首页有没有「每日签到」入口，
        # 没有就是已签到；有就访问 addbonus，入口消失即签到成功
        rule = self.core.resolve_rule({"url": "https://pt.btschool.club/", "cookie": "c=1"}, {})
        self.assertEqual(rule["engine"], "http")
        self.assertEqual(rule["method"], "GET")
        self.assertEqual(rule["path"], "/index.php")
        self.assertEqual(rule["absent_keywords"], ["每日签到"])
        self.assertEqual(rule["absent_status"], "already")
        self.assertEqual(rule["signin_path"], "/index.php?action=addbonus")
        self.assertEqual(rule["signin_absent_status"], "success")
        # 第二段页面上入口消失 → 判成功（用 signin_absent_status 覆盖 absent_status）
        probe = dict(rule, absent_status=rule["signin_absent_status"])
        self.assertEqual(
            self.core.judge_http("<html><body>首页 论坛 魔力值</body></html>", probe).status,
            "success")

    def test_summarize_records_separates_uncertain_and_missing(self):
        rows = [
            {"site": "A", "status": "success", "message": "签到成功"},
            {"site": "B", "status": "already", "message": "今日已签到"},
            {"site": "C", "status": "failed", "message": "Cookie 无效或已过期"},
            {"site": "D", "status": "failed",
             "message": "签到后二次核验未显示签到成功状态；诊断：…"},
            {"site": "E", "status": "login", "message": "成功（已换用新 Cookie）"},
        ]
        summary = self.core.summarize_records(rows, ["A", "B", "C", "D", "E", "F"])
        self.assertEqual(summary["total"], 5)
        self.assertEqual(summary["success"], 3)     # success / already / login
        self.assertEqual(summary["failed"], 1)      # Cookie 失效这类明确失败
        self.assertEqual(summary["uncertain"], 1)   # 二次核验没确认 → 需要人工核对
        self.assertEqual(summary["missing"], 1)     # 选了 F 但没有记录

    def test_record_meta_marks_uncertain_failure(self):
        self.assertEqual(self.core.record_meta({"status": "failed", "transient": True})["label"],
                         "未确认")
        self.assertEqual(self.core.record_meta(
            {"status": "failed", "message": "Browserless 请求超时（响应丢失）"})["label"], "未确认")
        self.assertEqual(self.core.record_meta(
            {"status": "failed", "message": "Cookie 无效或已过期"})["label"], "签到失败")
        self.assertEqual(self.core.record_meta({"status": "already"})["label"], "今日已签到")
        self.assertEqual(self.core.record_meta({"status": "login"})["label"], "登录成功")

    def test_dual_record_enters_both_sections(self):
        dual = {"site": "观众", "status": "success", "dual": True}
        self.assertTrue(self.core.is_login_record(dual))
        self.assertFalse(self.core.is_login_record({"site": "B", "status": "success"}))
        self.assertTrue(self.core.is_login_record({"site": "C", "status": "login"}))
        self.assertTrue(self.core.is_login_record({"site": "D", "status": "login_failed"}))
        # 1.4.0 之前的记录没有 dual 标记：带了登录结论 / 最近动向同样算登录记录
        self.assertTrue(self.core.is_login_record(
            {"site": "E", "status": "success", "login": "成功（已换用新 Cookie）"}))
        self.assertTrue(self.core.is_login_record(
            {"site": "F", "status": "already", "activity": "2026-10-16 23:44:21"}))
        self.assertTrue(self.core.is_signin_record({"site": "观众", "status": "success", "dual": True}))
        self.assertFalse(self.core.is_signin_record({"site": "C", "status": "login"}))

    def test_group_and_count_records(self):
        rows = [{"site": "A", "status": "success"}, {"site": "B", "status": "failed"},
                {"site": "A", "status": "already"}]
        grouped = self.core.group_records_by_site(rows)
        self.assertEqual(list(grouped), ["A", "B"])          # 保持首次出现顺序
        self.assertEqual(len(grouped["A"]), 2)
        self.assertEqual(self.core.site_record_counts(rows), {"A": 2, "B": 1})

    def test_agsvpt_preset_uses_post_and_click_fallback(self):
        # AGSVPT 的签到页是个「立即签到」提交按钮：GET 不签到，必须 POST；
        # 自动回退到浏览器时要沿用这个按钮选择器与按钮文字。
        rule = self.core.resolve_rule({"url": "https://www.agsvpt.com/", "cookie": "c=1"}, {})
        self.assertEqual(rule["engine"], "http")
        self.assertEqual(rule["method"], "POST")
        self.assertEqual(rule["path"], "/attendance.php")
        self.assertTrue(rule["auto_fallback"])
        fallback = self.core.fallback_rule(rule, "captcha")
        self.assertEqual(fallback["engine"], "browserless")
        self.assertEqual(fallback["mode"], "open_page")
        self.assertIn("立即签到", fallback["submit_text"])
        self.assertIn("button", fallback["submit_selector"])

    def test_extract_activity_ignores_bare_dates(self):
        # 种子列表 / 公告里的裸日期到处都是，不能当成「最近动向」（以前会误报 2026-09-18）
        self.assertEqual(self.core.extract_activity(
            "<html><body>种子 2026-09-18 某电影 2026-09-17 另一部</body></html>"), {})
        self.assertEqual(self.core.extract_activity("<html><body>2026-09-18</body></html>"), {})

    def test_extract_activity_prefers_relative_suffix(self):
        # 皇后的用户页：加入日期在前、最近动向在后，两个时间都在附近，必须取后面的那个
        html = ("<table><tr><td>加入日期</td><td>2025-10-01 23:57:35 (1年0月前,54周)</td></tr>"
                "<tr><td>最近动向</td><td>2026-10-18 21:19:12 (40分钟前)</td></tr>"
                "<tr><td>目前IP</td><td>5.180.78.12</td></tr></table>")
        info = self.core.extract_activity(html)
        self.assertTrue(info["last_seen"].startswith("2026-10-18 21:19:12"), info)
        # 页面里另有一处「最近动向」跟着旧日期（公告/说明），也要取带「(x分钟前)」的那个
        noisy = ("<div>最近动向说明：2026-05-06 00:00:00</div>"
                 "<div>最近动向</div><div>2026-10-18 21:19:12 (40分钟前)</div>")
        info = self.core.extract_activity(noisy)
        self.assertTrue(info["last_seen"].startswith("2026-10-18 21:19:12"), info)

    def test_extract_activity_picks_nearest_keyword_time(self):
        # 关键词后面没时间就换下一个关键词，并取距离最近的那个
        found = self.core.extract_activity(
            "<html><body>上次访问 未公开 上次签到：2026-10-16 23:44:21</body></html>")
        self.assertEqual(found["keyword"], "上次签到")
        self.assertEqual(found["last_seen"], "2026-10-16 23:44:21")
        # 新增的关键词（最后活跃 / 最近访问）也能命中
        self.assertEqual(self.core.extract_activity(
            "<html><body>最后活跃于 2026-10-17 08:00:12</body></html>")["last_seen"],
            "2026-10-17 08:00:12")

    def test_cookie_uid_decodes_nexusphp_cookie(self):
        self.assertEqual(self.core.cookie_uid("c_secure_uid=Mjk1NTI%3D; c_secure_pass=x"), "29552")
        self.assertEqual(self.core.cookie_uid("c_secure_uid=abc"), "")
        self.assertEqual(self.core.cookie_uid(""), "")

    def test_discover_signin_path_from_index_links(self):
        html = ('<html><body><a href="/index.php">首页</a>'
                '<a href="/torrents.php">种子</a>'
                '<a href="https://other.example/attendance.php">签到</a>'
                '<a href="javascript:void(0)">签到</a>'
                '<a href="/signin.php?from=nav">每 日 签 到</a></body></html>')
        # 跨域、javascript: 链接丢掉，只认同站的「签到」入口
        self.assertEqual(self.core.discover_signin_path(html, "https://pt.example/"),
                         "/signin.php?from=nav")
        self.assertEqual(self.core.discover_signin_path("<html><body>没有链接</body></html>",
                                                        "https://pt.example/"), "")
        self.assertEqual(self.core.same_site_path("https://pt.example/", "../x.php"), "/x.php")
        self.assertEqual(self.core.same_site_path("https://pt.example/", "#top"), "")

    def test_random_form_fields_picks_one_option(self):
        # 52pt 的 bakatest：隐藏 questionid + 两个 choice[]，随便挑一个
        html = ('<form><input type="hidden" name="questionid" value="450">'
                '<input type="checkbox" name="choice[]" value="8">'
                '<input type="checkbox" name="choice[]" value="4"></form>')
        fields = self.core.random_form_fields(html)
        self.assertEqual(fields["questionid"], "450")
        self.assertIn(fields["choice[]"], {"8", "4"})
        # U2 的四选一：随机挑一个提交按钮
        u2 = ('<form><input type="hidden" name="req" value="r1">'
              '<input type="hidden" name="hash" value="h1">'
              '<input type="submit" name="a" value="选项一">'
              '<input type="submit" name="b" value="选项二"></form>')
        picked = self.core.random_form_fields(u2)
        self.assertEqual(picked["req"], "r1")
        self.assertTrue({"a", "b"} & set(picked))

    def test_site_modules_loaded(self):
        # 插件目录 sites/ 下的模块应能自动发现（图片验证码 / 答题 / API Token 这几类站点）
        modules = self.core.load_site_modules()
        names = {getattr(module, "site_url", "") for module in modules}
        self.assertIn("hdsky.me", names)
        self.assertIn("tjupt.org", names)
        self.assertIn("htpt.cc", names)
        self.assertIn("0ff.cc", names)
        self.assertNotIn("m-team", names)   # 馒头交给「馒头保活」插件，这里不再处理
        self.assertIsNotNone(self.core.site_module_for("https://hdsky.me/"))
        self.assertIsNotNone(self.core.site_module_for("https://www.tjupt.org/"))
        self.assertIsNone(self.core.site_module_for("https://kp.m-team.cc/"))
        # 没有模块的站点返回 None，交给规则引擎
        self.assertIsNone(self.core.site_module_for("https://open.cd/"))

    def test_run_site_module_dispatch(self):
        fake = type("FakeModule", (), {
            "site_url": "fake-module.example",
            "signin": lambda self, site, ctx: (True, "签到成功"),
        })
        original = self.core._SITE_MODULES
        self.core._SITE_MODULES = [fake]
        try:
            result = self.core.run_site_module({"url": "https://fake-module.example/", "cookie": "c=1"})
            self.assertIsNotNone(result)
            self.assertEqual(result.status, "success")
            self.assertEqual(result.message, "签到成功")
            # 没 Cookie 时不执行
            missing = self.core.run_site_module({"url": "https://fake-module.example/"})
            self.assertEqual(missing.status, "failed")
        finally:
            self.core._SITE_MODULES = original

    def test_hddolby_already_preset(self):
        # 高清杜比：已签到时首页写「鲸币 [ 使用 ]: 131,943.3 (签到已得64)」
        rule = self.core.resolve_rule({"url": "https://www.hddolby.com/", "cookie": "c=1"}, {})
        self.assertEqual(rule["engine"], "http")
        self.assertEqual(rule["path"], "/attendance.php")
        self.assertTrue(rule["local_browser_fallback"])
        self.assertEqual(rule["submit_text"], "立即签到")
        self.assertIn("签到", rule["submit_selector"])
        signed = ('<html><body>HDDolby<br>鲸币 [ 使用 ]: 131,943.3 (签到已得64)'
                  '<br>分享率： 3.080 上传量： 101.83 GB</body></html>')
        self.assertEqual(self.core.classify(signed, rule).status, "already")
        # 没签过的页面不能误判
        pending = "<html><body>HDDolby 签到 鲸币 [ 使用 ]: 131,943.3</body></html>"
        self.assertNotEqual(self.core.classify(pending, rule).status, "already")

    def test_find_signin_form(self):
        # 签到页里是「点按钮」触发的表单：要能取出 action / method / 字段
        html = ('<html><body><div>每日签到</div>'
                '<form action="/attendance.php" method="post">'
                '<input type="hidden" name="site" value="1">'
                '<input type="submit" name="signin" value="立即签到"></form></body></html>')
        form = self.core.find_signin_form(html, "https://pt.example/")
        self.assertEqual(form["action"], "/attendance.php")
        self.assertEqual(form["method"], "POST")
        self.assertEqual(form["data"].get("signin"), "立即签到")
        self.assertEqual(form["data"].get("site"), "1")
        self.assertIsNone(self.core.find_signin_form(
            "<html><body>今日已签到</body></html>", "https://pt.example/"))

    def test_discover_signin_target_from_home_form(self):
        # 学校（BTSCHOOL）这种：首页上挂一个「每日签到」提交按钮，没有独立签到页
        home = ('<html><body><form method="post" action="/index.php">'
                '<input type="submit" name="signin" value="每日签到"></form></body></html>')
        self.assertEqual(self.core.discover_signin_target(home, "https://pt.example/"),
                         {"path": "/index.php", "method": "POST", "data": {"signin": "每日签到"}})
        # <button> 形式：文字取标签内容，没有 name 时不带 data
        home2 = ('<html><body><form method="post">'
                 '<button type="submit">每 日 签 到</button></form></body></html>')
        self.assertEqual(self.core.discover_signin_target(home2, "https://pt.example/"),
                         {"path": "/", "method": "POST"})
        # 没有签到表单时退回找链接
        home3 = '<html><body><a href="/signin.php">签到</a></body></html>'
        self.assertEqual(self.core.discover_signin_target(home3, "https://pt.example/"),
                         {"path": "/signin.php", "method": "GET"})
        # 普通登录表单不会被误认成签到入口
        home4 = ('<html><body><form method="post" action="/takelogin.php">'
                 '<input name="username"><input type="password" name="password">'
                 '<input type="submit" value="登录"></form></body></html>')
        self.assertEqual(self.core.discover_signin_target(home4, "https://pt.example/"), {})

    def test_hhanclub_calendar_preset(self):
        # 憨憨：日历式签到，点「签到」后当天按钮变「已领取」，奖励是「本次签到获得 N 个憨豆」
        rule = self.core.resolve_rule({"url": "https://hhanclub.net/", "cookie": "c=1"}, {})
        self.assertEqual(rule["engine"], "browserless")
        self.assertEqual(rule["path"], "/attendance.php")
        self.assertEqual(rule["submit_text"], "签到")
        page = ("<html><body><div>这是您的第80次签到，已连续签到80天，本次签到获得405个憨豆。</div>"
                "<button>已领取</button><button>签到</button></body></html>")
        result = self.core.classify(page, rule)
        self.assertEqual(result.status, "already")
        self.assertIn("获得405个憨豆", result.message)

    def test_sunny_api_rule_preset(self):
        # SUNNYPT 新版由专用 API 模块签到，规则引擎只负责分组和状态文案。
        url = "https://sunnypt.top/"
        rule = self.core.resolve_rule({"url": url, "cookie": "c=1"}, {})
        self.assertEqual(rule["engine"], "http", url)
        self.assertIsNotNone(self.core.site_module_for(url))

    def test_playwright_sign_without_helper(self):
        # 本机没有 Playwright 时返回 None，交给上层换引擎（不报错、不误判）
        self.assertIsNone(self.core.playwright_sign(
            {"url": "https://signin.example.test/", "cookie": "c=1"},
            {"engine": "playwright", "path": "/index.php"}))

    def test_tangpt_form_and_playlet_image_rules(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                tangpt = core.resolve_rule(
                    {"url": "https://www.tangpt.top/", "cookie": "c=1"}, {})
                self.assertEqual(tangpt["engine"], "http")
                self.assertEqual(tangpt["method"], "POST")
                self.assertEqual(tangpt["path"], "/attendance.php")
                self.assertIn("attendance.php", tangpt["submit_selector"])
                self.assertIn("签到成功", tangpt["success_keywords"])
                self.assertIn("签到已得", tangpt["already_keywords"])
                pending = ('<html><body><a href="logout.php">退出</a>'
                           '<form action="attendance.php" method="post">'
                           '<input type="submit" value="立即签到"></form></body></html>')
                self.assertEqual(core.classify(pending, tangpt).status, "failed")
                done = ('<html><body><a href="logout.php">退出</a>'
                        '<div>签到成功，本次签到获得 15000 个魔力值</div></body></html>')
                self.assertEqual(core.classify(done, tangpt).status, "success")
                signed = '<html><body>[签到已得15000, 补签卡: 283]</body></html>'
                self.assertEqual(core.classify(signed, tangpt).status, "already")

                playlet = core.resolve_rule(
                    {"url": "https://playlet.cc/", "cookie": "c=1"}, {})
                self.assertEqual(playlet["engine"], "browserless")
                self.assertEqual(playlet["mode"], "image")
                self.assertEqual(playlet["path"], "/attendance.php")
                self.assertIn("imagestring", playlet["captcha_input_selector"])
                self.assertEqual(playlet["submit_method"], "click")
                self.assertEqual(playlet["verify_success_path"], "/attendance.php")
                self.assertEqual(playlet["verify_wait"], 15000)
                self.assertEqual(playlet["browserless_retry"], 2)

                opencd = core.resolve_rule(
                    {"url": "https://open.cd/", "cookie": "c=1"}, {})
                self.assertEqual(opencd["verify_success_path"], "/")
                self.assertEqual(opencd["submit_method"], "ajax")
                self.assertEqual(opencd["verify_wait"], 15000)
                self.assertEqual(opencd["browserless_retry"], 2)

                nature = core.resolve_rule(
                    {"url": "https://naturept.top/", "cookie": "c=1"}, {})
                self.assertEqual(nature["engine"], "browserless")
                self.assertEqual(nature["mode"], "image")
                self.assertEqual(nature["path"], "/attendance.php")
                self.assertIn("imagestring", nature["captcha_input_selector"])
                self.assertEqual(nature["submit_method"], "click")
                self.assertTrue(nature["require_absent_for_success"])
                self.assertEqual(nature["absent_keywords"], ["立即签到"])

                yinghua = core.resolve_rule(
                    {"url": "https://pt.yinghuapt.top/", "cookie": "c=1"}, {})
                self.assertEqual(yinghua["engine"], "browserless")
                self.assertEqual(yinghua["mode"], "image")
                self.assertEqual(yinghua["path"], "/attendance.php")
                self.assertIn("imagestring", yinghua["captcha_input_selector"])
                self.assertTrue(yinghua["require_absent_for_success"])
                self.assertIsNotNone(core.site_module_for(
                    "https://pt.yinghuapt.top/attendance.php"))

                kelu = core.resolve_rule(
                    {"url": "https://our.kelu.one/", "cookie": "c=1"}, {})
                self.assertEqual(kelu["engine"], "browserless")
                self.assertEqual(kelu["mode"], "image")
                self.assertEqual(kelu["path"], "/attendance.php")
                self.assertIn("imagestring", kelu["captcha_input_selector"])
                self.assertEqual(kelu["verify_wait"], 15000)
                self.assertEqual(kelu["browserless_retry"], 2)
                signed = (
                    "<html><head><title>Kelu :: 签到 - Powered by NexusPHP</title></head>"
                    "<body>[签到已得145, 补签卡: 0]<h2>签到成功</h2>"
                    "<p>本次签到获得 145 个魔力值</p></body></html>"
                )
                self.assertEqual(core.classify(signed, kelu).status, "success")

    def test_waf_page_is_treated_as_challenge(self):
        # 雷池（SafeLine）WAF 安全检测页：按挑战处理，交给浏览器重试
        waf = ("<html><head><title>安全检测</title></head><body>正在进行安全检测"
               "<div>安全检测能力由 雷池 WAF 驱动</div></body></html>")
        result = self.core.judge_http(waf, {})
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.challenge, "cloudflare")
        self.assertIn("WAF", result.message)
        self.assertTrue(self.core.cloudflare_pending(waf))

    def test_ptzone_post_rule(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.resolve_rule(
                    {"url": "https://www.ptzone.xyz/", "cookie": "c=1"}, {})
                self.assertEqual(rule["engine"], "http")
                self.assertEqual(rule["method"], "POST")
                self.assertEqual(rule["path"], "/attendance.php")
                self.assertIn("attendance.php", rule["submit_selector"])
                pending = ('<html><body><a href="logout.php">退出</a>'
                           '<form action="attendance.php" method="post">'
                           '<input type="submit" value="立即签到"></form></body></html>')
                self.assertEqual(core.classify(pending, rule).status, "failed")
                success = ('<html><body><a href="logout.php">退出</a>'
                           '<div>签到成功，本次签到获得 10 魔力值</div></body></html>')
                self.assertEqual(core.classify(success, rule).status, "success")
                already = '<html><body>今日已签到，请不要重复签到</body></html>'
                self.assertEqual(core.classify(already, rule).status, "already")

    def test_ttg_and_hdkyl_presets(self):
        # TTG：首页有绿色「已签到」就是签过了，否则取 token POST /signed.php（HTTP 就能签）
        ttg = self.core.resolve_rule({"url": "https://totheglory.im/", "cookie": "c=1"}, {})
        self.assertEqual(ttg["engine"], "http")
        self.assertEqual(ttg["path"], "/index.php")
        self.assertEqual(ttg["signin_path"], "/signed.php")
        self.assertEqual(ttg["signin_method"], "POST")
        self.assertTrue(ttg["signin_token_patterns"]["signed_timestamp"])
        self.assertTrue(ttg["signin_token_patterns"]["signed_token"])
        # 首页那段「已签到」标记 → already；普通首页 → 不误判
        signed = ('<html><body><b style="color:green;">已签到</b>'
                  '<script>signed_timestamp: "1700000000"</script></body></html>')
        self.assertEqual(self.core.judge_http(signed, ttg).status, "already")
        pending = ('<html><body>欢迎<script>signed_timestamp: "1700000000", '
                   'signed_token: "abc"</script></body></html>')
        self.assertEqual(self.core.judge_http(pending, ttg).status, "failed")
        for url in ("https://www.hdkyl.in/", "https://hdkyl.in/"):
            hdk = self.core.resolve_rule({"url": url, "cookie": "c=1"}, {})
            self.assertEqual(hdk["engine"], "browserless")
            # 签到入口在首页，点完跳雷池 WAF 检测页，等它放行后再读结果
            self.assertEqual(hdk["path"], "/index.php")
            self.assertEqual(hdk["submit_text"], "签到")
            self.assertEqual(hdk["wait"], 12000)

    def test_two_step_click_for_menu_items(self):
        # 菜单项要先点头像才渲染出来：pre_click 生成前置点击脚本，submit 里会带上
        self.assertEqual(self.core.pre_click_script('', '', 800), '')
        pre = self.core.pre_click_script('[class*=avatar]', '', 800)
        self.assertIn('avatar', pre)
        submit = self.core._submit_script('a', 'dom_click', submit_text='立即签到', pre_click=pre)
        self.assertIn('avatar', submit)
        self.assertIn('立即签到', submit)

    def test_sunnypt_api_rule_and_module(self):
        rule = self.core.resolve_rule(
            {"url": "https://sunnypt.top/", "cookie": "c=1"}, {})
        self.assertEqual(rule["engine"], "http")
        self.assertEqual(rule["path"], "/user/attendance")
        module = self.core.site_module_for("https://www.sunnypt.top/")
        self.assertIsNotNone(module)
        self.assertEqual(module.site_url, "sunnypt.top")
        self.assertTrue(module.authoritative)
        self.assertTrue(module.signin_is_login)

    def test_hhanclub_success_on_click(self):
        # 憨憨点完没有任何提示，只有按钮变「已领取」：点到就算成功，没点到交给文案判定
        rule = self.core.resolve_rule({"url": "https://hhanclub.net/", "cookie": "c=1"}, {})
        self.assertTrue(rule.get("success_on_click"))
        page = "<html><body><div>本次签到获得410个憨豆</div></body></html>"
        clicked = self.core.judge_after_click(rule, True, page)
        self.assertEqual(clicked.status, "success")
        self.assertIn("获得410个憨豆", clicked.message)
        self.assertIsNone(self.core.judge_after_click(rule, False, page))
        self.assertIsNone(self.core.judge_after_click({}, True, page))

    def test_btschool_silent_success_is_already(self):
        # 学校：签到成功后站点不给任何提示，只是把「每日签到」入口拿掉
        rule = self.core.resolve_rule({"url": "https://pt.btschool.club/", "cookie": "c=1"}, {})
        signed = ('<html><head><title>BTSCHOOL 比特校园PT小乐园 - Powered by NexusPHP</title></head>'
                  '<body>首页 论坛 种子 控制面板 排行榜 魔力值 [使用]: 242,141.0'
                  "<script>alert('今天已签到，您获得87点魔力值')</script></body></html>")
        result = self.core.judge_http(signed, rule)
        self.assertEqual(result.status, "already")
        self.assertIn("获得87点魔力值", result.message)
        # 入口还在 → 没签到，不能误报成功
        pending = ('<html><body>首页 论坛 <form method="post">'
                   '<input type="submit" value="每日签到"></form></body></html>')
        self.assertEqual(self.core.judge_http(pending, rule).status, "failed")
        # 登录页里当然也没有这个入口，不能当成已签到
        login = ('<html><body>用户登录 <a href="login.php">登录</a>'
                 '<form action="takelogin.php"><input name="username"></form></body></html>')
        self.assertEqual(self.core.judge_http(login, rule).status, "failed")

    def test_extract_reward_sentence_ignores_sidebar_stats(self):
        self.assertEqual(self.core.extract_reward_sentence(
            "今日已签到，您获得 24 点魔力值"), "获得 24 点魔力值")
        # 侧栏统计不是奖励
        self.assertEqual(self.core.extract_reward_sentence(
            "魔力值 [使用]: 242,141.0 上传量: 1.049 TB"), "")

    def test_cookie_uid_handles_common_variants(self):
        # id= 后面必须是自己：NexusPHP 惯例是 c_secure_uid（base64），也有站用明文 / 别的名字
        uid = "84656"
        encoded = base64.b64encode(uid.encode()).decode()
        for cookie in (f"c_secure_uid={encoded}; c_secure_pass=x",
                       "c_secure_uid=ODQ2NTY%3D; c_secure_pass=x",
                       "c_secure_uid=ODQ2NTY%253D",
                       "uid=84656",
                       "c_uid=84656",
                       "user_id=" + encoded):
            self.assertEqual(self.core.cookie_uid(cookie), uid, cookie)
        self.assertEqual(self.core.cookie_uid("c_secure_pass=x; c_secure_site=1"), "")

    def test_activity_allows_wide_label_gap(self):
        # 有的主题把「最近动向」和值隔开（图标 / 说明文字），60 字窗口会漏
        html = ("<html><body>最近动向" + "&nbsp;图标说明" * 12
                + " 2026-10-17 11:20:33 ( < 1分钟前 )</body></html>")
        self.assertIn("2026-10-17 11:20:33", self.core.extract_activity(html)["last_seen"])

    def test_activity_prefers_nearest_keyword_over_neighbour_field(self):
        # 窗口放宽后仍取「离时间最近」的关键词，不会把加入日期的时间当成本站动向
        html = ("<html><body>加入日期 2025-10-01 23:57:35 "
                "最近动向 2026-10-17 11:20:33 ( 9分钟前 )</body></html>")
        self.assertEqual(self.core.extract_activity(html)["last_seen"],
                         "2026-10-17 11:20:33 ( 9分钟前 )")

    def test_judge_http_falls_back_to_state_hint(self):
        # 页面没有标准成功文案，但出现了签到后的状态字样 → 按已签到处理，别误报失败
        result = self.core.judge_http("<html><body><div>已领取</div></body></html>", {})
        self.assertEqual(result.status, "already")
        self.assertIn("已领取", result.message)

        # 带上奖励文案时一起取出来
        result = self.core.judge_http(
            "<html><body><div>这是您的第81次签到，本次签到获得410个憨豆</div></body></html>", {})
        self.assertEqual(result.status, "already")
        self.assertIn("410个憨豆", result.message)

        # 页面上还留着「立即签到」按钮，说明这次没签上，不能按已签到处理
        result = self.core.judge_http(
            "<html><body><div>已领取</div><button>立即签到</button></body></html>", {})
        self.assertEqual(result.status, "failed")

        # 规则说明里的字样不算
        result = self.core.judge_http(
            "<html><body><div>签到规则：连续签到第 30 天额外奖励 1000 憨豆</div>"
            "<button>立即签到</button></body></html>", {})
        self.assertEqual(result.status, "failed")

    def test_btschool_absent_keywords_in_both_engines(self):
        # 学校：签到成功后「每日签到」入口消失，HTTP 与浏览器两种判定都要认
        rule = self.core.resolve_rule({"url": "https://pt.btschool.club/", "cookie": "c=1"}, {})
        signed = "<html><body><div>欢迎回来</div><div>控制面板 论坛 种子</div></body></html>"
        pending = ('<html><body><form method="post" action="/index.php">'
                   '<input type="submit" value="每日签到"></form></body></html>')
        self.assertEqual(self.core.judge_http(signed, rule).status, "already")
        self.assertEqual(self.core.judge_http(pending, rule).status, "failed")
        self.assertEqual(self.core.classify(signed, rule).status, "already")
        self.assertEqual(self.core.classify(pending, rule).status, "failed")

    def test_absent_keywords_ignore_script_and_template_text(self):
        # 脚本 / 隐藏模板里带「每日签到」不算入口还在，否则签完了也会被判成没签
        rule = self.core.resolve_rule({"url": "https://pt.btschool.club/", "cookie": "c=1"}, {})
        script_only = ("<html><body><div>欢迎回来</div>"
                       "<script>var tpl = \"每日签到\";</script></body></html>")
        self.assertEqual(self.core.classify(script_only, rule).status, "already")
        self.assertEqual(self.core.judge_http(script_only, rule).status, "already")
        # 真正的控件还在就不能算已签
        button = ('<html><body><a href="/index.php?action=addbonus">每日签到</a></body></html>')
        self.assertEqual(self.core.classify(button, rule).status, "failed")
        self.assertEqual(self.core.judge_http(button, rule).status, "failed")

    def test_control_text_extracts_button_labels(self):
        self.assertIn("每日签到", self.core.control_text(
            '<form><input type="submit" value="每日签到"></form>'))
        self.assertIn("立即签到", self.core.control_text('<button>立即签到</button>'))
        self.assertEqual(self.core.control_text("<script>var a='签到';</script>"), "")

    def test_judge_http_honours_keyword_lists(self):
        # 规则里写了 success_keywords / already_keywords 时，HTTP 判定也要认
        rule = {"success_keywords": ["领取成功"], "already_keywords": ["今日已領取"]}
        self.assertEqual(self.core.judge_http(
            "<html><body><div>领取成功</div></body></html>", rule).status, "success")
        self.assertEqual(self.core.judge_http(
            "<html><body><div>今日已領取</div></body></html>", rule).status, "already")

    def test_fallback_rule_carries_cloudflare_wait(self):
        fallback = self.core.fallback_rule(
            {"engine": "http", "path": "/attendance.php", "cloudflare_wait": 25}, "cloudflare")
        self.assertEqual(fallback["engine"], "browserless")
        self.assertEqual(fallback["mode"], "cloudflare")
        self.assertEqual(fallback["path"], "/attendance.php")
        self.assertEqual(fallback["cloudflare_wait"], 25)


    def test_browserless_waits_out_cloudflare_and_reports_success(self):
        rule = self.core.fallback_rule(
            {"engine": "http", "path": "/attendance.php"}, "cloudflare")
        signer = make_stub_signer(self.core, [
            # 预检仍停在挑战页：不能就此判定「打开签到页失败」
            {"goto": {"status": 403}, "before": {"html": CF_INTERSTITIAL_HTML}},
            # 主流程等满预算后拿到真实页面
            {"goto": {"status": 403}, "solve": {}, "submit": {}, "response": {},
             "before": {"html": CF_INTERSTITIAL_HTML},
             "after": {"html": REAL_ATTENDANCE_HTML}},
        ])
        result = signer.sign(AUDIENCES_SITE, rule)
        self.assertEqual(result.status, "success")
        self.assertIn("22", result.message)
        self.assertEqual([call[0] for call in signer.calls], ["CheckInPreflight", "CheckIn"])
        # 默认在页面上等 10 秒等挑战自动放行，而不是旧的 2 秒
        self.assertEqual(signer.calls[1][1]["beforeWait"], 10000)
        self.assertEqual(signer.calls[1][1]["wait"], 3500)

    def test_browserless_preflight_success_skips_submit(self):
        rule = self.core.fallback_rule(self.audiences, "cloudflare")
        signer = make_stub_signer(self.core, [
            {"goto": {"status": 403}, "before": {"html": REAL_ATTENDANCE_HTML}},
        ])
        result = signer.sign(AUDIENCES_SITE, rule)
        self.assertEqual(result.status, "success")
        self.assertEqual(len(signer.calls), 1)

    def test_browserless_cloudflare_timeout_reports_actionable_message(self):
        rule = self.core.fallback_rule(
            {"engine": "http", "path": "/attendance.php"}, "cloudflare")
        signer = make_stub_signer(self.core, [
            {"goto": {"status": 403}, "before": {"html": CF_INTERSTITIAL_HTML}},
            {"goto": {"status": 403}, "solve": {}, "submit": {}, "response": {},
             "before": {"html": CF_INTERSTITIAL_HTML},
             "after": {"html": CF_INTERSTITIAL_HTML}},
        ])
        result = signer.sign(AUDIENCES_SITE, rule)
        self.assertEqual(result.status, "failed")
        self.assertIn("Cloudflare", result.message)
        self.assertIn("10 秒", result.message)
        self.assertIn("cloudflare_wait", result.message)

    def test_browserless_cloudflare_wait_override_is_honoured(self):
        rule = self.core.fallback_rule(
            dict(self.audiences, cloudflare_wait=20), "cloudflare")
        signer = make_stub_signer(self.core, [
            {"goto": {"status": 403}, "before": {"html": CF_INTERSTITIAL_HTML}},
            {"goto": {"status": 403}, "solve": {}, "submit": {}, "response": {},
             "before": {"html": CF_INTERSTITIAL_HTML},
             "after": {"html": REAL_ATTENDANCE_HTML}},
        ])
        result = signer.sign(AUDIENCES_SITE, rule)
        self.assertEqual(result.status, "success")
        self.assertEqual(signer.calls[1][1]["beforeWait"], 20000)


class BrowserlessAudiencesTests(unittest.TestCase):
    """观众（Audiences）浏览器引擎：原生点击 Turnstile checkbox，再按真实页面状态判定。"""

    def setUp(self):
        self.core = CORES[0]
        self.site = AUDIENCES_SITE

    def _rule(self):
        return self.core.resolve_rule(self.site, {})

    def _signer(self, responses):
        return make_stub_signer(self.core, responses)

    def test_request_timeout_covers_internal_wait_budget(self):
        # BQL 是「整段执行完才返回响应」的整包请求：读超时必须 ≥ 页面内等待预算，
        # 否则插件会自己先掐断连接，报出 The read operation timed out 这种自伤式失败。
        rule = self._rule()
        budget = self.core.bql_wait_budget_ms(rule)
        # 第一段：cloudflare_wait 15s + solve 40s + wait 15s
        # 第二段：导航等待 15s + 注入脚本预算 42s（auto_wait 30s + evaluate 余量 12s）+ wait 15s
        # 再加回查等待 verify_wait 15s
        self.assertEqual(budget, 157000)
        signer = self.core.BrowserlessSigner("https://example.test/bql", "token", 100)
        self.assertGreater(signer.request_timeout(rule), 100)
        self.assertGreaterEqual(signer.request_timeout(rule) * 1000, budget + 45000)

    def test_transient_failure_rechecks_and_reports_success(self):
        # 主流程响应丢失（The read operation timed out）但站点其实已经签到：
        # 插件应补一次只读回查，把结果改判成成功，而不是报网络失败。
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            self.core.SignResult(
                "failed",
                "Browserless 请求超时（签到主流程 111 秒内未收到响应，已等待 111 秒）",
                transient=True),
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_SIGNED_HTML}},
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "success")
        self.assertIn("重新打开签到页确认签到成功", result.message)
        self.assertEqual([call[0] for call in signer.calls],
                         ["CheckInPreflight", "CheckIn", "CheckInPreflight"])

    def test_transient_failure_without_recheck_still_fails(self):
        # 回查也没看到签到状态时仍如实报失败，并提示换节点 / 重试
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            self.core.SignResult("failed", "Browserless 请求超时（签到主流程）",
                                 transient=True),
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "failed")
        self.assertIn("Browserless 请求超时", result.message)
        self.assertIn("未能确认为已签到", result.message)

    def test_query_solves_and_keeps_session_for_injection(self):
        # 观众预设：第一段只「打开签到页 + solve 拿 token + reconnect 保留会话」，
        # 提交与核验都在第二段（token 回填页面之后）做。
        rule = self._rule()
        query = self.core.build_query(rule)
        self.assertIn("solve:solve(timeout:$solveTimeout){found solved time token}", query)
        self.assertNotIn("solve2:solve", query)
        self.assertIn("$solveTimeout", query)
        self.assertNotIn("$solve2Timeout", query)
        self.assertNotIn("$solve2Wait", query)
        self.assertIn("session:reconnect(timeout:$reconnectTimeout){browserQLEndpoint}", query)
        self.assertIn("$reconnectTimeout", query)
        # 第一段没有提交动作，也不在这里核验
        self.assertNotIn("$autoSubmit", query)
        self.assertNotIn("submit:", query)
        self.assertNotIn("verify:goto", query)
        self.assertNotIn("$verifyWait", query)
        # 不复用会话时（自建 / 旧版 Browserless）不能声明用不到的变量，否则 GraphQL 整段报错
        self.assertNotIn("reconnect", self.core.build_query(rule, None, reuse_session=False))
        # 只有 auto 提交才索取 token 字段：旧版 / 自建 Browserless 的 schema 里可能没有
        # CaptchaResponse.token，写了就会整段查询被拒，非 auto 站点保持原样
        plain = {"engine": "browserless", "mode": "cloudflare", "path": "/attendance.php"}
        plain_query = self.core.build_query(plain)
        self.assertIn("solve:solve(timeout:$solveTimeout){found solved time}", plain_query)
        self.assertNotIn("token", plain_query)

    def test_inject_query_shape(self):
        rule = self._rule()
        query = self.core.build_inject_query(rule)
        self.assertIn("mutation CheckInSubmit(", query)
        self.assertIn("submit:evaluate(content:$autoSubmit,timeout:$autoTimeout)", query)
        self.assertIn("verify:goto(url:$verifyUrl,waitUntil:domContentLoaded)", query)
        # 复用会话拿到的也是新页面：第二段必须自己导航打开签到页
        self.assertIn("goto(url:$url,waitUntil:domContentLoaded){status}", query)
        self.assertIn("waitBefore:waitForTimeout(time:$beforeWait)", query)
        self.assertIn("$url:String!", query)
        self.assertIn("$beforeWait:Float!", query)

    def test_solve_token_is_injected_in_same_session(self):
        signer = self._signer([
            # 预检：页面还是「未签到 + 等人机验证」
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            # 第一段：solve 拿 token，并申请复用同一个浏览器会话
            {"goto": {"status": 200},
             "solve": {"found": True, "solved": True, "token": "TURNSTILE-TOKEN"},
             "response": {},
             "before": {"html": AUDIENCES_PENDING_HTML},
             "after": {"html": AUDIENCES_PENDING_HTML},
             "session": {"browserQLEndpoint":
                         "https://production-sfo.browserless.io/e/abc/chromium/bql/xyz"}},
            # 第二段：注入 token 后站点签上了，回查看到成功页
            inject_payload(AUDIENCES_PENDING_HTML, verify_html=AUDIENCES_SIGNED_HTML),
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "success")
        self.assertIn("22", result.message)
        # 第一段：只 solve 拿 token + 留住会话
        self.assertEqual(signer.calls[1][1]["beforeWait"], 15000)
        self.assertEqual(signer.calls[1][1]["solveTimeout"], 40000)
        self.assertEqual(signer.calls[1][1]["reconnectTimeout"], 60000)
        self.assertNotIn("solve2Timeout", signer.calls[1][1])
        self.assertNotIn("solve2Wait", signer.calls[1][1])
        self.assertEqual(signer.calls[1][1]["wait"], 15000)
        self.assertNotIn("selector", signer.calls[1][1])
        self.assertNotIn("turnstileWait", signer.calls[1][1])
        self.assertNotIn("autoSubmit", signer.calls[1][1])
        self.assertIsNone(signer.endpoints[1])
        # 第二段：打到 reconnect 返回的会话地址，token 由插件带回页面注入
        self.assertEqual(signer.calls[2][0], "CheckInSubmit")
        self.assertEqual(signer.endpoints[2],
                         "https://production-sfo.browserless.io/e/abc/chromium/bql/xyz?token=token")
        self.assertIn('"TURNSTILE-TOKEN"', signer.calls[2][1]["autoSubmit"])
        self.assertEqual(signer.calls[2][1]["autoTimeout"], 42000)
        # 复用会话只保住浏览器与 cookie：第二段仍然自己导航打开签到页
        self.assertIn("goto(url:$url", signer.queries[2])
        self.assertEqual(signer.calls[2][1]["beforeWait"], 15000)
        self.assertEqual(signer.calls[2][1]["verifyWait"], 15000)
        self.assertEqual(signer.calls[2][1]["verifyUrl"],
                         "https://audiences.me/attendance.php")
        self.assertEqual(signer.calls[0][0], "CheckInPreflight")
        self.assertEqual(signer.calls[1][0], "CheckIn")

    def test_already_signed_before_run_short_circuits(self):
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_SIGNED_HTML}},
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "already")
        self.assertEqual(len(signer.calls), 1)

    def test_still_pending_reports_actionable_failure(self):
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            {"goto": {"status": 200}, "solve": {"found": True, "solved": True, "token": "T"},
             "response": {},
             "before": {"html": AUDIENCES_PENDING_HTML},
             "after": {"html": AUDIENCES_PENDING_HTML},
             "session": {"browserQLEndpoint": "https://example.test/e/1/bql/2"}},
            inject_payload(AUDIENCES_PENDING_HTML, verify_html=AUDIENCES_PENDING_HTML,
                           diag={"post": 200, "form": True,
                                 "act": "callback-absent+fallback"}),
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "failed")
        self.assertIn("人机验证", result.message)
        self.assertIn("自动完成签到", result.message)
        # 现场诊断必须说清 token 来源、回调、兜底 POST 与页面残留状态
        self.assertIn("已拿到 Turnstile token", result.message)
        self.assertIn("来自 solve 返回的 token", result.message)
        self.assertIn("没有 data-callback", result.message)
        self.assertIn("兜底 POST 返回 HTTP 200", result.message)
        self.assertIn("页面仍停在人机验证", result.message)

    def test_pending_after_injection_but_signed_verify_is_success(self):
        # 兜底 POST 不会刷新页面（after 仍是「等人机验证」），但站点已经签上了：
        # 回查 attendance.php 看到签到状态就按成功上报。
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            {"goto": {"status": 200}, "solve": {"found": True, "solved": True, "token": "T"},
             "response": {},
             "before": {"html": AUDIENCES_PENDING_HTML},
             "after": {"html": AUDIENCES_PENDING_HTML},
             "session": {"browserQLEndpoint": "https://example.test/e/1/bql/2"}},
            inject_payload(AUDIENCES_PENDING_HTML, verify_html=AUDIENCES_SIGNED_HTML),
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "success")
        self.assertIn("已重新打开签到页确认签到成功", result.message)

    def test_homepage_and_pending_verify_is_failure(self):
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            {"goto": {"status": 200}, "solve": {"found": True, "solved": True, "token": "T"},
             "response": {},
             "before": {"html": AUDIENCES_PENDING_HTML},
             "after": {"html": AUDIENCES_PENDING_HTML},
             "session": {"browserQLEndpoint": "https://example.test/e/1/bql/2"}},
            inject_payload(AUDIENCES_HOME_HTML, verify_html=AUDIENCES_PENDING_HTML),
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "failed")
        self.assertIn("二次核验", result.message)
        self.assertIn("人机验证", result.message)

    def test_homepage_and_homepage_verify_is_failure(self):
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            {"goto": {"status": 200}, "solve": {"found": True, "solved": True, "token": "T"},
             "response": {},
             "before": {"html": AUDIENCES_PENDING_HTML},
             "after": {"html": AUDIENCES_PENDING_HTML},
             "session": {"browserQLEndpoint": "https://example.test/e/1/bql/2"}},
            inject_payload(AUDIENCES_HOME_HTML, verify_html=AUDIENCES_HOME_HTML),
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "failed")
        self.assertIn("未显示签到成功状态", result.message)

    def test_solved_but_page_says_signed_is_success(self):
        # solve 报 found 但没解成功，页面其实已经签上了：不能误报失败
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            {"goto": {"status": 200}, "solve": {"found": True, "solved": False},
             "submit": {}, "response": {},
             "before": {"html": AUDIENCES_PENDING_HTML},
             "after": {"html": AUDIENCES_SIGNED_HTML},
             "verify": {"status": 200},
             "verifyPage": {"html": AUDIENCES_SIGNED_HTML}},
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "success")

    def test_auto_inject_script_and_failure_diagnostics(self):
        # solve 只生成 token、不触发站点提交：token 必须由插件带回第二段注入页面再提交
        rule = self._rule()
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            {"goto": {"status": 200}, "solve": {"found": True, "solved": True, "token": "TOKEN-X"},
             "response": {},
             "before": {"html": AUDIENCES_PENDING_HTML},
             "after": {"html": AUDIENCES_PENDING_HTML},
             "session": {"browserQLEndpoint": "https://example.test/e/1/bql/2"}},
            inject_payload(AUDIENCES_PENDING_HTML, verify_html=AUDIENCES_PENDING_HTML,
                           diag={"post": 200, "form": True,
                                 "act": "callback-absent+fallback"}),
        ])
        result = signer.sign(self.site, rule)
        self.assertEqual(result.status, "failed")
        # 第一段只有 solve + 会话复用
        self.assertIn("solve:solve(timeout:$solveTimeout){found solved time token}",
                      signer.queries[1])
        self.assertIn("session:reconnect", signer.queries[1])
        self.assertNotIn("$autoSubmit", signer.queries[1])
        # 第二段：注入 + 提交 + 回查，evaluate 必须显式带 timeout
        self.assertIn("mutation CheckInSubmit", signer.queries[2])
        self.assertIn("submit:evaluate(content:$autoSubmit,timeout:$autoTimeout)",
                      signer.queries[2])
        self.assertIn("verify:goto", signer.queries[2])
        script = signer.calls[2][1]["autoSubmit"]
        self.assertIn('"TOKEN-X"', script)
        self.assertIn("cf-turnstile-response", script)
        self.assertIn("data-callback", script)
        self.assertIn("method: 'POST'", script)
        self.assertIn("credentials: 'same-origin'", script)
        self.assertIn("getAttribute('action')", script)
        self.assertIn("sessionStorage", script)
        self.assertIn("return JSON.stringify(diag)", script)
        self.assertIn("__ptsignin_auto", script)
        self.assertNotIn("%", script)   # %-格式化后不应残留占位符
        self.assertIn("解题诊断", result.message)
        self.assertIn("二次核验", result.message)

    def test_script_budget_and_step_timeout_are_ordered(self):
        script = self.core._turnstile_inject_script(dict(self._rule(), auto_wait=15000), "T")
        self.assertIn("const waitBudget = 15000;", script)
        self.assertIn("Date.now() < deadline", script)
        # 步骤超时必须严格大于脚本自身预算：两者相等时脚本会被 evaluate 默认的 30 秒超时
        # 掐死在等待循环里，窗口里只剩启动瞬间的初始快照（历史那句假诊断就是这么来的）。
        self.assertEqual(self.core.auto_wait_ms({"auto_wait": 30000}), 30000)
        self.assertGreater(self.core.submit_timeout_ms({"auto_wait": 30000}), 30000)
        self.assertEqual(self.core.submit_timeout_ms({"auto_wait": 30000}), 42000)
        self.assertEqual(self.core.submit_timeout_ms({}), 32000)
        self.assertEqual(self.core.reconnect_wait_ms({}), 60000)
        self.assertEqual(self.core.reconnect_wait_ms({"reconnect_wait": 1000}), 10000)
        self.assertEqual(self.core.reconnect_wait_ms({"reconnect_wait": 999999}), 300000)
        self.assertEqual(self.core.navigation_wait_ms({"mode": "cloudflare"}), 10000)
        self.assertEqual(self.core.navigation_wait_ms({"mode": "open_page"}), 2000)
        self.assertEqual(self.core.auto_wait_ms({"auto_wait": 1}), 3000)
        self.assertEqual(self.core.auto_wait_ms({}), 20000)
        rule = dict(self._rule(), solve_count=2, solve_timeout=20000, solve2_wait=3000)
        self.assertEqual(self.core.solve_timeout_ms(rule), 20000)
        self.assertEqual(self.core.solve2_wait_ms({"solve2_wait": 1}), 1000)
        self.assertEqual(self.core.solve2_wait_ms({}), 3000)
        self.assertEqual(self.core.turnstile_wait_ms({"turnstile_wait": 1}), 5000)
        self.assertEqual(self.core.turnstile_wait_ms({}), 45000)
        self.assertTrue(self.core.secondary_solve_enabled(rule))
        self.assertTrue(self.core.solver_enabled(self._rule()))
        self.assertTrue(self.core.solver_enabled({"mode": "cloudflare"}))
        self.assertEqual(self.core.solve2_timeout_ms({"solve2_timeout": 45000}), 45000)
        self.assertEqual(self.core.solve2_timeout_ms({"solve_timeout": 20000}), 20000)
        self.assertEqual(self.core.solve2_timeout_ms({}), 60000)
        self.assertEqual(self.core.solve2_timeout_ms({"solve2_timeout": 1}), 5000)
        self.assertEqual(self.core.solve2_timeout_ms({"solve2_timeout": 999999}), 120000)

    def test_diagnostics_report_callback_and_post(self):
        hint = self.core.auto_submit_hint(json.dumps(
            {"token": True, "cb": "onTurnstileOk", "form": True, "act": "callback", "post": 200},
            ensure_ascii=False))
        self.assertIn("已拿到 Turnstile token", hint)
        self.assertIn("onTurnstileOk", hint)
        self.assertIn("已提交页面表单", hint)
        self.assertIn("HTTP 200", hint)

    def test_diagnostics_distinguish_callback_states(self):
        solve_sourced = self.core.auto_submit_hint(json.dumps(
            {"token": True, "src": "solve", "len": 1180, "cb": None, "cands": ["cfCallback"],
             "act": "callback-absent"}, ensure_ascii=False))
        self.assertIn("来自 solve 返回的 token", solve_sourced)
        self.assertIn("长度 1180", solve_sourced)
        self.assertIn("页面没有 data-callback", solve_sourced)

        called = self.core.auto_submit_hint(json.dumps(
            {"token": True, "cb": "cfCallback", "called": "cfCallback", "act": "callback"},
            ensure_ascii=False))
        self.assertIn("已调用站点回调 cfCallback", called)

        stuck = self.core.auto_submit_hint(json.dumps(
            {"token": True, "cb": None, "act": "no-token", "still": True, "inputs": 0,
             "widget": True, "turnstile": False, "text": "验证通过后将自动完成签到"},
            ensure_ascii=False))
        self.assertIn("页面仍停在人机验证", stuck)
        self.assertIn("closed shadow DOM", stuck)
        self.assertIn("window.turnstile 不可用", stuck)

        failed = self.core.auto_submit_hint(json.dumps(
            {"token": True, "cb": "onTurnstileOk", "act": "callback-error+post"},
            ensure_ascii=False))
        self.assertIn("执行失败", failed)
        missing = self.core.auto_submit_hint(json.dumps(
            {"token": False, "cb": "onTurnstileOk", "act": "callback-missing"},
            ensure_ascii=False))
        self.assertIn("不存在", missing)

    def test_login_page_preflight_reports_cookie_problem(self):
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": LOGIN_PAGE_HTML}},
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "failed")
        self.assertIn("Cookie", result.message)
        self.assertIn("重新登录", result.message)
        self.assertEqual(len(signer.calls), 1)

    def test_verify_login_page_reports_cookie_problem(self):
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            {"goto": {"status": 200}, "solve": {"found": True, "solved": True, "token": "T"},
             "response": {},
             "before": {"html": AUDIENCES_PENDING_HTML},
             "after": {"html": AUDIENCES_PENDING_HTML},
             "session": {"browserQLEndpoint": "https://example.test/e/1/bql/2"}},
            inject_payload(AUDIENCES_PENDING_HTML, verify_html=LOGIN_PAGE_HTML),
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "failed")
        self.assertIn("重新登录", result.message)
        self.assertIn("Cookie", result.message)

    def test_solve_step_error_still_reports_signed_success(self):
        # 官方文档：单个步骤失败（如 solve 超时）不会中止整个 mutation。页面回查已显示
        # 签到成功时，不能因为 errors 里有一条 solve 报错就整轮判失败。
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            {"goto": {"status": 200}, "solve": None, "solve2": None,
             "_errors": [{"path": "solve",
                          "message": "Captcha solving timed out after 40000 ms"}],
             "autoDiag": {"value": "null"}, "submit": {}, "response": {},
             "before": {"html": AUDIENCES_PENDING_HTML},
             "after": {"html": AUDIENCES_SIGNED_HTML},
             "verify": {"status": 200},
             "verifyPage": {"html": AUDIENCES_SIGNED_HTML}},
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "success")

    def test_solve_step_error_is_reported_in_failure_message(self):
        # 真没签上时，BrowserQL 步骤错误要出现在失败原因里，便于定位是 solve 超时还是
        # 页面结构变化，而不是只给一句「未匹配到签到成功标志」。
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            {"goto": {"status": 200}, "solve": None, "solve2": None,
             "_errors": [{"path": "solve",
                          "message": "Captcha solving timed out after 40000 ms"}],
             "response": {},
             "before": {"html": AUDIENCES_PENDING_HTML},
             "after": {"html": AUDIENCES_PENDING_HTML},
             "session": {"browserQLEndpoint": "https://example.test/e/1/bql/2"}},
            inject_payload(AUDIENCES_PENDING_HTML, verify_html=AUDIENCES_PENDING_HTML,
                           diag={"token": False, "src": None, "len": 0, "still": True,
                                 "act": "no-token"}),
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "failed")
        self.assertIn("Browserless 步骤", result.message)
        self.assertIn("solve", result.message)
        self.assertIn("Captcha solving timed out", result.message)
        # 第一段没拿到 token 时第二段照样跑：注入的是空 token，诊断如实说「未拿到」
        self.assertIn('const solveToken = "";', signer.calls[2][1]["autoSubmit"])
        self.assertIn("未拿到 Turnstile token", result.message)

    def test_first_phase_already_signed_skips_injection(self):
        # 第一段页面就已经是成功状态（例如今天早先已签）：不再注入一次，避免重复提交
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            {"goto": {"status": 200}, "solve": {"found": True, "solved": True, "token": "T"},
             "response": {},
             "before": {"html": AUDIENCES_PENDING_HTML},
             "after": {"html": AUDIENCES_SIGNED_HTML}},
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "success")
        self.assertEqual(len(signer.calls), 2)

    def test_reconnect_unsupported_retries_without_session_reuse(self):
        # 自建 / 旧版 Browserless 没有 reconnect 时整段查询会被拒：去掉会话复用再试一次
        signer = self._signer([
            {"goto": {"status": 200}, "before": {"html": AUDIENCES_PENDING_HTML}},
            self.core.SignResult(
                "failed",
                'Browserless 执行失败：Cannot query field "reconnect" on type "Mutation"'),
            {"goto": {"status": 200}, "solve": {"found": True, "solved": True, "token": "T"},
             "response": {},
             "before": {"html": AUDIENCES_PENDING_HTML},
             "after": {"html": AUDIENCES_PENDING_HTML}},
            inject_payload(AUDIENCES_PENDING_HTML, verify_html=AUDIENCES_SIGNED_HTML, goto=200),
        ])
        result = signer.sign(self.site, self._rule())
        self.assertEqual(result.status, "success")
        self.assertIn("session:reconnect", signer.queries[1])
        self.assertNotIn("reconnect", signer.queries[2])
        self.assertNotIn("reconnectTimeout", signer.calls[2][1])
        # 没有会话可复用：第二段自己导航打开签到页
        self.assertIn("goto(url:$url", signer.queries[3])
        self.assertIn("beforeWait", signer.calls[3][1])
        self.assertIsNone(signer.endpoints[3])


class BrowserlessImageRetryTests(unittest.TestCase):
    """图片验证码结果未确认时，即时重试应先预检，避免重复提交。"""

    def test_uncertain_verify_retries_with_preflight(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                site = {"url": "https://playlet.cc/", "cookie": "c=1", "ua": ""}
                rule = dict(core.resolve_rule(site, {}))
                pending = (
                    "<html><head><title>PlayLet :: 签到 - Powered by NexusPHP</title></head>"
                    "<body><form action='attendance.php' method='post'>"
                    "<input name='imagestring'><input type='submit' value='立即签到'>"
                    "</form></body></html>"
                )
                signed = (
                    "<html><head><title>PlayLet :: 签到 - Powered by NexusPHP</title></head>"
                    "<body><h2>签到成功</h2><p>本次签到获得 90 个魔力值</p></body></html>"
                )
                signer = make_stub_signer(core, [
                    {"goto": {"status": 200}, "before": {"html": pending}},
                    {"goto": {"status": 200},
                     "solve": {"found": True, "solved": True},
                     "submit": {"value": True}, "response": {},
                     "before": {"html": pending}, "after": {"html": pending},
                     "verify": {"status": 200}, "verifyPage": {"html": pending}},
                    {"goto": {"status": 200}, "before": {"html": signed}},
                ])
                result = signer.sign(site, rule)
                self.assertEqual(result.status, "success")
                self.assertEqual([call[0] for call in signer.calls],
                                 ["CheckInPreflight", "CheckIn", "CheckInPreflight"])
                # 第二轮只读预检已经看到签到成功，不应再次提交。
                self.assertEqual(sum(call[0] == "CheckIn" for call in signer.calls), 1)


class BrowserlessVerifyFallbackTests(unittest.TestCase):
    def test_after_page_success_wins_when_verify_page_is_stale(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                site = {"url": "https://playlet.cc/", "cookie": "c=1", "ua": ""}
                rule = dict(core.resolve_rule(site, {}))
                pending = (
                    "<html><head><title>PlayLet :: 签到</title></head><body>"
                    "<form action='attendance.php' method='post'>"
                    "<input name='imagestring'><input type='submit' value='立即签到'>"
                    "</form></body></html>"
                )
                signed = (
                    "<html><head><title>PlayLet :: 签到</title></head><body>"
                    "<h2>签到成功</h2><p>本次签到获得 90 个魔力值</p></body></html>"
                )
                signer = make_stub_signer(core, [
                    {"goto": {"status": 200}, "before": {"html": pending}},
                    {"goto": {"status": 200},
                     "solve": {"found": True, "solved": True},
                     "submit": {"value": True}, "response": {},
                     "before": {"html": pending}, "after": {"html": signed},
                     "verify": {"status": 200}, "verifyPage": {"html": pending}},
                ])
                result = signer.sign(site, rule)
                self.assertEqual(result.status, "success")
                self.assertIn("提交后页面确认", result.message)
                self.assertEqual([call[0] for call in signer.calls],
                                 ["CheckInPreflight", "CheckIn"])


class PlayletSuccessConfirmationTests(unittest.TestCase):
    """PlayLet 必须确认签到入口消失，不能只凭页面成功文字判定。"""

    def test_success_text_with_form_still_present_is_not_success(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.resolve_rule(
                    {"url": "https://playlet.cc/", "cookie": "c=1"}, {})
                html = (
                    "<html><body>"
                    "<div>签到成功</div>"
                    "<form id='frmSignin' action='attendance.php' method='post'>"
                    "<input name='imagestring'>"
                    "<input type='submit' value='立即签到'>"
                    "</form></body></html>"
                )
                result = core.classify(html, rule)
                self.assertEqual(result.status, "failed")
                self.assertIn("签到入口仍然存在", result.message)

    def test_success_requires_form_to_disappear(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.resolve_rule(
                    {"url": "https://playlet.cc/", "cookie": "c=1"}, {})
                html = (
                    "<html><body><h2>签到成功</h2>"
                    "<p>本次签到获得 90 个魔力值</p></body></html>"
                )
                result = core.classify(html, rule)
                self.assertEqual(result.status, "success")

class BrowserlessRequestTests(unittest.TestCase):
    """_request 的响应解析：单步失败不能当整轮失败。"""

    def setUp(self):
        self.core = CORES[0]
        self.signer = self.core.BrowserlessSigner("https://example.test/bql", "token", 100)

    @staticmethod
    def _response(payload, status_code=200):
        class _FakeResponse:
            def __init__(self, body, status):
                self.text = json.dumps(body)
                self.status_code = status
                self.cookies = {}

        return _FakeResponse(payload, status_code)

    @staticmethod
    def _session(response):
        from unittest import mock

        session = mock.Mock()
        session.headers = {}
        session.post.return_value = response
        return session

    def test_step_errors_do_not_discard_data(self):
        from unittest import mock

        payload = {"data": {"goto": {"status": 200}, "solve": None,
                            "after": {"html": AUDIENCES_SIGNED_HTML}},
                   "errors": [{"message": "Captcha solving timed out after 40000 ms",
                               "path": ["solve"]}]}
        session = self._session(self._response(payload))
        with mock.patch.object(self.core, "new_http_session", return_value=session):
            data = self.signer._request({}, "CheckIn", "query")
        self.assertIsInstance(data, dict)
        self.assertEqual(data["_errors"],
                         [{"path": "solve",
                           "message": "Captcha solving timed out after 40000 ms"}])
        self.assertIn("html", data["after"])
        self.assertTrue(session.post.call_args.kwargs["raise_exception"] is False)

    def test_request_honours_session_endpoint(self):
        # 会话复用：第二段请求必须真的打到 reconnect 返回的 browserQLEndpoint。
        # 桩 signer 用 **kwargs 吞参数，抓不到这个漏改，所以这里直接打真实的 _request。
        from unittest import mock

        session = self._session(self._response(
            {"data": {"after": {"html": AUDIENCES_SIGNED_HTML}}}))
        with mock.patch.object(self.core, "new_http_session", return_value=session):
            data = self.signer._request(
                {}, "CheckInSubmit", "query",
                endpoint="https://session.example/e/1/chromium/bql/2?token=t")
        self.assertEqual(session.post.call_args.args[0],
                         "https://session.example/e/1/chromium/bql/2?token=t")
        self.assertIsInstance(data, dict)

    def test_request_defaults_to_configured_endpoint(self):
        from unittest import mock

        session = self._session(self._response(
            {"data": {"before": {"html": AUDIENCES_PENDING_HTML}}}))
        with mock.patch.object(self.core, "new_http_session", return_value=session):
            self.signer._request({}, "CheckIn", "query")
        self.assertEqual(session.post.call_args.args[0], self.signer.endpoint)

    def test_top_level_null_payload_returns_failure(self):
        from unittest import mock

        session = self._session(self._response(None))
        with mock.patch.object(self.core, "new_http_session", return_value=session):
            result = self.signer._request({}, "CheckInPreflight", "query")
        self.assertIsInstance(result, self.core.SignResult)
        self.assertEqual(result.status, "failed")
        self.assertIn("空响应", result.message)
        self.assertIn("CheckInPreflight", result.message)

    def test_preflight_null_goto_returns_failure_without_exception(self):
        core = self.core
        signer = make_stub_signer(core, [
            {"goto": None, "before": {"html": ""}},
        ])
        rule = {"engine": "browserless", "mode": "open_page",
                "path": "/attendance.php"}
        result = signer.sign(
            {"url": "https://example.test/", "cookie": "a=1", "ua": ""}, rule)
        self.assertEqual(result.status, "failed")
        self.assertIn("空导航状态", result.message)
        self.assertEqual([call[0] for call in signer.calls], ["CheckInPreflight"])

    def test_errors_without_any_data_still_fail(self):
        from unittest import mock

        payload = {"data": None,
                   "errors": [{"message": "Field 'solve' is not defined",
                               "path": ["solve"]}]}
        session = self._session(self._response(payload))
        with mock.patch.object(self.core, "new_http_session", return_value=session):
            result = self.signer._request({}, "CheckIn", "query")
        self.assertIsInstance(result, self.core.SignResult)
        self.assertEqual(result.status, "failed")
        self.assertIn("Field", result.message)


class ZeroTimeActivityTests(unittest.TestCase):
    """整零点时间是被补零的日期字段，不能当最近动向。"""

    def test_zero_time_is_ignored(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                self.assertEqual(core.extract_activity(
                    "<div>最近动向: 2026-05-06 00:00:00</div>"), {})
                self.assertEqual(core.extract_activity(
                    "<div>加入日期 2026-05-06 00:00:00</div>"), {})

    def test_announcement_date_is_not_activity(self):
        # 皇后 index.php 的「开启全站Free」公告：没有「最近动向」字样，不能当动向
        for core in CORES:
            with self.subTest(core=core.__name__):
                self.assertEqual(core.extract_activity(
                    "<div>北京时间2026-05-06 00:00:00 至 2026-05-10 23:59:59 开启全站Free。</div>"), {})

    def test_open_cd_profile_row(self):
        # 皇后的真实资料页片段：最近動向 + span 里的相对时间
        for core in CORES:
            with self.subTest(core=core.__name__):
                found = core.extract_activity(
                    '<tr><td class="rowhead">最近動向</td><td class="rowfollow">'
                    '2026-10-20 21:00:49 (<span title="2026-10-20 21:00:49">1分前</span>)</td></tr>')
                self.assertTrue(found.get("last_seen", "").startswith("2026-10-20 21:00:49"))
                self.assertIn("1分前", found.get("last_seen", ""))

    def test_relative_suffix_kept(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                found = core.extract_activity(
                    "<div>最近动向: 2026-10-20 20:31:12 ( 2分钟前 )</div>")
                self.assertIn("2分钟前", found.get("last_seen", ""))



class CaptchaSubmissionModeTests(unittest.TestCase):
    def test_captcha_presets_explicitly_submit(self):
        hosts = (
            "playlet.cc", "our.kelu.one", "p.t-baozi.cc",
            "oshen.win", "ptsbao.club", "hdsky.me",
        )
        for core in CORES:
            with self.subTest(core=core.__name__):
                for host in hosts:
                    rule = core.resolve_rule(
                        {"url": f"https://{host}/", "cookie": "c=1"}, {})
                    self.assertIn(rule.get("submit_method", "click"),
                                  {"click", "dom_click"}, host)
                opencd = core.resolve_rule(
                    {"url": "https://open.cd/", "cookie": "c=1"}, {})
                self.assertEqual(opencd["submit_method"], "ajax")


class PtsBaoTests(unittest.TestCase):
    """烧包（ptsbao.club）：图片验证码签到预设 + JWT 形式 cookie 的 uid 解析。"""

    COOKIE = ('c_secure_pass=eyJ1c2VyX2lkIjo5MDAzMjAsImV4cGlyZXMiOjE4MjQwNDMzNTd9'
              'LjhkMDQyMzBjNDU3MDYxYzI2ZTdiNzNiZjRmODNmYWE0ZTEwNjYwMzFmMTY1MjMz'
              'Y2ZjYmM2MjFhYTU4ZWVmYzk%3D')

    def test_preset(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.DEFAULT_RULES["ptsbao.club"]
                self.assertEqual(rule["path"], "/attendance.php")
                self.assertEqual(rule["mode"], "image")
                self.assertEqual(rule["captcha_input_selector"], "form input[name='imagestring']")
                self.assertEqual(rule["submit_method"], "click")

    def test_cookie_uid_from_jwt(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                self.assertEqual(core.cookie_uid(self.COOKIE), "900320")
                self.assertEqual(core.cookie_uid("c_secure_uid=ODQ2NTY%3D"), "84656")

    def test_classify_states(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.DEFAULT_RULES["ptsbao.club"]
                self.assertEqual(core.classify("<div>签到成功，获得 100 魔力值</div>", rule).status, "success")
                self.assertEqual(core.classify("<div>今日已签到</div>", rule).status, "already")


class HtptTests(unittest.TestCase):
    """海棠PT（htpt.cc）：日历式每日签到。"""

    def test_preset(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.DEFAULT_RULES["htpt.cc"]
                self.assertEqual(rule["path"], "/attendance.php")
                self.assertEqual(rule["activity_path"], "/userdetails.php")
                self.assertEqual(rule["engine"], "http")

    def test_already_signed_page(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.DEFAULT_RULES["htpt.cc"]
                page = "<span>今日已签到 ✓（连续 100 天，今日获得 350 魔力值）</span>"
                result = core.classify(page, rule)
                self.assertEqual(result.status, "already")
                self.assertIn("350", core.extract_bonus(page, rule))

    def test_success_keywords(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.DEFAULT_RULES["htpt.cc"]
                self.assertEqual(core.classify("<div>签到成功</div>", rule).status, "success")

    def test_cookie_uid(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                self.assertEqual(core.cookie_uid("c_secure_uid=Njc2NjEz"), "676613")


class SecondFactorTests(unittest.TestCase):
    """站点要求二级验证时要说清楚原因。"""

    def test_second_factor_page(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                page = ("<title>示例站点 :: 异地登录安全验证</title>"
                        "<div>安全 验证 2FA 忘记二级验证? 点击这里自助解绑 立即提交</div>")
                result = core.classify(page, {})
                self.assertEqual(result.status, "failed")
                self.assertIn("二级验证", result.message)

    def test_normal_page_still_works(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                self.assertEqual(core.classify("<div>签到成功</div>", {}).status, "success")


class HtptModuleTests(unittest.TestCase):
    """海棠PT 站点模块：GET 判断 → POST action=sign → 回读确认。"""

    def _module(self):
        import importlib.util
        import sys
        path = ROOT / "plugins.v2" / "ptsitesignin" / "sites" / "htpt.py"
        if not path.is_file():
            path = ROOT / "plugins.v3" / "ptsitesignin" / "sites" / "htpt.py"
        spec = importlib.util.spec_from_file_location("htpt_module", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["htpt_module"] = module
        spec.loader.exec_module(module)
        return module

    class _Ctx:
        def __init__(self, pages, status=200):
            self.pages = list(pages)
            self.status = status
            self.posts = []

        def page(self, url, **kwargs):
            return self.pages.pop(0) if len(self.pages) > 1 else (self.pages[0] if self.pages else "")

        def post(self, url, data=None, headers=None, **kwargs):
            self.posts.append((url, dict(data or {})))

            class _Resp:
                status_code = 200

            return _Resp()

    UNSIGNED = "<form method='post' action='attendance.php'><input type='hidden' name='action' value='sign' /><button>立即签到（连续第 101 天，可获得 50 魔力值）</button></form>"
    SIGNED = "<span>今日已签到 \u2713（连续 101 天，今日获得 50 魔力值）</span>"

    def test_sign_flow(self):
        module = self._module()
        ctx = self._Ctx([self.UNSIGNED, self.SIGNED])
        ok, message = module.Htpt().signin({"url": "https://www.htpt.cc"}, ctx)
        self.assertTrue(ok)
        self.assertIn("50", message)
        self.assertEqual(ctx.posts[0][1], {"action": "sign"})

    def test_already_signed(self):
        module = self._module()
        ok, message = module.Htpt().signin({"url": "https://www.htpt.cc"}, self._Ctx([self.SIGNED]))
        self.assertTrue(ok)
        self.assertIn("已签到", message)

    def test_no_entry(self):
        module = self._module()
        ok, message = module.Htpt().signin({"url": "https://www.htpt.cc"}, self._Ctx(["<html>无内容</html>"]))
        self.assertFalse(ok)
        self.assertIn("立即签到", message)



class FarmModuleTests(unittest.TestCase):
    """自由农场（0ff.cc / pt.0ff.cc）：滑块接口直连签到。"""

    def _module(self):
        import importlib.util
        import sys
        path = ROOT / "plugins.v2" / "ptsitesignin" / "sites" / "farm.py"
        if not path.is_file():
            path = ROOT / "plugins.v3" / "ptsitesignin" / "sites" / "farm.py"
        spec = importlib.util.spec_from_file_location("farm_module", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["farm_module"] = module
        spec.loader.exec_module(module)
        return module

    class _Ctx:
        def __init__(self, pages, status=200):
            self.pages = pages          # dict: url 片段 -> 内容
            self.status = status
            self.hits = []

        def page(self, url, **kwargs):
            self.hits.append(url)
            for key, value in self.pages.items():
                if key in url:
                    return value
            return ""

        def get(self, url, headers=None, **kwargs):
            self.hits.append(url)

            class _Resp:
                status_code = self.status

            return _Resp()

    UNSIGNED = ("<html><script src=\"/static/js/slide_check_9f2a.js\"></script>"
                "<div>拖动滑块验证</div></html>")
    SCRIPT = "const url = '/api/v1/set_access_token-abc123?x=1';"
    SIGNED = "<html><div>今日已签到</div></html>"

    def test_match_domains(self):
        module = self._module()
        self.assertTrue(module.Farm.match("https://0ff.cc/"))
        self.assertTrue(module.Farm.match("https://pt.0ff.cc/attendance.php"))
        self.assertFalse(module.Farm.match("https://other.example/"))

    def test_sign_flow(self):
        module = self._module()
        ctx = self._Ctx({
            "attendance.php": self.UNSIGNED,
            "slide_check_9f2a.js": self.SCRIPT,
        })
        # 第三次读签到页返回已签到
        calls = {"n": 0}
        original = ctx.page

        def page(url, **kwargs):
            if "attendance.php" in url:
                calls["n"] += 1
                return self.UNSIGNED if calls["n"] == 1 else self.SIGNED
            return original(url, **kwargs)

        ctx.page = page
        ok, message = module.Farm().signin({"url": "https://pt.0ff.cc"}, ctx)
        self.assertTrue(ok, message)
        self.assertIn("签到成功", message)
        self.assertTrue(any("set_access_token" in hit for hit in ctx.hits))

    def test_no_slide_script(self):
        module = self._module()
        ctx = self._Ctx({"attendance.php": "<html>普通页面</html>"})
        ok, message = module.Farm().signin({"url": "https://0ff.cc"}, ctx)
        self.assertFalse(ok)
        self.assertIn("滑块", message)


class YemaAltchaTests(unittest.TestCase):
    """YemaPT 改成 altcha 模式（原来是直连旧接口，早失效）。"""

    def test_rule_fields(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.DEFAULT_RULES["yemapt.org"]
                self.assertEqual(rule["mode"], "altcha")
                self.assertEqual(rule["route_fragment"], "#/user/growth?tab=checkIn")
                self.assertIn("已签到，明日继续", rule["already_keywords"])

    def test_farm_presets(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                for domain in ("0ff.cc", "pt.0ff.cc"):
                    self.assertEqual(core.DEFAULT_RULES[domain]["path"], "/attendance.php")
                self.assertIsNotNone(core.site_module_for("https://pt.0ff.cc/"))



class ModuleFallbackTests(unittest.TestCase):
    """模块失败时不能挡住规则引擎（天空 HDSky 的 HTTP/OCR → Browserless 兜底）。"""

    def _plugin(self):
        """复用 test_plugin_page 里已经搭好 MoviePilot 桩的插件模块。"""
        from tests.v3.ptsitesignin import test_plugin_page
        return test_plugin_page.PLUGINS[0]

    def test_failed_module_falls_back_to_engine(self):
        module = self._plugin()
        plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
        plugin._timeout = 30
        plugin._proxies_for = lambda info: None            # type: ignore[method-assign]
        plugin._should_fallback = lambda rule, outcome: False  # type: ignore[method-assign]

        calls = {}

        def fake_sign(info, rule):
            calls["engine"] = rule.get("engine")
            return module.SignResult("success", "签到成功")

        class _Signer:
            def sign(self, info, rule):
                return fake_sign(info, rule)

        outcome = plugin._sign_with_engine(
            {"url": "https://hdsky.me"}, {"engine": "browserless", "path": "/index.php"},
            "browserless", _Signer(), "天空")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.status, "success")
        self.assertEqual(calls["engine"], "browserless")

    def test_missing_signer_reports_reason(self):
        module = self._plugin()
        plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
        plugin._timeout = 30
        plugin._proxies_for = lambda info: None            # type: ignore[method-assign]
        outcome = plugin._sign_with_engine(
            {"url": "https://hdsky.me"}, {"engine": "browserless"}, "browserless", None, "天空")
        self.assertEqual(outcome.status, "failed")
        self.assertIn("Browserless", outcome.message)

    def test_local_playwright_success_does_not_use_browserless(self):
        from unittest import mock

        module = self._plugin()
        plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
        plugin._timeout = 30
        plugin._proxies_for = lambda info: None  # type: ignore[method-assign]

        class _Signer:
            def __init__(self):
                self.calls = 0

            def sign(self, info, rule):
                self.calls += 1
                return module.SignResult("success", "should not run")

        signer = _Signer()
        with mock.patch.object(module, "playwright_sign",
                               return_value=module.SignResult("success", "本机签到成功")):
            outcome = plugin._sign_with_engine(
                {"url": "https://signin.example.test", "username": "u", "password": "p"},
                {"engine": "playwright", "path": "/calendar", "browserless_fallback": True},
                "playwright", signer, "示例站点")
        self.assertEqual(outcome.status, "success")
        self.assertEqual(signer.calls, 0)

    def test_local_playwright_failure_then_uses_browserless(self):
        from unittest import mock

        module = self._plugin()
        plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
        plugin._timeout = 30
        plugin._proxies_for = lambda info: None  # type: ignore[method-assign]

        captured = {}

        class _Signer:
            def __init__(self):
                self.calls = 0

            def sign(self, info, rule):
                self.calls += 1
                captured.update(rule)
                return module.SignResult("success", "Browserless 签到成功")

        signer = _Signer()
        with mock.patch.object(module, "playwright_sign",
                               return_value=module.SignResult("failed", "本机未取得 token")):
            outcome = plugin._sign_with_engine(
                {"url": "https://signin.example.test", "username": "u", "password": "p"},
                {"engine": "playwright", "path": "/calendar", "browserless_fallback": True,
                 "retry_paths": ["/"]},
                "playwright", signer, "示例站点")
        self.assertEqual(outcome.status, "success")
        self.assertIn("本机 Playwright 失败", outcome.message)
        self.assertIn("Browserless", outcome.message)
        self.assertEqual(signer.calls, 1)
        self.assertEqual(captured["engine"], "browserless")
        self.assertEqual(captured["mode"], "open_page")
        self.assertEqual(captured["retry_paths"], ["/"])

    def test_missing_local_playwright_then_uses_browserless(self):
        from unittest import mock

        module = self._plugin()
        plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
        plugin._timeout = 30
        plugin._proxies_for = lambda info: None  # type: ignore[method-assign]

        class _Signer:
            def sign(self, info, rule):
                return module.SignResult("success", "Browserless 签到成功")

        with mock.patch.object(module, "playwright_sign", return_value=None):
            outcome = plugin._sign_with_engine(
                {"url": "https://signin.example.test", "username": "u", "password": "p"},
                {"engine": "playwright", "path": "/calendar", "browserless_fallback": True},
                "playwright", _Signer(), "示例站点")
        self.assertEqual(outcome.status, "success")
        self.assertIn("本机未提供 Playwright", outcome.message)

    def test_disabled_browserless_fallback_is_honoured(self):
        module = self._plugin()
        plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
        plugin._timeout = 30
        plugin._proxies_for = lambda info: None  # type: ignore[method-assign]

        class _Signer:
            def __init__(self):
                self.calls = 0

            def sign(self, info, rule):
                self.calls += 1
                return module.SignResult("success", "不应执行")

        signer = _Signer()
        with mock.patch.object(module, "playwright_sign", return_value=None):
            outcome = plugin._sign_with_engine(
                {"url": "https://u2.dmhy.org", "cookie": "u2=1"},
                {"engine": "playwright", "path": "/showup.php",
                 "browserless_fallback": False},
                "playwright", signer, "动漫花园")
        self.assertEqual(outcome.status, "failed")
        self.assertIn("未配置 Browserless", outcome.message)
        self.assertEqual(signer.calls, 0)

    def test_browserless_fallback_record_keeps_playwright_engine(self):
        from unittest import mock

        module = self._plugin()
        plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
        plugin._timeout = 30
        plugin._proxies_for = lambda info: None  # type: ignore[method-assign]
        plugin._read_activity = False
        plugin._now = lambda: "2026-11-02 12:00:00"  # type: ignore[method-assign]

        class _Signer:
            def sign(self, info, rule):
                return module.SignResult("success", "Browserless 签到成功")

        info = {"id": 1, "name": "示例站点", "url": "https://signin.example.test",
                "cookie": "c=1"}
        rules = {"signin.example.test": {
            "engine": "playwright", "path": "/calendar", "browserless_fallback": True,
        }}
        with mock.patch.object(module, "run_site_module", return_value=None), \
                mock.patch.object(module, "playwright_sign",
                                  return_value=module.SignResult("failed", "本机失败")):
            row = plugin._sign_one(info, rules, _Signer())
        self.assertEqual(row["status"], "success")
        self.assertEqual(row["engine"], "playwright")
        self.assertIn("Browserless", row["message"])


class DedicatedBrowserlessFlowTests(unittest.TestCase):
    """专用 Browserless 流程：账号登录、空闲解锁、solve 后最多重试一次。"""

    SESSION_1 = "https://sessions.browserless.io/e/flow-1/bql"
    SESSION_2 = "https://sessions.browserless.io/e/flow-2/bql"

    @classmethod
    def cores(cls):
        return [core for core in CORES if hasattr(core, "build_piggo_prepare_query")]

    def _signer(self, core, responses):
        return make_stub_signer(core, responses)

    def _rule(self, core):
        return dict(DEDICATED_BROWSER_FLOW_RULE)

    def _site(self, cookie="", username="demo-user", password="demo-password"):
        site = {"url": "https://signin.example.test", "cookie": cookie, "ua": "Test UA"}
        if username:
            site["username"] = username
        if password:
            site["password"] = password
        return site

    def _prepare(self, state, *, login_submitted=False, unlock_submitted=False,
                 session=None):
        if session is None:
            session = self.SESSION_1
        payload = {
            "login": {"value": browser_flow_value({"submitted": login_submitted})},
            "unlock": {"value": browser_flow_value({"submitted": unlock_submitted})},
            "state": {"value": browser_flow_value(state)},
            "html": {"html": "<html><body>calendar</body></html>"},
        }
        if session:
            payload["session"] = {"browserQLEndpoint": session}
        return payload

    def _solve(self, *, before=None, clicked=True, token="",
               after=None, session=None):
        if session is None:
            session = self.SESSION_2
        payload = {
            "stateBefore": {"value": browser_flow_value(before or browser_flow_state(actionable=True))},
            "click": {"value": browser_flow_value({"clicked": clicked, "reason": "test"})},
            "solve": {"found": bool(token), "solved": bool(token), "token": token},
            "stateAfter": {"value": browser_flow_value(after or browser_flow_state())},
        }
        if session:
            payload["session"] = {"browserQLEndpoint": session}
        return payload

    def _submit(self, *, injected=True, clicked=True, after=None,
                html="<html><body>calendar</body></html>"):
        return {
            "inject": {"value": browser_flow_value({"injected": injected, "clicked": clicked})},
            "stateAfter": {"value": browser_flow_value(after or browser_flow_state())},
            "html": {"html": html},
        }

    def test_account_password_without_cookie_uses_three_stage_flow(self):
        for core in self.cores():
            with self.subTest(core=core.__name__):
                signer = self._signer(core, [
                    self._prepare(browser_flow_state(actionable=True), login_submitted=True),
                    self._solve(token="synthetic-turnstile-token"),
                    self._submit(after=browser_flow_state(already=True, text="已签到")),
                ])
                result = signer.sign(self._site(), self._rule(core))
                self.assertEqual(result.status, "success")
                self.assertEqual([call[0] for call in signer.calls],
                                 ["PiggoPrepare", "PiggoSolve", "PiggoSubmit"])
                self.assertEqual(signer.calls[0][1]["cookies"], [])
                self.assertEqual(signer.endpoints[0], None)
                self.assertIn("flow-1", signer.endpoints[1])
                self.assertIn("flow-2", signer.endpoints[2])
                self.assertNotIn("demo-password", result.message)
                self.assertNotIn("synthetic-turnstile-token", result.message)
                for query in signer.queries:
                    self.assertIn(
                        "waitForSelector(selector:$readySelector,timeout:$calendarWait,visible:true)",
                        query)
                for _, variables in signer.calls:
                    self.assertIn("readySelector", variables)
                    self.assertEqual(variables["calendarWait"], 20000)

    def test_calendar_skeleton_timeout_has_precise_message(self):
        for core in self.cores():
            with self.subTest(core=core.__name__):
                signer = self._signer(core, [
                    self._prepare(browser_flow_state(
                        present=False,
                        calendar={"found": True, "loading": True, "ready": False})),
                ])
                result = signer.sign(self._site(), self._rule(core))
                self.assertEqual(result.status, "failed")
                self.assertIn("仍在显示加载骨架屏", result.message)
                self.assertNotIn("retry_paths", result.message)
                self.assertEqual([call[0] for call in signer.calls], ["PiggoPrepare"])

    def test_calendar_loaded_without_control_has_precise_message(self):
        for core in self.cores():
            with self.subTest(core=core.__name__):
                signer = self._signer(core, [
                    self._prepare(browser_flow_state(
                        present=False,
                        calendar={"found": True, "loading": False, "ready": True})),
                ])
                result = signer.sign(self._site(), self._rule(core))
                self.assertEqual(result.status, "failed")
                self.assertIn("签到日历已加载", result.message)
                self.assertNotIn("retry_paths", result.message)
                self.assertEqual([call[0] for call in signer.calls], ["PiggoPrepare"])

    def test_state_script_distinguishes_loading_from_ready_calendar(self):
        for core in self.cores():
            with self.subTest(core=core.__name__):
                script = core._piggo_state_script(self._rule(core))
                self.assertIn('document.querySelector(".cal-wrap")', script)
                self.assertIn("document.querySelector(\".cal-wrap[aria-busy='true']\")", script)
                self.assertIn("calendar: {found: !!calendarNode, loading: calendarLoading", script)
                self.assertIn("ready: !!calendarNode && !calendarLoading", script)

    def test_wait_budget_covers_all_three_stages(self):
        for core in self.cores():
            with self.subTest(core=core.__name__):
                rule = self._rule(core)
                budget = core.bql_wait_budget_ms(rule)
                required = (
                    core.browserless_calendar_wait_ms(rule) * 3
                    + core.solve_timeout_ms(rule)
                    + core.navigation_wait_ms(rule) * 2
                    + int(rule["browserless_click_wait"]) * 2
                    + int(rule["browserless_auth_wait"]) * 2
                )
                self.assertGreaterEqual(budget, required)

    def test_missing_token_never_calls_submit_stage(self):
        for core in self.cores():
            with self.subTest(core=core.__name__):
                signer = self._signer(core, [
                    self._prepare(browser_flow_state(actionable=True)),
                    self._solve(token=""),
                ])
                result = signer.sign(self._site(), self._rule(core))
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.challenge, "captcha")
                self.assertIn("未进行第二次提交", result.message)
                self.assertEqual([call[0] for call in signer.calls],
                                 ["PiggoPrepare", "PiggoSolve"])

    def test_skip_control_is_not_success(self):
        for core in self.cores():
            with self.subTest(core=core.__name__):
                signer = self._signer(core, [
                    self._prepare(browser_flow_state(skip=True, text="补签")),
                ])
                result = signer.sign(self._site(), self._rule(core))
                self.assertEqual(result.status, "failed")
                self.assertIn("补签", result.message)
                self.assertEqual(len(signer.calls), 1)

    def test_final_result_only_trusts_today_control(self):
        for core in self.cores():
            with self.subTest(core=core.__name__):
                signer = self._signer(core, [
                    self._prepare(browser_flow_state(actionable=True)),
                    self._solve(token="synthetic-turnstile-token"),
                    self._submit(clicked=False,
                                 after=browser_flow_state(skip=True, text="补签"),
                                 html="<html><body>签到成功</body></html>"),
                ])
                result = signer.sign(self._site(), self._rule(core))
                self.assertEqual(result.status, "failed")
                self.assertNotIn("签到成功", result.message)
                self.assertIn("未再次点击", result.message)

    def test_login_failure_has_clear_reason(self):
        for core in self.cores():
            with self.subTest(core=core.__name__):
                signer = self._signer(core, [
                    self._prepare(browser_flow_state(login=True), login_submitted=True),
                ])
                result = signer.sign(self._site(), self._rule(core))
                self.assertEqual(result.status, "failed")
                self.assertIn("自动登录失败", result.message)
                self.assertNotIn("demo-password", result.message)

    def test_unlock_failure_has_clear_reason(self):
        for core in self.cores():
            with self.subTest(core=core.__name__):
                signer = self._signer(core, [
                    self._prepare(browser_flow_state(step_up=True, locked=True),
                                  unlock_submitted=True),
                ])
                result = signer.sign(self._site(), self._rule(core))
                self.assertEqual(result.status, "failed")
                self.assertIn("空闲解锁失败", result.message)
                self.assertNotIn("demo-password", result.message)

    def test_no_credentials_or_cookie_fails_before_request(self):
        for core in self.cores():
            with self.subTest(core=core.__name__):
                signer = self._signer(core, [])
                result = signer.sign(self._site(username="", password=""), self._rule(core))
                self.assertEqual(result.status, "failed")
                self.assertIn("账号密码或 Cookie", result.message)
                self.assertEqual(signer.calls, [])

    def test_exception_details_are_hidden(self):
        for core in self.cores():
            with self.subTest(core=core.__name__):
                signer = self._signer(core, [])
                secret = "DO_NOT_LEAK_PASSWORD"

                def fail(*args, **kwargs):
                    raise RuntimeError(secret)

                signer._request = fail
                result = signer.sign(self._site(password=secret), self._rule(core))
                self.assertEqual(result.status, "failed")
                self.assertNotIn(secret, result.message)
                self.assertIn("异常详情已隐藏", result.message)


class RuleKeyUniquenessTests(unittest.TestCase):
    """DEFAULT_RULES 里不能有重复键（重复时后一份会静默覆盖前一份）。"""

    def test_no_duplicate_domains(self):
        import re
        from collections import Counter
        for directory in PLUGIN_DIRS:
            with self.subTest(plugin=directory.name):
                # 规则已从 core.py 拆到 default_rules.py；兼容还没有拆分文件的插件目录。
                rules_file = directory / "default_rules.py"
                if not rules_file.is_file():
                    rules_file = directory / "core.py"
                text = rules_file.read_text(encoding="utf-8")
                start = text.index("DEFAULT_RULES")
                brace = text.index("{", start)
                depth = 0
                end = None
                for i in range(brace, len(text)):
                    if text[i] == "{":
                        depth += 1
                    elif text[i] == "}":
                        depth -= 1
                        if depth == 0:
                            end = i + 1
                            break
                keys = re.findall(r'^    "([^"]+)": \{', text[brace:end], re.M)
                duplicated = [k for k, c in Counter(keys).items() if c > 1]
                self.assertEqual(duplicated, [], f"重复的站点规则：{duplicated}")


class PlaywrightPathsTests(unittest.TestCase):
    """本机浏览器引擎的页面顺序：主 path 在前，retry_paths 兜底。"""

    def test_paths_order_and_dedup(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                self.assertEqual(core.playwright_paths({"path": "/a", "retry_paths": ["/b", "/a"]}),
                                 ["/a", "/b"])
                self.assertEqual(core.playwright_paths({"retry_paths": ["/x"]}),
                                 [core.DEFAULT_HTTP_PATH, "/x"])
                self.assertEqual(core.playwright_paths({}), [core.DEFAULT_HTTP_PATH])

class HdwingRuleTests(unittest.TestCase):
    def test_hdwing_uses_plugin_signin(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.resolve_rule(
                    {"url": "https://hdwing.org/", "cookie": "c=1"}, {})
                self.assertEqual(rule["engine"], "http")
                self.assertEqual(rule["path"], "/plugin_sign-in.php")
                success = core.judge_http(
                    "<html><body>签到成功，获得 10 魔力值</body></html>", rule)
                self.assertEqual(success.status, "success")
                already = core.judge_http(
                    '<html><body><a href="plugin_sign-in.php?cmd=show-log">签到日志</a>'
                    "</body></html>", rule)
                self.assertEqual(already.status, "already")


class HaidanHduptRecognitionTests(unittest.TestCase):
    """海胆之家和好多油（HDU）签到成功后的真实标记。"""

    def test_haidan_input_value_is_already_signed(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.resolve_rule(
                    {"url": "https://www.haidan.cc/", "cookie": "c=1"}, {})
                legacy = core.resolve_rule(
                    {"url": "https://www.haidan.video/", "cookie": "c=1"}, {})
                self.assertEqual(legacy["path"], rule["path"])
                self.assertEqual(legacy["signin_path"], rule["signin_path"])
                result = core.judge_http(
                    '<html><body><input type="submit" disabled value="已经打卡" />'
                    "</body></html>", rule)
                self.assertIn(result.status, {"success", "already"})

    def test_hdupt_numeric_success_and_html_already_marker(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.resolve_rule(
                    {"url": "https://pt.hdupt.com/", "cookie": "c=1"}, {})
                self.assertEqual(rule["path"], "/index.php")
                self.assertEqual(rule["signin_path"], "/added.php?action=qiandao")
                self.assertEqual(rule["signin_method"], "GET")
                success = core.judge_http(".23", rule)
                self.assertEqual(success.status, "success")
                already = core.judge_http(
                    '<html><body><span id="yiqiandao">今日已签到</span></body></html>',
                    rule)
                self.assertEqual(already.status, "already")

    def test_hdupt_upxin_alias(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                original = core.resolve_rule(
                    {"url": "https://pt.hdupt.com/", "cookie": "c=1"}, {})
                alias = core.resolve_rule(
                    {"url": "https://pt.upxin.net/", "cookie": "c=1"}, {})
                self.assertEqual(alias["path"], original["path"])
                self.assertEqual(alias["success"], original["success"])


class DomainAliasTests(unittest.TestCase):
    """站点换域名：通过别名映射沿用原规则（杜比 hddolby.com → uhddolby.com）。"""

    def test_new_domain_uses_same_rule(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                old = core.preset_for_host("hddolby.com")
                self.assertIsNotNone(old)
                for host in ("uhddolby.com", "www.uhddolby.com", "pt.uhddolby.com"):
                    rule = core.preset_for_host(host)
                    self.assertIsNotNone(rule, host)
                    self.assertEqual(rule["path"], old["path"])
                    self.assertIn("签到已得", rule["already_keywords"])

    def test_unknown_subdomain_still_none(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                self.assertIsNone(core.preset_for_host("unknown.example.invalid"))


class BrowserCookieModeTests(unittest.TestCase):
    """浏览器流程的 Cookie 要写进 Cookie 存储，而不是固定请求头。"""

    COOKIE = ("cf_clearance=abc; site_session=xyz; sl-session=qq==; "
              "sl-challenge-server=cloud")

    def test_cookie_list(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                items = core.cookie_list_for_context(
                    self.COOKIE, "https://signin.example.test/index.php")
                names = [item["name"] for item in items]
                self.assertIn("cf_clearance", names)
                self.assertIn("sl-session", names)
                self.assertTrue(all(
                    item["url"] == "https://signin.example.test/" for item in items))

    def test_bad_url_returns_empty(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                self.assertEqual(core.cookie_list_for_context(self.COOKIE, ""), [])


class BrowserSdkLauncherTests(unittest.TestCase):
    """V3 本机浏览器应优先走官方稳定 SDK，并确保上下文关闭。"""

    def test_sdk_context_is_preferred_and_closed(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                class Page:
                    def __init__(self):
                        self.closed = False

                    def close(self):
                        self.closed = True

                class Context:
                    def __init__(self):
                        self.headers = None
                        self.closed = False
                        self.page = Page()

                    def set_extra_http_headers(self, headers):
                        self.headers = dict(headers)

                    def new_page(self):
                        return self.page

                    def close(self):
                        self.closed = True

                context = Context()
                launch_kwargs = {}

                def launcher(**kwargs):
                    launch_kwargs.update(kwargs)
                    return context

                with mock.patch.object(core, "_load_browser_launcher", return_value=launcher), \
                        mock.patch.object(core, "_load_playwright_helper",
                                          side_effect=AssertionError("不应走旧助手")):
                    outcome = core._run_browser_callback(
                        lambda page: {"ok": page is context.page},
                        cookies="a=1; b=2", ua="Test UA",
                        proxies={"https": "http://proxy.example:8080"}, timeout=90)

                self.assertEqual(outcome, {"ok": True})
                self.assertEqual(launch_kwargs["headless"], True)
                self.assertEqual(launch_kwargs["user_agent"], "Test UA")
                self.assertEqual(launch_kwargs["proxy"],
                                 {"server": "http://proxy.example:8080"})
                self.assertEqual(context.headers, {"Cookie": "a=1; b=2"})
                self.assertTrue(context.page.closed)
                self.assertTrue(context.closed)

    def test_sdk_launcher_uses_humanize_and_retries_without_unsupported_kwargs(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                class Page:
                    def close(self):
                        pass

                class Context:
                    def __init__(self):
                        self.closed = False

                    def new_page(self):
                        return Page()

                    def close(self):
                        self.closed = True

                context = Context()
                calls = []

                def launcher(**kwargs):
                    calls.append(dict(kwargs))
                    if "humanize" in kwargs:
                        raise TypeError("unsupported humanize")
                    return context

                with mock.patch.object(core, "_load_browser_launcher", return_value=launcher), \
                        mock.patch.object(core, "_cloakbrowser_runtime_options", return_value={
                            "humanize": True, "human_preset": "careful"}):
                    outcome = core._run_browser_callback(lambda page: "ok", timeout=90)
                self.assertEqual(outcome, "ok")
                self.assertTrue(calls[0]["humanize"])
                self.assertEqual(calls[0]["human_preset"], "careful")
                self.assertNotIn("humanize", calls[1])
                self.assertNotIn("human_preset", calls[1])
                self.assertTrue(context.closed)

    def test_browser_proxy_config_strips_credentials(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                config = core.browser_proxy_config(
                    {"https": "http://user:p%40ss@proxy.example:8080"})
                self.assertEqual(config, {
                    "server": "http://proxy.example:8080",
                    "username": "user",
                    "password": "p@ss",
                })


class PlaywrightDiagnosticTests(unittest.TestCase):
    def test_page_diagnostic_reports_u2_state(self):
        state = {
            "title": "U2分享園@動漫花園 :: 每日签到",
            "hasLogout": True,
            "hasLoginForm": False,
            "hasReqForm": False,
            "answerButtons": 0,
            "signedText": "已签到",
            "hasChallenge": False,
            "url": "https://u2.dmhy.org/showup.php",
            "bodyText": "不应输出的用户正文",
        }
        for core in CORES:
            with self.subTest(core=core.__name__):
                text = core.playwright_page_diagnostic(state, detailed=True)
                self.assertIn("U2分享園", text)
                self.assertIn("登录态=已登录", text)
                self.assertIn("req表单=无", text)
                self.assertIn("答题按钮=0", text)
                self.assertIn("已签到入口=有", text)
                self.assertNotIn("不应输出", text)

    def test_page_diagnostic_is_concise_by_default(self):
        state = {
            "title": "普通站点", "url": "https://example.test/showup.php",
            "hasLogout": True, "hasLoginForm": False, "hasReqForm": True,
            "answerButtons": 4, "signedText": "", "hasChallenge": False,
            "bodyText": "普通站点正文",
        }
        for core in CORES:
            with self.subTest(core=core.__name__):
                text = core.playwright_page_diagnostic(
                    state, "net::ERR_TEST", detailed=False)
                self.assertNotIn("地址", text)
                self.assertNotIn("导航异常", text)
                self.assertNotIn("正文", text)

    def test_page_diagnostic_includes_navigation_error_page(self):
        state = {
            "title": "u2.dmhy.org", "url": "https://u2.dmhy.org/showup.php",
            "hasLogout": False, "hasLoginForm": False, "hasReqForm": False,
            "answerButtons": 0, "signedText": "", "hasChallenge": False,
            "bodyText": "This site can’t be reached ERR_TUNNEL_CONNECTION_FAILED",
        }
        for core in CORES:
            with self.subTest(core=core.__name__):
                text = core.playwright_page_diagnostic(
                    state, "net::ERR_TUNNEL_CONNECTION_FAILED", detailed=True)
                self.assertIn("导航异常", text)
                self.assertIn("ERR_TUNNEL_CONNECTION_FAILED", text)
                self.assertIn("正文", text)


class PlaywrightCaptchaTests(unittest.TestCase):
    """签到接口要求 Turnstile 时，必须诚实失败且最多提交两次。"""

    RULE = {
        "engine": "playwright",
        "path": "/calendar",
        "submit_method": "dom_click",
        "submit_selector": ".cal-att-pill.act",
        "submit_text": "签到",
        "playwright_state_selector": ".cal-att-pill",
        "playwright_already_texts": ["已签到"],
        "playwright_skip_texts": ["补签"],
        "captcha_response_path": "/v1/web/calendar/attendance",
        "playwright_captcha_token_selector": "input[name='cf-turnstile-response']",
        "playwright_captcha_wait": 1,
        "cloudflare_wait": 1,
        "wait": 1,
    }

    class _Response:
        def __init__(self, url, status, payload):
            self.url = url
            self.status = status
            self._payload = payload
            self.json_calls = 0

        def json(self):
            self.json_calls += 1
            return self._payload

    class _CalendarPage:
        def __init__(self, core, token_ready, ready_states=None, control_present=True):
            self.core = core
            self.token_ready = token_ready
            self.ready_states = list(ready_states or [])
            self.page_ready_calls = 0
            self.control_present = control_present
            self.click_count = 0
            self.listeners = {}
            self.response = PlaywrightCaptchaTests._Response(
                "https://signin.example.test/v1/web/calendar/attendance",
                422,
                {"code": 422,
                 "data": {"message": "请完成人机验证", "need_captcha": True,
                          "site_captcha": True},
                 "token": "DO_NOT_OUTPUT"},
            )

        def goto(self, *args, **kwargs):
            return None

        def wait_for_load_state(self, *args, **kwargs):
            return None

        def content(self):
            return ('<html><body><button class="cal-att-pill act" '
                    'type="button">签到 · +10</button></body></html>')

        def on(self, event, handler):
            self.listeners.setdefault(event, []).append(handler)

        def remove_listener(self, event, handler):
            self.listeners.get(event, []).remove(handler)

        def click(self, selector, timeout=0):
            if not self.control_present:
                raise RuntimeError("control unavailable")
            self.click_count += 1
            for handler in list(self.listeners.get("response", [])):
                handler(self.response)

        def wait_for_timeout(self, timeout):
            return None

        def evaluate(self, script, args=None):
            if script == self.core._PLAYWRIGHT_PAGE_READY_JS:
                self.page_ready_calls += 1
                if self.ready_states:
                    index = min(self.page_ready_calls - 1, len(self.ready_states) - 1)
                    return dict(self.ready_states[index])
                return {"ready": True, "calendarFound": True, "calendarLoading": False,
                        "calendarReady": True, "controlFound": self.control_present,
                        "controlPresent": self.control_present}
            if script == self.core._PLAYWRIGHT_CONTROL_STATE_JS:
                if not self.control_present:
                    return {"found": False, "present": False, "disabled": False,
                            "actionable": False, "text": "", "already": False, "skip": False}
                disabled = self.click_count > 0
                return {"found": True, "present": True, "disabled": disabled,
                        "actionable": not disabled, "text": "签到 · +10",
                        "already": False, "skip": False}
            if script == self.core._PLAYWRIGHT_CAPTCHA_TOKEN_STATE_JS:
                return {"found": True, "ready": self.token_ready}
            if script in {self.core._MARK_CLICK_JS, self.core._PAGE_CLICK_JS}:
                return self.control_present
            return None

    @staticmethod
    def _run(core, token_ready, rule=None, ready_states=None, control_present=True):
        from unittest import mock

        page = PlaywrightCaptchaTests._CalendarPage(
            core, token_ready, ready_states=ready_states, control_present=control_present)

        class Helper:
            def action(self, **kwargs):
                return kwargs["callback"](page)

        site = {"url": "https://signin.example.test", "cookie": "c=1"}
        with mock.patch.object(core, "_load_playwright_helper", return_value=Helper):
            result = core.playwright_sign(site, rule or PlaywrightCaptchaTests.RULE, timeout=1)
        return result, page

    @staticmethod
    def _ready_rule(core):
        rule = dict(PlaywrightCaptchaTests.RULE)
        rule.update({
            "playwright_wait_for_ready": True,
            "playwright_ready_wait": 1000,
            "playwright_calendar_selector": ".cal-wrap",
            "playwright_calendar_loading_selector": ".cal-wrap[aria-busy='true']",
            "playwright_page_ready_selector": (
                ".cal-att-pill, .cal-wrap:not([aria-busy='true']), "
                "input[name='username'], form.step-up input[name='password']"
            ),
        })
        return rule

    def test_waits_for_spa_calendar_before_reading_controls(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                loading = {
                    "ready": False, "calendarFound": True, "calendarLoading": True,
                    "calendarReady": False, "controlFound": False, "controlPresent": False,
                }
                ready = {
                    "ready": True, "calendarFound": True, "calendarLoading": False,
                    "calendarReady": True, "controlFound": True, "controlPresent": True,
                }
                result, page = self._run(
                    core, token_ready=False, rule=self._ready_rule(core),
                    ready_states=[loading, ready])
                self.assertIsNotNone(result)
                self.assertGreaterEqual(page.page_ready_calls, 2)
                self.assertEqual(page.click_count, 1)
                self.assertIn("人机验证", result.message)

    def test_loaded_calendar_without_control_has_precise_message(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                ready = {
                    "ready": True, "calendarFound": True, "calendarLoading": False,
                    "calendarReady": True, "controlFound": False, "controlPresent": False,
                }
                result, page = self._run(
                    core, token_ready=False, rule=self._ready_rule(core),
                    ready_states=[ready], control_present=False)
                self.assertIsNotNone(result)
                self.assertEqual(result.status, "failed")
                self.assertIn("签到日历已加载", result.message)
                self.assertNotIn("retry_paths", result.message)
                self.assertEqual(page.click_count, 0)

    def test_response_path_and_captcha_payload(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                response = self._Response(
                    "https://signin.example.test/v1/web/calendar/attendance?x=1",
                    422,
                    {"data": {"message": "请完成人机验证", "need_captcha": True}})
                result = core.playwright_captcha_response_result(
                    "/v1/web/calendar/attendance/", response)
                self.assertIsNotNone(result)
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.challenge, "captcha")
                self.assertIn("HTTP 422", result.message)
                self.assertNotIn("DO_NOT_OUTPUT", result.message)

                other = self._Response(
                    "https://signin.example.test/v1/web/other", 422,
                    {"data": {"need_captcha": True}})
                self.assertIsNone(core.playwright_captcha_response_result(
                    "/v1/web/calendar/attendance", other))
                self.assertEqual(other.json_calls, 0)

    def test_without_token_does_not_retry_or_report_success(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                result, page = self._run(core, token_ready=False)
                self.assertIsNotNone(result)
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.challenge, "captcha")
                self.assertIn("人机验证", result.message)
                self.assertIn("未确认签到成功", result.message)
                self.assertNotIn("DO_NOT_OUTPUT", result.message)
                self.assertEqual(page.click_count, 1)

    def test_token_allows_only_one_retry(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                result, page = self._run(core, token_ready=True)
                self.assertIsNotNone(result)
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.challenge, "captcha")
                self.assertIn("仅重试一次", result.message)
                self.assertNotIn("DO_NOT_OUTPUT", result.message)
                self.assertEqual(page.click_count, 2)


class NexusCaptchaModuleTests(unittest.TestCase):
    """可撸/自然：NexusPHP 图片验证码签到模块。"""

    def _module(self):
        import importlib.util
        import sys
        path = ROOT / "plugins.v2" / "ptsitesignin" / "sites" / "nexuscaptcha.py"
        if not path.is_file():
            path = ROOT / "plugins.v3" / "ptsitesignin" / "sites" / "nexuscaptcha.py"
        spec = importlib.util.spec_from_file_location("nexuscaptcha_module", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["nexuscaptcha_module"] = module
        spec.loader.exec_module(module)
        return module

    FORM = (
        "<form method='post' action='attendance.php'>"
        "<input type='hidden' name='imagehash' value='abc123'/>"
        "<img src='image.php?action=regimage&amp;imagehash=abc123'/>"
        "<input type='text' name='imagestring'/>"
        "<input type='submit' value='签到'/></form>"
    )
    SIGNED = "<h2>签到成功</h2><p>本次签到获得 45 个魔力值</p>"

    class _Resp:
        def __init__(self, text, status=200):
            self.text = text
            self.content = text.encode("utf-8")
            self.status_code = status

    class _Ctx:
        def __init__(self, pages, posts, code="1234"):
            self.pages = list(pages)
            self.posts = list(posts)
            self.code = code
            self.calls = []

        def get(self, url, **kwargs):
            self.calls.append(("GET", url))
            page = self.pages.pop(0) if len(self.pages) > 1 else (self.pages[0] if self.pages else "")
            return NexusCaptchaModuleTests._Resp(page)

        def ocr(self, url, referer=""):
            self.calls.append(("OCR", url))
            return self.code

        def post(self, url, data=None, headers=None, **kwargs):
            self.calls.append(("POST", url, dict(data or {})))
            body = self.posts.pop(0) if self.posts else ""
            return NexusCaptchaModuleTests._Resp(body)

    def test_match(self):
        module = self._module()
        self.assertFalse(module.NexusCaptcha.match("https://our.kelu.one/"))
        self.assertTrue(module.NexusCaptcha.match("https://naturept.top/attendance.php"))
        self.assertTrue(module.NexusCaptcha.match("https://pt.yinghuapt.top/attendance.php"))
        self.assertFalse(module.NexusCaptcha.match("https://other.example/"))

    def test_already_signed(self):
        module = self._module()
        ok, message = module.NexusCaptcha().signin(
            {"url": "https://our.kelu.one"}, self._Ctx([self.SIGNED], []))
        self.assertTrue(ok)
        self.assertIn("已签到", message)

    def test_captcha_success(self):
        module = self._module()
        ctx = self._Ctx([self.FORM], [self.SIGNED])
        ok, message = module.NexusCaptcha().signin({"url": "https://naturept.top"}, ctx)
        self.assertTrue(ok)
        self.assertIn("45", message)
        posts = [c for c in ctx.calls if c[0] == "POST"]
        self.assertEqual(posts[0][2].get("imagestring"), "1234")
        self.assertEqual(posts[0][2].get("imagehash"), "abc123")

    def test_captcha_wrong_then_give_up(self):
        module = self._module()
        ctx = self._Ctx([self.FORM], ["<div>验证码错误</div>"] * 3)
        ok, message = module.NexusCaptcha().signin({"url": "https://our.kelu.one"}, ctx)
        self.assertFalse(ok)
        self.assertIn("验证码", message)

    def test_form_from_screenshot(self):
        """按用户截图（验证图片 / 验证码 / 立即签到）还原的表单也要能解析。"""
        module = self._module()
        page = (
            '<table><tr><td>验证图片：</td><td>'
            '<img src="/image.php?action=regimage&imagehash=deadbeef&secret=" border=0></td></tr>'
            '<tr><td>验证码：</td><td>'
            '<form method="post" action="attendance.php">'
            '<input type="hidden" name="imagehash" value="deadbeef">'
            '<input type="text" name="imagestring" autocomplete="off">'
            '<input type="submit" value="立即签到"></form>'
            '</td></tr></table>'
        )
        form, fields, captcha, image = module.NexusCaptcha._parse_form(
            page, "https://our.kelu.one/attendance.php")
        self.assertEqual(form, "https://our.kelu.one/attendance.php")
        self.assertEqual(captcha, "imagestring")
        self.assertEqual(fields.get("imagehash"), "deadbeef")
        self.assertIn("image.php", image)
        self.assertIn("imagehash=deadbeef", image)

    def test_ajax_fallback(self):
        # 页面没有验证码表单，但内联脚本里有签到 action → 直接 POST ajax.php
        module = self._module()
        page = ("<html><script>jQuery.post('ajax.php', {action: 'attendanceSignin'}, "
                "function (r) {}, 'json')</script><p>今天还没签到</p></html>")
        ctx = self._Ctx([page], ['{"ret":0,"msg":"签到成功"}'])
        ok, message = module.NexusCaptcha().signin({"url": "https://our.kelu.one"}, ctx)
        self.assertTrue(ok)
        self.assertIn("签到成功", message)
        posts = [c for c in ctx.calls if c[0] == "POST"]
        self.assertEqual(posts[0][2].get("action"), "attendanceSignin")

    def test_ajax_retroactive_is_ignored(self):
        # 补签 action 不能被当成签到
        module = self._module()
        page = "<script>jQuery.post('ajax.php', {action: 'attendanceRetroactive'})</script>"
        self.assertEqual(module.NexusCaptcha._ajax_actions(page), [])

    def test_no_form(self):
        module = self._module()
        ok, message = module.NexusCaptcha().signin(
            {"url": "https://our.kelu.one"}, self._Ctx(["<div>什么都没有</div>"], []))
        self.assertFalse(ok)
        self.assertIn("验证码表单", message)


class OcrFallbackTests(unittest.TestCase):
    """验证码识别兜底：OcrHelper 不行就试 ddddocr，都不可用返回空。"""

    def _ctx(self):
        import importlib.util
        import sys
        from pathlib import Path as _P
        path = ROOT / "plugins.v2" / "ptsitesignin" / "sites" / "__init__.py"
        if not path.is_file():
            path = ROOT / "plugins.v3" / "ptsitesignin" / "sites" / "__init__.py"
        spec = importlib.util.spec_from_file_location("sites_api_ocr", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["sites_api_ocr"] = module
        spec.loader.exec_module(module)
        return module.SignContext({"url": "https://x.test", "cookie": "a=1"})

    def test_clean_strips_noise(self):
        ctx = self._ctx()
        self.assertEqual(ctx._clean(" 4 5 6 ab\n"), "456ab")

    def test_no_backend_returns_empty(self):
        ctx = self._ctx()
        # 没有 OcrHelper 也没有 ddddocr 时，两条路都返回空
        self.assertEqual(ctx._ocr_via_moviepilot(b"fake"), "")
        self.assertEqual(ctx._ocr_via_ddddocr(b"fake"), "")

    def test_image_download_failure_is_reported(self):
        logs = []

        class _Logger:
            def warning(self, *args, **kwargs):
                logs.append(args[0] % tuple(args[1:]) if len(args) > 1 else args[0])

            def info(self, *args, **kwargs):
                pass

        ctx = self._ctx()
        ctx.logger = _Logger()
        ctx.image = lambda url, referer="": b""      # 图片下载失败
        self.assertEqual(ctx.ocr("https://x.test/image.php"), "")
        self.assertTrue(any("验证码图片下载失败" in line for line in logs))


class CaptchaFallbackRuleTests(unittest.TestCase):
    """OCR 过不了验证码时，回退规则要带 Browserless 的 solveImageCaptcha 参数。"""

    QUOTED = ('<form method=post action=attendance.php>'
              '<input type=hidden name="imagehash" value="x">'
              '<img src="image.php?action=regimage&imagehash=x">'
              '<input type="text" name="imagestring">'
              '<input type="submit" value="立即签到"></form>')
    UNQUOTED = ('<form method=post action=attendance.php>'
                '<input type=hidden name=imagehash value=x>'
                "<img src='image.php?action=regimage&imagehash=x'>"
                '<input type=text name=imagestring>'
                "<input type=submit value='立即签到'></form>")

    def test_derives_image_mode(self):
        for core in CORES:
            for label, page in (("quoted", self.QUOTED), ("unquoted", self.UNQUOTED)):
                with self.subTest(core=core.__name__, case=label):
                    rule = core.fallback_rule({"engine": "http", "path": "/attendance.php"},
                                              "captcha", page)
                    self.assertEqual(rule["mode"], "image")
                    self.assertEqual(rule["captcha_input_selector"], "input[name='imagestring']")
                    self.assertIn("img", rule["captcha_selector"])

    def test_no_page_keeps_open_page(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                rule = core.fallback_rule({"engine": "http", "path": "/attendance.php"},
                                          "captcha")
                self.assertEqual(rule["mode"], "open_page")


class BrowserlessApiFallbackTests(unittest.TestCase):
    def test_sign_api_fetches_with_key_in_browser_context(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                signer = core.BrowserlessSigner("https://example.test/bql", "token", timeout=30)
                captured = {}

                def fake_request(variables, operation, query, **kwargs):
                    captured.update({"variables": dict(variables), "operation": operation})
                    return {"response": {"value": json.dumps({
                        "status": 200, "text": "{\"success\": true}", "url": "https://api.example.test/api/checkin"})}}

                signer._request = fake_request
                site = {"url": "https://api.example.test/", "apikey": "secret"}
                rule = {"auth": "api_key", "engine": "http", "path": "/api/checkin",
                        "method": "POST", "json": {}, "api_key_header": "Authorization",
                        "api_key_prefix": "Bearer ", "success": r'"success"\s*:\s*true',
                        "already": "already"}
                result = signer.sign_api(site, rule, timeout=120)
                self.assertEqual(result.status, "success", result.message)
                self.assertEqual(captured["operation"], "BrowserlessApiFetch")
                self.assertIn("Bearer secret", captured["variables"]["fetchScript"])

class PlaywrightActivityTests(unittest.TestCase):
    """Piggo 的个人页需要浏览器登录态，不能直接 HTTP 读取。"""

    def test_browser_activity_uses_userdetails_and_extracts_time(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                from unittest import mock

                class Page:
                    def __init__(self):
                        self.url = "https://piggo.me/userdetails"
                        self.html = (
                            "<html><body><div>用户资料</div>"
                            "<div>最近动向</div>"
                            "<div>2026-11-12 19:14:46 (< 1分钟前)</div>"
                            "</body></html>"
                        )

                    def goto(self, url, **kwargs):
                        self.url = url

                    def wait_for_load_state(self, *args, **kwargs):
                        return None

                    def content(self):
                        return self.html

                    def wait_for_timeout(self, timeout):
                        return None

                    def evaluate(self, script, args=None):
                        return {}

                page = Page()

                class Helper:
                    def action(self, **kwargs):
                        return kwargs["callback"](page)

                site = {"url": "https://piggo.me/", "username": "u", "password": "p"}
                rule = {
                    "activity_path": "/userdetails",
                    "activity_engine": "playwright",
                    "activity_wait": 1000,
                    "cloudflare_wait": 3,
                    "browser_auth_mode": "login_and_unlock",
                    "browser_login_username_selector": "input[name='username']",
                    "browser_login_password_selector": "input[name='password']",
                    "browser_login_submit_selector": "button.btn",
                    "browser_unlock_password_selector": "form.step-up input[name='password']",
                    "browser_unlock_submit_selector": "form.step-up button[type='submit']",
                }
                with mock.patch.object(core, "_load_playwright_helper", return_value=Helper):
                    result = core.playwright_read_activity(site, rule, timeout=1)
                self.assertIsNotNone(result)
                self.assertEqual(result.status, "success")
                self.assertTrue(result.last_seen.startswith("2026-11-12 19:14:46"))
                self.assertIn("/userdetails", page.url)

    def test_piggo_user_home_activity_path_and_relative_time(self):
        for core in CORES:
            with self.subTest(core=core.__name__):

                class Page:
                    def __init__(self):
                        self.url = "about:blank"
                        self.html = (
                            "<html><body><div>用户资料</div>"
                            "<div><span>最近动向</span><span>2026-12-24 15:34:33 "
                            "(&lt; 1分钟前)</span></div></body></html>"
                        )

                    def goto(self, url, **kwargs):
                        self.url = url

                    def wait_for_load_state(self, *args, **kwargs):
                        return None

                    def content(self):
                        return self.html

                    def wait_for_timeout(self, timeout):
                        return None

                    def evaluate(self, script, args=None):
                        if script == core._PLAYWRIGHT_AUTH_STATE_JS:
                            return {"login": False, "locked": False, "stepUp": False}
                        return {}

                page = Page()

                class Helper:
                    def action(self, **kwargs):
                        return kwargs["callback"](page)

                site = {"url": "https://piggo.me/", "username": "u", "password": "p"}
                rule = {
                    "activity_path": "/user?tab=home",
                    "activity_engine": "playwright",
                    "activity_wait": 1000,
                    "cloudflare_wait": 3,
                    "activity_auth_mode": "login",
                }
                with mock.patch.object(core, "_load_browser_launcher", return_value=None), \
                        mock.patch.object(core, "_load_playwright_helper", return_value=Helper):
                    result = core.playwright_read_activity(site, rule, timeout=1)
                self.assertIsNotNone(result)
                self.assertEqual(result.status, "success", result.message)
                self.assertEqual(result.last_seen, "2026-12-24 15:34:33 (< 1分钟前)")
                self.assertIn("/user?tab=home", result.source)

    def test_browser_activity_without_helper_returns_none(self):
        from unittest import mock
        for core in CORES:
            with self.subTest(core=core.__name__):
                with mock.patch.object(core, "_load_playwright_helper", return_value=None):
                    result = core.playwright_read_activity(
                        {"url": "https://piggo.me/"}, {"activity_path": "/userdetails"})
                self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
