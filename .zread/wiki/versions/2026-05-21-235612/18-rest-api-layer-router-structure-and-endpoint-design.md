The REST API layer of WeRSS is implemented as a multi-level FastAPI router hierarchy, aggregating 18 domain-specific sub-routers under a unified base path (`/api/v1/wx`). It provides a comprehensive HTTP interface for authentication, content management (articles/feeds), system administration, distributed task orchestration via the cascade system, RSS feed generation, and utility services. All responses are standardized through a generic `BaseResponse` envelope with uniform error codes.

## Architectural Overview: Three-Tier Router Hierarchy

The router architecture is assembled in `web.py` and follows a strict three-tier composition pattern. The root `FastAPI` application mounts four top-level routers, each of which aggregates one or more sub-routers. This design keeps each sub-router focused on a single domain while allowing the overall routing tree to be extended without modifying the application core.

```mermaid
graph TB
    subgraph "Root Application (app)"
        direction TB
        app["FastAPI App<br/>(web.py)"]
    end

    subgraph "Middleware Chain"
        CORS["CORSMiddleware<br/>allow_origins=*"]
        AK["AKMiddleware<br/>AK/SK header extraction"]
        AL["AccessLogMiddleware<br/>request logging"]
        CH["Custom Headers<br/>X-Version, X-Powered-By"]
    end

    subgraph "Top-Level Routers"
        API["api_router<br/>prefix: /api/v1/wx"]
        FEED["feeds_router<br/>prefix: (none)"]
        RES["resource_router<br/>prefix: /static"]
        VIEWS["views_router<br/>prefix: /views"]
    end

    subgraph "Domain Sub-Routers (18)"
        AUTH["auth<br/>/auth"]
        USER["user<br/>/user"]
        ART["articles<br/>/articles"]
        MP["mps<br/>/mps"]
        CONF["configs<br/>/configs"]
        TAGS["tags<br/>/tags"]
        EXPORT["export<br/>/export"]
        TOOLS["tools<br/>/tools"]
        CASCADE["cascade<br/>/cascade"]
        TQ["task-queue<br/>/task-queue"]
        PROXY["proxy<br/>/proxy"]
        REC["recommend<br/>/recommend"]
        SEARCH["search<br/>/search"]
        MSG["message_tasks<br/>/message_tasks"]
        SYS["sys<br/>/sys"]
        FILTER["filter-rules<br/>/filter-rules"]
        ENV["env-exception<br/>/env-exception"]
        GIT["github<br/>/github"]
    end

    subgraph "Feed Sub-Routers"
        RSS["rss_router<br/>/rss"]
        FEED_["feed_router<br/>/feed"]
    end

    app --> CORS --> AK --> AL --> CH
    CH --> API
    CH --> FEED
    CH --> RES
    CH --> VIEWS

    API --> AUTH
    API --> USER
    API --> ART
    API --> MP
    API --> CONF
    API --> TAGS
    API --> EXPORT
    API --> TOOLS
    API --> CASCADE
    API --> TQ
    API --> PROXY
    API --> REC
    API --> SEARCH
    API --> MSG
    API --> SYS
    API --> FILTER
    API --> ENV
    API --> GIT

    FEED --> RSS
    FEED --> FEED_

    RES --> RES_PROXY["/res/logo/{path}<br/>reverse proxy"]
```

