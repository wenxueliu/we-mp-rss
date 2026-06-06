"""X/Twitter Timeline 推文数据模型"""

from datetime import datetime
from sqlalchemy import Column, String, Integer, DateTime, BigInteger, Text
from .base import Base


class Tweet(Base):
    """X/Twitter 推文"""
    __tablename__ = "tweets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tweet_id = Column(String(255), unique=True, nullable=False, index=True,
                      comment="Twitter 推文 ID")
    author = Column(String(100), nullable=False, comment="作者 screen name")
    name = Column(String(200), nullable=False, comment="作者显示名称")
    text = Column(Text, nullable=False, comment="推文内容")
    likes = Column(Integer, default=0, comment="点赞数")
    retweets = Column(Integer, default=0, comment="转发数")
    replies = Column(Integer, default=0, comment="回复数")
    views = Column(String(50), default="", comment="浏览数")
    tweet_timestamp = Column(String(50), nullable=False,
                             comment="推文发布时间 (Twitter 原始格式)")
    url = Column(String(500), nullable=False, comment="推文 URL")
    created_at = Column(DateTime, default=datetime.utcnow,
                        comment="记录创建时间")
