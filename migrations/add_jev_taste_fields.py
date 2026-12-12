#!/usr/bin/env python3
"""
数据库迁移脚本：为推荐模块添加 JEV 兴趣打分字段与画像缓存表
执行方式：python migrations/add_jev_taste_fields.py
"""
from sqlalchemy import inspect, text

from core.db import DB
from core.recommend.models import RecommendTasteProfile
from core.print import print_info, print_error, print_success


CONTENT_COLUMNS = {
    "jev_like_prob": "FLOAT",
    "jev_decision": "VARCHAR(20)",
    "jev_scored_at": "DATETIME",
    "jev_profile_version": "VARCHAR(64)",
}


def migrate():
    """执行数据库迁移"""
    print_info("开始迁移：添加 JEV 兴趣打分字段与画像缓存表")

    engine = DB.get_engine()
    session = DB.get_session()

    try:
        inspector = inspect(engine)
        tables = inspector.get_table_names()

        if "recommend_contents" not in tables:
            print_error("recommend_contents 表不存在，跳过迁移")
            return

        columns = [col["name"] for col in inspector.get_columns("recommend_contents")]
        with engine.begin() as conn:
            for name, col_type in CONTENT_COLUMNS.items():
                if name in columns:
                    print_info(f"{name} 字段已存在，跳过")
                    continue
                print_info(f"添加 {name} 字段...")
                conn.execute(text(f"ALTER TABLE recommend_contents ADD COLUMN {name} {col_type}"))
                print_success(f"{name} 字段添加成功")

        if "recommend_taste_profiles" not in tables:
            print_info("创建 recommend_taste_profiles 表...")
            RecommendTasteProfile.__table__.create(bind=engine, checkfirst=True)
            print_success("recommend_taste_profiles 表创建成功")
        else:
            print_info("recommend_taste_profiles 表已存在，跳过")

        print_success("数据库迁移完成！")

    except Exception as e:
        print_error(f"数据库迁移失败: {e}")
        raise
    finally:
        session.close()


if __name__ == "__main__":
    migrate()