Sources: [web.py](web.py#L1-L145), [views/__init__.py](views/__init__.py#L1-L20)

## Base Path Configuration and Response Standardization

The API base path is determined by the constant `API_BASE = "/api/v1/wx"`, defined in [`core/base.py`](core/base.py#L16). This value is imported in `web.py` and used to create the `api_router` prefix, ensuring all API endpoints (except feeds and static resources) share a common namespace. The OAuth2 password bearer token URL is configured relative to this path: `{API_BASE}/auth/token`, as seen in [`core/auth.py`](core/auth.py#L48).

Every API response is built using helper functions from `apis/base.py`, which define a consistent envelope structure:

```python
# Standard success response
{"code": 0, "message": "success", "data": <payload>}

# Standard error response
{"code": <error_code>, "message": <error_description>, "data": None}
```

The error codes follow a service-oriented scheme: a 5-digit integer where the first two digits indicate the HTTP status category (e.g., `40101` for authentication failure, `40401` for resource not found, `50001` for internal server error). This numeric scheme allows the frontend to dispatch error handling based on code rather than parsing text messages.

Sources: [core/base.py](core/base.py#L16-L17), [core/auth.py](core/auth.py#L48), [apis/base.py](apis/base.py#L1-L30)

## Authentication and Authorization Layer

The authentication subsystem spans two complementary mechanisms: **JWT token-based** authentication for interactive web UI sessions and **AK/SK (Access Key/Secret Key)** authentication for programmatic API access. Both are enforced through dependency injection via `get_current_user` or `get_current_user_or_ak`.

### Auth Router (`/api/v1/wx/auth`)

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/login` | Standard OAuth2 password login, returns JWT |
| POST | `/token` | Token-only variant of login |
| POST | `/logout` | Session invalidation (stub) |
| POST | `/refresh` | Refresh existing JWT |
| GET | `/verify` | Validate current token and return expiry |
| GET | `/qr/code` | Get WeChat QR code login URL |
| GET | `/qr/image` | Get QR code image |
| GET | `/qr/status` | Check QR scan status |
| GET | `/qr/over` | Complete QR login flow |
| POST | `/ak/create` | Create a new Access Key |
| GET | `/ak/list` | List all Access Keys for current user |
| PUT | `/ak/{ak_id}` | Update Access Key metadata |
| POST | `/ak/{ak_id}/deactivate` | Deactivate an Access Key |
| DELETE | `/ak/{ak_id}` | Permanently delete an Access Key |
| POST | `/password/reset-request` | Request password reset verification code |
| POST | `/password/reset` | Reset password using verification code |

The AK/SK authentication is handled at the middleware level by `AKMiddleware` in `web.py`, which extracts the `Authorization: AK-SK ...` header and stores it in `request.state.ak_auth` for downstream processing.

Sources: [apis/auth.py](apis/auth.py#L1-L423), [web.py](web.py#L9-L22)

## Content Management Endpoints

### Articles Router (`/api/v1/wx/articles`)

The article router provides CRUD-style operations plus advanced features like content refresh, navigation (next/prev), and bulk cleanup.

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET/POST | `/` | List articles with filtering (status, mp_id, search, favorites) |
| GET | `/{article_id}` | Get article detail (optional content sync via `?content=true`) |
| DELETE | `/{article_id}` | Soft-delete an article |
| PUT | `/{article_id}/read` | Toggle read status (`?is_read=true/false`) |
| PUT | `/{article_id}/favorite` | Toggle favorite status (`?is_favorite=true/false`) |
| POST | `/{article_id}/refresh` | Trigger async article content re-fetch |
| GET | `/refresh/tasks/{task_id}` | Poll the status of an async refresh task |
| GET | `/{article_id}/next` | Get next chronologically newer article |
| GET | `/{article_id}/prev` | Get previous chronologically older article |
| DELETE | `/clean` | Remove orphan articles (mp_id not in Feeds table) |
| DELETE | `/clean_duplicate_articles` | Deduplicate articles |

The article list query (`get_articles`) uses a sophisticated `ArticleBase` model with a `case` expression to compute a `has_content` flag without loading the potentially large `content` column for every row. This optimization is essential since articles can carry full HTML content.

Sources: [apis/article.py](apis/article.py#L1-L622)

### WeChat MP (Official Account) Router (`/api/v1/wx/mps`)

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/search/{kw}` | Search for WeChat official accounts |
| GET | `/` | List subscribed MP feeds (paginated) |
| POST | `/` | Subscribe to a new MP |
| DELETE | `/{mp_id}` | Unsubscribe from an MP |
| PUT | `/{mp_id}` | Update MP metadata |
| POST | `/{mp_id}/sync` | Trigger article sync for a specific MP |
| POST | `/featured/articles` | Add a featured (non-MP) article by URL |
| GET | `/featured/articles/{task_id}` | Poll featured article add task status |

Sources: [apis/mps.py](apis/mps.py#L1-L604)

### Tags Router (`/api/v1/wx/tags`)

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/` | List tags (paginated) |
| POST | `/` | Create a new tag |
| GET | `/{tag_id}` | Get tag detail |
| PUT | `/{tag_id}` | Update tag info |
| DELETE | `/{tag_id}` | Delete a tag |

Tags support caching via `clear_cache_pattern` calls that invalidate both `home_page` and `tag_detail` cache keys on any write operation.

Sources: [apis/tags.py](apis/tags.py#L1-L191)

## RSS and Feed Generation Endpoints

The RSS/Feed subsystem is unique because it mounts two sub-routers under the `feeds_router` (no base prefix) rather than under `api_router`, allowing clean vanity URLs for feed consumption.

### RSS Router (`/rss`)

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/` | Get aggregated RSS feed of all MP subscriptions |
| GET | `/fresh` | Update and return aggregated RSS feed |
| GET | `/{feed_id}` | Get RSS feed for a specific MP |
| GET | `/{feed_id}/api` | Get RSS feed in JSON-compatible format |
| GET | `/{feed_id}/fresh` | Update and return RSS feed for a specific MP |
| GET | `/content/{content_id}` | Get cached article content as rendered HTML |

### Feed Router (`/feed`)

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/{feed_id}.{ext}` | Get feed in specified format (xml, atom, json) |
| GET | `/search/{kw}/{feed_id}.{ext}` | Search within feed |
| GET | `/tag/{tag_id}.{ext}` | Get feed aggregated by tag |

The RSS generation pipeline includes output caching through the `RSS` class, format negotiation via the `ext` parameter (supporting XML, Atom, and JSON), and a `clamp_rss_limit` safeguard that caps the maximum number of items to the configured `rss.max_items` value. The `is_update` query parameter controls whether the cache is bypassed for fresh data.

Sources: [apis/rss.py](apis/rss.py#L1-L348)

## System Administration Endpoints

### System Info Router (`/api/v1/wx/sys`)

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/base_info` | Get basic system info (versions, UI config) |
| GET | `/info` | Get comprehensive system status (OS, Python, uptime, WeChat login state, queue state) |
| GET | `/resources` | Get CPU, memory, and disk utilization |

The `/info` endpoint aggregates data from multiple subsystems: the token store (WeChat login status), the task queue (pending article counts), the article cache (database article counts), and the version tracker (update availability). This makes it the primary health check and monitoring endpoint.

Sources: [apis/sys_info.py](apis/sys_info.py#L1-L119)

### Configuration Management Router (`/api/v1/wx/configs`)

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/` | List all configuration items (flattened from YAML via YamlDB) |
| GET | `/{config_key}` | Get a single configuration item detail |
| POST | `/` | Create a new configuration item |
| PUT | `/{config_key}` | Update an existing configuration item |
| DELETE | `/{config_key}` | Delete a configuration item |

Configuration items are stored in both the YAML file (via `YamlDB.store_config_to_list`) and the SQL database `ConfigManagement` table, providing a dual-storage approach where the list endpoint reads from the YAML store while individual CRUD operations target the database.

Sources: [apis/config_management.py](apis/config_management.py#L1-L126)

### Task Queue Router (`/api/v1/wx/task-queue`)

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/status` | Get status of all queues (main + content) |
| GET | `/main/status` | Get main article collection queue status |
| GET | `/content/status` | Get content re-fetch queue status |
| GET | `/history` | Get task execution history (paginated) |
| POST | `/clear` | Clear pending tasks from a queue |
| POST | `/history/clear` | Clear task execution history |
| GET | `/scheduler/status` | Get APScheduler status |
| GET | `/scheduler/jobs` | List all scheduled jobs |
| WS | `/ws` | WebSocket for real-time queue status updates |

The WebSocket endpoint (`/ws`) accepts a `token` query parameter for JWT authentication and pushes structured `queue_status` messages containing both `main_queue` and `content_queue` state objects.

Sources: [apis/task_queue.py](apis/task_queue.py#L1-L275)

## Distributed Systems: Cascade and Message Tasks

### Cascade Router (`/api/v1/wx/cascade`)

This is the largest router by endpoint count, implementing the parent-child node architecture for distributed content collection. It is documented in detail in the [Cascade System](15-cascade-system-parent-child-node-architecture-for-distributed-collection) page.

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/nodes` | Create a cascade node (parent=0, child=1) |
| GET | `/nodes` | List cascade nodes (optional type filter) |
| GET | `/nodes/{node_id}` | Get node detail |
| PUT | `/nodes/{node_id}` | Update node configuration |
| DELETE | `/nodes/{node_id}` | Delete a cascade node |
| POST | `/nodes/{node_id}/connect` | Test credentials and connect |
| POST | `/nodes/{node_id}/sync` | Trigger data sync from a node |
| POST | `/nodes/test-connection` | Test a remote node connection |
| GET | `/nodes/{node_id}/sync-logs` | Get sync history logs |
| POST | `/tasks/claim` | Claim a task for processing (child → parent) |
| POST | `/tasks/upload-articles` | Upload collected articles (child → parent) |
| POST | `/tasks/report-completion` | Report task completion |
| POST | `/tasks/update-status` | Update task processing status |
| POST | `/sync/data` | Trigger type-specific data sync |
| POST | `/sync/report-result` | Report sync operation results |

Sources: [apis/cascade.py](apis/cascade.py#L1-L1195)

### Message Task Router (`/api/v1/wx/message_tasks`)

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/` | List message tasks (filterable by status) |
| GET | `/{task_id}` | Get message task detail |
| GET | `/{task_id}/run` | Execute a message task |
| POST | `/message/test/{task_id}` | Send a test notification message |

Sources: [apis/message_task.py](apis/message_task.py#L1-L363)

## Utility and Management Endpoints

### Export Router (`/api/v1/wx/export`)

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/mps/export` | Export MP list as CSV |
| POST | `/mps/import` | Import MP list from CSV upload |
| GET | `/mps/opml` | Export MP list as OPML feed list |

Sources: [apis/export.py](apis/export.py#L1-L362)

### Tools Router (`/api/v1/wx/tools`)

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/export/articles` | Export articles as MD/DOCX/PDF/JSON/CSV (async) |
| GET | `/export/download` | Download exported file |
| GET | `/export/list` | List previously exported files |

Sources: [apis/tools.py](apis/tools.py#L1-L730)

### Other Utility Routers

| Router | Prefix | Key Endpoints |
|--------|--------|---------------|
| **Cache** | `/api/v1/wx/cache` | `DELETE /clear` (all cache), `DELETE /clear/{pattern}` |
| **Filter Rules** | `/api/v1/wx/filter-rules` | Full CRUD for HTML content filtering rules |
| **Proxy** | `/api/v1/wx/proxy` | URL-based proxy for cross-origin resource access |
| **GitHub** | `/api/v1/wx/github` | `GET /status`, `POST /update`, `GET /commits`, `POST /rollback`, `GET /branches` |
| **Env Exception** | `/api/v1/wx/env-exception` | `GET /stats`, `GET /today` |
| **Search** | `/api/v1/wx/search` | `GET /?q=keyword` (search RecommendContent table) |
| **Recommend** | `/api/v1/wx/recommend` | Content listing, user interactions, preferences, source management |
| **Resource Proxy** | `/static/res/logo/{path}` | Reverse proxy for WeChat image assets with local caching |

Sources: [apis/cache.py](apis/cache.py#L1-L51), [apis/filter_rule.py](apis/filter_rule.py#L1-L410), [apis/proxy.py](apis/proxy.py#L1-L470), [apis/github_update.py](apis/github_update.py#L1-L224), [apis/env_exception.py](apis/env_exception.py#L1-L71), [apis/search.py](apis/search.py#L1-L67), [apis/recommend.py](apis/recommend.py#L1-L554), [apis/res.py](apis/res.py#L1-L94)

## Design Patterns Across the API Layer

Several cross-cutting patterns emerge from the endpoint implementations:

**Async Task Polling Pattern**: Long-running operations (article refresh, featured article addition) use a thread-safe in-memory dictionary (`_refresh_tasks`, `_featured_article_tasks`) protected by locks. The operation spawns a daemon thread, returns immediately with a `task_id`, and the client polls a status endpoint (`GET /refresh/tasks/{task_id}`) to check completion. This avoids blocking the FastAPI event loop while keeping task state in memory (acceptable since tasks are short-lived).

**Dual Authentication Dependency**: Most endpoints use `get_current_user_or_ak` as their dependency, which accepts either a JWT Bearer token or an AK/SK signed request. A subset of sensitive operations (QR code flows, AK management, password reset) enforce JWT-only via `get_current_user`.

**Cache Invalidation on Mutation**: Every write operation (create, update, delete) across article, tag, and MP routers explicitly clears matching cache patterns (`articles_list`, `article_detail`, `home_page`, `tag_detail`) to ensure read endpoints always serve fresh data. The cache clearing is performed via `clear_cache_pattern()` from `core.cache`, which supports both Redis and in-memory backends.

**First-Class RSS Output**: Rather than requiring API clients to parse JSON and render feeds, the system natively produces RSS XML and Atom feeds directly from the database. The feed endpoints (`/feed/{feed_id}.{ext}`, `/rss/{feed_id}`) use `Response(content=..., media_type="application/xml")` to serve XML content with proper content types, making them consumable by standard RSS readers without any transformation layer.

Sources: [apis/article.py](apis/article.py#L31-L80), [apis/mps.py](apis/mps.py#L49-L97), [apis/rss.py](apis/rss.py#L300-L348)

## Next Steps

After mastering the API router structure, explore how these endpoints integrate with the real-time status system in [WebSocket Manager](20-websocket-manager-real-time-queue-and-system-status-updates), or dive into the distributed collection architecture documented in [Cascade System](15-cascade-system-parent-child-node-architecture-for-distributed-collection). For frontend integration patterns, see [Vue 3 Web UI](23-vue-3-web-ui-component-architecture-and-page-routing).