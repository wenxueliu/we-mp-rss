from .base import Base, Column, String, Text, DateTime


class WechatAccount(Base):
    """微信公众号账户表 — uniquely identified by the decoded numeric biz.

    WeChat's `__biz` query param is a base64-padded string that decodes to a
    10-digit numeric account ID. Two `__biz` values that decode to the same
    number refer to the same public account, so we use the decoded form as the
    primary key and store the raw base64 form for reference.

    `url` is the bookmark the collector uses to know where to resume. After
    each successful walk we update it to the latest-published article URL seen,
    so the next run picks up where we left off.
    """

    from_attributes = True
    __tablename__ = "wechat_accounts"

    id = Column(String(32), primary_key=True)        # biz_decoded (numeric ID, string)
    name = Column(String(255), nullable=False)        # 公众号名称 (display name)
    biz = Column(String(64), nullable=False)          # 原始 base64 __biz (含 = padding)
    cover = Column(String(500))                       # 公众号头像 URL
    intro = Column(Text)                              # 公众号简介 / description
    url = Column(String(500))                         # 最近一次采集到的文章 URL（采集书签）
    last_collected_at = Column(DateTime, index=True)  # 最近一次采集时间
    created_at = Column(DateTime)
    updated_at = Column(DateTime)

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "biz": self.biz,
            "cover": self.cover,
            "intro": self.intro,
            "url": self.url,
            "last_collected_at": self.last_collected_at.isoformat() if self.last_collected_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }