"""Bilibili 收藏夹采集器

通过 autocli 拉取 B站用户所有收藏夹及其内容。
依赖 Chrome 浏览器 + autocli 扩展（复用登录态，无需 API Key）。
"""
import json
import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.exc import IntegrityError

from collectors.framework.base import BaseCollector, SyncResult
from collectors.framework.autocli import run_autocli
from collectors.framework.enums import SyncType, CollectorStatus
from core.recommend.models import RecommendContent, RecommendSource
from core.database import DB

logger = logging.getLogger(__name__)

INCREMENTAL_LIMIT = 50
# 全量无硬上限：之前 500 会截断大收藏夹（默认收藏夹 1078 条会丢 578 条）。
# 10000 远大于合理收藏夹大小，又避免 None 引发 `len < None` 的 TypeError。
FULL_LIMIT = 10000
PAGE_SIZE = 20

# B 站收藏夹中视频被删除/失效时，title 会被占位成下列值之一。
# 这些条目入库后点开就是 B 站"出错啦"页面，影响推荐质量。
# 在采集侧过滤，避免脏数据进 recommend_contents。
BILI_INVALID_TITLE_BLACKLIST = frozenset({
    "已失效视频",
    "视频已失效",
    "已删除",
    "视频已删除",
    "该视频已被删除",
})


