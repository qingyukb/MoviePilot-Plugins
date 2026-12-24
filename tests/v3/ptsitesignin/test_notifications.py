"""MoviePilot 3.3.6 富文本通知与旧版本回退回归测试。"""

from __future__ import annotations

from dataclasses import dataclass, field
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
    ROOT / "plugins.v2" / "ptsitesignin",
    ROOT / "plugins.v3" / "ptsitesignin",
)
NOTICE_TYPE = "signin_summary"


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
    def get_data(self, key):
        return None

    def save_data(self, key, value):
        pass

    def del_data(self, key):
        pass

    def update_config(self, config):
        pass

    def post_message(self, **kwargs):
        pass


class _SiteOper:
    def list_order_by_pri(self):
        return []


def _install_stubs() -> None:
    """补足插件导入所需的 MoviePilot 最小运行时，并提供 3.3.6 通知 SDK。"""
    app = types.ModuleType("app")
    plugins = types.ModuleType("app.plugins")
    plugins._PluginBase = _PluginBase
    log = types.ModuleType("app.log")
    log.logger = _Logger()
    schemas = types.ModuleType("app.schemas")
    schemas.NotificationType = types.SimpleNamespace(SiteMessage="SiteMessage")
    db = types.ModuleType("app.db")
    db_oper = types.ModuleType("app.db.oper")
    db_oper_site = types.ModuleType("app.db.oper.site")
    db_oper_site.SiteOper = _SiteOper
    db_site_oper = types.ModuleType("app.db.site_oper")
    db_site_oper.SiteOper = _SiteOper
    sdk = types.ModuleType("app.sdk")
    sdk_plugin = types.ModuleType("app.sdk.plugin")
    sdk_plugin._PluginBase = _PluginBase
    sdk_logging = types.ModuleType("app.sdk.logging")
    sdk_logging.logger = _Logger()
    sdk_scheduler = types.ModuleType("app.sdk.scheduler")
    sdk_scheduler.scheduler = None
    sdk_notification = types.ModuleType("app.sdk.notification")
    sdk_notification.NotificationBlock = _NotificationBlock
    sdk_notification.NotificationContent = _NotificationContent
    sdk_notification.NotificationField = _NotificationField
    sdk_notification.NotificationLink = _NotificationLink
    sdk_notification.PluginNotificationSample = _PluginNotificationSample
    sdk_notification.PluginNotificationType = _PluginNotificationType
    sdk.notification = sdk_notification
    sched = types.ModuleType("apscheduler")
    sched_bg = types.ModuleType("apscheduler.schedulers")
    sched_bg_bg = types.ModuleType("apscheduler.schedulers.background")
    sched_bg_bg.BackgroundScheduler = object
    sched_trig = types.ModuleType("apscheduler.triggers")
    sched_trig_cron = types.ModuleType("apscheduler.triggers.cron")
    sched_trig_cron.CronTrigger = types.SimpleNamespace(from_crontab=lambda expr: expr)
    sys.modules.update({
        "app": app, "app.plugins": plugins, "app.log": log, "app.schemas": schemas,
        "app.db": db, "app.db.oper": db_oper, "app.db.oper.site": db_oper_site,
        "app.db.site_oper": db_site_oper,
        "app.sdk": sdk, "app.sdk.plugin": sdk_plugin, "app.sdk.logging": sdk_logging,
        "app.sdk.scheduler": sdk_scheduler, "app.sdk.notification": sdk_notification,
        "apscheduler": sched, "apscheduler.schedulers": sched_bg,
        "apscheduler.schedulers.background": sched_bg_bg,
        "apscheduler.triggers": sched_trig, "apscheduler.triggers.cron": sched_trig_cron,
    })


def _load_module(path: Path, name: str, package_dir: Path | None = None):
    search_locations = [str(package_dir or path.parent)]
    spec = importlib.util.spec_from_file_location(
        name, path, submodule_search_locations=search_locations)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_install_stubs()
NOTIFICATION_HELPERS = _load_module(
    PLUGIN_DIRS[1] / "notifications.py", "ptsitesignin_notification_helpers")
PLUGINS = [
    _load_module(directory / "__init__.py", f"notify_plugin_{index}", directory)
    for index, directory in enumerate(PLUGIN_DIRS)
]


