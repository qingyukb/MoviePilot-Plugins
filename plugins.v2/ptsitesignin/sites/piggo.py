"""猪猪（piggo.me）：本地 CloakBrowser 日历签到。

参考 tmzg0000/MoviePilot-Plugins 的验证码站点签到实现：
1. 每次签到在独立 Python 子进程中启动本地 CloakBrowser，避免占用宿主浏览器事件循环；
2. 打开 https://piggo.me/calendar，优先复用 MoviePilot 中的站点 Cookie；
3. 如果跳转 /login 或 /locked，使用插件配置的账号密码完成页面内登录/解锁；
4. 等待 Cloudflare / 雷池 / 异地登录检测放行，点击「签到」按钮并严格确认结果；
5. 确认签到后读取站内 /adredir.php 广告链接，在新标签页打开一次；广告结果不覆盖签到结果。
"""
from __future__ import annotations

import importlib
import json
import os
import re
import signal
import subprocess
import sys
import urllib.parse
from typing import Any, Dict, List, Mapping, Optional, Tuple

PIGGO_BASE = "https://piggo.me"
PIGGO_PATH = "/calendar"

DEFAULT_RULE: Dict[str, Any] = {
    "path": PIGGO_PATH,
    "submit_text": "签到",
    "challenge_wait": 60,
    "ad_selector": "#adtools a[href]",
    "success_keywords": ["签到成功"],
    "already_keywords": ["今日已签到", "今天已签到", "已簽到"],
    "strict_status_keywords": True,
}

SUCCESS_WORDS = ("签到成功", "簽到成功", "成功签到", "打卡成功")
ALREADY_WORDS = ("已签到", "已经签到", "今日已签", "今天已签", "已打卡", "already")
LOGIN_WORDS = ("用户登录", "會員登入", "login")
_CHALLENGE_TEXT_RE = re.compile(
    r"just a moment|verify you are human|checking your browser|安全检测|"
    r"正在验证您是否是真人|雷池\s*waf|safeline\s*(waf|challenge)|异地登录|異地登錄",
    re.IGNORECASE,
)
_CHALLENGE_HTML_RE = re.compile(r"_cf_chl_opt|chl_page|safeline-challenge", re.IGNORECASE)
_REMOTE_LOGIN_RE = re.compile(r"异地登录|異地登錄")
_AUTH_BUTTON_RE = re.compile(
    r"^(?:解锁|验证|确认|提交|继续|验证密码|确认解锁|登录|登入|Unlock|Verify|Log in|Sign in)$",
    re.IGNORECASE,
)


def _page_text(html: str) -> str:
    visible = re.sub(r"<(script|style)\b[^>]*>.*?</\1\s*>", " ", str(html or ""),
                     flags=re.IGNORECASE | re.DOTALL)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", visible)).strip()


def _challenge(html: str) -> bool:
    return bool(_CHALLENGE_TEXT_RE.search(_page_text(html))
                or _CHALLENGE_HTML_RE.search(str(html or "")))


def _same_origin_url(base: str, value: str) -> str:
    target = urllib.parse.urljoin(str(base or ""), str(value or ""))

    def origin(url: str) -> tuple:
        parsed = urllib.parse.urlsplit(url)
        scheme = str(parsed.scheme or "").lower()
        port = parsed.port or (443 if scheme == "https" else 80 if scheme == "http" else None)
        return scheme, str(parsed.hostname or "").lower(), port

    parsed = urllib.parse.urlsplit(target)
    if parsed.scheme not in {"https", "http"} or parsed.username or parsed.password \
            or origin(base) != origin(target):
        raise ValueError("猪猪页面跳转到站外，已停止")
    return target


def _piggo_route(url: str) -> str:
    return urllib.parse.urlsplit(str(url or "")).path.rstrip("/") or "/"


def _piggo_auth_page(url: str) -> str:
    route = _piggo_route(url)
    if route in {"/login", "/login.php", "/signin", "/signin.php"}:
        return "login"
    return "locked" if route == "/locked" else ""


