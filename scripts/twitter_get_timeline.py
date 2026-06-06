#!/usr/bin/env python3
"""
Fetch X/Twitter home timeline via autocli with cursor-based pagination.

Supports for-you and following tabs. Handles pagination in Python by
calling autocli multiple times with cursor values, which is more
reliable than the adapter's built-in --all mode.

Usage:
    ./get_timeline.py --limit 50
    ./get_timeline.py --type following --limit 100
    ./get_timeline.py --limit 30 --format json
    ./get_timeline.py --limit 200 --format csv -o timeline.csv
"""

import argparse
import csv
import io
import json
import subprocess
import sys
import time


# Number of tweets per autocli call. Twitter API max is ~100.
PAGE_SIZE = 20


def parse_args():
    parser = argparse.ArgumentParser(
        description="Fetch X/Twitter home timeline with pagination")
    parser.add_argument("--type", default="for-you",
                        choices=["for-you", "following"],
                        help="Timeline type (default: for-you)")
    parser.add_argument("--limit", type=int, default=20,
                        help="Number of tweets to fetch (default: 20)")
    parser.add_argument("--format", choices=["json", "table", "csv"],
                        default="json", help="Output format (default: json)")
    parser.add_argument("--output", "-o", type=str, default=None,
                        help="Save output to file")
    parser.add_argument("--autocli-path", default="autocli",
                        help="Path to autocli binary (default: autocli)")
    parser.add_argument("--page-size", type=int, default=PAGE_SIZE,
                        help=f"Tweets per page (default: {PAGE_SIZE})")
    parser.add_argument("--retry-delay", type=int, default=10,
                        help="Seconds to wait between retries (default: 10)")
    parser.add_argument("--max-retries", type=int, default=3,
                        help="Max retries per page (default: 3)")
    return parser.parse_args()


def call_autocli(autocli_path, timeline_type, limit, cursor="", timeout=120):
    """Run autocli once and return parsed JSON tweets."""
    cmd = [
        autocli_path,
        "twitter", "timeline",
        "--type", timeline_type,
        "--limit", str(limit),
        "--format", "json",
    ]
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


def fetch_all(args):
    """Fetch tweets with cursor-based pagination."""
    all_tweets = []
    cursor = ""
    page = 0

    while len(all_tweets) < args.limit:
        remaining = args.limit - len(all_tweets)
        page_size = min(args.page_size, remaining)
        page += 1

        print(f"  Page {page}: fetching up to {page_size} tweets...",
              file=sys.stderr)

        tweets = None
        for attempt in range(1, args.max_retries + 1):
            tweets = call_autocli(
                args.autocli_path, args.type, page_size,
                cursor=cursor, timeout=args.page_size * 6 + 30,
            )
            if tweets is not None:
                break
            if attempt < args.max_retries:
                print(f"    Retry {attempt}/{args.max_retries} "
                      f"in {args.retry_delay}s...", file=sys.stderr)
                time.sleep(args.retry_delay)

        if tweets is None:
            print(f"  Failed to fetch page {page} after "
                  f"{args.max_retries} attempts.", file=sys.stderr)
            break

        if not tweets:
            print("  No tweets returned, ending pagination.",
                  file=sys.stderr)
            break

        # Extract cursor from last tweet
        last_cursor = tweets[-1].get("cursor", "") if tweets else ""
        all_tweets.extend(tweets)

        print(f"  Got {len(tweets)} tweets (total: {len(all_tweets)}).",
              file=sys.stderr)

        # Check if there are more pages
        if not last_cursor:
            print("  No cursor for next page, ending pagination.",
                  file=sys.stderr)
            break

        # Check if we got fewer tweets than requested (end of timeline)
        if len(tweets) < page_size:
            print("  Page incomplete, assuming end of timeline.",
                  file=sys.stderr)
            break

        cursor = last_cursor

        # Brief pause between pages
        if len(all_tweets) < args.limit:
            time.sleep(1)

    return all_tweets[:args.limit]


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

    print(f"Fetching {args.limit} tweets from "
          f"'{args.type}' timeline (page size: {args.page_size})...",
          file=sys.stderr)

    tweets = fetch_all(args)

    if not tweets:
        print("No tweets retrieved.", file=sys.stderr)
        sys.exit(1)

    print(f"\nRetrieved {len(tweets)} tweets total.", file=sys.stderr)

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