class NotificationHelperTests(unittest.TestCase):
    """只验证与渠道无关的结构化通知构造和宿主能力判断。"""

    def test_safe_http_url_accepts_only_plain_http_links(self):
        allowed = "https://movie-pilot.org/#/plugins?tab=installed&id=PTSiteSignIn"
        self.assertEqual(NOTIFICATION_HELPERS.safe_http_url(f"  {allowed}  "), allowed)
        for value in (
            "", "javascript:alert(1)", "data:text/html,test", "file:///tmp/a",
            "ftp://example.com/a", "//example.com/a", "https:///missing-host",
            "https://user:pass@example.com/a", "https://user@example.com/a",
        ):
            with self.subTest(value=value):
                self.assertEqual(NOTIFICATION_HELPERS.safe_http_url(value), "")

    def test_can_post_rich_detects_336_signature_and_rejects_legacy_method(self):
        class Modern:
            def post_message(self, *, rich_content=None, notice_type=None, template_vars=None):
                pass

        class Wrapped:
            def post_message(self, **kwargs):
                pass

        class Legacy:
            def post_message(self, mtype=None, title=None, text=None, link=None):
                pass

        self.assertTrue(NOTIFICATION_HELPERS.can_post_rich(Modern().post_message))
        self.assertTrue(NOTIFICATION_HELPERS.can_post_rich(Wrapped().post_message))
        self.assertFalse(NOTIFICATION_HELPERS.can_post_rich(Legacy().post_message))

    def test_build_content_limits_failure_groups_and_keeps_safe_link(self):
        grouped = {
            f"失败原因{i}": [f"站点{i}-{j}" for j in range(8)]
            for i in range(8)
        }
        content = NOTIFICATION_HELPERS.build_content(
            signed=10, login_ok=11, total=20, failure_count=19,
            moment="12-21 08:25", grouped=grouped, extra_groups=2,
            link="https://mp.example/#/plugins?tab=installed&id=PTSiteSignIn",
        )
        self.assertIsInstance(content, _NotificationContent)
        self.assertEqual(content.title, "今日签到汇总")
        self.assertEqual([item.label for item in content.fields],
                         ["签到成功", "登录成功", "失败", "站点总数"])
        self.assertEqual([item.value for item in content.fields], ["10", "11", "19", "20"])
        self.assertEqual(len(content.blocks), 7)
        self.assertTrue(all(block.collapsed for block in content.blocks))
        self.assertEqual(content.blocks[0].title, "失败原因0（8）")
        self.assertEqual(
            content.blocks[0].text,
            "站点0-0、站点0-1、站点0-2、站点0-3、站点0-4、站点0-5 等 8 个站点",
        )
        self.assertEqual(content.blocks[-1].title, "其他失败")
        self.assertIn("另有 2 类失败", content.blocks[-1].text)
        self.assertEqual(len(content.links), 1)
        self.assertEqual(content.links[0].label, "查看插件详情")
        self.assertEqual(content.footer, "共 20 个站点 · 12-21 08:25")

        unsafe = NOTIFICATION_HELPERS.build_content(
            signed=1, login_ok=1, total=1, failure_count=0,
            moment="", grouped={}, link="https://user:pass@mp.example/",
        )
        self.assertEqual(unsafe.blocks, [])
        self.assertEqual(unsafe.links, [])

    def test_template_vars_are_json_safe_and_truncated(self):
        grouped = {f"原因{i}": [f"站点{i}-{j}" for j in range(8)] for i in range(8)}
        variables = NOTIFICATION_HELPERS.build_template_vars(
            signed=3, login_ok=4, total=9, failure_count=6,
            moment="12-21 08:25", grouped=grouped, extra_groups=2,
        )
        self.assertEqual(variables["signed_count"], 3)
        self.assertEqual(variables["login_count"], 4)
        self.assertEqual(variables["failure_count"], 6)
        self.assertEqual(variables["total_count"], 9)
        self.assertEqual(variables["run_time"], "12-21 08:25")
        self.assertTrue(variables["has_failures"])
        self.assertEqual(len(variables["failure_groups"]), 6)
        self.assertEqual(variables["failure_groups"][0]["count"], 8)
        self.assertEqual(len(variables["failure_groups"][0]["sites"]), 6)
        self.assertEqual(variables["extra_failure_groups"], 2)
        json.dumps(variables, ensure_ascii=False)

    def test_build_notification_types_declares_fixed_preview_sample(self):
        declared = NOTIFICATION_HELPERS.build_notification_types()
        self.assertEqual(len(declared), 1)
        item = declared[0]
        self.assertIsInstance(item, _PluginNotificationType)
        self.assertEqual(item.type, NOTICE_TYPE)
        self.assertEqual(item.name, NOTIFICATION_HELPERS.NOTICE_NAME)
        self.assertTrue(item.description)
        self.assertIsInstance(item.sample, _PluginNotificationSample)
        self.assertEqual(item.sample.title, "PT站点签到")
        self.assertIsInstance(item.sample.content, _NotificationContent)
        self.assertEqual(item.sample.variables["signed_count"], 12)
        self.assertEqual(item.sample.variables["failure_count"], 1)

    def test_old_host_without_notification_sdk_gets_empty_results(self):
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
                signed=1, login_ok=1, total=1, failure_count=0, moment="",
                grouped={},
            ))
            self.assertEqual(NOTIFICATION_HELPERS.build_notification_types(), [])
        finally:
            for name, value in saved.items():
                setattr(NOTIFICATION_HELPERS, name, value)


