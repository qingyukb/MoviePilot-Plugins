"""MoviePilot 3.3.6+ 插件通知的富文本辅助工具。

只依赖标准库；新版通知 SDK 不可用时自动返回空结果，由插件继续发送普通文本通知。
"""
from __future__ import annotations

import importlib
import inspect
import urllib.parse
from typing import Any, Dict, List, Mapping, Optional, Sequence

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

NOTICE_TYPE = "signin_summary"
NOTICE_NAME = "每日签到结果"
NOTICE_DESCRIPTION = "PT站点签到执行完成后汇总成功、失败与站点分类"
SAMPLE_LINK = "https://movie-pilot.org/#/plugins?tab=installed&id=PTSiteSignIn"
MAX_FAILURE_GROUPS = 6
MAX_FAILURE_SITES = 6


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


def build_template_vars(*, signed: int, login_ok: int, total: int,
                        failure_count: int, moment: str,
                        grouped: Mapping[str, Sequence[str]],
                        extra_groups: int = 0) -> Dict[str, Any]:
    """组装通知模板可直接引用的 JSON 变量。"""
    groups: List[Dict[str, Any]] = []
    for category, site_names in list((grouped or {}).items())[:MAX_FAILURE_GROUPS]:
        names = [str(name) for name in (site_names or []) if str(name).strip()]
        groups.append({
            "category": str(category),
            "count": len(names),
            "sites": names[:MAX_FAILURE_SITES],
        })
    return {
        "signed_count": int(signed),
        "login_count": int(login_ok),
        "failure_count": int(failure_count),
        "total_count": int(total),
        "run_time": str(moment or ""),
        "has_failures": bool(failure_count),
        "failure_groups": groups,
        "extra_failure_groups": max(0, int(extra_groups or 0)),
    }


def build_content(*, signed: int, login_ok: int, total: int,
                  failure_count: int, moment: str,
                  grouped: Mapping[str, Sequence[str]],
                  extra_groups: int = 0, link: str = "") -> Optional[Any]:
    """构造 MoviePilot 3.3.6 的 NotificationContent；旧宿主返回 None。"""
    if not rich_notifications_available():
        return None
    fields = [
        NotificationField(label="签到成功", value=str(int(signed))),
        NotificationField(label="登录成功", value=str(int(login_ok))),
        NotificationField(label="失败", value=str(int(failure_count))),
        NotificationField(label="站点总数", value=str(int(total))),
    ]
    blocks: List[Any] = []
    for category, site_names in list((grouped or {}).items())[:MAX_FAILURE_GROUPS]:
        names = [str(name) for name in (site_names or []) if str(name).strip()]
        if not names:
            continue
        shown = "、".join(names[:MAX_FAILURE_SITES])
        suffix = f" 等 {len(names)} 个站点" if len(names) > MAX_FAILURE_SITES else ""
        blocks.append(NotificationBlock(
            title=f"{category}（{len(names)}）", text=shown + suffix, collapsed=True,
        ))
    if extra_groups:
        blocks.append(NotificationBlock(
            title="其他失败", text=f"另有 {int(extra_groups)} 类失败，详见插件日志",
            collapsed=True,
        ))
    links: List[Any] = []
    safe_link = safe_http_url(link)
    if safe_link:
        links.append(NotificationLink(label="查看插件详情", url=safe_link))
    footer = f"共 {int(total)} 个站点" + (f" · {moment}" if moment else "")
    return NotificationContent(
        title="今日签到汇总", blocks=blocks, fields=fields, links=links, footer=footer,
    )


def build_notification_types() -> List[Any]:
    """声明插件通知类型及预览样本；供 MoviePilot 3.3.6+ 设置页展示。"""
    if not rich_notifications_available():
        return []
    grouped = {"验证码获取或校验失败": ["NovaHD"]}
    content = build_content(
        signed=12, login_ok=12, total=13, failure_count=1, moment="08:25",
        grouped=grouped, link=SAMPLE_LINK,
    )
    variables = build_template_vars(
        signed=12, login_ok=12, total=13, failure_count=1, moment="08:25", grouped=grouped,
    )
    sample_text = (
        "签到成功 12 ｜ 登录成功 12 ｜ 失败 1\n"
        "共 13 个站点 · 08:25\n\n失败：\n"
        "· 验证码获取或校验失败：NovaHD"
    )
    sample = PluginNotificationSample(
        title="PT站点签到", text=sample_text, content=content, variables=variables,
    )
    return [PluginNotificationType(
        type=NOTICE_TYPE, name=NOTICE_NAME, description=NOTICE_DESCRIPTION, sample=sample,
    )]
