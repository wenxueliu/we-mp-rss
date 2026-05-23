The WebSocket Manager provides a real-time communication bridge between the backend task execution engine and the frontend user interface. When the task queue processes articles or content fetching jobs, every state transition — task queued, execution started, completed, or failed — triggers an immediate broadcast to all connected clients. This eliminates the need for constant polling and gives administrators a live view of system health.

## Architecture: The Singleton Bridge

The WebSocket system follows a carefully layered architecture with a **singleton connection manager** at its core. This pattern ensures that no matter which part of the system triggers a broadcast, all messages flow through a single, predictable channel.

```mermaid
flowchart TB
    subgraph Backend["Backend (Python FastAPI)"]
        QM["TaskQueueManager<br/>(core/queue/queue.py)"]
        CM["ContentTaskQueueManager"]
        WS_MGR["WebSocketManager Singleton<br/>(core/ws_manager.py)"]
        WS_EP["WebSocket Endpoint<br/>/task-queue/ws<br/>(apis/task_queue.py)"]
        REST_EP["REST Endpoints<br/>/task-queue/status<br/>(apis/task_queue.py)"]
    end

    subgraph Client["Frontend (Vue 3)"]
        TV["TaskQueueView.vue<br/>(web_ui/src/views/)"]
    end

    subgraph Storage["Persistence Layer"]
        REDIS["Redis<br/>Key: werss:queue:*<br/>Key: werss:content_queue:*"]
    end

    QM -->|"add_task() / run_tasks()"| QM
    QM -->|"lifecycle events:<br/>task start / complete / fail"| WS_MGR
    CM -->|"same lifecycle events"| WS_MGR
    WS_MGR -->|"broadcast_sync()"| WS_EP
    WS_EP -->|"WebSocket (ws/wss)"| TV
    
    TV -->|"fallback polling<br/>every 10s"| REST_EP
    REST_EP -->|"queries"| QM
    REST_EP -->|"reads"| REDIS
    QM -->|"persists"| REDIS
    CM -->|"persists"| REDIS

    style WS_MGR fill:#4A90D9,color:#fff
    style TV fill:#42b883,color:#fff
    style REDIS fill:#c63,color:#fff
```

The diagram above reveals a critical design choice: **WebSocket broadcasting is purely transient**. When the `WebSocketManager` cannot reach any connected client, the broadcast is silently dropped — no queuing, no retry. The system's durability comes from Redis persistence, not the WebSocket channel. The frontend's fallback polling at 10-second intervals ensures data integrity even when WebSocket connections are interrupted.

## WebSocketManager: The Singleton Connection Hub

The `WebSocketManager` class in `core/ws_manager.py` implements a classic singleton with thread-safe initialization. It maintains a `Set[WebSocket]` of active connections and provides three core operations:

```python
# Key design: asyncio.Lock ensures thread-safe singleton creation
class WebSocketManager:
    _instance = None
    _lock = asyncio.Lock()
```

