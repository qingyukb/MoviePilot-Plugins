"""Vc-lib、思齐、NovaHD 图片验证码规则回归测试。"""
from __future__ import annotations

import unittest

from tests.v3.ptsitesignin.test_core import CORES

SITES = ("pt.vclib.online", "si-qi.xyz", "pt.novahd.top")


class NexusImageRuleTests(unittest.TestCase):
    def test_rules_resolve_to_standard_image_captcha_flow(self):
        for core in CORES:
            for host in SITES:
                with self.subTest(core=core.__name__, host=host):
                    rule = core.resolve_rule(
                        {"url": f"https://{host}/", "cookie": "c=1"}, {})
                    self.assertEqual(rule["engine"], "browserless")
                    self.assertEqual(rule["mode"], "image")
                    self.assertEqual(rule["path"], "/attendance.php")
                    self.assertEqual(rule["captcha_selector"],
                                     "form:has(input[name='imagestring']) img")
                    self.assertEqual(rule["captcha_input_selector"],
                                     "input[name='imagestring']")
                    self.assertEqual(rule["submit_selector"],
                                     "input[type='submit'], button[type='submit']")
                    self.assertEqual(rule["browserless_retry"], 2)
                    core.validate_rule(rule)

    def test_rules_are_present_in_both_generations(self):
        for core in CORES:
            with self.subTest(core=core.__name__):
                for host in SITES:
                    self.assertIn(host, core.DEFAULT_RULES)


if __name__ == "__main__":
    unittest.main()
