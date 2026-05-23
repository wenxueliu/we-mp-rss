The article content extraction engine is the subsystem responsible for retrieving the full text body of WeChat Official Account articles. It operates as a **dual-mode fetch engine** with automatic fallback, capable of extracting content through either a browser automation (Web) path or a direct HTTP request (API) path. This page documents the orchestration logic, the two extraction strategies, the content post-processing pipeline, and the scheduled sync mechanism that together form the complete content acquisition layer.

## Architecture Overview: The Dual-Mode Orchestrator

The entry point for all article content extraction is `core/article_content.py`, which implements a **failover pattern** across two fundamentally different fetching strategies. The module exposes two primary public functions: `fetch_article_content()` for raw extraction and `sync_article_content()` for extraction combined with database persistence.

```mermaid
flowchart TB
    subgraph "Callers"
        JOB["jobs/fetch_no_article.py<br/>Scheduled Content Sync"]
        API["apis/tools.py<br/>Manual Triggers"]
    end

    subgraph "Orchestrator Layer (core/article_content.py)"
        FALLBACK["fetch_article_content(url, mode)<br/>Fallback Chain Logic"]
        SYNC["sync_article_content(session, article)<br/>DB Persistence + Status Mgmt"]
    end

    subgraph "Extraction Strategies"
        WEB["Web Mode<br/>driver/wxarticle.py<br/>WXArticleFetcher<br/>Playwright Browser Automation"]
        API_MODE["API Mode<br/>core/wx/model/api.py<br/>MpsApi<br/>HTTP + Wx Session"]
    end

    subgraph "Content Pipeline"
        FIX_IMG["fix_images()<br/>data-src → src<br/>width normalization"]
        FILTER["apply_filter_rules()<br/>Per-source HTML filtering"]
        CLEAN["clean_html()<br/>Element removal by<br/>ID, class, selector, attr"]
        FORMAT["fix_html() → format_content()<br/>→ convert_markdown_to_html()<br/>Post-extraction sanitization"]
    end

    subgraph "Storage"
        DB[("Article Model<br/>content + content_html")]
    end

    JOB --> FALLBACK
    API --> SYNC
    SYNC --> FALLBACK
    FALLBACK -->|"Preferred mode first"| WEB
    FALLBACK -->|"Fallback on failure"| API_MODE
    WEB --> FIX_IMG --> FILTER --> CLEAN
    API_MODE --> CLEAN
    CLEAN --> SYNC
    SYNC --> FORMAT --> DB
```

The configuration parameter `gather.content_mode` (default `"web"`, configurable to `"api"`) specifies the user's **preferred** extraction strategy. The engine constructs an ordered list where the preferred mode occupies the first position and the alternative mode takes the second, then iterates through this list until successful content is retrieved or both modes are exhausted. Sources: [core/article_content.py](core/article_content.py#L1-L125), [config.example.yaml](config.example.yaml#L119-L127)

## Web Mode: Playwright Browser Automation

The Web mode is implemented by the `WXArticleFetcher` class in `driver/wxarticle.py`, which wraps a Playwright-controlled browser session to navigate directly to the article URL and extract its rendered DOM content. This is the more robust but resource-intensive strategy.

**Lifecycle of a Web mode request:**

