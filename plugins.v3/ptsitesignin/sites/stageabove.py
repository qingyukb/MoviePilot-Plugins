"""StageAbove（stageabove.top）：新版 API 签到。

Cookie 中的 ``stageabove_token`` 作为 Bearer Token 使用：
1. GET /api/checkin 查询今日状态；
2. 需要时 GET /api/checkin/pow 获取工作量证明并计算 nonce；
3. 若启用验证码，GET /api/auth/captcha 并 OCR；
4. POST /api/checkin 提交 pow/captcha 数据；提交异常时只回查状态。
"""
from __future__ import annotations

import base64
import hashlib
import time
from typing import Any, Mapping, Optional, Tuple
from urllib.parse import unquote, urlparse


class StageAbove:
    site_url = "stageabove.top"
    authoritative = True
    signin_is_login = True
    _min_timeout = 60

    def signin(self, site: Mapping[str, Any], ctx: Any) -> Tuple[bool, str]:
        base = self._base_url(site.get("url"))
        cookie = str(site.get("cookie") or "").strip()
        token = self._cookie_value(cookie, "stageabove_token")
        if not token:
            return False, "签到失败，Cookie 缺少 stageabove_token"
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        timeout = self._timeout(site)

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

        payload: dict[str, Any] = {}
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

    def _captcha(self, ctx: Any, base: str, headers: Mapping[str, str],
                 timeout: int) -> Any:
        response = ctx.get(f"{base}/api/auth/captcha", headers=headers, timeout=timeout)
        payload = self._json(ctx, response)
        if not isinstance(payload, dict) or self._code(payload) != 0:
            return "签到失败，无法获取 StageAbove 验证码"
        data = payload.get("data") or {}
        image = str(data.get("image") or "")
        captcha_id = str(data.get("captcha_id") or "")
        if not captcha_id or "," not in image:
            return "签到失败，验证码响应格式异常"
        try:
            image_data = base64.b64decode(image.split(",", 1)[1])
        except Exception:
            return "签到失败，验证码图片解码失败"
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
    def _failure(payload: Any, fallback: str) -> str:
        message = str(payload.get("message") or "").strip() if isinstance(payload, Mapping) else ""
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
