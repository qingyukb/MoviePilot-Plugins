"""MoviePilot 3.3.6+ 插件通知的富文本辅助工具。

只依赖标准库；新版通知 SDK 不可用时自动返回空结果，由插件继续发送普通文本通知。
"""
from __future__ import annotations

import importlib
import inspect
import urllib.parse
from typing import Any, Dict, List, Optional

try:
    from app.sdk.notification import (
        NotificationBlock,
        NotificationContent,
        NotificationField,
        NotificationLink,
        PluginNotificationSample,
        PluginNotificationType,
    )
except Exception:  # MoviePilot 3.3.6 之前的版本没有 app.sdk.notification
    NotificationBlock = NotificationContent = NotificationField = None
    NotificationLink = PluginNotificationSample = PluginNotificationType = None

NOTICE_TYPE = "keepalive_result"
NOTICE_NAME = "馒头保活结果"
NOTICE_DESCRIPTION = "M-Team 保活完成后汇总登录状态、账号统计与风险提示"
SAMPLE_LINK = "https://movie-pilot.org/#/plugins?tab=installed&id=MTeamAlive"
SAMPLE_MOMENT = "12-21 09:00"


def rich_notifications_available() -> bool:
    """当前 MoviePilot 是否提供 3.3.6 的新版插件通知 SDK。"""
    return all(cls is not None for cls in (
        NotificationBlock, NotificationContent, NotificationField,
        NotificationLink, PluginNotificationSample, PluginNotificationType,
    ))


def can_post_rich(post_message: Any) -> bool:
    """当前 post_message 是否支持富文本通知参数。"""
    if not rich_notifications_available():
        return False
    try:
        parameters = inspect.signature(post_message).parameters
    except (TypeError, ValueError):
        return True
    if "rich_content" in parameters and "notice_type" in parameters:
        return True
    return any(param.kind is inspect.Parameter.VAR_KEYWORD for param in parameters.values())


def safe_http_url(value: Any) -> str:
    """只保留不含凭据的 http(s) 地址，供结构化通知链接使用。"""
    url = str(value or "").strip()
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or not parsed.netloc \
            or parsed.username or parsed.password:
        return ""
    return url


def resolve_plugin_link(plugin_id: str) -> str:
    """读取宿主 MP_DOMAIN，生成当前插件详情页链接。"""
    suffix = f"#/plugins?tab=installed&id={plugin_id}"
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
            domain = getattr(holder, "MP_DOMAIN", None)
            if callable(domain):
                try:
                    link = safe_http_url(domain(suffix))
                except Exception:
                    link = ""
                if link:
                    return link
            elif isinstance(domain, str) and domain.strip():
                link = safe_http_url(domain.strip().rstrip("/") + "/" + suffix)
                if link:
                    return link
    return ""


def build_template_vars(*, ok: bool, moment: str, message: str,
                        ratio: str = "", bonus: str = "",
                        uploaded: str = "", downloaded: str = "",
                        activity: str = "", ratio_warning: bool = False,
                        ratio_warn: float = 7) -> Dict[str, Any]:
    """组装通知模板可直接引用的 JSON 变量。"""
    return {
        "ok": bool(ok),
        "status": "success" if ok else "failed",
        "status_text": "保活成功" if ok else "保活失败",
        "run_time": str(moment or ""),
        "message": str(message or ""),
        "ratio": str(ratio or ""),
        "bonus": str(bonus or ""),
        "uploaded": str(uploaded or ""),
        "downloaded": str(downloaded or ""),
        "activity": str(activity or ""),
        "ratio_warning": bool(ratio_warning),
        "ratio_warn": ratio_warn,
    }


def build_content(*, ok: bool, moment: str, message: str,
                  ratio: str = "", bonus: str = "",
                  uploaded: str = "", downloaded: str = "",
                  activity: str = "", ratio_warning: bool = False,
                  ratio_warn: float = 7, link: str = "") -> Optional[Any]:
    """构造 MoviePilot 3.3.6 的 NotificationContent；旧宿主返回 None。"""
    if not rich_notifications_available():
        return None
    fields = [
        NotificationField(label="保活状态", value="成功" if ok else "失败"),
        NotificationField(label="最近动向", value=activity or "未读取", full_width=True),
        NotificationField(label="分享率", value=ratio or "—"),
        NotificationField(label="魔力", value=bonus or "—"),
        NotificationField(label="上传", value=uploaded or "—"),
        NotificationField(label="下载", value=downloaded or "—"),
    ]
    blocks: List[Any] = []
    if not ok:
        blocks.append(NotificationBlock(
            title="失败原因", text=message or "未知", collapsed=False,
        ))
    if ratio_warning:
        blocks.append(NotificationBlock(
            title=f"⚠ 分享率低于 {ratio_warn}",
            text=f"当前分享率 {ratio or '—'}，注意保号风险",
            collapsed=False,
        ))
    if ok and message:
        blocks.append(NotificationBlock(title="执行说明", text=message, collapsed=True))
    links: List[Any] = []
    safe_link = safe_http_url(link)
    if safe_link:
        links.append(NotificationLink(label="查看插件详情", url=safe_link))
    footer = "M-Team 保活" + (f" · {moment}" if moment else "")
    return NotificationContent(
        title="M-Team 保活结果", blocks=blocks, fields=fields, links=links, footer=footer,
    )


def build_notification_types() -> List[Any]:
    """声明插件通知类型及预览样本；供 MoviePilot 3.3.6+ 设置页展示。"""
    if not rich_notifications_available():
        return []
    options = {
        "ok": True,
        "moment": SAMPLE_MOMENT,
        "message": "登录成功（最近浏览 刚刚）",
        "ratio": "3.084",
        "bonus": "12800",
        "uploaded": "1.25 TB",
        "downloaded": "405.20 GB",
        "activity": "2026-12-21 09:00:00（剛剛）",
        "ratio_warning": False,
        "ratio_warn": 7,
    }
    content = build_content(**options, link=SAMPLE_LINK)
    variables = build_template_vars(**options)
    sample_text = (
        "保活成功 · 12-21 09:00\n"
        "最近动向 2026-12-21 09:00:00（剛剛） · 分享率 3.084 · "
        "魔力 12800 · 上传 1.25 TB · 下载 405.20 GB"
    )
    sample = PluginNotificationSample(
        title="M-Team 保活", text=sample_text, content=content, variables=variables,
    )
    return [PluginNotificationType(
        type=NOTICE_TYPE, name=NOTICE_NAME, description=NOTICE_DESCRIPTION, sample=sample,
    )]