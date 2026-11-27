"""SunnyPT（sunnypt.top）：新版前端改用独立 API 签到。

流程：
1. 用站点 Cookie 请求 ``/api/auth/session`` 换取 accessToken；
2. 查询 ``api.<domain>/api/v1/attendance/status``；
3. 未签到时 POST ``/check-in``；
4. 提交超时或响应异常时只回查状态，不重复提交签到。
"""
from __future__ import annotations

import time
from typing import Any, Mapping, Optional, Tuple
from urllib.parse import urlparse


class SunnyPT:
    site_url = "sunnypt.top"
    authoritative = True
    signin_is_login = True

    _session_path = "/api/auth/session"
    _api_template = "https://api.{domain}/api/v1/attendance"
    _code_duplicate = 400001
    _code_unauthorized = 401000
    _read_attempts = 2
    _retry_pause = 3
    _min_timeout = 60

    def signin(self, site: Mapping[str, Any], ctx: Any) -> Tuple[bool, str]:
        cookie = str(site.get("cookie") or "").strip()
        if not cookie:
            return False, "签到失败，未配置站点 Cookie"
        domain = self._domain(site.get("url"))
        timeout = self._timeout(site)
        session = self._request(
            ctx, f"https://{domain}{self._session_path}", timeout=timeout)
        token = self._access_token(ctx, session)
        if not token:
            if session is None:
                return False, "签到失败，无法访问 Sunny 会话接口（网络超时或连接失败）"
            status_code = int(getattr(session, "status_code", 0) or 0)
            if status_code == 401:
                return False, "签到失败，Cookie 已失效，请重新登录后更新 Cookie"
            if status_code == 403:
                return False, "签到失败，站点访问被拒绝（HTTP 403）"
            if status_code != 200:
                return False, f"签到失败，会话接口 HTTP {status_code}"
            return False, "签到失败，无法用 Cookie 获取会话令牌"

        api = self._api_template.format(domain=domain)
        headers = self._headers(token)
        status_response = self._request(
            ctx, f"{api}/status", headers=headers, timeout=timeout)
        status = ctx.response_json(status_response)
        if not isinstance(status, dict):
            return False, "签到失败，签到状态接口返回异常"
        if self._code(status) != 0:
            return False, self._failure(status, "签到失败，签到状态接口返回异常")
        data = status.get("data") or {}
        if data.get("checked_in") is True:
            return True, f"今日已签到，连续 {self._days(data)} 天"

        payload = self._request(
            ctx, f"{api}/check-in", method="post", headers=headers,
            json_body={}, timeout=timeout)
        result = ctx.response_json(payload) if payload is not None else None
        if not isinstance(result, dict) or not result:
            # 提交超时不代表失败，只回查状态，绝不重复 POST。
            verified = ctx.response_json(self._request(
                ctx, f"{api}/status", headers=headers, timeout=timeout))
            if isinstance(verified, dict) and self._code(verified) == 0:
                body = verified.get("data") or {}
                if body.get("checked_in") is True:
                    return True, f"签到成功，今日已签到，连续 {self._days(body)} 天"
            return False, "签到失败，签到接口返回异常，且回查未确认"

        code = self._code(result)
        if code == 0:
            body = result.get("data") or {}
            return True, (f"签到成功，获得 {body.get('points', 0)} 魔力，"
                          f"连续 {self._days(body)} 天")
        if code == self._code_duplicate:
            return True, "今日已签到"
        if code == self._code_unauthorized:
            return False, "签到失败，会话令牌已失效，请更新 Cookie"
        return False, self._failure(result, "签到失败，签到接口未确认")

    def login(self, site: Mapping[str, Any], ctx: Any) -> Tuple[bool, str]:
        return self.signin(site, ctx)

    def _request(self, ctx: Any, url: str, method: str = "get",
                 headers: Optional[Mapping[str, str]] = None,
                 json_body: Any = None, timeout: int = 60):
        attempts = 1 if method == "post" else self._read_attempts
        response = None
        for attempt in range(attempts):
            if method == "post":
                response = ctx.post(url, json_body=json_body, headers=headers,
                                    timeout=timeout)
            else:
                response = ctx.get(url, headers=headers, timeout=timeout)
            if response is not None:
                return response
            if attempt + 1 < attempts:
                time.sleep(self._retry_pause)
        return response

    @classmethod
    def _headers(cls, token: str = "") -> dict:
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    @classmethod
    def _domain(cls, url: Any) -> str:
        raw = str(url or "").strip()
        host = (urlparse(raw if "//" in raw else f"//{raw}").hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        return host or cls.site_url

    @classmethod
    def _timeout(cls, site: Mapping[str, Any]) -> int:
        try:
            configured = int(site.get("timeout") or 0)
        except (TypeError, ValueError):
            configured = 0
        return max(configured, cls._min_timeout)

    @staticmethod
    def _json_get(value: Any, *keys: str) -> Any:
        current = value
        for key in keys:
            if not isinstance(current, Mapping):
                return None
            current = current.get(key)
        return current

    @classmethod
    def _access_token(cls, ctx: Any, response: Any) -> str:
        if response is None or int(getattr(response, "status_code", 0) or 0) != 200:
            return ""
        payload = ctx.response_json(response)
        token = str(cls._json_get(payload, "data", "accessToken") or "").strip()
        return token if token.count(".") == 2 else ""

    @staticmethod
    def _code(payload: Mapping[str, Any]) -> Optional[int]:
        try:
            return int(payload.get("code"))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _days(data: Mapping[str, Any]) -> int:
        try:
            return int(data.get("days") or 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _failure(payload: Mapping[str, Any], fallback: str) -> str:
        message = str(payload.get("msg") or "").strip()
        return f"签到失败，{message}" if message else fallback
