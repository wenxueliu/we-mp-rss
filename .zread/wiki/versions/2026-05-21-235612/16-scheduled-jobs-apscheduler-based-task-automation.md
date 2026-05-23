The Shiji system employs APScheduler (`BackgroundScheduler`) as its core scheduling engine to orchestrate periodic content collection, data synchronization, and system maintenance tasks. The scheduler layer bridges the gap between persistent task configuration (stored as `MessageTask` records in the database) and runtime execution — translating cron expressions into dispatched jobs that feed into a Redis-backed task queue for asynchronous processing. This page covers the scheduler architecture, job lifecycle, configuration knobs, and integration points with the cascade system.

## Architecture: Task Scheduler as a Central Orchestrator

The scheduling system follows a layered architecture where the `TaskScheduler` class wraps APScheduler with thread-safe job management, and individual job modules register their functions at startup. The bootstrap sequence in `main.py` determines which scheduler mode activates based on cascade configuration.

```mermaid
flowchart TB
    subgraph Bootstrap["Startup (main.py)"]
        A[Config: enable_job] --> B{Cascade enabled?}
        B -->|Yes & Child Node| C[Start Cascade Sync Service]
        C --> C1[Periodic parent sync]
        C --> C2[Task poller worker]
        B -->|No / Parent Node| D[Start Cascade Schedule Service]
        D --> D1[Load MessageTask from DB]
        D1 --> D2[Register cron jobs]
    end

    subgraph Scheduler["APScheduler BackgroundScheduler"]
        E[TaskScheduler wrapper]
        E --> F[Cron Job 1: collect feeds]
        E --> G[Cron Job 2: fix articles]
        E --> H[Cron Job 3: recommend sources]
    end

    subgraph Queue["Task Queue Layer"]
        I[TaskQueueManager]
        J[ContentTaskQueue]
        K[(Redis: pending/current/history)]
    end

    subgraph Execution["Job Execution"]
        L[do_job: per-feed collection]
        M[fetch_articles_without_content]
        N[check_and_fetch_sources]
    end

    subgraph Output["Post-Execution"]
        O[Webhook notification]
        P[MessageTaskTracker progress]
        Q[Cascade result reporting]
    end

    F -->|add_task| I --> L
    G -->|add_task| J --> M
    H --> N
    L --> O
    L --> P
    L --> Q
```

The scheduler itself is not the executor — it is a **trigger** that places work items into one of two task queues (the main `TaskQueue` for feed collection or the `ContentTaskQueue` for content backfill). This decoupling means the scheduler remains lightweight while the queue handles retry logic, concurrency control, and WebSocket status broadcasting.