def _piggo_redirect_result(url: str) -> Tuple[str, str]:
    route = _piggo_route(url)
    if _piggo_auth_page(url) == "login":
        return "failed", "猪猪跳转到登录页，请填写猪猪站点账号和密码或更新 MoviePilot 中的猪猪 Cookie"
    if route == "/locked":
        return "failed", "猪猪返回密码验证页，请检查站点账号和密码"
    if route in {"/", "/index.php"}:
        return "failed", "猪猪跳转到站点首页，未能进入签到日历"
    return "failed", "猪猪跳转到其他站内页面，未能确认签到"


def _classify_page(html: str, rule: Mapping[str, Any]) -> Tuple[str, str]:
    full_text = _page_text(html)
    text = full_text[:240]
    lower = full_text.lower()
    if any(word.lower() in lower for word in LOGIN_WORDS) and "logout" not in lower:
        return "failed", "Cookie 无效或已过期"
    success_keywords = [str(item) for item in (rule.get("success_keywords") or []) if str(item).strip()]
    already_keywords = [str(item) for item in (rule.get("already_keywords") or []) if str(item).strip()]
    if any(word.lower() in lower for word in success_keywords):
        return "success", text or "签到成功"
    if any(word.lower() in lower for word in already_keywords):
        return "already", text or "今日已签到"
    if not rule.get("strict_status_keywords"):
        if any(word.lower() in lower for word in SUCCESS_WORDS):
            return "success", text or "签到成功"
        if any(word.lower() in lower for word in ALREADY_WORDS):
            return "already", text or "今日已签到"
    return "failed", text or "未识别到签到成功结果"


def _cookie_items(cookie: str) -> List[Dict[str, str]]:
    items: List[Dict[str, str]] = []
    for chunk in str(cookie or "").split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        name = name.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name:
            items.append({"name": name, "value": value, "url": PIGGO_BASE + "/"})
    return items


def _browser_proxy_config(proxies: Optional[Mapping[str, str]]) -> Optional[Dict[str, str]]:
    if not proxies:
        return None
    raw = str(proxies.get("https") or proxies.get("http") or "").strip()
    if not raw:
        return None
    candidate = raw if "://" in raw else "http://" + raw
    try:
        parsed = urllib.parse.urlsplit(candidate)
    except ValueError:
        return {"server": raw}
    if not parsed.hostname:
        return {"server": raw}
    server = f"{parsed.scheme or 'http'}://{parsed.hostname}"
    if parsed.port:
        server += f":{parsed.port}"
    config: Dict[str, str] = {"server": server}
    if parsed.username:
        config["username"] = urllib.parse.unquote(parsed.username)
    if parsed.password:
        config["password"] = urllib.parse.unquote(parsed.password)
    return config


def _cloakbrowser_options() -> Dict[str, Any]:
    options: Dict[str, Any] = {}
    for module_name in ("app.sdk.config", "app.core.config", "app.core.settings",
                        "app.core.config.base"):
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        for holder_name in ("settings", "config", "Config"):
            holder = getattr(module, holder_name, None)
            if holder is None:
                continue
            if hasattr(holder, "CLOAKBROWSER_HUMANIZE"):
                options["humanize"] = bool(getattr(holder, "CLOAKBROWSER_HUMANIZE"))
            if hasattr(holder, "CLOAKBROWSER_HUMAN_PRESET"):
                preset = str(getattr(holder, "CLOAKBROWSER_HUMAN_PRESET") or "").strip()
                if preset:
                    options["human_preset"] = preset
            if options:
                return options
    return options


def _page_html(page: Any) -> str:
    """安全读取当前页面 HTML。"""
    try:
        return str(page.content() or "")
    except Exception:
        return ""


def _click_cloudflare_checkbox(page: Any) -> bool:
    """尝试点击 Cloudflare Turnstile 的可见复选框。"""
    try:
        for frame in getattr(page, "frames", []) or []:
            parsed = urllib.parse.urlparse(str(getattr(frame, "url", "")))
            if parsed.hostname != "challenges.cloudflare.com":
                continue
            checkbox = frame.locator("input[type='checkbox']").first
            if checkbox.is_visible():
                checkbox.click(timeout=500)
                return True
    except Exception:
        pass
    return False


