"""知乎关注用户 ORM 模型"""
from sqlalchemy import Column, Integer, String, DateTime, Text

from core.models.base import Base


class ZhihuFollowing(Base):
    """知乎关注用户表"""
    from_attributes = True
    __tablename__ = "zhihu_followings"

    id = Column(String(255), primary_key=True)
    owner_token = Column(String(255), nullable=False, index=True)
    url_token = Column(String(255), nullable=False)
    name = Column(String(255), nullable=True)
    headline = Column(Text, nullable=True)
    avatar_url = Column(String(500), nullable=True)
    created_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=True)
