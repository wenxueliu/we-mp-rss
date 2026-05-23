The Cascade System ("级联系统") is a distributed collection infrastructure built on a parent-child node topology, designed to horizontally scale WeChat Official Account RSS collection across multiple machines. Unlike a monolithic single-server architecture, the cascade system decouples task management from task execution: a **parent node (gateway)** handles configuration, scheduling, and data aggregation, while **child nodes (workers)** perform the actual collection and report results back. This document covers the system's data model, authentication mechanism, synchronization protocol, and intelligent task dispatching engine.

## Architectural Topology: Two-Tier Parent-Child Model

The cascade system adopts a star topology with a single parent node managing multiple child nodes. The parent node acts as the central hub — it stores all configuration (feeds, tasks, credentials), exposes management APIs for administrators, and provides synchronization APIs for child nodes. Child nodes are stateless workers that pull configuration from the parent, execute collection jobs, and push results upward.

```mermaid
flowchart TB
    Admin["Administrator<br/>(Web UI / CLI)"] -->|JWT Auth| Parent
        
    subgraph Parent["Parent Node (Gateway)"]
        direction TB
        P_Mgmt["Management API<br/>CRUD Nodes, View Logs"]
        P_Sync["Sync API<br/>Feeds, Tasks, Heartbeat"]
        P_Dispatch["Task Dispatcher<br/>Cron Scheduling + Allocation"]
        P_DB[("Database<br/>Feeds, Tasks,<br/>Nodes, Allocations,<br/>Articles")]
        
        P_Mgmt --> P_DB
        P_Sync --> P_DB
        P_Dispatch --> P_DB
    end
    
    subgraph Child_1["Child Node 1"]
        direction TB
        C1_Sync["Sync Service<br/>Periodic Pull + Heartbeat"]
        C1_Worker["Task Worker<br/>Claim → Execute → Report"]
        C1_Local[("Local DB<br/>(Cached Config)")]
        
        C1_Sync --> C1_Local
        C1_Worker --> C1_Local
    end
    
    subgraph Child_N["Child Node N"]
        direction TB
        CN_Sync["Sync Service<br/>Periodic Pull + Heartbeat"]
        CN_Worker["Task Worker<br/>Claim → Execute → Report"]
        CN_Local[("Local DB<br/>(Cached Config)")]
        
        CN_Sync --> CN_Local
        CN_Worker --> CN_Local
    end
    
    Parent -->|"AK/SK Auth + HTTPS"| Child_1
    Parent -->|"AK/SK Auth + HTTPS"| Child_N
    
    Child_1 -->|"Pull Feeds/Tasks<br/>Push Results/Articles"| Parent
    Child_N -->|"Pull Feeds/Tasks<br/>Push Results/Articles"| Parent
```

