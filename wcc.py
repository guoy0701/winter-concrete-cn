#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wcc.py：冬期施工混凝土受冻临界强度计算 + 测温记录成熟度复核工具。

依据 JGJ/T 104-2011《建筑工程冬期施工规程》相关条款：
  第 1.0.3 条（冬期起止）、第 6.1.1 条与第 10.3.2 条第 2 款（受冻临界强度）、
  第 6.9.3 条（测温频率）、第 6.9.6 条（拆模条件）、
  附录 B（B.0.1 适用范围、B.0.2 等效龄期法、B.0.4 成熟度法）。

只用 Python 3.8+ 标准库。运行 `python wcc.py rules` 查看全部规则。
"""

import argparse
import csv
import json
import math
import os
import re
import sys
from collections import OrderedDict
from datetime import date, datetime, timedelta

__version__ = "1.0.0"

TIME_FMT = "%Y-%m-%d %H:%M"

# ---------------------------------------------------------------------------
# R1 受冻临界强度（6.1.1、10.3.2 第 2 款）
# ---------------------------------------------------------------------------

CEMENT_CHOICES = ["PI", "PII", "PO", "PS", "PF", "PP", "PC"]
CEMENT_PCT = {"PI": 30, "PII": 30, "PO": 30, "PS": 40, "PF": 40, "PP": 40, "PC": 40}
METHODS = ["蓄热", "暖棚", "加热", "综合蓄热", "负温养护"]
# B.0.4 成熟度法只适用于这两种养护方法
MATURITY_METHODS = ("蓄热", "综合蓄热")


class WccError(Exception):
    """业务错误，CLI 据此返回退出码 2。"""

    def __init__(self, message, code=2):
        super().__init__(message)
        self.message = message
        self.code = code


class OutOfRange(WccError):
    """取值超出 6.1.1 各款给出的范围。"""


def parse_grade(grade):
    m = re.match(r"^\s*[Cc]?(\d+(?:\.\d+)?)\s*$", str(grade))
    if not m:
        raise WccError("强度等级格式不对，应形如 C30（取 fcu=%s）" % grade)
    return float(m.group(1))


def compute_critical(method, cement, fcu, min_air=None,
                     impermeable=False, frost=False,
                     early_agent=False, joint=False):
    """按 6.1.1 与 10.3.2 第 2 款计算受冻临界强度。

    返回 dict：value（MPa）、clauses（每一款的条号、应/宜、数值、说明）。
    超出规程给值范围时抛 OutOfRange；缺 --min-air 时抛 WccError。
    """
    if method not in METHODS:
        raise WccError("养护方法应是：%s" % "、".join(METHODS))
    if cement not in CEMENT_PCT:
        raise WccError("水泥品种应是：%s" % "、".join(CEMENT_CHOICES))

    clauses = []

    def add(label, kind, value, note=""):
        clauses.append({"条号": label, "应宜": kind, "数值_MPa": round(value, 3),
                        "说明": note})

    use_clause2 = (method in ("综合蓄热", "负温养护")
                   or (method == "暖棚" and early_agent))
    if use_clause2 and min_air is None:
        raise WccError("养护方法为%s%s时必填 --min-air（室外最低气温 ℃）"
                       % (method, "且掺早强剂" if (method == "暖棚" and early_agent) else ""))

    # 第 1 款（应）：蓄热/暖棚/加热。暖棚掺早强剂时按第 6 款改走第 2 款，不用本款。
    clause1_ok = method in ("蓄热", "暖棚", "加热") and not (method == "暖棚" and early_agent)
    if clause1_ok:
        pct = CEMENT_PCT[cement]
        grp = "30%组（硅酸盐/普通硅酸盐水泥）" if pct == 30 else "40%组（矿渣/粉煤灰/火山灰/复合水泥）"
        add("6.1.1 第1款", "应", pct / 100.0 * fcu,
            "%s水泥，取 %d%%×fcu = %.4g MPa" % (grp, pct, pct / 100.0 * fcu))

    # 第 2 款（应）：综合蓄热、负温养护；暖棚+早强剂按第 6 款以综合蓄热取值。
    if use_clause2:
        if method == "暖棚" and early_agent:
            m_eff = "综合蓄热"
            note6 = "暖棚法掺早强剂，按 6.1.1 第6款改按综合蓄热的第2款取值"
        else:
            m_eff = method
            note6 = ""
        if m_eff == "综合蓄热":
            if min_air < -15:
                raise OutOfRange("超出 6.1.1 第2款范围（综合蓄热法只给到 -15 ℃，"
                                 "本次输入 %.1f ℃）" % min_air)
            add("6.1.1 第2款", "应", 4.0,
                "综合蓄热法，室外最低气温 ≥ -15 ℃，取 4.0 MPa"
                + (("；" + note6) if note6 else ""))
        else:  # 负温养护
            if min_air >= -15:
                v = 4.0
                why = "-15 ℃ ≤ 最低气温 → 4.0 MPa"
            elif min_air >= -30:
                v = 5.0
                why = "-30 ℃ ≤ 最低气温 < -15 ℃ → 5.0 MPa"
            else:
                raise OutOfRange("超出 6.1.1 第2款范围（负温养护法只给到 -30 ℃，"
                                 "本次输入 %.1f ℃）" % min_air)
            add("6.1.1 第2款", "应", v, "负温养护法，" + why)

    # 第 3 款（宜）
    if fcu >= 50:
        add("6.1.1 第3款", "宜", 0.30 * fcu, "fcu ≥ 50，取 0.30×fcu")
    # 第 4 款（宜）：有抗渗要求
    if impermeable:
        add("6.1.1 第4款", "宜", 0.50 * fcu, "有抗渗要求，取 0.50×fcu")
    # 第 5 款（宜）：有抗冻耐久性要求
    if frost:
        add("6.1.1 第5款", "宜", 0.70 * fcu, "有抗冻耐久性要求，取 0.70×fcu")
    # 10.3.2 第 2 款（应）：承受内力的构件接头，设计无具体要求时
    if joint:
        add("10.3.2 第2款", "应", 0.70 * fcu, "承受内力的构件接头且设计无要求，取 0.70×fcu")

    if not clauses:
        raise WccError("没有任何适用的取值条款，请检查输入")
    value = max(c["数值_MPa"] for c in clauses)
    return {"method": method, "cement": cement, "fcu": fcu,
            "min_air": min_air, "value": value, "clauses": clauses,
            "basis": "JGJ/T 104-2011 第 6.1.1 条、第 10.3.2 条第 2 款，各款取最大值"}


# ---------------------------------------------------------------------------
# R2 曲线拟合（附录 B）：f = a·e^(-b/x)
# ---------------------------------------------------------------------------

def linreg(xs, ys):
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if sxx <= 0 or syy <= 0:
        raise WccError("数据无法回归（自变量或因变量没有变化）")
    slope = sxy / sxx
    intercept = my - slope * mx
    r = sxy / math.sqrt(sxx * syy)
    return slope, intercept, r


def fit_std_file(path, std_temp=20.0):
    """读标准养护试件 CSV（列：龄期_d,强度_MPa），拟合龄期曲线与成熟度曲线。"""
    rows = load_csv(path, required=["龄期_d", "强度_MPa"])
    days, strengths = [], []
    for i, r in enumerate(rows, 1):
        d = float(r["龄期_d"])
        f = float(r["强度_MPa"])
        if d <= 0 or f <= 0:
            raise WccError("第 %d 行数据无效：龄期和强度都必须大于 0" % i)
        days.append(d)
        strengths.append(f)
    if len(days) < 5:
        warn = ("B.0.1 第3款要求不少于 5 组（1d、2d、3d、7d、28d），本次只有 %d 组"
                % len(days))
    else:
        warn = ""
    xs = [1.0 / d for d in days]
    ys = [math.log(f) for f in strengths]
    slope, intercept, r = linreg(xs, ys)
    b = -slope
    a = math.exp(intercept)
    # 成熟度形式：M = (std_temp + 15) × 24 × D（℃·h）
    Ms = [(std_temp + 15.0) * 24.0 * d for d in days]
    slope2, intercept2, _r2 = linreg([1.0 / m for m in Ms], ys)
    b_M = -slope2
    a_M = math.exp(intercept2)
    return {"a": round(a, 6), "b": round(b, 6), "r": round(r, 8),
            "a_M": round(a_M, 6), "b_M": round(b_M, 6),
            "std_temp": std_temp, "n": len(days), "warn": warn}


def curve_from_args(args):
    """从 --curve / --a --b 得到曲线参数 dict。"""
    if getattr(args, "curve", None):
        with open(args.curve, "r", encoding="utf-8-sig") as fh:
            c = json.load(fh)
        for k in ("a", "b", "a_M", "b_M"):
            if k not in c:
                raise WccError("曲线文件 %s 缺少字段 %s" % (args.curve, k))
        c.setdefault("std_temp", 20.0)
        return c
    if getattr(args, "a", None) is not None and getattr(args, "b", None) is not None:
        std_temp = args.std_temp if args.std_temp is not None else 20.0
        a = float(args.a)
        b = float(args.b)
        return {"a": a, "b": b, "r": None,
                "a_M": a, "b_M": b * (std_temp + 15.0) * 24.0,
                "std_temp": std_temp, "n": None, "warn": ""}
    raise WccError("需要给出强度曲线：用 --curve fit 输出的 json，或直接 --a --b（b 以天计）")


# ---------------------------------------------------------------------------
# 通用 CSV 读取
# ---------------------------------------------------------------------------

def load_csv(path, required, optional=()):
    if not os.path.exists(path):
        raise WccError("找不到文件：%s" % path)
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        norm = {f.strip(): f for f in fields}
        for col in required:
            if col not in norm:
                raise WccError("%s 缺少列「%s」，现有列：%s" % (path, col, "、".join(fields)))
        want = list(required) + [c for c in optional if c in norm]
        out = []
        for raw in reader:
            row = {col: (raw[norm[col]] or "").strip() for col in want}
            out.append(row)
        return out


def load_alpha_table(path):
    """等效系数表：列 温度_C,等效系数，按温度升序排好。"""
    rows = load_csv(path, required=["温度_C", "等效系数"])
    table = []
    for r in rows:
        table.append((float(r["温度_C"]), float(r["等效系数"])))
    table.sort(key=lambda p: p[0])
    if len(table) < 2:
        raise WccError("等效系数表至少要有两行（用于线性插值）")
    return table


def alpha_interp(table, t):
    """按温度线性插值等效系数 αT；超出表范围取端点值。

    返回 (系数, 是否超出范围)。
    """
    table = sorted(table, key=lambda p: p[0])
    if t <= table[0][0]:
        if t < table[0][0]:
            return table[0][1], True
        return table[0][1], False
    if t >= table[-1][0]:
        if t > table[-1][0]:
            return table[-1][1], True
        return table[-1][1], False
    for (t1, a1), (t2, a2) in zip(table, table[1:]):
        if t1 <= t <= t2:
            w = (t - t1) / (t2 - t1)
            return a1 + (a2 - a1) * w, False
    return table[-1][1], True


# ---------------------------------------------------------------------------
# R3 / R4 / R5：单测点分析
# ---------------------------------------------------------------------------

def f_maturity(M, a_M, b_M):
    """B.0.4：f = a_M·e^(-b_M/M) × 0.8（含综合蓄热调整系数 0.8）。"""
    if M <= 0:
        return 0.0
    return a_M * math.exp(-b_M / M) * 0.8


def f_equivalent(D, a, b):
    """B.0.2：f = a·e^(-b/D)，D 以天计。"""
    if D <= 0:
        return 0.0
    return a * math.exp(-b / D)


def _crit_target(mode, a_M, b_M, a, b, crit):
    """解出达到临界强度所需的 M*（℃·h）或 De*（h）。

    返回 None 表示曲线上限达不到临界强度。
    """
    if mode == "maturity":
        limit = a_M * 0.8
        if crit >= limit:
            return None
        return b_M / math.log(limit / crit)
    else:
        if crit >= a:
            return None
        return (b / math.log(a / crit)) * 24.0  # h


def check_intervals(readings, method, crit_dt, t0):
    """6.9.3 测温间隔核查，只看达到临界强度之前（含跨越临界的那一段）的间隔。"""
    issues = []
    for i in range(1, len(readings)):
        prev, cur = readings[i - 1], readings[i]
        dt_h = (cur["time"] - prev["time"]).total_seconds() / 3600.0
        dT = abs(cur["t"] - prev["t"])
        if crit_dt is not None and prev["time"] >= crit_dt:
            break  # 已达到临界强度，之后的间隔不再检查（6.9.3 第4款可停止测温）
        item = {"序号": i, "时刻": cur["time"].strftime(TIME_FMT),
                "间隔_h": round(dt_h, 2), "判定": "", "说明": ""}
        if method in ("蓄热", "综合蓄热"):
            if dt_h > 6:
                item["判定"] = "间隔超规定"
                item["说明"] = "蓄热/综合蓄热法每昼夜不少于4次，间隔不应大于 6 h"
        elif method == "负温养护":
            if dt_h > 2:
                item["判定"] = "间隔超规定"
                item["说明"] = "负温养护法测温间隔不应大于 2 h"
        elif method == "加热":
            if dt_h > 2:
                item["判定"] = "间隔超规定"
                item["说明"] = "加热法测温间隔不应大于 2 h"
            elif dt_h > 1 and dT >= 3:
                item["判定"] = "提示"
                item["说明"] = ("可能在升降温阶段，间隔大于 1 h 且相邻两次温差 %.1f ℃，"
                                "6.9.3 第3款要求升降温阶段 1 h 测一次" % dT)
        elif method == "暖棚":
            item["判定"] = "备注"
            item["说明"] = "6.9.3 未对暖棚法规定测温频次，本工具不判定"
        if item["判定"]:
            issues.append(item)
    return issues


def analyze_point(name, readings, opts):
    """对单个测点做成熟度/等效龄期推定与各项判定。

    readings：已按时间排序的 [{time, t, ta}]。
    opts：mode('maturity'|'equiv')、a_M、b_M、a、b、alpha_table、
          crit（MPa）、strip（MPa）、fcu、admixture、method。
    """
    mode = opts["mode"]
    method = opts["method"]
    crit = opts["crit"]
    strip_thr = opts["strip"]
    fcu = opts["fcu"]
    admix = opts.get("admixture", False)

    temp_limit = 30.0 if admix else 50.0
    rows = []
    cum = 0.0
    clamp_note_seen = False
    out_of_range_note = False

    for i, rd in enumerate(readings):
        note_parts = []
        if i == 0:
            dt_h = None
            avgT = None
            inc = 0.0
        else:
            prev = readings[i - 1]
            dt_h = (rd["time"] - prev["time"]).total_seconds() / 3600.0
            avgT = (prev["t"] + rd["t"]) / 2.0
            if mode == "maturity":
                if avgT < -15:
                    inc = 0.0
                    if not clamp_note_seen:
                        note_parts.append("低于 -15 ℃ 的区间按 0 计（本工具处理，规程未规定）")
                        clamp_note_seen = True
                else:
                    inc = (avgT + 15.0) * dt_h
            else:
                coef, clamped = alpha_interp(opts["alpha_table"], avgT)
                inc = coef * dt_h
                if clamped and not out_of_range_note:
                    note_parts.append("温度超出等效系数表范围，取端点值")
                    out_of_range_note = True
        cum += inc
        if mode == "maturity":
            f = f_maturity(cum, opts["a_M"], opts["b_M"])
            col = "累计成熟度_℃h"
        else:
            f = f_equivalent(cum / 24.0, opts["a"], opts["b"])
            col = "累计等效龄期_h"
        if rd["t"] > temp_limit:
            note_parts.append("超出成熟度法适用温度（%s）"
                              % ("掺外加剂 30 ℃" if admix else "不掺外加剂 50 ℃"))
        if f > 0.6 * fcu:
            note_parts.append("超出 B.0.1 第2款 60%% 适用上限（%.1f MPa），后段推定值仅供参考"
                              % (0.6 * fcu))
        rows.append({
            "序号": i + 1,
            "时刻": rd["time"].strftime(TIME_FMT),
            "混凝土温度_C": rd["t"],
            "气温_C": rd["ta"],
            "间隔_h": round(dt_h, 2) if dt_h is not None else "",
            "区间平均温度_C": round(avgT, 2) if avgT is not None else "",
            "本次增量": round(inc, 2),
            col: round(cum, 2),
            "推定强度_MPa": round(f, 3),
            "备注": "；".join(note_parts),
        })

    t0 = readings[0]["time"]

    # 达到临界强度的时刻：区间内按累计量线性内插
    target = _crit_target(mode, opts["a_M"], opts["b_M"], opts["a"], opts["b"], crit)
    crit_dt = None
    if target is not None:
        prev_cum = 0.0
        for i in range(1, len(readings)):
            cur_cum = rows[i][col]
            if prev_cum < target <= cur_cum and cur_cum > prev_cum:
                frac = (target - prev_cum) / (cur_cum - prev_cum)
                span = (readings[i]["time"] - readings[i - 1]["time"]).total_seconds()
                crit_dt = readings[i - 1]["time"] + timedelta(seconds=frac * span)
                break
            prev_cum = cur_cum

    # 受冻风险：method ≠ 负温养护 时，达到临界强度前出现混凝土温度 ≤ 0 ℃ 的读数
    freeze = None
    if method != "负温养护":
        limit_dt = crit_dt if crit_dt is not None else readings[-1]["time"]
        for rd in readings:
            if rd["time"] <= limit_dt and rd["t"] <= 0:
                freeze = {"时刻": rd["time"].strftime(TIME_FMT),
                          "温度_C": rd["t"]}
                break

    # 测温间隔
    intervals = check_intervals(readings, method, crit_dt, t0)

    # 拆模（6.9.6）：推定强度够 且 混凝土温度 ≤ 5 ℃ 的最早一次读数
    strip = None
    for rd_row, rd in zip(rows, readings):
        if rd_row["推定强度_MPa"] >= strip_thr and rd["t"] <= 5.0:
            cover = False
            if rd["ta"] is not None and (rd["t"] - rd["ta"]) > 20.0:
                cover = True
            strip = {"时刻": rd_row["时刻"],
                     "混凝土温度_C": rd["t"],
                     "气温_C": rd["ta"],
                     "推定强度_MPa": rd_row["推定强度_MPa"],
                     "覆盖提示": cover}
            break

    # 汇总结论
    summary = []
    has_interval_violation = any(x["判定"] == "间隔超规定" for x in intervals)
    if freeze:
        summary.append("受冻风险")
    if has_interval_violation:
        summary.append("间隔超规定")
    if crit_dt is None:
        summary.append("未达到临界强度")
    if not summary:
        summary.append("正常")

    crit_time_str = crit_dt.strftime(TIME_FMT) if crit_dt is not None else "截至最后一次读数未达到"

    return {
        "测点": name,
        "读数次数": len(readings),
        "最终累计": rows[-1][col] if rows else 0,
        "最后推定强度_MPa": rows[-1]["推定强度_MPa"] if rows else 0,
        "受冻临界强度_MPa": crit,
        "达到临界强度时刻": crit_time_str,
        "受冻风险": freeze,
        "间隔问题": intervals,
        "拆模": strip,
        "汇总": summary,
        "明细": rows,
        "累计列": col,
    }


# ---------------------------------------------------------------------------
# R6 冬期起止（1.0.3）
# ---------------------------------------------------------------------------

def scan_season(rows):
    """rows：[{date: date, temp: float}]，按日期升序。

    从头扫：第一次连续 5 天日平均气温 < 5 ℃ 的第一天为冬期开始；
    开始之后第一次连续 5 天 > 5 ℃ 的第一天为冬期解除。
    恰好 5.0 ℃ 既不算低于也不算高于，会打断连续。
    """
    n = len(rows)
    start_i = None
    for i in range(n - 4):
        if all(rows[j]["temp"] < 5.0 for j in range(i, i + 5)):
            start_i = i
            break
    if start_i is None:
        return None, None
    end_i = None
    for j in range(start_i, n - 4):
        if all(rows[k]["temp"] > 5.0 for k in range(j, j + 5)):
            end_i = j
            break
    return rows[start_i]["date"], (rows[end_i]["date"] if end_i is not None else None)


def load_daily(path):
    rows = load_csv(path, required=["日期", "日平均气温_C"])
    out = []
    for r in rows:
        out.append({"date": datetime.strptime(r["日期"], "%Y-%m-%d").date(),
                    "temp": float(r["日平均气温_C"])})
    out.sort(key=lambda x: x["date"])
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def add_common_args(p):
    p.add_argument("--method", required=True, choices=METHODS, help="养护方法")
    p.add_argument("--cement", required=True, choices=CEMENT_CHOICES, help="水泥品种")
    p.add_argument("--grade", required=True, help="混凝土强度等级，如 C30")
    p.add_argument("--min-air", type=float, default=None,
                   help="室外最低气温 ℃（综合蓄热、负温养护必填；暖棚掺早强剂也必填）")
    p.add_argument("--impermeable", action="store_true", help="有抗渗要求")
    p.add_argument("--frost", action="store_true", help="有抗冻耐久性要求")
    p.add_argument("--early-agent", action="store_true", help="暖棚法掺早强剂")
    p.add_argument("--joint", action="store_true", help="承受内力的构件接头，设计无要求")


def cmd_critical(args):
    fcu = parse_grade(args.grade)
    try:
        res = compute_critical(args.method, args.cement, fcu,
                               min_air=args.min_air, impermeable=args.impermeable,
                               frost=args.frost, early_agent=args.early_agent,
                               joint=args.joint)
    except OutOfRange as e:
        print(e.message, file=sys.stderr)
        return 2
    except WccError as e:
        print(e.message, file=sys.stderr)
        return 2
    print("受冻临界强度（JGJ/T 104-2011 第 6.1.1 条、第 10.3.2 条第 2 款，取各款最大值）")
    print("输入：method=%s cement=%s fcu=%g min-air=%s" %
          (res["method"], res["cement"], res["fcu"],
           ("%g ℃" % res["min_air"]) if res["min_air"] is not None else "未给"))
    print("")
    print("%-16s %-4s %-10s %s" % ("条号", "应/宜", "数值 MPa", "说明"))
    for c in res["clauses"]:
        print("%-16s %-4s %-10.2f %s" % (c["条号"], c["应宜"], c["数值_MPa"], c["说明"]))
    print("")
    print("受冻临界强度 = %.2f MPa" % res["value"])
    print("提示（6.1.1 第7款）：施工中提高了混凝土强度等级时，按提高后的等级输入。")
    return 0


def cmd_fit(args):
    curve = fit_std_file(args.csv, std_temp=args.std_temp)
    print("龄期曲线：f = %.4g · e^(-%.4g / D)，D 以天计，r = %.5f" %
          (curve["a"], curve["b"], curve["r"]))
    print("成熟度曲线：f = %.4g · e^(-%.4g / M)，M 以 ℃·h 计（标准养护温度 %g ℃）" %
          (curve["a_M"], curve["b_M"], curve["std_temp"]))
    print("b_M = b × (标准养护温度 + 15) × 24 = %.4g" % curve["b_M"])
    if curve["warn"]:
        print("注意：" + curve["warn"])
    if args.out:
        outdir = os.path.dirname(args.out)
        if outdir:
            os.makedirs(outdir, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(curve, fh, ensure_ascii=False, indent=2)
        print("已写出：%s" % args.out)
    return 0


def load_log_csv(path):
    rows = load_csv(path, required=["测点", "时间", "混凝土温度_C"],
                    optional=["气温_C"])
    groups = OrderedDict()
    for i, r in enumerate(rows, 2):
        if not r["测点"]:
            raise WccError("第 %d 行测点为空" % i)
        try:
            t = datetime.strptime(r["时间"], TIME_FMT)
        except ValueError:
            raise WccError("第 %d 行时间格式不对（应为 YYYY-MM-DD HH:MM）：%s" % (i, r["时间"]))
        try:
            tc = float(r["混凝土温度_C"])
            ta = float(r["气温_C"]) if r.get("气温_C") else None
        except ValueError:
            raise WccError("第 %d 行温度不是数字" % i)
        groups.setdefault(r["测点"], []).append(
            {"time": t, "t": tc, "ta": ta})
    for name, lst in groups.items():
        lst.sort(key=lambda x: x["time"])
    return groups


def cmd_log(args):
    fcu = parse_grade(args.grade)
    try:
        crit_res = compute_critical(args.method, args.cement, fcu,
                                    min_air=args.min_air, impermeable=args.impermeable,
                                    frost=args.frost, early_agent=args.early_agent,
                                    joint=args.joint)
    except WccError as e:
        print(e.message, file=sys.stderr)
        return 2
    crit = crit_res["value"]
    strip_thr = args.strip_strength if args.strip_strength is not None else crit
    strip_default = args.strip_strength is None

    if args.method in MATURITY_METHODS:
        mode = "maturity"
        try:
            curve = curve_from_args(args)
        except WccError as e:
            print(e.message, file=sys.stderr)
            return 2
        alpha_table = None
        a_M, b_M, a, b = curve["a_M"], curve["b_M"], curve["a"], curve["b"]
        method_desc = "成熟度法（附录 B.0.4，含 0.8 调整系数）"
    else:
        mode = "equiv"
        if not args.alpha:
            print("B.0.4 只适用于蓄热法、综合蓄热法，其他方法请用 B.0.2 等效龄期法并提供等效系数表（--alpha 文件.csv）",
                  file=sys.stderr)
            return 2
        alpha_table = load_alpha_table(args.alpha)
        curve = None
        a_M = b_M = None
        a, b = args.a, args.b
        if a is None or b is None:
            print("等效龄期法需要 --a --b（以天计的曲线参数）或 --curve json", file=sys.stderr)
            return 2
        method_desc = "等效龄期法（附录 B.0.2）"

    try:
        groups = load_log_csv(args.log)
    except WccError as e:
        print(e.message, file=sys.stderr)
        return 2

    results = []
    for name, readings in groups.items():
        opts = {"mode": mode, "a_M": a_M, "b_M": b_M, "a": a, "b": b,
                "alpha_table": alpha_table, "crit": crit, "strip": strip_thr,
                "fcu": fcu, "admixture": args.admixture, "method": args.method}
        results.append(analyze_point(name, readings, opts))

    os.makedirs(args.out, exist_ok=True)
    report_path = os.path.join(args.out, "report.md")
    summary_path = os.path.join(args.out, "summary.csv")
    json_path = os.path.join(args.out, "result.json")
    write_report(report_path, args, crit_res, mode, method_desc, curve,
                 strip_thr, strip_default, results)
    write_summary(summary_path, results)
    write_json(json_path, args, crit_res, mode, method_desc, curve,
               strip_thr, strip_default, results)

    print("已写出：%s、%s、%s" % (report_path, summary_path, json_path))
    for r in results:
        print("[%s] %s | 临界 %.2f MPa，达到：%s | 受冻风险：%s | 拆模：%s" %
              (r["测点"], "、".join(r["汇总"]), r["受冻临界强度_MPa"],
               r["达到临界强度时刻"],
               ("是（%s %.1f ℃）" % (r["受冻风险"]["时刻"], r["受冻风险"]["温度_C"]))
               if r["受冻风险"] else "无",
               r["拆模"]["时刻"] if r["拆模"] else "截至最后一次读数不满足"))
    strict_hit = any(("受冻风险" in r["汇总"]) or ("间隔超规定" in r["汇总"])
                     for r in results)
    if args.strict and strict_hit:
        return 1
    return 0


def cmd_season(args):
    rows = load_daily(args.csv)
    start, end = scan_season(rows)
    print("按 JGJ/T 104-2011 第 1.0.3 条：连续 5 天日平均气温低于 5 ℃ 的最初 5 天之首为冬期开始，")
    print("开始之后连续 5 天日平均气温高于 5 ℃ 的最初 5 天之首为冬期解除（恰好 5 ℃ 两边都不算，会打断连续）。")
    if start is None:
        print("结果：这份数据里没有找到符合条件的冬期开始。")
        return 0
    print("冬期开始：%s" % start.isoformat())
    print("冬期解除：%s" % (end.isoformat() if end else "数据范围内未解除"))
    print("说明：规程按多年气象资料统计划分，本工具只按你给的这份数据算。")
    return 0


def cmd_rules(args):
    print(RULES_TEXT)
    return 0


TEMPLATE_STD = ("龄期_d,强度_MPa\n1,1.49\n28,26.95\n")
TEMPLATE_LOG = ("测点,时间,混凝土温度_C,气温_C\n"
                "A1,2026-11-20 08:00,18.0,-6.0\n"
                "A1,2026-11-20 14:00,17.5,-5.0\n")
TEMPLATE_ALPHA = ("温度_C,等效系数\n20,1.00\n10,0.58\n")
TEMPLATE_DAILY = ("日期,日平均气温_C\n2026-11-01,6.0\n2026-11-02,3.0\n")


def cmd_template(args):
    os.makedirs(args.dir, exist_ok=True)
    files = [("template_std.csv", TEMPLATE_STD, "标准养护试件强度（供 fit 用）"),
             ("template_log.csv", TEMPLATE_LOG, "现场测温记录（供 log 用）"),
             ("template_alpha.csv", TEMPLATE_ALPHA, "等效系数表（示例数值，不是规程表 B.0.2）"),
             ("template_daily.csv", TEMPLATE_DAILY, "日平均气温（供 season 用）")]
    for fname, content, desc in files:
        path = os.path.join(args.dir, fname)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
        print("已写出：%s（%s）" % (path, desc))
    return 0


# ---------------------------------------------------------------------------
# 输出文件
# ---------------------------------------------------------------------------

def _fmt(v, nd=2):
    if v is None or v == "":
        return ""
    return ("%." + str(nd) + "f") % v


def write_report(path, args, crit_res, mode, method_desc, curve,
                 strip_thr, strip_default, results):
    lines = []
    lines.append("# 冬期施工混凝土测温记录复核报告")
    lines.append("")
    lines.append("依据：JGJ/T 104-2011《建筑工程冬期施工规程》第 6.1.1 条、第 10.3.2 条第 2 款、"
                 "第 6.9.3 条、第 6.9.6 条、附录 B。")
    lines.append("")
    lines.append("## 一、受冻临界强度")
    lines.append("")
    lines.append("- 养护方法：%s；水泥：%s；强度等级：fcu = %g MPa；室外最低气温：%s"
                 % (crit_res["method"], crit_res["cement"], crit_res["fcu"],
                    ("%g ℃" % crit_res["min_air"]) if crit_res["min_air"] is not None else "未给"))
    lines.append("")
    lines.append("| 条号 | 应/宜 | 数值 MPa | 说明 |")
    lines.append("| --- | --- | --- | --- |")
    for c in crit_res["clauses"]:
        lines.append("| %s | %s | %.2f | %s |" % (c["条号"], c["应宜"], c["数值_MPa"], c["说明"]))
    lines.append("")
    lines.append("**受冻临界强度 = %.2f MPa**（%s）。" % (crit_res["value"], crit_res["basis"]))
    lines.append("")
    lines.append("## 二、强度曲线与推定方法")
    lines.append("")
    lines.append("推定方法：%s" % method_desc)
    if curve:
        lines.append("")
        lines.append("| 参数 | 数值 | 说明 |")
        lines.append("| --- | --- | --- |")
        lines.append("| a | %s | 龄期曲线 f = a·e^(-b/D) 的系数 |" % _fmt(curve["a"], 4))
        lines.append("| b | %s | D 以天计 |" % _fmt(curve["b"], 4))
        if curve.get("r") is not None:
            lines.append("| r | %s | 拟合相关系数 |" % _fmt(curve["r"], 5))
        lines.append("| a_M | %s | 成熟度曲线系数 |" % _fmt(curve["a_M"], 4))
        lines.append("| b_M | %s | M 以 ℃·h 计 |" % _fmt(curve["b_M"], 4))
        lines.append("| 标准养护温度 | %g ℃ | M = (标准养护温度+15)×24×D |" % curve["std_temp"])
        if curve.get("warn"):
            lines.append("")
            lines.append("注意：%s" % curve["warn"])
    else:
        lines.append("")
        lines.append("曲线参数：a = %s，b = %s（D 以天计）；等效系数表由用户提供（--alpha），"
                     "本工具不内置规程表 B.0.2。" % (_fmt(args.a, 4), _fmt(args.b, 4)))
    lines.append("")
    lines.append("拆模要求强度：%s MPa%s"
                 % (_fmt(strip_thr),
                    "（默认按受冻临界强度，实际以方案为准）" if strip_default else ""))
    lines.append("")
    problem = [r for r in results if "、".join(r["汇总"]) != "正常"]
    lines.append("## 三、有问题的测点")
    lines.append("")
    if problem:
        for r in problem:
            bits = []
            if r["受冻风险"]:
                bits.append("受冻风险：第一次 %s 读到 %.1f ℃"
                            % (r["受冻风险"]["时刻"], r["受冻风险"]["温度_C"]))
            for it in r["间隔问题"]:
                if it["判定"] in ("间隔超规定", "提示"):
                    bits.append("%s（%s 那次间隔 %g h）：%s"
                                % (it["判定"], it["时刻"], it["间隔_h"], it["说明"]))
            if "未达到临界强度" in r["汇总"]:
                bits.append("截至最后一次读数未达到受冻临界强度")
            lines.append("- **%s**：%s" % (r["测点"], "；".join(bits)))
    else:
        lines.append("无。")
    lines.append("")
    lines.append("## 四、逐点明细")
    for r in results:
        lines.append("")
        lines.append("### 测点 %s" % r["测点"])
        lines.append("")
        lines.append("- 结论：%s" % "、".join(r["汇总"]))
        lines.append("- 受冻临界强度 %.2f MPa，达到时刻：%s"
                     % (r["受冻临界强度_MPa"], r["达到临界强度时刻"]))
        col = r["累计列"]
        lines.append("- 最终%s：%.2f；最后推定强度：%.3f MPa"
                     % (col, r["最终累计"], r["最后推定强度_MPa"]))
        if r["拆模"]:
            cov = ("；该次读数 混凝土温度-气温 = %.1f ℃ > 20 ℃，拆模后表面应及时覆盖，缓慢冷却"
                   % (r["拆模"]["混凝土温度_C"] - r["拆模"]["气温_C"])) if r["拆模"]["覆盖提示"] else ""
            lines.append("- 拆模（6.9.6）：%s，混凝土温度 %.1f ℃ ≤ 5 ℃，推定强度 %.3f MPa ≥ %.2f MPa%s"
                         % (r["拆模"]["时刻"], r["拆模"]["混凝土温度_C"],
                            r["拆模"]["推定强度_MPa"], strip_thr, cov))
        else:
            lines.append("- 拆模（6.9.6）：截至最后一次读数不满足（需同时推定强度 ≥ %s MPa 且混凝土温度 ≤ 5 ℃）"
                         % _fmt(strip_thr))
        if r["受冻风险"]:
            lines.append("- 受冻风险：达到临界强度前，%s 读到 %.1f ℃ ≤ 0 ℃（6.1.1、2.0.2）"
                         % (r["受冻风险"]["时刻"], r["受冻风险"]["温度_C"]))
        headers = ["序号", "时刻", "混凝土温度_C", "气温_C", "间隔_h", "区间平均温度_C",
                   "本次增量", col, "推定强度_MPa", "备注"]
        lines.append("")
        lines.append("| " + " | ".join(headers) + " |")
        lines.append("|" + " --- |" * len(headers))
        for row in r["明细"]:
            cells = []
            for h in headers:
                v = row[h]
                if h == "气温_C" and v is None:
                    cells.append("")
                elif isinstance(v, float):
                    cells.append(_fmt(v))
                else:
                    cells.append(str(v))
            lines.append("| " + " | ".join(cells) + " |")
    lines.append("")
    lines.append("说明：本工具只做记录层面的复核与推定，不替代同条件养护试块和实体检测；"
                 "成熟度法推定范围见 B.0.1（不超过 60% fcu、温度限值）。")
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write("\n".join(lines) + "\n")


def write_summary(path, results):
    cols = ["测点", "汇总", "受冻临界强度_MPa", "达到临界强度时刻",
            "受冻风险首次时刻", "受冻风险首次温度_C", "间隔问题",
            "拆模时刻", "拆模覆盖提示", "最终累计", "最后推定强度_MPa"]
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in results:
            ivs = "；".join("%s@%s(%g h)" % (x["判定"], x["时刻"], x["间隔_h"])
                           for x in r["间隔问题"] if x["判定"] == "间隔超规定")
            w.writerow([
                r["测点"], "、".join(r["汇总"]), "%.2f" % r["受冻临界强度_MPa"],
                r["达到临界强度时刻"],
                r["受冻风险"]["时刻"] if r["受冻风险"] else "",
                r["受冻风险"]["温度_C"] if r["受冻风险"] else "",
                ivs,
                r["拆模"]["时刻"] if r["拆模"] else "截至最后一次读数不满足",
                "是" if (r["拆模"] and r["拆模"]["覆盖提示"]) else "",
                "%.2f" % r["最终累计"], "%.3f" % r["最后推定强度_MPa"]])


def write_json(path, args, crit_res, mode, method_desc, curve,
               strip_thr, strip_default, results):
    data = {
        "input": {"log": args.log, "method": args.method, "cement": args.cement,
                  "grade_fcu": crit_res["fcu"], "min_air": crit_res["min_air"],
                  "admixture": args.admixture},
        "critical": crit_res,
        "estimation": {"mode": mode, "description": method_desc, "curve": curve},
        "strip_strength_MPa": strip_thr,
        "strip_strength_is_default": strip_default,
        "points": results,
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# 规则文本（rules 子命令与 README 共用）
# ---------------------------------------------------------------------------

RULES_TEXT = """wcc.py 内置规则（依据 JGJ/T 104-2011《建筑工程冬期施工规程》）

