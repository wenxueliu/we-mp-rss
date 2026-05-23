**WeRSS (We-MP-RSS)** is an open-source, self-hosted service that transforms WeChat Official Account (微信公众号) content into standard RSS feeds, making it accessible through any RSS reader. Built with a Python (FastAPI) backend and a Vue 3 frontend, it provides a complete pipeline for subscribing to, collecting, parsing, and redistributing WeChat article content through familiar RSS/Atom/JSON protocols.

## What Problem Does This Solve?

WeChat Official Accounts operate within a closed ecosystem — their articles are accessible only through the WeChat mobile application or web client, with no native RSS or API support. Readers who want to aggregate content from multiple accounts, automate archiving, or consume articles through their preferred RSS reader face a significant integration barrier. WeRSS addresses this by providing a self-hosted middleware layer that bridges the WeChat ecosystem with the open RSS standard.

## Architecture at a Glance

The system employs a **front-end/back-end separation** architecture with a modular service layer:

```mermaid
graph TB
    subgraph "User Layer"
        RSS[Any RSS Reader]
        WEB[Vue 3 Web UI]
        CLI[API Client / WebHook]
    end
    
    subgraph "API Gateway (FastAPI)"
        AUTH[Authentication Layer<br/>JWT + AK/SK]
        API[REST API Endpoints]
        WS[WebSocket Manager]
    end
    
    subgraph "Core Services"
        DRV[Driver System<br/>Playwright / API]
        FETCH[Article Fetcher<br/>Web + API Modes]
        RSS_GEN[RSS Generator<br/>RSS / Atom / JSON]
        FILTER[Content Filter<br/>Global + Per-Source Rules]
        REC[Recommendation Engine<br/>Multi-Factor Scoring]
        EXPORT[Export System<br/>Markdown / DOCX / PDF / JSON]
        CACHE[Cache Layer<br/>Redis / Memory / File]
    end
    
    subgraph "Data Layer"
        DB[(SQLite / MySQL<br/>SQLAlchemy ORM)]
        FS[(File Storage<br/>Cache / Export / Avatar)]
        REDIS[(Redis Cache<br/>Token / Config / Queue)]
    end
    
    subgraph "Task & Notification"
        SCHED[APScheduler<br/>Scheduled Jobs]
        QUEUE[Task Queue<br/>Redis-Backed]
        NOTIFY[Notification Channels<br/>DingTalk / WeChat / Feishu / Bark]
    end
    
    subgraph "Distributed (Optional)"
        CASCADE[Cascade System<br/>Parent-Child Nodes]
    end

    RSS -->|HTTP Request| AUTH
    WEB -->|WebSocket| WS
    CLI --> AUTH
    AUTH --> API
    API --> CORE_SERVICES[Core Services]
    CORE_SERVICES --> DB
    CORE_SERVICES --> FS
    CORE_SERVICES --> REDIS
    API --> NOTIFY
    API --> SCHED
    API --> QUEUE
    CASCADE -->|Inter-Node Sync| CASCADE
```

### Technology Stack

| Layer | Technology | Purpose |
|-------|-----------|---------|
| **Backend Framework** | Python 3.10+ / FastAPI | High-performance async API server with automatic OpenAPI docs |
| **Frontend Framework** | Vue 3 + Vite + TypeScript | Reactive single-page application with 13 theme variants |
| **Database ORM** | SQLAlchemy 2.0 | Multi-database abstraction (SQLite default, MySQL, PostgreSQL optional) |
| **RSS Generation** | Custom XML/JSON generator | Outputs RSS 2.0, Atom, JSON Feed, Markdown, and custom templates |
| **Content Extraction** | Playwright (browser automation) + HTTP API | Dual-mode article content scraping engine |
| **Task Scheduling** | APScheduler | Cron-like periodic job execution with configurable intervals |
| **Caching** | Redis / In-memory / File-based | Multi-backend caching for views, RSS output, and configuration |
| **Notifications** | Custom channel adapters | Multi-platform alerts (DingTalk, WeChat Work, Feishu, Bark, custom webhook) |
| **Authentication** | JWT + AK/SK dual system | Web UI session tokens + machine-to-machine access keys |