class BilibiliFavoriteCollector(BaseCollector):
    """B站收藏夹数据采集器

   采集流程：
    1. 获取当前用户所有收藏夹列表（favorite-folders）
    2. 遍历每个收藏夹，获取其内容（favorite-items）
    3. 增量模式：每个收藏夹按 created_at >上次同步时间过滤
    4. 全量模式：获取所有内容
    """

    source = "bilibili"

    def fetch_followings(self) -> list[dict]:
        """返回关注的用户列表（B站收藏夹采集器不使用此方法）"""
        # B站收藏夹采集器不关注用户，直接返回空列表
        return []

    def fetch_articles(
        self,
        user_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ):
        """获取单个用户的文章列表（B站收藏夹采集器不使用此方法）"""
        return [], SyncResult(status=CollectorStatus.NO_MORE)

    def _run_autocli(self, args: list[str]) -> list[dict]:
        """执行 autocli 命令并解析 JSON 输出

        autocli 的 JSON 输出可能是单行或格式化的多行 JSON。
        必须解析整个 stdout，不能只取第一个 [/{ 开头的行（否则遇到
        `[` 单字符成行的情况会 json.loads 失败）。

        瞬时 flake（`Tab no longer exists` / `Failed to fetch`）由
        `collectors.framework.autocli.run_autocli` 指数退避重试兜底。
        """
        try:
            returncode, stdout, stderr = run_autocli(args, timeout=120)
            if returncode != 0:
                logger.error("autocli failed: %s", stderr)
                return []
            payload = stdout.strip()
            if not payload:
                return []
            parsed = json.loads(payload)
            # 兼容 autocli 包一层 {"data": [...]} 的情况
            if isinstance(parsed, dict) and "data" in parsed and isinstance(parsed["data"], list):
                return parsed["data"]
            if isinstance(parsed, list):
                return parsed
            logger.warning("autocli returned non-list JSON: %s", type(parsed))
            return []
        except json.JSONDecodeError as e:
            logger.error(
                "autocli stdout not valid JSON: %s | head=%r",
                e, payload[:200] if payload else "",
            )
            return []
        except Exception as e:
            logger.error("Failed to run %s: %s", args, e)
            return []

    def fetch_folders(self) -> list[dict]:
        """获取当前用户的所有收藏夹列表

        Note: 适配器为 B站官方 API 版（B站 /x/v3/fav/folder/created/list-all），
        单次调用返回全部收藏夹（无翻页），只需传 -f json 即可，--limit 仅作为
        客户端裁剪上限。
        """
        data = self._run_autocli([
            "bilibili", "favorite-folders",
            "-f", "json",
            "--limit", "1000",
        ])
        if not isinstance(data, list):
            logger.warning("fetch_folders returned non-list: %s", type(data))
            return []
        return [
            {
                "id": item.get("id") or item.get("media_id"),
                "title": item.get("title", ""),
                "media_id": item.get("media_id"),
                "count": item.get("count", 0),
                "created_at": item.get("created_at", ""),
            }
            for item in data
            if item.get("id") or item.get("media_id")
        ]

    def fetch_folder_items(
        self,
        folder_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> tuple[list[dict], SyncResult]:
        """获取指定收藏夹内的所有内容（支持分页）"""
        args = [
            "bilibili", "favorite-items", str(folder_id),
            "-f", "json",
            "--limit", str(limit),
        ]
        if cursor:
            args.extend(["--offset", str(cursor)])
        data = self._run_autocli(args)
        if not isinstance(data, list):
            return [], SyncResult(
                status=CollectorStatus.ERROR,
                error_message="autocli 调用失败"
            )
        if len(data) == 0:
            return [], SyncResult(status=CollectorStatus.NO_MORE)

        items = []
        for item in data:
            items.append({
                "id": item.get("id", ""),
                "type": item.get("type", "video"),
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "cover": item.get("cover", ""),
                "author": item.get("author", ""),
                "created_at": item.get("created_at", ""),
            })

        last_item = data[-1]
        next_cursor = last_item.get("_cursor")
        is_end = last_item.get("_is_end", True)

        if is_end:
            return items, SyncResult(status=CollectorStatus.NO_MORE)
        else:
            return items, SyncResult(
                status=CollectorStatus.SUCCESS,
                cursor=next_cursor,
            )

    def sync(self, sync_type: SyncType) -> SyncResult:
        """采集入口：遍历收藏夹 → 逐收藏夹采集内容

        Args:
            sync_type: FULL（全量）或 INCREMENTAL（增量）

        Returns:
            SyncResult: 采集结果
        """
        limit = INCREMENTAL_LIMIT if sync_type == SyncType.INCREMENTAL else FULL_LIMIT
        total_fetched = 0
        new_count = 0
        last_status = CollectorStatus.SUCCESS
        last_error: Optional[str] = None

        db = DB.get_session()

        # 获取或创建 Bilibili source
        source = db.query(RecommendSource).filter_by(name="bilibili").first()
        if not source:
            source = RecommendSource(
                name="bilibili",
                source_type="autocli",
                url="bilibili",
                enabled=True,
            )
            db.add(source)
            db.commit()

        # 获取收藏夹列表
        folders = self.fetch_folders()
        if not folders:
            logger.info("收藏夹列表为空，跳过采集")
            db.close()
            return SyncResult(status=CollectorStatus.NO_MORE, items_fetched=0)

        logger.info("开始采集 %d 个收藏夹，模式=%s，限制=%d/收藏夹",
                    len(folders), sync_type.value, limit)

        for folder in folders:
            folder_id = str(folder.get("id") or folder.get("media_id"))
            folder_name = folder.get("title", "")
            if not folder_id:
                continue

            logger.debug("采集收藏夹: %s (id=%s)", folder_name, folder_id)

            folder_items, stopped = self._fetch_folder_items_with_limit(
                db, source.id, folder_id, folder_name, limit, sync_type
            )

            new_count += len(folder_items)
            total_fetched += len(folder_items)

            if stopped:
                if sync_type == SyncType.INCREMENTAL:
                    logger.info("收藏夹 %s 增量模式遇重复停止", folder_name)
                    last_status = CollectorStatus.DUPLICATE
                    break
                else:
                    logger.debug("收藏夹 %s 全量模式遇重复，继续下一个", folder_name)

        db.close()
        return SyncResult(
            status=last_status,
            items_fetched=new_count,
            error_message=last_error,
        )

    def _fetch_folder_items_with_limit(
        self,
        db,
        source_id: int,
        folder_id: str,
        folder_name: str,
        limit: int,
        sync_type: SyncType,
    ) -> tuple[list[dict], bool]:
        """获取单个收藏夹的内容，支持限制和重复检测

        Returns:
            (items, stopped_by_duplicate)
        """
        all_items: list[dict] = []
        seen_urls: set[str] = set()
        cursor: Optional[str] = None
        stopped_by_duplicate = False

        while len(all_items) < limit:
            page_items, page_result = self.fetch_folder_items(
                folder_id, cursor=cursor, limit=PAGE_SIZE,
            )

            if not page_items:
                break

            for item in page_items:
                url = item.get("url", "").strip()
                if not url:
                    continue

                # URL 去重
                if url in seen_urls:
                    if sync_type == SyncType.INCREMENTAL:
                        logger.debug("收藏夹 %s 遇到重复 URL=%s，停止", folder_name, url)
                        stopped_by_duplicate = True
                        return all_items[:limit], stopped_by_duplicate
                    else:
                        logger.debug("收藏夹 %s 重复 URL=%s，跳过", folder_name, url)
                        continue

                seen_urls.add(url)

                # 增量模式：按 created_at 过滤
                if sync_type == SyncType.INCREMENTAL:
                    created_at = item.get("created_at", "")
                    if created_at:
                        # 检查是否早于上次同步时间
                        # TODO: 实现增量时间过滤逻辑
                        pass

                # 保存到数据库
                saved = self._save_item(db, source_id, folder_id, folder_name, item)
                if saved:
                    all_items.append(item)

                if len(all_items) >= limit:
                    break

            if (
                page_result.status == CollectorStatus.NO_MORE
                or not page_result.cursor
            ):
                break

            cursor = page_result.cursor

        return all_items[:limit], stopped_by_duplicate

    def _save_item(
        self,
        db,
        source_id: int,
        folder_id: str,
        folder_name: str,
        item_data: dict,
    ) -> bool:
        """保存单条收藏内容到数据库

        Returns:
            True=成功写入, False=跳过（已存在或写入失败）
        """
        url = item_data.get("url", "").strip()
        if not url:
            return False

        # 过滤 B 站失效视频：title 占位成 "已失效视频" 等黑名单值的条目
        # 跳过后不入库，避免推荐卡片点开跳到 B 站"出错啦"页面
        title = (item_data.get("title") or "").strip()
        if title in BILI_INVALID_TITLE_BLACKLIST:
            logger.info(
                "跳过 B 站失效视频: folder=%s url=%s title=%r",
                folder_name, url, title,
            )
            return False

        # URL 去重
        exists = db.query(
            db.query(RecommendContent)
            .filter(RecommendContent.url == url)
            .exists()
        ).scalar()
        if exists:
            return False

        # 解析发布时间
        published_at = None
        ts = item_data.get("created_at", "")
        if ts:
            try:
                published_at = datetime.fromisoformat(ts.replace('Z', '+00:00'))
            except ValueError:
                pass

        # 构建标签
        import json as json_lib
        tags = json_lib.dumps([
            "bilibili",
            "favorite",
            item_data.get("type", "video"),
            folder_name,
        ])

        record = RecommendContent(
            source_id=source_id,
            source_type="bilibili",
            source_name=folder_name,
            title=item_data.get("title", ""),
            url=url,
            description=item_data.get("description", ""),
            author=item_data.get("author", ""),
            published_at=published_at,
            thumbnail=item_data.get("cover", ""),
            tags=tags,
        )
        db.add(record)
        try:
            db.commit()
            return True
        except IntegrityError:
            db.rollback()
            return False
        except Exception as e:
            db.rollback()
            logger.error("保存收藏内容失败: %s", e)
            return False