Sources: [main.py](../main.py#L30-L58), [core/task/task.py](../core/task/task.py#L1-L100)

## TaskScheduler: APScheduler Wrapper with Cron Extensions

The `TaskScheduler` class in `core/task/task.py` provides a thread-safe wrapper around APScheduler's `BackgroundScheduler`, adding several production-grade features:

**Cron Expression Handling**: Supports both 5-field (minute hour day month weekday) and 6-field (with leading seconds) formats. The parser translates cron's Sunday-as-0 convention to APScheduler's Monday-as-0 convention, eliminating a common source of off-by-one errors. A unique extension is the **random time range** syntax — expressions like `*/1~3` in any field get resolved to a random integer within that range at registration time, enabling jitter injection to prevent thundering herd problems.

**Concurrency Controls**: Each job is registered with `max_instances=1` (no concurrent execution of the same job), `coalesce=True` (missed runs merge into one), and `misfire_grace_time=300` (5-minute window before a missed execution is discarded). These settings are critical for long-running collection tasks where a job might still be executing when its next trigger fires.

**Lifecycle Management**: Jobs are internally tracked in a `_jobs` dictionary keyed by UUID (or user-supplied ID). The class supports context manager protocol (`with TaskScheduler() as s:`) for clean startup/shutdown, and exposes `get_scheduler_status()` and `get_job_details()` for runtime introspection — though these are primarily used for debugging rather than exposed through the REST API.

```python
# Typical registration pattern used in jobs/mps.py
scheduler = TaskScheduler()
job_id = scheduler.add_cron_job(
    func=add_job,
    cron_expr=task.cron_exp,       # From MessageTask record
    kwargs={'task': task},
    job_id=str(task.id),
    tag="定时采集"
)
```

Sources: [core/task/task.py](../core/task/task.py#L50-L160), [core/task/task.py](../core/task/task.py#L205-L260)

## Job Modules: What Gets Scheduled and When

The `jobs/` directory contains twelve modules, each encapsulating a distinct scheduled responsibility. They divide into three categories:

**Content Collection Jobs**: The primary workload. `mps.py` defines `start_job()` as the entry point — it queries all `MessageTask` records with `status=1` (enabled), extracts their `cron_exp` field, and registers a cron job for each. When triggered, `add_job()` resolves the configured feeds (via `get_feeds()` which deserializes the `mps_id` JSON field), then enqueues them into the `TaskQueue` via `TaskQueue.add_task()`. The actual per-feed work happens in `do_job()`, which instantiates `WxGather().Model()` and calls `get_Articles()` with the feed's `faker_id`. After collection, it triggers webhook notifications and cascade result reporting.

**Maintenance and Backfill Jobs**: `fetch_no_article.py` handles the content gap problem — articles collected during list-mode fetching often lack full HTML content. The `start_sync_content()` function registers a cron job at the interval specified by `gather.content_auto_interval` (default: 59 minutes). Its `do_sync()` closure queries for articles with null/empty content (excluding `FETCHING` or `DELETED` status), limits to 10 per batch, and enqueues them into `ContentTaskQueue`. The `fetch_articles_without_content()` function implements a status-locking mechanism (`FETCHING` state) to prevent duplicate work across multiple nodes.

**System and Auxiliary Jobs**: `recommend_source_fetch.py` checks all `RecommendSource` records against their `fetch_interval` threshold, fetching overdue sources. `failauth.py` monitors authentication health and triggers QR code re-authorization notifications. `notice.py` provides a unified system notification dispatcher across DingTalk, WeChat, Feishu, Bark, and custom webhooks.

| Job Module | Registration Point | Default Schedule | Queue Used |
|---|---|---|---|
| `mps.py` (feed collection) | `start_job()` | Per `MessageTask.cron_exp` | `TaskQueue` |
| `fetch_no_article.py` | `start_fix_article()` | `*/59 * * * *` | `ContentTaskQueue` |
| `recommend_source_fetch.py` | `add_recommend_source_fetch_job()` | `0 */10 * * * *` | Direct execution |
| `failauth.py` | Manual / Auth failure trigger | On-demand | Direct execution |

Sources: [jobs/mps.py](../jobs/mps.py#L212-L273), [jobs/fetch_no_article.py](../jobs/fetch_no_article.py#L70-L129), [jobs/recommend_source_fetch.py](../jobs/recommend_source_fetch.py#L70-L126)

## Configuration Surface: Controls and Tuning Parameters

The scheduling system exposes its tuning knobs through the YAML configuration file, with environment variable overrides for containerized deployments:

| Config Path | Environment Variable | Default | Purpose |
|---|---|---|---|
| `server.enable_job` | `ENABLE_JOB` | `True` | Master switch — disables all scheduled jobs when `False` |
| `interval` | `SPAN_INTERVAL` | `10` | Per-article delay (seconds) between individual fetches within a batch, preventing rate limiting |
| `gather.content_auto_check` | `GATHER.CONTENT_AUTO_CHECK` | `True` | Enables the automatic content backfill scheduler |
| `gather.content_auto_interval` | `GATHER.CONTENT_AUTO_INTERVAL` | `59` | Minutes between content backfill checks (range: 1-59) |
| `gather.content_mode` | `GATHER.CONTENT_MODE` | `web` | Preferred fetch mode for content backfill (`web` or `api`) |
| `cascade.sync_interval` | `CASCADE_SYNC_INTERVAL` | `300` | Seconds between child-node data syncs (cascade mode) |
| `cascade.task_poll_interval` | `CASCADE_TASK_POLL_INTERVAL` | `30` | Seconds between child-node task polls |
| `recommend.fetch_interval_hours` | `RECOMMEND_FETCH_INTERVAL_HOURS` | `6` | Hours between recommendation source checks |

The `interval` parameter deserves special attention — it controls a `Wait(min=5, max=10)` sleep between individual article fetches within `fetch_articles_without_content()`, and is also passed as the `interval` argument to `WxGather.Model.get_Articles()`. This spacing prevents the collection pipeline from triggering anti-crawler countermeasures during batch operations.

Sources: [config.example.yaml](../config.example.yaml#L12-L13), [config.example.yaml](../config.example.yaml#L117-L127), [jobs/fetch_no_article.py](../jobs/fetch_no_article.py#L109-L114)

## Integration with the Cascade System: Dual Scheduler Modes

When cascade mode is enabled (`cascade.enabled=True`), the scheduling architecture splits into two distinct topologies depending on node type:

**Parent Node (Gateway)**: Uses `CascadeScheduleService` defined in `cascade_task_dispatcher.py`. This service loads all `MessageTask` records with `status=1`, registers their cron expressions via `TaskScheduler.add_cron_job()`, and when each trigger fires, calls `dispatch_task_to_children()` which allocates feeds to available child nodes through the `CascadeTaskDispatcher`. The dispatcher maintains a `NodeStatus` map tracking each child's online status, current load, and configured capacity.

**Child Node**: Does not use the local `TaskScheduler` at all. Instead, `main.py` launches two background threads: `cascade_sync_service.start_periodic_sync()` handles data synchronization (feeds and message tasks pulled from parent at `sync_interval`), and `start_child_task_worker()` runs a polling loop at `task_poll_interval` that calls `fetch_task_from_parent()` → `execute_parent_task()`. The child node is purely reactive — it claims tasks, executes them, and uploads results.

```mermaid
sequenceDiagram
    participant Parent as Parent Node (Gateway)
    participant Scheduler as CascadeScheduleService
    participant DB as Database
    participant Child as Child Node

    Note over Parent: Startup
    Scheduler->>DB: Query MessageTask (status=1)
    Scheduler->>Scheduler: Register cron jobs

    Note over Parent: Cron trigger fires
    Scheduler->>Scheduler: dispatch_task_to_children()
    Scheduler->>DB: Create CascadeTaskAllocation

    loop poll_interval
        Child->>Parent: claim_task() (GET)
        Parent->>Child: TaskPackage (with feeds)
        Child->>Child: execute_parent_task()
        Child->>Child: do_job() per feed
        Child->>Parent: upload_articles()
        Child->>Parent: report_task_completion()
    end
```

The `CascadeScheduleService` also includes `cleanup_timeout_allocations()` which runs after each dispatch to garbage-collect stale task allocations, and a `reload()` method that clears and re-registers all cron jobs — useful for dynamic configuration updates.

Sources: [jobs/cascade_task_dispatcher.py](../jobs/cascade_task_dispatcher.py#L674-L760), [main.py](../main.py#L30-L58)

## Queue Integration and Execution Tracking

The scheduler outputs to two dedicated task queues defined in `core/queue/queue.py`. Each queue is a `TaskQueueManager` instance with Redis persistence for pending, current, and history states. The main `TaskQueue` (Redis key prefix `werss:queue`) handles feed collection tasks, while `ContentTaskQueue` (prefix `werss:content_queue`) handles content backfill.

When `do_job()` runs for each feed, it records progress through the **`MessageTaskTracker`** singleton — a thread-safe tracker that maintains per-task progress maps. It records each feed's success/failure, article count, and error message, printing cumulative progress (`成功: X, 失败: Y`). When all feeds in a task complete, it prints a final summary.

The tracker is independent of the queue itself — the queue manages execution ordering and retries, while the tracker provides real-time visibility into multi-feed task progress. Both feed into the WebSocket broadcasting system for frontend status updates.

Sources: [jobs/mps.py](../jobs/mps.py#L140-L211), [core/queue/queue.py](../core/queue/queue.py#L1-L100)

## REST API Integration: Manual Trigger and Testing

The scheduling system exposes three REST endpoints through `apis/message_task.py` for manual intervention:

- **`GET /message_tasks`**: Lists all `MessageTask` records with pagination and optional status filtering. Returns task configuration including `cron_exp`, `web_hook_url`, and `mps_id`.
- **`GET /message_tasks/{task_id}/run`**: Triggers immediate execution of a specific task. Accepts an `isTest` query parameter — in test mode, it generates mock article data and bypasses actual feed collection. Crucially, it calls `run()` from `mps.py` which queries the task from DB and feeds it to `add_job()` → `TaskQueue.add_task()`.
- **`POST /message_tasks/message/test/{task_id}`**: Sends a test webhook notification with simulated article data. Uses the first configured feed and nine mock articles to validate webhook template rendering and delivery.

These endpoints enable administrators to validate task configuration without waiting for the next cron trigger, and to diagnose webhook formatting issues in isolation.

Sources: [apis/message_task.py](../apis/message_task.py#L1-L200)

## Design Rationale and Key Decisions

The architecture exhibits several deliberate design choices worth noting:

**Why APScheduler over Celery/Redis Queue?** The system uses a hybrid approach — APScheduler for cron-based triggering, and a custom Redis-backed queue for execution. This avoids Celery's complexity (broker, result backend, worker management) while providing the precise cron scheduling that the domain requires. The queue layer adds retry logic, cross-process state sharing, and WebSocket broadcasting without Celery's overhead.

**Why status-locking in content backfill?** The `fetch_articles_without_content()` function uses a `FETCHING` status to lock articles being processed. This is essential for multi-worker deployments (either multiple uvicorn workers or cascade child nodes) where two workers might otherwise fetch the same article's content simultaneously. The lock is released on success (content populated) or restored to original status on failure.

**Why separate queues for content and collection?** The main `TaskQueue` and `ContentTaskQueue` have independent Redis key prefixes (`werss:queue` vs `werss:content_queue`), allowing different processing priorities and monitoring. Content backfill is lower-priority and can be deprioritized when the main collection queue is busy. The separation also prevents content backfill tasks from blocking time-sensitive feed collection.

Sources: [jobs/fetch_no_article.py](../jobs/fetch_no_article.py#L30-L68), [core/queue/queue.py](../core/queue/queue.py#L15-L30)

## Summary

| Aspect | Mechanism |
|---|---|
| **Scheduler** | APScheduler `BackgroundScheduler` wrapped in thread-safe `TaskScheduler` |
| **Job Registration** | Dynamic — loaded from `MessageTask` DB records at startup |
| **Cron Format** | 5 or 6 fields, with random range syntax (`1~3`) for jitter |
| **Execution Layer** | Redis-backed `TaskQueueManager` with retry and WebSocket status |
| **Cascade Integration** | `CascadeScheduleService` for parent dispatch, polling worker for child nodes |
| **Content Backfill** | Separate `ContentTaskQueue` with status-locking for safe multi-node operation |
| **Configuration** | YAML with env var overrides; master switch at `server.enable_job` |

---

**Next in the series**: The task queue layer is explored in depth in [Task Queue: Redis-Backed Queue with WebSocket Status Broadcasting](17-task-queue-redis-backed-queue-with-websocket-status-broadcasting). For the cascade integration context, see [Cascade System: Parent-Child Node Architecture for Distributed Collection](15-cascade-system-parent-child-node-architecture-for-distributed-collection).