Sources: [ReadMe.md](ReadMe.md#L1-L40), [pyproject.toml](pyproject.toml#L1-L80), [main.py](main.py#L1-L55)

## Key Capabilities

### Content Collection Pipeline

WeRSS provides a sophisticated multi-strategy content collection system. At its core lies the **Driver System** — an abstraction layer that supports both browser-based (Playwright) and API-based extraction strategies.

```mermaid
graph LR
    subgraph "Collection Modes"
        WEB_MODE[Web Mode<br/>Gather public article links]
        API_MODE[API Mode<br/>Gather temporary links]
        APP_MODE[App Mode<br/>Latest messages via simulation]
    end
    
    subgraph "Extraction Strategies"
        PLAYWRIGHT[Playwright Browser Automation<br/>with anti-crawler JS injections]
        WX_API[WeChat API Client<br/>Direct API calls with token]
        HYBRID[Hybrid<br/>Fallback between strategies]
    end

    WEB_MODE --> PLAYWRIGHT
    API_MODE --> WX_API
    APP_MODE --> PLAYWRIGHT
    
    PLAYWRIGHT --> ARTICLES[(Article Database)]
    WX_API --> ARTICLES
```

The system supports three collection modes — **Web Mode** (public article links), **API Mode** (temporary article links via WeChat API), and **App Mode** (latest messages). Each mode can leverage either Playwright-based browser automation with anti-crawler evasion techniques (JavaScript injections, behavioral simulation) or direct WeChat API calls.

Sources: [driver/wxarticle.py](driver/wxarticle.py#L1-L60), [driver/playwright_driver.py](driver/playwright_driver.py#L1-L50)

### Multi-Format RSS Output

Collected articles are rendered into standard RSS feeds accessible at configurable endpoints. The system supports multiple output formats:

| Format | Extension | Content Type | Use Case |
|--------|-----------|-------------|----------|
| RSS 2.0 | `.rss` / `.xml` | `application/xml` | Legacy RSS readers |
| Atom | `.atom` | `application/xml` | Modern feed readers |
| JSON Feed | `.json` | `application/json` | Programmatic consumption |
| Markdown | `.md` | `text/plain` | Text-based readers |
| Custom Template | Any | Configurable | LAX template engine for custom rendering |

The RSS generator caches output files to `data/cache/rss/`, with per-article content cached to `data/cache/content/` for efficient re-generation. Configuration options include full-text inclusion, CDATA wrapping, cover image embedding, and configurable page sizes.

Sources: [core/rss.py](core/rss.py#L1-L120)

### HTML Content Filtering System

One of WeRSS's standout features is its **HTML content filtering** capability. Articles scraped from WeChat often contain promotional content, advertisements, or irrelevant widgets. The filter rules system allows automated cleaning:

- **Global rules**: Apply to all articles from all accounts
- **Per-source rules**: Specific filter configurations for individual official accounts
- **Priority scoring**: Higher numeric priority executes first (0-100 scale)
- **Multiple filter methods**: Remove by element ID, CSS class, CSS selector, attribute matching, or regular expression

Rules are managed through the Web UI or the REST API (`/api/filter-rules` endpoints) and persist in the database.

Sources: [apis/filter_rule.py](apis/filter_rule.py#L1-L30), [core/models/filter_rule.py](core/models/filter_rule.py#L1-L30)

### Distributed Collection with Cascade System

For deployments managing a large number of subscriptions, WeRSS offers a **Cascade System** — a parent-child node architecture for distributed content collection:

```mermaid
graph TB
    subgraph "Parent Node"
        P_SCHED[Cascade Scheduler]
        P_DB[(Central Database)]
        P_API[API Gateway]
        P_DISPATCH[Task Dispatcher]
    end
    
    subgraph "Child Node 1"
        C1_SYNC[Sync Service]
        C1_WORKER[Task Worker]
        C1_COLLECT[Content Collector]
    end
    
    subgraph "Child Node 2"
        C2_SYNC[Sync Service]
        C2_WORKER[Task Worker]
        C2_COLLECT[Content Collector]
    end
    
    P_DISPATCH -->|Assign Tasks| C1_SYNC
    P_DISPATCH -->|Assign Tasks| C2_SYNC
    C1_SYNC -->|Heartbeat + Results| P_API
    C2_SYNC -->|Heartbeat + Results| P_API
    C1_SYNC --> C1_WORKER --> C1_COLLECT
    C2_SYNC --> C2_WORKER --> C2_COLLECT
```

The parent node orchestrates task allocation, while child nodes execute collection work and sync results back. Communication happens via REST API with AK/SK authentication. This architecture scales horizontally — adding more child nodes increases the subscription capacity linearly.

Sources: [jobs/cascade_sync.py](jobs/cascade_sync.py#L1-L50), [jobs/cascade_task_dispatcher.py](jobs/cascade_task_dispatcher.py#L1-L50)

### Recommendation Engine

An optional **content recommendation engine** provides multi-factor article scoring and ranking. It evaluates articles based on:

| Factor | Weight (Default) | Description |
|--------|-----------------|-------------|
| **Freshness** | 0.4 | Recency of publication — newer articles score higher |
| **Preference** | 0.3 | User interaction history — learns preferred accounts and topics |
| **Quality** | 0.2 | Article completeness, media richness, structural integrity |
| **Timeliness** | 0.1 | Time-sensitive content scoring (news, events) |

The recommendation module runs on a configurable periodic schedule (default every 6 hours) and supports automatic preference learning through user interaction tracking.

Sources: [core/recommend/](core/recommend/#L1-L30), [apis/recommend.py](apis/recommend.py#L1-L30)

### Authentication System

WeRSS implements a **dual authentication model** serving different access patterns:

- **JWT-based session tokens**: Used by the web UI for browser-based interaction, configurable expiry (default 4320 minutes / 3 days)
- **AK/SK (Access Key / Secret Key)**: Machine-to-machine authentication for API clients, webhooks, and cascade node communication

The AK/SK system is particularly important for the Cascade System, where nodes authenticate with each other using pre-shared key pairs.

Sources: [apis/auth.py](apis/auth.py#L1-L40), [core/models/access_key.py](core/models/access_key.py#L1-L30)

### Multi-Channel Notification System

When collection errors occur or authorization fails, WeRSS can alert administrators through multiple channels:

- **DingTalk** (钉钉) — supports Markdown-formatted webhook messages
- **WeChat Work** (企业微信) — corporate messaging platform integration
- **Feishu** (飞书 / Lark) — webhook with customizable card templates
- **Bark** — iOS push notification service
- **Custom Webhook** — generic HTTP endpoint for custom integrations

The notification system is event-driven, triggered by scheduled job results, authorization expiration, and system health checks.

Sources: [core/notice/](core/notice/#L1-L30), [jobs/notice.py](jobs/notice.py#L1-L30)

### Export System

Articles can be exported in multiple formats for archiving or offline reading:

- **Markdown** (.md) — clean text with preserved structure
- **DOCX** (.docx) — Microsoft Word compatible documents
- **PDF** (.pdf) — portable document format with layout preservation (requires additional dependencies)
- **JSON** (.json) — structured data for programmatic consumption

Export directories and enabled formats are configured in `config.yaml` under the `export` section.

Sources: [apis/export.py](apis/export.py#L1-L30)

## Project Structure

```
we-mp-rss/
├── main.py                  # Application entry point (UVicorn server)
├── web.py                   # FastAPI app initialization, router registration
├── config.yaml              # YAML configuration with env var injection
├── core/                    # Backend core services
│   ├── config.py            # Configuration loader (YAML + env vars)
│   ├── database.py / db.py  # SQLAlchemy session management
│   ├── rss.py               # Multi-format RSS/Atom/JSON generator
│   ├── content_format.py    # Article content formatting
│   ├── lax/                 # LAX template parser (custom templates)
│   ├── notice/              # Notification channel adapters
│   ├── models/              # SQLAlchemy ORM models
│   ├── recommend/           # Content recommendation engine
│   ├── queue/               # Redis-backed task queue
│   ├── cache.py             # Multi-backend cache abstraction
│   └── redis_client.py      # Redis connection manager
├── driver/                  # Content extraction drivers
│   ├── wxarticle.py         # WeChat article fetcher
│   ├── playwright_driver.py # Playwright browser automation
│   └── wx_api.py            # WeChat API client
├── apis/                    # REST API route modules
│   ├── auth.py / user.py    # Authentication endpoints
│   ├── article.py / mps.py  # Article & account management
│   ├── rss.py               # RSS feed generation endpoints
│   ├── cascade.py           # Cascade node communication
│   └── ...                  # 20+ endpoint modules
├── jobs/                    # Scheduled job definitions
│   ├── article.py           # Content collection jobs
│   ├── cascade_sync.py      # Cascade sync service
│   ├── cascade_task_dispatcher.py  # Task orchestration
│   └── notice.py            # Notification dispatch
├── web_ui/                  # Vue 3 frontend application
│   ├── src/
│   │   ├── views/           # Page components
│   │   ├── components/      # Reusable UI components
│   │   ├── api/             # API client modules
│   │   ├── router/          # Vue Router configuration
│   │   └── types/           # TypeScript type definitions
│   └── vite.config.ts       # Vite build configuration
├── tools/                   # Maintenance and utility scripts
├── adapters/                # External content adapters (Bilibili, Zhihu)
├── data/                    # Runtime data (database, cache, exports)
└── Dockerfile               # Docker build with multi-stage optimization
```

## Configuration Model

Configuration is managed through a **single `config.yaml` file with environment variable injection**. The configuration system supports:

- **Nested key access**: Dot-notation access (e.g., `rss.page_size`, `gather.content_mode`)
- **Environment variable override**: `${VAR_NAME:-default_value}` syntax in YAML values
- **Runtime modification**: Config can be updated through REST API and persisted
- **Encryption support**: Optional file-level encryption with configurable key

The configuration file encompasses 40+ configuration keys across categories including server settings, database connections, RSS output formatting, article collection behavior, caching, notifications, security, proxy settings, and cascade system parameters.

Sources: [core/config.py](core/config.py#L1-L80), [config.example.yaml](config.example.yaml#L1-L150)

## Deployment Options

WeRSS supports multiple deployment strategies:

| Method | Command | Use Case |
|--------|---------|---------|
| **Docker (recommended)** | `docker run -d -p 8001:8001 -v ./data:/app/data ghcr.io/rachelos/we-mp-rss:latest` | Production deployment, 30-second setup |
| **Source installation** | Clone repo → install deps → `python main.py -job True -init True` | Development, customization |
| **Docker Compose** | Via `pro/docker-compose.yaml` | Orchestrated deployment with Redis |

The Docker image is built on a custom `base-full` image containing system dependencies (Playwright browser binaries, system libraries) and is approximately 1.6GB. Data persistence is achieved through volume mounting of the `./data` directory.

Sources: [ReadMe.md](ReadMe.md#L15-L40), [Dockerfile](Dockerfile#L1-L20)

## Integration Ecosystem

WeRSS integrates with the broader RSS ecosystem through its standard-compliant feed generation:

| Integration | Method | Details |
|------------|--------|---------|
| **Folo (Follow.app)** | RSS/Atom feed URL | Compatible with the modern RSS reader ecosystem |
| **Fever API** | Custom endpoint | Integration with self-hosted RSS readers |
| **WebHook** | HTTP POST | Send article content to external services on new publication |
| **API Clients** | REST API + AK/SK auth | Programmatic access for custom integrations |
| **Standard RSS Readers** | RSS 2.0 / Atom | Any reader supporting standard feed formats |

Sources: [ReadMe.md](ReadMe.md#L30-L50)

## Suggested Reading Progression

This overview has introduced the system at a conceptual level. To deepen your understanding, the following pages follow a logical progression from setup to advanced features:

1. **[Quick Start: One-Line Docker Deployment](2-quick-start-one-line-docker-deployment)** — Get the service running in under 2 minutes
2. **[System Architecture: FastAPI Backend + Vue 3 Frontend](6-system-architecture-fastapi-backend-vue-3-frontend)** — Deep dive into the component interaction patterns
3. **[Configuration Management: YAML with Environment Variable Injection](7-configuration-management-yaml-with-environment-variable-injection)** — Master the flexible configuration system
4. **[Database Layer: SQLAlchemy ORM with Multi-Database Support](8-database-layer-sqlalchemy-orm-with-multi-database-support)** — Understand data persistence and models
5. **[Driver System: Web & API Content Extraction Strategies](10-driver-system-web-and-api-content-extraction-strategies)** — How content is actually collected from WeChat
6. **[RSS Feed Generation: Format-Agnostic Caching & Rendering](13-rss-feed-generation-format-agnostic-caching-and-rendering)** — The output pipeline from article to RSS

For advanced operators, explore the **[Cascade System](15-cascade-system-parent-child-node-architecture-for-distributed-collection)** for distributed deployment, or the **[Recommendation Engine](21-recommendation-engine-multi-factor-content-scoring-and-ranking)** for intelligent content ranking.