Sources: [core/ws_manager.py](core/ws_manager.py#L1-L86)

| Operation | Method | Behavior |
|---|---|---|
| **Connect** | `async connect(websocket)` | Accepts the WebSocket handshake, adds to connection set, logs current count |
| **Disconnect** | `disconnect(websocket)` | Removes connection from set using `discard()` (safe for missing), logs count |
| **Broadcast** | `async broadcast(message)` | Serializes to JSON, sends to all connections, removes failed ones |
| **Sync Broadcast** | `broadcast_sync(message)` | Bridges async/sync boundary — creates task in running loop or schedules via `call_soon_threadsafe` |

The `broadcast_sync()` method is the architectural linchpin. Since `TaskQueueManager` executes tasks in a background thread (`threading.Thread`), it cannot use `await` directly. The method attempts three strategies in order:
1. Get the running event loop and create a task with `asyncio.create_task()`
2. If no running loop exists, get the event loop and use `call_soon_threadsafe()` to schedule the broadcast
3. If all else fails, log the warning and continue — the fallback polling on the frontend will eventually pick up the state

Sources: [core/ws_manager.py](core/ws_manager.py#L44-L70)

## Queue Lifecycle Events That Trigger Broadcasts

The `TaskQueueManager` in `core/queue/queue.py` broadcasts status updates at **five distinct lifecycle points**. Each broadcast carries a complete snapshot of both queues, not just the delta:

```python
def _broadcast_queue_status():
    status = get_all_queues_status()
    ws_manager.broadcast_sync({
        "type": "queue_status",
        "data": status
    })
```

Sources: [core/queue/queue.py](core/queue/queue.py#L33-L43)

The five broadcast trigger points are:

| Trigger Point | Queue Method | What Changed |
|---|---|---|
| **Task Added** | `add_task()` | New pending task appears, pending count increases |
| **Task Execution Starts** | `run_tasks()` | Task moves from pending to current, `current_task` populated |
| **Task Execution Completes** | `run_tasks()` (success path) | Task moves to history, `current_task` cleared |
| **Task Execution Fails** | `run_tasks()` (retry exhausted) | Task moves to history with `status: "failed"` and error message |
| **Queue/History Cleared** | `clear_queue()` / `clear_history()` | All pending tasks or history records removed |

Sources: [core/queue/queue.py](core/queue/queue.py#L364-L377), [core/queue/queue.py](core/queue/queue.py#L425-L435), [core/queue/queue.py](core/queue/queue.py#L490-L498), [core/queue/queue.py](core/queue/queue.py#L574-L578), [core/queue/queue.py](core/queue/queue.py#L586-L595)

## WebSocket Endpoint: JWT-Authenticated Real-Time Channel

The WebSocket endpoint at `apis/task_queue.py` defines route `/task-queue/ws` under the API router prefix. Unlike standard REST endpoints that use the `Authorization` header, WebSocket connections pass the JWT token as a query parameter due to browser API limitations:

```
ws://host/api/v1/wx/task-queue/ws?token=<JWT_TOKEN>
```

Sources: [apis/task_queue.py](apis/task_queue.py#L139-L190)

The authentication flow is explicit and layered:

1. **Token presence check**: If no token provided, close with code `4001` and reason "未提供认证令牌"
2. **JWT decode**: Use `jwt.decode()` with the shared secret and algorithm from `core.auth`
3. **User validation**: Extract `sub` claim as username, call `get_user()` to verify the user exists
4. **Error handling**: Specific close codes for expired signature, invalid token, and non-existent user

Once authenticated, the endpoint enters a dual-mode publishing loop:

```python
# 1. Immediate state snapshot on connection
status = get_all_queues_status()
await websocket.send_json({"type": "queue_status", "data": status})

# 2. Heartbeat polling every 10 seconds as fallback
while True:
    await asyncio.sleep(10)
    status = get_all_queues_status()
    await websocket.send_json({"type": "queue_status", "data": status})
```

The **10-second heartbeat** serves as a safety net. If a broadcast was missed due to a brief disconnection or thread scheduling delay, the next heartbeat will correct the client's state. This pattern makes the system eventually consistent with a maximum 10-second lag.

Sources: [apis/task_queue.py](apis/task_queue.py#L216-L252)

## Message Format: The `queue_status` Contract

All messages follow a consistent JSON structure with a `type` discriminator and `data` payload. The `data` field contains the complete state of both queues:

```json
{
  "type": "queue_status",
  "data": {
    "main_queue": {
      "tag": "文章采集",
      "is_running": true,
      "pending_count": 3,
      "pending_tasks": [
        {"task_name": "公众号A", "args": [], "kwargs": {}, "max_retries": 3}
      ],
      "current_task": {
        "task_name": "公众号B",
        "start_time": "2025-01-15 14:30:22",
        "status": "running"
      },
      "history_count": 18,
      "recent_history": [
        {
          "task_name": "公众号C",
          "start_time": "2025-01-15 14:25:10",
          "end_time": "2025-01-15 14:25:45",
          "duration": 35.2,
          "status": "completed",
          "error": ""
        }
      ]
    },
    "content_queue": {
      "tag": "内容补抓",
      "is_running": true,
      "pending_count": 0,
      "pending_tasks": [],
      "current_task": null,
      "history_count": 5,
      "recent_history": []
    }
  }
}
```

Sources: [core/queue/queue.py](core/queue/queue.py#L518-L553)

## Frontend Integration: Reactive State with Fallback

The Vue 3 frontend in `web_ui/src/views/TaskQueueView.vue` demonstrates the recommended client-side pattern: **WebSocket as primary, REST polling as fallback**.

Sources: [web_ui/src/views/TaskQueueView.vue](web_ui/src/views/TaskQueueView.vue#L284-L470)

The connection strategy works as follows:

```mermaid
sequenceDiagram
    participant TV as TaskQueueView.vue
    participant WS as WebSocket
    participant REST as REST API
    participant BE as Backend

    TV->>TV: onMounted()
    TV->>REST: refreshAll() (initial load)
    TV->>WS: connectWebSocket()
    
    alt WebSocket Connected
        WS->>TV: onmessage: queue_status (real-time)
        WS-->>WS: onclose detected
        WS-->>WS: reconnect timer (5s interval)
    else WebSocket Disconnected
        TV->>REST: refreshAll() every 10s (fallback polling)
    end
    
    TV->>TV: onUnmounted()
    TV->>WS: ws.close()
    TV->>TV: clearInterval(refreshTimer, reconnectTimer)
```

The frontend tracks connectivity with a `wsConnected` reactive ref, which also drives a visual indicator — a green "实时" (Real-time) tag when connected, or an orange "轮询" (Polling) tag when falling back to REST. This transparency helps operators understand the data freshness they're seeing.

Sources: [web_ui/src/views/TaskQueueView.vue](web_ui/src/views/TaskQueueView.vue#L300-L360)

## Dual-Queue Architecture: Main vs Content

The queue system maintains two independent queues, each with its own Redis key namespace and lifecycle broadcasts:

| Aspect | Main Queue (`TaskQueue`) | Content Queue (`ContentTaskQueue`) |
|---|---|---|
| **Purpose** | Article feed collection (metadata) | Article content re-fetch (when needed) |
| **Redis Prefix** | `werss:queue:*` | `werss:content_queue:*` |
| **Redis Keys** | `pending`, `current`, `history`, `status` | `pending`, `current`, `history`, `status` |
| **Tag** | "文章采集" | "内容补抓" |
| **UI Section Color** | Blue tags (arcoblue) | Orange-red tags (orangered) |

Sources: [core/queue/queue.py](core/queue/queue.py#L608-L624)

Both queues are instantiated as module-level singletons in `core/queue/queue.py` and automatically start their background processing threads via `run_task_background()`. The `_broadcast_queue_status()` function references both through global variables `_task_queue_instance` and `_content_queue_instance`, ensuring that a single broadcast call sends a combined status snapshot.

## Redis Persistence: State That Survives Process Restarts

While WebSocket broadcasts are transient, the queue state is durably stored in Redis. Every mutation to pending tasks, current task, history records, and queue status writes to Redis, making the state visible across multiple worker processes and resilient to restarts.

```python
# Redis key structure for each queue
{
    "werss:queue:pending":   ["LPUSH task1", "LPUSH task2"],  # List
    "werss:queue:current":   {"task_name": "...", "start_time": "...", "status": "running"},  # Hash
    "werss:queue:history":   ["LPUSH record1", "LPUSH record2"],  # List (trimmed to 100)
    "werss:queue:status":    {"is_running": "true", "tag": "文章采集", "pending_count": "3"}  # Hash
}
```

The `get_detailed_status()` method on each queue manager reads from Redis, not from in-memory structures. This means the REST API and WebSocket broadcasts always serve the persisted truth, not a potentially stale in-memory snapshot. However, there is a subtlety: the `is_running` field reads from Redis as a fallback, but uses the in-memory `self._is_running` as primary — a pragmatic compromise for responsiveness.

Sources: [core/queue/queue.py](core/queue/queue.py#L518-L553)

## Rate-Limiting & Connection Lifecycle

The WebSocket manager has no built-in rate limiting or connection count cap. All connections are accepted freely. The only resource constraint is the Python event loop's ability to serialize and send messages to all connections. In practice, with the expected usage pattern (1-5 simultaneous admin browser tabs), this is not a concern.

Connection cleanup happens both **reactively** (when `send_text` raises an exception, the connection is removed) and **proactively** (the frontend's `onUnmounted` lifecycle hook closes the WebSocket). The cleanup loop in `broadcast()` collects failed connections and discards them using `set.discard()`:

```python
for connection in self._connections:
    try:
        await connection.send_text(message_json)
    except Exception:
        disconnected.add(connection)

for conn in disconnected:
    self._connections.discard(conn)
```

Sources: [core/ws_manager.py](core/ws_manager.py#L28-L42)

## Summary: Design Decisions

The WebSocket system prioritizes **simplicity and reliability over delivery guarantees**. Each design decision reflects a clear trade-off:

- **Singleton pattern** over multi-instance: ensures all queues broadcast through one channel, simplifying the frontend's connection management at the cost of a single point of integration
- **Sync bridge** (`broadcast_sync`) over restructuring the queue to be async: avoids a major refactor of the thread-based queue executor while enabling real-time updates
- **Full-state snapshot** per message over delta updates: simpler to implement and debug, at the cost of slightly larger messages (typically < 2KB per broadcast)
- **10-second heartbeat** as fallback over reliable delivery: provides eventual consistency without the complexity of message acknowledgment and retry logic

For real-time monitoring of system health, combine this WebSocket channel with the [Notification System](19-notification-system-multi-channel-alerts-dingtalk-wechat-feishu-bark) for proactive alerts when tasks fail. The [Task Queue](17-task-queue-redis-backed-queue-with-websocket-status-broadcasting) page provides deeper detail on queue internals, including the retry mechanism with exponential backoff and the task deduplication logic.