"""Twitter 增量 → 时间窗口停止 — dry-run 验证

目的：验证改用"整页 timestamp 均 < cutoff 才停"后的行为是否符合预期。
不依赖真实 Chrome / autocli,纯 mock 跑 TwitterCollector.sync()。

用法: cd services/shiji && python3 _dryrun_twitter_timewindow.py

覆盖场景:
  TEST 1 混排页(URL 重复的旧 + URL 新的新) → 继续翻页,只写新内容
  TEST 2 整页都旧,URL 都已在 DB → 立即 NO_MORE,0 新写入
  TEST 3 整页都旧但 URL 是新 → 写入但 page_all_old → NO_MORE 停
  TEST 4 timestamp 无法解析 → 视为新内容,继续翻(不漏数据)
  TEST 5 cutoff fallback: 无 SUCCESS metadata → tweets.MAX 解析值
  TEST 6 cutoff fallback: 全空 → epoch
  TEST 7 FULL 模式不被 cutoff 影响,URL 已存在就跳过
"""
import os
import sys
import tempfile
from datetime import datetime, timezone
from unittest.mock import patch

# 准备临时 DB
tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
tmp_db.close()
os.environ["DB"] = f"sqlite:///{tmp_db.name}"

from core.database import DB                                  # noqa: E402
from core.models.tweet import Tweet                          # noqa: E402
from core.models.collector_metadata import CollectorSyncMetadata  # noqa: E402
from core.recommend.models import RecommendContent           # noqa: E402
from collectors.framework.enums import SyncType, CollectorStatus  # noqa: E402
from collectors.framework.base import SyncResult             # noqa: E402
from collectors.twitter.collector import TwitterCollector    # noqa: E402
from collectors.twitter.adapter import TwitterAdapter        # noqa: E402

PASSED = []
FAILED = []


def report(name, ok, detail=""):
    tag = "PASS" if ok else "FAIL"
    print(f"  [{tag}] {name}" + (f" — {detail}" if detail else ""))
    (PASSED if ok else FAILED).append(name)


def make_tweet_url(id, ts_str, url):
    """构造一条推文字典,URL 由调用方指定(便于跟 seed 对齐)"""
    return {
        "id": str(id),
        "author": "u", "name": "u",
        "text": f"text {id}",
        "likes": 0, "retweets": 0, "replies": 0, "views": "0",
        "timestamp": ts_str,
        "url": url,
        "cursor": f"cursor_after_{id}",
    }


def make_adapter(pages):
    """构造 fetch_timeline_page 的 mock,按调用顺序返回 pages。
    第 N 页后固定返回 NO_MORE(模拟到末尾)。"""
    state = {"i": 0}

    def fake(self, limit, cursor):
        i = state["i"]
        if i >= len(pages):
            return [], SyncResult(
                status=CollectorStatus.NO_MORE, cursor="",
                items_total=0,
            )
        page = pages[i]
        next_cur = f"page_{i+2}_cursor"
        state["i"] += 1
        return page, SyncResult(
            status=CollectorStatus.SUCCESS if page else CollectorStatus.NO_MORE,
            cursor=next_cur,
            items_total=len(page),
        )

    return fake, state


def reset_db():
    db = DB.get_session()
    try:
        db.query(CollectorSyncMetadata).delete()
        db.query(RecommendContent).delete()
        db.query(Tweet).delete()
        db.commit()
    finally:
        db.close()


def seed_old_tweets(n, old_ts, author="u"):
    """灌 n 条 6/17 旧推文,URL 形如 https://x.com/{author}/status/old_{i}"""
    db = DB.get_session()
    try:
        for i in range(n):
            db.add(Tweet(
                tweet_id=f"old_{i}", author=author, name=author,
                text="x", tweet_timestamp=old_ts,
                url=f"https://x.com/{author}/status/old_{i}",
            ))
        db.commit()
    finally:
        db.close()


def seed_success_metadata(dt):
    db = DB.get_session()
    try:
        db.add(CollectorSyncMetadata(
            source="twitter", sync_type="incremental",
            last_status="SUCCESS", last_cursor="",
            items_fetched=0, items_total=0, error_message=None,
            started_at=dt, completed_at=dt,
        ))
        db.commit()
    finally:
        db.close()