R1 受冻临界强度（第 6.1.1 条、第 10.3.2 条第 2 款）
  各款都是下限，取所有适用款的最大值：
  - 第 6.1.1 第1款（应）：蓄热/暖棚/加热法，硅酸盐、普通硅酸盐水泥（P·I、P·II、P·O）
    取 0.30×fcu；矿渣、粉煤灰、火山灰、复合水泥（P·S、P·F、P·P、P·C）取 0.40×fcu。
  - 第 6.1.1 第2款（应）：综合蓄热法室外最低气温不低于 -15 ℃ 取 4.0 MPa；
    负温养护法 -15～-30 ℃ 取 5.0 MPa（≥ -15 ℃ 取 4.0 MPa）。
    超出上述温度范围本工具报错退出（规程未给值）。
  - 第 6.1.1 第3款（宜）：fcu ≥ 50 时取 0.30×fcu。
  - 第 6.1.1 第4款（宜）：有抗渗要求时取 0.50×fcu。
  - 第 6.1.1 第5款（宜）：有抗冻耐久性要求时取 0.70×fcu。
  - 第 6.1.1 第6款：暖棚法掺早强剂时不用第1款，改按综合蓄热的第2款取值。
  - 第 10.3.2 第2款（应）：承受内力的构件接头、设计无要求时取 0.70×fcu。
  - 第 6.1.1 第7款提示：施工中提高了强度等级，就按提高后的等级输入。