def _calendar_pill_state(page: Any, html: str = "") -> str:
    """读取日历顶部当前签到控件状态：already / pending / 空。"""
    text = ""
    classes = ""
    try:
        pill = page.locator(".cal-att-pill").first
        if pill.is_visible():
            text = str(pill.inner_text(timeout=1000) or "").strip()
            classes = str(pill.get_attribute("class", timeout=1000) or "")
    except Exception:
        pass
    if not text and html:
        for match in re.finditer(
            r'<(?P<tag>button|span)\b(?P<attrs>[^>]*)>(?P<body>.*?)</(?P=tag)>',
            str(html), re.IGNORECASE | re.DOTALL,
        ):
            attrs = str(match.group("attrs") or "")
            if not re.search(r"\bcal-att-pill\b", attrs, re.IGNORECASE):
                continue
            class_match = re.search(r'class=["\']([^"\']*)["\']', attrs, re.IGNORECASE)
            classes = class_match.group(1) if class_match else ""
            text = _page_text(match.group("body"))
            break
    if not text:
        return ""
    if any(word in text for word in ("已签到", "已簽到", "已打卡")):
        return "already"
    if "act" in classes.split() or re.match(r"^(?:签到|補簽|补签)", text):
        return "pending"
    return ""


def _visible_page_text(page: Any) -> str:
    """只读取页面上当前可见的文字，避免隐藏弹层或模板误判。"""
    try:
        return re.sub(r"\s+", " ", str(
            page.locator("body").first.inner_text(timeout=500) or ""
        )).strip()
    except Exception:
        return ""


def _site_captcha_visible(page: Any, html: str = "") -> bool:
    """当前页面是否正在等待站点人机验证（Cloudflare Turnstile 弹层）。"""
    for selector in (".site-cap", ".site-cap-root", ".site-cap-x"):
        try:
            if page.locator(selector).first.is_visible():
                return True
        except Exception:
            pass
    try:
        cancel = page.get_by_role("button", name="取消人机验证", exact=True)
        if cancel.is_visible():
            return True
    except Exception:
        pass
    text = _visible_page_text(page)
    return bool(re.search(r"请完成人机验证|需要\s*人机验证|人机验证未通过|取消人机验证", text))


def _turnstile_token_ready(page: Any) -> bool:
    """读取 Turnstile 隐藏输入框，判断站点是否已经拿到验证 token。"""
    try:
        ready = page.evaluate(
            "() => Array.from(document.querySelectorAll("
            "\"input[name='cf-turnstile-response'],textarea[name='cf-turnstile-response']\""
            ")).some(element => !!(element.value || '').trim())"
        )
        if isinstance(ready, bool):
            return ready
    except Exception:
        pass
    try:
        value = page.locator(
            "input[name='cf-turnstile-response'],textarea[name='cf-turnstile-response']"
        ).first.input_value(timeout=500)
        return bool(str(value or "").strip())
    except Exception:
        return False


def _wait_page(page: Any, target: str, seconds: int, *, passive: bool = False) -> str:
    html = ""
    for _ in range(max(1, int(seconds))):
        try:
            _same_origin_url(target, str(getattr(page, "url", "")))
        except ValueError:
            return ""
        html = _page_html(page)
        if html and (not _challenge(html) or _REMOTE_LOGIN_RE.search(_page_text(html))):
            return html
        if not passive:
            _click_cloudflare_checkbox(page)
        page.wait_for_timeout(1000)
    return html


