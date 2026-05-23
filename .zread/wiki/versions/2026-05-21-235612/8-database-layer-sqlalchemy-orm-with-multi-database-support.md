The database layer forms the persistence backbone of the WeRSS system, built on SQLAlchemy ORM with explicit design for **multi-database portability** across SQLite, MySQL, and PostgreSQL. Beyond a simple ORM wrapper, this layer addresses three architectural challenges: database-agnostic type mapping, thread-safe session management with auto-reconnection, and a split model registry that isolates the main application models from the recommendation module models.

## Architecture Overview

The database layer is organized into four concentric tiers, each with distinct responsibilities:

```mermaid
graph TB
    subgraph "Application Layer"
        API[API Routes]
        JOB[Scheduled Jobs]
        CASCADE[Cascade Tasks]
    end

    subgraph "Session Management"
        DB[Db Singleton]
        SESSION[Thread-Scoped Sessions]
        RECONNECT[Auto-Reconnect Logic]
    end

    subgraph "ORM Models"
        MAIN_MODELS["Main Models<br/>(core/models/*)"]
        RECOMMEND_MODELS["Recommend Models<br/>(core/recommend/models.py)"]
    end

    subgraph "Database Engine"
        ENGINE[SQLAlchemy Engine]
        POOL[Connection Pool<br/>pool_size=2, max_overflow=20]
        TYPE_MAP[Type Mapping Layer<br/>MEDIUMTEXT→Text, etc.]
    end

    subgraph "Physical Storage"
        SQLITE[SQLite]
        MYSQL[MySQL]
        PG[PostgreSQL]
    end

    API --> DB
    JOB --> DB
    CASCADE --> DB
    DB --> SESSION
    SESSION --> MAIN_MODELS
    SESSION --> RECOMMEND_MODELS
    MAIN_MODELS --> ENGINE
    RECOMMEND_MODELS --> ENGINE
    ENGINE --> POOL
    ENGINE --> TYPE_MAP
    TYPE_MAP --> SQLITE
    TYPE_MAP --> MYSQL
    TYPE_MAP --> PG
```

