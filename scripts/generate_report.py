#!/usr/bin/env python3
"""从 usage-status.json 生成八段固定结构的回复文字总结（纯文本）。

只读取 usage-status.json 一个数据源，不做任何网络请求、不修改任何文件。
抽取器已把归档统计与上一次运行快照写入 JSON 的 report_meta 字段。
模板内嵌在本文件，文案集中维护；替换动作全部为确定性填空与比较，不依赖模型发挥。

用法：
    python generate_report.py --json <usage-status.json 路径> --out <输出 txt 路径>
    python generate_report.py --json <路径>                      # 输出到 stdout
"""

import argparse
import io
import json
import os
import sys


# ---------- 模板：每段一个函数，占位符用 {字段}，全部为确定性填空 ----------

def fmt_int(v):
    return format(int(v or 0), ",")


def fmt_num(v, nd=2):
    return format(round(float(v or 0), nd), ",.%df" % nd)


def delta(cur, prev):
    """增量：带正负号，保留两位小数（整数用整数位）。"""
    if prev is None:
        return None
    d = round(float(cur or 0) - float(prev or 0), 2)
    if abs(d - round(d)) < 1e-9:
        d = int(round(d))
    return ("+" if d > 0 else "") + format(d, ",")


def build(d, dash_path):
    s = d.get("summary") or {}
    ask = d.get("ask_stats") or {}
    by_day = d.get("by_day") or []
    by_model_cost = d.get("by_model_cost") or []
    by_model = d.get("by_model") or []
    warns = d.get("warnings") or []
    meta = d.get("report_meta") or {}
    archive = meta.get("archive") or {}
    prev = meta.get("prev")

    co = next((w for w in warns if w.get("type") == "credit_only_days"), None)
    segments = []

    # 1 交付结论
    p1 = "看板已生成并打开预览，完整路径：{path}。本次运行使用技能版本 {ver}".format(
        path=dash_path or "（未提供看板路径）", ver=s.get("version", ""))
    if prev and prev.get("version"):
        p1 += "，上一次运行为 " + str(prev["version"])
    p1 += "。"
    segments.append(p1)

    # 2 口径定义与统计范围
    p2 = ("token 是模型输入与输出的文本计量单位，credit 为本地会话文件逐次模型调用记录中的积分值，"
          "缓存命中率按缓存输入除以总输入计算。统计起止日期：{d0} 至 {d1}。").format(
        d0=s.get("date_min", ""), d1=s.get("date_max", ""))
    segments.append(p2)

    # 3 总体数据表
    err_line = "错误数 {n}".format(n=fmt_int(s.get("total_errors")))
    if s.get("top_error_msg"):
        err_line += "；主要错误类型为「{m}」，占 {p}%".format(m=s["top_error_msg"], p=s.get("top_error_pct", 0))
    ask_line = ("单次提问 {n} 次，中位 {med} 积分，最贵 {mx} 积分，"
                "最贵的百分之十提问所占积分比例 {p}%").format(
        n=fmt_int(ask.get("count")), med=fmt_num(ask.get("median")),
        mx=fmt_num(ask.get("max")), p=ask.get("top10pct_share", 0))
    # 增量并入表格第三列：仅以下五项有上一次对比值，其余行显示「—」；零增量写「无变化」
    deltas = {}
    if prev:
        for name, key in (("请求数", "total_requests"), ("会话数", "total_sessions"),
                          ("总 token", "total_tokens"), ("总 credit", "total_credit"),
                          ("错误数", "total_errors")):
            dv = delta(s.get(key), prev.get(key))
            if dv is not None:
                deltas[name] = "无变化" if dv == "0" else dv

    rows = [
        ("请求数", fmt_int(s.get("total_requests"))),
        ("会话数", fmt_int(s.get("total_sessions"))),
        ("模型数", fmt_int(s.get("model_count"))),
        ("总 token", fmt_int(s.get("total_tokens"))),
        ("缓存命中率", "{p}%".format(p=s.get("cache_rate", 0))),
        ("总 credit", fmt_num(s.get("total_credit"))),
        ("总思考用时", "{h} 小时".format(h=fmt_num(s.get("total_thinking_hours")))),
        ("错误数", err_line.replace("错误数 ", "", 1)),
        ("单次提问", ask_line.replace("单次提问 ", "", 1)),
    ]
    if deltas:
        prev_ts = str(prev.get("generated_at") or "")[:16]
        col = ("与 " + prev_ts + " 的数据相比") if prev_ts else "与上一次运行对比"
        p3 = "总体数据：\n\n| 指标 | 数值 | " + col + " |\n| --- | --- | --- |\n" + "\n".join(
            "| {k} | {v} | {d} |".format(k=k, v=v, d=deltas.get(k, "—")) for k, v in rows)
    else:
        p3 = "总体数据：\n\n| 指标 | 数值 |\n| --- | --- |\n" + "\n".join(
            "| {k} | {v} |".format(k=k, v=v) for k, v in rows)
    segments.append(p3)

    # 5 模型花费表（按 credit 降序）+ credit 为零模型 + by_model 口径说明
    cost_sorted = sorted(by_model_cost, key=lambda m: -(m.get("credit") or 0))
    p5 = "模型花费（按 credit 降序）：\n\n| 模型 | credit | 每百万 token 积分 |\n| --- | --- | --- |\n"
    p5 += "\n".join("| {m} | {c} | {r} |".format(
        m=m.get("model", ""), c=fmt_num(m.get("credit")), r=fmt_num(m.get("credit_per_million")))
        for m in cost_sorted)
    zero_names = [m.get("model", "") for m in cost_sorted if m.get("zero_credit")]
    p5 += "\n\ncredit 为零的模型：{z}。".format(z="、".join(zero_names) if zero_names else "无")
    segments.append(p5)

    # 6 近期日数据（末尾七个有每日汇总记录的日期）
    recent = by_day[-7:]
    p6 = "最近七个有每日汇总记录的日期：\n\n| 日期 | 请求数 | 积分 | 错误数 | 会话数 |\n| --- | --- | --- | --- | --- |\n"
    p6 += "\n".join("| {dt} | {rq} | {cr} | {er} | {ss} |".format(
        dt=b.get("date", ""), rq=fmt_int(b.get("requests")), cr=fmt_num(b.get("credit")),
        er=fmt_int(b.get("errors")), ss=fmt_int(b.get("sessions"))) for b in recent)
    zero_req_days = [b.get("date", "") for b in recent if not b.get("requests") and b.get("credit")]
    if zero_req_days:
        p6 += ("\n\n{ds} 归档中请求数为零但积分非零，积分来自本地会话文件的逐次调用明细，"
               "按调用时间归日。").format(ds="、".join(zero_req_days))
    segments.append(p6)

    # 7 数据完整性
    p7 = ("归档合并 {ar} 条，其中 {cl} 条的单次请求记录已被清理。").format(
        ar=fmt_int(archive.get("total")), cl=fmt_int(archive.get("cleaned")))
    if co:
        p7 += ("token 明细被删除 {n} 天，对应积分 {amt}，占全部积分的 {pct}%。").format(
            n=fmt_int(co.get("count")), amt=fmt_num(co.get("amount")), pct=co.get("pct", 0))
    segments.append(p7)

    # 8 产物列表
    p8 = ("产物列表：\nusage-status.json\nusage-status.js\nchart.umd.min.js\n"
          "usage-full-<时间戳>.csv\nusage-full-<时间戳>.xlsx")
    segments.append(p8)

    return "\n\n".join(segments) + "\n"


def main():
    ap = argparse.ArgumentParser(description="从 usage-status.json 生成八段文字总结")
    ap.add_argument("--json", required=True, help="usage-status.json 路径")
    ap.add_argument("--dashboard", default=None, help="看板 HTML 路径；提供时在同目录写同名 .md")
    ap.add_argument("--out", default=None, help="额外写入的 txt 路径（可选）")
    args = ap.parse_args()

    with io.open(args.json, encoding="utf-8") as f:
        d = json.load(f)
    text = build(d, args.dashboard)

    # 与看板同名的 md，落在看板同目录
    if args.dashboard:
        md_path = os.path.splitext(args.dashboard)[0] + ".md"
        with io.open(md_path, "w", encoding="utf-8") as f:
            f.write(text)
        sys.stderr.write("报告已写入：" + md_path + "\n")

    if args.out:
        with io.open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        sys.stderr.write("报告已写入：" + args.out + "\n")

    # 正文始终走 stdout，便于原样贴进回复；提示信息走 stderr，不混入正文
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
