# -*- coding: utf-8 -*-
"""wcc.py 单元测试。在 cleanroom_oss/winter-concrete-cn 下运行：
    python -m unittest discover -s tests -v
"""

import math
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import wcc  # noqa: E402

T0 = datetime(2026, 11, 20, 8, 0)


def rel_err(actual, expect):
    return abs(actual - expect) / max(abs(expect), 1e-12)


def mk_readings(pairs, t0=T0):
    """pairs: [(小时偏移, 混凝土温度, 气温或 None)]"""
    return [{"time": t0 + timedelta(hours=h), "t": tc, "ta": ta}
            for h, tc, ta in pairs]


MATURITY_OPTS_BASE = {"mode": "maturity", "a_M": 30.0, "b_M": 2520.0,
                      "a": 30.0, "b": 3.0, "alpha_table": None,
                      "crit": 9.0, "strip": 9.0, "fcu": 30.0,
                      "admixture": False, "method": "蓄热"}


class TestCritical(unittest.TestCase):
    """R1：受冻临界强度（6.1.1、10.3.2 第 2 款）"""

    def val(self, **kw):
        return wcc.compute_critical(**kw)["value"]

    def test_case_group(self):
        self.assertAlmostEqual(self.val(method="蓄热", cement="PO", fcu=30), 9.0)

    def test_case_40pct_group(self):
        self.assertAlmostEqual(self.val(method="蓄热", cement="PS", fcu=30), 12.0)

    def test_case_zonghe(self):
        self.assertAlmostEqual(
            self.val(method="综合蓄热", cement="PO", fcu=30, min_air=-10), 4.0)

    def test_case_fuwen(self):
        self.assertAlmostEqual(
            self.val(method="负温养护", cement="PO", fcu=30, min_air=-20), 5.0)

    def test_case_impermeable(self):
        self.assertAlmostEqual(
            self.val(method="蓄热", cement="PO", fcu=30, impermeable=True), 15.0)

    def test_case_frost(self):
        self.assertAlmostEqual(
            self.val(method="蓄热", cement="PO", fcu=40, frost=True), 28.0)

    def test_case_c60_zonghe_clause3(self):
        self.assertAlmostEqual(
            self.val(method="综合蓄热", cement="PO", fcu=60, min_air=-10), 18.0)

    def test_case_nuanpeng_early_agent(self):
        self.assertAlmostEqual(
            self.val(method="暖棚", cement="PO", fcu=30,
                     min_air=-10, early_agent=True), 4.0)

    def test_case_joint(self):
        self.assertAlmostEqual(
            self.val(method="蓄热", cement="PO", fcu=30, joint=True), 21.0)

    def test_out_of_range_zonghe(self):
        with self.assertRaises(wcc.OutOfRange):
            wcc.compute_critical(method="综合蓄热", cement="PO", fcu=30, min_air=-20)

    def test_out_of_range_cli_exit2(self):
        r = subprocess.run(
            [sys.executable, os.path.join(ROOT, "wcc.py"), "critical",
             "--method", "综合蓄热", "--cement", "PO", "--grade", "C30",
             "--min-air", "-20"],
            capture_output=True, cwd=ROOT)
        self.assertEqual(r.returncode, 2)

    def test_clauses_kind(self):
        res = wcc.compute_critical(method="蓄热", cement="PO", fcu=30,
                                   impermeable=True)
        kinds = {c["条号"]: c["应宜"] for c in res["clauses"]}
        self.assertEqual(kinds["6.1.1 第1款"], "应")
        self.assertEqual(kinds["6.1.1 第4款"], "宜")


class TestFit(unittest.TestCase):
    """R2：曲线拟合（附录 B）"""

    def setUp(self):
        self.curve = wcc.fit_std_file(os.path.join(ROOT, "examples", "demo_std.csv"),
                                      std_temp=20.0)

    def test_a_b(self):
        self.assertLessEqual(rel_err(self.curve["a"], 30.0), 0.005)
        self.assertLessEqual(rel_err(self.curve["b"], 3.0), 0.005)

    def test_r(self):
        self.assertGreater(abs(self.curve["r"]), 0.999)

    def test_b_M(self):
        self.assertLessEqual(rel_err(self.curve["b_M"], 2520.0), 0.005)