The architecture is deliberately asymmetric. The parent node is authoritative and persistent — it owns the canonical data. Child nodes are ephemeral and disposable — they cache configuration locally and can be added or removed without data loss. This design mirrors the **control plane / data plane** separation found in distributed systems like Kubernetes (master/worker) or CI/CD runners. Sources: [core/cascade.py](core/cascade.py#L1-L521), [core/models/cascade_node.py](core/models/cascade_node.py#L1-L42)

## Data Models: Persistent State for Distributed Coordination

The cascade system defines three database entities that form the persistent backbone of distributed coordination.

### CascadeNode: Node Registry and Credential Store

`CascadeNode` (`core/models/cascade_node.py`) registers every participant in the topology. Each record stores the node's type (parent=0 or child=1), its authentication credentials (`api_key` and `api_secret_hash`), network addresses (`api_url` for outgoing requests, `callback_url` for incoming notifications), and runtime status indicators (`last_heartbeat_at`, `status`). The `sync_config` field acts as a flexible JSON blob for per-node capacity and quota configuration.

| Field | Type | Purpose |
|---|---|---|
| `id` | UUID string | Primary key, generated at creation |
| `node_type` | integer (0/1) | Parent (0) or child (1) role marker |
| `api_key` / `api_secret_hash` | string | Credential pair for AK/SK authentication |
| `api_url` | string | Child-facing address (parent sets this for child connections) |
| `callback_url` | string | Parent-facing webhook endpoint (child registers during heartbeat) |
| `status` | integer (0/1/2) | Offline / Online / Disabled |
| `sync_config` | JSON string | Capacity limits, feed quotas per node |

### CascadeSyncLog: Audit Trail for Data Transfers

`CascadeSyncLog` records every synchronization operation between parent and child. Each entry captures the **operation type** (`sync_feeds`, `sync_tasks`, `report_result`), **direction** (`pull` from parent or `push` to parent), **data count**, and **timestamps** for start and completion. This provides a complete audit trail for debugging synchronization failures. Sources: [core/models/cascade_node.py](core/models/cascade_node.py#L20-L42)

### CascadeTaskAllocation: Atomic Task Assignment with Mutex

`CascadeTaskAllocation` (`core/models/cascade_task_allocation.py`) is the linchpin of the intelligent task dispatching system. Each allocation record represents a **unit of work**: a batch of feeds assigned to a specific node for collection. The critical design element is the `status` field lifecycle — a task allocation transitions through a finite state machine:

```
pending → claimed → executing → completed
                              → failed
                              → timeout (after 30min threshold)
```

The atomic claim operation uses a database-level transaction: a child node queries for the oldest `pending` allocation with `node_id IS NULL`, then updates `node_id` and `status = 'claimed'` in a single commit. This ensures **task-level mutex** — no two child nodes can ever execute the same allocation. The `schedule_run_id` field groups allocations from the same cron-triggered dispatch batch. Sources: [core/models/cascade_task_allocation.py](core/models/cascade_task_allocation.py#L1-L77), [jobs/cascade_task_dispatcher.py](jobs/cascade_task_dispatcher.py#L404-L434)

## Three-Tier Authentication: Cascade AK/SK → User AK/SK → JWT

The cascade system integrates into the existing three-tier authentication hierarchy, implementing the cascade AK/SK check as the **first priority** in `authenticate_cascade_node()`.

```mermaid
flowchart LR
    Request["Incoming Request<br/>Authorization Header"] --> Check{Auth Type?}
    
    Check -->|"AK-SK ..."| CascadeAuth["1. Cascade Node Auth<br/>authenticate_cascade_node()<br/>SHA256(secret) matches hash?"]
    CascadeAuth -->|"Success → node info"| Allow["Allow: return<br/>- username: node_{name}<br/>- role: cascade_node<br/>- auth_type: cascade_node"]
    CascadeAuth -->|"Fail"| UserAuth["2. User AK Auth<br/>authenticate_ak()"]
    UserAuth -->|"Success → user info"| Allow2["Allow: return user info"]
    UserAuth -->|"Fail"| JWT["3. JWT Token Auth<br/>decode + validate"]
    JWT -->|"Success"| Allow3["Allow: return user info"]
    JWT -->|"Fail"| Deny["401 Unauthorized"]
```

The cascade AK/SK credential format follows a specific naming convention: `CN{32-char random}` for the API key (Cascade Node) and `CS{32-char random}` for the secret key (Cascade Secret), distinguishing them from user AKs which use the `WK{32}:SK{32}` format. The secret key is **SHA-256 hashed** before storage — only the hash is persisted, and the raw secret is returned exactly once at credential generation time. Sources: [core/auth.py](core/auth.py#L437-L465), [core/auth.py](core/auth.py#L614-L636)

## Data Synchronization Protocol: Pull-Based Configuration Propagation

The sync protocol is designed around a **child-pull, parent-respond** model, minimizing the parent node's responsibility for connection management.

### Feeds and Message Tasks Sync

The `CascadeClient` (`core/cascade.py`, class in the same file) implements an HTTP-based transport using `httpx.AsyncClient`. Each request carries an `Authorization: AK-SK {api_key}:{api_secret}` header. The sync operations are:

| Operation | Direction | Endpoint (under `/api/v1/wx/cascade/`) | Purpose |
|---|---|---|---|
| `pull_feeds()` | Child → Parent | `GET /feeds` | Fetch all registered WeChat Official Accounts |
| `pull_message_tasks()` | Child → Parent | `GET /message-tasks` | Fetch all enabled collection tasks |
| `send_heartbeat()` | Child → Parent | `POST /heartbeat` | Report liveness, register callback URL |
| `report_task_result()` | Child → Parent | `POST /report-result` | Legacy result reporting |
| `claim_task()` | Child → Parent | `POST /claim-task` | Atomic task acquisition |
| `update_task_status()` | Child → Parent | `PUT /task-status` | Status transition (executing/completed/failed) |
| `upload_articles()` | Child → Parent | `POST /upload-articles` | Upload collected articles to parent |
| `report_task_completion()` | Child → Parent | `POST /report-completion` | Final task result with article count |
| (Parent notifies child) | Parent → Child | `POST /cascade/notify` | Push notification of new tasks |

### Heartbeat and Online Status Detection

Each child node maintains a periodic heartbeat loop. The parent node uses the `last_heartbeat_at` timestamp to determine online status. A node is considered offline if no heartbeat is received within **180 seconds** (3 minutes). The heartbeat also serves as a registration mechanism for the child's `callback_url`, enabling the parent to push task notifications. Sources: [jobs/cascade_sync.py](jobs/cascade_sync.py#L221-L238), [apis/cascade.py](apis/cascade.py#L491-L544)

## Intelligent Task Dispatching: From Cron to Atomic Allocation

The task dispatching pipeline is the system's most architecturally significant component, handling the full lifecycle from cron trigger to completed collection.

### Dispatching Flow

```mermaid
flowchart TD
    Trigger["Cron Trigger<br/>(CascadeScheduleService)"] --> Dispatch["dispatch_task_to_children()"]
    Dispatch --> Split["Split feeds into batches<br/>(feeds_per_allocation=N)"]
    Split --> Create["Create CascadeTaskAllocation records<br/>node_id = NULL (pending claim)"]
    Create --> Notify["notify_children_new_task()<br/>Push to callback_url of online nodes"]
    Notify --> Claim["Child Node: claim_task_for_node()<br/>Atomic DB transaction:<br/>SELECT oldest pending allocation<br/>→ UPDATE node_id, status='claimed'"]
    Claim --> Execute["Child: execute_parent_task()<br/>Run do_job() per feed"]
    Execute --> Upload["Child: upload_articles_to_parent()<br/>→ POST /upload-articles"]
    Upload --> Report["Child: report_task_completion()<br/>→ POST /report-completion"]
    Report --> Cleanup["Parent: cleanup_timeout_allocations()<br/>Mark stale as 'timeout'"]
```

### Node Selection Strategy

The `CascadeTaskDispatcher` maintains an in-memory cache of `NodeStatus` objects, refreshed on demand via `refresh_node_statuses()`. Each node's status tracks:

- **`current_tasks`**: Number of active allocations (pending/claimed/executing)
- **`max_capacity`**: Configurable limit from `sync_config.max_capacity` (default: 10)
- **`feed_quota`**: Per-feed assignment preferences from `sync_config.feed_quota`
- **`is_online`**: Boolean combining active status, heartbeat recency (<180s), and `status == 1`

The `select_node_for_feed()` method implements two-tier node selection: first check if any node has a **feed-specific quota** (affinity scheduling), then fall back to **least-loaded** (the node with the fewest current tasks). Sources: [jobs/cascade_task_dispatcher.py](jobs/cascade_task_dispatcher.py#L60-L200)

### Atomic Task Claiming: Mutex Without Locks

The claim mechanism avoids distributed locks entirely by leveraging SQL database transaction isolation:

1. Child calls `POST /claim-task` with its AK/SK
2. Parent identifies the child node ID from the credential
3. A single query atomically selects and updates: find the oldest allocation with `node_id IS NULL AND status = 'pending'`, then set `node_id = {child_id}`, `status = 'claimed'`, `claimed_at = now()`
4. Only one child succeeds; others receive `null` and retry

This design eliminates the need for Redis locks or distributed consensus protocols. The trade-off is that the parent database becomes the serialization point — acceptable for typical collection workloads where task creation is measured in seconds, not microseconds. Sources: [jobs/cascade_task_dispatcher.py](jobs/cascade_task_dispatcher.py#L404-L459)

## Synchronization Service: The Child Node's Lifecycle

The `CascadeSyncService` (`jobs/cascade_sync.py`) runs on each child node and orchestrates the three core loops:

1. **Heartbeat Loop** (every 60s, or `min(60, sync_interval/5)`): Sends `POST /heartbeat` to the parent, registering liveness and the child's callback URL for push notifications.

2. **Full Sync Loop** (every `sync_interval` seconds, default 300s): Triggers `full_sync()` which sequentially executes heartbeat → sync_feeds → claim_and_execute_task. The feed sync creates or updates local Feed records by merging parent data into the child's local database.

3. **Task Claim Loop** (every `task_poll_interval` seconds, default 30s): Independent of the full sync cycle, this loop (started by `start_child_task_worker()`) continuously polls the parent for pending allocations. This separation ensures that task claiming happens at a higher frequency than full configuration sync.

The `initialize()` method reads cascade configuration from the YAML file (or environment variables). If `cascade.api_key` or `cascade.api_secret` contain extraneous characters (quotes, whitespace), the `CascadeClient` constructor strips them automatically via `.strip().strip('"\'')`. Sources: [jobs/cascade_sync.py](jobs/cascade_sync.py#L1-L475), [core/cascade.py](core/cascade.py#L260-L310)

## Configuration: YAML with Environment Variable Injection

The cascade system is configured through the standard YAML-based configuration system (see [Configuration Management: YAML with Environment Variable Injection](7-configuration-management-yaml-with-environment-variable-injection)). Two configuration profiles exist:

| Parameter | Type | Default | Description |
|---|---|---|---|
| `cascade.enabled` | bool | `False` | Master switch for cascade mode |
| `cascade.node_type` | string | `"parent"` | `"parent"` or `"child"` |
| `cascade.parent_api_url` | string | `""` | Parent node's API base URL (child only) |
| `cascade.api_key` | string | `""` | Child's CN-prefixed API key |
| `cascade.api_secret` | string | `""` | Child's CS-prefixed secret key |
| `cascade.sync_interval` | int | `300` | Full sync interval in seconds |
| `cascade.heartbeat_interval` | int | `60` | Heartbeat interval in seconds |
| `cascade.task_poll_interval` | int | `30` | Task claim polling interval (seconds) |
| `cascade.callback_url` | string | `""` | Child's webhook for parent notifications |

The `config-node.yaml` file provides a reference configuration for child node deployments, with default credentials pre-populated for development environments. In production, all sensitive values should be set via environment variable overrides. Sources: [config-node.yaml](config-node.yaml#L137-L155), [config.example.yaml](config.example.yaml#L176)

## API Surface: Management and Synchronization Endpoints

### Parent Node Management APIs (require JWT or User AK/SK)

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/cascade/nodes` | Register a new node |
| GET | `/cascade/nodes` | List all nodes (filterable by `node_type`) |
| GET | `/cascade/nodes/{id}` | Get node details |
| PUT | `/cascade/nodes/{id}` | Update node name, URL, active status |
| DELETE | `/cascade/nodes/{id}` | Remove a node |
| POST | `/cascade/nodes/{id}/credentials` | Generate AK/SK pair (returned once) |
| POST | `/cascade/nodes/{id}/test-connection` | Verify connectivity to child |
| GET | `/cascade/sync-logs` | Query sync audit trail |
| POST | `/cascade/dispatch-task` | Manually trigger task dispatching |
| GET | `/cascade/allocations` | View all task allocation records |

### Child Node Sync APIs (require Cascade AK/SK)

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/cascade/feeds` | Pull registered feeds |
| GET | `/cascade/message-tasks` | Pull enabled tasks |
| POST | `/cascade/heartbeat` | Report liveness, register callback |
| POST | `/cascade/claim-task` | Atomically claim a pending allocation |
| POST | `/cascade/report-result` | (Legacy) Report execution results |
| PUT | `/cascade/task-status` | Update allocation state transition |
| POST | `/cascade/upload-articles` | Upload collected articles |
| POST | `/cascade/report-completion` | Finalize allocation with results |
| POST | `/cascade/notify` | (Parent→Child) Push task notification |

Sources: [apis/cascade.py](apis/cascade.py#L1-L200)

## Operational Considerations

### Deployment Sequence

For a parent node: initialize the database tables (`python jobs/cascade_init.py --init`), create child nodes via the management API (or CLI: `python jobs/cascade_init.py --child "Node1"`), generate credentials, and distribute them securely to child operators. For child nodes: configure `config.yaml` with the parent's URL and credentials, then start with `python main.py` — the sync service initializes automatically if `cascade.enabled=true` and `cascade.node_type=child`.

### Failure Modes and Recovery

- **Child node goes offline**: The parent's `cleanup_timeout_allocations()` (default 30-minute threshold) marks claimed allocations as `timeout`, making them available for re-claiming by other nodes.
- **Parent node restarts**: Child nodes detect the interruption via failed heartbeats and retry with exponential backoff. No data loss on the child side — local Feed caches persist.
- **Database contention**: The atomic claim transaction can fail under extreme concurrency; child nodes retry after `task_poll_interval`.

### Security Boundaries

The cascade AK/SK credential has system-level access (can modify feeds, tasks, and articles). Unlike user AKs which have permission-scoped access, cascade node credentials are all-or-nothing — a compromised child credential exposes the full parent data model. The system mitigates this through SHA-256 hashing of the secret key at rest and single-use credential generation (raw secret is never stored). Sources: [core/cascade.py](core/cascade.py#L62-L103), [jobs/cascade_task_dispatcher.py](jobs/cascade_task_dispatcher.py#L550-L570)

## Next Steps

To understand how the cascade system interacts with the task scheduling layer, see [Scheduled Jobs: APScheduler-Based Task Automation](16-scheduled-jobs-apscheduler-based-task-automation). For the job execution pipeline that child nodes use, refer to [Article Content Extraction: Dual-Mode (Web/API) Fetch Engine](12-article-content-extraction-dual-mode-web-api-fetch-engine). For initial deployment instructions, see [Quick Start: One-Line Docker Deployment](2-quick-start-one-line-docker-deployment).