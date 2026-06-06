#!/usr/bin/env python3
"""知乎动态采集脚本

支持增量模式和全量模式：
- 增量：遇到重复内容后停止，limit 默认为 50
- 全量：遇到重复内容继续，limit 默认为 1000

注意：由于知乎 API 限制，部分用户的动态可能只能通过 creators/extra_card 接口
获取推广活动（数量有限，通常 5 条左右）。建议使用 --current-user 获取关注列表，
然后采集每个用户的动态。

用法：
    python fetch_zhihu_activities.py --user-token liu-wen-xue          # 采集指定用户的动态
    python fetch_zhihu_activities.py --current-user YOUR_TOKEN        # 采集关注列表中每个用户的动态
    python fetch_zhihu_activities.py --mode incremental               # 增量模式，遇到重复停止
    python fetch_zhihu_activities.py --mode full --limit 500 # 全量模式，limit=500
"""
import argparse
import json
import logging
import subprocess
import sys
from dataclasses import dataclass
from enum import Enum
from typing import Optional

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)


class FetchMode(Enum):
    INCREMENTAL = "incremental"
    FULL = "full"


INCREMENTAL_LIMIT = 50
FULL_LIMIT = 1000
PAGE_SIZE = 50


@dataclass
class SyncResult:
    items: list[dict]
    cursor: Optional[str]
    is_end: bool
    total: int = 0


def run_autocli(args: list[str]) -> dict:
    """执行 autocli 命令并解析 JSON 输出"""
    cmd = ["autocli"] + args
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode != 0:
            logger.error("autocli failed: %s", result.stderr)
            return {}
        output = result.stdout.strip()
        if not output:
            logger.warning("autocli returned empty output for %s", args)
            return {}
        try:
            return json.loads(output)
        except json.JSONDecodeError as e:
            # Try to find JSON in the output
            lines = output.split("\n")
            for line in lines:
                line = line.strip()
                if line.startswith("{") or line.startswith("["):
                    try:
                        return json.loads(line)
                    except:
                        continue
            logger.error("Failed to parse JSON from output: %s, error: %s", output[:200], e)
            return {}
    except Exception as e:
        logger.error("Failed to run %s: %s", cmd, e)
        return {}


def fetch_followings() -> list[dict]:
    """获取当前用户关注的所有知乎用户"""
    data = run_autocli(["zhihu", "following", "--all", "true", "-f", "json"])
    if isinstance(data, list):
        return [
            {
                "user_id": item.get("id", ""),
                "name": item.get("name", ""),
                "url_token": item.get("url_token", ""),
                "avatar": item.get("avatar_url", ""),
                "headline": item.get("headline", ""),
            }
            for item in data
        ]
    return []


def fetch_activities(
    user_token: str,
    cursor: Optional[str] = None,
    limit: int = 20,
) -> SyncResult:
    """获取用户的动态（支持游标分页）"""
    args = ["zhihu", "activities", user_token, "-f", "json", "--limit", str(limit)]
    if cursor:
        args.extend(["--after_id", str(cursor)])
    data = run_autocli(args)
    if not data or not isinstance(data, list):
        return SyncResult(items=[], cursor=None, is_end=True)

    if len(data) == 0:
        return SyncResult(items=[], cursor=None, is_end=True)

    last_item = data[-1]
    next_cursor = last_item.get("_cursor")
    is_end = last_item.get("_is_end", True)

    activities = [
        {
            "id": item.get("id", ""),
            "type": item.get("type", "unknown"),
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "excerpt": item.get("excerpt", ""),
            "voteup_count": item.get("voteup_count", 0),
            "comment_count": item.get("comment_count", 0),
            "created_time": item.get("created_time", ""),
        }
        for item in data
    ]

    return SyncResult(
        items=activities,
        cursor=next_cursor if not is_end else None,
        is_end=is_end,
    )