class TestMaturity(unittest.TestCase):
    """R3：成熟度法（B.0.4）"""

    def test_constant_20_72h(self):
        readings = mk_readings([(h, 20.0, None) for h in range(0, 79, 6)])
        res = wcc.analyze_point("A", readings, dict(MATURITY_OPTS_BASE))
        col = res["累计列"]
        # 72 h 处 M = (20+15)×72 = 2520 ℃·h
        row72 = [r for r in res["明细"] if r["时刻"] == (T0 + timedelta(hours=72)).strftime(wcc.TIME_FMT)][0]
        self.assertLessEqual(rel_err(row72[col], 2520.0), 0.005)
        f72 = wcc.f_maturity(2520.0, 30.0, 2520.0)
        self.assertLessEqual(rel_err(f72, 30 * math.exp(-1) * 0.8), 0.005)
        self.assertLessEqual(rel_err(f72, 8.829), 0.005)

    def test_reach_9mpa_time(self):
        readings = mk_readings([(h, 20.0, None) for h in range(0, 79, 6)])
        res = wcc.analyze_point("A", readings, dict(MATURITY_OPTS_BASE))
        # 达到 9.0 MPa：f = 24·e^(−2520/M)，M* = 2520/ln(24/9)，t = M*/35
        m_star = 2520.0 / math.log(24.0 / 9.0)
        expect_h = m_star / 35.0
        crit_str = res["达到临界强度时刻"]
        self.assertNotEqual(crit_str, "截至最后一次读数未达到")
        crit_dt = datetime.strptime(crit_str, wcc.TIME_FMT)
        got_h = (crit_dt - T0).total_seconds() / 3600.0
        self.assertLessEqual(rel_err(got_h, expect_h), 0.005)
        self.assertLessEqual(rel_err(got_h, 73.41), 0.005)

    def test_cooling_freeze_risk(self):
        base = [(0, 15), (6, 12), (12, 8), (18, 5), (24, 2)]
        readings = mk_readings([(h, tc, None) for h, tc in base])
        opts = dict(MATURITY_OPTS_BASE)
        res = wcc.analyze_point("P2", readings, opts)
        col = res["累计列"]
        # 5 个读数 4 个区间：M = 6×(28.5+25+21.5+18.5) = 561
        self.assertLessEqual(rel_err(res["明细"][-1][col], 561.0), 0.005)
        self.assertLessEqual(rel_err(res["明细"][-1]["推定强度_MPa"], 0.2688), 0.005)
        # 再加 30 h 读 −1 ℃ → 受冻风险，第一次时刻 30 h
        readings.append(mk_readings([(30, -1, None)])[0])
        res = wcc.analyze_point("P2", readings, opts)
        self.assertIsNotNone(res["受冻风险"])
        self.assertEqual(res["受冻风险"]["时刻"],
                         (T0 + timedelta(hours=30)).strftime(wcc.TIME_FMT))
        self.assertIn("受冻风险", res["汇总"])

    def test_below_minus15_counts_zero(self):
        readings = mk_readings([(0, -20.0, None), (6, -20.0, None), (12, 10.0, None)])
        opts = dict(MATURITY_OPTS_BASE)
        res = wcc.analyze_point("A", readings, opts)
        col = res["累计列"]
        cums = [r[col] for r in res["明细"]]
        # M 单调不减，低于 −15 ℃ 的区间按 0 计，总 M 只剩第三区间的 (−5+15)×6 = 60
        self.assertTrue(all(c2 >= c1 for c1, c2 in zip(cums, cums[1:])))
        self.assertLessEqual(rel_err(cums[1], 0.0), 0.005)
        self.assertLessEqual(rel_err(cums[2], 60.0), 0.005)
        self.assertIn("按 0 计", res["明细"][1]["备注"])


class TestIntervalCheck(unittest.TestCase):
    """R5：测温间隔核查（6.9.3）"""

    def test_chux_re_gap8h(self):
        readings = mk_readings([(0, 10.0, None), (8, 8.0, None), (16, 6.0, None)])
        opts = dict(MATURITY_OPTS_BASE)
        res = wcc.analyze_point("P3", readings, opts)
        viol = [x for x in res["间隔问题"] if x["判定"] == "间隔超规定"]
        self.assertTrue(viol)
        self.assertIn("间隔超规定", res["汇总"])

    def test_fuwen_gap3h(self):
        readings = mk_readings([(0, -5.0, None), (3, -6.0, None)])
        opts = dict(MATURITY_OPTS_BASE)
        opts.update({"mode": "equiv", "a": 30.0, "b": 3.0,
                     "alpha_table": wcc.load_alpha_table(
                         os.path.join(ROOT, "examples", "demo_alpha_user.csv")),
                     "method": "负温养护", "crit": 5.0})
        res = wcc.analyze_point("W", readings, opts)
        viol = [x for x in res["间隔问题"] if x["判定"] == "间隔超规定"]
        self.assertTrue(viol)

    def test_jiare_gap1_5h_hint_only(self):
        readings = mk_readings([(0, 30.0, None), (1.5, 25.0, None)])
        opts = dict(MATURITY_OPTS_BASE)
        opts.update({"mode": "equiv", "a": 30.0, "b": 3.0,
                     "alpha_table": wcc.load_alpha_table(
                         os.path.join(ROOT, "examples", "demo_alpha_user.csv")),
                     "method": "加热", "crit": 9.0})
        res = wcc.analyze_point("H", readings, opts)
        viols = [x for x in res["间隔问题"] if x["判定"] == "间隔超规定"]
        hints = [x for x in res["间隔问题"] if x["判定"] == "提示"]
        self.assertEqual(viols, [])
        self.assertEqual(len(hints), 1)
        self.assertNotIn("间隔超规定", res["汇总"])


