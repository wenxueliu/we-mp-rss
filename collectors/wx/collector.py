"""微信公众号采集器 — 遍历 wechat_accounts 表，按 url 走 wechat_walk，写入 recommend_contents

数据流（一次 fetch_articles 调用 = 一个公众号的一次遍历）:
  1. 取 wechat_accounts 行：优先用 account.url（采集书签）；若为空，
     从该账号已采集的 wechat_articles 找最新 publish_time 的 url 当起点。
  2. 调 wechat_walk.walk_via_click：浏览器实际点击 上一篇/下一篇，
     产出 prev_chain + next_chain。覆盖整个公众号历史，不被 cur_album_id
     锁死在单个专辑里（即使 start_url 带 cur_album_id，公众号阅读页面的
     "上一篇/下一篇"按全局顺序走）。
  3. 合并 prev_chain + next_chain，按 normalized URL 去重，逐条调
     wechat_register.register_url(...) 写入 wechat_articles（idempotent）；
     同时写 recommend_contents（按 url 列唯一去重）。
  4. 选本批 publish_time 最大的文章 url，更新 wechat_accounts.url + last_collected_at。
  5. 增量模式遇 url 已存在 → DUPLICATE（停止当前账号，下一个）；
     全量模式遇 url 已存在 → SUCCESS（继续遍历历史）。
  6. fetch_articles() 单次返回 NO_MORE/SUCCESS/DUPLICATE；sync() 主循环按
     BaseCollector.should_continue() 自动判断停止。

注：早期版本优先 walk_via_album（专辑 API，单 round trip 快），
但 album 模式只走一个专辑（cur_album_id 指定的），
walk 起点带 cur_album_id 时会把范围锁死在专辑里，导致只能拿到 6-7 篇。
改为统一 walk_via_click 后，增量/全量都覆盖全账号历史。
"""
import json
import logging
from datetime import datetime
from typing import Optional

from sqlalchemy.exc import IntegrityError

from collectors.framework.base import BaseCollector, SyncResult
from collectors.framework.enums import CollectorStatus
from core.db import DB
from core.models import WechatAccount, WechatArticle
from core.recommend.engine import RecommenderEngine, calculate_content_status
from core.recommend.models import RecommendContent, RecommendSource

logger = logging.getLogger(__name__)


# 一个公众号单次遍历最多注册的文章数。wechat_walk 默认 max=200，
# 走 click 模式时是硬上限；album 模式由 continue_flag 控制。此处再
# 加一道防御性上限，避免对超大公众号把 fetch_articles 单次跑太久。
DEFAULT_MAX_PER_WALK = 200