def _submit_piggo_auth(page: Any, target: str, username: str, password: str,
                       budget: int) -> Optional[Tuple[str, str]]:
    auth_page = _piggo_auth_page(str(getattr(page, "url", "")))
    if auth_page == "login" and not (username and password):
        return _piggo_redirect_result(str(page.url))
    if not password:
        return "failed", "猪猪要求密码验证，请在插件设置中填写猪猪密码"
    if urllib.parse.urlsplit(target).scheme != "https":
        return "failed", "猪猪站点密码仅可提交到 HTTPS 页面"
    try:
        field = page.locator("input[type='password']:visible").first
        field.wait_for(state="visible", timeout=10000)
        _same_origin_url(target, str(page.url))
        if _piggo_auth_page(str(page.url)) != auth_page:
            return None
        form_action = field.evaluate("(input) => input.form?.action || ''", timeout=5000)
        if isinstance(form_action, str) and form_action:
            _same_origin_url(target, form_action)
        account_field = page.locator(
            ":is(input[autocomplete='username'], input[type='email'], input[name='username'], "
            "input[name='account'], input[name='email'], input[name='login'], input[name='uid'], "
            "form:has(input[type='password']) input:is([type='text'], :not([type]))):visible"
        ).first
        if account_field.is_visible():
            if not username:
                return "failed", "猪猪要求账号验证，请在插件设置中填写猪猪账号"
            account_field.fill(username, timeout=5000)
        elif auth_page == "login":
            return "failed", "猪猪登录页未找到账号输入框"
        _same_origin_url(target, str(page.url))
        if _piggo_auth_page(str(page.url)) != auth_page:
            return None
        field.fill(password, timeout=5000)
        submit = page.get_by_role("button", name=_AUTH_BUTTON_RE).first
        if submit.is_visible():
            submit_action = submit.get_attribute("formaction", timeout=3000)
            if isinstance(submit_action, str) and submit_action:
                _same_origin_url(target, urllib.parse.urljoin(str(page.url), submit_action))
            submit.click(timeout=8000)
        else:
            field.press("Enter", timeout=8000)
    except Exception:
        return "failed", "猪猪账号密码验证表单提交失败"
    for _ in range(max(1, int(budget))):
        try:
            _same_origin_url(target, str(page.url))
        except ValueError:
            return "failed", "猪猪登录后跳转到站外页面"
        if _piggo_auth_page(str(page.url)) != auth_page:
            return None
        page.wait_for_timeout(1000)
    stage = "登录页" if auth_page == "login" else "密码验证页"
    return "failed", f"猪猪仍停留在{stage}，请检查站点账号和密码，或在浏览器完成页面验证"


def _piggo_ad_url(page: Any, target: str, selector: str) -> str:
    try:
        href = page.locator(selector).first.get_attribute("href", timeout=1000)
        candidate = _same_origin_url(target, href) if isinstance(href, str) and href else ""
        if urllib.parse.urlsplit(candidate).path == "/adredir.php":
            return candidate
    except Exception:
        pass
    return ""


def _open_ad(page: Any, result: Tuple[str, str], ad_url: str) -> Tuple[str, str]:
    status, message = result
    tab = None
    detail = "广告链接未找到或不符合站内跳转规则"
    if ad_url:
        try:
            tab = page.context.new_page()
            response = tab.goto(ad_url, wait_until="domcontentloaded", timeout=15000)
            tab.wait_for_timeout(2000)
            if response is not None and response.status < 400 and not _challenge(tab.content()):
                detail = "广告已打开，魔力到账未核实"
            else:
                detail = "广告访问未确认完成，魔力到账未核实"
        except Exception:
            detail = "广告访问失败，魔力到账未核实"
        finally:
            if tab is not None:
                try:
                    tab.close()
                except Exception:
                    pass
    return status, f"{message}；{detail}"


