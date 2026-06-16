from .base import Base, Column, String, Text, DateTime, ForeignKey


class WechatArticle(Base):
    """公众号文章表 — one row per article URL, scoped to its public account.

    `account_id` references `wechat_accounts.id` (the decoded biz). The URL is
    unique: re-registering the same article URL is a no-op. The primary key is
    the WeChat `mid` (App Message ID), falling back to the normalized URL when
    the mid is absent.
    """

    from_attributes = True
    __tablename__ = "wechat_articles"

    id = Column(String(64), primary_key=True)             # mid 或 normalized URL
    account_id = Column(
        String(32),
        ForeignKey("wechat_accounts.id"),
        nullable=False,
        index=True,
    )
    title = Column(String(1000))                          # 文章标题
    url = Column(String(500), nullable=False, unique=True)  # 标准化后的文章 URL
    description = Column(Text)                            # 文章摘要
    publish_time = Column(DateTime, index=True)            # 文章发布时间
    author = Column(String(255))                           # 文章作者（与公众号名可能不同）
    created_at = Column(DateTime)
    updated_at = Column(DateTime)

    def to_dict(self):
        return {
            "id": self.id,
            "account_id": self.account_id,
            "title": self.title,
            "url": self.url,
            "description": self.description,
            "publish_time": self.publish_time.isoformat() if self.publish_time else None,
            "author": self.author,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }