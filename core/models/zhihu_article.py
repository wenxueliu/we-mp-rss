"""知乎文章 ORM 模型"""
from sqlalchemy import Column, Integer, String, DateTime, Text

from core.models.base import Base


class ZhihuArticle(Base):
    """知乎文章表"""
    from_attributes = True
    __tablename__ = "zhihu_articles"

    id = Column(String(255), primary_key=True)
    url = Column(String(500), nullable=False, unique=True)
    title = Column(String(1000), nullable=True)
    description = Column(Text, nullable=True)
    author = Column(String(255), nullable=True)
    publish_time = Column(DateTime, nullable=True)
    like_count = Column(Integer, nullable=True, default=0)
    comment_count = Column(Integer, nullable=True, default=0)
    created_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=True)
