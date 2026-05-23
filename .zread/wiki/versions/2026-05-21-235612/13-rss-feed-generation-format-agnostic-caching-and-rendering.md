The RSS feed generation system transforms database articles into subscribable feeds across multiple output formats — RSS 2.0 XML, Atom XML, JSON — with a file-based two-tier cache to avoid redundant recomputation. It sits at the intersection of the article storage layer, the view layer, and the public API surface, serving as the primary distribution mechanism for collected content.

## Architectural Overview

The RSS system follows a **three-layer architecture** that separates concerns between data retrieval, format generation, and content transformation.

```mermaid
graph TD
    Client[Feed Reader / HTTP Client]
    API[FastAPI Router: apis/rss.py]
    RSS[RSS Core Engine: core/rss.py]
    Format[Content Format: core/content_format.py]
    DB[(Database: feeds + articles)]
    CacheRSS[File Cache: data/cache/rss/]
    CacheContent[File Cache: data/cache/content/]
    Config[Configuration: config.yaml rss.*]
    LAX[LAX Template Engine: core/lax/]
    
    Client -->|HTTP GET| API
    API -->|Query| DB
    API -->|Instantiate| RSS
    RSS -->|Read/Write| CacheRSS
    RSS -->|Read/Write| CacheContent
    RSS -->|Transform| Format
    RSS -->|Render Templates| LAX
    RSS -->|Read Settings| Config
    API -->|Response| Client
```

The data flow begins when a client requests a feed endpoint. The API layer queries the database, constructs a normalized article list, and delegates to the RSS core engine for format-specific rendering and caching.

