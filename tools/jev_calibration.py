#!/usr/bin/env python3
"""JEV 预测与用户实际动作的离线校准

把 recommend_interactions（用户最终动作）与交互时的 JEV 预测快照对齐，
输出 Brier / AUC / ECE / 分桶校准表 / 阈值扫描。

用法：
    PYTHONPATH=. python tools/jev_calibration.py
    PYTHONPATH=. python tools/jev_calibration.py --db sqlite:///test/data/db_test.db
    PYTHONPATH=. python tools/jev_calibration.py --json
    PYTHONPATH=. python tools/jev_calibration.py --since 2026-12-01 --user default
"""
import argparse
import os
import sys
from datetime import datetime

# --db 必须在导入 core.db（模块级初始化连接）之前生效
parser = argparse.ArgumentParser(description="JEV 推荐预测校准报告")
parser.add_argument("--db", help="数据库连接串，覆盖配置中的 db（也可用环境变量 DB）")
parser.add_argument("--user", help="只统计指定用户")
parser.add_argument("--since", help="只统计该日期之后的交互，格式 YYYY-MM-DD")
parser.add_argument("--bins", type=int, default=10, help="校准分桶数，默认 10")
parser.add_argument("--json", action="store_true", help="输出 JSON 而不是表格")
args = parser.parse_args()

if args.db:
    os.environ["DB"] = args.db

from core.config import cfg  # noqa: E402
from core.db import DB  # noqa: E402
from core.recommend.calibration import build_report, dumps  # noqa: E402


def _fmt(value, digits: int = 4) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _print_table(header, rows, aligns=None):
    aligns = aligns or ["<"] * len(header)
    widths = [len(str(cell)) for cell in header]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))

    def render(row):
        return "  ".join(
            f"{str(cell):{aligns[i]}{widths[i]}}" for i, cell in enumerate(row)
        )

    print(render(header))
    print("  ".join("-" * width for width in widths))
    for row in rows:
        print(render(row))


def main() -> int:
    since = None
    if args.since:
        try:
            since = datetime.strptime(args.since, "%Y-%m-%d")
        except ValueError:
            print(f"非法日期: {args.since}（应为 YYYY-MM-DD）", file=sys.stderr)
            return 2

    session = DB.get_session()
    try:
        report = build_report(
            session,
            user_id=args.user,
            since=since,
            bins=max(2, args.bins),
        )
    finally:
        session.close()

    if args.json:
        print(dumps(report))
        return 0

    counts = report["counts"]
    metrics = report["metrics"]

    print("JEV 校准报告")
    print(f"数据库: {cfg.get('db')}")
    print(f"生成时间: {report['generated_at']}Z")
    print(
        f"主样本: {counts['samples']}（正 {counts['positives']} / 负 {counts['negatives']}）"
        f"   覆盖率: {report['coverage']:.1%}"
        f"   弱信号: {counts['weak']}"
        f"   无预测: {counts['missing_score']}"
        f"   事后重打分: {counts['post_hoc']}"
    )
    print(
        f"快照来源: 交互快照 {counts['from_snapshot']} 条 / 回退当前分数 "
        f"{counts['fallback_current_score']} 条"
    )
    print()

    print("指标")
    print(
        f"  Brier {_fmt(metrics['brier'])}   AUC {_fmt(metrics['auc'])}"
        f"   ECE {_fmt(metrics['ece'])}"
    )
    print(
        f"  平均预测 {_fmt(metrics['mean_prob'])}   实际正例率 "
        f"{_fmt(metrics['positive_rate'])}"
    )
    print()

    if report["buckets"]:
        print("分桶校准（实际正例率 - 平均预测 > 0 表示低估）")
        _print_table(
            ["区间", "样本", "平均预测", "实际正例", "偏差"],
            [
                [
                    row["range"],
                    row["count"],
                    _fmt(row["avg_prob"]),
                    _fmt(row["positive_rate"]),
                    _fmt(row["gap"]),
                ]
                for row in report["buckets"]
            ],
            aligns=["<", ">", ">", ">", ">"],
        )
        print()

    scan = report["thresholds"]["scan"]
    if scan:
        print("阈值扫描（prob >= t 判为喜欢）")
        _print_table(
            ["t", "precision", "recall", "f1", "预测正例率"],
            [
                [
                    _fmt(row["threshold"], 2),
                    _fmt(row["precision"]),
                    _fmt(row["recall"]),
                    _fmt(row["f1"]),
                    _fmt(row["predicted_positive_rate"]),
                ]
                for row in scan
            ],
            aligns=["<", ">", ">", ">", ">"],
        )
        best = report["thresholds"]["best_by_f1"]
        if best:
            print(f"  best_by_f1: t={best['threshold']:.2f} f1={_fmt(best['f1'])}")
        configured = report["thresholds"]["configured"]
        print(
            f"  当前配置 like_threshold={configured['like_threshold']:.2f} → "
            f"precision={_fmt(configured['precision'])} "
            f"recall={_fmt(configured['recall'])}"
        )
        print()

    if report["by_action"]:
        print("主样本动作分布: " + ", ".join(f"{k}={v}" for k, v in report["by_action"].items()))
    if report["weak_by_action"]:
        print("弱信号分布: " + ", ".join(f"{k}={v}" for k, v in report["weak_by_action"].items()))
    print()

    if report["warnings"]:
        print("警告")
        for warning in report["warnings"]:
            print(f"  - {warning}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