class WxCollector(BaseCollector):
    """微信公众号数据采集器

    入口: BaseCollector.sync() 遍历 fetch_followings() 返回的账号列表，
    对每个账号调 fetch_articles(user_id=biz_decoded)。
    """

    source = "wx"

    # --------------------------------------------------------------------- #
    # BaseCollector 接口
    # --------------------------------------------------------------------- #

    def fetch_followings(self) -> list[dict]:
        """返回 wechat_accounts 中所有已注册账号。

        每个 dict 形如 {"user_id": <biz_decoded>, "name": <公众号名>, ...}，
        user_id 在微信语境下就是 wechat_accounts.id（biz 解码后的数字 ID）。
        """
        db = DB.get_session()
        try:
            accounts = db.query(WechatAccount).all()
            return [
                {
                    "user_id": a.id,
                    "name": a.name,
                    "biz": a.biz,
                    "url": a.url,
                }
                for a in accounts
            ]
        finally:
            db.close()

    def fetch_articles(
        self,
        user_id: str,
        cursor: Optional[str] = None,
        limit: int = DEFAULT_MAX_PER_WALK,
    ) -> tuple[list[dict], SyncResult]:
        """采集单个公众号的最近文章，写入 wechat_articles + recommend_contents。

        Args:
            user_id: wechat_accounts.id（biz_decoded）
            cursor: 预留 — 当前实现忽略（每个公众号一次 walk 已经覆盖
                next_chain + prev_chain，是"快照"语义，不需要 cursor 翻页）
            limit: 单次 walk 最多注册文章数

        Returns:
            (saved_articles, SyncResult)
            saved_articles 是本次新写入 recommend_contents 的 article dict 列表；
            SyncResult 状态:
              - SUCCESS + cursor=None: walk 正常完成，可能还有更多
              - DUPLICATE: 增量模式遇已存在 url，停止（留给 sync() 判停）
              - NO_MORE: walk 完成 / 走完所有 chain / account.url 缺失
              - ERROR: walk 异常
        """
        account = self._load_account(user_id)
        if account is None:
            return [], SyncResult(
                status=CollectorStatus.ERROR,
                error_message=f"wechat_accounts.id={user_id} 不存在",
            )

        start_url = self._resolve_start_url(account)
        if not start_url:
            logger.info(
                "微信账号 %s 没有 url 也没有历史文章可作起点, 跳过",
                account.name,
            )
            return [], SyncResult(status=CollectorStatus.NO_MORE)

        # 复用 wechat_walk 的 walk_via_album / walk_via_click。
        # wechat_walk 入口对 mode 用 --mode flag 暴露（CLI 形态），
        # 直接调库函数更稳。
        try:
            nick, prev_chain, next_chain, mode_used = self._walk(start_url)
        except Exception as e:
            logger.error("微信账号 %s walk 失败: %s", account.name, e)
            return [], SyncResult(
                status=CollectorStatus.ERROR,
                error_message=f"walk 失败: {e}",
            )

        # merge + dedup by normalized URL
        seen: set[str] = set()
        articles: list[dict] = []
        for entry in prev_chain + next_chain:
            url = entry.get("url")
            if not url or url in seen:
                continue
            seen.add(url)
            articles.append(entry)

        if not articles:
            return [], SyncResult(status=CollectorStatus.NO_MORE)

        # 限流
        if len(articles) > limit:
            articles = articles[:limit]

        # 逐条注册（写 wechat_articles + recommend_contents）
        saved: list[dict] = []
        duplicate_hit = False
        latest_publish: Optional[datetime] = None
        latest_url: Optional[str] = None

        db = DB.get_session()
        try:
            for entry in articles:
                url = entry["url"]
                title = entry.get("title") or ""

                # 在写库前先判断 url 是否已存在；已存在则视为重复命中
                # （recommend_contents.url 唯一约束 + wechat_articles.url 唯一约束
                # 任一命中即可 — 用 recommend_contents，因为那才是用户最终消费处）
                if self._url_exists(db, url):
                    duplicate_hit = True
                    logger.debug(
                        "微信账号 %s 遇重复 url=%s, 跳过",
                        account.name, url[:80],
                    )
                    # 注意：增量模式要走 stop；全量模式要走 continue
                    # — 走的是 _save_one() 内部，dup 命中不写 recommend。
                    # 真实停止判断交给 sync() + should_continue()。
                    continue

                pub_dt, ok = self._save_one(
                    db,
                    account=account,
                    url=url,
                    title=title,
                )
                if not ok:
                    # _save_one 失败原因已 log（含 dup），dup 命中也要继续 next
                    continue
                saved.append({"url": url, "title": title, "publish_time": pub_dt})
                if pub_dt and (latest_publish is None or pub_dt > latest_publish):
                    latest_publish = pub_dt
                    latest_url = url
        finally:
            db.close()

        # 更新账号书签 + 最后采集时间
        self._update_account_bookmark(
            account.id,
            latest_url or start_url,
            latest_publish,
        )

        # 决定本批 SyncResult 状态
        if not saved and duplicate_hit:
            status = CollectorStatus.DUPLICATE
        elif not saved:
            status = CollectorStatus.NO_MORE
        else:
            status = CollectorStatus.SUCCESS

        return saved, SyncResult(status=status)

    # --------------------------------------------------------------------- #
    # 内部 helpers
    # --------------------------------------------------------------------- #

    def _load_account(self, account_id: str) -> Optional[WechatAccount]:
        db = DB.get_session()
        try:
            return db.query(WechatAccount).filter_by(id=account_id).one_or_none()
        finally:
            db.close()

    def _resolve_start_url(self, account: WechatAccount) -> Optional[str]:
        """决定 walk 的起点 URL。

        优先级:
          1. account.url（采集书签）— 通常是上一轮最新 publish_time 文章
          2. 该账号 wechat_articles 表里 publish_time 最大的 url（兜底）
          3. None — 跳过本次采集
        """
        if account.url:
            return account.url

        db = DB.get_session()
        try:
            row = (
                db.query(WechatArticle)
                .filter_by(account_id=account.id)
                .filter(WechatArticle.publish_time.isnot(None))
                .order_by(WechatArticle.publish_time.desc())
                .first()
            )
            if row and row.url:
                return row.url
        finally:
            db.close()

        return None

    def _walk(self, start_url: str) -> tuple[str, list, list, str]:
        """统一走 wechat_walk.walk_via_click — 浏览器交互前后翻页覆盖全账号。

        增量/全量都走 click 模式：
          - album 模式只走一个专辑，cur_album_id 锁范围，walk 只能拿到 6-7 篇
          - click 模式从起点点"上一篇/下一篇"，覆盖整个公众号历史
          - 即使 start_url 带 cur_album_id，公众号阅读页面的"上一篇/下一篇"
            也按全局顺序走，不受专辑约束

        Returns:
            (nick, prev_chain, next_chain, mode_used)
            mode_used 永远是 "click"
        """
        from scripts import wechat_walk

        # 复用一个伪 args 对象（让 walk_via_click 兼容）
        class _Args:
            max = DEFAULT_MAX_PER_WALK
            verbose = False
        args = _Args()

        nick, prev_chain, next_chain = wechat_walk.walk_via_click(
            start_url, args, verbose=False
        )
        return nick, prev_chain, next_chain, "click"

    def _url_exists(self, db, url: str) -> bool:
        """URL 是否已存在于 recommend_contents — 用作去重主键。

        1. 先查 recommend_contents.url（用户消费侧的去重），
        2. 再查 wechat_articles.url（采集侧的清单）。
        命中任一即视为 dup（理论上两表应当一致，但防御性双查避免
        两表状态不一致时漏写）。
        """
        rec_exists = db.query(
            db.query(RecommendContent)
            .filter(RecommendContent.url == url)
            .exists()
        ).scalar()
        if rec_exists:
            return True
        art_exists = db.query(
            db.query(WechatArticle)
            .filter(WechatArticle.url == url)
            .exists()
        ).scalar()
        return bool(art_exists)

    def _save_one(
        self,
        db,
        *,
        account: WechatAccount,
        url: str,
        title: str,
    ) -> tuple[Optional[datetime], bool]:
        """写一条 article 到 wechat_articles + recommend_contents。

        Returns:
            (publish_time, saved)
            publish_time: 已写入的发布时间（None 表示没解析到）
            saved: True=成功写入两表；False=跳过或失败
        """
        # 1) wechat_articles 走 wechat_register.register_url（已有完整
        #    account upsert + article insert 逻辑；复用避免重复维护）。
        #    但 register_url 会再开一个 session + 重做 fetch_account_meta，
        #    性能差。生产采集热路径建议直接 SQL 写。
        #    当前为正确性优先：用 register_url 库函数 + 已有测试覆盖。
        from scripts.wechat_register import register_url
        try:
            register_url(
                url,
                db_session=db,
                session=f"wechat-collector-{account.id}",
            )
        except Exception as e:
            logger.warning(
                "微信账号 %s 写 wechat_articles 失败 url=%s: %s",
                account.name, url[:80], e,
            )
            return None, False

        # 2) recommend_contents：拿回刚写的 article 行，提取 publish_time
        art = (
            db.query(WechatArticle)
            .filter_by(account_id=account.id, url=url)
            .one_or_none()
        )
        publish_time = art.publish_time if art else None

        # 3) 写 recommend_contents（URL 唯一约束去重）
        rec_exists = db.query(
            db.query(RecommendContent)
            .filter(RecommendContent.url == url)
            .exists()
        ).scalar()
        if rec_exists:
            return publish_time, False

        source_id = self._ensure_recommend_source(
            db,
            source_type="wechat",
            name=account.name,
            url=f"wechat://account/{account.id}",
        )
        if not source_id:
            return publish_time, False

        engine = RecommenderEngine()
        temp = _TempRecommendContent(
            title=title,
            url=url,
            description="",       # 描述由后续 ingest 流程补全
            published_at=publish_time,
            source_name=account.name,
        )
        result = engine.calculate_score(temp, {})
        status = calculate_content_status(result.score)

        content = RecommendContent(
            source_id=source_id,
            source_type="wechat",
            source_name=account.name,
            title=title,
            url=url,
            description="",
            author=art.author if art else None,
            published_at=publish_time,
            tags=json.dumps(["wechat"]),
            freshness_score=result.freshness,
            recommendation_score=result.score,
            status=status,
        )
        db.add(content)
        try:
            db.commit()
            return publish_time, True
        except IntegrityError:
            db.rollback()
            return publish_time, False
        except Exception as e:
            db.rollback()
            logger.error("写 recommend_contents 失败: %s", e)
            return publish_time, False

    @staticmethod
    def _ensure_recommend_source(
        db,
        source_type: str,
        name: str,
        url: str,
    ) -> int:
        """按 source_type + name 获取/创建 RecommendSource。

        一个公众号对应一个 source 行（name=公众号名）。
        如果同名 source 已存在则复用。
        """
        source = (
            db.query(RecommendSource)
            .filter(RecommendSource.source_type == source_type)
            .filter(RecommendSource.name == name)
            .first()
        )
        if source:
            return source.id

        source = RecommendSource(
            name=name,
            source_type=source_type,
            url=url,
            enabled=True,
            fetch_interval=24.0,
        )
        db.add(source)
        try:
            db.commit()
            return source.id
        except IntegrityError:
            db.rollback()
            source = (
                db.query(RecommendSource)
                .filter(RecommendSource.source_type == source_type)
                .filter(RecommendSource.name == name)
                .first()
            )
            return source.id if source else 0

    def _update_account_bookmark(
        self,
        account_id: str,
        bookmark_url: str,
        latest_publish: Optional[datetime],
    ) -> None:
        """更新 wechat_accounts.url（采集书签）+ last_collected_at。"""
        db = DB.get_session()
        try:
            account = (
                db.query(WechatAccount).filter_by(id=account_id).one_or_none()
            )
            if account is None:
                return
            account.url = bookmark_url
            account.last_collected_at = datetime.now()
            account.updated_at = datetime.now()
            db.commit()
        except Exception as e:
            db.rollback()
            logger.warning(
                "更新 wechat_accounts 书签失败 account_id=%s: %s",
                account_id, e,
            )
        finally:
            db.close()


class _TempRecommendContent:
    """推荐引擎用的临时对象（与 zhihu/twitter collector 一致）"""
    def __init__(
        self,
        title: str,
        url: str,
        description: str,
        published_at,
        source_name: str,
    ):
        self.id = 0
        self.title = title
        self.url = url
        self.description = description
        self.author = ""
        self.published_at = published_at
        self.thumbnail = ""
        self.tags = None
        self.source_name = source_name