def _sign_piggo_calendar(page: Any, target: str, rule: Mapping[str, Any], budget: int,
                         authenticate: Any, report: Any) -> Tuple[str, str]:
    label = str(rule.get("submit_text") or "签到")
    name = re.compile(r"^" + re.escape(label) + r"(?:\s*·\s*\+\s*\d+(?:,\d{3})*)?$")
    report("等待猪猪日历签到按钮")
    html = _page_html(page)
    if _calendar_pill_state(page, html) == "already":
        return "already", "本地浏览器：今日已签到"
    button = page.get_by_role("button", name=name).first
    for attempt in range(2):
        try:
            button.wait_for(state="visible", timeout=max(10, budget) * 1000 if attempt == 0 else 10000)
            _same_origin_url(target, str(page.url))
            if _piggo_route(str(page.url)) == "/calendar":
                break
        except Exception:
            try:
                _same_origin_url(target, str(page.url))
            except ValueError:
                return _piggo_redirect_result(str(page.url))
        html = _page_html(page)
        if _challenge(html) or _site_captcha_visible(page, html):
            return "failed", "猪猪日历打开后仍需安全验证，请在浏览器完成验证"
        pill_state = _calendar_pill_state(page, html)
        if pill_state == "already":
            return "already", "本地浏览器：今日已签到"
        status, message = _classify_page(html, rule)
        route = _piggo_route(str(page.url))
        if route == "/calendar":
            if message == "Cookie 无效或已过期":
                return status, message
            if status in {"success", "already"}:
                return ("already", "本地浏览器：今日已签到") if status == "already" else (
                    "success", "本地浏览器：签到成功")
            try:
                if page.get_by_role("button", name="上一月", exact=True).is_visible():
                    return "failed", "猪猪日历已加载，但未显示今日签到按钮"
            except Exception:
                pass
            return "failed", "猪猪到达日历网址，但日历界面未加载完成"
        if attempt == 0 and _piggo_auth_page(str(page.url)):
            html, blocked = authenticate(page, html)
            if blocked:
                return blocked
            if not html or _challenge(html):
                return "failed", "猪猪登录后仍需安全验证，请在浏览器完成验证"
            continue
        if attempt == 0 and route in {"/", "/index.php"}:
            report("猪猪跳转到站点首页，重新打开日历")
            try:
                page.goto(target, wait_until="domcontentloaded", timeout=10000)
            except Exception:
                pass
            continue
        return _piggo_redirect_result(str(page.url))
    report("已找到猪猪今日签到按钮")
    try:
        button.click(timeout=5000)
    except Exception:
        pass
    saw_captcha = False
    retried = False
    for _ in range(max(1, budget)):
        page.wait_for_timeout(1000)
        html = _page_html(page)
        route = _piggo_route(str(page.url))
        if route != "/calendar":
            return _piggo_redirect_result(str(page.url))
        if _calendar_pill_state(page, html) == "already":
            return "success", "本地浏览器：签到成功"
        status, _ = _classify_page(html, rule)
        if status in {"success", "already"}:
            return "success", "本地浏览器：签到成功"
        captcha_visible = _challenge(html) or _site_captcha_visible(page, html)
        if captcha_visible:
            saw_captcha = True
            if not _turnstile_token_ready(page):
                _click_cloudflare_checkbox(page)
            continue
        if saw_captcha and not retried:
            retried = True
            try:
                retry_button = page.get_by_role("button", name=name).first
                if retry_button.is_visible():
                    report("猪猪人机验证后重试签到")
                    retry_button.click(timeout=5000)
                    continue
            except Exception:
                pass
    if saw_captcha:
        return "failed", "猪猪签到人机验证未通过，Cloudflare Turnstile 未返回可用 token"
    return "failed", "猪猪点击后未确认签到成功"