# ────────────────────────── 启动 ──────────────────────────
DB.init(f"sqlite:///{tmp_db.name}")
DB.create_tables()

old_ts = "Wed Jun 17 12:00:00 +0000 2026"
new_ts = "Mon Jun 22 06:00:00 +0000 2026"
cutoff_dt = datetime(2026, 6, 21, 22, 0, 0, tzinfo=timezone.utc)


# ========== TEST 1: 混排页不停,只写新内容 ==========
print("\n=== TEST 1: 混排页(URL 重复的旧 + URL 新的新) → 继续翻页 ===")
reset_db()
seed_old_tweets(20, old_ts)
seed_success_metadata(cutoff_dt)

# Page 1: 2 条 URL 在 DB 的旧推文 + 2 条 URL 新的新推文
page1 = [
    make_tweet_url(1, old_ts, "https://x.com/u/status/old_0"),  # 旧+URL 重复 → 跳过
    make_tweet_url(2, new_ts, "https://x.com/u_b/status/2"),    # 新 → 写入,page_all_old=False
    make_tweet_url(3, old_ts, "https://x.com/u/status/old_1"),  # 旧+URL 重复 → 跳过
    make_tweet_url(4, new_ts, "https://x.com/u_d/status/4"),    # 新 → 写入,page_all_old=False
]
# Page 2: 整页都旧,URL 都重复 → 全部跳过,page_all_old=True → NO_MORE
page2 = [
    make_tweet_url(5, old_ts, "https://x.com/u/status/old_2"),
    make_tweet_url(6, old_ts, "https://x.com/u/status/old_3"),
]
fake, state = make_adapter([page1, page2])

collector = TwitterCollector(adapter=TwitterAdapter())
with patch.object(TwitterAdapter, "fetch_timeline_page", new=fake):
    result = collector.sync(SyncType.INCREMENTAL)

db = DB.get_session()
new_count = db.query(Tweet).filter(
    Tweet.url.in_([
        "https://x.com/u_b/status/2",
        "https://x.com/u_d/status/4",
    ])
).count()
db.close()

report("status=NO_MORE", result.status.value == "NO_MORE",
       f"got {result.status.value}")
report("items_fetched=2 (只写 2 条新)", result.items_fetched == 2,
       f"got {result.items_fetched}")
report("翻到第 2 页", state["i"] == 2, f"pages consumed={state['i']}")
report("cursor 推进到下一页(不死循环)", result.cursor == "page_3_cursor",
       f"got '{result.cursor}'")
report("DB 新内容 2 条", new_count == 2, f"got {new_count}")


# ========== TEST 2: 整页都旧(URL 已在 DB) → 立即停,0 新写入 ==========
print("\n=== TEST 2: 整页都旧,URL 已在 DB → 立即 NO_MORE ===")
reset_db()
seed_old_tweets(10, old_ts)
seed_success_metadata(cutoff_dt)

# Page 1: 全部 timestamp 旧 + URL 全部已存在 → 全跳过,page_all_old=True → NO_MORE
page1 = [make_tweet_url(i, old_ts, f"https://x.com/u/status/old_{i}")
         for i in range(10)]
fake, state = make_adapter([page1])

collector = TwitterCollector(adapter=TwitterAdapter())
with patch.object(TwitterAdapter, "fetch_timeline_page", new=fake):
    result = collector.sync(SyncType.INCREMENTAL)

report("status=NO_MORE", result.status.value == "NO_MORE",
       f"got {result.status.value}")
report("items_fetched=0 (URL 全重复不写)", result.items_fetched == 0,
       f"got {result.items_fetched}")
report("cursor 推进到下一页(不死循环)", result.cursor == "page_2_cursor",
       f"got '{result.cursor}'")


# ========== TEST 3: 整页都旧但 URL 是新 → 写入但停止 ==========
print("\n=== TEST 3: 整页都旧,URL 是新 → 写入但 page_all_old 停 ===")
reset_db()
seed_old_tweets(0, old_ts)  # tweets 表空
seed_success_metadata(cutoff_dt)

# Page 1: 全部 timestamp 旧,URL 都不在 DB(因为 tweets 表空)
page1 = [
    make_tweet_url(100, old_ts, "https://x.com/u_x/status/100"),
    make_tweet_url(101, old_ts, "https://x.com/u_y/status/101"),
]
fake, state = make_adapter([page1])