class TestEquivalentAge(unittest.TestCase):
    """R4：等效龄期法（B.0.2）"""

    def test_constant_10_48h(self):
        alpha = [(20.0, 1.00), (10.0, 0.58)]
        readings = mk_readings([(0, 10.0, None), (48, 10.0, None)])
        opts = dict(MATURITY_OPTS_BASE)
        opts.update({"mode": "equiv", "a": 30.0, "b": 3.0, "alpha_table": alpha,
                     "method": "加热", "crit": 100.0})
        res = wcc.analyze_point("E", readings, opts)
        col = res["累计列"]
        self.assertEqual(col, "累计等效龄期_h")
        self.assertLessEqual(rel_err(res["明细"][-1][col], 27.84), 0.005)
        f_expect = 30.0 * math.exp(-3.0 / (27.84 / 24.0))
        self.assertLessEqual(rel_err(res["明细"][-1]["推定强度_MPa"], f_expect), 0.005)
        self.assertLessEqual(rel_err(f_expect, 2.259), 0.005)


class TestSeason(unittest.TestCase):
    """R6：冬期起止（1.0.3）"""

    def test_demo(self):
        rows = wcc.load_daily(os.path.join(ROOT, "examples", "demo_daily.csv"))
        start, end = wcc.scan_season(rows)
        self.assertEqual(start, date(2026, 11, 8))
        self.assertEqual(end, date(2027, 3, 6))

    def test_exactly_five_breaks_run(self):
        rows = [{"date": date(2026, 1, 1) + timedelta(days=i), "temp": t}
                for i, t in enumerate([0.0, 0.0, 0.0, 0.0, 5.0, 0.0, 0.0, 0.0, 0.0])]
        start, end = wcc.scan_season(rows)
        self.assertIsNone(start)


class TestStrip(unittest.TestCase):
    """R5：拆模判定（6.9.6）"""

    def test_not_cooled(self):
        readings = mk_readings([(h, 20.0, None) for h in range(0, 79, 6)])
        opts = dict(MATURITY_OPTS_BASE)
        opts["strip"] = 8.0
        res = wcc.analyze_point("A", readings, opts)
        self.assertIsNone(res["拆模"])

    def test_cooled_and_cover(self):
        pairs = [(h, 20.0, -15.0) for h in range(0, 73, 6)]
        pairs += [(78, 4.0, -21.0)]
        readings = mk_readings(pairs)
        opts = dict(MATURITY_OPTS_BASE)
        opts["strip"] = 8.0
        res = wcc.analyze_point("B", readings, opts)
        self.assertIsNotNone(res["拆模"])
        self.assertEqual(res["拆模"]["时刻"], (T0 + timedelta(hours=78)).strftime(wcc.TIME_FMT))
        self.assertTrue(res["拆模"]["覆盖提示"])


class TestModeGuard(unittest.TestCase):
    """R3 末尾：非蓄热/综合蓄热必须给 --alpha，否则退出码 2"""

    def test_nuanpeng_without_alpha_exit2(self):
        with tempfile.TemporaryDirectory() as td:
            log_path = os.path.join(td, "log.csv")
            with open(log_path, "w", encoding="utf-8", newline="") as fh:
                fh.write("测点,时间,混凝土温度_C,气温_C\n"
                         "A1,2026-11-20 08:00,18.0,-6.0\n"
                         "A1,2026-11-20 14:00,17.0,-5.0\n")
            outdir = os.path.join(td, "out")
            r = subprocess.run(
                [sys.executable, os.path.join(ROOT, "wcc.py"), "log", log_path,
                 "--method", "暖棚", "--cement", "PO", "--grade", "C30",
                 "--curve", os.path.join(ROOT, "examples", "output", "curve.json"),
                 "--out", outdir],
                capture_output=True, cwd=ROOT)
            self.assertEqual(r.returncode, 2)
            self.assertIn("B.0.4 只适用于蓄热法、综合蓄热法",
                          r.stderr.decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main()