R2 曲线拟合（附录 B）：f = a·e^(-b/D)，对 ln f 与 1/D 做最小二乘直线。
  成熟度形式：M = (标准养护温度+15)×24×D，同样拟合得 a_M、b_M。
  B.0.1 第3款要求试件不少于 5 组（1d、2d、3d、7d、28d），不足时照算但提示。

R3 成熟度法（B.0.4，只用于蓄热法、综合蓄热法）
  区间平均温度 T 取相邻两次读数平均值，M = Σ(T+15)×Δt（℃·h）。
  T < -15 ℃ 的区间 (T+15) 按 0 计（本工具处理，规程未规定）。
  推定强度 f = a_M·e^(-b_M/M) × 0.8（B.0.4 第4款综合蓄热法调整系数；
  蓄热法同样乘 0.8，与规程写法一致）。M = 0 时 f = 0。

R4 等效龄期法（B.0.2）
  规程表 B.0.2 的 αT 数值不内置（原表为图片，无可核对原文），
  由用户提供等效系数表（温度_C,等效系数），按温度线性插值，超范围取端点并备注。
  De = Σ αT(T)×Δt（h），D = De/24（d），f = a·e^(-b/D)，不乘 0.8。

R5 测温记录核查（log 子命令）
  - 达到临界强度前出现混凝土温度 ≤ 0 ℃ 的读数（负温养护法除外）→ 受冻风险。
  - 测温间隔（第 6.9.3 条，只看达到临界强度之前的间隔）：
    蓄热/综合蓄热 > 6 h 判超；负温养护 > 2 h 判超；加热 > 2 h 判超，
    > 1 h 且相邻两次温差 ≥ 3 ℃ 给“可能在升降温阶段”提示（第3款要求 1 h 一次）；
    暖棚法 6.9.3 未给频次，只备注。达到临界强度后不检查（第4款可停止测温）。
  - 适用范围（B.0.1）：不掺外加剂读数 > 50 ℃、掺外加剂 > 30 ℃ 备注超适用温度；
    推定强度 > 0.6×fcu 备注超 B.0.1 第2款 60% 上限，后段推定值仅供参考。
  - 拆模（第 6.9.6 条）：找最早一次同时满足推定强度 ≥ 拆模要求强度
    且混凝土温度 ≤ 5 ℃ 的读数；该次混凝土温度-气温 > 20 ℃ 时提示
    “拆模后表面应及时覆盖，缓慢冷却”。

