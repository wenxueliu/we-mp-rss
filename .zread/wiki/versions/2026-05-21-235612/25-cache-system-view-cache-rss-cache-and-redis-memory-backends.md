The Shiji cache system is a **multi-layered, purpose-specific** architecture that operates three distinct caching mechanisms, each optimized for its domain: file-based disk caching for rendered views and RSS feeds, pickle-serialized data caching for computed query results, and a dedicated Redis-backed statistical counter for environment exception tracking. These layers are not interchangeable — they serve different data access patterns, latency requirements, and persistence needs.

## Architecture Overview

The cache system is split across three planes: **View Cache** (HTML page rendering), **RSS Cache** (syndication feed files and article content), and **Data Cache** (auxiliary query results). A separate **Redis backend** handles transient exception statistics rather than general-purpose caching.

```mermaid
graph TB
    subgraph "Cache System Architecture"
        direction TB
        
        VC[View Cache Layer]
        RC[RSS Cache Layer]
        DC[Data Cache Layer]
        RE[Redis Backend]
        
        subgraph "File-Based (Pickle)"
            VC
            DC
        end
        
        subgraph "File-Based (XML/JSON)"
            RC
        end
        
        subgraph "Redis Server"
            RE
        end
        
        VC -->|cache_view decorator| VF[View Functions<br/>home, articles, detail, tags]
        DC -->|data_cache.get/set| QB[Auxiliary Queries<br/>tag options, popular MPs]
        RC -->|RSS cache_dir| FF[RSS/Atom/JSON Feeds]
        RC -->|content_cache_dir| AC[Article Content Cache]
        RE -->|env_exception stats| ES[Exception Counters<br/>by date, URL, MP]
        
        VF -->|invalidation triggers| API[API Operations]
        QB --> API
        FF --> API
        API -->|clear_cache_pattern| VC
    end

    style VC fill:#4a90d9,color:#fff
    style RC fill:#7b68ee,color:#fff
    style DC fill:#2ecc71,color:#fff
    style RE fill:#e74c3c,color:#fff
```

Each layer is independently configurable, separately invalidatable, and designed for specific data lifecycle expectations.