def _browser_flow(page: Any, payload: Mapping[str, Any], report: Any = None) -> Tuple[str, str]:
    def note(stage: str) -> None:
        if callable(report):
            report(stage)

    site = payload.get("site") if isinstance(payload.get("site"), Mapping) else {}
    rule = dict(DEFAULT_RULE)
    payload_rule = payload.get("rule")
    if isinstance(payload_rule, Mapping):
        for key in ("path", "submit_text", "challenge_wait", "ad_selector",
                    "success_keywords", "already_keywords", "strict_status_keywords"):
            if key in payload_rule:
                rule[key] = payload_rule[key]
    action = str(payload.get("action") or "signin").strip().lower()
    path = str(rule.get("path") or PIGGO_PATH).strip()
    if not path.startswith("/") or path.startswith("//") or "\\" in path or "#" in path:
        return "failed", "猪猪签到路径无效"
    target = urllib.parse.urljoin(PIGGO_BASE + "/", path.lstrip("/"))
    _same_origin_url(PIGGO_BASE, target)
    cookie = str(site.get("cookie") or "").strip()
    cookie_items = _cookie_items(cookie)
    if cookie and not cookie_items:
        return "failed", "站点 Cookie 无法解析"
    username = str(site.get("piggo_username") or site.get("username") or site.get("user")
                   or site.get("account") or "").strip()
    password = str(site.get("piggo_password") or site.get("password") or site.get("passwd")
                   or site.get("pwd") or "")
    try:
        budget = max(1, min(int(rule.get("challenge_wait") or 60), 60))
    except (TypeError, ValueError):
        budget = 60
    calendar = urllib.parse.urlsplit(target).path == "/calendar"
    ad_selector = str(rule.get("ad_selector") or "")
    submitted = set()

    def authenticate(current_page: Any, html: str) -> Tuple[str, Optional[Tuple[str, str]]]:
        while html and not _challenge(html):
            auth_page = _piggo_auth_page(str(current_page.url))
            if not auth_page:
                break
            if auth_page in submitted:
                return html, _piggo_redirect_result(str(current_page.url))
            submitted.add(auth_page)
            blocked = _submit_piggo_auth(current_page, target, username, password, budget)
            if blocked:
                return html, blocked
            html = _wait_page(current_page, target, budget)
            _same_origin_url(target, str(current_page.url))
            if (html and not _challenge(html)
                    and not _piggo_auth_page(str(current_page.url))
                    and _piggo_route(str(current_page.url)) != "/calendar"):
                current_page.goto(target, wait_until="domcontentloaded", timeout=15000)
                html = _wait_page(current_page, target, budget)
                _same_origin_url(target, str(current_page.url))
        return html, None

    def confirmed_result(current_page: Any, result: Tuple[str, str], ad_url: str) -> Tuple[str, str]:
        if not ad_selector:
            return result
        if calendar and not ad_url:
            note("签到已确认")
            try:
                current_page.goto(PIGGO_BASE + "/", wait_until="domcontentloaded", timeout=15000)
                _same_origin_url(target, str(current_page.url))
                ad_url = _piggo_ad_url(current_page, target, ad_selector)
            except Exception:
                pass
        return _open_ad(current_page, result, ad_url)

    if cookie_items:
        try:
            page.context.add_cookies(cookie_items)
        except Exception:
            if not (username and password):
                return "failed", "站点 Cookie 写入本地浏览器失败"
    try:
        page.goto(target, wait_until="domcontentloaded", timeout=30000)
    except Exception:
        pass
    before = _wait_page(page, target, budget)
    try:
        _same_origin_url(target, str(page.url))
    except ValueError:
        return "failed", "本地浏览器无法打开猪猪签到页，请检查网络或代理"
    if calendar:
        before, blocked = authenticate(page, before)
        if blocked:
            return blocked
    if not before or _challenge(before):
        return "failed", "本地浏览器仍处于安全验证或异地登录确认页面，请在浏览器完成验证"
    if calendar and _piggo_route(str(page.url)) != "/calendar":
        return _piggo_redirect_result(str(page.url))
    if action == "login":
        return "success", "本地浏览器：登录成功，已进入猪猪签到页"
    ad_url = _piggo_ad_url(page, target, ad_selector) if ad_selector else ""
    initial = _classify_page(before, rule)
    if calendar and initial[0] not in {"success", "already"} \
            and _calendar_pill_state(page, before) == "already":
        initial = ("already", "本地浏览器：今日已签到")
    if initial[0] in {"success", "already"}:
        result = (initial[0], "本地浏览器：今日已签到" if initial[0] == "already"
                  else "本地浏览器：签到成功")
        return confirmed_result(page, result, ad_url)
    if initial[1] == "Cookie 无效或已过期":
        return initial
    result = _sign_piggo_calendar(page, target, rule, budget, authenticate, note)
    if result[0] in {"success", "already"}:
        return confirmed_result(page, result, ad_url)
    return result


def _load_launch_context() -> Any:
    try:
        from cloakbrowser import launch_context  # type: ignore
        return launch_context
    except Exception:
        try:
            from app.sdk.browser import launch_browser_context  # type: ignore
            return launch_browser_context
        except Exception:
            return None


