"""M-Team 保活插件：定时用真实浏览器登录（账号密码 + TOTP），避免长期不登录被删号。

参考 KnowsWlf/MTeam-CLI 的做法：保活必须是真实登录（API ping 不重置「40 天不登录删号」），
登录页选择器 #username / #password / button[type=submit]，2FA 是 #otp-code。
账号统计走官方 API（API Key，不需要浏览器）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

# 官方 V3 规范：优先用稳定 SDK；V2 环境回退到旧路径
try:  # MoviePilot V3
    from app.sdk.plugin import _PluginBase  # type: ignore[no-redef]
except ImportError:  # V2
    from app.plugins import _PluginBase

try:
    from app.sdk.logging import logger
except ImportError:
    from app.log import logger

try:
    from app.sdk.config import settings
except ImportError:
    from app.core.config import settings

try:  # 一次性任务交给宿主调度器（V3）
    from app.sdk import scheduler as scheduler_sdk
except ImportError:
    scheduler_sdk = None

try:
    from app.sdk.events import Event, EventType, eventmanager
except ImportError:
    from app.core.event import Event, eventmanager
    from app.schemas.types import EventType

from app.schemas.types import NotificationType

from .mteam import (DEFAULT_API_BASE, DEFAULT_SITE, activity_minutes_ago, fetch_profile,
                    format_activity, keepalive_login, last_activity, parse_datetime,
                    parse_profile, totp_now)

from .notifications import (
    NOTICE_TYPE,
    build_content as build_notification_content,
    build_notification_types,
    build_template_vars,
    can_post_rich,
    resolve_plugin_link,
)

HISTORY_LIMIT = 30
PAGE_STYLE = """
.mteam-page {
    display: flex;
    flex-direction: column;
    gap: 12px;
    width: 100%;
    max-width: 100%;
    min-width: 0;
    box-sizing: border-box;
    overflow-x: hidden;
    padding-bottom: 8px;
}
.mteam-stats {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    align-items: start;
    gap: 8px;
    width: 100%;
    min-width: 0;
}
.mteam-stat {
    min-width: 0;
    block-size: auto;
    height: auto;
    min-block-size: 0;
    align-self: start;
    box-sizing: border-box;
    padding: 8px 10px;
}
.mteam-stats .mteam-stat.app-card-shell {
    block-size: auto;
    height: auto;
}
.mteam-stat-head {
    display: flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
    color: rgba(var(--v-theme-on-surface), .68);
    font-size: .75rem;
    font-weight: 600;
    line-height: 1.25;
}
.mteam-stat-label {
    color: rgba(var(--v-theme-on-surface), .68);
    font-size: .75rem;
    font-weight: 600;
    line-height: 1.25;
}
.mteam-stat-value {
    margin-top: 8px;
    font-size: 1.04rem;
    font-weight: 700;
    line-height: 1.05;
    font-variant-numeric: tabular-nums;
}
.mteam-num-ok { color: rgb(var(--v-theme-success)); }
.mteam-num-warn { color: rgb(var(--v-theme-warning)); }
.mteam-num-info { color: rgb(var(--v-theme-info)); }
.mteam-num-grey { color: rgba(var(--v-theme-on-surface), .42); }
.mteam-line {
    color: rgba(var(--v-theme-on-surface), .68);
    font-size: .8rem;
    line-height: 1.45;
    word-break: break-word;
}
.mteam-section {
    display: flex;
    align-items: center;
    gap: 8px;
}
.mteam-row {
    min-width: 0;
    block-size: auto;
    height: auto;
    box-sizing: border-box;
    padding: 10px 12px;
    border-radius: 12px;
}
.mteam-row.app-card-shell {
    block-size: auto;
    height: auto;
}
.mteam-row-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
}
.mteam-row-time {
    min-width: 0;
    font-size: .9rem;
    font-weight: 600;
    line-height: 1.25;
}
.mteam-row-msg {
    margin-top: 4px;
    color: rgba(var(--v-theme-on-surface), .68);
    font-size: .8rem;
    line-height: 1.45;
    word-break: break-word;
}
@media (min-width: 720px) {
    .mteam-stats { grid-template-columns: repeat(4, minmax(0, 1fr)); }
    .mteam-stat { padding: 10px 12px; }
    .mteam-stat-value { font-size: 1.15rem; }
}
"""


class MTeamAlive(_PluginBase):
    plugin_name = "馒头保活"
    plugin_desc = "定时用真实浏览器登录 M-Team（账号密码 + TOTP），避免长期不登录被删号；顺带读取分享率与魔力。"
    plugin_icon = "https://raw.githubusercontent.com/qingyukb/MoviePilot-Plugins/main/icons/mteamalive.png"
    plugin_version = "1.4.2"
    plugin_author = "qingyukb"
    author_url = "https://blog.qyus.cn"
    plugin_config_prefix = "mteamalive_"
    plugin_order = 30
    auth_level = 1

    _enabled = False
    _notify = True
    _run_once = False
    _cron = "0 9 * * *"
    _site_url = DEFAULT_SITE
    _username = ""
    _password = ""
    _totp_secret = ""
    _api_key = ""
    _api_base = DEFAULT_API_BASE
    _ratio_warn = 7
    _verify_minutes = 10
    _interval_days = 20
    _api_verify = True
    _scheduler: Optional[BackgroundScheduler] = None

    def init_plugin(self, config: dict = None):
        self.stop_service()
        if config:
            self._enabled = bool(config.get("enabled"))
            self._notify = bool(config.get("notify", True))
            self._run_once = bool(config.get("run_once"))
            self._cron = str(config.get("cron") or "0 9 * * *").strip()
            self._username = str(config.get("username") or "").strip()
            self._password = str(config.get("password") or "")
            self._totp_secret = str(config.get("totp_secret") or "").strip()
            self._api_key = str(config.get("api_key") or "").strip()
            try:
                ratio_warn = float(config.get("ratio_warn") or 7)
                self._ratio_warn = int(ratio_warn) if ratio_warn.is_integer() else ratio_warn
            except (TypeError, ValueError):
                self._ratio_warn = 7
            try:
                self._verify_minutes = int(config.get("verify_minutes") or 10)
            except (TypeError, ValueError):
                self._verify_minutes = 10
            try:
                self._interval_days = max(1, int(config.get("interval_days") or 20))
            except (TypeError, ValueError):
                self._interval_days = 20
            self._api_verify = bool(config.get("api_verify", True))
        if self._run_once:
            self._run_once = False
            self._save_config()
            # 官方规范：一次性任务交给宿主调度器，不自建 BackgroundScheduler
            add_once = getattr(scheduler_sdk, "add_plugin_once_job", None) if scheduler_sdk else None
            if callable(add_once):
                try:
                    add_once(self.__class__.__name__, "mteam_alive_once", self.keepalive,
                             "M-Team 保活（立即执行）", delay_seconds=3)
                except Exception:
                    logger.exception("M-Team 保活：登记一次性任务失败")
            else:
                # 老版本没有该接口时退回本地调度器
                scheduler = BackgroundScheduler(timezone=settings.TZ)
                scheduler.add_job(func=self.keepalive, trigger="date",
                                  run_date=datetime.now(), name="M-Team 保活（立即执行）")
                scheduler.start()
                self._scheduler = scheduler

    def _save_config(self) -> None:
        self.update_config({
            "enabled": self._enabled, "notify": self._notify, "run_once": False,
            "cron": self._cron, "username": self._username,
            "password": self._password, "totp_secret": self._totp_secret,
            "api_key": self._api_key,
            "ratio_warn": self._ratio_warn, "verify_minutes": self._verify_minutes,
 "api_verify": self._api_verify,
            "interval_days": self._interval_days,
        })

    @staticmethod
    def _site_oper() -> Any:
        """返回 MoviePilot 站点操作对象；旧版本路径仅作兼容。"""
        try:
            from app.db.oper.site import SiteOper
        except Exception:
            try:
                from app.db.site_oper import SiteOper
            except Exception:
                return None
        try:
            return SiteOper()
        except Exception:
            return None

    def site_url(self) -> str:
        """从 MoviePilot 站点管理读取 M-Team 站点地址。"""
        oper = self._site_oper()
        if oper is None:
            return str(self._site_url or DEFAULT_SITE).rstrip("/")
        try:
            sites = oper.list_order_by_pri()
        except Exception:
            sites = []
        for site in sites or []:
            domain = str(getattr(site, "domain", "") or getattr(site, "url", "") or "").lower()
            if "m-team" not in domain:
                continue
            value = str(getattr(site, "url", "") or "").strip().rstrip("/")
            if value:
                self._site_url = value
                return value
        return str(self._site_url or DEFAULT_SITE).rstrip("/")

    def site_apikey(self) -> str:
        """从 MoviePilot 站点管理读取 M-Team API Key。"""
        oper = self._site_oper()
        if oper is None:
            return ""
        try:
            sites = oper.list_order_by_pri()
        except Exception:
            return ""
        for site in sites or []:
            domain = str(getattr(site, "domain", "") or getattr(site, "url", "") or "").lower()
            if "m-team" not in domain:
                continue
            for attr in ("apikey", "api_key"):
                value = str(getattr(site, attr, "") or "").strip()
                if value:
                    return value
        return ""

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        """注册远程命令：/mteam_keepalive 立即保活一次。"""
        return [{
            "cmd": "/mteam_keepalive",
            "event": EventType.PluginAction,
            "desc": "立即执行一次 M-Team 保活",
            "category": "插件命令",
            "data": {"action": "mteam_keepalive"},
        }]

    @eventmanager.register(EventType.PluginAction)
    def handle_command(self, event: Event) -> None:
        """处理插件命令事件（只认自己的 action）。"""
        payload = (getattr(event, "event_data", None) or {})
        if str(payload.get("action") or "") != "mteam_keepalive":
            return
        record = self.keepalive()
        logger.info("M-Team 保活：命令执行完成，%s", record.get("message", ""))

    def get_api(self) -> List[Dict[str, Any]]:
        return [{
            "path": "/keepalive",
            "endpoint": self.api_keepalive,
            "methods": ["GET"],
            "summary": "立即执行 M-Team 保活",
            "description": "浏览器登录 M-Team 保活，并返回账号统计",
        }]

    def api_keepalive(self) -> Dict[str, Any]:
        record = self.keepalive()
        return {"success": bool(record.get("ok")), "message": record.get("message", "")}

    def get_service(self) -> List[Dict[str, Any]]:
        if not self._enabled:
            return []
        try:
            trigger = CronTrigger.from_crontab(self._cron)
        except ValueError:
            logger.error("M-Team 保活：Cron 表达式无效：%s", self._cron)
            return []
        return [{"id": "MTeamKeepAlive.Keepalive", "name": "M-Team 保活",
                 "trigger": trigger, "func": self.scheduled_keepalive, "kwargs": {}}]

    def get_notification_types(self) -> Optional[List[Any]]:
        """声明插件通知类型与模板预览样本（MoviePilot 3.3.6+）。"""
        try:
            return build_notification_types() or None
        except Exception:
            return None

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        def field(kind: str, model: str, label: str, md: int = 6, **props: Any) -> Dict[str, Any]:
            return {"component": "VCol", "props": {"cols": 12, "md": md},
                    "content": [{"component": kind,
                                 "props": {"model": model, "label": label, **props}}]}

        def row(*cols: Dict[str, Any]) -> Dict[str, Any]:
            return {"component": "VRow", "content": list(cols)}

        def section(title: str, icon: str) -> Dict[str, Any]:
            """紧凑分区标题。"""
            return {"component": "VRow", "content": [{"component": "VCol", "props": {"cols": 12},
                    "content": [{"component": "VChip",
                                 "props": {"size": "small", "variant": "tonal", "color": "primary",
                                           "prepend-icon": icon}, "text": title}]}]}

        form_style = {
            "paddingBottom": "calc(8px + var(--native-bottom, env(safe-area-inset-bottom, 0px)))",
        }
        return [{"component": "VForm",
                 "props": {"class": "mteam-form", "style": form_style},
                 "content": [
            row(field("VSwitch", "enabled", "启用插件", 4),
                field("VSwitch", "notify", "发送通知", 4),
                field("VSwitch", "run_once", "保存后立即执行一次", 4)),
            section("账户", "mdi-account-key-outline"),
            row(field("VTextField", "username", "M-Team 账号", 4),
                field("VTextField", "password", "密码", 4, type="password"),
                field("VTextField", "totp_secret", "TOTP 密钥", 4,
                      hint="32 位；未开启 2FA 可留空",
                      **{"persistent-hint": True})),
            section("执行", "mdi-clock-outline"),
            row(field("VTextField", "interval_days", "执行间隔（天）", 4,
                      type="number", min=1, max=60, hint="默认 20 天",
                      **{"persistent-hint": True}),
                field("VCronField", "cron", "检查时间", 4,
                      placeholder="0 9 * * *", hint="默认每天 9 点",
                      **{"persistent-hint": True}),
                field("VTextField", "ratio_warn", "分享率提醒阈值", 4,
                      type="number", min=0, step=1, hint="默认 7",
                      **{"persistent-hint": True})),
            section("校验", "mdi-shield-check-outline"),
            row(field("VSwitch", "api_verify", "用「最近动向」校验登录", 6,
                      hint="关闭后仅按浏览器结果判定",
                      **{"persistent-hint": True}),
                field("VTextField", "verify_minutes", "校验窗口（分钟）", 6,
                      type="number", min=1, max=180, hint="默认 10 分钟",
                      **{"persistent-hint": True})),
            row({"component": "VCol", "props": {"cols": 12}, "content": [{
                "component": "VAlert", "props": {"type": "warning", "variant": "tonal",
                                                 "density": "compact"},
                "text": "M-Team 连续 40 天未登录会删号，只有真实网页登录才重置计时。"
            }]}),
        ]}], {
            "enabled": self._enabled, "notify": self._notify, "run_once": False,
            "cron": self._cron, "username": self._username,
            "password": self._password, "totp_secret": self._totp_secret,
            "api_key": self._api_key,
            "ratio_warn": self._ratio_warn, "verify_minutes": self._verify_minutes,
            "api_verify": self._api_verify, "interval_days": self._interval_days,
        }

    # ------------------------------------------------------------------ 保活
    def scheduled_keepalive(self) -> Dict[str, Any]:
        """定时入口：距上次成功保活不足「执行间隔（天）」就跳过。"""
        last = self.get_data("last") or {}
        if last.get("ok") and last.get("time"):
            try:
                done_at = datetime.strptime(str(last["time"]), "%Y-%m-%d %H:%M:%S")
                gap = (datetime.now() - done_at).total_seconds() / 86400
                if gap < self._interval_days:
                    logger.info("M-Team 保活：距上次成功 %.1f 天，未满 %s 天，本次跳过",
                                gap, self._interval_days)
                    return dict(last)
            except ValueError:
                pass
        return self.keepalive()

    def keepalive(self) -> Dict[str, Any]:
        """执行一次保活：浏览器登录 + 读统计 + 记历史 + 通知。"""
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        logger.info("M-Team 保活：开始浏览器登录（账号 %s，每次真实登录）", self._username)
        site_url = self.site_url()
        api_key = self.site_apikey()
        before_profile: Dict[str, Any] = {}
        if api_key:
            before_profile, _ = fetch_profile(api_key, self._api_base)
        ok, message = keepalive_login(
            self._username, self._password, self._totp_secret,
            site_url=site_url, logger=logger)
        logger.info("M-Team 保活：浏览器登录结果 - %s", message)
        profile: Dict[str, Any] = {}
        if api_key:
            logger.info("M-Team 保活：使用 MoviePilot 站点管理里 m-team 的 API Key")
        else:
            logger.info("M-Team 保活：站点管理里没有 m-team 的 API Key，跳过统计与最近动向校验")
        if not self._api_verify:
            logger.info("M-Team 保活：已关闭 API 校验，仅按浏览器结果判定")
        if api_key and self._api_verify:
            profile, error = fetch_profile(api_key, self._api_base)
            if error:
                logger.warning("M-Team 保活：读取统计失败 - %s", error)
                profile = {}
        # 配了 API Key 就以「最近动向」为准：登录完 lastBrowse 必须是刚刚。
        # localStorage 里留着旧 token 也能被这一步揪出来（浏览器看着"登录成功"其实没真登录）。
        if profile:
            minutes = activity_minutes_ago(profile)
            moment, label = last_activity(profile)
            shown = format_activity(profile) if moment else "未读到"
            browser_message = message
            before_time = parse_datetime(str(before_profile.get("last_browse")
                                            or before_profile.get("last_login") or ""))
            after_time = moment
            changed = (before_time is None and after_time is not None) or (
                before_time is not None and after_time is not None and after_time > before_time)
            if minutes is None:
                message = f"{browser_message}；读不到最近动向，无法二次确认"
            elif changed and minutes <= self._verify_minutes:
                ok = True
                message = f"登录成功（{label} {shown}）"
            elif not changed:
                # 站点时间没变 = 这次并没有真的产生新访问（可能被自己的手动浏览掩盖）
                earlier = before_time.strftime("%Y-%m-%d %H:%M:%S") if before_time else "（未知）"
                ok = False
                message = (f"浏览器侧：{browser_message}｜站点侧：{label}没有变新"
                           f"（执行前 {earlier}，执行后 {shown}），判定本次没真正登录")
            else:
                ok = False
                message = (f"浏览器侧：{browser_message}｜站点侧：{label}变成了 {shown}，"
                           f"但距现在 {minutes:.0f} 分钟，超过 {self._verify_minutes} 分钟窗口")
        record = {"time": now, "ok": ok, "message": message,
                  "ratio": (profile or {}).get("ratio", ""),
                  "bonus": (profile or {}).get("bonus", "")}
        history = list(self.get_data("history") or [])
        history.insert(0, record)
        self.save_data("history", history[:HISTORY_LIMIT])
        if profile:
            self.save_data("profile", dict(profile, updated=now))
        self.save_data("last", record)
        if ok:
            logger.info("M-Team 保活：%s", message)
        else:
            logger.warning("M-Team 保活失败：%s", message)
        self._notify_result(record, profile)
        return record

    def _notify_result(self, record: Dict[str, Any], profile: Dict[str, Any]) -> None:
        if not self._notify:
            return
        moment = str(record.get("time") or "")[5:16]
        ok = bool(record.get("ok"))
        message = str(record.get("message") or "")
        ratio = str(profile.get("ratio") or "")
        bonus = str(profile.get("bonus") or "")
        uploaded = str(profile.get("uploaded") or "")
        downloaded = str(profile.get("downloaded") or "")
        activity = (
            format_activity(profile)
            if profile and (profile.get("last_browse") or profile.get("last_login"))
            else ""
        )
        ratio_value = profile.get("ratio_value")
        ratio_warning = (
            isinstance(ratio_value, (int, float)) and ratio_value < self._ratio_warn
        )
        lines = [("保活成功" if ok else "保活失败") + f" · {moment}"]
        if profile:
            detail = []
            if activity:
                detail.append(f"最近动向 {activity}")
            if profile.get("ratio"):
                detail.append(f"分享率 {profile['ratio']}")
            if profile.get("bonus"):
                detail.append(f"魔力 {profile['bonus']}")
            if profile.get("uploaded"):
                detail.append(f"上传 {profile['uploaded']}")
            if profile.get("downloaded"):
                detail.append(f"下载 {profile['downloaded']}")
            if detail:
                lines.append(" · ".join(detail))
            if ratio_warning:
                lines.append(f"⚠ 分享率低于 {self._ratio_warn}，注意保号")
        if not ok:
            lines.append("原因：" + (message or "未知"))
        text = "\n".join(lines)
        title = "M-Team 保活"
        link = resolve_plugin_link(self.__class__.__name__)
        rich_content = None
        rich_vars = None
        try:
            rich_content = build_notification_content(
                ok=ok, moment=moment, message=message,
                ratio=ratio, bonus=bonus, uploaded=uploaded, downloaded=downloaded,
                activity=activity, ratio_warning=ratio_warning,
                ratio_warn=self._ratio_warn, link=link,
            )
            if rich_content is not None:
                rich_vars = build_template_vars(
                    ok=ok, moment=moment, message=message,
                    ratio=ratio, bonus=bonus, uploaded=uploaded, downloaded=downloaded,
                    activity=activity, ratio_warning=ratio_warning,
                    ratio_warn=self._ratio_warn,
                )
        except Exception:
            rich_content = None
            rich_vars = None
        if rich_content is not None and rich_vars is not None and can_post_rich(self.post_message):
            extra: Dict[str, Any] = {
                "rich_content": rich_content,
                "notice_type": NOTICE_TYPE,
                "template_vars": rich_vars,
            }
            if link:
                extra["link"] = link
            try:
                self.post_message(mtype=NotificationType.Plugin,
                                  title=title, text=text, **extra)
                return
            except Exception:
                logger.warning("M-Team 保活：富文本通知发送失败，已退回普通文本")
        self.post_message(mtype=NotificationType.Plugin, title=title, text=text)

    # ------------------------------------------------------------------ 页面
    def get_page(self) -> List[dict]:
        history = list(self.get_data("history") or [])
        profile = self.get_data("profile") or {}
        last = self.get_data("last") or {}
        if not history:
            return [{"component": "style", "text": PAGE_STYLE},
                    {"component": "div", "props": {"class": "mteam-page"}, "content": [{
                        "component": "VAlert",
                        "props": {"type": "info", "variant": "tonal"},
                        "text": "还没有保活记录；保存配置后点「保存后立即执行一次」，或等 Cron 触发。",
                    }]}]

        def stat(label: str, value: str, tone: str, icon: str) -> Dict[str, Any]:
            """构建 App 原生可识别的全局卡片统计块。"""
            shown = value or "—"
            value_tone = tone if value else "grey"
            accent = {"ok": "success", "warn": "warning", "info": "info"}.get(
                value_tone, "primary")
            icon_color = {"ok": "success", "warn": "warning", "info": "info"}.get(
                value_tone, "grey")
            return {
                "component": "div",
                "props": {
                    "class": "mteam-stat app-card-shell app-card-colorful",
                    "style": (
                        f"--app-card-accent-rgb: var(--v-theme-{accent});"
                        "height:auto;block-size:auto;align-self:start;box-sizing:border-box;"
                    ),
                },
                "content": [
                    {"component": "div", "props": {"class": "mteam-stat-head"}, "content": [
                        {"component": "VIcon", "props": {"size": "x-small", "color": icon_color},
                         "text": icon},
                        {"component": "span",
                         "props": {"class": "mteam-stat-label"},
                         "text": label},
                    ]},
                    {"component": "div",
                     "props": {"class": f"mteam-stat-value mteam-num-{value_tone}"},
                     "text": shown},
                ],
            }

        ratio = str(profile.get("ratio") or "")
        ratio_value = profile.get("ratio_value")
        if isinstance(ratio_value, (int, float)) and ratio_value < self._ratio_warn:
            ratio_tone = "warn"
        elif ratio:
            ratio_tone = "ok"
        else:
            ratio_tone = "grey"
        body: List[dict] = [{
            "component": "div", "props": {"class": "mteam-stats"}, "content": [
                stat("分享率", ratio, ratio_tone, "mdi-information-outline"),
                stat("魔力", str(profile.get("bonus") or ""),
                     "ok" if profile.get("bonus") else "grey", "mdi-star-circle"),
                stat("上传", str(profile.get("uploaded") or ""),
                     "ok" if profile.get("uploaded") else "grey", "mdi-upload"),
                stat("下载", str(profile.get("downloaded") or ""),
                     "ok" if profile.get("downloaded") else "grey", "mdi-download"),
            ]}]
        info = []
        if not self._api_key and not profile:
            info.append("未读到账号统计（站点管理里也没有 m-team 的 API Key）")
        if profile.get("username"):
            info.append(f"账号 {profile['username']}")
        if profile.get("last_browse") or profile.get("last_login"):
            info.append(f"最近动向 {format_activity(profile)}")
        if profile.get("last_login"):
            info.append(f"上次登录 {profile['last_login']}")
        if profile.get("updated"):
            info.append(f"统计更新 {str(profile['updated'])[5:16]}")
        if info:
            body.append({"component": "div", "props": {"class": "mteam-line"},
                         "text": " · ".join(info)})
        body.append({"component": "div", "props": {"class": "mteam-section"},
                     "content": [{
                         "component": "VChip",
                         "props": {"size": "small", "variant": "tonal", "color": "primary",
                                   "prepend-icon": "mdi-shield-check-outline"},
                         "text": f"保活记录（{len(history)}）"}]})
        for item in history[:10]:
            ok = bool(item.get("ok"))
            body.append({
                "component": "div",
                "props": {
                    "class": "mteam-row app-card-shell",
                    "style": "height:auto;block-size:auto;box-sizing:border-box;",
                },
                "content": [
                    {"component": "div", "props": {"class": "mteam-row-head"}, "content": [
                        {"component": "div", "props": {"class": "mteam-row-time"},
                         "text": str(item.get("time") or "")},
                        {"component": "div", "props": {"class": "mteam-row-status"}, "content": [{
                            "component": "VChip",
                            "props": {"size": "x-small", "variant": "tonal",
                                      "color": "success" if ok else "error",
                                      "prepend-icon": "mdi-check-circle" if ok
                                      else "mdi-alert-circle"},
                            "text": "成功" if ok else "失败"}]},
                    ]},
                    {"component": "div", "props": {"class": "mteam-row-msg"},
                     "text": str(item.get("message") or "")},
                ],
            })
        if last.get("time"):
            body.append({"component": "div", "props": {"class": "mteam-line"},
                         "text": f"最近一次：{last.get('time')} · "
                                 f"{'成功' if last.get('ok') else '失败'}"})
        return [{"component": "style", "text": PAGE_STYLE},
                {"component": "div", "props": {"class": "mteam-page"}, "content": body}]

    def stop_service(self):
        scheduler = getattr(self, "_scheduler", None)
        if scheduler is not None:
            try:
                scheduler.remove_all_jobs()
                scheduler.shutdown(wait=False)
            except Exception:
                pass
            self._scheduler = None
