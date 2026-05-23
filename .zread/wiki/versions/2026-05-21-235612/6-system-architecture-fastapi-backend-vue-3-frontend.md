**WeRSS** (We-MP-RSS) is a full-stack web application designed to collect, aggregate, and serve content from WeChat Official Accounts (and other sources) as standardized RSS feeds, with a modern web-based management UI. The system follows a **monolithic deployment with modular service separation** pattern — all components run as a single process but are organized into clearly delineated architectural layers. This page maps the end-to-end architecture, from frontend routing through API middleware to backend data pipelines.

---

## Two-Pillar Architecture Overview

The system is divided into two independently developable halves — a **Python/FastAPI backend** serving REST APIs and server-rendered views, and a **TypeScript/Vue 3 frontend** that compiles to static assets served by the backend itself.

```mermaid
flowchart TD
    User([User Browser]) --> Vue[Vue 3 SPA]
    User --> RSS[RSS Reader]
    
    subgraph Frontend["Vue 3 Frontend (web_ui/)"]
        Vue --> Router[Vue Router<br/>SPA Routing]
        Router --> Views[Page Views<br/>30+ route components]
        Views --> API[API Client Layer<br/>axios + interceptors]
        Views --> UI[Arco Design UI<br/>Component Library]
        API --> AuthMiddleware[JWT Token Injection<br/>Request Interceptor]
    end
    
    subgraph Backend["FastAPI Backend (Python)"]
        API -->|HTTP JSON| FastAPI[FastAPI Application<br/>web.py]
        FastAPI --> Middleware[Middleware Stack<br/>CORS + AK + AccessLog]
        Middleware --> Routers[Router Groups]
        
        Routers --> REST[/api/v1/wx<br/>REST Endpoints]
        Routers --> RSSFeeds[/rss /feed<br/>RSS/Feed Endpoints]
        Routers --> ViewsRoute[/views<br/>Server Views]
        Routers --> StaticAssets[/static /assets<br/>Static Files]
        
        REST --> Services[Service Layer]
        Services --> DB[(SQLite/MySQL/PostgreSQL<br/>SQLAlchemy ORM)]
        Services --> Redis[(Redis<br/>Queue + Cache)]
        Services --> Jobs[APScheduler<br/>Cron Jobs]
        Services --> Queue[TaskQueueManager<br/>Redis-backed Queue]
        Services --> WebSocket[WebSocketManager<br/>Real-time Broadcast]
        Services --> Drivers[Driver System<br/>Playwright/API]
    end
    
    RSS --> RSSFeeds
    
    FastAPI -.->|Serves Built Assets| Vue
```

**How the pillars connect**: The Vue 3 SPA is built into `static/` via Vite. At runtime, the FastAPI `serve_vue_app` catch-all route (`/{path:path}`) serves `static/index.html` for any non-API, non-static path, enabling SPA routing without a separate web server. During development, Vite's dev server proxies `/api/*`, `/rss/*`, and `/static/*` to the backend.