def fetch_activities_with_limit(
    user_token: str,
    limit: int,
    mode: FetchMode,
) -> tuple[list[dict], bool]:
    """根据 limit 和模式获取动态，遇到重复时根据模式处理

    Returns:
        (activities, stopped_by_duplicate)
    """
    all_activities: list[dict] = []
    seen_ids: set[str] = set()
    cursor: Optional[str] = None
    stopped_by_duplicate = False

    while len(all_activities) < limit:
        result = fetch_activities(user_token, cursor=cursor, limit=PAGE_SIZE)

        if not result.items:
            logger.debug("  [%s] No more items", user_token)
            break

        for item in result.items:
            item_id = item.get("id", "")
            if item_id and item_id in seen_ids:
                if mode == FetchMode.INCREMENTAL:
                    logger.info("  [%s] 遇到重复 ID=%s，停止", user_token, item_id)
                    stopped_by_duplicate = True
                    return all_activities[:limit], stopped_by_duplicate
                else:
                    logger.debug("  [%s] 重复 ID=%s，跳过", user_token, item_id)
                    continue

            if item_id:
                seen_ids.add(item_id)

            all_activities.append(item)

            if len(all_activities) >= limit:
                break

        if result.is_end or not result.cursor:
            logger.debug("  [%s] 到达末尾 is_end=%s", user_token, result.is_end)
            break

        cursor = result.cursor

    return all_activities[:limit], stopped_by_duplicate


def main():
    parser = argparse.ArgumentParser(description="知乎动态采集脚本")
    parser.add_argument(
        "--mode",
        type=str,
        choices=["incremental", "full"],
        default="full",
        help="采集模式：incremental 增量遇到重复停止，full 全量遇到重复继续",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="每个用户的动态数量上限（默认：incremental=50, full=1000）",
    )
    parser.add_argument(
        "--user-token",
        type=str,
        default=None,
        help="指定单个用户的 token，采集该用户的动态（无需关注列表）",
    )
    parser.add_argument(
        "--current-user",
        type=str,
        default=None,
        help="当前登录用户的 token（获取其关注列表后采集每个用户的动态）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅打印，不实际采集",
    )
    args = parser.parse_args()

    mode = FetchMode(args.mode)
    limit = args.limit or (INCREMENTAL_LIMIT if mode == FetchMode.INCREMENTAL else FULL_LIMIT)
    page_size = PAGE_SIZE

    logger.info("=" * 60)
    logger.info("知乎动态采集")
    logger.info("模式: %s, limit: %s, page_size: %s", mode.value, limit, page_size)
    logger.info("=" * 60)

    if args.dry_run:
        logger.info("[DRY RUN] 跳过实际采集")
        return

    # 确定要采集的用户列表
    target_users: list[dict] = []

    if args.user_token:
        # 直接指定用户 token，采集该用户的动态
        target_users = [{"url_token": args.user_token, "name": args.user_token}]
        logger.info("直接采集用户: %s", args.user_token)
    elif args.current_user:
        # 获取当前用户的关注列表
        logger.info("获取 %s 的关注列表...", args.current_user)
        followings = run_autocli([
            "zhihu", "following", args.current_user,
            "--all", "true", "-f", "json"
        ])
        if isinstance(followings, list):
            target_users = [
                {
                    "user_id": item.get("id", ""),
                    "name": item.get("name", "") or item.get("url_token", ""),
                    "url_token": item.get("url_token", ""),
                }
                for item in followings
            ]
        else:
            target_users = []
        logger.info("共关注 %d 个用户", len(target_users))

        if not target_users:
            logger.warning("未获取到关注列表，请检查是否已登录知乎 Cookie")
            sys.exit(1)
    else:
        logger.error("必须指定 --user-token 或 --current-user")
        logger.error("  --user-token: 采集指定用户的动态")
        logger.error("  --current-user: 获取该用户的关注列表后采集每个用户的动态")
        sys.exit(1)

    logger.info("将采集 %d 个用户的动态", len(target_users))

    # 采集每个用户的动态
    for i, user in enumerate(target_users, 1):
        user_token = user["url_token"]
        user_name = user.get("name", user_token)

        logger.info("[%d/%d] 采集用户: %s (%s)", i, len(target_users), user_name, user_token)

        activities, stopped = fetch_activities_with_limit(user_token, limit, mode)

        logger.info(
            "  -> 获取 %d 条动态 %s",
            len(activities),
            "(增量模式：遇到重复停止)" if stopped else "",
        )

        if activities:
            logger.debug("  前3条: %s", activities[:3])

    logger.info("=" * 60)
    logger.info("采集完成")
    logger.info("=" * 60)


if __name__ == "__main__":
    main()