"""插件 __init__.py 的页面 / 配置逻辑回归测试。

MoviePilot 运行时不可用，这里用最小桩替换掉 app.plugins、SiteOper、apscheduler 等依赖，
只验证「详情页怎么分组、怎么统计」「设置页选项与配置回写」这些纯逻辑。
"""
from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from unittest import mock
from datetime import datetime
from pathlib import Path

ROOT = next((parent for parent in Path(__file__).resolve().parents
              if (parent / "package.json").is_file() and (parent / "plugins.v2").is_dir()),
             Path(__file__).resolve().parents[1])
PLUGIN_DIRS = (
    ROOT / "plugins.v2" / "ptsitesignin",
    ROOT / "plugins.v3" / "ptsitesignin",
)


class _Logger:
    def _noop(self, *args, **kwargs):
        pass

    info = warning = error = debug = exception = _noop


class _PluginBase:
    def __init__(self, *args, **kwargs):
        pass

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


class _Site:
    def __init__(self, site_id: int, name: str, cookie: str = "c_secure_uid=1"):
        self.id = site_id
        self.name = name
        self.cookie = cookie
        self.url = f"https://{name.lower()}.example"
        self.domain = f"{name.lower()}.example"
        self.ua = ""
        self.proxy = False
        self.rule = None
        self.apikey = None
        self.token = None
        self.note = None
        self.timeout = 30


SITES = [_Site(1, "观众"), _Site(2, "学校"), _Site(3, "红豆饭")]


class _SiteOper:
    def list_order_by_pri(self):
        return list(SITES)


def _install_stubs() -> None:
    """把 MoviePilot / apscheduler 的最小桩塞进 sys.modules。"""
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
    sdk.scheduler = sdk_scheduler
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
        "app.sdk.scheduler": sdk_scheduler,
        "apscheduler": sched, "apscheduler.schedulers": sched_bg,
        "apscheduler.schedulers.background": sched_bg_bg,
        "apscheduler.triggers": sched_trig, "apscheduler.triggers.cron": sched_trig_cron,
    })


_install_stubs()


def load_plugin(directory: Path, name: str):
    """把插件目录当包加载，让 ``from .core import ...`` 能解析。"""
    spec = importlib.util.spec_from_file_location(
        name, directory / "__init__.py", submodule_search_locations=[str(directory)])
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


PLUGINS = [load_plugin(directory, f"ptsignin_plugin_{index}")
           for index, directory in enumerate(PLUGIN_DIRS)]


def walk(node):
    """遍历页面 JSON，产出所有组件节点（text 与 props 同级，别只看 props）。"""
    if isinstance(node, dict):
        if "component" in node:
            yield node
        for child in node.get("content") or []:
            yield from walk(child)
    elif isinstance(node, list):
        for child in node:
            yield from walk(child)


def nodes(page, component):
    return [node for node in walk(page) if node.get("component") == component]


def texts(page):
    return " ".join(str(node.get("text") or "") for node in walk(page))


def table_rows(page):
    """把方框表格的行抽成 [(站点单元格文本, 状态, 结果)]。"""
    rows = []
    for node in nodes(page, "tr"):
        cells = [cell for cell in (node.get("content") or []) if cell.get("component") == "td"]
        if len(cells) != 3:
            continue
        site_cell, status_cell, result_cell = cells
        site = " ".join(str(item.get("text") or "") for item in (site_cell.get("content") or []))
        status = " ".join(str(item.get("text") or "") for item in (status_cell.get("content") or []))
        rows.append((site.strip(), status.strip(), str(result_cell.get("text") or "").strip()))
    return rows


def row_pairs(page):
    """(站点名, 状态, 结果) —— 站点单元格里的说明文字去掉，只留站点名。"""
    return [(site.split(" ")[0], status, result) for site, status, result in table_rows(page)]


def chip_labels(page):
    return [node.get("text") for node in nodes(page, "VChip")]