Sources: [web.py](web.py#L131-L145), [vite.config.ts](web_ui/vite.config.ts#L32-L59)

---

## Backend: FastAPI Application Layer

### Entry Point & Server Bootstrap

The application starts from `main.py`, which acts as the **orchestration bootstrap** before handing control to `uvicorn`:

1. **Config parsing**: Loads `config.yaml` via the `Config` singleton class, with full environment variable interpolation support (`${VAR:-default}`)
2. **Redis server startup**: Optionally starts a built-in Redis server via `tools/redis_server.py` if `redis.server.enabled` is true
3. **Auth service**: Starts the WeChat authentication service (`driver.auth.start_auth_service`) in a background thread for QR code login handling
4. **Cascade system initialization**: If configured as a child node in the distributed cascade architecture, starts sync services and task workers in daemon threads
5. **APScheduler job system**: Activates scheduled cron jobs (`jobs.start_job`) if both CLI flag `-job=True` and `server.enable_job` config are set
6. **Uvicorn launch**: Starts the ASGI server on `0.0.0.0:8001` (configurable), with optional hot-reload and multi-worker support

The entry point delegates to `web.py`'s `app` FastAPI instance. This separation means `web.py` can be imported and tested independently without triggering the full startup sequence.

Sources: [main.py](main.py#L1-L82), [config.example.yaml](config.example.yaml#L1-L25)

### Middleware Stack

The middleware pipeline processes every request in this order:

| Middleware | File | Purpose |
|---|---|---|
| `CORSMiddleware` | FastAPI built-in | Allows all origins, credentials, methods, and headers for cross-origin SPA access |
| `AKMiddleware` | `web.py` | Intercepts `Authorization: AK-SK ...` headers and stores them in `request.state.ak_auth` for access-key authentication |
| `AccessLogMiddleware` | `core/access_log.py` | Logs request method, path, status code, and duration for all incoming requests |
| `add_custom_header` | `web.py` | Appends `X-Version`, `X-Powered-By`, and `GITHUB` headers to every response |

The middleware chain executes in declaration order, with `CORSMiddleware` placed first per FastAPI best practices.

Sources: [web.py](web.py#L54-L77)

### Router Organization

The router tree is structured into four logical groups, each mounted at a distinct path prefix:

```
FastAPI App (/)
├── API Router (/api/v1/wx)        ← 18 sub-routers (auth, article, mps, config, etc.)
├── Resource Router (/static)       ← File serving via res_router
├── Feeds Router (/)                ← /rss/* and /feed/* endpoints
├── Views Router (/)                ← Jinja2 server-rendered pages
├── Static Mount (/assets)          ← Built frontend assets
├── Static Mount (/static)          ← Static files (CSS, images)
└── Static Mount (/files)           ← User-uploaded files
```

The API router at `/api/v1/wx` includes 18 domain-specific sub-routers spanning authentication, articles, subscriptions, configuration, export, search, task queue management, cascade node management, filter rules, recommendation, proxy, environment exception tracking, and more. Each sub-router is a standard `APIRouter` instance defined in its own file under `apis/`.

Sources: [web.py](web.py#L80-L128), [core/base.py](core/base.py#L8-L9)

---

## Backend: Core Services Layer

### Configuration System (`core/config.py`)

The `Config` singleton class (`cfg`) is the **central nervous system** of the application. It provides a unified `cfg.get(key, default)` interface that:

- Loads a YAML configuration file (`config.yaml` by default)
- Supports **environment variable injection** using `${VAR_NAME:-default}` syntax via Python's `string.Template`
- Optionally encrypts/decrypts the entire configuration file using AES encryption when `ENCRYPTION_KEY` is set
- Caches configuration in memory for fast access
- Parses CLI arguments (`-config`, `-job`, `-init`) via `argparse`

All application components — database connections, Redis URLs, secret keys, notification webhooks, and server settings — are accessed through this centralized configuration object.

Sources: [core/config.py](core/config.py#L1-L80), [config.example.yaml](config.example.yaml#L1-L200)

### Database Layer (`core/db.py`)

The `Db` class provides a **multi-database abstraction** using SQLAlchemy:

- Supports SQLite (development), MySQL, and PostgreSQL backends
- Connection string is configured via `cfg.get("db")` with the default `sqlite:///data/db.db`
- Uses connection pooling with configurable pool size, overflow, and recycle time
- SQLite connections use `check_same_thread=False` for multi-threaded access
- Legacy column migration support via `ensure_article_columns()` for schema evolution without Alembic
- The `Base` model employs `declarative_base()` with a database-adaptive `Text` type (switching between `MEDIUMTEXT` for MySQL and standard `Text` for others)

The ORM model registry includes 10+ models covering articles, feeds, users, cascade nodes, message tasks, access keys, config management, filter rules, and tags — all defined under `core/models/`.

Sources: [core/db.py](core/db.py#L1-L100), [core/models/base.py](core/models/base.py#L1-L21), [core/models/__init__.py](core/models/__init__.py#L1-L20)

### Redis Integration (`core/redis_client.py`)

Redis is used as an **optional but recommended** infrastructure component:

- Implemented as a **singleton** Redis client with lazy initialization
- Connection pool configured with 5-second timeout, health checks every 30 seconds
- Supports both plain `redis://` and SSL `rediss://` connection URLs
- Falls back gracefully if Redis is unavailable (features degrade, not crash)
- Powers the task queue persistence, token caching, and real-time status broadcasting

Sources: [core/redis_client.py](core/redis_client.py#L1-L80)

### Task Queue System (`core/queue/queue.py`)

The `TaskQueueManager` provides a **dual-storage queue** that combines an in-memory Python `queue.Queue` with Redis-backed persistence:

- Two independent queue instances: **main queue** (article list fetching) and **content queue** (article content extraction)
- Supports task retry logic (`max_retries` per task item)
- Maintains separate Redis keys for pending tasks, current task, history, and queue status
- Broadcasts queue state changes via `WebSocketManager.broadcast_sync()` for real-time frontend updates
- The utility function `get_all_queues_status()` aggregates status from both queues for the monitoring dashboard

Sources: [core/queue/queue.py](core/queue/queue.py#L1-L200)

### Job Scheduling (`core/task/task.py`)

Built on **APScheduler's `BackgroundScheduler`**, the task system supports:

- **CRON expressions** in both 5-field (minute, hour, day, month, weekday) and 6-field (with seconds) formats
- Thread-safe job management with mutex locking
- Configurable job registration with custom IDs and tags
- Scheduled jobs defined in `jobs/` include: article fetching, cascade sync, message task dispatch, notice sending, and webhook delivery

Sources: [core/task/task.py](core/task/task.py#L1-L80), [jobs/](jobs/)

### WebSocket Manager (`core/ws_manager.py`)

A **singleton WebSocket connection manager** that maintains a set of active connections:

- `connect()`: Accepts and registers new WebSocket connections
- `disconnect()`: Removes disconnected clients
- `broadcast()`: (async) Sends JSON messages to all connected clients
- `broadcast_sync()`: (sync) Thread-safe variant that handles the asyncio event loop bridge — critical for broadcasting from non-async context (e.g., from queue workers)
- Used primarily to push real-time queue status updates to the frontend monitoring dashboard

Sources: [core/ws_manager.py](core/ws_manager.py#L1-L86)

---

## Frontend: Vue 3 SPA Architecture

### Application Shell

The frontend is a **Vue 3 SPA** built with TypeScript, Vite, and the **Arco Design** component library. The entry point `main.ts` initializes the application by:

1. Creating the Vue app instance with `createApp(App)`
2. Registering Arco Design (`ArcoVue`) and its icon library (`ArcoVueIcon`)
3. Mounting the Vue Router (`createWebHistory()` mode)
4. Applying global styles and mounting to the `#app` DOM element

The `App.vue` component serves as the **application shell**, featuring:
- A top navigation bar with logo, language selector (80+ language options via i18n), and user dropdown menu
- WeChat QR code authorization modal with account information display (read count, share count, token expiry)
- Contextual scan icon that turns red when WeChat authorization is missing
- Responsive layout using Arco's `a-layout` system

Sources: [web_ui/src/main.ts](web_ui/src/main.ts#L1-L22), [web_ui/src/App.vue](web_ui/src/App.vue#L1-L200)

### Router Architecture

The `vue-router` with `createWebHistory()` mode defines a **nested route structure** under `BasicLayout`:

```
/                          → ArticleList (Home, requiresAuth)
├── /change-password       → ChangePassword
├── /edit-user             → EditUser
├── /wechat/mp             → WeChatMpManagement (permissions: wechat:manage)
├── /configs               → ConfigList (permissions: config:view)
├── /configs/:key          → ConfigDetail
├── /message-tasks         → MessageTaskList
├── /message-tasks/add     → MessageTaskForm
├── /message-tasks/edit/:id → MessageTaskForm
├── /sys-info              → SysInfo (permissions: admin)
├── /tags                  → TagList
├── /tags/add              → TagForm
├── /tags/edit/:id         → TagForm
├── /access-keys           → AccessKeyManagement (permissions: admin)
├── /cascade               → CascadeManagement (permissions: admin)
├── /cascade/feed-status   → CascadeFeedStatus
├── /env-exception         → EnvExceptionStats
├── /filter-rules          → FilterRuleList
├── /filter-rules/add      → FilterRuleForm
├── /filter-rules/edit/:id → FilterRuleForm
├── /login                 → Login (no auth)
├── /export/records        → ExportRecords
├── /novel-reader          → NovelReader
└── /forgot-password       → ForgotPassword
```

Routes are protected by two meta flags: `requiresAuth` (must be logged in) and `permissions` (specific role-based access). Many routes use **lazy loading** (`() => import(...)`) for code splitting.

Sources: [web_ui/src/router/index.ts](web_ui/src/router/index.ts#L1-L200)

### HTTP Client Layer

The `http.ts` module wraps **axios** with a `baseURL` of `api/v1/` (configurable via `VITE_API_BASE_URL`):

**Request interceptor**: Automatically injects `Authorization: Bearer <token>` from `utils/auth.ts` (`getToken()`) into every outgoing request.

**Response interceptor**: Implements a three-tier response handling strategy:
- **Success** (`code === 0`): Extracts and returns `data` field
- **Unauthorized** (`code === 401`): Redirects to `/login`
- **Non-standard responses**: Returns raw data for endpoints that don't use the unified response format

The API service modules (`api/article.ts`, `api/subscription.ts`, `api/configManagement.ts`, etc.) each export typed async functions that call specific endpoints through this shared `http` instance.

Sources: [web_ui/src/api/http.ts](web_ui/src/api/http.ts#L1-L70)

### Component Hierarchy

```
App.vue
├── Navbar.vue (Language selector, user menu, WeChat auth)
└── BasicLayout.vue (Watermark container, Router view slot)
    ├── ArticleList.vue (Desktop / Mobile variants)
    ├── Login.vue
    ├── WeChatMpManagement.vue
    ├── ConfigList / ConfigDetail.vue
    ├── TaskQueueView.vue
    ├── RecommendView.vue
    ├── CascadeManagement.vue
    ├── FilterRuleList / FilterRuleForm.vue
    ├── MessageTaskList / MessageTaskForm.vue
    ├── TagList / TagForm.vue
    ├── ExportRecords.vue
    ├── SysInfo.vue
    ├── EnvExceptionStats.vue
    ├── AccessKeyManagement.vue
    ├── NovelReader.vue
    ├── InteractionHistoryView.vue
    └── KnowledgeView.vue
```

Shared components (`components/`) include `SearchBar`, `ExportModal`, `TaskList`, `SystemResources`, `WechatAuthQrcode`, `ResponsiveTable`, `CronExpressionPicker`, `ACodeEditor` (Monaco-based), and `RecommendationCard`.

Sources: [web_ui/src/components/](web_ui/src/components/Layout/BasicLayout.vue#L1-L26)

---

## Data Flow: Request Lifecycle

```mermaid
sequenceDiagram
    participant Browser
    participant ViteDev as Vite Dev Server (Port 3000)
    participant FastAPI as FastAPI (Port 8001)
    participant Middleware as Middleware Stack
    participant Router as API Router
    participant DB as Database
    participant Redis as Redis
    participant WS as WebSocket Manager

    Note over Browser,WS: Development mode (proxy enabled)
    
    Browser->>ViteDev: GET /api/v1/wx/articles
    ViteDev->>FastAPI: Proxy to localhost:8001/api/v1/wx/articles
    
    FastAPI->>Middleware: CORS → AK → AccessLog
    
    Middleware->>Router: Route to article endpoint
    
    Router->>DB: SQLAlchemy query
    DB-->>Router: Article records
    
    Router->>Redis: Cache check / update
    Redis-->>Router: Cached data (if any)
    
    Router-->>Middleware: JSON response
    Middleware-->>FastAPI: Add custom headers
    FastAPI-->>ViteDev: HTTP 200 + JSON body
    ViteDev-->>Browser: Forward response
    
    Note over Browser,WS: Queue operation triggers broadcast
    
    Router->>WS: broadcast_sync(queue_status)
    WS-->>Browser: WebSocket push: {type: "queue_status", data: {...}}
```

In **production mode**, the Vue SPA is built into `static/` and the browser makes requests directly to the FastAPI server (port 8001), which serves both the API and the static frontend assets. In **development mode**, Vite's dev server (port 3000) proxies API requests to the backend, enabling hot module replacement (HMR) for frontend development without CORS issues.

Sources: [web.py](web.py#L131-L145), [vite.config.ts](web_ui/vite.config.ts#L32-L59)

---

## Deployment Topology

All components run within a **single Docker container** (or bare-metal process). The standard deployment uses a Dockerfile that:

1. Builds the Vue 3 frontend to `static/` using `yarn build`
2. Installs Python dependencies via `poetry`
3. Installs Playwright browsers (Chromium/Firefox) for the driver system
4. Runs the FastAPI application via `python main.py`

Optional infrastructure:
- **External database**: MySQL or PostgreSQL instead of the default SQLite
- **External Redis**: For production queue persistence and caching
- **Cascade nodes**: Parent-child distributed deployment for multi-server content collection

Sources: [Dockerfile](Dockerfile), [main.py](main.py#L59-L82)

---

## Architecture Decisions: Key Patterns

| Decision | Implementation | Rationale |
|---|---|---|
| **Monolithic serving** | FastAPI serves both API and SPA assets | Eliminates need for nginx/caddy in simple deployments; one port to manage |
| **Singleton services** | Config, RedisClient, WebSocketManager, TaskQueueManager | Ensures consistent state across request handlers and background threads |
| **Config-driven startup** | `main.py` checks `cfg.get(...)` for each service | Allows enabling/disabling features without code changes |
| **Thread-based concurrency** | `threading.Thread` for auth, cascade sync, job workers | Simpler than multiprocessing for I/O-bound tasks; memory sharing via singletons |
| **Dual-stack queue** | Memory (Python Queue) + Redis persistence | Fast local operations with crash recovery via Redis |
| **SPA catch-all route** | `/{path:path}` → `index.html` | Enables Vue Router's HTML5 history mode without server-side rewrite rules |
| **Multi-language via translation API** | `i18n-jsautotranslate` package | Avoids maintaining large translation files; on-the-fly translation for 80+ languages |

Sources: [main.py](main.py#L1-L82), [web.py](web.py#L131-L145), [core/queue/queue.py](core/queue/queue.py#L1-L100), [core/redis_client.py](core/redis_client.py#L1-L30)

---

## Reading Progression

This architecture page serves as the foundation for understanding the system's component interactions. Continue your exploration in the following order:

1. [Configuration Management: YAML with Environment Variable Injection](7-configuration-management-yaml-with-environment-variable-injection) — Deep dive into the config system that binds all components together
2. [Database Layer: SQLAlchemy ORM with Multi-Database Support](8-database-layer-sqlalchemy-orm-with-multi-database-support) — ORM models, migration strategy, and query patterns
3. [REST API Layer: Router Structure & Endpoint Design](18-rest-api-layer-router-structure-and-endpoint-design) — Detailed endpoint reference for the 18 API sub-routers
4. [Vue 3 Web UI: Component Architecture & Page Routing](23-vue-3-web-ui-component-architecture-and-page-routing) — Frontend component breakdown, state management, and responsive design