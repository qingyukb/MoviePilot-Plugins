"""馒头保活的 MoviePilot 3.3.6 富文本通知与旧版本回退测试。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import re
import sys
import types
import unittest
from unittest import mock
from urllib.parse import urlsplit

ROOT = next((parent for parent in Path(__file__).resolve().parents
              if (parent / "package.json").is_file() and (parent / "plugins.v2").is_dir()),
             Path(__file__).resolve().parents[1])
PLUGIN_DIRS = (
    ROOT / "plugins.v2" / "mteamalive",
    ROOT / "plugins.v3" / "mteamalive",
)
NOTICE_TYPE = "keepalive_result"


@dataclass
class _NotificationBlock:
    title: str | None = None
    text: str | None = None
    collapsed: bool = False


@dataclass
class _NotificationField:
    label: str
    value: str
    full_width: bool = False


@dataclass
class _NotificationLink:
    label: str
    url: str

    def __post_init__(self):
        parsed = urlsplit(self.url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc \
                or parsed.username or parsed.password:
            raise ValueError("通知链接只支持不含凭据的 http(s) 地址")


@dataclass
class _NotificationContent:
    title: str | None = None
    blocks: list = field(default_factory=list)
    fields: list = field(default_factory=list)
    links: list = field(default_factory=list)
    footer: str | None = None


@dataclass
class _PluginNotificationSample:
    title: str
    text: str | None = None
    image: str | None = None
    content: _NotificationContent | None = None
    variables: dict = field(default_factory=dict)
    media_scene: object = None


@dataclass
class _PluginNotificationType:
    type: str
    name: str
    description: str | None = None
    sample: _PluginNotificationSample | None = None

    def __post_init__(self):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", self.type):
            raise ValueError("非法通知类型")


class _Logger:
    def _noop(self, *args, **kwargs):
        pass

    info = warning = error = debug = exception = _noop


class _PluginBase:
    def __init__(self, *args, **kwargs):
        self._data = {}

    def get_data(self, key):
        return self._data.get(key)

    def save_data(self, key, value):
        self._data[key] = value

    def del_data(self, key):
        self._data.pop(key, None)

    def update_config(self, config):
        self._config = config

    def post_message(self, **kwargs):
        self._last_message = kwargs


class _Event:
    def __init__(self, event_data=None):
        self.event_data = event_data or {}


class _EventManager:
    @staticmethod
    def register(event_type):
        def decorator(func):
            return func
        return decorator


class _Scheduler:
    def add_job(self, **kwargs):
        pass

    def start(self):
        pass

    def remove_all_jobs(self):
        pass

    def shutdown(self, wait=False):
        pass


def _install_stubs() -> None:
    """补足 V2/V3 入口导入依赖，并提供 3.3.6 通知 SDK。"""
    app = types.ModuleType("app")
    plugins = types.ModuleType("app.plugins")
    plugins._PluginBase = _PluginBase
    log = types.ModuleType("app.log")
    log.logger = _Logger()
    schemas = types.ModuleType("app.schemas")
    types_mod = types.ModuleType("app.schemas.types")
    types_mod.NotificationType = types.SimpleNamespace(Plugin="Plugin", SiteMessage="SiteMessage")
    types_mod.EventType = types.SimpleNamespace(PluginAction="PluginAction")
    schemas.types = types_mod
    config = types.ModuleType("app.core.config")
    config.settings = types.SimpleNamespace(TZ="Asia/Shanghai", PROXY=None)
    core = types.ModuleType("app.core")
    core.config = config
    event_mod = types.ModuleType("app.core.event")
    event_mod.Event = _Event
    event_mod.eventmanager = _EventManager()
    core.event = event_mod

    sdk = types.ModuleType("app.sdk")
    sdk_plugin = types.ModuleType("app.sdk.plugin")
    sdk_plugin._PluginBase = _PluginBase
    sdk_logging = types.ModuleType("app.sdk.logging")
    sdk_logging.logger = _Logger()
    sdk_events = types.ModuleType("app.sdk.events")
    sdk_events.Event = _Event
    sdk_events.EventType = types.SimpleNamespace(PluginAction="PluginAction")
    sdk_events.eventmanager = _EventManager()
    sdk_scheduler = types.ModuleType("app.sdk.scheduler")
    sdk_config = types.ModuleType("app.sdk.config")
    sdk_config.settings = config.settings
    sdk_notification = types.ModuleType("app.sdk.notification")
    sdk_notification.NotificationBlock = _NotificationBlock
    sdk_notification.NotificationContent = _NotificationContent
    sdk_notification.NotificationField = _NotificationField
    sdk_notification.NotificationLink = _NotificationLink
    sdk_notification.PluginNotificationSample = _PluginNotificationSample
    sdk_notification.PluginNotificationType = _PluginNotificationType
    sdk.scheduler = sdk_scheduler
    sdk.notification = sdk_notification

    sched = types.ModuleType("apscheduler")
    sched_bg = types.ModuleType("apscheduler.schedulers")
    sched_bg_bg = types.ModuleType("apscheduler.schedulers.background")
    sched_bg_bg.BackgroundScheduler = _Scheduler
    sched_tr = types.ModuleType("apscheduler.triggers")
    sched_tr_cron = types.ModuleType("apscheduler.triggers.cron")
    sched_tr_cron.CronTrigger = types.SimpleNamespace(
        from_crontab=lambda expr: types.SimpleNamespace(expr=expr))
    pytz = types.ModuleType("pytz")
    pytz.timezone = lambda name: None

    sys.modules.update({
        "app": app, "app.plugins": plugins, "app.log": log, "app.schemas": schemas,
        "app.schemas.types": types_mod, "app.core": core, "app.core.config": config,
        "app.core.event": event_mod,
        "app.sdk": sdk, "app.sdk.plugin": sdk_plugin, "app.sdk.logging": sdk_logging,
        "app.sdk.events": sdk_events, "app.sdk.scheduler": sdk_scheduler,
        "app.sdk.config": sdk_config, "app.sdk.notification": sdk_notification,
        "apscheduler": sched, "apscheduler.schedulers": sched_bg,
        "apscheduler.schedulers.background": sched_bg_bg,
        "apscheduler.triggers": sched_tr, "apscheduler.triggers.cron": sched_tr_cron,
        "pytz": pytz,
    })


def _load_module(path: Path, name: str, package_dir: Path | None = None):
    spec = importlib.util.spec_from_file_location(
        name, path, submodule_search_locations=[str(package_dir or path.parent)])
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_install_stubs()
NOTIFICATION_HELPERS = _load_module(
    PLUGIN_DIRS[1] / "notifications.py", "mteam_notification_helpers")
PLUGINS = [
    _load_module(directory / "__init__.py", f"mteam_notify_plugin_{index}", directory)
    for index, directory in enumerate(PLUGIN_DIRS)
]


class MTeamNotificationHelperTests(unittest.TestCase):
    """验证结构化通知、模板变量和 3.3.6 声明样本。"""

    def test_safe_http_url_rejects_non_http_and_credentials(self):
        allowed = "https://movie-pilot.org/#/plugins?tab=installed&id=MTeamAlive"
        self.assertEqual(NOTIFICATION_HELPERS.safe_http_url(allowed), allowed)
        for value in (
            "", "javascript:alert(1)", "ftp://example.com/a", "//example.com/a",
            "https://user:pass@example.com/a", "https://user@example.com/a",
        ):
            with self.subTest(value=value):
                self.assertEqual(NOTIFICATION_HELPERS.safe_http_url(value), "")

    def test_can_post_rich_checks_signature(self):
        class Modern:
            def post_message(self, *, rich_content=None, notice_type=None, template_vars=None):
                pass

        class Legacy:
            def post_message(self, mtype=None, title=None, text=None):
                pass

        self.assertTrue(NOTIFICATION_HELPERS.can_post_rich(Modern().post_message))
        self.assertFalse(NOTIFICATION_HELPERS.can_post_rich(Legacy().post_message))

    def test_build_content_for_success_and_failure_with_ratio_warning(self):
        content = NOTIFICATION_HELPERS.build_content(
            ok=True, moment="12-21 09:00", message="登录成功（最近浏览 刚刚）",
            ratio="3.084", bonus="12800", uploaded="1.25 TB", downloaded="405.20 GB",
            activity="2026-12-21 09:00:00（剛剛）", ratio_warning=False,
            ratio_warn=7,
            link="https://mp.example/#/plugins?tab=installed&id=MTeamAlive",
        )
        self.assertIsInstance(content, _NotificationContent)
        self.assertEqual(content.title, "M-Team 保活结果")
        fields = {item.label: item for item in content.fields}
        self.assertEqual(fields["保活状态"].value, "成功")
        self.assertTrue(fields["最近动向"].full_width)
        self.assertEqual(fields["分享率"].value, "3.084")
        self.assertEqual(fields["魔力"].value, "12800")
        self.assertEqual(fields["上传"].value, "1.25 TB")
        self.assertEqual(fields["下载"].value, "405.20 GB")
        self.assertEqual([block.title for block in content.blocks], ["执行说明"])
        self.assertTrue(content.blocks[0].collapsed)
        self.assertEqual(len(content.links), 1)
        self.assertEqual(content.footer, "M-Team 保活 · 12-21 09:00")

        failed = NOTIFICATION_HELPERS.build_content(
            ok=False, moment="12-21 09:00", message="TOTP 密钥错误",
            ratio="0.500", bonus="100", activity="", ratio_warning=True,
            ratio_warn=7, link="https://user:pass@mp.example/",
        )
        titles = [block.title for block in failed.blocks]
        self.assertEqual(titles, ["失败原因", "⚠ 分享率低于 7"])
        self.assertFalse(failed.blocks[0].collapsed)
        self.assertIn("TOTP", failed.blocks[0].text)
        self.assertEqual(failed.fields[1].value, "未读取")
        self.assertEqual(failed.links, [])

    def test_template_vars_are_json_safe(self):
        variables = NOTIFICATION_HELPERS.build_template_vars(
            ok=False, moment="12-21 09:00", message="登录失败",
            ratio="0.500", bonus="100", uploaded="1 GB", downloaded="2 GB",
            activity="2026-12-20 09:00:00（1 天前）", ratio_warning=True, ratio_warn=7,
        )
        self.assertFalse(variables["ok"])
        self.assertEqual(variables["status"], "failed")
        self.assertEqual(variables["status_text"], "保活失败")
        self.assertTrue(variables["ratio_warning"])
        self.assertEqual(variables["ratio_warn"], 7)
        json.dumps(variables, ensure_ascii=False)

    def test_notification_type_has_preview_sample(self):
        declared = NOTIFICATION_HELPERS.build_notification_types()
        self.assertEqual(len(declared), 1)
        item = declared[0]
        self.assertIsInstance(item, _PluginNotificationType)
        self.assertEqual(item.type, NOTICE_TYPE)
        self.assertEqual(item.name, NOTIFICATION_HELPERS.NOTICE_NAME)
        self.assertIsInstance(item.sample.content, _NotificationContent)
        self.assertEqual(item.sample.variables["ok"], True)
        self.assertEqual(item.sample.variables["ratio"], "3.084")

    def test_old_host_returns_empty(self):
        names = (
            "NotificationBlock", "NotificationContent", "NotificationField",
            "NotificationLink", "PluginNotificationSample", "PluginNotificationType",
        )
        saved = {name: getattr(NOTIFICATION_HELPERS, name) for name in names}
        try:
            for name in names:
                setattr(NOTIFICATION_HELPERS, name, None)
            self.assertFalse(NOTIFICATION_HELPERS.rich_notifications_available())
            self.assertIsNone(NOTIFICATION_HELPERS.build_content(
                ok=True, moment="", message="",
            ))
            self.assertEqual(NOTIFICATION_HELPERS.build_notification_types(), [])
        finally:
            for name, value in saved.items():
                setattr(NOTIFICATION_HELPERS, name, value)


class MTeamPluginNotificationTests(unittest.TestCase):
    """验证馒头保活发送流程、通知类型钩子和异常回退。"""

    @staticmethod
    def _plugin(module):
        plugin = module.MTeamAlive.__new__(module.MTeamAlive)
        plugin._notify = True
        plugin._ratio_warn = 7
        return plugin

    @staticmethod
    def _profile():
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return {
            "ratio": "3.084", "ratio_value": 3.084, "bonus": "12800",
            "uploaded": "1.25 TB", "downloaded": "405.20 GB",
            "last_browse": now, "last_login": now,
        }

    @staticmethod
    def _record(ok=True, message="登录成功（最近浏览 刚刚）"):
        return {"time": "2026-12-21 09:00:00", "ok": ok, "message": message}

    def test_notify_result_sends_rich_content_and_template_vars(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._plugin(module)
                calls = []

                def post_message(**kwargs):
                    calls.append(kwargs)

                plugin.post_message = post_message
                with mock.patch.object(
                    module, "resolve_plugin_link",
                    return_value="https://mp.example/#/plugins?tab=installed&id=MTeamAlive",
                ):
                    plugin._notify_result(self._record(), self._profile())
                self.assertEqual(len(calls), 1)
                sent = calls[0]
                self.assertEqual(sent["mtype"], "Plugin")
                self.assertEqual(sent["title"], "M-Team 保活")
                self.assertIn("保活成功 · 12-21 09:00", sent["text"])
                self.assertEqual(sent["notice_type"], NOTICE_TYPE)
                self.assertIsInstance(sent["rich_content"], _NotificationContent)
                fields = {item.label: item.value for item in sent["rich_content"].fields}
                self.assertEqual(fields["保活状态"], "成功")
                self.assertEqual(fields["分享率"], "3.084")
                self.assertTrue(sent["template_vars"]["ok"])
                self.assertEqual(sent["template_vars"]["run_time"], "12-21 09:00")
                self.assertEqual(
                    sent["link"],
                    "https://mp.example/#/plugins?tab=installed&id=MTeamAlive",
                )

    def test_failure_with_low_ratio_includes_blocks_and_fallback_text(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._plugin(module)
                calls = []
                plugin.post_message = lambda **kwargs: calls.append(kwargs)
                profile = self._profile()
                profile.update({"ratio": "0.500", "ratio_value": 0.5})
                with mock.patch.object(module, "resolve_plugin_link", return_value=""):
                    plugin._notify_result(
                        self._record(False, "TOTP 密钥错误"), profile)
                self.assertEqual(len(calls), 1)
                sent = calls[0]
                self.assertIn("原因：TOTP 密钥错误", sent["text"])
                self.assertIn("分享率低于 7", sent["text"])
                self.assertEqual(
                    [block.title for block in sent["rich_content"].blocks],
                    ["失败原因", "⚠ 分享率低于 7"],
                )
                self.assertTrue(sent["template_vars"]["ratio_warning"])

    def test_rich_send_exception_falls_back_to_plain_text(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._plugin(module)
                calls = []

                def post_message(**kwargs):
                    calls.append(kwargs)
                    if "rich_content" in kwargs:
                        raise RuntimeError("渠道不支持富文本")

                plugin.post_message = post_message
                with mock.patch.object(module, "resolve_plugin_link", return_value=""):
                    plugin._notify_result(self._record(), self._profile())
                self.assertEqual(len(calls), 2)
                self.assertIn("rich_content", calls[0])
                self.assertNotIn("rich_content", calls[1])
                self.assertEqual(calls[0]["text"], calls[1]["text"])

    def test_legacy_post_message_receives_plain_text(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._plugin(module)
                calls = []

                def post_message(mtype=None, title=None, text=None):
                    calls.append({"mtype": mtype, "title": title, "text": text})

                plugin.post_message = post_message
                with mock.patch.object(module, "resolve_plugin_link", return_value=""):
                    plugin._notify_result(self._record(), self._profile())
                self.assertEqual(len(calls), 1)
                self.assertEqual(set(calls[0]), {"mtype", "title", "text"})

    def test_get_notification_types_hook_and_failure_isolation(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._plugin(module)
                declared = plugin.get_notification_types()
                self.assertEqual([item.type for item in declared], [NOTICE_TYPE])
                with mock.patch.object(module, "build_notification_types",
                                       side_effect=RuntimeError("boom")):
                    self.assertIsNone(plugin.get_notification_types())

    def test_notify_disabled_does_not_send(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._plugin(module)
                plugin._notify = False
                calls = []
                plugin.post_message = lambda **kwargs: calls.append(kwargs)
                plugin._notify_result(self._record(), self._profile())
                self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()