#!/usr/bin/env python3
"""数据库迁移：交互表允许保留历史

- 去掉 recommend_interactions 上 (user_id, content_id) 的唯一索引，
  同一内容可以先"跳过"再"喜欢"，画像与校准都取最新一条；
- 补 content_id 单列索引，供校准按内容 join；
- extra_data 字段已存在，现在用来存交互发生时的 JEV 预测快照，无需加列。

执行方式：PYTHONPATH=. python migrations/interaction_history_and_snapshot.py
"""
from sqlalchemy import inspect, text

from core.db import DB
from core.print import print_error, print_info, print_success

TABLE = "recommend_interactions"
PAIR_INDEX = "idx_interaction_user_content"
CONTENT_INDEX = "idx_interaction_content"


def _index_map(engine) -> dict:
    inspector = inspect(engine)
    return {idx["name"]: idx for idx in inspector.get_indexes(TABLE)}


def migrate():
    print_info("开始迁移：交互表改为历史追加")

    engine = DB.get_engine()
    session = DB.get_session()

    try:
        inspector = inspect(engine)
        if TABLE not in inspector.get_table_names():
            print_error(f"{TABLE} 表不存在，跳过迁移")
            return

        indexes = _index_map(engine)

        with engine.begin() as conn:
            pair_index = indexes.get(PAIR_INDEX)
            if pair_index is None:
                print_info(f"{PAIR_INDEX} 不存在，创建非唯一索引")
                conn.execute(
                    text(
                        f"CREATE INDEX IF NOT EXISTS {PAIR_INDEX} "
                        f"ON {TABLE} (user_id, content_id)"
                    )
                )
            elif pair_index.get("unique"):
                print_info(f"{PAIR_INDEX} 目前唯一，改为非唯一")
                conn.execute(text(f"DROP INDEX {PAIR_INDEX}"))
                conn.execute(
                    text(
                        f"CREATE INDEX {PAIR_INDEX} "
                        f"ON {TABLE} (user_id, content_id)"
                    )
                )
                print_success("唯一索引已改为非唯一索引")
            else:
                print_info(f"{PAIR_INDEX} 已是非唯一索引，跳过")

            if CONTENT_INDEX not in indexes:
                print_info(f"创建 {CONTENT_INDEX}")
                conn.execute(
                    text(
                        f"CREATE INDEX IF NOT EXISTS {CONTENT_INDEX} "
                        f"ON {TABLE} (content_id)"
                    )
                )
                print_success("content_id 索引创建成功")
            else:
                print_info(f"{CONTENT_INDEX} 已存在，跳过")

        print_success("数据库迁移完成！")
    except Exception as e:
        print_error(f"数据库迁移失败: {e}")
        raise
    finally:
        session.close()


if __name__ == "__main__":
    migrate()
