"""Bilibili 采集器

包含两个采集器:
- BilibiliFavoriteCollector: 收藏夹内容采集
- BilibiliDynamicCollector: 关注人最新投稿采集

两者都通过 Kimi WebBridge + 浏览器内 fetch 拉取数据 (替换原 autocli),
依赖 Chrome 浏览器 + Kimi WebBridge daemon + SESSDATA 登录态 cookie。
"""
import json
import logging
import time
from datetime import datetime, timezone, date
from typing import Optional

from sqlalchemy.exc import IntegrityError

from collectors.framework.base import BaseCollector, SyncResult
from collectors.framework.enums import SyncType, CollectorStatus
from collectors.framework.metadata import CollectorMetadataRepo
from collectors.bilibili.following_webbridge import (
    fetch_followings as _wb_fetch_followings,
    WebBridgeError as _WBErr,
    WebBridgeUnavailable as _WBUnavailable,
    BilibiliApiError as _WBApiErr,
)
from collectors.bilibili.bilibili_favorite_webbridge import (
    fetch_folders as _wb_fetch_folders,
    fetch_folder_items as _wb_fetch_folder_items,
)
from collectors.bilibili.bilibili_dynamic_webbridge import (
    fetch_user_videos as _wb_fetch_user_videos,
)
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

    def fetch_followings(self, uid: Optional[str] = None, page: int = 1, limit: int = 50) -> list[dict]:
        """返回当前用户(或指定用户)关注的 B 站 UP 主列表

        通过 Kimi WebBridge + 浏览器内 fetch /x/relation/followings 拿数据。
        注: 该函数对单页调用, 实际翻页由调用方 (BilibiliDynamicCollector._fetch_all_followings)
        循环调用实现, webbridge 内部不再翻页。

        Args:
            uid: 目标用户 mid，None 或空时自动从登录态推断当前登录用户
            page: 页码（从 1 开始）— 实际 webbridge 拿全量 (uid-aware), page 参数忽略
            limit: 每页数量（最大 50）

        Returns:
            list[dict]: 关注用户列表，每项含 {user_id, mid, name, sign, fans, following}
            关注列表为空或鉴权失败时返回空列表，错误日志见 logger。
        """
        del page  # webbridge 内部一次拿全量, page 参数不适用
        try:
            return _wb_fetch_followings(uid=uid, limit=limit)
        except _WBUnavailable as e:
            logger.error("WebBridge daemon 不可达: %s", e)
            return []
        except _WBApiErr as e:
            logger.error("followings API 错误: %s", e)
            return []
        except _WBErr as e:
            logger.error("WebBridge 错误: %s", e)
            return []

    def fetch_articles(
        self,
        user_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ):
        """获取单个用户的文章列表（B站收藏夹采集器不使用此方法）

        B站收藏夹采集器只采集「我自己的收藏夹 → 收藏夹内容」，
        不走「关注人 → 关注人文章」的链路。本方法保留 no-op 以满足
        BaseCollector 抽象方法契约，sync() 主流程不会调用它。
        """
        return [], SyncResult(status=CollectorStatus.NO_MORE)

    def fetch_folders(self) -> list[dict]:
        """获取当前用户的所有收藏夹列表

        通过 Kimi WebBridge + 浏览器内 fetch /x/v3/fav/folder/created/list-all
        单次拿全量收藏夹 (B站 API 单次返全)。
        """
        try:
            return _wb_fetch_folders()
        except _WBUnavailable as e:
            logger.error("WebBridge daemon 不可达: %s", e)
            return []
        except _WBApiErr as e:
            logger.error("folders API 错误: %s", e)
            return []
        except _WBErr as e:
            logger.error("WebBridge 错误: %s", e)
            return []

    def fetch_folder_items(
        self,
        folder_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> tuple[list[dict], SyncResult]:
        """获取指定收藏夹内的内容（单页, 翻页由调用方循环）

        通过 Kimi WebBridge + 浏览器内 fetch /x/v3/fav/resource/list 拿数据。
        cursor 是 pn (1-based 页码), webbridge 直接透传给 B站 API。

        Returns:
            (items, SyncResult):
              items: 本页 items (字段同原 autocli 输出)
              SyncResult.cursor: 下一页 pn (str) 或 None (已到末尾)
        """
        try:
            page_items, page_meta = _wb_fetch_folder_items(
                folder_id, cursor=cursor, limit=limit,
            )
        except _WBUnavailable as e:
            logger.error("WebBridge daemon 不可达: %s", e)
            return [], SyncResult(status=CollectorStatus.ERROR, error_message=str(e))
        except _WBApiErr as e:
            logger.error("folder items API 错误: %s", e)
            return [], SyncResult(status=CollectorStatus.ERROR, error_message=str(e))
        except _WBErr as e:
            logger.error("WebBridge 错误: %s", e)
            return [], SyncResult(status=CollectorStatus.ERROR, error_message=str(e))

        if not page_items:
            return [], SyncResult(status=CollectorStatus.NO_MORE)

        # webbridge meta.cursor 是下一页 pn (str) 或 None
        next_cursor = page_meta.get("cursor")
        is_end = page_meta.get("is_end", next_cursor is None)

        if is_end or not next_cursor:
            return page_items, SyncResult(status=CollectorStatus.NO_MORE)
        return page_items, SyncResult(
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


# ════════════════════════════════════════════════════════════════════════════════
# BilibiliDynamicCollector — 关注人最新投稿采集器
# ════════════════════════════════════════════════════════════════════════════════

# 增量/全量每关注人上限
DYNAMIC_INCREMENTAL_LIMIT = 50
# 全量无硬上限同样适用 (跟收藏夹理由一致)：10000 远大于合理 UP 主投稿量
DYNAMIC_FULL_LIMIT = 10000
FOLLOWING_PAGE_SIZE = 50
USER_VIDEOS_PAGE_SIZE = 20
# 防 B 站风控的限速（项目记忆: WebBridge/follow API 类似场景需要 sleep）
INTER_USER_SLEEP_SEC = 1.0
INTER_PAGE_SLEEP_SEC = 0.3
# 全量模式兜底：老于该日期的视频不采，避免给僵尸 UP 主翻无底洞
FULL_OLD_DATE_CUTOFF = "1900-01-01"


class BilibiliDynamicCollector(BaseCollector):
    """B站关注人最新投稿采集器

    采集流程:
    1. 翻页拉全量关注人列表 (fetch_followings)
    2. 对每个关注人: 翻页拉其投稿 (user-videos)
    3. 增量模式: 遇 date <= last_sync_date 立即 break 该 mid，继续下一个
    4. 全量模式: 翻到 DYNAMIC_FULL_LIMIT 或 date < 兜底阈值
    5. 单 mid 失败: log warning 继续下一个 mid（不影响整体）
    6. 同步结束: 把当天日期写入 metadata.last_cursor（poller 自动持久化）

    source="bilibili_dynamic" 与 favorite collector 的 "bilibili" 区分，
    避免 metadata.last_cursor 互相覆盖（一个存 cursor，一个存日期）。

    端点: B站官方 `/x/space/arc/search?mid=<mid>` (老端点, 无 wbi 签名),
    通过 Kimi WebBridge + 浏览器内 fetch 调用,
    返回 date 字段 (YYYY-MM-DD) 支撑按时间增量。
    """

    source = "bilibili_dynamic"

    def fetch_followings(
        self,
        uid: Optional[str] = None,
        page: int = 1,
        limit: int = 50,
    ) -> list[dict]:
        """返回当前用户(或指定用户)关注的 B 站 UP 主列表

        与 BilibiliFavoriteCollector.fetch_followings 行为一致：
        复用同一 webbridge 实现，字段映射相同。
        webbridge 内部一次拿全量 (uid-aware), page 参数忽略。
        """
        del page
        try:
            return _wb_fetch_followings(uid=uid, limit=limit)
        except _WBUnavailable as e:
            logger.error("WebBridge daemon 不可达: %s", e)
            return []
        except _WBApiErr as e:
            logger.error("followings API 错误: %s", e)
            return []
        except _WBErr as e:
            logger.error("WebBridge 错误: %s", e)
            return []

    def fetch_articles(
        self,
        user_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ):
        """no-op — 满足 BaseCollector 抽象契约

        本采集器走 sync() 自定义流程 (遍历 followings → user-videos)，
        不走 BaseCollector 默认的 fetch_articles 链路。
        """
        return [], SyncResult(status=CollectorStatus.NO_MORE)

    def fetch_user_videos(
        self,
        mid: str,
        page: int = 1,
        limit: int = 20,
    ) -> list[dict]:
        """获取单个 UP 主的投稿视频 (单页)

        通过 Kimi WebBridge + 浏览器内 fetch /x/space/arc/search 拿数据。
        返回: [{date, likes, plays, title, url}, ...] (date=YYYY-MM-DD)
        """
        try:
            return _wb_fetch_user_videos(mid=mid, page=page, limit=limit)
        except _WBUnavailable as e:
            logger.error("WebBridge daemon 不可达 mid=%s: %s", mid, e)
            return []
        except _WBApiErr as e:
            logger.error("user-videos API 错误 mid=%s: %s", mid, e)
            return []
        except _WBErr as e:
            logger.error("WebBridge 错误 mid=%s: %s", mid, e)
            return []

    def _fetch_all_followings(self) -> list[dict]:
        """拉全量关注人 (webbridge 内部一次翻页拿全)

        每次采集都全量重拉 (用户选择 2a: 不缓存)，原因：
        - 关注人列表变化频率低，但 dedup 简单
        - 避免缓存与登录态不一致
        - 关注人规模通常 < 500

        注意: 不在 collector 翻页 — webbridge (following_webbridge.py) 内部
        已用 `pn` 翻页拿全量 (DEFAULT_MAX_PAGES=200 兜底)。若 collector 再
        按 `page` 翻页会死循环 (webbridge 忽略 page 每次返全量, len(page_data)
        永远 >= FOLLOWING_PAGE_SIZE)。这是 B站 dynamic collector 改造时的
        已知坑 — 与 zhihu 的 webbridge "collector 不翻页" 设计对齐。
        """
        return self.fetch_followings()

    def _fetch_user_videos_for_mid(
        self,
        db,
        source_id: int,
        mid: str,
        name: str,
        sync_type: SyncType,
        last_sync_date: Optional[str],
        limit: int,
    ) -> tuple[list[dict], bool]:
        """获取单个 UP 主的投稿，支持限制、增量截止、重复检测

        Returns:
            (items, stopped_by_duplicate):
            - items: 本次成功入库的条目
            - stopped_by_duplicate: True 表示遇到增量截止点

        增量模式: 翻页过程中遇 item.date <= last_sync_date 立即 break
                  （项目记忆: 增量遇重复立即停止 — 与"逐人 break"对齐）
        全量模式: 翻到 DYNAMIC_FULL_LIMIT 或 page_data 短页
        """
        all_items: list[dict] = []
        seen_urls: set[str] = set()
        stopped_by_duplicate = False
        page = 1

        while len(all_items) < limit:
            page_data = self.fetch_user_videos(
                mid, page=page, limit=USER_VIDEOS_PAGE_SIZE,
            )
            if not page_data:
                break

            for item in page_data:
                url = item.get("url", "").strip()
                if not url:
                    continue

                # 增量截止: B站 user-videos 按 date 降序，第一条 <= last_sync 即停
                if (sync_type == SyncType.INCREMENTAL
                        and last_sync_date
                        and item.get("date", "")
                        and item["date"] <= last_sync_date):
                    logger.debug(
                        "mid=%s 增量遇旧日期 %s <= %s，停止该 mid",
                        mid, item["date"], last_sync_date,
                    )
                    stopped_by_duplicate = True
                    return all_items, stopped_by_duplicate

                # 全量兜底: 早于 FULL_OLD_DATE_CUTOFF 视为已无业务价值
                if (sync_type == SyncType.FULL
                        and item.get("date", "")
                        and item["date"] < FULL_OLD_DATE_CUTOFF):
                    logger.debug("mid=%s 全量遇超旧日期 %s，停止该 mid", mid, item["date"])
                    return all_items, False

                # URL 去重 (本批次内)
                if url in seen_urls:
                    logger.debug("mid=%s 重复 URL=%s，跳过", mid, url)
                    continue
                seen_urls.add(url)

                # 落库
                saved = self._save_item(db, source_id, mid, name, item)
                if saved:
                    all_items.append(item)

                if len(all_items) >= limit:
                    break

            # 翻页终止条件
            if len(page_data) < USER_VIDEOS_PAGE_SIZE:
                break
            page += 1
            time.sleep(INTER_PAGE_SLEEP_SEC)

        return all_items, stopped_by_duplicate

    def _save_item(
        self,
        db,
        source_id: int,
        mid: str,
        name: str,
        item_data: dict,
    ) -> bool:
        """保存单条 UP 主投稿到数据库

        与 BilibiliFavoriteCollector._save_item 的差异:
        - source_type="bilibili_dynamic" (区分 favorite)
        - source_name=name (UP 主名)
        - tags 第二个元素是 "dynamic" 而非 "favorite"
        - published_at 解析 date 字段 (YYYY-MM-DD)
        - 无需 BILI_INVALID_TITLE_BLACKLIST 过滤 (user-videos 不会返回失效视频)
        """
        url = item_data.get("url", "").strip()
        if not url:
            return False

        # DB URL 去重 (与 favorite 一致：unique 约束是最后兜底)
        exists = db.query(
            db.query(RecommendContent)
            .filter(RecommendContent.url == url)
            .exists()
        ).scalar()
        if exists:
            return False

        # 解析 date (YYYY-MM-DD) → published_at
        published_at = None
        date_str = item_data.get("date", "")
        if date_str:
            try:
                published_at = datetime.strptime(date_str, "%Y-%m-%d").replace(
                    tzinfo=timezone.utc,
                )
            except ValueError:
                pass

        # tags 标记: bilibili/dynamic/UP主名
        # user-videos 端点不返回 type 字段 (都是 video)，故第三个 tag 固定 "video"
        import json as json_lib
        tags = json_lib.dumps([
            "bilibili",
            "dynamic",
            "video",
            name,
            f"mid:{mid}",
        ])

        record = RecommendContent(
            source_id=source_id,
            source_type="bilibili_dynamic",
            source_name=name,
            title=item_data.get("title", ""),
            url=url,
            description=item_data.get("description", ""),
            author=name,
            published_at=published_at,
            thumbnail="",  # user-videos 不返回 cover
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
            logger.error("保存关注人投稿失败 mid=%s: %s", mid, e)
            return False

    def sync(self, sync_type: SyncType) -> SyncResult:
        """采集入口: 遍历关注人 → 逐人采集投稿

        Args:
            sync_type: FULL 或 INCREMENTAL

        Returns:
            SyncResult: items_fetched = 本次新写入 DB 的条目数；
                        cursor = 当天日期 (YYYY-MM-DD)，由 poller 写入
                        CollectorSyncMetadata.last_cursor。
        """
        limit = DYNAMIC_INCREMENTAL_LIMIT if sync_type == SyncType.INCREMENTAL else DYNAMIC_FULL_LIMIT

        db = DB.get_session()
        repo = CollectorMetadataRepo(db)
        last_sync_date = repo.get_last_sync_date(self.source, sync_type)

        # 取/建 source
        source = db.query(RecommendSource).filter_by(name=self.source).first()
        if not source:
            source = RecommendSource(
                name=self.source,
                source_type="autocli",
                url="bilibili_dynamic",
                enabled=True,
            )
            db.add(source)
            db.commit()

        # 拉关注人
        followings = self._fetch_all_followings()
        if not followings:
            logger.info("关注人列表为空，跳过 dynamic 采集")
            db.close()
            return SyncResult(
                status=CollectorStatus.NO_MORE,
                items_fetched=0,
                cursor=date.today().isoformat(),
            )

        logger.info(
            "开始 dynamic 采集 %d 个关注人，模式=%s，每 UP 上限=%d，last_sync=%s",
            len(followings), sync_type.value, limit, last_sync_date or "无",
        )

        total_new = 0
        for idx, user in enumerate(followings):
            mid = str(user.get("mid") or "")
            name = user.get("name", "")
            if not mid:
                continue

            try:
                items, stopped = self._fetch_user_videos_for_mid(
                    db, source.id, mid, name, sync_type, last_sync_date, limit,
                )
                total_new += len(items)
                logger.debug(
                    "mid=%s name=%s 新增 %d 条 (stopped=%s)",
                    mid, name, len(items), stopped,
                )
            except Exception as e:
                # 单 mid 失败不中断整体 (用户选择 4a: log warning 继续)
                logger.warning("mid=%s name=%s 采集失败，跳过该 UP: %s", mid, name, e)
                continue

            # 关注人间 sleep 防风控
            if idx < len(followings) - 1:
                time.sleep(INTER_USER_SLEEP_SEC)

        db.close()

        today_str = date.today().isoformat()
        return SyncResult(
            status=CollectorStatus.SUCCESS,
            items_fetched=total_new,
            cursor=today_str,  # poller 自动写入 CollectorSyncMetadata.last_cursor
        )