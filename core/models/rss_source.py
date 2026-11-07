from .base import Base, Column, String, Integer, DateTime, Boolean, Text


class RssSource(Base):
    """外部 RSS 订阅源"""
    from_attributes = True
    __tablename__ = 'rss_sources'
    id = Column(String(255), primary_key=True)
    name = Column(String(255))  # 源名称（为空时使用 feed 自带标题）
    url = Column(String(500), nullable=False)  # RSS 地址
    enabled = Column(Boolean, default=True)  # 是否启用
    fetch_interval = Column(Integer, default=360)  # 抓取间隔（分钟），默认6小时
    last_fetched_at = Column(DateTime)  # 最后抓取时间
    last_error = Column(Text)  # 最近一次抓取的错误信息
    created_at = Column(DateTime)
    updated_at = Column(DateTime)

    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'url': self.url,
            'enabled': bool(self.enabled),
            'fetch_interval': self.fetch_interval,
            'last_fetched_at': self.last_fetched_at.isoformat() if self.last_fetched_at else None,
            'last_error': self.last_error,
        }
