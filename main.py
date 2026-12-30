import sys
import uvicorn
from core.config import cfg
if cfg.get("redis.server.enabled", False):
        from tools.redis_server import run_redis_server
        run_redis_server(config_path="config.yaml")
from core.print import print_warning, print_info, print_success
import threading
import os


def run_collector():
    """采集器 CLI 入口 — 启动 DB 轮询调度

    用法: python3 main.py collector [--poll-interval 60] [--db <连接串>]
    """
    import logging
    # stdlib logger (collectors.framework.poller 等模块) 默认无 handler,
    # 输出会走 lastResort → 完全消失。basicConfig 把 poller 日志接到 stdout。
    logging.basicConfig(
        level=logging.INFO,
        format='[%(levelname)s] %(name)s: %(message)s',
    )
    import argparse
    from core.database import DB
    from collectors.framework.poller import start_polling
    from collectors.zhihu.collector import ZhihuCollector
    from collectors.twitter.collector import TwitterCollector
    from collectors.hackernews.collector import HackerNewsCollector
    from collectors.wx.collector import WxCollector
    from collectors.bilibili.collector import BilibiliFavoriteCollector, BilibiliDynamicCollector

    parser = argparse.ArgumentParser(description="shiji 采集器进程")
    parser.add_argument(
        "--poll-interval",
        type=int,
        default=60,
        help="DB 轮询间隔（秒），默认 60",
    )
    parser.add_argument(
        "--db",
        help="数据库连接字符串，覆盖配置文件中的 db，例如 sqlite:///test/data/db_test.db",
    )
    args = parser.parse_args()

    if args.db:
        DB.init(args.db)
        print_info(f"采集器使用指定数据库: {args.db}")

    print_info(f"采集器进程启动 — 轮询间隔: {args.poll_interval}s")

    # 注册所有采集器
    collector_map = {
        "zhihu": ZhihuCollector(),
        "twitter": TwitterCollector(),
        "hackernews": HackerNewsCollector(),
        "wx": WxCollector(),
        "bilibili": BilibiliFavoriteCollector(),
        "bilibili_dynamic": BilibiliDynamicCollector(),
    }
    print_info(f"已注册采集器: {', '.join(collector_map.keys())}")

    # 启动 DB 轮询
    start_polling(
        session_factory=DB.get_session,
        collector_map=collector_map,
        poll_interval=args.poll_interval,
    )


if __name__ == '__main__':
    # 子命令路由: python3 main.py collector [--poll-interval 60]
    if len(sys.argv) > 1 and sys.argv[1] == "collector":
        # 移除 'collector' 参数，让 argparse 只处理 --poll-interval
        sys.argv.pop(1)
        run_collector()
        sys.exit(0)

    # --db 参数：覆盖数据库连接，在 DB 初始化前设置环境变量
    if '--db' in sys.argv:
        idx = sys.argv.index('--db')
        if idx + 1 < len(sys.argv):
            _db_val = sys.argv.pop(idx + 1)
            sys.argv.pop(idx)
            os.environ["DB"] = _db_val
            print_info(f"使用指定数据库: {_db_val}")

    # 启动级联同步服务（如果配置为子节点）
    cascade_service_started = False
    if cfg.get("cascade.enabled", False) and cfg.get("cascade.node_type") == "child":
        try:
            from jobs.cascade_sync import cascade_sync_service
            from jobs.cascade_task_dispatcher import start_child_task_worker
            import asyncio
            
            cascade_sync_service.initialize()
            if cascade_sync_service.sync_enabled:
                # 在后台线程启动同步服务
                def run_sync():
                    asyncio.run(cascade_sync_service.start_periodic_sync())
                
                sync_thread = threading.Thread(target=run_sync, daemon=True)
                sync_thread.start()
                
                # 启动子节点任务拉取器
                poll_interval = cfg.get("cascade.task_poll_interval", 30)
                
                def run_task_worker():
                    asyncio.run(start_child_task_worker(poll_interval=poll_interval))
                
                task_worker_thread = threading.Thread(target=run_task_worker, daemon=True)
                task_worker_thread.start()
                
                cascade_service_started = True
                print_success(f"级联同步服务已启动，任务拉取间隔: {poll_interval}秒")
        except Exception as e:
            print_warning(f"启动级联同步服务失败: {str(e)}")
    else:
        print_info("级联模式未启用或当前节点为父节点")
    
    if not cascade_service_started:
        print_info("启动网关定时调度服务")
        import asyncio
        from jobs.cascade_task_dispatcher import cascade_schedule_service
        cascade_schedule_service.start()

    # 初始化数据库表结构（幂等，仅在表不存在时创建）
    from core.db import DB
    DB.create_tables()

    if  cfg.args.job =="True" and cfg.get("server.enable_job",False):
        # 交给 FastAPI startup 在应用进程内启动，避免 reload 模式下调度器与 API 分属不同进程
        os.environ["WERSS_RUN_SCHEDULER"] = "1"
        print_success("定时任务将在应用启动后运行")
    else:
        print_warning("未开启定时任务")
    
    if cfg.get("gather.content_auto_check",False):
        from jobs import start_fix_article
        start_fix_article()
        print_success("已开启自动修正文章任务")
    else:
        print_warning("未开启自动修正文章任务")
    print("启动服务器")
    AutoReload=cfg.get("server.auto_reload",False)
    thread=cfg.get("server.threads",1)
    reload_dirs = ["apis", "core", "driver", "jobs", "schemas", "tools", "views", "web_ui"]
    uvicorn.run("web:app", host="0.0.0.0", port=int(cfg.get("port",8001)),
            reload=AutoReload,
            reload_dirs=reload_dirs,
            reload_excludes=['static','data','node_modules','*.pnpm*'],
            workers=thread,
            )
    pass
