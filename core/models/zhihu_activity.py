"""知乎动态 ORM 模型"""
from sqlalchemy import Column, Integer, String, DateTime, Text, Index

from core.models.base import Base


class ZhihuActivity(Base):
    """知乎用户动态表"""
    from_attributes = True
    __tablename__ = "zhihu_activities"

    id = Column(String(255), primary_key=True)
    user_token = Column(String(255), nullable=False, index=True, doc="动态所属用户的 token")
    owner_token = Column(String(255), nullable=False, index=True, doc="当前登录用户的 token（用于区分不同用户的采集）")
    activity_type = Column(String(100), nullable=True, doc="活动类型，如 PC首页创作中心、ANSWER_CREATED 等")
    title = Column(String(1000), nullable=True, doc="动态标题")
    url = Column(String(500), nullable=True, doc="动态链接")
    excerpt = Column(Text, nullable=True, doc="动态摘要")
    voteup_count = Column(Integer, nullable=True, default=0)
    comment_count = Column(Integer, nullable=True, default=0)
    created_time = Column(DateTime, nullable=True, doc="动态创建时间")
    created_at = Column(DateTime, nullable=True)

    __table_args__ = (
        Index('ix_zhihu_activities_user_owner', 'user_token', 'owner_token'),
    )