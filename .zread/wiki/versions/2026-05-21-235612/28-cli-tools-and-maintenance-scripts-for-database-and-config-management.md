The Shiji codebase includes a comprehensive set of CLI tools and maintenance scripts designed for database repair, configuration synchronization, content export, network diagnostics, and system validation. These utilities operate outside the main application loop, providing operators with surgical control over the system's internal state. This page catalogs all such tools, organized by functional domain, with precise invocation patterns and architectural intent.

---

## Database Maintenance & Repair Utilities

The most critical class of maintenance scripts addresses **SQLite database corruption and data integrity**. The codebase uses SQLite as its primary storage backend, and three layered tools exist for damage recovery.

### SQLite Database Repair (`tools/fix_db.py`)

This is the comprehensive repair tool, designed for corrupted `.db` files. It performs a four-step recovery: integrity check via `PRAGMA integrity_check`, backup creation with timestamped filenames, data extraction using `sqlite3 .dump` or programmatic table-by-table export, and finally validation of the recovered database before replacing the original. The tool handles table creation SQL, row data transfer, and index recreation separately, logging each table's recovery status.

Sources: [tools/fix_db.py](tools/fix_db.py#L1-L121)

### Quick Fix (`fix_db_now.py`)

A streamlined version of the repair tool, hardcoded to operate on `data/db.db`. It attempts `sqlite3 .dump` first (requiring the system `sqlite3` binary), then falls back to Python-driven export if the CLI tool fails. This script is designed for rapid recovery scenarios where the operator needs immediate database access restored.

Sources: [fix_db_now.py](fix_db_now.py#L1-L138)

### UTF-8 Encoding Repair (`tools/fix_db_encoding.py`)

Targets a specific corruption pattern: illegal UTF-8 byte sequences in `articles.content` and `articles.content_html` columns. It iterates every row, applies `sanitize_utf8()` from `tools/fix.py` (which encodes to UTF-8 with error ignoring, then decodes back), and updates only rows where content changes. This script runs as `python -m tools.fix_db_encoding` and is safe for production use — it never deletes data.

Sources: [tools/fix_db_encoding.py](tools/fix_db_encoding.py#L1-L52), [tools/fix.py](tools/fix.py#L5-L15)

### Duplicate Article Cleanup (`tools/clean.py`)

Detects and removes articles sharing identical `(title, mp_id)` combinations. The query uses `GROUP BY` and `HAVING COUNT > 1` to identify duplicates, then iterates the resultset keeping the first occurrence and deleting subsequent matches. The script can be invoked directly via `python tool.py`, which delegates to `tools.clean.clean_duplicate_articles()`.

Sources: [tools/clean.py](tools/clean.py#L1-L51), [tool.py](tool.py#L1-L4)

### Database Model Synchronization (`data_sync.py`)

The `DatabaseSynchronizer` class handles cross-database schema migration. It dynamically loads all model classes from `core/models/`, maps database-specific types (e.g., `MEDIUMTEXT` → `Text` for SQLite, `TINYINT` → `SmallInteger` for PostgreSQL), and performs schema migrations including column nullability changes (e.g., `cascade_task_allocations.node_id` from `NOT NULL` to nullable) and type widening (e.g., `articles.updated_at_millis` from `INT` to `BIGINT`). This tool is invoked during `init_sys.py` initialization.

Sources: [data_sync.py](data_sync.py#L1-L352), [init_sys.py](init_sys.py#L1-L46)

---

## Configuration Management Tools

### YAML ↔ Database Config Sync (`core/yaml_db/store_config.py`)

The `ConfigManager` class bridges the gap between static YAML configuration and the `ConfigManagement` database table. It supports three operations: `store_config_to_db()` writes all current `config.yaml` values into the database as key-value pairs (with nested keys flattened to dot notation like `cascade.enabled`); `generate_config_from_db()` reverses the process, reconstructing a valid YAML file from database entries; and `store_config_to_list()` produces a list of `ConfigManagement` objects for API consumption (with sensitive keys masked to `***`). The value type converter automatically parses strings to `int`, `float`, `bool`, or `None` as appropriate.

Sources: [core/yaml_db/store_config.py](core/yaml_db/store_config.py#L1-L213)

### Cascade Configuration Diagnostics (`diagnose_config.py`)

A read-only diagnostic script that prints the raw cascade configuration values from `cfg.get("cascade", {})`, checks `parent_api_url` for protocol prefix correctness, and lists relevant environment variables (`CASCADE_ENABLED`, `CASCADE_NODE_TYPE`, etc.). It identifies common configuration errors such as wrapped quotes in URL values or missing `http://` prefixes.

Sources: [diagnose_config.py](diagnose_config.py#L1-L80)

---

## Cascade System Credential & Health Verification

Three scripts form a credential verification chain for the distributed cascade node system:

| Script | Purpose | Key Check |
|---|---|---|
| `check_cascade_creds.py` | Inspects all nodes in database | Lists AK/SK hash, prints config SK hash for manual comparison |
| `verify_cascade_creds.py` | Full credential validation | Matches config AK/SK against database records, returns exit code 0/1 |
| `quick_check_parent.py` | Network-level parent status | Tests port 8001, suggests `curl` commands for API endpoint testing |

The `verify_cascade_creds.py` script is particularly important — it computes `hashlib.sha256()` of the configured secret key and compares it with every child node's stored hash, providing a definitive pass/fail result with actionable remediation steps.

Sources: [check_cascade_creds.py](check_cascade_creds.py#L1-L42), [verify_cascade_creds.py](verify_cascade_creds.py#L1-L84), [quick_check_parent.py](quick_check_parent.py#L1-L147)

### Import Integrity Check (`verify_imports.py`)

Validates that all cascade system modules can be imported without errors. It tests core modules (`CascadeManager`, `CascadeNode`), job dispatchers (`CascadeTaskDispatcher`), API routers, and sync services (`CascadeSyncService`), reporting each as pass/fail with a summary at the end.

Sources: [verify_imports.py](verify_imports.py#L1-L112)

---

## GitHub Update & Version Management

### GitHub Updater Library (`tools/github_updater.py`)

The `GitHubUpdater` class encapsulates all Git operations: `check_git_status()` reports branch, remote URL, ahead/behind counts, and uncommitted changes; `update_from_github()` performs fetch, checks for new commits, optionally creates timestamped backups, and executes `git pull`. It detects the Git executable across Windows, Linux, and macOS paths, with configurable timeouts for long-running operations.

Sources: [tools/github_updater.py](tools/github_updater.py#L1-L318)

### CLI Wrapper (`github_update.py`)

Provides command-line access to the updater with subcommands:

```bash
python github_update.py --status                # Check repository state
python github_update.py --update --branch main  # Pull latest code
python github_update.py --history --limit 20    # View recent commits
python github_update.py --rollback <hash>       # Revert to specific commit
python github_update.py --branches              # List local & remote branches
python github_update.py --json                  # Machine-readable JSON output
```

All commands support `--json` flag for programmatic consumption.

Sources: [github_update.py](github_update.py#L1-L204)

---

## Content Export & Format Conversion Pipeline

The export system converts stored article content across multiple output formats. It is orchestrated by a unified function and implemented by three specialized converters.

```mermaid
flowchart LR
    A[Article DB] --> B[format_content<br/>Markdown Conversion]
    B --> C{Export Format}
    C --> D[MarkdownToHtmlConverter<br/>tools/mdtools/md2html.py]
    C --> E[MarkdownToWordConverter<br/>tools/mdtools/md2doc.py]
    C --> F[Raw JSON/CSV]
    E --> G[python-docx Document]
    G --> H[.docx File]
    G --> I[doc2pdf.dpdf<br/>doc2pdf/dpdf.py]
    I --> J[.pdf File]
    D --> K[.html File]
    F --> L[.json / .csv]
```

### Orchestrator (`tools/mdtools/export.py`)

`export_md_to_doc()` is the primary entry point. It accepts `mp_id`, `doc_id`, pagination parameters (`page_size`, `page_count`), and boolean flags for each output format (`export_md`, `export_docx`, `export_json`, `export_csv`, `export_pdf`). The function iterates articles, delegates each to `process_single_article()`, and optionally packages all output files into a ZIP archive. CSV export writes a structured metadata file with title, URL, and publish time.

Sources: [tools/mdtools/export.py](tools/mdtools/export.py#L1-L231)

### Markdown → Word (`tools/mdtools/md2doc.py`)

The `MarkdownToWordConverter` renders Markdown into `python-docx` `Document` objects. It supports headers H1–H6 with configurable font sizes and colors, code blocks (Consolas font with gray background), tables (using "Table Grid" style), ordered/unordered lists, blockquotes, hyperlinks, and embedded images (with download delay randomization to avoid rate limiting). Configuration includes `remove_links`, `remove_images`, and `download_delay_min`/`max` settings.

Sources: [tools/mdtools/md2doc.py](tools/mdtools/md2doc.py#L1-L839)

### Markdown → HTML (`tools/mdtools/md2html.py`)

The `MarkdownToHtmlConverter` extends the standard Python `markdown` library with 12 extensions (extra, codehilite, toc, tables, fenced_code, footnotes, attr_list, def_list, abbr, md_in_html). Post-processing via BeautifulSoup adds CSS classes, processes code blocks, and optionally strips images or unwraps links. The `convert_with_metadata()` variant returns TOC tokens, word count, and front matter metadata alongside the HTML.

Sources: [tools/mdtools/md2html.py](tools/mdtools/md2html.py#L1-L554)

### HTML Cleaning Utility (`tools/htmltools.py`)

The `HtmlTools` class provides granular HTML sanitization via `clean_html()`, supporting removal by: element IDs, CSS classes, arbitrary attributes (with exact or fuzzy value matching), XPath selectors, regular expression patterns, and common HTML elements (scripts, styles, comments). The `remove_elements_by_attributes()` method uses BeautifulSoup's `find_all(attrs={...})` for precise element targeting.

Sources: [tools/htmltools.py](tools/htmltools.py#L1-L393)

---

## Network & Proxy Tools

### MITM Proxy Implementation (`tools/proxy.py`)

A full man-in-the-middle proxy based on the BaseProxy project (credit: qiyeboy). It supports HTTP/HTTPS interception with SSL certificate generation via OpenSSL (`CAAuth` class). The `ProxyHandle` class provides `filter_url_lst` for selective interception — only URLs containing specified patterns are intercepted; others pass through transparently. The implementation includes `Request` and `Response` wrapper classes with header manipulation, body modification, and `Transfer-Encoding: chunked` normalization.

Sources: [tools/proxy.py](tools/proxy.py#L1-L645)

### Free Proxy Fetcher (`tools/fetch_proxy.py`)

Scrapes proxy IPs from the qiyun proxy website (`https://www.qiyunip.com/freeProxy/{page}.html`), then validates them in two stages: TCP socket connectivity test (`connect_ex` with timeout), followed by HTTP request validation through `http://ip.sb` or `http://httpbin.org/ip`. Concurrent validation uses `ThreadPoolExecutor` with configurable worker count. Valid proxies are sorted by response time.

Sources: [tools/fetch_proxy.py](tools/fetch_proxy.py#L1-L278)

### Deno Deploy Proxy (`tools/deno_proxy.ts`)

A TypeScript edge proxy for Deno Deploy, designed to forward requests to WeChat domains (`mp.weixin.qq.com`, `mmbiz.qpic.cn`, etc.). It handles CORS preflight, forwards select headers (User-Agent, Cookie, Authorization), and sets cache headers for image responses. Domain whitelisting prevents abuse.

Sources: [tools/deno_proxy.ts](tools/deno_proxy.ts#L1-L167)

### DNS Resolution Checker (`dns.py`)

Batch DNS query tool supporting A, AAAA, CNAME, MX, TXT, NS, and SOA record types. Features include: concurrent queries via `ThreadPoolExecutor`, custom DNS server specification, file-based domain list input, and JSON/tabular output format selection. Falls back to `socket.getaddrinfo()` when `dnspython` is unavailable.

Sources: [dns.py](dns.py#L1-L564)

---

## Utility & Debug Scripts

### Lightweight Redis Server (`tools/redis_server.py`)

A pure-Python Redis-compatible server implementing the RESP protocol with 2,197 bytes of core logic. Supports 40+ commands across string operations (SET/GET/DEL/INCR), list operations (LPUSH/LPOP/LRANGE), hash operations (HSET/HGET/HGETALL), set operations (SADD/SMEMBERS), and server control (PING/AUTH/FLUSHDB). Includes LRU eviction when memory exceeds configurable limits, TTL-based expiration with millisecond precision, and threaded connection handling.

Sources: [tools/redis_server.py](tools/redis_server.py#L1-L1530)

### Browser Resource Monitor (`tools/browser_monitor.py`)

Detects browser process leaks — a known risk in Playwright-driven automation. It tracks `chrome`, `chromium`, `firefox`, `msedge`, and Playwright Node.js child processes under the current process tree. Usage: `python browser_monitor.py status` for snapshot, `python browser_monitor.py monitor 60 600` for continuous monitoring at 60s intervals over 10 minutes, and `python browser_monitor.py cleanup` for forced termination.

Sources: [tools/browser_monitor.py](tools/browser_monitor.py#L1-L191)

### Base64 Utilities (`tools/base64_tools.py`)

Provides `base64_encode()`, `base64_decode()`, URL-safe variants (`base64_url_safe_encode()`/`base64_url_safe_decode()`), and `image_to_base64()` which produces `data:image/[type];base64,...` strings for embedding images directly into HTML/CSS.

Sources: [tools/base64_tools.py](tools/base64_tools.py#L1-L306)

### WeChat Article Statistics (`tools/moinfo.py`)

Extracts read count, like count, and "in-reading" count from WeChat articles using the `mp/getappmsgext` API endpoint. Parses article URLs for `__biz`, `mid`, `idx`, and `sn` parameters, then posts to the API with session tokens sourced from Fiddler captures.

Sources: [tools/moinfo.py](tools/moinfo.py#L1-L91)

### Security Scanner (`atack.py`)

A minimal port scanner and vulnerability checker. It probes common ports (21, 22, 23, 80, 135, 139, 443, 445, 3389, 8080), identifies high-risk services (FTP anonymous login, Telnet plaintext, SMB worm susceptibility, RDP brute-force exposure), and generates actionable security advice.

Sources: [atack.py](atack.py#L1-L82)

### Template Parser Debugger (`debug_template_parser.py`)

A Jinja2-compatible template rendering test harness for the LAX template parser. It detects trailing comma issues in generated JSON — a common serialization bug when loops produce `[item, item,]` patterns.

Sources: [debug_template_parser.py](debug_template_parser.py#L1-L54)

### Article Pipeline Tester (`test_article.py`)

An interactive development tool for testing the article fetching pipeline in isolation. It provides individual test functions for: Web-based article extraction (`testWeb`), WeChat API login flow (`testWx_Api`), Markdown conversion (`testMarkDown`), DOCX export (`testMd2Doc`), token authentication (`testToken`), QR code login (`testLogin`), notification sending (`testNotice`), batch article sync (`test_fetch_articles_without_content`), Playwright screenshot capture (`test_screenshot`), and HTML sanitization (`text_fix`).

Sources: [test_article.py](test_article.py#L1-L165)

### Bilibili & Recommendation Scripts

`scripts/fetch_bilibili_dynamics.py` bridges the Bilibili ecosystem with the recommendation engine. It calls `bin/autocli bilibili following` to retrieve followed users, then iterates each user's dynamics, writing them to the `recommend_contents` table with URL-based deduplication. `scripts/query_liked.py` queries the `recommend_interactions` table for a given user's liked articles, supporting both plain text and JSON output.

Sources: [scripts/fetch_bilibili_dynamics.py](scripts/fetch_bilibili_dynamics.py#L1-L238), [scripts/query_liked.py](scripts/query_liked.py#L1-L132)

---

## Summary: Tool Selection Matrix

| Scenario | Recommended Tool | Invocation |
|---|---|---|
| Database won't open | `tools/fix_db.py` | `python tools/fix_db.py data/db.db` |
| Quick DB repair | `fix_db_now.py` | `python fix_db_now.py` |
| Corrupted UTF-8 text | `tools/fix_db_encoding.py` | `python -m tools.fix_db_encoding` |
| Duplicate articles | `tools/clean.py` | `python tool.py` |
| Cascade credentials | `verify_cascade_creds.py` | `python verify_cascade_creds.py` |
| Update from GitHub | `github_update.py` | `python github_update.py --update` |
| Export articles as DOCX | `tools/mdtools/export.py` | Import `export_md_to_doc()` |
| Test import integrity | `verify_imports.py` | `python verify_imports.py` |
| Check DNS records | `dns.py` | `python dns.py example.com -t A,MX` |
| Monitor browser leaks | `tools/browser_monitor.py` | `python browser_monitor.py monitor` |

Sources: [bin/autocli](bin/autocli) (binary), [tools/redis_server.py](tools/redis_server.py#L1-L1530), [tools/proxy.py](tools/proxy.py#L1-L645)

---

## Next Steps

- For deeper understanding of the cascade credential system, see [Cascade System: Parent-Child Node Architecture for Distributed Collection](15-cascade-system-parent-child-node-architecture-for-distributed-collection)
- To understand the database models these scripts operate on, see [Database Layer: SQLAlchemy ORM with Multi-Database Support](8-database-layer-sqlalchemy-orm-with-multi-database-support)
- For configuration file structure reference, see [Configuration Management: YAML with Environment Variable Injection](7-configuration-management-yaml-with-environment-variable-injection)