The singleton `Db` instance (global `DB`) in `core/db.py` manages the lifecycle. API routes and job workers obtain sessions through `DB.get_session()`, which provides thread-safe, auto-reconnecting session objects. The `core/database.py` module exposes a convenience `get_db()` function as a FastAPI dependency entry point. Sources: [core/db.py](core/db.py#L1-L308), [core/database.py](core/database.py#L1-L3)

## Configuration & Connection Setup

### Database URL Resolution

The database connection string is configured through a single YAML key with environment variable injection:

```yaml
# config.yaml
db: ${DB:-sqlite:///data/db.db}
```

The `Config.get()` method resolves `${DB:-sqlite:///data/db.db}` from the environment, defaulting to SQLite at `./data/db.db` when unset. This mechanism supports:
- **SQLite**: `sqlite:///data/db.db` — zero-configuration, ideal for single-node deployments
- **MySQL**: `mysql+pymysql://<user>:<password>@<host>/we-rss?charset=utf8mb4`
- **PostgreSQL**: `postgresql://<user>:<password>@<host>/<database>`

Sources: [config.example.yaml](config.example.yaml#L19-L20), [core/config.py](core/config.py#L83-L118)

### Engine Initialization with Connection Pooling

The `Db.init()` method constructs the SQLAlchemy engine with carefully tuned pooling parameters:

```python
self.engine = create_engine(con_str,
    pool_size=2,          # Minimum idle connections
    max_overflow=20,      # Maximum overflow connections
    pool_timeout=30,      # Connection acquisition timeout (seconds)
    pool_recycle=60,      # Connection recycle time (seconds)
    isolation_level="AUTOCOMMIT",
    connect_args=connect_args
)
```

Key design decisions in this configuration:
- **Small `pool_size=2`** keeps resource usage minimal for the typical single-user deployment profile
- **Generous `max_overflow=20`** handles burst scenarios (e.g., bulk article imports) without permanent allocation
- **`pool_recycle=60`** prevents stale connections from accumulating, particularly important for MySQL's `wait_timeout` default of 8 hours
- **`isolation_level="AUTOCOMMIT"`** avoids implicit transaction blocks in SQLite, where `BEGIN`/`COMMIT` overhead is nontrivial

For SQLite specifically, `connect_args={"check_same_thread": False}` disables the threading guard, and a `text_factory` listener replaces invalid UTF-8 byte sequences with the Unicode replacement character `�` to handle encoding-inconsistent data from WeChat sources.

Sources: [core/db.py](core/db.py#L26-L72)

## Thread-Safe Session Management

### The Global Singleton Pattern

The `DB = Db(User_In_Thread=True)` singleton initialized at module load time serves as the sole session provider for the entire application:

```python
# core/db.py
DB = Db(User_In_Thread=True)
DB.init(cfg.get("db"))
```

The `User_In_Thread=True` flag activates `scoped_session` wrapping, which uses Python's `threading.local()` to maintain distinct session objects per thread. This is essential for multi-threaded environments where the main server (with `threads: 1-4` in config) and APScheduler job workers may simultaneously request sessions.

Sources: [core/db.py](core/db.py#L252-L268), [core/db.py](core/db.py#L300-L308)

### Session Acquisition with Health Checks

`get_session()` implements a robust three-stage health verification before returning a session:

| Stage | Check | Recovery Action |
|-------|-------|----------------|
| 1 | `self.Session` is `None` | Create new `scoped_session` factory instance |
| 2 | `session.is_active` is `False` (closed) | Reinitialize factory, create new session |
| 3 | Connection liveness probe via `session.query(User.id).count()` | Reinitialize engine + factory, create new session |

This is not merely defensive — it handles real-world scenarios such as database service restarts, network timeouts in containerized environments, and SQLite file locking after unexpected process termination. The liveness probe using `User.id` is deliberately minimal (a single integer column query) to avoid overhead while still confirming TCP-level connectivity.

Sources: [core/db.py](core/db.py#L252-L288)

## Base Model & Database-Aware Type Mapping

### Declarative Base with Conditional Imports

The shared base class in `core/models/base.py` is created via `declarative_base()`, but the critical design choice happens at import time:

```python
if cfg.get("db","mysql").startswith("mysql"):
    from sqlalchemy.dialects.mysql import MEDIUMTEXT as Text
else:
    from sqlalchemy import Text
```

This conditional import aliases `MEDIUMTEXT` (MySQL's 16MB text type) as `Text` when using MySQL, while falling back to standard `Text` for SQLite and PostgreSQL. Without this, models using `MEDIUMTEXT` would fail on SQLite where the type is unrecognized.

The `DataStatus` class provides integer constants (`ACTIVE=1`, `PENDING=3`, `FETCHING=6`, etc.) shared across all models for status field consistency.

Sources: [core/models/base.py](core/models/base.py#L1-L21)

### Column Schema Evolution Strategy

Rather than using Alembic (the conventional SQLAlchemy migration tool), the system employs a lightweight, imperative schema evolution approach in `ensure_article_columns()`:

```python
def ensure_article_columns(self):
    inspector = inspect(self.engine)
    columns = {column["name"] for column in inspector.get_columns("articles")}
    alter_statements = []
    if "is_favorite" not in columns:
        alter_statements.append("ALTER TABLE articles ADD COLUMN is_favorite INTEGER DEFAULT 0")
    with self.engine.begin() as conn:
        for stmt in alter_statements:
            conn.execute(text(stmt))
```

This pattern — inspect current columns, diff against expected columns, apply only missing columns — avoids full migration framework overhead while remaining safe for incremental upgrades. A formal migration script in `migrations/add_headers_cookies_fields.py` demonstrates the same technique for the `message_tasks` table.

Sources: [core/db.py](core/db.py#L76-L97), [migrations/add_headers_cookies_fields.py](migrations/add_headers_cookies_fields.py#L1-L58)

## Model Registry: 12 Main Models + 6 Recommend Models

### Main Application Models

The `core/models/__init__.py` file serves as the aggregation point, importing all model classes to ensure they are registered with the `Base.metadata` for table creation:

| Model | Table | Primary Key | Core Purpose |
|-------|-------|-------------|--------------|
| `Article` | `articles` | `id` (String, composite: `{mp_id}-{aid}`) | WeChat article content with HTML, metadata, status |
| `Feed` | `feeds` | `id` (String) | Official account subscription sources |
| `User` | `users` | `id` (String) | Authentication, roles, profile |
| `AccessKey` | `access_keys` | `id` (String) | AK/SK API authentication with expiry |
| `MessageTask` | `message_tasks` | `id` (String) | Scheduled notification tasks with cron |
| `MessageTaskLog` | `message_tasks_logs` | `id` (String) | Execution logs for notification tasks |
| `CascadeNode` | `cascade_nodes` | `id` (String) | Distributed node registration (parent/child) |
| `CascadeTaskAllocation` | `cascade_task_allocations` | `id` (String) | Task-to-node assignment with mutex |
| `CascadeSyncLog` | `cascade_sync_logs` | `id` (String) | Sync operation audit trail |
| `FilterRule` | `filter_rules` | `id` (Integer, autoincrement) | Per-source HTML sanitization rules |
| `Tags` | `tags` | `id` (String) | Article categorization with notification targets |
| `ConfigManagement` | `config_management` | `config_key` (String) | Key-value config persistence (YAML bridge) |

Sources: [core/models/__init__.py](core/models/__init__.py#L1-L20)

### The Article Model — Central Entity

The `Article` model deserves focused attention as the most schema-rich entity. It extends `ArticleBase` which defines 22 columns for metadata, while `Article` itself adds `content` and `content_html` as separate `Text` fields. The separation enables selective loading — the API layer can query metadata without pulling megabytes of HTML content.

The composite ID strategy `id = f"{mp_id}-{aid}"` with `MP_WXS_` prefix stripping creates globally unique article identifiers across all sources. The `to_dict()` serialization includes ISO-formatted datetime conversion, making the model directly usable for API JSON responses without a separate schema layer.

Sources: [core/models/article.py](core/models/article.py#L1-L78)

### Isolated Recommend Module Models

The recommendation engine uses a **separate `declarative_base()`** in `core/recommend/models.py`, creating an independent model registry:

```python
# core/recommend/models.py
Base = declarative_base()  # Separate from core.models.base.Base
```

This architectural decision prevents coupling between the main application domain and the recommendation domain. The six recommend tables (`recommend_sources`, `recommend_contents`, `recommend_interactions`, `recommend_preferences`, `recommend_knowledge`, `recommend_source_presets`) are created via `create_recommend_tables(engine)` which accepts the same engine but uses its own metadata. The relationship between `RecommendContent` and `RecommendSource` uses SQLAlchemy's `relationship()` with `cascade="all, delete-orphan"`, enabling cascading deletes within the recommend domain without affecting the main `articles` table.

Sources: [core/recommend/models.py](core/recommend/models.py#L1-L154), [core/recommend/__init__.py](core/recommend/__init__.py#L1-L15)

## Database Synchronizer — Cross-Database Portability

The `DatabaseSynchronizer` class in `data_sync.py` addresses the practical challenge of running the same model definitions across three database engines. Its core mechanism is **dynamic type remapping**:

| Source Type | SQLite Mapping | PostgreSQL Mapping |
|-------------|---------------|-------------------|
| `MEDIUMTEXT` | `Text` | `Text` |
| `LONGTEXT` | `Text` (via fallback) | `Text` |
| `TINYINT` | `Integer` (via fallback) | `SmallInteger` |

The synchronizer also provides schema migration capabilities. A concrete example is the `cascade_task_allocations` migration, where `node_id` was changed from `NOT NULL` to nullable. Since SQLite lacks `ALTER COLUMN`, the synchronizer performs a table rebuild — creating `_new` table, copying data with `INSERT INTO ... SELECT`, then atomic rename.

Sources: [data_sync.py](data_sync.py#L1-L150)

## Data Flow Patterns

### Write Path: Article Insertion with Deduplication

The article insertion flow in `Db.add_article()` demonstrates the complete write path:

```mermaid
flowchart LR
    A[Incoming Article Data] --> B{Article ID Present?}
    B -- Yes --> C["Compose ID: {mp_id}-{aid}"]
    B -- No --> D[Keep Original ID]
    C --> E[Check Duplicate<br/>by URL or ID]
    D --> E
    E --> F{Exists?}
    F -- Yes, Identical --> G[Skip (return False)]
    F -- Yes, Different --> H[Session.merge() Update]
    F -- No --> I[Sanitize UTF-8<br/>Fix HTML Content]
    H --> J[Commit]
    I --> J
    J --> K[return True]
```

Key steps:
1. **ID composition**: `f"{mp_id}-{aid}"` with `MP_WXS_` prefix removal ensures cross-source uniqueness
2. **Duplicate detection**: Query by `(url OR id)` with comparison of `status`, `publish_time`, `description`, `title` — only updates when meaningful changes exist
3. **UTF-8 sanitization**: `sanitize_utf8()` from `tools/fix.py` removes encoding artifacts from WeChat's data pipeline
4. **HTML fix**: `fix_html()` from `tools/fix.py` normalizes malformed HTML before storage

Sources: [core/db.py](core/db.py#L113-L184)

### Config Persistence: YAML ↔ Database Bridge

The `ConfigManager` in `core/yaml_db/store_config.py` implements bidirectional synchronization between the YAML configuration file and the `config_management` database table. The hierarchical YAML structure (e.g., `cache.views.ttl`) is flattened into dot-separated keys for database storage, then reconstructed via `_convert_to_nested_dict()` on read. Security-sensitive values listed in `safe.hide_config` (default: `db,secret,token,notice.*`) are masked as `***` when serialized for the frontend.

Sources: [core/yaml_db/store_config.py](core/yaml_db/store_config.py#L1-L213)

## Concurrency & Error Handling

### Thread Safety via Scoped Sessions

The `scoped_session` pattern used by the `Db` singleton ensures thread-local session isolation:

```python
self.Session = scoped_session(self.session_factory)
```

Each thread gets its own session instance, preventing the common pitfall of sharing session state across concurrent request handlers or job workers. The `session_dependency()` generator follows FastAPI's dependency injection protocol:

```python
def session_dependency(self):
    session = self.get_session()
    try:
        yield session
    finally:
        session.remove()
```

Sources: [core/db.py](core/db.py#L297-L303)

### Transaction Rollback on Constraint Violations

The article insertion handler implements explicit rollback logic:

```python
except Exception as e:
    session.rollback()
    if "UNIQUE" in str(e) or "Duplicate entry" in str(e):
        print_warning(f"Article already exists: {art.id}")
    else:
        print_error(f"Failed to add article: {e}")
    return False
```

This distinguishes between expected constraint violations (duplicate articles from concurrent fetches, treated as warnings) and genuine failures (logged as errors), ensuring the session remains in a usable state after any exception.

Sources: [core/db.py](core/db.py#L169-L184)

## Migration & Maintenance Tooling

### Schema Migration Workflow

The project uses a pragmatic, incremental migration approach rather than Alembic:

1. **On startup**: `Db.init()` calls `ensure_article_columns()` for the `articles` table
2. **On `init_sys.py` execution**: `DB.create_tables()` creates all tables via `Base.metadata.create_all()` (idempotent — `CREATE TABLE IF NOT EXISTS`)
3. **Drift correction**: `DatabaseSynchronizer.sync()` detects and applies schema differences

Sources: [init_sys.py](init_sys.py#L1-L46)

### Database Repair Utility

The `fix_db_now.py` script provides a SQLite-specific recovery workflow: integrity check → backup → `.dump` export or row-by-row extraction → verification → atomic replacement. This is essential for resilient operation given SQLite's susceptibility to corruption from abrupt power loss or filesystem errors in Docker environments.

Sources: [fix_db_now.py](fix_db_now.py#L1-L138)

## Summary

The database layer's architecture reflects three deliberate trade-offs:

1. **Simplicity over framework completeness**: No Alembic, no complex migration pipelines — schema evolution is handled imperatively, which is sufficient for the project's scale and avoids dependency bloat

2. **Portability over optimization**: Type mapping layers and conditional imports accept slight performance overhead in exchange for running unchanged across SQLite (dev/small deployments), MySQL (production), and PostgreSQL (enterprise)

3. **Robustness over strictness**: Auto-reconnect, encoding fixing, and duplicate-tolerant insertion acknowledge that data from third-party sources (WeChat) and containerized environments will contain edge cases that strict SQL enforcement would reject

For understanding how the database integrates with the wider system, see [REST API Layer: Router Structure & Endpoint Design](18-rest-api-layer-router-structure-and-endpoint-design) for session usage patterns, and [Configuration Management: YAML with Environment Variable Injection](7-configuration-management-yaml-with-environment-variable-injection) for the config-to-database bridge.