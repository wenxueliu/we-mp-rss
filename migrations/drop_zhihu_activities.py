#!/usr/bin/env python3
"""
数据库迁移脚本：删除 zhihu_activities 表。

原因：Zhihu 主采集器不再写 zhihu_activities,改为直接写 recommend_contents(跟
Twitter/Bilibili 一样)。该表数据已无价值(已经按用户决策当作普通文本,且新数据
会进 recommend_contents),不迁移。

执行方式：
  # 在测试库上验证(推荐先验证)
  python3 migrations/drop_zhihu_activities.py --db sqlite:///test/data/db_test.db --dry-run

  # 测试库实跑
  python3 migrations/drop_zhihu_activities.py --db sqlite:///test/data/db_test.db

  # 生产库实跑(默认连 config.yaml 里的生产库)
  python3 migrations/drop_zhihu_activities.py

安全特性：
  - --dry-run 模式只打印动作,不执行
  - --db 参数可指定任意 db,避免误连生产
  - 默认连接来自 config.yaml(cfg.get("db"))
  - DROP 不可逆,迁移前会打印表行数供确认
"""
import argparse
import sys
from sqlalchemy import text, create_engine
from core.print import print_info, print_warning, print_error, print_success


def _table_exists(conn, table_name: str) -> bool:
    r = conn.execute(text(
        f"SELECT name FROM sqlite_master WHERE type='table' AND name='{table_name}'"
    )).fetchone()
    return r is not None


def _row_count(conn, table_name: str) -> int:
    r = conn.execute(text(f"SELECT COUNT(*) FROM \"{table_name}\"")).fetchone()
    return r[0] if r else 0


def migrate(db_url: str, dry_run: bool = False) -> None:
    print_info(f"连接: {db_url}")
    print_info(f"模式: {'DRY-RUN(只读)' if dry_run else 'EXECUTING'}")

    engine = create_engine(db_url, isolation_level=None)  # AUTOCOMMIT for SQLite DDL
    with engine.connect() as conn:
        if not _table_exists(conn, "zhihu_activities"):
            print_info("zhihu_activities 不存在,跳过")
            return

        row_count = _row_count(conn, "zhihu_activities")
        print_info(f"zhihu_activities 当前行数: {row_count}")

        if dry_run:
            print_info(f"[DRY-RUN] 将执行: DROP TABLE IF EXISTS zhihu_activities")
            print_info(f"[DRY-RUN] 影响: 删除 {row_count} 行(若有)")
            return

        # 二次确认:有数据时打印警告
        if row_count > 0:
            print_warning(
                f"即将删除 {row_count} 行数据,确认继续? (3 秒后执行,Ctrl+C 取消)"
            )
            import time
            time.sleep(3)

        try:
            conn.execute(text("DROP TABLE IF EXISTS zhihu_activities"))
            print_success(f"zhihu_activities 已删除(原 {row_count} 行)")
        except Exception as e:
            print_error(f"删除失败: {e}")
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="删除 zhihu_activities 表")
    parser.add_argument(
        "--db",
        default=None,
        help="SQLAlchemy 数据库连接串(如 sqlite:///test/data/db_test.db)。"
             "不传则从 config.yaml 读 cfg.db",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印要执行的动作,不实际执行",
    )
    args = parser.parse_args()

    if args.db:
        db_url = args.db
    else:
        from core.config import cfg
        db_url = cfg.get("db")
        if not db_url:
            print_error("未指定 --db,且 config.yaml 中没有 db 配置")
            sys.exit(1)

    try:
        migrate(db_url, dry_run=args.dry_run)
    except Exception as e:
        print_error(f"迁移失败: {e}")
        sys.exit(1)
