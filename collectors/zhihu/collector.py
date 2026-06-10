"""知乎采集器 — BaseCollector 实现"""
import json
import logging
import re
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse, urlunparse

from sqlalchemy.exc import IntegrityError

from collectors.framework.autocli import is_auth_error, run_autocli
from collectors.framework.base import BaseCollector, SyncResult
from collectors.framework.enums import SyncType, CollectorStatus
from collectors.zhihu import recommend_webbridge, following_webbridge, activities_webbridge
from core.models.zhihu_following import ZhihuFollowing
from core.recommend.models import RecommendSource, RecommendContent
from core.recommend.engine import RecommenderEngine, calculate_content_status
from core.database import DB
from core.config import cfg

logger = logging.getLogger(__name__)

INCREMENTAL_LIMIT = 50
FULL_LIMIT = 1000
PAGE_SIZE = 50

# 知乎首页推荐流（Kimi WebBridge → 知乎首页 TopStory 卡片）每次拉取上限。
# 首页推荐是单次快照，不分页；保留与 INCREMENTAL_LIMIT 一致便于统一调度。
HOMEPAGE_RECOMMEND_LIMIT = 50

# 知乎首页推荐流写入 recommend_contents 时用的 source_type / source_name。
# 跟关注动态（source_type="zhihu"）区分开，方便 UI / 筛选 / 来源管理。
HOMEPAGE_SOURCE_TYPE = "recommend"
HOMEPAGE_SOURCE_NAME = "知乎首页推荐"


def _normalize_zhihu_url(u: str) -> tuple[str, str]:
    """规范化 autocli 返回的知乎 url.

    autocli 偶尔返回形如 `https://www.zhihu.com//zhuanlan.zhihu.com/p/xxx`
    的拼接错误（host+path 之间多了一个 /），点开直接 404。
    此函数在保存前做防御性归一：path 开头是 // 时，把外层 host 剥掉，
    用 path 里嵌入的 host 作为正式 netloc。

    Returns:
        (new_url, reason) — reason 为空表示未改动。
    """
    if not u:
        return u, ""
    try:
        p = urlparse(u)
    except Exception:
        return u, ""
    if p.path.startswith("//"):
        # 用 https 强制再解析一次 path 段，剥掉前缀 host
        inner = urlparse("https:" + p.path)
        if inner.netloc and inner.path.startswith("/"):
            fixed = urlunparse(("https", inner.netloc, inner.path, "", "", ""))
            return fixed, "deduped_double_slash"
    return u, ""

# 401/403 鉴权失败的友好提示。BaseCollector.sync() 触发的采集任务会
# 把该字符串写入 collector_sync_metadata.error_message，前端可据此
# 区分「账号问题」和「网络/数据问题」。
ZHIHU_AUTH_EXPIRED_MSG = (
    "知乎登录态已过期（401/403），请重新登录知乎账号后再试。"
    "在 Web UI 触发一次「刷新知乎 Cookie」或重新登录即可恢复采集。"
)

# 未配置当前用户 token 的友好提示。
# 优先级：cfg → DB → 自动从登录态获取。
# 若全部失败，告诉用户登录浏览器即可，采集器会自动从登录态拉取 url_token。
ZHIHU_TOKEN_MISSING_MSG = (
    "未配置知乎当前用户 token 且无法从浏览器登录态自动获取，采集无法启动。"
    "请在浏览器中登录知乎账号（任意 Chrome profile，"
    "只要 autocli daemon 能连到的那个），采集器会在下次轮询时自动从登录态"
    "获取当前用户（zhihu/whoami adapter），无需手动配置。"
    "如需手动指定，编辑 config.yaml 设置 "
    "cfg.timer_framework.platforms.zhihu.owner_token（值为 url_token，如 liu-wen-xue）。"
)

