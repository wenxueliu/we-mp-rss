#!/usr/bin/env python3
"""
数据库迁移脚本：创建 wechat_accounts + wechat_articles 表

两张表：
  - wechat_accounts：唯一键为 id (= __biz base64 解码后的数字 ID)
  - wechat_articles：url 唯一，外键 account_id → wechat_accounts.id

后续追加：wechat_accounts 加 url（采集书签） + last_collected_at 两列。

执行方式：
    python migrations/add_wechat_accounts_articles.py
    python migrations/add_wechat_accounts_articles.py --db sqlite:///test/data/db_test.db
    python migrations/add_wechat_accounts_articles.py --dry-run

幂等：
  - Base.metadata.create_all() 重复执行不会破坏现有数据
  - ALTER TABLE 步骤会先检查列是否存在再加

安全：
    --db       覆盖 cfg 中的数据库连接；不传则使用 cfg 默认值
    --dry-run  只打印将执行的 DDL，不实际写入
"""
import argparse
import sys
from pathlib import Path

# Ensure repo root is on the path so `core.*` imports work when this script
# is run from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db import DB
from core.config import cfg
from core.print import print_info, print_error, print_success


def build_ddl(engine) -> list[str]:
    """Render the CREATE TABLE / CREATE INDEX statements for the new tables
    without executing them. Works for SQLite and MySQL uniformly."""
    from sqlalchemy.schema import CreateTable, CreateIndex

    from core.models import WechatAccount, WechatArticle  # noqa: F401

    stmts: list[str] = []
    for table in (WechatAccount.__table__, WechatArticle.__table__):
        stmts.append(str(CreateTable(table).compile(engine)).strip() + ";")
        for idx in table.indexes:
            stmts.append(str(CreateIndex(idx).compile(engine)).strip() + ";")
    return stmts


def build_alter_stmts(engine) -> list[str]:
    """ALTER TABLE statements for adding new columns to existing
    wechat_accounts table (idempotent — guarded by column-existence check
    in migrate())."""
    # DATETIME works for both SQLite (stored as TEXT) and MySQL.
    return [
        "ALTER TABLE wechat_accounts ADD COLUMN url VARCHAR(500)",
        "ALTER TABLE wechat_accounts ADD COLUMN last_collected_at DATETIME",
        "CREATE INDEX IF NOT EXISTS ix_wechat_accounts_last_collected_at "
        "ON wechat_accounts (last_collected_at)",
    ]


def migrate(db_url: str | None = None, dry_run: bool = False):
    if db_url:
        DB.init(db_url)
    else:
        # Re-init against current cfg so the engine URL is up to date
        DB.init(cfg.get("db"))

    engine = DB.get_engine()

    # 触发模型注册
    from core.models import WechatAccount, WechatArticle  # noqa: F401
    from core.models.base import Base

    inspector = __import__("sqlalchemy").inspect(engine)
    existing = set(inspector.get_table_names())

    # --- Step 1: create tables if missing ---
    targets = ["wechat_accounts", "wechat_articles"]
    missing = [t for t in targets if t not in existing]

    if missing:
        print_info(f"Step 1 — 将创建：{', '.join(missing)}  on {engine.url}")
        if dry_run:
            print_info("--dry-run：以下 DDL 将被执行（未实际写入）")
            for stmt in build_ddl(engine):
                print(stmt)
        else:
            try:
                Base.metadata.create_all(engine)
                print_success("wechat_accounts / wechat_articles 表创建完成")
            except Exception as e:
                print_error(f"创建表失败: {e}")
                raise
    else:
        print_info("Step 1 — wechat_accounts / wechat_articles 已存在，跳过 CREATE")

    # --- Step 2: add new columns to existing wechat_accounts ---
    if "wechat_accounts" not in existing:
        print_info("Step 2 — wechat_accounts 刚创建，已包含新列，跳过 ALTER")
        return

    account_columns = {c["name"] for c in inspector.get_columns("wechat_accounts")}
    alter_plan: list[str] = []
    if "url" not in account_columns:
        alter_plan.append("ALTER TABLE wechat_accounts ADD COLUMN url VARCHAR(500)")
    if "last_collected_at" not in account_columns:
        alter_plan.append("ALTER TABLE wechat_accounts ADD COLUMN last_collected_at DATETIME")

    # Index for last_collected_at
    index_names = {i["name"] for i in inspector.get_indexes("wechat_accounts")}
    if "ix_wechat_accounts_last_collected_at" not in index_names:
        alter_plan.append(
            "CREATE INDEX IF NOT EXISTS ix_wechat_accounts_last_collected_at "
            "ON wechat_accounts (last_collected_at)"
        )

    if not alter_plan:
        print_info("Step 2 — wechat_accounts 新列与索引均已存在，跳过 ALTER")
        return

    print_info(f"Step 2 — 将执行：{len(alter_plan)} 条 ALTER  on {engine.url}")

    if dry_run:
        print_info("--dry-run：以下 ALTER 将被执行（未实际写入）")
        for stmt in alter_plan:
            print(stmt)
        return

    from sqlalchemy import text
    try:
        with engine.begin() as conn:
            for stmt in alter_plan:
                conn.execute(text(stmt))
        print_success(f"wechat_accounts 新列/索引已添加: {len(alter_plan)} 条")
    except Exception as e:
        print_error(f"ALTER 失败: {e}")
        raise


if __name__ == "__main__":
    ap = argparse.ArgumentParser(
        description="创建/升级 wechat_accounts / wechat_articles 表（幂等）",
    )
    ap.add_argument(
        "--db",
        help="数据库连接 URL（如 sqlite:///test/data/db_test.db）；不传则用 cfg 默认值",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印 DDL，不实际写入数据库",
    )
    args = ap.parse_args()
    migrate(db_url=args.db, dry_run=args.dry_run)