R6 冬期起止（第 1.0.3 条）
  从头扫：第一次连续 5 天日平均气温 < 5 ℃ 的第一天为冬期开始；
  开始之后第一次连续 5 天 > 5 ℃ 的第一天为冬期解除。
  恰好 5.0 ℃ 既不算低于也不算高于，会打断连续。
  规程按多年气象资料统计划分，本工具只按用户提供的这份数据算。
"""


def build_parser():
    p = argparse.ArgumentParser(
        prog="wcc.py",
        description="冬期施工混凝土受冻临界强度 + 测温记录成熟度复核（JGJ/T 104-2011）")
    sub = p.add_subparsers(dest="cmd")

    pc = sub.add_parser("critical", help="计算受冻临界强度")
    add_common_args(pc)
    pc.set_defaults(func=cmd_critical)

    pf = sub.add_parser("fit", help="拟合附录 B 强度曲线 f = a·e^(-b/x)")
    pf.add_argument("csv", help="标准养护试件强度 CSV（列：龄期_d,强度_MPa）")
    pf.add_argument("--std-temp", type=float, default=20.0, help="标准养护温度 ℃，默认 20")
    pf.add_argument("-o", "--out", default=None, help="把曲线参数写成 json")
    pf.set_defaults(func=cmd_fit)

    pl = sub.add_parser("log", help="复核现场测温记录")
    pl.add_argument("log", help="测温记录 CSV（列：测点,时间,混凝土温度_C,气温_C）")
    add_common_args(pl)
    pl.add_argument("--curve", default=None, help="fit 输出的曲线 json（蓄热/综合蓄热必用）")
    pl.add_argument("--a", type=float, default=None, help="直接给曲线系数 a")
    pl.add_argument("--b", type=float, default=None, help="直接给曲线系数 b（以天计）")
    pl.add_argument("--std-temp", type=float, default=None,
                    help="配合 --a --b 时的标准养护温度 ℃，默认 20")
    pl.add_argument("--alpha", default=None,
                    help="等效系数表 CSV（列：温度_C,等效系数），非蓄热/综合蓄热必用")
    pl.add_argument("--admixture", action="store_true", help="掺外加剂/防冻剂")
    pl.add_argument("--strip-strength", type=float, default=None,
                    help="拆模要求强度 MPa，默认等于受冻临界强度")
    pl.add_argument("--out", required=True, help="输出目录（写 report.md、summary.csv、result.json）")
    pl.add_argument("--strict", action="store_true",
                    help="有受冻风险或间隔超规定时退出码 1")
    pl.set_defaults(func=cmd_log)

    ps = sub.add_parser("season", help="按第 1.0.3 条找冬期施工起止日")
    ps.add_argument("csv", help="日平均气温 CSV（列：日期,日平均气温_C）")
    ps.set_defaults(func=cmd_season)

    pr = sub.add_parser("rules", help="打印内置规则")
    pr.set_defaults(func=cmd_rules)

    pt = sub.add_parser("template", help="写出空白模板 CSV")
    pt.add_argument("dir", help="输出目录")
    pt.set_defaults(func=cmd_template)
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "cmd", None):
        parser.print_help()
        return 2
    try:
        return args.func(args)
    except WccError as e:
        print(e.message, file=sys.stderr)
        return e.code
    except (OSError, ValueError) as e:
        print("错误：%s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())