1. **Browser initialization**: A `PlaywrightController` is instantiated, starting a headless browser (Firefox by default, configurable via `BROWSER_TYPE` env var). Proxy configuration is applied if `proxy.enabled` is set. Sources: [driver/wxarticle.py](driver/wxarticle.py#L27-L45), [driver/playwright_driver.py](driver/playwright_driver.py#L80-L110)

2. **Navigation and environmental detection**: The controller opens the URL and waits for the page body to render. The system performs a series of **environmental anomaly checks** — if the body text contains patterns like `"当前环境异常，完成验证后即可继续访问"`, the fetch is aborted and the incident is recorded to Redis via `record_env_exception()` for tracking anti-crawler triggers. Sources: [driver/wxarticle.py](driver/wxarticle.py#L286-L300)

3. **Content deletion detection**: Seven distinct deletion/restriction patterns are checked against the body text, including Chinese and English variants for: deleted by author, content under review, temporarily unavailable, regulation violation, and send failure. Any match causes the extraction to return the sentinel string `"DELETED"`, which later triggers `DATA_STATUS.DELETED` in the database. Sources: [driver/wxarticle.py](driver/wxarticle.py#L301-L319)

4. **Structured extraction**: If the page passes validation, the system extracts:
   - **Title** from `<meta property="og:title">` or `document.title`
   - **Author** from `<meta property="og:article:author">`
   - **Content body** from `#js_content` (primary) or `#js_article` (fallback) inner HTML
   - **Images** from all `<img>` elements, preferring `data-src` over `src` for lazy-loaded images
   - **Publish time** from `#publish_time` text content, parsed through multiple format patterns
   - **MP info** (name, logo, biz) from profile widgets Sources: [driver/wxarticle.py](driver/wxarticle.py#L323-L398)

5. **Resource cleanup**: `self.Close()` ensures browser resources are released even on error paths, with a `__del__` destructor as a safety net.

The Web mode produces a rich dictionary containing: `id` (decoded base64 article ID), `title`, `author`, `publish_time`, `content`, `images`, `mp_info` (nested dict), `description`, and `topic_image`. Sources: [driver/wxarticle.py](driver/wxarticle.py#L398-L414)

## API Mode: HTTP Request with WeChat MP Session

The API mode is implemented by the `MpsApi` class in `core/wx/model/api.py`, which inherits from the `WxGather` base class in `core/wx/base.py`. This strategy uses authenticated HTTP requests with the WeChat Official Platform session token (obtained through QR code login via `driver/wx.py` or `driver/wx_api.py`).

**How API mode differs fundamentally from Web mode:**

| Dimension | Web Mode (WXArticleFetcher) | API Mode (MpsApi/WxGather) |
|-----------|----------------------------|---------------------------|
| **Engine** | Playwright browser automation | `requests.Session` HTTP client |
| **Auth** | None (public article access) | WeChat MP platform token + cookies |
| **Rendering** | JavaScript-rendered DOM | Server-side HTML |
| **Resources** | High (browser process) | Low (socket connection) |
| **Anti-crawler** | Susceptible to environment checks | Susceptible to rate limiting (200013) |
| **Content source** | `#js_content` innerHTML | Raw HTTP response body |
| **ID extraction** | Base64 decode from URL path | From API response JSON (`aid`) |

The `WxGather.content_extract()` method sends an HTTP GET to the article URL with randomized User-Agent, Referer headers, and optional proxy routing (including Deno Deploy proxy support). It then applies `remove_common_html_elements()` to strip `<script>`, `<style>`, and HTML comments. Sources: [core/wx/base.py](core/wx/base.py#L147-L170)

The `MpsApi` subclass overrides `content_extract()` to add exception wrapping and logging, making it safe for use in automated batch processing where individual article failures should not abort the entire collection run. Sources: [core/wx/model/api.py](core/wx/model/api.py#L11-L20)

## The Fallback Chain: Deterministic Failover Logic

The `fetch_article_content()` function implements a **deterministic two-mode failover**:

```python
def fetch_article_content(url, preferred_mode=None):
    mode = normalize_content_mode(preferred_mode)  # sanitize to "web" or "api"
    modes = [mode] + [item for item in ("web", "api") if item != mode]
    # e.g., preferred "web" → ["web", "api"]; preferred "api" → ["api", "web"]

    for current_mode in modes:
        try:
            content = _fetch_with_web(url) if current_mode == "web" else _fetch_with_api(url)
        except Exception:
            continue  # log warning, try next mode

        if content == "DELETED":   # immediate return for deletion detection
            return content, current_mode
        if content:                # non-empty string means success
            return content, current_mode

    return "", mode               # complete failure
```

The **`"DELETED"` sentinel** is returned immediately without attempting the fallback mode — there is no point trying another strategy for a deleted article. If both modes fail (empty content), the original preferred mode is returned as the mode indicator, allowing callers to distinguish between "tried web first, both failed" (returns `("", "web")`) and "tried api first, both failed" (returns `("", "api")`). Sources: [core/article_content.py](core/article_content.py#L63-L91)

## URL Construction and Article ID Extraction

Before extraction can begin, the system must construct a valid URL from the database article record. The `build_article_url()` function implements a two-step resolution:

1. **Direct URL**: If the article record already has a `url` attribute, use it directly.
2. **Reconstructed URL**: Otherwise, extract the origin article ID by removing the MP prefix (e.g., `"MP_WXS_3892772220-"` from `"MP_WXS_3892772220-abc123"`), then construct `https://mp.weixin.qq.com/s/{origin_id}`.

The `extract_origin_article_id()` function handles the prefix stripping generically — it removes the `"MP_WXS_"` prefix from the `mp_id`, then strips that resulting prefix from the beginning of the `article_id`. This design accommodates different MP ID formats without hardcoded separators. Sources: [core/article_content.py](core/article_content.py#L16-L32)

## Content Post-Processing Pipeline

Once raw content is extracted (regardless of mode), `sync_article_content()` orchestrates a multi-stage cleaning and persistence pipeline:

### Stage 1: Image Fixing (`fix_images`)

The `fix_images()` method in `WXArticleFetcher` processes the HTML to resolve lazy-loaded images. WeChat article pages store actual image URLs in `data-src` attributes while `src` contains placeholder data. The method replaces `data-src` with `src` and normalizes inline `width` styles to 1080px for consistent display. Sources: [driver/wxarticle.py](driver/wxarticle.py#L457-L477)

### Stage 2: Per-Source Filter Rules (`apply_filter_rules`)

The system queries `FilterRule` records associated with the article's `mp_id`, applying global rules (empty `mp_id`) and source-specific rules ordered by priority. Each rule specifies elements to remove by ID, class, CSS selector, attribute patterns, or regex patterns. This allows per-publication customization — for example, removing WeChat-specific footers from one source while keeping them for another. Sources: [apis/filter_rule.py](apis/filter_rule.py#L1-L200)

### Stage 3: HTML Sanitization (`clean_html`)

The `HtmlTools.clean_html()` method performs the final structural cleanup:

| Parameter | Purpose | Default removals |
|-----------|---------|------------------|
| `remove_ids` | Remove elements by HTML id | `content_bottom_interaction`, `activity-name`, `meta_content`, `js_article_bottom_bar`, `js_pc_weapp_code`, `js_novel_card`, `js_pc_qr_code` |
| `remove_selectors` | Remove elements by CSS tag name | `link`, `head`, `script` |
| `remove_attributes` | Remove elements with specific attribute values | `style="display: none;"`, `style="display:none;"`, `aria-hidden="true"` |
| `remove_normal_tag` | Strip `<script>`, `<style>`, comments | Controlled by `gather.clean_html` config |

This operation is gated by the `gather.clean_html` configuration flag — if set to `false`, only image fixing and filter rules are applied. Sources: [driver/wxarticle.py](driver/wxarticle.py#L514-L547)

### Stage 4: HTML-to-Markdown Conversion (`fix_html`)

After extraction, `sync_article_content()` calls `fix_html()` for the `content_html` field, which performs:

1. **UTF-8 sanitization**: Strips invalid UTF-8 byte sequences via `sanitize_utf8()`
2. **HTML clean**: Secondary pass removing empty-source images and WeChat UI elements
3. **Markdown conversion**: `format_content(content, 'markdown')` strips `<span>`, `<font>`, `<div>`, `<strong>`, `<b>`, removes inline `style` and `class` attributes, then converts to Markdown via `markdownify`
4. **HTML reconstruction**: Convert Markdown back to HTML via `convert_markdown_to_html()`

This round-trip (HTML → Markdown → HTML) effectively normalizes the HTML structure and strips WeChat-specific formatting. Sources: [tools/fix.py](tools/fix.py#L18-L42), [core/content_format.py](core/content_format.py#L1-L56)

### Stage 5: Database Persistence

The final step stores both the raw `content` (cleaned HTML) and the `content_html` (normalized via the fix pipeline) in the `Article` model. The article status is set to `DATA_STATUS.ACTIVE`. If a description is missing, it's automatically generated from the first 200 characters of the content via `Web.get_description()`. For deletion-detected articles, both content fields are emptied and status is set to `DATA_STATUS.DELETED`. Sources: [core/article_content.py](core/article_content.py#L93-L125)

## Scheduled Content Auto-Sync

The `jobs/fetch_no_article.py` module implements an automated background process that discovers and fills articles missing their content field.

```mermaid
flowchart LR
    subgraph "Scheduler (start_sync_content)"
        A["Config: content_auto_check=True<br/>interval={content_auto_interval} min"]
        B["APScheduler Cron Job<br/>*/interval * * * *"]
    end

    subgraph "Fetch Cycle (fetch_articles_without_content)"
        C["Query Articles<br/>WHERE content IS NULL<br/>AND status != FETCHING<br/>AND status != DELETED<br/>LIMIT 10"]
        D["Lock with FETCHING status<br/>Prevents multi-node conflicts"]
        E["For each article:<br/>build_article_url() →<br/>sync_article_content()"]
        F["On failure:<br/>Restore original status<br/>for retry"]
    end

    subgraph "Queue Integration"
        G["ContentTaskQueue.add_task()"]
    end

    A --> B
    B -->|"On trigger"| G
    G --> C
    C --> D
    D --> E
    E -->|"Success"| H["Updated content"]
    E -->|"Failure"| F
```

Key design decisions in the sync mechanism:

- **Status-based locking**: The `FETCHING` status (value `6`) acts as a distributed mutex. When multiple nodes run the same job, articles with `FETCHING` status are excluded from the query, preventing redundant work. On failure, the original status is restored, allowing retry on the next cycle. Sources: [jobs/fetch_no_article.py](jobs/fetch_no_article.py#L17-L47)

- **Batch size limit**: The query limits to 10 articles per cycle (`LIMIT 10`), balancing throughput with per-article processing time (which includes random `Wait(5, 10)` intervals between fetches to avoid rate limiting).

- **Queue integration**: Rather than executing synchronously, the fetch function is wrapped as a task and added to `ContentTaskQueue`, which queues it alongside other content-related operations with WebSocket status broadcasting. Sources: [jobs/fetch_no_article.py](jobs/fetch_no_article.py#L82-L129)

- **One-time startup execution**: `start_sync_content()` registers the cron job in APScheduler and immediately invokes `do_sync()` once, providing instant content backfill on service restart.

## Article Status State Machine

The article lifecycle through the extraction engine follows a clear state machine:

```
[Initial: ACTIVE, content=null]
         │
         ▼
[sync_article_content() called]
         │
         ├── content == "" ──► remains ACTIVE (retry next cycle)
         │
         ├── content == "DELETED" ──► status = DELETED, content = ""
         │
         └── content found ──► status = ACTIVE, content = cleaned HTML
                                  content_html = fixed HTML
```

The `FETCHING` status is a **transient lock** used only during the fetch cycle — the actual article status remains in its original value (`ACTIVE` by default) and is only changed to `DELETED` upon confirmed deletion. Sources: [core/models/base.py](core/models/base.py#L1-L21)

## Configuration Reference

| Parameter | Environment Variable | Default | Description |
|-----------|---------------------|---------|-------------|
| `gather.content` | `GATHER.CONTENT` | `False` | Whether to collect article body content during source fetch |
| `gather.content_mode` | `GATHER.CONTENT_MODE` | `web` | Preferred extraction strategy (`web` or `api`) |
| `gather.content_auto_check` | `GATHER.CONTENT_AUTO_CHECK` | `True` | Enable background auto-sync for missing content |
| `gather.content_auto_interval` | `GATHER.CONTENT_AUTO_INTERVAL` | `59` | Interval in minutes between sync cycles (1–59) |
| `gather.clean_html` | `GATHER.CLEAN_HTML` | `False` | Apply full HTML sanitization pipeline |
| `browser_type` | `BROWSER_TYPE` | `firefox` | Browser engine for Web mode (`firefox`/`chromium`/`webkit`) |

Sources: [config.example.yaml](config.example.yaml#L119-L131)

## Error Recovery and Edge Cases

The extraction system handles several distinct failure modes:

- **Article already deleted**: Returns immediately with `"DELETED"` sentinel, no fallback attempted. The article is marked `DELETED` in the database.
- **Environmental anomaly (anti-crawler)**: Web mode detects the "当前环境异常" pattern, aborts the fetch, records the incident to Redis for dashboard visibility, and raises an exception to trigger the API mode fallback.
- **Session expiry**: API mode detects `200003` (Invalid Session) error code and triggers `send_wx_code()` notification for re-authentication.
- **Rate limiting**: API mode detects `200013` (frequency control) and stops the batch without retry.
- **Concurrent access**: The `FETCHING` status lock prevents two nodes from fetching the same article simultaneously. Failed articles have their status restored for future retry.
- **Corrupt content**: The `fix_html()` round-trip through Markdown effectively strips malformed HTML, while `sanitize_utf8()` removes illegal byte sequences that could cause database encoding errors. Sources: [tools/fix.py](tools/fix.py#L4-L17)

---

**Integration Points**: The article content extraction engine feeds directly into the **[RSS Feed Generation: Format-Agnostic Caching & Rendering](13-rss-feed-generation-format-agnostic-caching-and-rendering)** system, which consumes the stored `content` and `content_html` fields. The filtering pipeline connects to **[HTML Content Filtering: Global & Per-Source Filter Rules](14-html-content-filtering-global-and-per-source-filter-rules)**. The background sync job is managed by the **[Scheduled Jobs: APScheduler-Based Task Automation](16-scheduled-jobs-apscheduler-based-task-automation)** system through the **[Task Queue: Redis-Backed Queue with WebSocket Status Broadcasting](17-task-queue-redis-backed-queue-with-websocket-status-broadcasting)**.