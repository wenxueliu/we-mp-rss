"""采集框架抽象基类与停止条件引擎"""
from abc import ABC, abstractmethod
from typing import Optional

from pydantic import BaseModel

from .enums import CollectorStatus, SyncType


class SyncResult(BaseModel):
    """单次采集结果"""
    status: CollectorStatus
    items_fetched: int = 0
    items_total: int = 0
    cursor: Optional[str] = None
    error_message: Optional[str] = None


def should_continue(result: SyncResult, sync_type: SyncType) -> bool:
    """根据采集结果和同步模式判断是否继续采集

    规则:
    - ERROR → 停止
    - NO_MORE → 停止
    - DUPLICATE + INCREMENTAL → 停止
    - DUPLICATE + FULL → 继续（全量模式需遍历所有历史）
    - SUCCESS → 继续
    """
    if result.status == CollectorStatus.ERROR:
        return False
    if result.status == CollectorStatus.NO_MORE:
        return False
    if (sync_type == SyncType.INCREMENTAL
            and result.status == CollectorStatus.DUPLICATE):
        return False
    return True


class BaseCollector(ABC):
    """采集器抽象基类

    子类必须设置 source 名称，实现 fetch_followings 和 fetch_articles。
    sync() 模板方法提供了采集主流程，子类无需重写。
    """

    source: str = ""

    @abstractmethod
    def fetch_followings(self) -> list[dict]:
        """返回关注的用户/源列表，每项包含 {user_id, name, ...}"""
        ...

    @abstractmethod
    def fetch_articles(
        self,
        user_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> tuple[list[dict], SyncResult]:
        """获取单个用户的文章列表

        Returns:
            (articles, result_without_items_fetched):
            - articles: 文章 dict 列表
            - result: SyncResult（不含 items_fetched，框架层计算）
        """
        ...

    def sync(self, sync_type: SyncType) -> SyncResult:
        """采集入口：遍历关注用户 → 逐用户逐页采集 → 停止判断

        子类可重写以自定义流程，默认实现:
        1. 调用 fetch_followings() 获取用户列表
        2. 对每个用户调用 fetch_articles() 逐页采集
        3. 每页通过 should_continue() 判断是否继续
        """
        total_fetched = 0
        last_status = CollectorStatus.SUCCESS
        last_error = None

        followings = self.fetch_followings()
        if not followings:
            return SyncResult(
                status=CollectorStatus.NO_MORE,
                items_fetched=0,
            )

        for user in followings:
            user_id = user.get("user_id", "")
            cursor = None

            while True:
                try:
                    articles, result = self.fetch_articles(user_id, cursor=cursor)
                except Exception as e:
                    last_status = CollectorStatus.ERROR
                    last_error = str(e)
                    break

                count = len(articles)
                total_fetched += count

                result.items_fetched = total_fetched

                if not should_continue(result, sync_type):
                    last_status = result.status
                    # ERROR 时终止整个同步；NO_MORE/DUPLICATE 只终止当前用户，继续下一个
                    if result.status == CollectorStatus.ERROR:
                        return SyncResult(
                            status=last_status,
                            items_fetched=total_fetched,
                            error_message=last_error,
                        )
                    break

                if not articles:
                    break

                cursor = result.cursor

        return SyncResult(
            status=last_status,
            items_fetched=total_fetched,
            error_message=last_error,
        )