def _local_browser_worker() -> None:
    payload = json.load(sys.stdin)

    def report(stage: str, result: Optional[Tuple[str, str]] = None) -> None:
        event = {"stage": stage, "result": {"status": result[0], "message": result[1]} if result else None}
        try:
            print("PIGGO_BROWSER:" + json.dumps(event, ensure_ascii=False), flush=True)
        except Exception:
            pass

    report("启动浏览器")
    context = page = None
    result: Tuple[str, str] = ("failed", "本地浏览器未返回有效签到结果")
    try:
        launch = _load_launch_context()
        if launch is None:
            result = ("failed", "MoviePilot 本地 CloakBrowser 不可用；未转交云端 Browserless")
            report("签到及广告处理结束", result)
        else:
            kwargs: Dict[str, Any] = {"headless": True}
            proxy = payload.get("proxy")
            if proxy:
                kwargs["proxy"] = proxy
            ua = str((payload.get("site") or {}).get("ua") or "").strip()
            if ua:
                kwargs["user_agent"] = ua
            options = payload.get("options")
            if isinstance(options, Mapping):
                kwargs.update(dict(options))
            try:
                context = launch(**kwargs)
            except TypeError:
                for key in ("humanize", "human_preset"):
                    kwargs.pop(key, None)
                context = launch(**kwargs)
            report("打开签到页面")
            page = context.new_page()
            try:
                page.set_default_timeout(15000)
            except Exception:
                pass
            result = _browser_flow(page, payload, report)
            report("签到及广告处理结束", result)
    except Exception:
        result = ("failed", "本地浏览器运行失败；未转交云端 Browserless")
        report("签到及广告处理结束", result)
    finally:
        if page is not None:
            try:
                report("关闭签到页面", result)
                page.close()
            except Exception:
                pass
        if context is not None:
            try:
                report("关闭浏览器上下文", result)
                context.close()
            except Exception:
                pass
    report("完成", result)


