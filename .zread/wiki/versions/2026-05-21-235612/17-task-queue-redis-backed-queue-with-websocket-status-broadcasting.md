The task queue system provides a **dual-queue architecture** for managing asynchronous, retry-capable task execution across article collection and content re-fetching workflows. It bridges in-memory `queue.Queue` efficiency with Redis-backed persistence for multi-process visibility, and broadcasts real-time status updates through WebSocket connections to connected clients.

Sources: [queue.py](core/queue/queue.py#L1-L638), [ws_manager.py](core/ws_manager.py#L1-L86)

---

## Architecture Overview

The system operates on a **feed-forward pattern**: tasks are submitted via `add_task()`, processed by a background daemon thread running `run_tasks()`, with each lifecycle transition (enqueue → running → completed/failed) triggering a Redis persistence write and a WebSocket broadcast.

```mermaid
flowchart TB
    subgraph Producers["Task Producers"]
        MPS["jobs/mps.py<br/>Article Collection"]
        FNA["jobs/fetch_no_article.py<br/>Content Re-fetch"]
    end

    subgraph QueueSystem["Queue System (core/queue/queue.py)"]
        TM["TaskQueueManager"]
        TM --> IQ["In-Memory Queue<br/>queue.Queue"]
        TM --> RP["Redis Persistence<br/>4 Key Prefixes"]
        TM --> BT["Background Thread<br/>daemon=True"]
    end

    subgraph RedisStore["Redis Storage"]
        PEND["Pending Tasks<br/>List (RPUSH/LPOP)"]
        CURR["Current Task<br/>Hash"]
        HIST["History<br/>List (LPUSH/LTRIM)"]
        STAT["Status<br/>Hash"]
    end

    RP --- PEND
    RP --- CURR
    RP --- HIST
    RP --- STAT

    subgraph Consumer["Task Execution"]
        EXEC["run_tasks() loop"]
        EXEC --> RETRY["Exponential Backoff<br/>2^retry seconds"]
        EXEC --> GC["Garbage Collection<br/>gc.collect()"]
    end

    subgraph WebSocket["Status Broadcasting"]
        WS_MGR["WebSocketManager<br/>Singleton"]
        WS_MGR --> CLIENTS["Connected Clients<br/>Set[WebSocket]"]
    end

    TM --> EXEC
    TM -.->|"broadcast_sync()"| WS_MGR
    API["apis/task_queue.py<br/>REST + WS Endpoints"] --> WS_MGR
    API --> TM

    Producers -->|"add_task()"| TM
```

Sources: [queue.py](core/queue/queue.py#L1-L638), [ws_manager.py](core/ws_manager.py#L1-L86)

---

## 1. Core Components

### 1.1 TaskQueueManager

The `TaskQueueManager` class is the central orchestrator. Each instance holds an in-memory `queue.Queue` for task dispatch, a `threading.Lock` for thread safety, and maintains four data structures that are mirrored to Redis.

**Redis Key Architecture** — Each queue instance operates on a distinct set of four Redis keys:

| Key Pattern | Redis Type | Purpose | Example Value |
|---|---|---|---|
| `{prefix}:pending` | List | Tasks waiting to execute | `[{"task_name":"mp_name","args":[...],"kwargs":{...},"max_retries":3}]` |
| `{prefix}:current` | Hash | Currently executing task | `{"task_name":"...","start_time":"...","status":"running"}` |
| `{prefix}:history` | List | Completed task records (max 100) | `{"task_name":"...","duration":12.5,"status":"completed"}` |
| `{prefix}:status` | Hash | Aggregate queue state | `{"is_running":"true","pending_count":5,"history_count":42}` |

The two pre-configured singletons use distinct Redis key prefixes:

| Singleton | Tag | Redis Prefix | Key Prefix Constant |
|---|---|---|---|
| `TaskQueue` | `"文章采集"` (Article Collection) | `werss:queue` | `REDIS_KEY_PREFIX` |
| `ContentTaskQueue` | `"内容补抓"` (Content Re-fetch) | `werss:content_queue` | `CONTENT_REDIS_KEY_PREFIX` |

Sources: [queue.py](core/queue/queue.py#L8-L26), [queue.py](core/queue/queue.py#L608-L625)

### 1.2 Data Models

Two dataclasses represent the task lifecycle:

**TaskItem** — Defines a unit of work enqueued for execution. It includes a custom `_serialize_value()` method that recursively converts non-JSON-serializable objects (e.g., ORM model instances, function references) to their string representations via `repr()`, ensuring every task can be safely persisted to Redis.

**TaskRecord** — Captures the execution outcome of a task with start/end timestamps, wall-clock duration, status (running/completed/failed), and an optional error message. Records are stored in a bounded list (max 100 entries) in both memory and Redis.

Sources: [queue.py](core/queue/queue.py#L75-L112)

### 1.3 WebSocket Manager

`WebSocketManager` is a thread-safe **singleton** (`asyncio.Lock` guarded) that maintains a `Set[WebSocket]` of active connections. It provides two broadcast paths:

- **`broadcast(message: dict)`** — Async method for use within coroutines; iterates connections and calls `send_text()`, cleaning up disconnected clients on failure.
- **`broadcast_sync(message: dict)`** — Synchronous bridge designed for non-async contexts (like the task queue's worker thread). It detects the running event loop via `asyncio.get_running_loop()` and schedules the broadcast as an async task, or falls back to `loop.call_soon_threadsafe()`.

The module-level `_broadcast_queue_status()` function in `queue.py` calls `ws_manager.broadcast_sync()` after every state mutation (task added, task started, task completed/failed, queue cleared), ensuring near-real-time visibility.

Sources: [ws_manager.py](core/ws_manager.py#L1-L86), [queue.py](core/queue/queue.py#L28-L43)

---

## 2. Task Lifecycle

Each task progresses through five distinct states, each with corresponding Redis and broadcast actions:

```mermaid
stateDiagram-v2
    [*] --> ENQUEUED: add_task() called
    
    state ENQUEUED {
        [*] --> CheckDedup: Check if task_name exists
        CheckDedup --> SaveToRedis: New task
        CheckDedup --> [*]: Duplicate (rejected)
        SaveToRedis --> WaitInQueue: Stored in pending list
    }
    
    ENQUEUED --> RUNNING: queue.get() in worker thread
    
    state RUNNING {
        [*] --> Execute: task(*args, **kwargs)
        Execute --> Success: No exception
        Execute --> RetryCheck: Exception caught
        
        RetryCheck --> Execute: retry <= max_retries
        RetryCheck --> Failed: retry > max_retries
    }
    
    RUNNING --> COMPLETED: success=True
    RUNNING --> FAILED: all retries exhausted
    
    COMPLETED --> SAVED: Save TaskRecord to history
    FAILED --> SAVED: Save TaskRecord with error
    
    SAVED --> [*]: Broadcast + gc.collect()
```

### 2.1 Enqueue: `add_task()`

When a producer calls `add_task(task, *args, max_retries=3, task_name=None, **kwargs)`:

1. **Deduplication** — Acquires the thread lock, then checks `_pending_items` (the in-memory mirror) for an existing `TaskItem` with the same `task_name`. If found, the task is silently rejected and logs a warning. This prevents duplicate entries for the same article source.
2. **Capacity check** — Calls `queue.put_nowait()`; if the queue is full (maxsize reached), returns `False`.
3. **Mirror update** — Appends a `TaskItem` to `_pending_items`, flushes to Redis via `_save_pending_to_redis()`, updates the status hash, then broadcasts the new state.

**Key design decision**: The deduplication uses `task_name` (typically the WeChat Official Account name) as the identity key. This means only one pending task per source can exist at any time — useful for avoiding redundant collection runs, but it also means that calling `add_task()` while an identically-named task is queued will silently no-op.

Sources: [queue.py](core/queue/queue.py#L305-L354)

### 2.2 Execution: `run_tasks()`

The background thread runs `run_tasks(timeout=1.0)` in an infinite loop:

1. **Guard** — Acquires lock; if already running, returns immediately (prevents duplicate threads).
2. **Blocking get** — Calls `self._queue.get(timeout=timeout)`. Supports backward-compatible tuple unpacking for 3, 4, or 5 element task tuples.
3. **Start recording** — Creates a `TaskRecord` with `status="running"`, saves to Redis `current` hash, broadcasts.
4. **Retry loop** — Executes `task(*args, **kwargs)` with up to `max_retries` attempts. Between retries, sleeps for `2^retry` seconds (exponential backoff: 2, 4, 8 seconds...). Each retry re-executes the full task function.
5. **Outcome recording** — On success, marks `status="completed"` with measured `duration`. On final failure, marks `status="failed"` with the exception message.
6. **History persistence** — Appends `TaskRecord` to `_history` list, calls `_save_history_to_redis()` (LPUSH + LTRIM to 100), clears current task, broadcasts, calls `gc.collect()`.

The thread is daemonized (`daemon=True`), meaning it does not block process exit but will be terminated when the main thread ends.

Sources: [queue.py](core/queue/queue.py#L356-L531)

### 2.3 Stop and Cleanup

- **`stop()`** — Sets `_is_running = False`, causing the `while self._is_running` loop to exit after the current task completes.
- **`clear_queue()`** — Drains the in-memory queue via `get_nowait()`/`task_done()` in a loop, clears `_pending_items`, flushes empty state to Redis, broadcasts.
- **`clear_history()`** — Clears the in-memory `_history` list, deletes the Redis history key, broadcasts.
- **`delete_queue()`** — Combines `stop()` and `clear_queue()`, plus saves shutdown status.

Sources: [queue.py](core/queue/queue.py#L533-L606)

---

## 3. Redis Persistence Layer

### 3.1 Lazy Connection

Redis is initialized **lazily** via `_get_redis()` — the first call to any persistence method triggers connection using the URL from `cfg.get("redis.url")`. If Redis is unavailable or not configured, the queue degrades gracefully: all state remains in-memory only, and no errors propagate upward beyond a logged warning. This allows the system to function without Redis for single-process deployments.

Sources: [queue.py](core/queue/queue.py#L48-L74)

### 3.2 Persistence Methods

| Method | Trigger | Action |
|---|---|---|
| `_save_pending_to_redis()` | After `add_task()` or dequeuing | Deletes existing key, RPUSHes each serialized `TaskItem` |
| `_save_current_task_to_redis()` | Task start/end | HSET or DEL the `current` hash |
| `_save_history_to_redis()` | Task completion | LPUSH record, LTRIM to 100 |
| `_save_status_to_redis()` | Any state change | HSET `is_running`, `tag`, `pending_count`, `history_count` |
| `_get_pending_from_redis()` | `get_detailed_status()` | LRANGE all pending items |
| `_get_current_task_from_redis()` | `get_detailed_status()` | HGETALL current hash |
| `_get_history_page_from_redis()` | API paginated query | LRANGE with offset calculation |

The `_get_history_page_from_redis()` implements cursor-based pagination. Since Redis lists are pushed via LPUSH (newest first), page N retrieves elements at `start = (page - 1) * page_size` through `end = start + page_size - 1`. This powers the `/task-queue/history` API endpoint.

Sources: [queue.py](core/queue/queue.py#L145-L300)

---

## 4. API Layer

### 4.1 REST Endpoints

Mounted at `/api/v1/wx/task-queue` via `APIRouter(prefix="/task-queue")`:

| Method | Path | Auth | Description |
|---|---|---|---|
| GET | `/status` | Required | Returns both main_queue and content_queue detailed status |
| GET | `/main/status` | Required | Main queue status only |
| GET | `/content/status` | Required | Content queue status only |
| GET | `/history` | Required | Paginated history; params: `page`, `page_size`, `queue_type` |
| POST | `/clear` | Required | Clears pending tasks; param: `queue_type` |
| POST | `/history/clear` | Required | Clears history; param: `queue_type` |
| GET | `/scheduler/status` | Required | APScheduler status (running/job count/next run times) |
| GET | `/scheduler/jobs` | Required | All scheduled job details |
| WS | `/ws` | JWT token via query | Real-time queue status stream |

All endpoints require `get_current_user_or_ak` dependency, supporting both JWT token and Access Key authentication. The scheduler endpoints dynamically import `jobs.mps.scheduler` and gracefully handle `ImportError` with empty fallback responses.

Sources: [apis/task_queue.py](apis/task_queue.py#L1-L179)

### 4.2 WebSocket Protocol

The WebSocket at `/api/v1/wx/task-queue/ws` requires a JWT token as a query parameter (`?token=<jwt>`). Connection lifecycle:

1. **Authentication** — Decodes JWT, extracts `sub` claim, validates user existence via `get_user()`. Closes with code 4001 on any failure.
2. **Initial state push** — Sends full queue status immediately after connection.
3. **Heartbeat** — Every 10 seconds, sends current status as a background push (complementing the real-time broadcasts from the queue worker).
4. **Disconnect handling** — Catches `WebSocketDisconnect`, calls `ws_manager.disconnect()`, logs.

**Message format** (both real-time and heartbeat):

```json
{
  "type": "queue_status",
  "data": {
    "main_queue": {
      "tag": "文章采集",
      "is_running": true,
      "pending_count": 3,
      "pending_tasks": [...],
      "current_task": {"task_name": "...", "start_time": "...", "status": "running"},
      "history_count": 45,
      "recent_history": [...]
    },
    "content_queue": { ... }
  }
}
```

Sources: [apis/task_queue.py](apis/task_queue.py#L181-L269)

---

## 5. Integration Patterns

### 5.1 Article Collection Pipeline (`jobs/mps.py`)

When a scheduled message task triggers, `add_job()` iterates over the configured feeds (WeChat Official Accounts) and calls `TaskQueue.add_task(do_job, feed, task, isTest, task_name=feed.mp_name)` for each. The `task_name=feed.mp_name` parameter achieves two goals:

- **UI clarity** — The WebSocket dashboard shows human-readable account names as current/pending tasks.
- **Deduplication** — If the same account is already queued (e.g., from overlapping schedules), the duplicate is silently dropped.

Before adding tasks, `reload_job()` calls `TaskQueue.clear_queue()` to flush any stale tasks.

Sources: [jobs/mps.py](jobs/mps.py#L134-L231)

### 5.2 Content Re-fetching (`jobs/fetch_no_article.py`)

The content queue addresses a specific problem: articles may be initially captured without full content (due to anti-crawler measures or network issues). The `ContentTaskQueue` processes `fetch_articles_without_content()` which:

1. Queries articles where `content IS NULL OR content = ""` and status is neither `FETCHING` nor `DELETED`
2. Locks up to 10 articles by setting `status = FETCHING` (prevents multi-node race conditions)
3. Iterates through each, calling `sync_article_content()` to retrieve and store content
4. On success, status transitions to `ACTIVE`; on failure, restores original status for retry

The cron task `start_sync_content()` configures an APScheduler job at a configurable interval (`gather.content_auto_interval`, default 10 minutes) that calls `ContentTaskQueue.add_task()` with a descriptive task name showing the first article title and count.

Sources: [jobs/fetch_no_article.py](jobs/fetch_no_article.py#L72-L129)

### 5.3 WeChat Driver Pause/Resume (`driver/wx.py`)

During WeChat authentication operations that require exclusive browser access, the driver temporarily pauses both queues by calling `TaskQueue.stop()` and `ContentTaskQueue.stop()`, then checks `_current_task` to log what work was in progress. After authentication completes, it restarts via `run_task_background()`. This prevents queue execution from interfering with the authentication browser session.

Sources: [driver/wx.py](driver/wx.py#L96-L250) (worktree reference)

### 5.4 System Info Reporting (`apis/sys_info.py`)

The system information API imports `TaskQueue` from `jobs.mps` and includes `queue.get_queue_info()` (returning `is_running` and `pending_tasks` count) in its aggregated status response alongside memory usage, database status, and thread count.

Sources: [apis/sys_info.py](apis/sys_info.py#L11-L112)

---

## 6. Configuration & Dependencies

### 6.1 Redis Configuration

Redis connectivity is configured via `config.yaml` at the `redis.url` key:

```yaml
redis:
  url: "redis://:password@localhost:6379/0"
```

If omitted or unreachable, the queue operates in **memory-only mode** — all features remain functional except cross-process state sharing and persistent history across restarts.

Sources: [queue.py](core/queue/queue.py#L48-L74)

### 6.2 Content Auto-Fetch Configuration

```yaml
gather:
  content_auto_check: true          # Enable automatic content re-fetching
  content_auto_interval: 10         # Interval in minutes between checks
```

Sources: [jobs/fetch_no_article.py](jobs/fetch_no_article.py#L104-L109)

---

## 7. Design Decisions & Trade-offs

**Deduplication by name rather than identity**: The `add_task()` deduplication compares `task_name` strings rather than function identity or hash. This is pragmatic for the primary use case (one task per source name) but means two different functions with the same `task_name` would be treated as duplicates.

**In-memory queue + Redis mirror**: Rather than using Redis as the primary queue (which would require polling or blocking BLPOP), the system uses Python's native `queue.Queue` for the worker thread and mirrors state to Redis. This avoids the complexity of Redis pub/sub message loss and provides lower latency for task dispatch, while still making state visible to API consumers and other processes.

**Synchronous broadcast from async context**: The `broadcast_sync()` method bridges the synchronous worker thread to the async WebSocket layer by detecting the running event loop and scheduling a coroutine. This is inherently racy — if no event loop exists, the message is dropped with a logged warning.

**Single background thread per queue**: Each queue instance spawns exactly one daemon thread. While this guarantees sequential processing (no concurrency bugs within a queue), it means a long-running task blocks all subsequent tasks until completion. The retry mechanism exacerbates this: a failing task with `max_retries=3` and exponential backoff can block the queue for up to ~14 seconds even on fast failures.

---

## Summary

The task queue system provides a **pragmatic, observable, and resilient** execution framework for the article collection pipeline. Its dual-queue design cleanly separates initial collection from content re-fetching, while the Redis mirror layer enables multi-process visibility and the WebSocket broadcasting system keeps frontend clients synchronized with back-end work in progress. The system's ability to degrade gracefully without Redis makes it suitable for both single-node development and multi-node production deployments.

### Next Steps

- Dive deeper into the [Scheduled Jobs: APScheduler-Based Task Automation](16-scheduled-jobs-apscheduler-based-task-automation) that schedules the tasks feeding into this queue.
- Understand how the [WebSocket Manager](20-websocket-manager-real-time-queue-and-system-status-updates) works as the broadcasting backbone.
- See how the [Driver System](10-driver-system-web-and-api-content-extraction-strategies) pauses queue execution during authentication workflows.