Sources: [apis/rss.py](apis/rss.py#L1-L50), [core/rss.py](core/rss.py#L1-L50)

## Format Dispatch Engine: One Generator, Many Outputs

The `RSS.generate()` method acts as a **format-agnostic gateway** — it inspects the requested file extension and routes to the appropriate specialized generator. This design means the upstream caller never needs to know which format will be produced.

| File Extension | Generator Method | Output Format | MIME Type |
|---|---|---|---|
| `.rss`, `.xml` | `generate_rss()` | RSS 2.0 XML | `application/xml` |
| `.atom`, `.md`, `.txt` | `generate_atom()` | Atom XML  | `application/xml` |
| `.json`, `.jmd`  | `generate_json()` | JSON | `application/json` |
| Any (with `template` param) | `generate_by_template()` | Custom via LAX parser | Depends on template |

### RSS 2.0 Generation

The `generate_rss()` method constructs an `xml.etree.ElementTree` document following the RSS 2.0 specification. Key structural decisions include:

**Channel metadata** — title, link, description, language, generator identifier, and `lastBuildDate` (always expressed in CST/UTC+8 with RFC 822 formatting). An optional `<image>` element is added when `rss.add_cover` is enabled.

**Item construction** — each database entry becomes an `<item>` with id, title, description, guid, link, and pubDate. The `datetime_to_rfc822()` method normalizes datetime objects and ISO strings to the RFC 822 format that RSS readers expect (e.g., `Mon, 15 Jan 2024 14:30:00 +0800`). If a datetime has no timezone info, the method assumes CST (UTC+8) rather than leaving it naive.

**Full content extension** — when `rss.full_context` is `True`, the generator adds a `content:encoded` element from the `http://purl.org/rss/1.0/modules/content/` namespace. If `rss.cdata` is also enabled, the content is wrapped in `<![CDATA[...]]>` to preserve HTML markup. This creates a **toggleable full-text RSS feed** — readers can choose summary-only or full-article feeds depending on configuration.

Sources: [core/rss.py](core/rss.py#L100-L170), [core/rss.py](core/rss.py#L44-L70)

### Atom Generation

The `generate_atom()` method mirrors RSS 2.0 but conforms to the Atom syndication format (`http://www.w3.org/2005/Atom`). Each article becomes an `<entry>` element with standard Atom fields (id, title, link with href attribute, updated, summary, author). The same `full_context` and `add_cover` configs apply, giving operators consistent control across formats.

Sources: [core/rss.py](core/rss.py#L170-L250)

### JSON Generation

The `generate_json()` method serializes the article list into a structured JSON document with a `name`, `link`, `description`, `language`, `cover`, and `items` array. Each item includes the raw content processed through `format_content()`, which allows clients consuming JSON feeds to receive content in the format they specify.

Sources: [core/rss.py](core/rss.py#L250-L280)

### Template-Based Generation (LAX Integration)

The `generate_by_template()` method accepts a custom template string and delegates rendering to the LAX template parser engine (`core/lax/template_parser.py`). This opens an **extensibility path** — developers can define arbitrary output structures without modifying core code. The template receives the full `rss_list` context with article data, and the LAX engine handles variable interpolation, loops, and conditionals.

Sources: [core/rss.py](core/rss.py#L280-L290), [core/lax/template_parser.py](core/lax/template_parser.py#L1-L50)

## Two-Tier File Cache System

The RSS engine implements a **two-tier caching strategy** that separates feed-level caching from article content caching.

```mermaid
flowchart LR
    subgraph Tier1 [Feed Cache: data/cache/rss/]
        A[all_10_0.rss] --> B[all_10_0.xml]
        C[feed123_10_0.rss] --> D[feed123_10_0.json]
    end
    
    subgraph Tier2 [Content Cache: data/cache/content/]
        E[art001.json]
        F[art002.json]
        G[art003.json]
    end
    
    Request[Incoming Request] --> Lookup{Tier 1 Hit?}
    Lookup -->|Yes| Serve[Serve Cached Feed]
    Lookup -->|No| QueryDB[Query Database]
    QueryDB --> Build[Build Article List]
    Build --> CacheContent[Tier 2: Cache Each Article]
    CacheContent --> Generate[Generate & Cache Feed]
    Generate --> Serve
```

### Tier 1: Feed-Level Cache

When an RSS request arrives with a specific `feed_id`, `limit`, and `offset`, the `RSS` class constructs a cache filename following the pattern `{tag_id}_{feed_id}_{limit}_{offset}.{ext}`. On subsequent requests with the same parameters, the cached file is read directly — bypassing database queries and XML/JSON generation entirely.

The cache check includes a **path traversal protection** mechanism: after normalizing the constructed file path, the code verifies it still starts with the designated cache directory, preventing directory escape attacks.

Cache files are **never invalidated by TTL** — they persist until explicitly cleared via the `clear_cache(mp_id)` method. This method iterates the cache directory and removes files whose filenames contain the given `mp_id`, supporting selective invalidation when articles for a specific source are updated.

Sources: [core/rss.py](core/rss.py#L290-L342), [core/rss.py](core/rss.py#L15-L35)

### Tier 2: Per-Article Content Cache

Simultaneously with feed generation, each article's full content is serialized to `data/cache/content/{article_id}.json`. This cache enables the `/rss/content/{content_id}` API endpoint to serve standalone article pages without hitting the database. The content JSON includes the article HTML (with logo-prefixed image URLs), title, source name, and publish time.

This separation of concerns means that even when the feed-level cache is invalidated (e.g., after adding new articles), the content cache remains intact, and only the feed wrapper needs regeneration.

Sources: [apis/rss.py](apis/rss.py#L80-L120), [core/rss.py](core/rss.py#L35-L50)

## Content Format Transformation Pipeline

The `format_content()` function in `core/content_format.py` transforms raw article HTML into the format requested by the output endpoint. The `RSS.get_content_type()` method maps file extensions to format identifiers:

| Output Extension | Content Format | Transformation Applied |
|---|---|---|
| `.rss`, `.xml`, `.atom`, `.json` | `"html"` | Pass-through (no transformation) |
| `.md` | `"markdown"` | HTML → BeautifulSoup cleanup → `markdownify` conversion |
| `.txt` | `"text"` | HTML → BeautifulSoup → plain text extraction |

**HTML → Markdown conversion** strips style attributes, unwraps inline formatting tags (`<span>`, `<font>`), removes `data-*` attributes, normalizes `<p>` tag whitespace, then uses `markdownify` to produce ATX-heading style Markdown. This enables Markdown-native feed consumers (like static site generators) to consume the content directly.

**HTML → Text conversion** extracts clean plain text by removing all HTML tags and collapsing excessive whitespace.

In all cases, a **defensive null check** guards against `None` content: if an article has no content (pre-fetch or extraction failure), the formatter returns an empty string rather than raising.

Sources: [core/content_format.py](core/content_format.py#L1-L56), [core/rss.py](core/rss.py#L240-L260)

## Feed URL Routing & Query Capabilities

The `apis/rss.py` router exposes a family of endpoints that support distinct browsing patterns.

### Per-Source Feeds

`GET /feed/{feed_id}.{ext}` — generates a feed for a single WeChat Official Account, identified by its `feed_id` in the `feeds` table. The `Feed` model provides the channel metadata (name, cover, intro), and the `Article` table is filtered by `mp_id`.

### Aggregated "All" Feeds

`GET /rss` — combines all feeds into a single aggregated RSS page. This endpoint respects `rss.page_size` and `rss.max_items` constraints. The `clamp_rss_limit()` function enforces an upper bound that defaults to the configured `page_size`, preventing runaway feed sizes.

### Tag-Based Aggregated Feeds

`GET /feed/tag/{tag_id}.{ext}` — allows users to define custom groupings via the `Tags` model. Each tag stores a JSON array of feed IDs (`mps_id`), aggregated into a single feed with the tag's name and description as channel metadata. This enables **topic-based feed compilation** — e.g., a "Tech News" tag aggregating multiple tech-related WeChat accounts.

### Keyword Search Feeds

`GET /feed/search/{kw}/{feed_id}.{ext}` — applies SQL `LIKE` search against article titles and descriptions, producing a feed of matching articles. This transforms the RSS system into a **real-time search distribution** mechanism.

### Request Parameter Control

| Parameter | Type | Default | Description |
|---|---|---|---|
| `limit` | Query (1-100) | 10-50 (varies) | Max items per feed, clamped to `rss.max_items` |
| `offset` | Query (≥0) | 0 | Pagination offset |
| `ext` | Path | Required | Output format extension |
| `ctype` | Query (alias `ctype`) | None | Override content transformation format |
| `template` | Query | None | Custom LAX template for output |
| `is_update` | Query | `True` | When `False`, serve cached version if available |

Sources: [apis/rss.py](apis/rss.py#L150-L348), [core/models/feed.py](core/models/feed.py#L1-L20), [core/models/tags.py](core/models/tags.py#L1-L25)

## Configuration-Driven Behavior

All RSS rendering behaviors are controlled through the `rss.*` configuration namespace, with environment variable overrides supported:

| Config Key | Env Variable | Default | Effect |
|---|---|---|---|
| `rss.base_url` | `RSS_BASE_URL` | Request base URL | Domain prefix for feed links |
| `rss.local` | `RSS_LOCAL` | `False` | When `True`, link to local view pages instead of original article URLs |
| `rss.full_context` | `RSS_FULL_CONTENT` | `True` | Include full article HTML in feed (vs. summary-only) |
| `rss.add_cover` | `RSS_ADD_COVER` | `True` | Include `<enclosure>` and channel `<image>` elements |
| `rss.cdata` | `RSS_CDATA` | `False` | Wrap content in `<![CDATA[...]]>` blocks |
| `rss.page_size` | `RSS_PAGE_SIZE` | `30` | Default items per page; also serves as upper bound ceiling |
| `rss.title` | `RSS_TITLE` | — | Override title for aggregated "all" feeds |
| `rss.description` | `RSS_DESCRIPTION` | — | Override description for aggregated "all" feeds |
| `rss.cover` | `RSS_COVER` | Logo SVG | Override cover for aggregated "all" feeds |

When `rss.local` is `True`, article links point to `/views/article/{article.id}` rather than external WeChat URLs, creating a fully self-contained reading experience through the local web interface.

Sources: [config.example.yaml](config.example.yaml#L74-L88), [apis/rss.py](apis/rss.py#L160-L200)

## Cache Invalidation & Content Freshness

The `is_update` query parameter controls the cache refresh behavior. When `True` (the default), the system queries the database for fresh articles, regenerates the feed, and updates both cache tiers. When `False`, it returns the cached feed directly.

The `clear_cache(mp_id)` method in the `RSS` class supports **targeted invalidation** — it scans the RSS cache directory and removes files whose names contain the specified `mp_id`. This granularity is critical for the Cascade distributed system, where a child node may trigger selective cache invalidation for a single source without disrupting feeds for other accounts.

Additionally, the standalone cache management API (`apis/cache.py`) provides REST endpoints to clear all caches or caches matching a pattern prefix, supporting both manual and programmatic cache management.

Sources: [core/rss.py](core/rss.py#L300-L342), [apis/cache.py](apis/cache.py#L1-L51)

## Deeper Integration Points

The RSS feed system interconnects with several subsystems documented elsewhere:

- **Article Content Extraction**: Full-text feeds depend on the article content pipeline described in [Article Content Extraction: Dual-Mode (Web/API) Fetch Engine](12-article-content-extraction-dual-mode-web-api-fetch-engine) which populates the `content` and `content_html` fields used by the RSS generator.
- **View Cache System**: The ViewCache manages web UI caching separately; see [Cache System: View Cache, RSS Cache & Redis/Memory Backends](25-cache-system-view-cache-rss-cache-and-redis-memory-backends) for a comparison of caching layers.
- **LAX Template Engine**: Custom template rendering uses the parser detailed in [LAX Template Parser: Structured Extraction of WeChat Article Data](27-lax-template-parser-structured-extraction-of-wechat-article-data).
- **Database Layer**: The `Feed` and `Article` models that back all RSS queries are defined in [Database Layer: SQLAlchemy ORM with Multi-Database Support](8-database-layer-sqlalchemy-orm-with-multi-database-support).
- **HTML Filtering**: Content presented in feeds can be pre-processed by the rules in [HTML Content Filtering: Global & Per-Source Filter Rules](14-html-content-filtering-global-and-per-source-filter-rules).