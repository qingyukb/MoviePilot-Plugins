"""StageAbove（stageabove.top）：新版 API 登录与签到。

配置账号密码时先完成登录：
1. GET /api/auth/captcha 获取登录验证码并 OCR；
2. POST /api/auth/login 提交账号、密码与验证码；
3. 保存返回的 Token 和 stageabove_device 等 Cookie，再执行签到。
没有账号密码时兼容 Cookie 中的 ``stageabove_token``。

签到流程：
1. GET /api/checkin 查询今日状态；
2. 需要时 GET /api/checkin/pow 获取工作量证明并计算 nonce；
3. 若启用验证码，GET /api/auth/captcha 并 OCR；
4. POST /api/checkin 提交 pow/captcha 数据；提交异常时只回查状态。
"""
from __future__ import annotations

import base64
import hashlib
import re
import time
from typing import Any, Dict, Mapping, Optional, Tuple
from urllib.parse import unquote, urlparse


class StageAbove:
    site_url = "stageabove.top"
    authoritative = True
    signin_is_login = True
    handles_account_login = True
    _min_timeout = 60
    _login_attempts = 2
    _login_captcha_fetches = 3

    def signin(self, site: Mapping[str, Any], ctx: Any) -> Tuple[bool, str]:
        base = self._base_url(site.get("url"))
        timeout = self._timeout(site)
        cookie = str(site.get("cookie") or "").strip()
        username, password = self._credentials(site)
        token = ""
        if username and password:
            cookie, token, error = self._login_with_captcha(
                ctx, base, username, password, timeout)
            if error:
                return False, error
        else:
            token = self._cookie_value(cookie, "stageabove_token")
            if not token:
                if username or password:
                    return False, "签到失败，请补全 StageAbove 账号和密码"
                return False, "签到失败，请在 StageAbove 账号密码弹窗中填写账号和密码"
        headers = self._api_headers(token, cookie)

        status_response = ctx.get(f"{base}/api/checkin", headers=headers,
                                  timeout=timeout)
        status_payload = self._json(ctx, status_response)
        if status_response is None:
            return False, "签到失败，无法连接 StageAbove 签到接口（网络超时或连接失败）"
        status_code = int(getattr(status_response, "status_code", 0) or 0)
        if status_code in {401, 403} or self._code(status_payload) in {401, 403}:
            return False, "签到失败，Cookie 已失效或无权访问签到接口"
        if status_code != 200 or not isinstance(status_payload, dict):
            return False, f"签到失败，签到状态接口 HTTP {status_code}"
        if self._code(status_payload) != 0:
            return False, self._failure(status_payload, "签到失败，签到状态接口返回异常")
        data = status_payload.get("data") or {}
        if not isinstance(data, dict):
            return False, "签到失败，签到状态接口数据格式异常"
        if data.get("enabled") is False:
            return False, "签到失败，站点当前未开启签到"
        if data.get("checked_today") is True:
            return True, f"今日已签到，连续 {self._int(data.get('current_streak'))} 天"

        payload: Dict[str, Any] = {}
        if data.get("captcha_enabled") is True:
            captcha = self._captcha(ctx, base, headers, timeout)
            if isinstance(captcha, str):
                return False, captcha
            payload.update(captcha)
        if data.get("pow_enabled") is True:
            pow_data = self._pow(ctx, base, headers, timeout)
            if isinstance(pow_data, str):
                return False, pow_data
            payload.update(pow_data)

        response = ctx.post(f"{base}/api/checkin", json_body=payload,
                            headers=headers, timeout=timeout)
        if response is None:
            # 提交结果未知：只回查状态，绝不重复 POST。
            verified = self._json(ctx, ctx.get(
                f"{base}/api/checkin", headers=headers, timeout=timeout))
            body = verified.get("data") if isinstance(verified, dict) else None
            if isinstance(body, dict) and body.get("checked_today") is True:
                return True, "签到成功，今日已签到"
            return False, "签到失败，提交响应异常且回查未确认"
        status_code = int(getattr(response, "status_code", 0) or 0)
        result = self._json(ctx, response)
        if status_code == 409:
            return True, "今日已签到"
        if status_code in {401, 403} or self._code(result) in {401, 403}:
            return False, "签到失败，Cookie 已失效或无权签到"
        if not isinstance(result, dict) or self._code(result) != 0:
            return False, self._failure(result, f"签到失败，签到接口 HTTP {status_code}")
        body = result.get("data") or {}
        reward = self._number(body.get("reward") if isinstance(body, dict) else 0)
        return True, (f"签到成功，获得 {reward} 盘缠" if reward else "签到成功")

    def login(self, site: Mapping[str, Any], ctx: Any) -> Tuple[bool, str]:
        username, password = self._credentials(site)
        if not username or not password:
            return False, "登录失败，缺少 StageAbove 账号或密码"
        _, _, error = self._login_with_captcha(
            ctx, self._base_url(site.get("url")), username, password, self._timeout(site))
        if error:
            return False, error
        return True, "登录成功（StageAbove 账号密码）"

    def _login_with_captcha(self, ctx: Any, base: str, username: str,
                            password: str, timeout: int) -> Tuple[str, str, str]:
        last_error = "登录失败，验证码识别未通过"
        engines = self._local_ocr_engines()
        attempts = max(1, int(self._login_attempts))
        max_fetches = max(1, int(self._login_captcha_fetches)) if engines else 1
        for _attempt in range(attempts):
            captcha_id = ""
            answer = ""
            for scan in range(max_fetches):
                if scan:
                    time.sleep(0.4)
                captcha = self._login_captcha(ctx, base, timeout)
                if isinstance(captcha, str):
                    last_error = captcha
                    continue
                current_id, image_data = captcha
                candidate, agreed = self._recognize_login_captcha(
                    ctx, image_data, engines)
                if not candidate:
                    last_error = "登录失败，验证码识别结果不一致，正在重试"
                    continue
                captcha_id = current_id
                answer = candidate
                if agreed:
                    break
                last_error = "登录失败，验证码识别结果不一致，正在重试"
            if not answer:
                continue
            response = ctx.post(
                f"{base}/api/auth/login",
                json_body={"username": username, "password": password,
                           "captcha_id": captcha_id, "captcha_answer": answer},
                headers={"Accept": "application/json", "Cookie": ""},
                timeout=timeout,
            )
            if response is None:
                return "", "", "登录失败，无法连接 StageAbove 登录接口（网络超时或连接失败）"
            status = int(getattr(response, "status_code", 0) or 0)
            payload = self._json(ctx, response)
            code = self._code(payload)
            message = self._payload_message(payload)
            if status == 200 and code in (0, None) and isinstance(payload, Mapping):
                data = payload.get("data")
                if not isinstance(data, Mapping):
                    data = payload
                if data.get("two_factor_required") is True:
                    return "", "", "登录失败，账号启用了两步验证，暂不支持自动登录"
                token = str(data.get("token") or "").strip()
                if not token:
                    return "", "", "登录失败，StageAbove 登录响应缺少 Token"
                cookies = self._response_cookies(response)
                cookies["stageabove_token"] = token
                cookie = "; ".join(
                    f"{name}={cookies[name]}" for name in
                    ("stageabove_device", "stageabove_token", "stageabove_quick")
                    if cookies.get(name)
                )
                return cookie, token, ""

            retryable = (status in {410, 428} or code in {410, 428}
                         or "验证码" in message)
            if retryable:
                last_error = "登录失败，验证码错误或已过期"
                continue
            if status in {401, 403} or code in {401, 403}:
                return "", "", "登录失败，账号或密码错误"
            if message:
                return "", "", f"登录失败，{message}"
            if status >= 400:
                return "", "", f"登录失败，登录接口 HTTP {status}"
            return "", "", "登录失败，StageAbove 登录响应异常"
        return "", "", last_error

    @staticmethod
    def _local_ocr_engines() -> list:
        """加载 ddddocr 默认与 beta 模型；未安装时退回宿主的 OCR 服务。"""
        try:
            import ddddocr
        except Exception:
            return []
        engines = []
        for extra in ({}, {"beta": True}):
            try:
                engines.append(ddddocr.DdddOcr(show_ad=False, **extra))
            except Exception:
                continue
        return engines

    @classmethod
    def _recognize_login_captcha(cls, ctx: Any, image_data: bytes,
                                 engines: list) -> Tuple[str, bool]:
        """两个模型忽略大小写一致时返回，否则换一张验证码再试。"""
        if engines:
            answers = []
            for engine in engines:
                try:
                    value = str(engine.classification(image_data) or "").strip()
                except Exception:
                    value = ""
                if value:
                    answers.append(value)
            if len(answers) >= 2:
                expected = answers[0].casefold()
                agreed = all(value.casefold() == expected for value in answers[1:])
                return answers[0], agreed
            if len(answers) == 1:
                return answers[0], True
        value = str(ctx.ocr_bytes(image_data) or "").strip()
        return value, bool(value)

    def _login_captcha(self, ctx: Any, base: str, timeout: int) -> Any:
        response = ctx.get(f"{base}/api/auth/captcha",
                           headers={"Accept": "application/json", "Cookie": ""},
                           timeout=timeout)
        payload = self._json(ctx, response)
        if response is None:
            return "登录失败，无法获取 StageAbove 登录验证码"
        status = int(getattr(response, "status_code", 0) or 0)
        if status != 200 or not isinstance(payload, dict) or self._code(payload) != 0:
            message = self._payload_message(payload)
            return f"登录失败，{message}" if message else "登录失败，获取 StageAbove 登录验证码失败"
        data = payload.get("data") or {}
        image = str(data.get("image") or "")
        captcha_id = str(data.get("captcha_id") or "")
        image_data = self._image_bytes(image)
        if not captcha_id or image_data is None:
            return "登录失败，登录验证码响应格式异常"
        return captcha_id, image_data

    def _captcha(self, ctx: Any, base: str, headers: Mapping[str, str],
                 timeout: int) -> Any:
        response = ctx.get(f"{base}/api/auth/captcha", headers=headers, timeout=timeout)
        payload = self._json(ctx, response)
        if not isinstance(payload, dict) or self._code(payload) != 0:
            return "签到失败，无法获取 StageAbove 验证码"
        data = payload.get("data") or {}
        image = str(data.get("image") or "")
        captcha_id = str(data.get("captcha_id") or "")
        image_data = self._image_bytes(image)
        if not captcha_id or image_data is None:
            return "签到失败，验证码响应格式异常"
        code = str(ctx.ocr_bytes(image_data) or "").strip()
        if not code:
            return "签到失败，OCR 未识别出验证码"
        return {"captcha_id": captcha_id, "captcha_answer": code}

    def _pow(self, ctx: Any, base: str, headers: Mapping[str, str],
             timeout: int) -> Any:
        response = ctx.get(f"{base}/api/checkin/pow", headers=headers, timeout=timeout)
        payload = self._json(ctx, response)
        if not isinstance(payload, dict) or self._code(payload) != 0:
            return "签到失败，无法获取签到工作量证明"
        data = payload.get("data") or {}
        challenge = str(data.get("challenge") or "")
        pow_id = str(data.get("pow_id") or "")
        difficulty = self._int(data.get("difficulty"))
        if not challenge or not pow_id:
            return "签到失败，工作量证明响应格式异常"
        nonce = self._pow_nonce(challenge, difficulty)
        if nonce is None:
            return "签到失败，工作量证明计算超时"
        return {"pow_id": pow_id, "pow_nonce": nonce}

    @staticmethod
    def _pow_nonce(challenge: str, difficulty: int, timeout: float = 60.0) -> Optional[str]:
        zero_bytes = max(0, difficulty // 2)
        odd_nibble = difficulty % 2 == 1
        deadline = time.monotonic() + timeout
        nonce = 0
        while time.monotonic() < deadline:
            digest = hashlib.sha256(f"{challenge}{nonce}".encode("utf-8")).digest()
            if digest[:zero_bytes] == b"\x00" * zero_bytes and (
                    not odd_nibble or digest[zero_bytes] >> 4 == 0):
                return str(nonce)
            nonce += 1
        return None

    @staticmethod
    def _credentials(site: Mapping[str, Any]) -> Tuple[str, str]:
        username = str(site.get("username") or site.get("user")
                       or site.get("account") or "").strip()
        password = str(site.get("password") or site.get("passwd") or site.get("pwd") or "")
        return username, password

    @staticmethod
    def _api_headers(token: str, cookie: str = "") -> Dict[str, str]:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if str(cookie or "").strip():
            headers["Cookie"] = str(cookie).strip()
        return headers

    @classmethod
    def _base_url(cls, value: Any) -> str:
        raw = str(value or "").strip()
        if not raw:
            return f"https://www.{cls.site_url}"
        if "://" not in raw:
            raw = "https://" + raw
        parsed = urlparse(raw)
        if not parsed.scheme or not parsed.netloc:
            return f"https://www.{cls.site_url}"
        return f"{parsed.scheme}://{parsed.netloc}"

    @classmethod
    def _timeout(cls, site: Mapping[str, Any]) -> int:
        try:
            configured = int(site.get("timeout") or 0)
        except (TypeError, ValueError):
            configured = 0
        return max(configured, cls._min_timeout)

    @staticmethod
    def _cookie_value(cookie: str, name: str) -> str:
        for item in str(cookie or "").split(";"):
            if "=" not in item:
                continue
            key, value = item.split("=", 1)
            if key.strip() == name:
                return unquote(value.strip())
        return ""

    @staticmethod
    def _image_bytes(image: Any) -> Optional[bytes]:
        raw = str(image or "").strip()
        if "," not in raw:
            return None
        try:
            return base64.b64decode(raw.split(",", 1)[1])
        except Exception:
            return None

    @staticmethod
    def _response_cookies(response: Any) -> Dict[str, str]:
        pairs: Dict[str, str] = {}
        jar = getattr(response, "cookies", None)
        if jar is not None:
            try:
                items = jar.items() if hasattr(jar, "items") else [
                    (item.name, item.value) for item in jar]
            except Exception:
                items = []
            for name, value in items:
                key = str(name or "").strip()
                if key:
                    pairs[key] = str(value or "")
        headers = getattr(response, "headers", None)
        if headers:
            raw_headers = []
            get_all = getattr(headers, "get_all", None)
            if callable(get_all):
                try:
                    raw_headers = list(get_all("Set-Cookie") or [])
                except Exception:
                    raw_headers = []
            if not raw_headers:
                try:
                    value = headers.get("Set-Cookie")
                except Exception:
                    value = None
                if value:
                    raw_headers = [value]
            for header in raw_headers:
                for item in re.split(r",(?=[^;,\s]+=)", str(header or "")):
                    pair = item.split(";", 1)[0]
                    if "=" not in pair:
                        continue
                    name, value = pair.split("=", 1)
                    name = name.strip()
                    if name:
                        pairs.setdefault(name, value.strip())
        return pairs

    @staticmethod
    def _json(ctx: Any, response: Any) -> Any:
        if response is None:
            return None
        try:
            return ctx.response_json(response)
        except Exception:
            return None

    @staticmethod
    def _code(payload: Any) -> Optional[int]:
        if not isinstance(payload, Mapping):
            return None
        try:
            return int(payload.get("code"))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _payload_message(payload: Any) -> str:
        if not isinstance(payload, Mapping):
            return ""
        return str(payload.get("message") or "").strip()

    @staticmethod
    def _failure(payload: Any, fallback: str) -> str:
        message = StageAbove._payload_message(payload)
        return f"签到失败，{message}" if message else fallback

    @staticmethod
    def _int(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _number(value: Any) -> str:
        try:
            number = float(value or 0)
        except (TypeError, ValueError):
            return ""
        return str(int(number)) if number.is_integer() else f"{number:g}"
