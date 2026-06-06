"""知乎采集器 — BaseCollector 实现"""
import json
import logging
import subprocess
from typing import Optional

from collectors.framework.base import BaseCollector, SyncResult
from collectors.framework.enums import SyncType, CollectorStatus

logger = logging.getLogger(__name__)


class ZhihuCollector(BaseCollector):
    """知乎数据采集器

    通过 autocli 拉取知乎关注用户的专栏文章。
    """

    source = "zhihu"

    def _run_autocli(self, args: list[str]) -> dict:
        """执行 autocli 命令并解析 JSON 输出"""
        cmd = ["autocli"] + args
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=60,
            )
            if result.returncode != 0:
                logger.error("autocli failed: %s", result.stderr)
                return {}
            #解析 JSON 输出
            lines = result.stdout.strip().split("\n")
            for line in lines:
                if line.startswith("{") or line.startswith("["):
                    return json.loads(line)
            return {}
        except Exception as e:
            logger.error("Failed to run %s: %s", cmd, e)
            return {}

    def fetch_followings(self) -> list[dict]:
        """返回当前关注的所有知乎用户"""
        data = self._run_autocli(["zhihu", "following", "--all", "true", "-f", "json"])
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

    def fetch_collections(
        self,
        user_token: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> tuple[list[dict], SyncResult]:
        """返回用户的所有收藏夹（支持游标分页）"""
        args = ["zhihu", "collections", user_token, "-f", "json", "--limit", str(limit)]
        if cursor:
            args.extend(["--offset", str(cursor)])
        data = self._run_autocli(args)
        if not data or not isinstance(data, list):
            return [], SyncResult(status=CollectorStatus.ERROR, error_message="autocli 调用失败")

        if len(data) == 0:
            return [], SyncResult(status=CollectorStatus.NO_MORE)

        # Read cursor from last item's _cursor field
        last_item = data[-1]
        next_cursor = last_item.get("_cursor")
        is_end = last_item.get("_is_end", True)

        # Remove internal pagination fields from items
        collections = [
            {
                "id": item.get("id", ""),
                "title": item.get("title", ""),
                "description": item.get("description", ""),
                "item_count": item.get("item_count", 0),
            }
            for item in data
        ]

        if is_end:
            return collections, SyncResult(status=CollectorStatus.NO_MORE)
        else:
            return collections, SyncResult(
                status=CollectorStatus.SUCCESS,
                cursor=next_cursor,
            )

    def fetch_collection_items(
        self,
        collection_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> tuple[list[dict], SyncResult]:
        """获取收藏夹内的所有内容（支持游标分页）"""
        args = ["zhihu", "collection_items", collection_id, "-f", "json", "--limit", str(limit)]
        if cursor:
            args.extend(["--offset", str(cursor)])
        data = self._run_autocli(args)
        if not data or not isinstance(data, list):
            return [], SyncResult(status=CollectorStatus.ERROR, error_message="autocli 调用失败")

        if len(data) == 0:
            return [], SyncResult(status=CollectorStatus.NO_MORE)

        # Read cursor from last item's _cursor field
        last_item = data[-1]
        next_cursor = last_item.get("_cursor")
        is_end = last_item.get("_is_end", True)

        # Remove internal pagination fields from items
        articles = [
            {
                "id": item.get("id", ""),
                "type": item.get("type", "unknown"),
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "excerpt": item.get("excerpt", ""),
                "voteup_count": item.get("voteup_count", 0),
                "comment_count": item.get("comment_count", 0),
                "created_at": item.get("created_time", ""),
            }
            for item in data
        ]

        if is_end:
            return articles, SyncResult(status=CollectorStatus.NO_MORE)
        else:
            return articles, SyncResult(
                status=CollectorStatus.SUCCESS,
                cursor=next_cursor,
            )

    def fetch_articles(
        self,
        user_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> tuple[list[dict], SyncResult]:
        """获取单个用户的知乎文章"""
        args = ["zhihu", "user_posts", user_id, "-f", "json", "--limit", str(limit)]
        if cursor:
            args.extend(["--offset", str(cursor)])
        data = self._run_autocli(args)
        if not data:
            return [], SyncResult(status=CollectorStatus.ERROR, error_message="autocli 调用失败")

        items = data.get("data", data.get("articles", []))
        if not items:
            return [], SyncResult(status=CollectorStatus.NO_MORE)

        articles = [
            {
                "id": item.get("id", ""),
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "excerpt": item.get("excerpt", ""),
                "created_at": item.get("created", 0),
                "updated_at": item.get("updated", 0),
                "voteup_count": item.get("voteup_count", 0),
                "comment_count": item.get("comment_count", 0),
            }
            for item in items
        ]

        is_end = data.get("paging", {}).get("is_end", True) if isinstance(data.get("paging"), dict) else True
        if is_end:
            return articles, SyncResult(status=CollectorStatus.NO_MORE)
        else:
            next_offset = str(int(cursor or 0) + limit)
            return articles, SyncResult(
                status=CollectorStatus.SUCCESS,
                cursor=next_offset,
                items_total=data.get("total", len(articles)),
            )

    def fetch_activities(
        self,
        user_token: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> tuple[list[dict], SyncResult]:
        """获取用户的动态（支持游标分页）"""
        args = ["zhihu", "activities", user_token, "-f", "json", "--limit", str(limit)]
        if cursor:
            args.extend(["--after_id", str(cursor)])
        data = self._run_autocli(args)
        if not data or not isinstance(data, list):
            return [], SyncResult(status=CollectorStatus.ERROR, error_message="autocli 调用失败")

        if len(data) == 0:
            return [], SyncResult(status=CollectorStatus.NO_MORE)

        # Read cursor from last item's _cursor field
        last_item = data[-1]
        next_cursor = last_item.get("_cursor")
        is_end = last_item.get("_is_end", True)

        # Remove internal pagination fields from items
        activities = [
            {
                "id": item.get("id", ""),
                "type": item.get("type", "unknown"),
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "excerpt": item.get("excerpt", ""),
                "voteup_count": item.get("voteup_count", 0),
                "comment_count": item.get("comment_count", 0),
                "created_at": item.get("created_time", ""),
            }
            for item in data
        ]

        if is_end:
            return activities, SyncResult(status=CollectorStatus.NO_MORE)
        else:
            return activities, SyncResult(
                status=CollectorStatus.SUCCESS,
                cursor=next_cursor,
            )