def _kill_process_tree(process: Any) -> None:
    descendants: List[int] = []
    pending = [process.pid]
    while pending and os.path.isdir("/proc"):
        parent = pending.pop()
        try:
            children = set()
            for tid in os.listdir("/proc/%s/task" % parent):
                try:
                    with open("/proc/%s/task/%s/children" % (parent, tid), encoding="utf-8") as stream:
                        children.update(int(value) for value in stream.read().split())
                except OSError:
                    continue
            descendants.extend(children)
            pending.extend(children)
        except (OSError, ValueError):
            pass
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        elif process.poll() is None:
            process.kill()
    except ProcessLookupError:
        pass
    for pid in reversed(descendants):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _run_isolated(payload: Mapping[str, Any], timeout: int = 180,
                  progress: Any = None) -> Tuple[str, str]:
    process = None
    output = ""
    timed_out = False
    try:
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(
            [path for path in sys.path if path] + env.get("PYTHONPATH", "").split(os.pathsep)))
        process = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--piggo-browser-worker"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, start_new_session=(os.name == "posix"), env=env,
        )
        try:
            output, _ = process.communicate(json.dumps(payload, ensure_ascii=False), timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_tree(process)
            try:
                output, _ = process.communicate(timeout=3)
            except Exception:
                output = ""
    except Exception:
        return "failed", "本地浏览器进程运行失败；未转交云端 Browserless"
    finally:
        if process is not None:
            _kill_process_tree(process)
            if process.poll() is None:
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
    confirmed: Optional[Tuple[str, str]] = None
    callback_result: Optional[Tuple[str, str]] = None
    completed: Optional[Tuple[str, str]] = None
    stage = "启动浏览器"
    for line in str(output or "").splitlines():
        if not line.startswith("PIGGO_BROWSER:"):
            continue
        try:
            event = json.loads(line[len("PIGGO_BROWSER:"):])
        except (TypeError, ValueError):
            continue
        if not isinstance(event, Mapping):
            continue
        stage = str(event.get("stage") or stage)
        value = event.get("result")
        result = None
        if isinstance(value, Mapping):
            result = (str(value.get("status") or "failed"), str(value.get("message") or ""))
        if result and result[0] in {"success", "already"}:
            confirmed = result
        if stage == "签到及广告处理结束":
            callback_result = result
        if stage == "完成":
            completed = result
        if callable(progress):
            try:
                progress(stage)
            except Exception:
                pass
    if timed_out:
        if confirmed:
            return confirmed[0], (f"{confirmed[1]}；本地浏览器整体超时（{stage}），"
                                  "已终止本次浏览器进程；魔力到账未核实")
        if callback_result:
            return callback_result[0], (f"{callback_result[1]}；本地浏览器整体超时（{stage}），"
                                        "已终止本次浏览器进程")
        return "failed", f"本地浏览器整体超时（{stage}），已终止本次浏览器进程；签到结果未确认"
    if completed and (completed[0] in {"success", "already"} or not confirmed):
        return completed
    if confirmed:
        return confirmed[0], f"{confirmed[1]}；浏览器异常退出，魔力到账未核实"
    if callback_result:
        return callback_result[0], f"{callback_result[1]}；浏览器异常退出"
    return "failed", "本地浏览器未返回有效签到结果；未转交云端 Browserless"


class Piggo:
    site_url = "piggo.me"
    authoritative = True
    signin_is_login = True
    handles_account_login = True
    _browser_timeout = 240

    def signin(self, site: Mapping[str, Any], ctx: Any) -> Tuple[bool, str]:
        return self._run(site, ctx, "signin")

    def login(self, site: Mapping[str, Any], ctx: Any) -> Tuple[bool, str]:
        return self._run(site, ctx, "login")

    def _run(self, site: Mapping[str, Any], ctx: Any, action: str) -> Tuple[bool, str]:
        raw_url = str(site.get("url") or "").strip()
        try:
            parsed = urllib.parse.urlsplit(raw_url if "://" in raw_url else "https://" + raw_url)
            host = str(parsed.hostname or "").lower()
        except ValueError:
            host = ""
        if host != "piggo.me" and not host.endswith(".piggo.me"):
            return False, "签到失败，站点地址不是 piggo.me"
        cookie = str(site.get("cookie") or "").strip()
        username = str(site.get("piggo_username") or site.get("username") or site.get("user")
                       or site.get("account") or "").strip()
        password = str(site.get("piggo_password") or site.get("password") or site.get("passwd")
                       or site.get("pwd") or "")
        if not cookie and not (username and password):
            return False, "签到失败，缺少猪猪 Cookie 或账号密码"
        if cookie and not _cookie_items(cookie):
            return False, "签到失败，站点 Cookie 无法解析"
        rule = dict(DEFAULT_RULE)
        ctx_rule = getattr(ctx, "rule", None)
        if isinstance(ctx_rule, Mapping):
            for key in ("path", "submit_text", "challenge_wait", "ad_selector",
                        "success_keywords", "already_keywords", "strict_status_keywords"):
                if key in ctx_rule:
                    rule[key] = ctx_rule[key]
        payload = {
            "site": {"url": PIGGO_BASE, "cookie": cookie, "username": username,
                     "password": password, "ua": str(site.get("ua") or "").strip()},
            "rule": rule,
            "action": action,
            "proxy": _browser_proxy_config(getattr(ctx, "proxies", None)),
            "options": _cloakbrowser_options(),
        }
        try:
            configured_timeout = int(getattr(ctx, "timeout", 0) or 0)
        except (TypeError, ValueError):
            configured_timeout = 0
        timeout = max(self._browser_timeout, min(configured_timeout, 300))

        def progress(stage: str) -> None:
            logger = getattr(ctx, "logger", None)
            if logger is not None:
                try:
                    logger.info(f"PT站点签到：猪猪本地浏览器阶段 {stage}")
                except Exception:
                    pass

        status, message = _run_isolated(payload, timeout=timeout, progress=progress)
        return status in {"success", "already"}, message


if __name__ == "__main__" and "--piggo-browser-worker" in sys.argv:
    _local_browser_worker()