Sources: [core/cache.py](core/cache.py#L1-L161), [core/rss.py](core/rss.py#L1-L342), [core/redis_client.py](core/redis_client.py#L1-L313)

## View Cache: Disk-Persisted Render Output

The `ViewCache` class in `core/cache.py` implements a **file-based, pickle-serialized** key-value cache. Its primary consumer is the `@cache_view` decorator that intercepts FastAPI view function calls.

### Key Characteristics

- **Storage**: Files in a configurable directory (`data/cache/views` by default), each containing a Python pickle blob
- **Key generation**: SHA-256 hash of JSON-serialized function keyword arguments, prefixed with a semantic name like `article_detail` or `home_page`
- **TTL**: Configurable per-page via the decorator's `ttl` parameter; defaults to 1800 seconds (30 minutes)
- **Enable/disable**: Centrally controlled via `cache.views.enabled` in configuration, with a per-instance override

```python
# core/cache.py - simplified key generation
def _get_cache_key(self, prefix: str, **kwargs) -> str:
    filter_keys = {'request'}  # exclude non-serializable objects
    filtered_kwargs = {k: v for k, v in kwargs.items() if k not in filter_keys}
    key_data = json.dumps(filtered_kwargs, sort_keys=True, default=str)
    key_hash = hashlib.sha256(key_data.encode('utf-8')).hexdigest()
    return f"{prefix}_{key_hash}"
```

Sources: [core/cache.py](core/cache.py#L1-L74)

### Cache Coverage and TTL Strategy

| View Page | Cache Key Prefix | TTL | What Gets Cached |
|---|---|---|---|
| Home page | `home_page` | 30 min (default) | Tag list, paginated MP list |
| Article list | `articles_list` | 30 min | Filtered/sorted article rows, pagination |
| Article detail | `article_detail` | 3 seconds* | Full article content, related articles |
| Tags page | `tag_detail` | 40 min | Tags, associated MP counts |
| MP list | (no decorator) | N/A | Dynamic queries per request |

> **Note**: The `article_detail` decorator shows `ttl=3` (3 seconds) in the source code, not the 1 hour documented in older docs. This is likely an intentional trade-off to keep detail pages fresh while still benefiting from per-request coalescing. Verify the TTL in your deployed environment.

Sources: [views/article_detail.py](views/article_detail.py#L22-L22), [views/home.py](views/home.py#L1-L75), [views/articles.py](views/articles.py#L1-L175), [views/tags.py](views/tags.py#L1-L100)

### Cache Invalidation: Event-Driven Pattern

Cache invalidation follows a **write-through invalidation** pattern. When an API endpoint mutates data, it explicitly calls `clear_cache_pattern()` to purge affected view caches. No TTL-based expiration is relied upon for consistency.

```python
# apis/article.py - after successful article refresh
clear_cache_pattern("articles_list")
clear_cache_pattern("article_detail")
clear_cache_pattern("home_page")
clear_cache_pattern("tag_detail")
```

| Trigger Event | Affected Cache Patterns |
|---|---|
| Article content refresh/update | `articles_list`, `article_detail`, `home_page`, `tag_detail` |
| Article delete (soft/true) | `articles_list`, `article_detail`, `home_page`, `tag_detail` |
| Article cleanup operations | `articles_list`, `article_detail`, `home_page`, `tag_detail` |
| Tag create/update/delete | `home_page`, `tag_detail` |
| MP create/update/delete | `articles_list`, `article_detail`, `home_page`, `tag_detail` |
| Manual API call (`DELETE /cache/clear`) | All caches |
| Manual API call (`DELETE /cache/clear/{pattern}`) | Pattern-specific |

The `clear_cache_pattern()` function uses glob matching on the filesystem — it deletes all files in the cache directory whose names start with the given prefix followed by `_`.

Sources: [apis/article.py](apis/article.py#L85-L120), [apis/tags.py](apis/tags.py#L84-L187), [apis/mps.py](apis/mps.py#L157-L160), [apis/cache.py](apis/cache.py#L1-L51)

## Data Cache: Auxiliary Query Result Caching

A secondary `ViewCache` instance, named `data_cache`, is used for caching **computed query results** that are expensive to recalculate on every page load but don't change frequently.

```python
# core/cache.py - global data cache instance
data_cache = ViewCache("data/cache/data", default_ttl=3600, enabled=True)
```

### Current Usage

In `views/articles.py`, two pieces of data are cached:

1. **Tag options list** (`tag_options_all`): The complete list of tag IDs and names used for filter dropdowns
2. **Top 10 popular MPs** (`popular_mps_top10`): MPs ranked by article count, used for quick-filter display

Both use the 3600-second (1 hour) default TTL of `data_cache`. The pattern is a standard cache-aside:

```python
cache_key_tags = "tag_options_all"
tag_options = data_cache.get(cache_key_tags)
if tag_options is None:
    tags = session.query(Tags.id, Tags.name).filter(Tags.status == 1).all()
    tag_options = [{"id": tag.id, "name": tag.name} for tag in tags]
    data_cache.set(cache_key_tags, tag_options)
```

Unlike view caches, data cache entries are **not automatically invalidated** by API mutations. They rely purely on TTL expiration, which is acceptable because the cached data (tag names, MP popularity rankings) changes slowly.

Sources: [views/articles.py](views/articles.py#L136-L168), [core/cache.py](core/cache.py#L148-L152)

## RSS Cache: File-Based Feed and Content Persistence

The `RSS` class in `core/rss.py` manages two distinct cache directories under `data/cache/`:

| Directory | Purpose | Format | Content |
|---|---|---|---|
| `data/cache/rss/` | Generated feed files | XML/JSON/Text | Complete RSS, Atom, or JSON feeds |
| `data/cache/content/` | Individual article content | JSON | Full article body, metadata, source info |

### Feed Cache (`rss/`)

When an RSS endpoint is called, the `RSS` instance generates a cache key from its query parameters (`feed_id`, `tag_id`, `limit`, `offset`) and extension, producing a filename like `{tag_id}_{feed_id}_{limit}_{offset}.{ext}`. The first request generates and writes the feed file; subsequent requests (with `is_update=False`) **read from disk** without hitting the database.

```python
# apis/rss.py - cache-first read pattern
rss = RSS(name=f'{tag_id}_{feed_id}_{limit}_{offset}', ext=ext)
rss_xml = rss.get_cache()
if rss_xml is not None and is_update == False:
    return Response(content=rss_xml, media_type=rss.get_type())
```

When `is_update=True` (used with endpoints like `/fresh`), the cache is bypassed and the feed is regenerated, **overwriting the on-disk file** with fresh data.

Sources: [apis/rss.py](apis/rss.py#L195-L289), [core/rss.py](core/rss.py#L280-L286)

### Content Cache (`content/`)

During RSS feed generation, each article's content is individually cached as a JSON file in `data/cache/content/{article_id}.json`. This enables the `/rss/content/{content_id}` endpoint to serve article HTML pages directly from cache, without database lookups or content re-processing.

```python
# apis/rss.py - content caching during feed generation
for _feed, article in articles:
    content_data = {
        "id": article.id,
        "title": article.title,
        "content": article.content,
        "publish_time": article.publish_time,
        "mp_id": article.mp_id,
        "pic_url": article.pic_url,
        "mp_name": _feed.mp_name
    }
    rss.cache_content(article.id, content_data)
```

Sources: [apis/rss.py](apis/rss.py#L289-L298), [core/rss.py](core/rss.py#L29-L49)

### RSS Cache Invalidation

The `RSS.clear_cache(mp_id)` method performs targeted deletion — it scans both `rss/` and `content/` directories for filenames containing the given `mp_id` and removes them. This is triggered when a specific MP's data is refreshed, ensuring stale feeds are purged without clearing unrelated caches.

```python
def clear_cache(self, mp_id: str = ""):
    for filename in os.listdir(self.cache_dir):
        if f'{mp_id}_' not in filename:
            continue
        file_path = os.path.normpath(f"{self.cache_dir}/{filename}")
        if not file_path.startswith(self.cache_dir):
            raise ValueError("Invalid file path: Path traversal detected.")
        os.unlink(file_path)
```

Note the **path traversal protection**: every file operation normalizes the path and verifies it still falls within the cache directory, preventing directory traversal attacks via manipulated filenames.

Sources: [core/rss.py](core/rss.py#L321-L342)

## Redis Backend: Environment Exception Tracking

The `RedisClient` singleton in `core/redis_client.py` uses Redis exclusively for **environment exception statistics**, not as a general cache backend. It records and retrieves transient error data when article collection fails due to environment-related issues (network errors, anti-crawler blocks, etc.).

### Data Model

| Redis Key Pattern | Data Structure | TTL | Purpose |
|---|---|---|---|
| `werss:env_exception:total:{date}` | String (integer) | 30 days | Daily exception counter |
| `werss:env_exception:url:{date}` | Hash (url → timestamp) | 30 days | URLs that failed on a given day |
| `werss:env_exception:mp:{date}` | Hash (mp_id → count) | 30 days | Exception count per MP per day |
| `werss:env_exception:logs` | List (JSON strings) | 7 days | Recent 1000 exception details |

### Operational Characteristics

- **Atomicity**: Uses Redis pipeline transactions to ensure all counters update atomically
- **Resilience**: Fails gracefully with `print_error` diagnostics if Redis is unavailable
- **Auto-reconnection**: The `reconnect()` method attempts reconnection on every write if the connection was lost
- **Singleton**: The `RedisClient` class uses the Singleton pattern to avoid multiple connection pools

```python
# core/redis_client.py - atomic counter update
pipe = self._client.pipeline()
pipe.incr(f"werss:env_exception:total:{today}")
pipe.expire(f"werss:env_exception:total:{today}", 86400 * 30)
pipe.hset(url_key, url, timestamp)
pipe.expire(url_key, 86400 * 30)
pipe.execute()
```

Sources: [core/redis_client.py](core/redis_client.py#L1-L313)

## Configuration Reference

The cache configuration is defined in `config.example.yaml` under the `cache:` key:

```yaml
cache:
  # Base cache directory
  dir: ${CACHE.DIR:-./data/cache}
  # Master cache toggle (top-level)
  enabled: ${CACHE.ENABLED:-True}
  # Default TTL (seconds)
  ttl: ${CACHE.TTL:-3600}
  
  views:
    # View cache master enable/disable
    enabled: ${CACHE.VIEWS.ENABLED:-False}
    # View cache directory
    dir: ${CACHE.VIEWS.DIR:-./data/cache/views}
    # View cache TTL (seconds)
    ttl: ${CACHE.VIEWS.TTL:-1800}
```

The `cache.views.enabled` key defaults to `False` in the configuration. Additionally, the `ViewCache` constructor accepts an `enabled` parameter directly, meaning code can override the config-level decision. The `data_cache` instance is hardcoded to `enabled=True`.

Redis connection is configured separately under the top-level `redis:` key:

```yaml
redis:
  url: ${REDIS_URL:-redis://:123456@127.0.0.1:6379/0}
  server:
    enabled: ${REDIS_SERVER_ENABLED:-True}
    host: ${REDIS_SERVER_HOST:-0.0.0.0}
    port: ${REDIS_SERVER_PORT:-6379}
    password: ${REDIS_SERVER_PASSWORD:-123456}
```

Sources: [config.example.yaml](config.example.yaml#L95-L111), [redis.yaml](redis.yaml#L1-L15)

## Design Decisions and Trade-offs

The cache system reveals several deliberate architectural choices:

1. **File-based over in-memory for views**: View caches use pickle-serialized files rather than in-process dictionaries. This survives server restarts but introduces filesystem I/O latency on every cache hit. The trade-off is acceptable because view rendering in the LAX template parser is itself CPU-bound, and the filesystem read is comparatively fast.

2. **Per-pattern invalidation over TTL for consistency**: The invalidation strategy prioritizes data consistency over simplicity. Rather than setting short TTLs and accepting staleness, the system eagerly invalidates caches when mutations occur. This works well because write operations are infrequent relative to reads.

3. **Redis limited to exception tracking**: Redis is not used as a general-purpose cache despite being available. Instead, it serves a specialized role as a statistical counter with atomic increment/decrement operations — a workload that Redis's data structures handle exceptionally well but that would be awkward with file-based storage.

4. **No cross-layer cache awareness**: The three cache layers (view, data, RSS) operate independently. Invalidating a view cache does not affect the data cache or RSS feed cache, even when the underlying data overlaps. This is a simplification that could lead to stale data in edge cases where, for example, an MP rename would update the feed cache but leave the cached tag-dropdown in the data cache unchanged until TTL expiration.

Sources: [core/cache.py](core/cache.py#L1-L161), [core/redis_client.py](core/redis_client.py#L1-L313)

## Best Practices and Extension

When adding a new cache entry, follow the **key naming convention**: use lowercase with underscores, e.g., `my_page_list`. The cache key prefix becomes the glob pattern used for invalidation, so choose names that group logically.

For a new view:

```python
from core.cache import cache_view

@router.get("/my-page")
@cache_view("my_page_list", ttl=600)  # 10 minute TTL
async def my_view(request: Request, page: int = 1):
    # ...expensive rendering logic...
    pass
```

For invalidation in your API mutation handler:

```python
from core.cache import clear_cache_pattern

clear_cache_pattern("my_page_list")  # clears all entries with this prefix
```

**Watch out for the `request` parameter**: The `_get_cache_key` method explicitly filters out keyword arguments named `request` to avoid serializing the FastAPI request object. If you add custom parameters, ensure they are JSON-serializable. Complex objects like SQLAlchemy ORM instances passed as function parameters will cause `json.dumps` to fail.

Sources: [core/cache.py](core/cache.py#L30-L34), [docs/view-cache.md](docs/view-cache.md#L120-L126)

## Next Steps

To understand how the cache system integrates with the broader content pipeline, explore [Article Content Extraction: Dual-Mode (Web/API) Fetch Engine](12-article-content-extraction-dual-mode-web-api-fetch-engine) (the source of content being cached) and [RSS Feed Generation: Format-Agnostic Caching & Rendering](13-rss-feed-generation-format-agnostic-caching-and-rendering) (which depends on the RSS cache layer described here). For the Redis backend's specific use case, see [Environment Exception Tracking & Error Diagnosis](26-environment-exception-tracking-and-error-diagnosis).