class RetrySchedulingTests(unittest.TestCase):
    """「保存后立即执行」和失败重试都必须真正落入调度器。"""

    @staticmethod
    def _make(module):
        plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
        plugin._run_id = 7
        plugin._retry_count = 1
        plugin._retry_delay_minutes = 1
        return plugin

    def test_immediate_run_keeps_configured_retry(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._make(module)
                with mock.patch.object(plugin, "run_sign_in") as run:
                    plugin._run_once_task()
                run.assert_called_once_with()

    def test_immediate_scheduler_rejection_uses_local_timer(self):
        class FakeTimer:
            instances = []

            def __init__(self, delay, func):
                self.delay = delay
                self.func = func
                self.daemon = False
                self.started = False
                self.__class__.instances.append(self)

            def start(self):
                self.started = True

        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._make(module)
                host = types.SimpleNamespace(add_plugin_once_job=lambda *args, **kwargs: False)
                with mock.patch.object(module, "scheduler_sdk", host), \
                        mock.patch.object(module, "Timer", FakeTimer):
                    plugin._start_run_once()
                timer = FakeTimer.instances[-1]
                self.assertEqual(timer.delay, 3)
                self.assertTrue(timer.started)
                self.assertIs(plugin._run_once_timer, timer)

    def test_service_id_follows_instance_class(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._make(module)
                plugin._enabled = True
                plugin._cron = "25 8 * * *"
                service = plugin.get_service()[0]
                self.assertEqual(service["id"], f"{module.PTSiteSignIn.__name__}.Run")

    def test_stop_service_cancels_local_and_host_jobs(self):
        class FakeTimer:
            def __init__(self):
                self.cancelled = False

            def cancel(self):
                self.cancelled = True

        class FakeEvent:
            def __init__(self):
                self.set_called = False

            def set(self):
                self.set_called = True

        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._make(module)
                plugin._enabled = True
                plugin._stop_event = FakeEvent()
                plugin._retry_timer = FakeTimer()
                plugin._run_once_timer = FakeTimer()
                removed = []
                host = types.SimpleNamespace(
                    remove_plugin_once_job=lambda plugin_id, job_id:
                    removed.append((plugin_id, job_id)))
                with mock.patch.object(module, "scheduler_sdk", host):
                    plugin.stop_service()
                self.assertFalse(plugin._enabled)
                self.assertTrue(plugin._stop_event.set_called)
                self.assertTrue(plugin._retry_timer is None)
                self.assertTrue(plugin._run_once_timer is None)
                self.assertEqual(
                    [job for _plugin_id, job in removed],
                    ["signin_once", "retry_1", "retry_2", "retry_3", "retry_4", "retry_5"])
    def test_retry_uses_host_kwargs_and_timer_when_rejected(self):
        class FakeTimer:
            instances = []

            def __init__(self, delay, func, args=()):
                self.delay = delay
                self.func = func
                self.args = args
                self.daemon = False
                self.started = False
                self.__class__.instances.append(self)

            def start(self):
                self.started = True

        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._make(module)
                calls = []

                def add_once(*args, **kwargs):
                    calls.append((args, kwargs))
                    return False

                host = types.SimpleNamespace(add_plugin_once_job=add_once)
                with mock.patch.object(module, "scheduler_sdk", host), \
                        mock.patch.object(module, "Timer", FakeTimer):
                    plugin._schedule_retry(1, 7, [], {}, None, set(), {})
                self.assertEqual(len(calls), 1)
                args, kwargs = calls[0]
                self.assertEqual(args[0], module.PTSiteSignIn.__name__)
                self.assertIn("func_kwargs", kwargs)
                self.assertNotIn("kwargs", kwargs)
                timer = FakeTimer.instances[-1]
                self.assertEqual(timer.delay, 60)
                self.assertTrue(timer.started)

class PagePluginTests(unittest.TestCase):
    """详情页渲染逻辑。"""

    @staticmethod
    def _today(hhmmss: str = "08:30:00") -> str:
        """今天的时间戳，页面按日期取当天记录，写死日期会随日期变化失效。"""
        return datetime.now().strftime("%Y-%m-%d") + " " + hhmmss
    def setUp(self):
        self.plugin_module = PLUGINS[0]
        self.plugin = self._make({})

    def _make(self, data, **attrs):
        plugin = self.plugin_module.PTSiteSignIn.__new__(self.plugin_module.PTSiteSignIn)
        plugin._data = data
        plugin._site_ids = [1, 2]
        plugin._login_site_ids = [2, 3]
        plugin._all_sites = False
        plugin._all_login_sites = False
        for key, value in attrs.items():
            setattr(plugin, key, value)
        return plugin

    def _page(self, latest, history=None):
        data = {"latest": latest}
        if history:
            data["history_index"] = ["history_20261016"]
            data["history_20261016"] = history
        plugin = self._make(data)
        original = plugin.get_data
        plugin.get_data = lambda key: data.get(key)          # type: ignore[method-assign]
        try:
            return plugin.get_page(), plugin
        finally:
            plugin.get_data = original                        # type: ignore[method-assign]

    def test_run_batch_separates_http_and_browser_work(self):
        rules = {
            "http.example": {"engine": "http", "path": "/attendance.php"},
            "browser.example": {
                "engine": "browserless", "mode": "open_page",
                "path": "/attendance.php", "submit_selector": "button",
            },
        }
        infos = [
            {"id": index, "name": f"HTTP{index}", "url": f"https://http.example/{index}", "cookie": "c=1"}
            for index in range(1, 6)
        ] + [
            {"id": index, "name": f"浏览器{index}", "url": f"https://browser.example/{index}", "cookie": "c=1"}
            for index in range(6, 9)
        ]
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
                plugin._concurrency = 8
                calls = []

                def fake_batch(group, rules_arg, signer, run_id, allowed, workers):
                    calls.append(([int(item["id"]) for item in group], workers))
                    return [{"site_id": str(item["id"]), "state_key": item["url"],
                             "status": "success"} for item in group]

                plugin._run_site_batch = fake_batch
                results = plugin._run_batch(infos, rules, None)
                self.assertEqual([int(item["site_id"]) for item in results],
                                 list(range(1, 9)))
                call_map = {tuple(ids): workers for ids, workers in calls}
                self.assertEqual(call_map[(1, 2, 3, 4, 5)], 5)
                self.assertEqual(call_map[(6, 7, 8)], 2)

    def test_site_request_ua_resolution(self):
        global_ua = "Mozilla/5.0 GlobalUA"
        default_ua = "MoviePilot/DefaultUA"
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                cls = module.PTSiteSignIn
                with mock.patch.object(cls, "_ua_settings",
                                       return_value=(global_ua, default_ua)):
                    self.assertEqual(cls._site_request_ua({"ua": "SiteUA/1.0"}),
                                     "SiteUA/1.0")
                    self.assertEqual(cls._site_request_ua({"ua": ""}), global_ua)
                    self.assertEqual(cls._site_request_ua({"ua": default_ua}), global_ua)
                    site = {"name": "示例", "ua": ""}
                    resolved = cls._with_site_ua(site)
                    self.assertEqual(resolved["ua"], global_ua)
                    self.assertEqual(site["ua"], "")
                with mock.patch.object(cls, "_ua_settings",
                                       return_value=("", default_ua)):
                    self.assertEqual(cls._site_request_ua({"ua": ""}), default_ua)

    def test_signin_logs_start_and_success(self):
        site = {"id": 1, "name": "日志站", "url": "https://logging.example/",
                "cookie": "c=1"}
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
                plugin._timeout = 5
                plugin._read_activity = False
                messages = []
                with mock.patch.object(module.logger, "info", side_effect=messages.append), \
                        mock.patch.object(module, "run_site_module", return_value=None), \
                        mock.patch.object(module, "http_sign_auto",
                                          return_value=module.SignResult(
                                              "success", "签到成功（获得 20 魔力值）")), \
                        mock.patch.object(plugin, "_proxies_for", return_value=None):
                    row = plugin._sign_one(site, {}, None, run_id=None,
                                           allowed_site_ids=None)
                self.assertEqual(row["status"], "success")
                self.assertTrue(any("开始处理 日志站（http）" in item for item in messages))
                self.assertTrue(any("日志站 签到成功（http）" in item for item in messages))

    def test_finish_logs_successful_site_names(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
                messages = []
                results = [
                    {"site": "站点A", "status": "success", "message": "签到成功"},
                    {"site": "站点B", "status": "already", "message": "今日已签到"},
                    {"site": "站点C", "status": "login", "message": "登录成功"},
                    {"site": "站点D", "status": "failed", "message": "失败"},
                ]
                with mock.patch.object(module.logger, "info", side_effect=messages.append), \
                        mock.patch.object(plugin, "_save_results", side_effect=lambda value: value), \
                        mock.patch.object(plugin, "_notify", return_value=None):
                    plugin._finish(results)
                self.assertTrue(any("签到成功站点：站点A" in item for item in messages))
                self.assertTrue(any("今日已签到站点：站点B" in item for item in messages))
                self.assertTrue(any("登录成功站点：站点C" in item for item in messages))

    def test_failed_non_dual_site_does_not_read_activity(self):
        info = {"id": 1, "name": "失败站点", "url": "https://failure.example",
                "cookie": "c=1"}
        rules = {"failure.example": {"engine": "http", "path": "/attendance.php"}}
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
                plugin._concurrency = 1
                plugin._timeout = 5
                plugin._read_activity = True
                plugin._site_rules = ""
                plugin._run_id = 1
                plugin._stop_event = None
                with mock.patch.object(module, "run_site_module", return_value=None),                         mock.patch.object(module, "http_sign_auto",
                                          return_value=module.SignResult("failed", "签到失败")),                         mock.patch.object(plugin, "_read_site_activity",
                                          side_effect=AssertionError("失败站点不应读取最近动向")) as activity:
                    row = plugin._sign_one(info, rules, None, run_id=1)
                self.assertEqual(row["status"], "failed")
                activity.assert_not_called()

    def test_clear_today_is_one_shot_and_removes_today_records(self):
        today = self._today("08:30:00")
        old = "2026-10-01 08:00:00"
        key = "history_" + datetime.now().strftime("%Y%m%d")
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
                data = {
                    "latest": [
                        {"site": "观众", "status": "success", "ran_at": today},
                        {"site": "学校", "status": "success", "ran_at": old},
                    ],
                    "history_index": [key, "history_20261001"],
                    key: [{"site": "观众", "status": "success", "ran_at": today}],
                }
                saved = []
                plugin.get_data = lambda name, source=data: source.get(name)
                plugin.save_data = lambda name, value, source=data: source.__setitem__(name, value)
                plugin.del_data = lambda name, source=data: source.pop(name, None)
                plugin.update_config = lambda config, target=saved: target.append(config)

                plugin.init_plugin({"enabled": True, "clear_today": True, "run_once": False})

                self.assertFalse(plugin._clear_today)
                self.assertTrue(saved)
                self.assertFalse(saved[-1]["clear_today"])
                self.assertNotIn(key, data)
                self.assertNotIn(key, data["history_index"])
                self.assertEqual([row["site"] for row in data["latest"]], ["学校"])

    def test_run_once_still_schedules_after_one_shot_config_save(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
                data = {}
                saved = []
                started = []
                plugin.get_data = lambda name, source=data: source.get(name)
                plugin.save_data = lambda name, value, source=data: source.__setitem__(name, value)
                plugin.del_data = lambda name, source=data: source.pop(name, None)
                plugin.update_config = lambda config, target=saved: target.append(config)
                plugin._start_run_once = lambda: started.append(True)

                plugin.init_plugin({"enabled": True, "clear_today": False, "run_once": True})

                self.assertFalse(plugin._run_once)
                self.assertTrue(saved)
                self.assertFalse(saved[-1]["run_once"])
                self.assertEqual(started, [True])

    def test_get_page_renders_boxed_tables(self):
        latest = [
            {"site": "观众", "status": "success", "message": "签到成功（获得 20 粒爆米花）",
             "engine": "browserless", "ran_at": self._today("08:30:00"), "login": "",
             "activity": ""},
            {"site": "学校", "status": "login", "message": "成功（已换用新 Cookie）",
             "engine": "http", "ran_at": self._today("08:30:00"), "login": "",
             "activity": "2026-10-17 07:12:03 ( < 1分前 )"},
        ]
        page, _ = self._page(latest, history=latest)
        # 两块各一张表，表头固定为「站点 / 状态 / 结果」
        self.assertEqual([node.get("text") for node in nodes(page, "th")],
                         ["站点", "状态", "结果"] * 2)
        wrappers = [node for node in nodes(page, "div")
                    if "ptsignin-table-wrap" in str(node.get("props", {}).get("class"))]
        self.assertEqual(len(wrappers), 2)               # 每块都用一个方框包起来
        tables = [node.get("props") or {} for node in nodes(page, "VTable")]
        self.assertEqual(len(tables), 2)
        for props in tables:
            self.assertEqual(props.get("class"), "ptsignin-table")   # 两张表共用固定列宽
        pairs = row_pairs(page)
        self.assertIn(("观众", "签到成功", "获得 20 粒爆米花"), pairs)
        self.assertIn(("学校", "登录成功", "2026-10-17 07:12:03 ( < 1分前 )"), pairs)
        self.assertIn(("学校", "未记录", "—"), pairs)      # 纯登录站点不进签到状态
        self.assertIn(("红豆饭", "未记录", "—"), pairs)    # 今天没记录 → 未记录

    def test_app_native_renderer_fixed_grid_and_table(self):
        """App 原生渲染器识别固定列数；手机端 2 列摘要，表格可横向拖动。"""
        style = self.plugin_module.PAGE_STYLE
        self.assertIn("grid-template-columns: repeat(4, minmax(0, 1fr));", style)
        self.assertIn("grid-template-columns: repeat(2, minmax(0, 1fr));", style)
        self.assertIn("@media (max-width: 720px)", style)
        self.assertNotIn("auto-fit", style)
        self.assertNotIn("display: none", style)
        self.assertIn(".ptsignin-table { min-width: 560px; }", style)
        self.assertIn(".ptsignin-table-wrap {", style)
        self.assertIn(".ptsignin-table table { width: 100%; min-width: 0; table-layout: fixed; }", style)
        self.assertIn(".ptsignin-status-cell { white-space: nowrap; }", style)
        self.assertIn("align-items: start;", style)
        self.assertIn("block-size: auto;", style)
        self.assertIn("height: auto;", style)
        self.assertIn("overflow-x: hidden;", style)

    def test_app_native_renderer_cards_and_form_safe_area(self):
        """详情页使用 App 原生卡片与固定网格；配置表单继续避让底部安全区。"""
        today = self._today("08:00:00")
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                self.assertNotIn("html[data-native", module.PAGE_STYLE)
                self.assertIn("grid-template-columns: repeat(2, minmax(0, 1fr));",
                              module.PAGE_STYLE)

                plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
                plugin._data = {"latest": [{
                    "site": "观众", "status": "success", "message": "签到成功",
                    "bonus": "获得 20", "ran_at": today,
                }]}
                plugin._site_ids = [1]
                plugin._login_site_ids = []
                plugin._all_sites = False
                plugin._all_login_sites = False
                plugin.get_data = lambda key: plugin._data.get(key)
                page = plugin.get_page()
                rendered = str(page)
                self.assertIn("ptsignin-stats", rendered)
                self.assertIn("app-card-shell app-card-colorful", rendered)
                self.assertIn("--app-card-accent-rgb: var(--v-theme-success)", rendered)
                self.assertIn("height:auto;block-size:auto;", rendered)
                self.assertIn("ptsignin-stat-head", rendered)
                self.assertIn("ptsignin-stat-meta", rendered)
                self.assertEqual(rendered.count("app-card-shell app-card-colorful"), 4)
                self.assertIn("VTable", rendered)
                self.assertNotIn("ptsignin-summary-line", rendered)
                self.assertNotIn("ptsignin-list", rendered)

                form, _ = plugin.get_form()
                forms = nodes(form, "VForm")
                self.assertEqual(len(forms), 1)
                props = forms[0]["props"]
                self.assertEqual(props.get("class"), "ptsignin-form")
                self.assertIn("var(--native-bottom", props["style"]["paddingBottom"])

    def test_signin_result_prefers_bonus_field(self):
        latest = [{"site": "观众", "status": "success", "message": "签到成功（65,）",
                   "bonus": "获得 65", "ran_at": self._today("03:20:02"), "engine": "http"}]
        page, _ = self._page(latest, history=latest)
        self.assertIn(("观众", "签到成功", "获得 65"), row_pairs(page))

    def test_signin_result_uses_stored_bonus_when_message_has_no_bonus(self):
        latest = [{"site": "观众", "status": "success", "message": "签到成功",
                   "bonus": "获得 65 魔力值", "ran_at": self._today("03:20:02"),
                   "engine": "http"}]
        page, _ = self._page(latest, history=latest)
        self.assertIn(("观众", "签到成功", "获得 65 魔力值"), row_pairs(page))

    def test_signin_result_repairs_legacy_bonus_with_trailing_note(self):
        # 历史记录里 bonus 被错误解析成第二个括号，展示时从完整 message 重新计算。
        latest = [
            {"site": "观众", "status": "success",
             "message": "签到成功（获得 65 魔力值）（已自动改用 Browserless 通过Cloudflare 验证）",
             "bonus": "已自动改用 Browserless 通过Cloudflare 验证",
             "ran_at": self._today("03:20:02"), "engine": "browserless"},
            {"site": "学校", "status": "success",
             "message": "签到成功（获得 20 粒爆米花）（/index.php?action=addbonus）",
             "bonus": "/index.php?action=addbonus",
             "ran_at": self._today("03:20:03"), "engine": "http"},
        ]
        page, _ = self._page(latest, history=latest)
        pairs = row_pairs(page)
        self.assertIn(("观众", "签到成功", "获得 65 魔力值"), pairs)
        self.assertIn(("学校", "签到成功", "获得 20 粒爆米花"), pairs)

    def test_dual_site_shows_in_both_tables(self):
        latest = [{"site": "观众", "status": "already", "ran_at": self._today("03:11:49"),
                   "message": "今日已经签到（获得 20 粒爆米花）", "bonus": "获得 20 粒爆米花",
                   "login": "复用站点管理 Cookie", "activity": "2026-10-17 03:11:47",
                   "dual": True, "login_status": "login"}]
        page, _ = self._page(latest, history=latest)
        pairs = row_pairs(page)
        self.assertIn(("观众", "今日已签到", "获得 20 粒爆米花"), pairs)   # 签到那块的「结果」
        self.assertIn(("观众", "登录成功", "2026-10-17 03:11:47"), pairs)  # 登录那块的「结果」= 最近动向

    def test_dual_login_failure_marks_login_section(self):
        latest = [{"site": "观众", "status": "success", "message": "签到成功", "bonus": "获得 6",
                   "ran_at": self._today("08:30:00"), "login": "失败：账号或密码错误",
                   "dual": True, "login_status": "login_failed"}]
        page, _ = self._page(latest, history=latest)
        pairs = row_pairs(page)
        self.assertIn(("观众", "登录失败", "失败：账号或密码错误"), pairs)
        self.assertIn(("观众", "签到成功", "获得 6"), pairs)

    def test_summary_counts_without_bottom_alert(self):
        latest = [{"site": "观众", "status": "success", "message": "签到成功",
                   "ran_at": self._today()},
                  {"site": "学校", "status": "failed",
                   "message": "签到后二次核验未显示签到成功状态",
                   "ran_at": self._today()}]
        page, _ = self._page(latest)
        # 顶部是 4 张摘要卡：标签、数值、补充统计分层渲染
        numbers = [node.get("text") for node in nodes(page, "div")
                   if "ptsignin-stat-num" in str(node.get("props", {}).get("class"))]
        labels = [node.get("text") for node in walk(page)
                  if node.get("component") in {"div", "span"}
                  and "ptsignin-stat-label" in str(node.get("props", {}).get("class"))]
        metas = [node.get("text") for node in nodes(page, "div")
                 if "ptsignin-stat-meta" in str(node.get("props", {}).get("class"))]
        self.assertEqual(numbers, ["1/2", "1", "0/2", "30天"])
        self.assertEqual(labels, ["今日签到", "签到未完成", "今日登录", "历史范围"])
        self.assertEqual(metas, [
            "失败 0 · 未确认 1 · 未记录 0",
            "失败 0 · 未确认 1",
            "异常 0 · 未记录 2",
            "记录保留最近 30 天",
        ])
        alerts = [node.get("text") for node in nodes(page, "VAlert")
                  if "本轮没有记录的站点" in str(node.get("text"))]
        self.assertEqual(alerts, [])

    def test_summary_counts_login_and_dual_records(self):
        latest = [
            {"site": "观众", "status": "success", "message": "签到成功",
             "ran_at": self._today(), "dual": True, "login_status": "login"},
            {"site": "学校", "status": "login_failed", "message": "登录失败",
             "ran_at": self._today()},
            {"site": "红豆饭", "status": "login", "message": "登录成功",
             "ran_at": self._today()},
        ]
        page, _ = self._page(latest)
        numbers = [node.get("text") for node in nodes(page, "div")
                   if "ptsignin-stat-num" in str(node.get("props", {}).get("class"))]
        metas = [node.get("text") for node in nodes(page, "div")
                 if "ptsignin-stat-meta" in str(node.get("props", {}).get("class"))]
        self.assertEqual(numbers, ["1/2", "0", "2/3", "30天"])
        self.assertEqual(metas, [
            "失败 0 · 未确认 0 · 未记录 1",
            "失败 0 · 未确认 0",
            "异常 1 · 未记录 0",
            "记录保留最近 30 天",
        ])

    def test_empty_state(self):
        page, _ = self._page([])
        self.assertEqual(len(page), 1)
        self.assertEqual(page[0]["component"], "VAlert")

    def test_site_rows_do_not_repeat_record_counts(self):
        history = [{"site": "观众", "status": "success", "ran_at": f"2026-10-{day:02d} 08:00:00"}
                   for day in range(1, 13)]
        page, _ = self._page([history[-1]], history=history)
        captions = [node for node in nodes(page, "div")
                    if "ptsignin-caption" in str(node.get("props", {}).get("class"))]
        self.assertEqual(captions, [])
        self.assertNotIn("共 12 条记录", texts(page))

    def test_unselected_sites_from_history_are_not_rendered(self):
        history = [
            {"site": "观众", "status": "success", "message": "签到成功",
             "ran_at": self._today("08:00:00")},
            {"site": "馒头", "status": "failed", "message": "签到失败",
             "ran_at": "2026-10-16 08:00:00"},
            {"site": "MiKan", "status": "already", "message": "今日已签到",
             "ran_at": "2026-10-15 08:00:00"},
        ]
        data = {"latest": history, "history_index": ["history_20261016"],
                "history_20261016": history}
        plugin = self._make(data, _site_ids=[1], _login_site_ids=[])
        plugin.get_data = lambda key: data.get(key)               # type: ignore[method-assign]
        page = plugin.get_page()
        self.assertEqual(row_pairs(page), [("观众", "签到成功", "签到成功")])
        self.assertNotIn("馒头", texts(page))
        self.assertNotIn("MiKan", texts(page))
        numbers = [node.get("text") for node in nodes(page, "div")
                   if "ptsignin-stat-num" in str(node.get("props", {}).get("class"))]
        self.assertEqual(numbers, ["1/1", "0", "0/0", "30天"])

    def test_fallback_uses_discovered_signin_entry(self):
        # 撞盾时先按首页「每日签到」表单修正签到入口，再交给浏览器（别让浏览器开 404 的地址）
        plugin = self._make({})
        plugin._timeout = 5
        plugin._proxy_host = lambda: ""
        home = ('<html><body><form method="post" action="/signin.php">'
                '<input type="submit" name="signin" value="每日签到"></form></body></html>')
        self.plugin_module.fetch_page = lambda *a, **k: home
        captured = {}

        class _Signer:
            def sign(self, info, rule):
                captured["rule"] = dict(rule)
                return plugin_module.SignResult("success", "签到成功")

        plugin_module = self.plugin_module
        outcome, engine = plugin._maybe_fallback(
            {"url": "https://pt.example/", "cookie": "c=1"},
            {"engine": "http", "path": "/attendance.php", "auto_fallback": True},
            plugin_module.SignResult("failed", "站点返回 Cloudflare 验证页", challenge="cloudflare"),
            _Signer())
        self.assertEqual(engine, "browserless")
        self.assertEqual(captured["rule"]["path"], "/signin.php")
        self.assertEqual(outcome.status, "success")

    def test_hddolby_uses_local_browser_before_browserless(self):
        # 高清杜比 HTTP 拿不到明确结果时，先用同 IP 的本机 Playwright 点签到按钮。
        plugin = self._make({})
        plugin._timeout = 5
        plugin._proxies_for = lambda info: None  # type: ignore[method-assign]
        rule = self.plugin_module.resolve_rule(
            {"url": "https://www.uhddolby.com/", "cookie": "c=1"}, {})

        class _Signer:
            def __init__(self):
                self.calls = 0

            def sign(self, info, fallback_rule):
                self.calls += 1
                return self.plugin_module.SignResult("success", "Browserless 不应执行")

        signer = _Signer()
        with mock.patch.object(
                self.plugin_module, "playwright_sign",
                return_value=self.plugin_module.SignResult("success", "本机点击签到成功")):
            outcome, engine = plugin._maybe_fallback(
                {"name": "高清杜比", "url": "https://www.uhddolby.com/", "cookie": "c=1"},
                rule,
                self.plugin_module.SignResult(
                    "failed", "未匹配到签到成功标志；标题「UHDDolby :: 签到」",
                    missing_path=False),
                signer)
        self.assertEqual(outcome.status, "success")
        self.assertEqual(engine, "playwright")
        self.assertIn("本机 Playwright", outcome.message)
        self.assertEqual(signer.calls, 0)

    def test_activity_entities_decoded_on_display(self):
        # 修复前存进历史的记录里是 `&lt;`，显示时要解码（不用等下一轮重抓）
        latest = [{"site": "观众", "status": "already", "ran_at": self._today("03:52:21"),
                   "message": "今日已经签到（获得 20 粒爆米花）", "bonus": "获得 20 粒爆米花",
                   "login": "复用站点管理 Cookie",
                   "activity": "2026-10-17 03:52:21 ( &lt; 1分前 )",
                   "dual": True, "login_status": "login"}]
        page, _ = self._page(latest, history=latest)
        pairs = row_pairs(page)
        self.assertIn(("观众", "登录成功", "2026-10-17 03:52:21 ( < 1分前 )"), pairs)
        self.assertNotIn("&lt;", str(page))

    def test_should_fallback_rules(self):
        plugin = self._make({})
        failed = self.plugin_module.SignResult
        # 撞盾 → 回退
        self.assertTrue(plugin._should_fallback(
            {"auto_fallback": True}, failed("failed", "验证页", challenge="cloudflare")))
        # 拿到页面但没匹配到成功标志 → 未写规则的站点也回退一次
        self.assertTrue(plugin._should_fallback(
            {"auto_fallback": True}, failed("failed", "未匹配到签到成功标志；正文「…」")))
        # 404（找不到入口）/ Cookie 失效 / 显式写了 engine 的站点 → 不回退
        self.assertFalse(plugin._should_fallback(
            {"auto_fallback": True},
            failed("failed", "没找到可用的签到入口（HTTP 404）", missing_path=True)))
        self.assertFalse(plugin._should_fallback(
            {"auto_fallback": True}, failed("failed", "Cookie 无效或已过期")))
        self.assertFalse(plugin._should_fallback(
            {"auto_fallback": False}, failed("failed", "未匹配到签到成功标志")))

    def test_notify_switch_and_message(self):
        plugin = self._make({}, _notify_enabled=True)
        sent = []
        plugin.post_message = lambda **kwargs: sent.append(kwargs)
        results = [
            {"site": "观众", "status": "success", "message": "签到成功（获得 20 粒爆米花）",
             "login": "成功（已换用新 Cookie）", "dual": True, "login_status": "login"},
            {"site": "红豆饭", "status": "failed", "message": "Cookie 无效或已过期"},
        ]
        plugin._notify(results)
        self.assertEqual(len(sent), 1)
        text = sent[0]["text"]
        self.assertTrue(text.startswith("签到成功 1 ｜ 登录成功 1 ｜ 失败 1"))
        self.assertIn("失败：", text)
        self.assertIn("· Cookie / Token / 登录状态异常：红豆饭", text)
        self.assertNotIn("观众", text)                    # 成功站点不逐条罗列
        plugin._notify_enabled = False                    # 关掉开关 → 不发送
        plugin._notify(results)
        self.assertEqual(len(sent), 1)
        plugin._notify_enabled = True                     # 全部成功 → 只有一行
        plugin._notify([{"site": "PT时间", "status": "already", "message": "今日已签到"}])
        self.assertTrue(sent[-1]["text"].startswith("签到成功 1 ｜ 登录成功 0 ｜ 失败 0"))

    def test_notify_groups_failure_reasons_by_semantics(self):
        plugin = self._make({}, _notify_enabled=True)
        sent = []
        plugin.post_message = lambda **kwargs: sent.append(kwargs)
        plugin._notify([
            {"site": "站点A", "status": "failed", "message": "Cookie 无效或已过期"},
            {"site": "站点B", "status": "failed", "message": "Cloudflare 验证失败"},
            {"site": "站点C", "status": "failed", "message": "验证码错误"},
            {"site": "站点D", "status": "failed", "message": "请求超时"},
            {"site": "站点E", "status": "failed", "message": "HTTP 503"},
        ])
        text = sent[-1]["text"]
        self.assertIn("· Cookie / Token / 登录状态异常：站点A", text)
        self.assertIn("· Cloudflare / WAF 防护验证失败：站点B", text)
        self.assertIn("· 验证码获取或校验失败：站点C", text)
        self.assertIn("· 网络请求超时：站点D", text)
        self.assertIn("· 站点服务异常（HTTP 5xx）：站点E", text)

    def test_notify_limits_sites_per_failure_category(self):
        plugin = self._make({}, _notify_enabled=True)
        sent = []
        plugin.post_message = lambda **kwargs: sent.append(kwargs)
        plugin._notify([
            {"site": f"站点{i}", "status": "failed", "message": "Cookie 无效或已过期"}
            for i in range(1, 9)
        ])
        text = sent[-1]["text"]
        self.assertIn("站点1、站点2、站点3、站点4、站点5、站点6", text)
        self.assertNotIn("站点7", text)
        self.assertIn("等 8 个站点", text)

    def test_csrf_failure_is_page_parse_not_login_credential(self):
        plugin = self._make({})
        self.assertEqual(
            plugin._failure_category({"message": "Cola 会话没有 CSRF token"}),
            "站点页面或接口解析异常",
        )

    def test_notify_counts_login_only_sites(self):
        # 只勾在「登录站点」里的站点：签到成功记 0，登录成功记 1；双选站点两边各记一次
        plugin = self._make({}, _notify_enabled=True)
        sent = []
        plugin.post_message = lambda **kwargs: sent.append(kwargs)
        plugin._notify([{"site": "皇后", "status": "login", "message": "成功（已换用新 Cookie）"}])
        self.assertTrue(sent[-1]["text"].startswith("签到成功 0 ｜ 登录成功 1 ｜ 失败 0"))
        plugin._notify([{"site": "观众", "status": "already", "message": "今日已签到",
                         "dual": True, "login_status": "login"}])
        self.assertTrue(sent[-1]["text"].startswith("签到成功 1 ｜ 登录成功 1 ｜ 失败 0"))

    def test_notify_switch_backward_compatible(self):
        parse = self.plugin_module.PTSiteSignIn._parse_notify_switch
        self.assertFalse(parse({"notify": False}))
        self.assertTrue(parse({"notify": True}))
        self.assertFalse(parse({"notify_mode": "off"}))    # 1.3.x 的三档配置
        self.assertTrue(parse({"notify_mode": "failed"}))
        self.assertTrue(parse({}))

    def test_proxy_follows_site_switch(self):
        # 代理不再由插件开关控制，直接跟随「站点管理 → 使用代理访问」
        plugin = self._make({})
        plugin._proxy_host = lambda: ""
        logs = []
        self.plugin_module.logger.warning = lambda *a, **k: logs.append(str(a[0]))
        self.assertIsNone(plugin._proxies_for({"proxy": False}))     # 站点没勾 → 直连
        self.assertIsNone(plugin._proxies_for({}))                   # 记录里没有该字段 → 直连
        self.assertIsNone(plugin._proxies_for({"proxy": True}))      # 勾了但没配全局代理 → 直连 + 写日志
        self.assertTrue(any("直连" in item for item in logs), logs)
        plugin._proxy_host = lambda: "http://user:pw@127.0.0.1:7890"
        proxies = plugin._proxies_for({"proxy": True})
        self.assertEqual(proxies["http"], "http://user:pw@127.0.0.1:7890")
        self.assertEqual(proxies["https"], "http://user:pw@127.0.0.1:7890")
        self.assertEqual(self.plugin_module.mask_proxy("http://user:pw@127.0.0.1:7890"),
                         "http://***@127.0.0.1:7890")

    def test_skip_already_signed_sites_by_default(self):
        # 今天已签到成功的站点一律不再跑（Cron 与手动「保存后立即执行一次」同样规则）
        stamp = datetime.now().strftime("%Y-%m-%d")
        key = "history_" + datetime.now().strftime("%Y%m%d")
        data = {key: [{"site": "观众", "status": "already", "ran_at": f"{stamp} 09:00:00"},
                      {"site": "红豆饭", "status": "failed", "ran_at": f"{stamp} 09:00:00"}]}
        plugin = self._make(data)
        plugin.get_data = lambda key_: data.get(key_)
        keep, skipped = plugin._sites_to_run(
            [{"name": "观众"}, {"name": "红豆饭"}, {"name": "学校"}])
        self.assertEqual([item["name"] for item in keep], ["红豆饭", "学校"])   # 失败/未跑照常跑
        self.assertEqual([row["site"] for row in skipped], ["观众"])

    def test_clear_today_cache_removes_today_records(self):
        stamp = datetime.now().strftime("%Y-%m-%d")
        key = "history_" + datetime.now().strftime("%Y%m%d")
        data = {
            "latest": [{"site": "观众", "ran_at": f"{stamp} 09:00:00"},
                       {"site": "红豆饭", "ran_at": "2026-10-16 09:00:00"}],
            key: [{"site": "观众", "ran_at": f"{stamp} 09:00:00"}],
            "history_index": [key, "history_20261016"],
        }
        saved = {}
        plugin = self._make(data)
        plugin.get_data = lambda key_: data.get(key_)
        plugin.save_data = lambda key_, value: saved.__setitem__(key_, value)
        plugin._delete_data = lambda key_: saved.__setitem__(key_, None)
        plugin._clear_today_cache()
        self.assertEqual([row["site"] for row in saved["latest"]], ["红豆饭"])
        self.assertIsNone(saved[key])                        # 今天的记录已经删掉
        self.assertEqual(saved["history_index"], ["history_20261016"])

    def test_proxy_host_falls_back_to_env(self):
        import os
        from unittest import mock

        plugin = self._make({})
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://env.example:8080"}, clear=True):
            self.assertEqual(plugin._proxy_host(), "http://env.example:8080")

    def test_parse_site_ids_handles_all_sentinel(self):
        parse = self.plugin_module.PTSiteSignIn._parse_site_ids
        self.assertEqual(parse(["all", 3, "5"]), ([3, 5], True))
        self.assertEqual(parse([1, "2"]), ([1, 2], False))
        self.assertEqual(parse(None), ([], False))
        self.assertEqual(parse("all"), ([], True))

    def test_config_round_trip_keeps_all_sentinel(self):
        plugin = self._make({}, _all_sites=True, _all_login_sites=False)
        config = plugin._config()
        self.assertEqual(config["site_ids"], [1, 2, "all"])
        self.assertEqual(config["login_site_ids"], [2, 3])

    def test_hdarea_key_only_site_uses_module_and_never_falls_back(self):
        plugin = self._make({})
        plugin._run_id = 1
        plugin._timeout = 30
        plugin._read_activity = False
        plugin._proxies_for = lambda info: None
        module = self.plugin_module
        info = {"id": 88, "name": "高清视界", "url": "https://hdarea.club/",
                "apikey": "key", "cookie": "old"}

        with mock.patch.object(module, "run_site_module",
                               return_value=module.SignResult("success", "签到成功")),                 mock.patch.object(plugin, "_sign_with_engine") as fallback:
            row = plugin._sign_one(info, {}, None, run_id=1)
        self.assertEqual(row["status"], "success", row.get("message"))
        fallback.assert_not_called()

        with mock.patch.object(module, "run_site_module",
                               return_value=module.SignResult("failed", "API Key 已过期")),                 mock.patch.object(plugin, "_sign_with_engine") as fallback:
            row = plugin._sign_one(info, {}, None, run_id=1)
        self.assertEqual(row["status"], "failed", row.get("message"))
        self.assertIn("API Key", row["message"])
        fallback.assert_not_called()

    def test_playwright_activity_uses_site_credentials(self):
        plugin = self._make({})
        plugin._timeout = 30
        plugin._proxies_for = lambda info: None
        captured = {}

        class Outcome:
            status = "success"
            last_seen = "2026-11-12 19:14:46"
            snippet = ""
            source = "https://signin.example.test/userdetails/25674"
            message = ""

        def fake_activity(info, rule, **kwargs):
            captured.update(info)
            captured["rule"] = rule
            return Outcome()

        info = {"id": 99, "name": "示例站点", "url": "https://signin.example.test/",
                "username": "demo-user", "password": "demo-pass"}
        rule = {"activity_engine": "playwright", "activity_path": "/userdetails"}
        with mock.patch.object(self.plugin_module, "playwright_read_activity",
                               side_effect=fake_activity):
            activity, source = plugin._read_site_activity(info, rule)
        self.assertEqual(activity, "2026-11-12 19:14:46")
        self.assertIn("/userdetails/25674", source)
        self.assertEqual(captured.get("username"), "demo-user")
        self.assertEqual(captured.get("password"), "demo-pass")

    def test_read_activity_is_always_enabled(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
                plugin.stop_service = lambda: None
                plugin.init_plugin({"enabled": False, "read_activity": False})
                self.assertTrue(plugin._read_activity)
                self.assertNotIn("read_activity", plugin._config())

    def test_get_form_layout_and_all_option(self):
        plugin = self._make({})
        form, config = plugin.get_form()
        # 表单按基础、执行、站点、浏览器验证和高级规则分区
        switches = [node.get("props") or {} for node in nodes(form, "VSwitch")]
        models = {props.get("model") for props in switches}
        for expected in ("enabled", "notify", "run_once", "clear_today"):
            self.assertIn(expected, models)
        self.assertNotIn("read_activity", models)          # 最近动向默认读取，不再给开关
        self.assertNotIn("skip_signed_today", models)      # 跳过今天已签到是默认行为，不给开关
        self.assertNotIn("fallback_browserless", models)   # 自动回退恒为开启，不再给开关
        self.assertNotIn("proxy", models)      # 代理改成跟随站点管理里的「使用代理访问」
        section_titles = [node.get("text") for node in nodes(form, "VChip")]
        self.assertEqual(section_titles, ["执行", "站点", "浏览器验证", "高级"])
        select_models = {node.get("props", {}).get("model") for node in nodes(form, "VSelect")}
        self.assertNotIn("notify_mode", select_models)     # 通知模式下拉已由「发送通知」开关取代
        selects = [node.get("props") or {} for node in nodes(form, "VSelect")]
        select_models = {props.get("model") for props in selects}
        self.assertIn("site_ids", select_models)
        self.assertIn("login_site_ids", select_models)
        for props in selects:
            if props.get("model") in {"site_ids", "login_site_ids"}:
                self.assertEqual(props["items"][0]["value"], "all")
                self.assertIn("全部站点", props["items"][0]["title"])
                if props.get("model") == "site_ids":
                    self.assertIn("「全部站点」包含后续新增站点", props["hint"])
        hints = " ".join(str((node.get("props") or {}).get("hint") or "") for node in walk(form))
        self.assertIn("同时选中", hints)
        self.assertIn("格式见 docs/site-rules.md", hints)
        self.assertNotIn("api_key_source", hints)
        self.assertNotIn("ptsignin-form-title", str(form))
        self.assertTrue(plugin._read_activity)               # 旧配置关闭过也强制默认读取
        self.assertNotIn("read_activity", config)
        self.assertIsInstance(config, dict)


class StageAboveFormTests(unittest.TestCase):
    """StageAbove 在配置页展示账号密码弹窗，并在签到时使用模块内账号登录。"""

    @staticmethod
    def _stageabove_site():
        site = _Site(9, "StageAbove", cookie="")
        site.url = "https://www.stageabove.top/"
        site.domain = "stageabove.top"
        site.apikey = None
        site.token = None
        return site

    @staticmethod
    def _plugin(module, **config):
        plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
        module.PTSiteSignIn.init_plugin(plugin, config)
        return plugin

    def test_site_option_dialog_and_selection_handler(self):
        original = list(SITES)
        try:
            SITES[:] = [self._stageabove_site(), _Site(10, "普通站点")]
            for module in PLUGINS:
                with self.subTest(plugin=module.__name__):
                    plugin = self._plugin(module, enabled=False)
                    form, model = plugin.get_form()
                    selects = {node["props"].get("model"): node["props"]
                               for node in nodes(form, "VSelect")}
                    values = [item["value"] for item in selects["site_ids"]["items"]]
                    self.assertIn(9, values)
                    self.assertIn(10, values)
                    self.assertIn("onUpdate:modelValue", selects["site_ids"])
                    self.assertIn("onUpdate:modelValue", selects["login_site_ids"])
                    self.assertEqual(model["stageabove_site_id"], "9")
                    dialogs = nodes(form, "VDialog")
                    self.assertEqual(len(dialogs), 1)
                    self.assertEqual(dialogs[0]["props"].get("model"), "stageabove_dialog")
                    self.assertTrue(dialogs[0]["props"].get("scrollable"))
                    self.assertEqual(
                        dialogs[0]["props"].get("aria-label"), "StageAbove 账号密码登录")
                    self.assertIn("StageAbove 账号密码登录", str(dialogs[0]))
                    text_fields = {node["props"].get("model"): node["props"]
                                   for node in nodes(dialogs[0], "VTextField")}
                    self.assertIn("stageabove_username", text_fields)
                    self.assertEqual(text_fields["stageabove_password"].get("type"), "password")
        finally:
            SITES[:] = original

    def test_dialog_opens_for_selected_site_without_credentials(self):
        original = list(SITES)
        try:
            SITES[:] = [self._stageabove_site()]
            for module in PLUGINS:
                with self.subTest(plugin=module.__name__):
                    plugin = self._plugin(module, enabled=False, site_ids=[9])
                    self.assertTrue(plugin.get_form()[1]["stageabove_dialog"])
                    plugin = self._plugin(module, enabled=False, site_ids=[9],
                                          stageabove_username="demo-user",
                                          stageabove_password="demo-pass")
                    self.assertFalse(plugin.get_form()[1]["stageabove_dialog"])
                    info = plugin._site_dict(self._stageabove_site())
                    self.assertEqual(info["username"], "demo-user")
                    self.assertEqual(info["password"], "demo-pass")
        finally:
            SITES[:] = original

    def test_account_module_skips_generic_nexus_login(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._plugin(module, enabled=False)
                plugin._run_id = 1
                plugin._timeout = 30
                plugin._read_activity = False
                plugin._proxies_for = lambda info: None
                info = {"id": 9, "name": "StageAbove", "url": "https://www.stageabove.top/",
                        "domain": "stageabove.top", "username": "demo-user",
                        "password": "demo-pass"}
                outcome = module.SignResult("success", "签到成功")
                with mock.patch.object(module, "site_login",
                                       side_effect=AssertionError("不应走通用 NexusPHP 登录")), \
                        mock.patch.object(module, "run_site_module", return_value=outcome) as run:
                    row = plugin._sign_one(info, {}, None, run_id=1, allowed_site_ids={9})
                self.assertEqual(row["status"], "success")
                self.assertEqual(row["login"], "账号密码登录")
                self.assertEqual(run.call_args.args[0]["username"], "demo-user")
                self.assertEqual(run.call_args.args[0]["password"], "demo-pass")


class PiggoFormTests(unittest.TestCase):
    """猪猪配置项与本地浏览器账号登录入口。"""

    @staticmethod
    def _piggo_site():
        site = _Site(11, "猪猪", cookie="")
        site.url = "https://piggo.me/"
        site.domain = "piggo.me"
        site.apikey = None
        site.token = None
        return site

    @staticmethod
    def _plugin(module, **config):
        plugin = module.PTSiteSignIn.__new__(module.PTSiteSignIn)
        module.PTSiteSignIn.init_plugin(plugin, config)
        return plugin

    def test_piggo_option_and_account_fields(self):
        original = list(SITES)
        try:
            SITES[:] = [self._piggo_site(), _Site(12, "普通站点")]
            for module in PLUGINS:
                with self.subTest(plugin=module.__name__):
                    plugin = self._plugin(module, enabled=False)
                    form, model = plugin.get_form()
                    selects = {node["props"].get("model"): node["props"]
                               for node in nodes(form, "VSelect")}
                    values = [item["value"] for item in selects["site_ids"]["items"]]
                    self.assertIn(11, values)
                    text_fields = {node["props"].get("model"): node["props"]
                                   for node in nodes(form, "VTextField")}
                    self.assertIn("piggo_username", text_fields)
                    self.assertIn("piggo_password", text_fields)
                    self.assertEqual(text_fields["piggo_password"].get("type"), "password")
                    shown_rows = [node.get("props", {}).get("show", "")
                                  for node in nodes(form, "VRow")]
                    self.assertTrue(any("site_ids" in text and "login_site_ids" in text
                                        for text in shown_rows))
                    self.assertEqual(model["piggo_username"], "")
                    self.assertEqual(model["piggo_password"], "")
        finally:
            SITES[:] = original

    def test_piggo_credentials_config_and_site_injection(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._plugin(module, enabled=False,
                                      piggo_username="demo-user",
                                      piggo_password="demo-pass")
                config = plugin._config()
                self.assertEqual(config["piggo_username"], "demo-user")
                self.assertEqual(config["piggo_password"], "demo-pass")
                info = plugin._site_dict(self._piggo_site())
                self.assertEqual(info["username"], "demo-user")
                self.assertEqual(info["password"], "demo-pass")
                self.assertEqual(info["piggo_username"], "demo-user")
                self.assertEqual(info["piggo_password"], "demo-pass")

    def test_piggo_skips_generic_login_and_activity_http(self):
        for module in PLUGINS:
            with self.subTest(plugin=module.__name__):
                plugin = self._plugin(module, enabled=False)
                plugin._run_id = 1
                plugin._timeout = 30
                plugin._read_activity = True
                plugin._proxies_for = lambda info: None
                info = {"id": 11, "name": "猪猪", "url": "https://piggo.me/",
                        "domain": "piggo.me", "username": "demo-user",
                        "password": "demo-pass"}
                outcome = module.SignResult("success", "本地浏览器：签到成功")
                with mock.patch.object(module, "site_login",
                                       side_effect=AssertionError("不应走通用 NexusPHP 登录")), \
                        mock.patch.object(module, "run_site_module", return_value=outcome) as run, \
                        mock.patch.object(plugin, "_read_site_activity",
                                          return_value=("", "")) as activity:
                    row = plugin._sign_one(info, {}, None, run_id=1, allowed_site_ids={11})
                self.assertEqual(row["status"], "success")
                self.assertEqual(row["login"], "账号密码登录")
                self.assertEqual(run.call_args.args[0]["username"], "demo-user")
                self.assertEqual(run.call_args.args[0]["password"], "demo-pass")
                activity.assert_called_once()

                with mock.patch.object(module, "read_activity",
                                       side_effect=AssertionError("不应发起 HTTP 动向请求")):
                    text, source = plugin._read_site_activity(
                        {"id": 11, "name": "猪猪", "url": "https://piggo.me/", "cookie": "c=1"},
                        {"skip_activity": True}, run_id=1, allowed_site_ids={11})
                self.assertEqual((text, source), ("", ""))


if __name__ == "__main__":
    unittest.main()