collector = TwitterCollector(adapter=TwitterAdapter())
with patch.object(TwitterAdapter, "fetch_timeline_page", new=fake):
    result = collector.sync(SyncType.INCREMENTAL)

report("status=NO_MORE", result.status.value == "NO_MORE",
       f"got {result.status.value}")
report("items_fetched=2 (URL 是新就写)", result.items_fetched == 2,
       f"got {result.items_fetched}")


# ========== TEST 4: timestamp 无法解析 → 视为新内容 ==========
print("\n=== TEST 4: timestamp 无法解析 → 视为新内容,不漏数据 ===")
reset_db()
seed_old_tweets(0, old_ts)
seed_success_metadata(cutoff_dt)

tweet_bad = make_tweet_url(300, "", "https://x.com/u_bad/status/300")
page1 = [tweet_bad]
fake, state = make_adapter([page1])

collector = TwitterCollector(adapter=TwitterAdapter())
with patch.object(TwitterAdapter, "fetch_timeline_page", new=fake):
    result = collector.sync(SyncType.INCREMENTAL)

db = DB.get_session()
saved = db.query(Tweet).filter(Tweet.tweet_id == "300").first() is not None
db.close()

report("写入 1 条", result.items_fetched == 1, f"got {result.items_fetched}")
report("DB 实际存在", saved)


# ========== TEST 5: cutoff fallback 到 tweets.MAX ==========
print("\n=== TEST 5: cutoff fallback — 无 SUCCESS metadata → tweets.MAX ===")
reset_db()
seed_old_tweets(0, old_ts)
# 不灌 metadata,只灌 1 条 6/17 推文
db = DB.get_session()
db.add(Tweet(tweet_id="fb_1", author="u", name="u", text="x",
             tweet_timestamp=old_ts, url="https://x.com/u/status/fb_1"))
db.commit()
db.close()

db = DB.get_session()
cutoff = TwitterCollector._compute_incremental_cutoff(db)
db.close()
report("cutoff 解析为 2026-06-17",
       cutoff.year == 2026 and cutoff.month == 6 and cutoff.day == 17,
       f"got {cutoff.isoformat()}")


# ========== TEST 6: cutoff 全空 fallback → epoch ==========
print("\n=== TEST 6: cutoff fallback — 全空 → epoch ===")
reset_db()

db = DB.get_session()
cutoff = TwitterCollector._compute_incremental_cutoff(db)
db.close()
report("cutoff = epoch (datetime.min)",
       cutoff.year == 1 and cutoff.month == 1 and cutoff.day == 1,
       f"got {cutoff.isoformat()}")


# ========== TEST 7: FULL 模式不被 cutoff 影响,URL 已存在就跳过 ==========
print("\n=== TEST 7: FULL 模式不走时间窗口逻辑 ===")
reset_db()
seed_old_tweets(5, old_ts)  # old_0..old_4
# 不灌 SUCCESS metadata(FULL 模式不读)

# Page 1: 5 条 URL 全部已在 DB → 全跳过
page1 = [make_tweet_url(i, old_ts, f"https://x.com/u/status/old_{i}")
         for i in range(5)]
fake, state = make_adapter([page1])

collector = TwitterCollector(adapter=TwitterAdapter())
with patch.object(TwitterAdapter, "fetch_timeline_page", new=fake):
    result = collector.sync(SyncType.FULL)

# FULL 模式没有 cutoff 判断,page_all_old 永远 False → 走完所有页 → NO_MORE
report("FULL 模式无 cutoff,翻到 NO_MORE",
       result.status.value == "NO_MORE",
       f"got {result.status.value}")
report("FULL 模式跳过已存在 URL,0 新写入",
       result.items_fetched == 0,
       f"got {result.items_fetched}")


# ────────────────────────── 收尾 ──────────────────────────
print("\n" + "=" * 60)
print(f"总计: {len(PASSED)} pass / {len(FAILED)} fail")
if FAILED:
    print("失败项:")
    for n in FAILED:
        print(f"  - {n}")
    sys.exit(1)
else:
    print("✓ 全部通过")

# 清理
os.unlink(tmp_db.name)