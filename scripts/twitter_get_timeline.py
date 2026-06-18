#!/usr/bin/env python3
"""
Fetch a single page of X/Twitter home timeline via autocli.

单页抓取（不再内部翻页）。多页/断点续采由调用方（adapter）控制。

Usage:
    ./get_timeline.py --limit 50
    ./get_timeline.py --type following --limit 100
    ./get_timeline.py --limit 30 --format json
    ./get_timeline.py --limit 200 --format csv -o timeline.csv
    ./get_timeline.py --cursor DAABCgAB...  # 断点续传
    ./get_timeline.py --all                  # 一次性拉到 timeline 末尾（手动调试）
"""

import argparse
import csv
import io
import json
import subprocess
import sys
import time


# 单页最多拉多少条（autocli twitter timeline 单次返回上限 ~100）
DEFAULT_LIMIT = 20


def parse_args():
    parser = argparse.ArgumentParser(
        description="Fetch a single page of X/Twitter home timeline")
    parser.add_argument("--type", default="for-you",
                        choices=["for-you", "following"],
                        help="Timeline type (default: for-you)")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT,
                        help=f"Max tweets per autocli call (default: {DEFAULT_LIMIT})")
    parser.add_argument("--format", choices=["json", "table", "csv"],
                        default="json", help="Output format (default: json)")
    parser.add_argument("--output", "-o", type=str, default=None,
                        help="Save output to file")
    parser.add_argument("--autocli-path", default="autocli",
                        help="Path to autocli binary (default: autocli)")
    parser.add_argument("--cursor", type=str, default="",
                        help="Pagination cursor (continuation token from previous page)")
    parser.add_argument("--all", dest="fetch_all", action="store_true",
                        help="Use autocli's built-in --all mode (auto-paginate to end, "
                             "ignore --limit beyond first page). For manual debug only.")
    parser.add_argument("--retry-delay", type=int, default=10,
                        help="Seconds to wait between retries (default: 10)")
    parser.add_argument("--max-retries", type=int, default=3,
                        help="Max retries (default: 3)")
    return parser.parse_args()


def call_autocli(autocli_path, timeline_type, limit, cursor="",
                 fetch_all_mode=False, timeout=120):
    """Run autocli once and return parsed JSON tweets."""
    cmd = [
        autocli_path,
        "twitter", "timeline",
        "--type", timeline_type,
        "--format", "json",
    ]
    if fetch_all_mode:
        cmd.extend(["--all", "true"])
    else:
        cmd.extend(["--limit", str(limit)])
    if cursor:
        cmd.extend(["--cursor", cursor])

    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                timeout=timeout)
    except subprocess.TimeoutExpired:
        print("  [timeout]", file=sys.stderr)
        return None
    except FileNotFoundError:
        print(f"  [error] '{autocli_path}' not found. Is autocli installed?",
              file=sys.stderr)
        return None

    if result.returncode != 0:
        # Check if it's a browser daemon error (retryable)
        if "SecurityError" in result.stderr or "Failed to read the 'cookie'" in result.stderr:
            print("  [browser daemon error, retrying]", file=sys.stderr)
            return None
        print(f"  [error] exit code {result.returncode}", file=sys.stderr)
        stderr_clean = result.stderr.strip()
        if stderr_clean:
            # Extract the meaningful error message
            for line in stderr_clean.split("\n"):
                if "error:" in line.lower() and "WARN" not in line:
                    print(f"  {line.strip()}", file=sys.stderr)
                    break
            else:
                print(f"  {stderr_clean[:200]}", file=sys.stderr)
        return None

    if not result.stdout or not result.stdout.strip():
        print("  [empty response]", file=sys.stderr)
        return None

    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as e:
        print(f"  [json parse error] {e}", file=sys.stderr)
        return None


def fetch_page(args):
    """单次抓取一页（带重试）。返回 tweets list 或 None（彻底失败）"""
    for attempt in range(1, args.max_retries + 1):
        tweets = call_autocli(
            args.autocli_path, args.type, args.limit,
            cursor=args.cursor, fetch_all_mode=args.fetch_all,
            timeout=args.limit * 6 + 30,
        )
        if tweets is not None:
            return tweets
        if attempt < args.max_retries:
            print(f"  Retry {attempt}/{args.max_retries} "
                  f"in {args.retry_delay}s...", file=sys.stderr)
            time.sleep(args.retry_delay)
    return None


def format_table(tweets):
    if not tweets:
        return "No tweets found."

    lines = []
    for i, t in enumerate(tweets, 1):
        lines.append(f"{i:>3}. @{t['author']} ({t['name']})")
        text = t["text"][:120] + ("…" if len(t["text"]) > 120 else "")
        lines.append(f"     {text}")
        lines.append(f"     ♥ {t['likes']}  🔁 {t['retweets']}"
                      f"  💬 {t['replies']}  👁 {t.get('views') or 0}")
        lines.append(f"     {t['timestamp']}  {t['url']}")
        lines.append("")
    return "\n".join(lines)


def format_csv(tweets):
    if not tweets:
        return ""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "author", "name", "text", "likes", "retweets",
                     "replies", "views", "timestamp", "url"])
    for t in tweets:
        writer.writerow([
            t["id"], t["author"], t["name"], t["text"],
            t["likes"], t["retweets"], t["replies"],
            t.get("views", ""), t["timestamp"], t["url"],
        ])
    return buf.getvalue()


def main():
    args = parse_args()

    if args.fetch_all:
        print(f"Fetching ALL tweets from '{args.type}' timeline "
              f"(autocli --all mode)...", file=sys.stderr)
    else:
        print(f"Fetching up to {args.limit} tweets from "
              f"'{args.type}' timeline (cursor='{args.cursor[:20]}...'"
              if args.cursor else
              f"Fetching up to {args.limit} tweets from "
              f"'{args.type}' timeline (first page)...",
              file=sys.stderr)

    tweets = fetch_page(args)

    if not tweets:
        print("No tweets retrieved.", file=sys.stderr)
        sys.exit(1)

    if args.fetch_all:
        print(f"\nRetrieved {len(tweets)} tweets (auto-paginated).",
              file=sys.stderr)
    else:
        # Extract next-page cursor from last tweet for manual debugging
        next_cursor = tweets[-1].get("cursor", "") if tweets else ""
        print(f"\nRetrieved {len(tweets)} tweets. "
              f"Next-page cursor: '{next_cursor[:30]}...'"
              if next_cursor else
              f"\nRetrieved {len(tweets)} tweets. (end of timeline)",
              file=sys.stderr)

    if args.format == "json":
        output = json.dumps(tweets, ensure_ascii=False, indent=2)
    elif args.format == "csv":
        output = format_csv(tweets)
    else:
        output = format_table(tweets)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(output)
        print(f"Saved to {args.output}", file=sys.stderr)
    else:
        print(output)


if __name__ == "__main__":
    main()
