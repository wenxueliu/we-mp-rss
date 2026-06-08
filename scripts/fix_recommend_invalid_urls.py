#!/usr/bin/env python3
"""修复 recommend_contents 表中已知的脏数据

两类问题（见 commit message: 推荐内容点击跳转修复）：

1) B 站失效视频：title 为 "已失效视频" / "视频已失效" 等黑名单值，
   点开跳到 B 站"出错啦"页面。处理：将 is_processed 标记为 True
   （从推荐列表隐藏，等于"软删除"），status 设为 'rejected'。

2) 知乎 URL 拼接错误：autocli 偶尔返回
   `https://www.zhihu.com//zhuanlan.zhihu.com/p/xxx`（双斜杠），
   点开直接 404。处理：调用与 collector 同一份规范化函数修复 url。

安全纪律（按 feedback_production_db_safety.md）：
- 必须显式 --db 覆盖数据库；不传默认用项目主 db.db（生产库）。
- 默认 --dry-run 只输出预演结果，不写入。需加 --apply 才真改。
- 写入前自动先 backup 一次（拷贝 <db> 为 <db>.bak.<timestamp>）。
- 任何 UPDATE/INSERT/COMMIT 都包在 try/except + 失败回滚。

用法：
    # 1) 仅预演（默认就是 dry-run）
    python scripts/fix_recommend_invalid_urls.py --db test/data/db_test.db

    # 2) 真改
    python scripts/fix_recommend_invalid_urls.py --db test/data/db_test.db --apply
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, urlunparse

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("fix_recommend_invalid_urls")

# ---- B 站失效视频 title 黑名单（与 collector 保持一致） ----
BILI_INVALID_TITLE_BLACKLIST = {
    "已失效视频",
    "视频已失效",
    "已删除",
    "视频已删除",
    "该视频已被删除",
}


# ---- 知乎 URL 规范化（与 collector 保持一致） ----
def _normalize_zhihu_url(u: str) -> tuple[str, str]:
    if not u:
        return u, ""
    try:
        p = urlparse(u)
    except Exception:
        return u, ""
    if p.path.startswith("//"):
        inner = urlparse("https:" + p.path)
        if inner.netloc and inner.path.startswith("/"):
            fixed = urlunparse(("https", inner.netloc, inner.path, "", "", ""))
            return fixed, "deduped_double_slash"
    return u, ""


def _connect(db_path: str):
    """直接走 sqlite3（避开 ORM 会话，方便 dry-run 模式单开连接）"""
    if not os.path.exists(db_path):
        raise SystemExit(f"数据库文件不存在: {db_path}")
    import sqlite3
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def _backup(db_path: str) -> str:
    """cp 一份 .bak.<timestamp>。已存在同名 .bak 时序追加微秒避免覆盖"""
    ts = datetime.utcnow().strftime("%Y%m%d%H%M%S")
    bak = f"{db_path}.bak.{ts}"
    if os.path.exists(bak):
        # 极端情况：同一秒重复跑，加微秒区分
        ts2 = datetime.utcnow().strftime("%Y%m%d%H%M%S%f")
        bak = f"{db_path}.bak.{ts2}"
    shutil.copy2(db_path, bak)
    return bak


def _scan_bili_invalid(conn, include_processed: bool = True) -> list[sqlite3.Row]:
    """B 站失效视频：title 命中黑名单的行

    Args:
        include_processed: True=全部命中行（含已软删除）,
                          False=只算推荐列表可见的（is_processed=0）
    """
    placeholders = ",".join("?" * len(BILI_INVALID_TITLE_BLACKLIST))
    sql = f"""
        SELECT id, title, url, source_type, source_name
        FROM recommend_contents
        WHERE source_type = 'bilibili'
          AND title IN ({placeholders})
          {"" if include_processed else "AND is_processed = 0"}
        ORDER BY id
    """
    return list(conn.execute(sql, tuple(BILI_INVALID_TITLE_BLACKLIST)))


def _scan_zhihu_bad_urls(conn) -> list[tuple[sqlite3.Row, str, str]]:
    """知乎 url 拼接错误的所有行 + 修复后的新 url + reason"""
    cur = conn.execute(
        "SELECT id, title, url, source_type, source_name "
        "FROM recommend_contents WHERE source_type='zhihu' AND url IS NOT NULL"
    )
    out = []
    for row in cur.fetchall():
        fixed, reason = _normalize_zhihu_url(row["url"])
        if reason:
            out.append((row, fixed, reason))
    return out


def _apply_bili_fix(conn, ids: list[int]) -> int:
    """标记 B 站失效视频为 is_processed + status=rejected"""
    if not ids:
        return 0
    placeholders = ",".join("?" * len(ids))
    cur = conn.execute(
        f"UPDATE recommend_contents "
        f"SET is_processed = 1, status = 'rejected', updated_at = ? "
        f"WHERE id IN ({placeholders}) AND source_type = 'bilibili'",
        [datetime.utcnow().isoformat(sep=" ")] + ids,
    )
    return cur.rowcount


def _apply_zhihu_fix(conn, updates: list[tuple[int, str]]) -> int:
    """修复知乎 url 拼接错误"""
    affected = 0
    for row_id, new_url in updates:
        cur = conn.execute(
            "UPDATE recommend_contents SET url = ?, updated_at = ? "
            "WHERE id = ? AND source_type = 'zhihu'",
            (new_url, datetime.utcnow().isoformat(sep=" "), row_id),
        )
        affected += cur.rowcount
    return affected


def main():
    ap = argparse.ArgumentParser(
        description="修复 recommend_contents 表中已知的脏数据（dry-run 默认）"
    )
    ap.add_argument(
        "--db", required=True,
        help="数据库文件路径（绝对路径或相对项目根的相对路径）",
    )
    ap.add_argument(
        "--apply", action="store_true",
        help="实际写入；不带则只预演不改动（强烈建议先 dry-run）",
    )
    args = ap.parse_args()

    db_path = os.path.abspath(args.db)
    is_apply = args.apply
    mode = "APPLY" if is_apply else "DRY-RUN"
    log.info("模式: %s  |  数据库: %s", mode, db_path)

    conn = _connect(db_path)
    try:
        # ---- 1) B 站失效视频 ----
        bili_rows = _scan_bili_invalid(conn)
        log.info("B 站失效视频: 命中 %d 条", len(bili_rows))
        if bili_rows:
            for r in bili_rows[:5]:
                log.info("  sample id=%d title=%r url=%s", r["id"], r["title"], r["url"])
            if len(bili_rows) > 5:
                log.info("  ... 还有 %d 条", len(bili_rows) - 5)

        # ---- 2) 知乎 URL 拼接错误 ----
        zhihu_rows = _scan_zhihu_bad_urls(conn)
        log.info("知乎 URL 拼接错误: 命中 %d 条", len(zhihu_rows))
        for row, fixed, reason in zhihu_rows:
            log.info("  id=%d  %s", row["id"], reason)
            log.info("    old: %s", row["url"])
            log.info("    new: %s", fixed)

        if not is_apply:
            log.info("[DRY-RUN] 未做任何改动。带 --apply 才会入库。")
            log.info("[DRY-RUN] 预演汇总: bili_reject=%d  zhihu_url_fix=%d",
                     len(bili_rows), len(zhihu_rows))
            return 0

        # ---- 写入 ----
        # 备份
        bak = _backup(db_path)
        log.info("已备份: %s", bak)

        # 一次事务包起来；失败全部回滚
        try:
            bili_ids = [r["id"] for r in bili_rows]
            n1 = _apply_bili_fix(conn, bili_ids)
            n2 = _apply_zhihu_fix(conn, [(r["id"], fixed) for r, fixed, _ in zhihu_rows])
            conn.commit()
            log.info("写入完成: bili_reject=%d  zhihu_url_fix=%d", n1, n2)
        except Exception:
            conn.rollback()
            log.exception("写入失败，已回滚。可用备份恢复: %s", bak)
            return 1
        finally:
            conn.close()

        # 复查：再扫一次，确认全部清理
        log.info("--- 复查（只算推荐列表可见 is_processed=0 的） ---")
        conn2 = _connect(db_path)
        try:
            remain_bili = _scan_bili_invalid(conn2, include_processed=False)
            remain_zhihu = _scan_zhihu_bad_urls(conn2)
            log.info("复查 bili 残留（推荐列表可见）: %d  |  复查 zhihu 残留: %d",
                     len(remain_bili), len(remain_zhihu))
        finally:
            conn2.close()
    finally:
        try:
            conn.close()
        except Exception:
            pass

    return 0


if __name__ == "__main__":
    sys.exit(main())