# autocli daemon 持续返回空数据的友好提示。
# 触发：followings 数量正常,但 new_count 远低于预期(每个用户都空)。
# 根因：autocli daemon 浏览器 tab 状态失效(Chrome DevTools 422 "No tab with id"),
#       子进程 returncode=0 + stdout=[] + stderr 通常为空,shiji retry 救不回。
# 修法(运维侧,不在 shiji 范围):重启 autocli daemon,或在 Chrome 里重新打开
# 知乎任意页面让 autocli 重建 tab。
ZHIHU_AUTOCLI_FLAKE_MSG = (
    "autocli daemon 持续返回空数据:每个关注用户都拿到 0 条动态,但调用 returncode=0。"
    "通常是 autocli 浏览器 tab 状态失效(Chrome DevTools \"No tab with id\")。"
    "修法:在 Chrome 里重新打开知乎任意页面让 autocli 重建 tab,"
    "或在终端重启 autocli daemon 后再触发一次全量采集。"
)


def _strip_ansi(text: str) -> str:
    """Remove ANSI escape codes from text"""
    ansi_escape = re.compile(r'\x1b\[[0-9;]*[a-zA-Z]')
    return ansi_escape.sub('', text)


class ZhihuCollector(BaseCollector):
    """知乎数据采集器

    通过 autocli 拉取知乎关注用户的专栏文章。
    """

    source = "zhihu"

    def __init__(self) -> None:
        # 最近一次 `_run_autocli` 是否命中 401/403 鉴权失败。
        # sync() 在调用 fetch_followings() 之后会检查此字段，
        # 若被设置则把 ZHIHU_AUTH_EXPIRED_MSG 写入 error_message，
        # 让前端明确提示「登录态过期」而不是「关注列表为空」。
        self._last_auth_error: Optional[str] = None

    def _run_autocli(self, args: list[str]) -> dict:
        """执行 autocli 命令并解析 JSON 输出

        瞬时 flake（`Tab no longer exists` / `Failed to fetch`）由
        `collectors.framework.autocli.run_autocli` 指数退避重试兜底。

        若 stderr 含 401/403 鉴权失败（cookie 过期），把 ZHIHU_AUTH_EXPIRED_MSG
        记录到 `self._last_auth_error` 并继续返回 `{}`，由调用方决定如何
        向上层暴露。注意：401 是持久错误，retry 无意义；当前选择仍走 retry
        路径（行为不变）以保证和 FQA.md 兜底逻辑一致，仅改进日志与 error_message。
        """
        output = ""
        try:
            returncode, stdout, stderr = run_autocli(args, timeout=60)
            if returncode != 0:
                if is_auth_error(stderr):
                    self._last_auth_error = ZHIHU_AUTH_EXPIRED_MSG
                    logger.error(
                        "知乎鉴权失败（401/403），请重新登录知乎账号。"
                        "autocli args=%s | stderr=%s",
                        args, (stderr or "")[:200].strip() or "(empty)",
                    )
                else:
                    logger.error("autocli failed: %s", stderr)
                return {}
            output = _strip_ansi(stdout.strip())
            if not output:
                return {}
            return json.loads(output)
        except json.JSONDecodeError:
            # 尝试在输出中查找 JSON
            if not output:
                return {}
            lines = output.split("\n")
            for line in lines:
                line = line.strip()
                if line.startswith("{") or line.startswith("["):
                    try:
                        return json.loads(line)
                    except json.JSONDecodeError:
                        continue
            logger.error("Failed to parse JSON from output: %s", output[:200])
            return {}
        except Exception as e:
            logger.error("Failed to run %s: %s", args, e)
            return {}

    def fetch_followings(self, user_token: Optional[str] = None) -> list[dict]:
        """返回当前关注的所有知乎用户

        Args:
            user_token: 当前用户的 token（如果为 None，从配置或数据库获取）

        实现: 通过 Kimi WebBridge 调知乎 followees API 拿全 (替代原 autocli DOM evaluate,
        详见 collectors/zhihu/following_webbridge.py)。原 autocli 走 DOM 抓取,
        受前端 IntersectionObserver lazy load 影响, 单次只拿 20 个; WebBridge
        浏览器内 fetch 调 API 翻页可拿全 (本机验证 193 个关注用户 3 秒翻完)。
        """
        if not user_token:
            db = DB.get_session()
            user_token = self._get_current_user_token(db)
            db.close()
        if not user_token:
            logger.error("未设置 user_token，无法获取关注列表")
            return []

        try:
            return following_webbridge.fetch_followings(owner_token=user_token)
        except following_webbridge.WebBridgeUnavailable as e:
            logger.error("知乎关注列表采集失败 — WebBridge 不可用: %s", e)
            return []
        except following_webbridge.WebBridgeError as e:
            logger.error("知乎关注列表采集失败 — WebBridge 异常: %s", e)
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
        """获取用户的动态（合并 answers+articles+pins 三 API, 按时间倒序）

        cursor 语义:
          - cursor=None:    拿"该用户最近 limit 条"活动 (按时间倒序)
          - cursor=非空:   cursor 格式 "id|created_time_iso", 拿"created_time < 该时间"
                           的 limit 条 (按时间倒序), 实现 FULL 模式真翻页。

        实现: 通过 Kimi WebBridge 并发调 /api/v4/members/<token>/answers +
        /articles + /pins 三个 API, 合并按 created_time 倒序, 截前 limit 条。
        - cursor=None 时, WebBridge 限 max_pages_per_type=3 (够 180 条/用户,
          覆盖 INCREMENTAL_LIMIT=50/用户)
        - cursor 非空时, WebBridge 拉全量 (max_pages_per_type=None) + 过滤
          created_time < cursor_time, 翻到 is_end 自动停
        替代原 autocli DOM evaluate (受 IntersectionObserver lazy load 影响
        翻页不可靠, 且 /activities API 已下线返空)。
        """
        cursor_time = None
        if cursor:
            # cursor 格式: "id|created_time_iso"
            # 解析失败时回退到 None (退化为拿前 limit, 跟 cursor=None 行为一致)
            parts = cursor.split("|", 1)
            if len(parts) == 2 and parts[1]:
                cursor_time = parts[1]

        try:
            items, meta = activities_webbridge.fetch_activities(
                user_token=user_token,
                cursor=None,  # 兼容字段, 实际不读
                limit=limit,
                max_pages_per_type=None,  # FULL 翻页需要拉全量
                cursor_time=cursor_time,
            )
        except activities_webbridge.WebBridgeUnavailable as e:
            logger.error("知乎动态采集失败 — WebBridge 不可用: %s", e)
            return [], SyncResult(
                status=CollectorStatus.ERROR,
                error_message=(
                    "知乎动态采集失败：Kimi WebBridge daemon 不可用。"
                    "请检查 ~/.kimi-webbridge/bin/kimi-webbridge status。"
                ),
            )
        except activities_webbridge.WebBridgeError as e:
            logger.error("知乎动态采集失败 — WebBridge 异常: %s", e)
            return [], SyncResult(
                status=CollectorStatus.ERROR,
                error_message=f"知乎动态采集失败：{e}",
            )

        # 空列表是合法的 NO_MORE (该用户没活动)
        if not items:
            return [], SyncResult(status=CollectorStatus.NO_MORE)

        # 字段映射: WebBridge 字段 → collector 接口契约
        # (原 autocli 期望 created_at, WebBridge 返 created_time; 统一改名)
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
            for item in items
        ]

        # cursor_next 格式: "id|created_time_iso" (跟 cursor 输入对齐)
        last_item = activities[-1]
        cursor_next = f"{last_item['id']}|{last_item['created_at']}"
        is_end = bool(meta.get("is_end"))
        status = CollectorStatus.NO_MORE if is_end else CollectorStatus.SUCCESS
        return activities, SyncResult(status=status, cursor=cursor_next)

    def fetch_homepage_recommend(
        self,
        limit: int = HOMEPAGE_RECOMMEND_LIMIT,
    ) -> tuple[list[dict], SyncResult]:
        """拉取知乎首页推荐流（Kimi WebBridge → 复用浏览器登录态）

        历史：原走 autocli zhihu recommend (YAML adapter)，因 autocli daemon
        tab 状态失效问题被替换为 Kimi WebBridge HTTP 接口实现。详见
        collectors/zhihu/recommend_webbridge.py。

        与 fetch_activities 的区别（不变）：
        - 不需要 user_token（首页推荐是平台级，不绑定具体用户）
        - 一次性快照，adapter 不分页（NO_MORE）
        - 写库时 source_type="recommend"（区分于关注动态的 "zhihu"）

        Returns:
            (items, sync_result): items 列表元素结构与 fetch_activities 一致
        """
        try:
            data = recommend_webbridge.fetch_recommend(limit=limit)
        except recommend_webbridge.WebBridgeUnavailable as e:
            logger.error("知乎首页推荐采集失败 — WebBridge 不可用: %s", e)
            return [], SyncResult(
                status=CollectorStatus.ERROR,
                error_message=(
                    "知乎首页推荐采集失败：Kimi WebBridge daemon 不可用。"
                    "请检查 ~/.kimi-webbridge/bin/kimi-webbridge status。"
                ),
            )
        except recommend_webbridge.WebBridgeError as e:
            logger.error("知乎首页推荐采集失败 — WebBridge 异常: %s", e)
            return [], SyncResult(
                status=CollectorStatus.ERROR,
                error_message=f"知乎首页推荐采集失败：{e}",
            )

        # 注意：先校验类型再校验长度。空列表是合法的 NO_MORE，不是 ERROR。
        if not isinstance(data, list):
            return [], SyncResult(
                status=CollectorStatus.ERROR,
                error_message="WebBridge 返回非 list",
            )
        if len(data) == 0:
            return [], SyncResult(status=CollectorStatus.NO_MORE)

        # 首页推荐流是单次快照，adapter 直接 _is_end=true
        items = [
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
        return items, SyncResult(status=CollectorStatus.NO_MORE)

    def sync(self, sync_type: SyncType) -> SyncResult:
        """采集入口：遍历关注用户 → 逐用户采集动态 → 停止判断

        Args:
            sync_type: FULL（全量/最多1000条每用户）或 INCREMENTAL（增量/最多50条每用户）

        Returns:
            SyncResult: 采集结果

        错误信息约定：
        - 未配置当前用户 token → ZHIHU_TOKEN_MISSING_MSG（引导用户去配置）
        - 401/403 鉴权失败 → ZHIHU_AUTH_EXPIRED_MSG（引导用户重新登录）
        - 其他情况 → 原样返回 `{}` / 空列表，由框架判定为 NO_MORE
        """
        # 每次 sync 开始时重置鉴权状态，避免上一轮的 401 状态泄漏到本轮
        self._last_auth_error = None

        limit = INCREMENTAL_LIMIT if sync_type == SyncType.INCREMENTAL else FULL_LIMIT
        total_fetched = 0
        new_count = 0
        last_status = CollectorStatus.SUCCESS
        last_error: Optional[str] = None

        db = DB.get_session()

        # 获取当前登录用户的 token（从数据库查询或配置）
        current_user = self._get_current_user_token(db)
        if not current_user:
            logger.warning("未配置知乎当前用户 token，跳过采集")
            db.close()
            return SyncResult(
                status=CollectorStatus.ERROR,
                error_message=ZHIHU_TOKEN_MISSING_MSG,
            )

        # 获取关注列表
        followings = self.fetch_followings(user_token=current_user)
        if not followings:
            # 关注列表为空有三种可能：
            #   1) 401/403 鉴权失败（cookie 过期）→ _last_auth_error 被设置
            #   2) 账号真的没有关注任何人（合法空状态）
            #   3) autocli 暂时性失败（瞬时 flake 已被 retry 兜底）
            # 区分 1) 与 2)/3)：把 401 显式标成 ERROR + 友好提示。
            if self._last_auth_error:
                auth_err = self._last_auth_error
                self._last_auth_error = None
                logger.warning("知乎关注列表为空且命中鉴权失败：%s", auth_err)
                db.close()
                return SyncResult(
                    status=CollectorStatus.ERROR,
                    error_message=auth_err,
                )
            logger.info("关注列表为空，跳过采集")
            db.close()
            return SyncResult(status=CollectorStatus.NO_MORE, items_fetched=0)

        logger.info("开始采集 %d 个用户的动态，模式=%s，限制=%d/用户",
                   len(followings), sync_type.value, limit)

        for user in followings:
            user_token = user.get("url_token", "")
            if not user_token:
                continue

            user_activities, stopped = self._fetch_user_activities_with_limit(
                db, current_user, user_token, limit, sync_type
            )

            new_count += len(user_activities)

            if stopped:
                if sync_type == SyncType.INCREMENTAL:
                    logger.info("用户 %s 增量模式遇重复停止", user_token)
                    last_status = CollectorStatus.DUPLICATE
                    break
                else:
                    logger.debug("用户 %s 全量模式遇重复，继续下一个", user_token)

        # autocli daemon flake 检测:followings 数量正常(>=3)但 new_count
        # 远小于 followings 数量(每个用户都空)→ 大概率 autocli tab 状态失效
        # 导致 19/20 用户返回空。这种情况不能静默 SUCCESS,要明确告诉用户。
        # 注意：只关注 activities 流（new_count 此时还没加 homepage_recommend），
        # 避免首页推荐的内容冲掉 flake 告警。
        if (
            sync_type == SyncType.FULL
            and len(followings) >= 3
            and new_count < max(1, len(followings) // 3)
        ):
            logger.warning(
                "知乎全量采集疑似 autocli flake: followings=%d, new_count=%d (远低于预期)",
                len(followings), new_count,
            )
            db.close()
            return SyncResult(
                status=CollectorStatus.ERROR,
                items_fetched=new_count,
                error_message=ZHIHU_AUTOCLI_FLAKE_MSG,
            )

        # 追加采集：知乎首页推荐流（写 recommend_contents, source_type="recommend"）
        # - 在 flake 检测通过后才跑，避免 flake 时也调两次 autocli
        # - homepage_recommend 独立失败不影响主流程状态
        homepage_new = self._fetch_and_save_homepage_recommend(db)
        new_count += homepage_new

        db.close()
        return SyncResult(
            status=last_status,
            items_fetched=new_count,
            error_message=last_error,
        )

    def _get_current_user_token(self, db) -> Optional[str]:
        """获取当前登录用户的 token（三级降级）

        1) cfg.timer_framework.platforms.zhihu.owner_token（运维手动指定）
        2) zhihu_followings 表首行的 owner_token（之前的采集历史）
        3) 自动从浏览器登录态获取：调 autocli zhihu whoami 拿 url_token
           （复用 Playwright/Chrome 里的 z_c0 session cookie）。
           拿到后写回 zhihu_followings 缓存一份，下次直接走 #2。

        返回：url_token（个人主页 URL 中 /people/ 后面的部分），失败返回 None。
        """
        # 1) 配置
        token = cfg.get("timer_framework.platforms.zhihu.owner_token", "")
        if token:
            return token
        # 2) DB 兜底
        record = db.query(ZhihuFollowing).first()
        if record and record.owner_token:
            return record.owner_token
        # 3) 自动从浏览器登录态获取
        try:
            data = self._run_autocli(["zhihu", "whoami", "-f", "json"])
        except Exception as e:
            logger.warning("自动获取知乎当前用户失败: %s", e)
            return None
        if not isinstance(data, list) or not data:
            return None
        url_token = (data[0].get("url_token") or "").strip()
        if not url_token:
            return None
        # 写回 zhihu_followings 当 owner_token 缓存，下次命中 #2
        # 注意：仅当表里完全没 owner_token 时才写，避免污染已有数据
        existing = db.query(ZhihuFollowing).first()
        if existing is None:
            cache_record = ZhihuFollowing(
                id=f"__self__:{url_token}",
                owner_token=url_token,
                url_token=url_token,
                name=data[0].get("name", ""),
                headline="auto-detected from browser session",
            )
            db.add(cache_record)
            try:
                db.commit()
                logger.info("已从浏览器登录态自动写入 owner_token=%s", url_token)
            except Exception as e:
                logger.warning("缓存 owner_token 失败（不影响本次采集）: %s", e)
                db.rollback()
        return url_token

    def _fetch_user_activities_with_limit(
        self,
        db,
        current_user: str,
        user_token: str,
        limit: int,
        sync_type: SyncType,
    ) -> tuple[list[dict], bool]:
        """获取单个用户的动态,支持限制和重复检测。

        行为分流 (2026-06-11 改造,适配 WebBridge cursor 翻页):
          - INCREMENTAL 模式: 只调一次 fetch_activities(cursor=None) 拿前 PAGE_SIZE
            条。"最近 N 条"语义对增量足够 (INCREMENTAL_LIMIT=50,小于 WebBridge 单次
            180 条上限);不让它真翻页,避免 fetch 满后继续翻历史消耗 token。
          - FULL 模式: 真 while 翻页,cursor 用 "id|created_time" 格式串行翻,
            直到 fetch 返 NO_MORE 或写满 limit。

        seen_ids 防御性保留: 跨 fetch 累积,理论不会命中 (webbridge 不返重复 ID),
        保留作防御。URL 重复靠 _save_to_recommend 的 url 列唯一约束去重。

        Returns:
            (activities, stopped_by_duplicate) - stopped_by_duplicate 当前未使用
            (保留接口契约,供未来 INCREMENTAL 重复检测用)
        """
        all_activities: list[dict] = []
        seen_ids: set[str] = set()
        cursor: Optional[str] = None
        stopped_by_duplicate = False

        if sync_type == SyncType.INCREMENTAL:
            # 增量模式: 只拿最近 PAGE_SIZE 条, 不翻页
            activities, sync_result = self.fetch_activities(user_token, cursor=None, limit=PAGE_SIZE)
            if not activities:
                return [], False
            for item in activities:
                item_id = item.get("id", "")
                if item_id and item_id in seen_ids:
                    logger.debug("用户 %s 增量模式遇重复 ID=%s,跳过", user_token, item_id)
                    continue
                if item_id:
                    seen_ids.add(item_id)
                saved = self._save_to_recommend(db, item)
                if saved:
                    all_activities.append(item)
                    if len(all_activities) >= limit:
                        break
            return all_activities[:limit], False

        # FULL 模式: 真翻页
        while len(all_activities) < limit:
            activities, sync_result = self.fetch_activities(user_token, cursor=cursor, limit=PAGE_SIZE)

            if not activities:
                break

            for item in activities:
                item_id = item.get("id", "")
                if item_id and item_id in seen_ids:
                    logger.debug("用户 %s 全量模式遇重复 ID=%s,跳过", user_token, item_id)
                    continue

                if item_id:
                    seen_ids.add(item_id)

                saved = self._save_to_recommend(db, item)
                if saved:
                    all_activities.append(item)

                if len(all_activities) >= limit:
                    break

            if sync_result.status == CollectorStatus.NO_MORE or not sync_result.cursor:
                break

            cursor = sync_result.cursor

        return all_activities[:limit], stopped_by_duplicate

    def _save_to_recommend(
        self,
        db,
        activity_data: dict,
        source_type: str = "zhihu",
        source_name: str = "知乎动态",
    ) -> bool:
        """将单条知乎动态写入 recommend_contents 表（URL 去重）

        字段映射(跟 Twitter 一样,内容驱动路径):
          - title → title
          - url → url
          - excerpt → description
          - created_time → published_at
          - voteup_count / comment_count / user_token / owner_token / activity_type
            不映射(用户决策:当普通文本,推荐引擎自己算分)

        Args:
            source_type: 写入 recommend_contents.source_type 的值。
                关注动态走 "zhihu"，首页推荐走 "recommend"（见 HOMEPAGE_SOURCE_TYPE）。
            source_name: 写入 recommend_contents.source_name 的值。

        Returns:
            True=成功写入, False=跳过（已存在或写入失败）
        """
        url = (activity_data.get("url") or "").strip()
        if not url:
            return False

        # 防御性归一：autocli 偶尔会返回 host+path 拼接错误的 url
        # （如 https://www.zhihu.com//zhuanlan.zhihu.com/p/xxx）
        normalized_url, norm_reason = _normalize_zhihu_url(url)
        if norm_reason:
            logger.warning(
                "知乎 url 规范化: %s -> %s (reason=%s, 活动 id=%s)",
                url, normalized_url, norm_reason, activity_data.get("id"),
            )
            url = normalized_url

        # URL 去重
        exists = db.query(
            db.query(RecommendContent)
            .filter(RecommendContent.url == url)
            .exists()
        ).scalar()
        if exists:
            return False

        source_id = self._ensure_recommend_source(
            db,
            source_type=source_type,
            name=source_name,
            url=f"zhihu://{source_type}",
        )
        if not source_id:
            logger.error(
                "无法获取/创建知乎 RecommendSource(source_type=%s),跳过 url=%s",
                source_type, url,
            )
            return False

        title = str(activity_data.get("title", ""))
        excerpt = str(activity_data.get("excerpt", ""))

        # 解析发布时间（知乎 created_time 格式: ISO 8601）
        published_at = None
        ts_str = str(activity_data.get("created_time", ""))
        if ts_str:
            try:
                published_at = datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
            except ValueError:
                pass

        # 计算推荐分数（让推荐引擎自己评估,不用人工注入质量分）
        engine = RecommenderEngine()
        temp = _TempRecommendContent(
            title=title,
            url=url,
            description=excerpt,
            published_at=published_at,
            source_name=source_name,
        )
        result = engine.calculate_score(temp, {})
        status = calculate_content_status(result.score)

        content = RecommendContent(
            source_id=source_id,
            source_type=source_type,
            source_name=source_name,
            title=title,
            url=url,
            description=excerpt,
            published_at=published_at,
            tags=json.dumps([source_type]),
            freshness_score=result.freshness,
            recommendation_score=result.score,
            status=status,
        )
        db.add(content)
        try:
            db.commit()
            return True
        except IntegrityError:
            db.rollback()
            return False
        except Exception as e:
            db.rollback()
            logger.error("保存推荐内容失败: %s", e)
            return False

    @staticmethod
    def _ensure_zhihu_source(db) -> int:
        """获取或创建知乎 RecommendSource（占位,只为填上 source_id 满足 NOT NULL）

        跟 TwitterCollector._ensure_twitter_source 同样的模式。
        这条 RecommendSource 不会出现在 UI 也不会被任务调度使用,只是 schema 完整性占位。
        """
        return ZhihuCollector._ensure_recommend_source(
            db, source_type="zhihu", name="知乎动态", url="zhihu://activities",
        )

    @staticmethod
    def _ensure_recommend_source(
        db,
        source_type: str,
        name: str,
        url: str,
    ) -> int:
        """通用 helper：按 source_type 获取/创建 RecommendSource

        Args:
            db: SQLAlchemy session
            source_type: RecommendSource.source_type（"zhihu" / "recommend" / ...）
            name: RecommendSource.name（人类可读名）
            url: RecommendSource.url（占位串，可解析回原 source）

        Returns:
            source.id（int），失败返回 0
        """
        source = db.query(RecommendSource).filter(
            RecommendSource.source_type == source_type
        ).first()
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
            # 并发创建时可能冲突,重新查询
            source = db.query(RecommendSource).filter(
                RecommendSource.source_type == source_type
            ).first()
            return source.id if source else 0

    def _fetch_and_save_homepage_recommend(self, db) -> int:
        """拉取并保存知乎首页推荐流到 recommend_contents

        与 `_fetch_user_activities_with_limit` 的关注流路径并列：
        - 写库 source_type=HOMEPAGE_SOURCE_TYPE ("recommend")
        - source_name=HOMEPAGE_SOURCE_NAME ("知乎首页推荐")
        - URL 去重复用 `_save_to_recommend`（已参数化 source_type/source_name）

        Returns:
            本次新写入 recommend_contents 的条数（已存在的 URL 不计）
        """
        try:
            items, sync_result = self.fetch_homepage_recommend()
        except Exception as e:
            logger.warning("知乎首页推荐采集失败: %s", e)
            return 0

        if sync_result.status == CollectorStatus.ERROR:
            logger.warning(
                "知乎首页推荐 adapter 返回 ERROR: %s",
                sync_result.error_message,
            )
            return 0
        if not items:
            logger.info("知乎首页推荐 adapter 返回空列表，跳过写入")
            return 0

        new_count = 0
        for item in items:
            saved = self._save_to_recommend(
                db,
                item,
                source_type=HOMEPAGE_SOURCE_TYPE,
                source_name=HOMEPAGE_SOURCE_NAME,
            )
            if saved:
                new_count += 1
        logger.info(
            "知乎首页推荐: 拉取 %d 条, 新写入 %d 条 (source_type=%s)",
            len(items), new_count, HOMEPAGE_SOURCE_TYPE,
        )
        return new_count


class _TempRecommendContent:
    """临时内容对象,用于推荐引擎计算分数（参考 TwitterCollector._TempContent）"""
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