class PluginNotificationIntegrationTests(unittest.TestCase):
    """验证插件钩子和发送流程，确保新宿主启用富文本、旧宿主自动降级。"""

    @staticmethod
    def _plugin(module):
        plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
        plugin._notify_enabled = True
        plugin._data = {}
        return plugin

    @staticmethod
    def _results():
        return [
            {"site": "观众", "status": "success", "message": "签到成功（65）",
             "login_status": "login", "ran_at": "2026-12-21 08:25:01"},
            {"site": "学校", "status": "failed", "message": "Cookie 已失效",
             "ran_at": "2026-12-21 08:25:02"},
        ]

    def test_notify_sends_rich_content_type_and_template_vars(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._plugin(module)
                calls = []

                def post_message(**kwargs):
                    calls.append(kwargs)

                plugin.post_message = post_message
                with mock.patch.object(
                    module, "resolve_plugin_link",
                    return_value="https://mp.example/#/plugins?tab=installed&id=PTSiteSignIn",
                ):
                    plugin._notify(self._results())
                self.assertEqual(len(calls), 1)
                sent = calls[0]
                self.assertEqual(sent["mtype"], "SiteMessage")
                self.assertEqual(sent["title"], "PT站点签到")
                self.assertIn("签到成功 1 ｜ 登录成功 1 ｜ 失败 1", sent["text"])
                self.assertEqual(sent["notice_type"], NOTICE_TYPE)
                self.assertIsInstance(sent["rich_content"], _NotificationContent)
                self.assertEqual(sent["rich_content"].fields[0].value, "1")
                self.assertEqual(sent["rich_content"].fields[2].value, "1")
                self.assertEqual(sent["template_vars"]["total_count"], 2)
                self.assertEqual(sent["template_vars"]["failure_groups"][0]["category"],
                                 "Cookie / Token / 登录状态异常")
                self.assertEqual(
                    sent["link"],
                    "https://mp.example/#/plugins?tab=installed&id=PTSiteSignIn",
                )

    def test_rich_send_exception_falls_back_to_plain_text_once(self):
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
                    plugin._notify(self._results())
                self.assertEqual(len(calls), 2)
                self.assertIn("rich_content", calls[0])
                self.assertIn("notice_type", calls[0])
                self.assertIn("template_vars", calls[0])
                self.assertNotIn("rich_content", calls[1])
                self.assertNotIn("notice_type", calls[1])
                self.assertNotIn("template_vars", calls[1])
                self.assertEqual(calls[0]["text"], calls[1]["text"])
                self.assertEqual(calls[0]["mtype"], calls[1]["mtype"])

    def test_legacy_post_message_receives_plain_text_only(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._plugin(module)
                calls = []

                def post_message(mtype=None, title=None, text=None):
                    calls.append({"mtype": mtype, "title": title, "text": text})

                plugin.post_message = post_message
                with mock.patch.object(module, "resolve_plugin_link", return_value=""):
                    plugin._notify(self._results())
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

    def test_notify_noop_when_disabled_or_empty(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._plugin(module)
                calls = []
                plugin.post_message = lambda **kwargs: calls.append(kwargs)
                plugin._notify_enabled = False
                plugin._notify(self._results())
                plugin._notify_enabled = True
                plugin._notify([])
                self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()