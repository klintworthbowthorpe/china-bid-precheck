#!/usr/bin/env python3
"""Unit tests for deterministic domestic B2B bid pre-check engine."""

import unittest
from decimal import Decimal

from bid_precheck import (
    number_to_rmb_upper,
    rmb_upper_matches,
    run_precheck,
)


class BidPrecheckTests(unittest.TestCase):
    def test_number_to_rmb_upper_cases(self) -> None:
        self.assertEqual(number_to_rmb_upper(Decimal("0.00")), "零元整")
        self.assertEqual(number_to_rmb_upper("100000"), "壹拾万元整")
        self.assertEqual(number_to_rmb_upper("100500"), "壹拾万零伍佰元整")
        self.assertEqual(number_to_rmb_upper("100050"), "壹拾万零伍拾元整")
        self.assertEqual(number_to_rmb_upper("100005"), "壹拾万零伍元整")
        self.assertEqual(number_to_rmb_upper("100005.05"), "壹拾万零伍元零伍分")
        self.assertEqual(number_to_rmb_upper("128500.50"), "壹拾贰万捌仟伍佰元伍角整")
        self.assertEqual(number_to_rmb_upper("100000000"), "壹亿元整")
        self.assertEqual(number_to_rmb_upper("100050000"), "壹亿零伍万元整")
        self.assertEqual(number_to_rmb_upper("100000005.05"), "壹亿零伍元零伍分")
        self.assertEqual(number_to_rmb_upper("1020304.50"), "壹佰零贰万零叁佰零肆元伍角整")
        self.assertTrue(rmb_upper_matches("壹拾贰万捌仟伍佰元伍角整", "壹拾贰万捌仟伍佰元伍角"))

    def test_clean_bid_passes(self) -> None:
        res = run_precheck(
            {
                "project_code": "ZFCG-2026-089",
                "max_limit": "150000",
                "total_lower": "128500.50",
                "total_upper": "壹拾贰万捌仟伍佰元伍角整",
                "items": [
                    {"name": "核心设备", "qty": "2", "unit_price": "50000", "subtotal": "100000"},
                    {"name": "实施调试", "qty": "1", "unit_price": "28500.50", "subtotal": "28500.50"},
                ],
                "tender_text": "★投标有效期不少于90日历天。\n★必须提供基本户证明。",
                "bid_text": "本项目编号 ZFCG-2026-089，完全响应90日历天投标有效期，并附基本户开户行证明。",
                "prior_keywords": ["旧招标项目"],
            }
        )
        self.assertEqual(res["fatal_count"], 0)
        self.assertEqual(res["warn_count"], 0)
        self.assertGreaterEqual(res["pass_count"], 4)

    def test_catches_fatal_traps(self) -> None:
        res = run_precheck(
            {
                "project_code": "ZFCG-2026-089",
                "max_limit": "120000",
                "total_lower": "128500.50",
                "total_upper": "壹拾贰万捌仟伍佰元整",  # missing 伍角
                "items": [
                    {"name": "核心设备", "qty": "2", "unit_price": "50000", "subtotal": "99000"},
                    {"name": "实施调试", "qty": "1", "unit_price": "28500.50", "subtotal": "28500.50"},
                ],
                "tender_text": "★必须满足ISO9001及90日历天要求。",
                "bid_text": "公司名称：XXX，暂缺ISO证书，对应历史项目 旧项目X（编号 ZFCG-2025-001）。",
                "prior_keywords": ["旧项目X"],
            }
        )
        self.assertGreaterEqual(res["fatal_count"], 6)
        titles = {f["title"] for f in res["findings"] if f["severity"] == "fatal"}
        self.assertIn("核心设备 单价×数量≠小计", titles)
        self.assertIn("分项小计之和≠总报价（小写）", titles)
        self.assertIn("总报价大小写不一致", titles)
        self.assertIn("投标总价超出最高投标限价", titles)
        self.assertIn("检测到未替换的模板占位符", titles)
        self.assertIn("检测到历史项目/其他投标方残留词", titles)
        self.assertIn("正文中出现与当前项目不一致的编号", titles)

    def test_low_price_warning(self) -> None:
        res = run_precheck(
            {
                "max_limit": "100000",
                "total_lower": "60000",
                "total_upper": "陆万元整",
                "items": [{"name": "服务", "qty": "1", "unit_price": "60000", "subtotal": "60000"}],
            }
        )
        self.assertEqual(res["fatal_count"], 0)
        self.assertEqual(res["warn_count"], 1)
        self.assertEqual(res["findings"][-1]["title"], "报价低于最高限价 70%，需防低价废标质疑")


if __name__ == "__main__":
    unittest.main()
