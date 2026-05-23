The recommendation engine extends the Shiji content collection pipeline with a weighted multi-factor scoring system that evaluates each content item across four orthogonal dimensions — freshness, preference match, quality, and timeliness — then adapts its understanding of user interests through an implicit feedback loop. Rather than operating as a separate system, it integrates directly into the existing collection infrastructure, scoring content at ingest time and exposing ranked results through REST endpoints alongside a knowledge base for persistent content retention.

Sources: [core/recommend/__init__.py](core/recommend/__init__.py), [core/recommend/engine.py](core/recommend/engine.py#L1-L20)

## Architecture Overview

The recommendation system follows a **Collector → Scorer → Store → Rank → Feedback** pipeline, where each stage is independently modular. The collector layer abstracts source-specific fetching logic behind a common interface, the scoring engine applies weighted calculations to produce a composite score, and the feedback layer closes the loop by updating user preference profiles based on interaction signals.

```mermaid
flowchart TB
    subgraph Sources["Content Sources"]
        RSS["RSS Feeds<br/>feedparser"]
        OpenCLI["opencli-rs<br/>Platform APIs<br/>(HN, Reddit, YT...)"]
        WeChat["WeChat Official<br/>Accounts<br/>(WxGather)"]
    end

    subgraph Collectors["Collector Layer<br/>(BaseCollector ABC)"]
        RSS_C["RSSCollector"]
        CLI_C["OpenCLICollector"]
        WX_C["WechatCollector"]
    end

    subgraph Engine["Scoring Engine<br/>(RecommenderEngine)"]
        direction LR
        F["Freshness<br/>weight=0.4"]
        P["Preference Match<br/>weight=0.3"]
        Q["Quality<br/>weight=0.2"]
        T["Timeliness<br/>weight=0.1"]
        COMP["Composite Score<br/>Σ(weight × factor)"]
    end

    subgraph Storage["Persistence<br/>(SQLAlchemy ORM)"]
        RC["RecommendContent<br/>scored items"]
        RP["RecommendPreference<br/>user profiles"]
        RI["RecommendInteraction<br/>feedback history"]
        RK["RecommendKnowledge<br/>saved items"]
    end

    subgraph API["REST API Layer<br/>(/recommend/*)"]
        GET["GET /contents<br/>ranked results"]
        POST["POST /interact<br/>feedback signal"]
        PREFS["GET/PUT /preferences<br/>profile management"]
        KNOW["CRUD /knowledge<br/>knowledge base"]
    end

    RSS --> RSS_C
    OpenCLI --> CLI_C
    WeChat --> WX_C

    RSS_C --> Engine
    CLI_C --> Engine
    WX_C --> Engine

    Engine -->|"check_and_fetch_sources()"| RC
    RC --> GET
    GET -->|"user views<br/>and interacts"| POST
    POST -->|"update_topic_weights()"| RP
    POST --> RI
    POST -->|"save for later"| KNOW
    RP -.->|"used in scoring"| Engine
```

Sources: [core/recommend/collectors.py](core/recommend/collectors.py#L1-L25), [core/recommend/engine.py](core/recommend/engine.py#L1-L50), [apis/recommend.py](apis/recommend.py#L1-L60)

## Data Model: Six Tables for the Full Lifecycle

The recommendation module defines six database tables that together model the entire content lifecycle — from source configuration through scoring, interaction tracking, preference learning, and knowledge persistence.

| Table | Purpose | Key Fields | Relationship |
|---|---|---|---|
| `RecommendSource` | Content source configuration | name, source_type (rss/opencli/wechat), url, fetch_interval, enabled | one-to-many → contents |
| `RecommendContent` | Scored content items | title, url, tags, freshness_score, recommendation_score, status, is_processed | belongs_to source, one-to-many → interactions |
| `RecommendInteraction` | User feedback events | user_id, action (like/dislike/skip/view), weight | belongs_to content |
| `RecommendPreference` | Per-user preference profile | topic_weights (JSON), source_trust, blocked_topics, novelty_preference, quality_threshold | standalone, unique per user |
| `RecommendKnowledge` | Saved content for reference | title, url, user_notes, ai_summary, key_insights, category, access_count | belongs_to content |
| `RecommendSourcePreset` | Pre-configured platform templates | name, platform, command, limit, fetch_interval | standalone |

The `status` field on `RecommendContent` is set during initial scoring: scores ≥ 60 yield `"recommended"`, scores < 40 yield `"not_recommended"`, and the middle band remains `"pending"`. The `is_processed` boolean toggles to `True` once the user has interacted with an item, effectively hiding it from the default recommendation list.

Sources: [core/recommend/models.py](core/recommend/models.py#L1-L154)

## Multi-Factor Scoring: The Four Dimensions

The `RecommenderEngine` class computes a composite score using four weighted factors with configurable coefficients. The default weights prioritize freshness (0.4) and preference match (0.3) over quality (0.2) and timeliness (0.1), reflecting a design goal of surfacing novel, interest-aligned content first.

```python
score = freshness × 0.4 + preference_match × 0.3 + quality × 0.2 + timeliness × 0.1
```

Sources: [core/recommend/engine.py](core/recommend/engine.py#L31-L74)

### Freshness (Weight: 0.4)

Freshness measures how novel a content item is relative to what the user has already seen. It operates on two signals: **temporal age** and **content similarity**.

The temporal component follows a piecewise decay function:

- **≤ 7 days old**: base 50 + 40 → **90 points** (peak freshness)
- **8–30 days old**: base 50 + 20 → **70 points** (moderate freshness)
- **31–90 days old**: base 50 − 10 → **40 points** (stale)
- **> 90 days old**: base 50 − 30 → **20 points** (archival)

Additionally, if a `similarity_scores` list is provided (comparing this item against previously consumed items), the maximum similarity score reduces freshness by up to 30 points — penalizing content that closely resembles already-viewed material.

Sources: [core/recommend/engine.py](core/recommend/engine.py#L76-L98)

### Preference Match (Weight: 0.3)

Preference match evaluates how well a content item aligns with the user's learned interests and explicit exclusions.

The algorithm scores each content tag against the user's `topic_weights` dictionary:

```python
for tag in content.tags:
    if tag in user_preferences["topic_weights"]:
        score += topic_weights[tag] × 0.5
```

If any of the content's tags appear in the `blocked_topics` list, the entire preference score drops to **0.0** — acting as a hard filter. The baseline score starts at 50.0, then adjusts upward or downward based on tag overlap.

Sources: [core/recommend/engine.py](core/recommend/engine.py#L100-L125)

### Quality (Weight: 0.2)

Quality is a heuristic measure of content completeness and presentation, derived entirely from metadata fields without requiring full-text analysis:

| Signal | Criteria | Score Contribution |
|---|---|---|
| Title length | 20–100 characters | +15 |
| Title length | 10–150 characters (broader range) | +10 (alternative, not cumulative) |
| Description | length > 50 characters | +15 |
| Author | non-empty | +10 |
| Thumbnail | non-empty | +10 |

The baseline is 50.0, so a well-formed article with all quality signals reaches a maximum quality score of **85.0** (50 + 15 + 15 + 10 − 10, using the broader title range). Note that the code applies separate condition checks, so a short description or missing author reduces the score relative to this maximum.

Sources: [core/recommend/engine.py](core/recommend/engine.py#L127-L145)

### Timeliness (Weight: 0.1)

Timeliness measures how urgently a piece of content should be consumed based on its publish date recency. The decay curve has three segments:

- **Same day (days_old = 0)**: 100.0 points (maximum urgency)
- **1–7 days**: linear decay from 95.0 to 65.0 (100 − days × 5)
- **8–30 days**: slower decay from 65.0 to 30.5 (65 − (days − 7) × 1.5)
- **> 30 days**: gradual tail decay toward 0.0 (30 − (days − 30) × 0.5, floor at 0.0)

Without a publish date, timeliness defaults to a neutral 50.0 — avoiding penalizing items where publication time is unknown.

Sources: [core/recommend/engine.py](core/recommend/engine.py#L147-L173)

### Recommendation Reason Generation

The engine produces human-readable explanations by combining threshold-based descriptors:

```python
freshness ≥ 80 → "高度新鲜的内容" (Highly fresh content)
freshness ≥ 60 → "较为新颖" (Relatively novel)
preference_match ≥ 70 → "符合您的兴趣" (Matches your interests)
preference_match ≥ 50 → "可能感兴趣" (May interest you)
quality ≥ 70 → "内容质量高" (High quality content)
timeliness ≥ 80 → "最新发布" (Recently published)
timeliness ≥ 60 → "时效性好" (Good timeliness)
```

Multiple reasons are concatenated with pipe separators. If no threshold is met, the fallback is "推荐给您" (Recommended for you).

Sources: [core/recommend/engine.py](core/recommend/engine.py#L200-L221)

## Adaptive Preference Learning: The Feedback Loop

The recommendation engine evolves its understanding of user interests through an exponential moving average (EMA) update mechanism. When a user performs an action on a content item — like, dislike, or skip — the engine adjusts the topic weights for all tags associated with that content.

The update formula follows this pattern:

```python
new_weight = current_weight × (1 − learning_rate) + target_value × learning_rate
```

Where the `learning_rate` defaults to 0.1 and the `target_value` depends on the action type:

| Action | Target Value | Interpretation | Effective Change |
|---|---|---|---|
| **like** | 100.0 | Strong positive signal | Increases matching tags toward 100 |
| **dislike** | 0.0 | Strong negative signal | Drives matching tags toward 0 |
| **skip** | 25.0 | Weak negative signal | Moderately reduces (half learning rate) |

A skip action uses half the learning rate (`learning_rate × 0.5`), making it a softer signal than an explicit dislike. Tags not present in the current `topic_weights` dictionary are initialized at 50.0 before adjustment.

Sources: [core/recommend/engine.py](core/recommend/engine.py#L223-L262)

## Content Collectors: Three Strategies

The collector layer abstracts content acquisition behind a common `BaseCollector` abstract base class, defining the `get_source_type()` and `fetch(source_url)` interface.

```mermaid
classDiagram
    class BaseCollector {
        +int max_items
        +Dict config
        +get_source_type() str*
        +fetch(source_url) List[ContentItem]*
        +validate_item(item) bool
        +parse_date(date_str) Optional[datetime]
    }
    class RSSCollector {
        +fetch(source_url) List[ContentItem]
        -_parse_entry(entry) ContentItem
        -_extract_thumbnail(entry) str
        -_extract_tags(entry) List[str]
        -_clean_html(text) str
    }
    class OpenCLICollector {
        +SUPPORTED_PLATFORMS: Dict
        +fetch(source_url) List[ContentItem]
        -_parse_source_url(source_url) Dict
        -_parse_items(data) List[ContentItem]
    }
    class WechatCollector {
        +fetch(source_url) List[ContentItem]
        -_parse_article(art) ContentItem
    }
    class ContentItem {
        +str title
        +str url
        +str description
        +str author
        +Optional[datetime] published_at
        +str thumbnail
        +List[str] tags
    }

    BaseCollector <|-- RSSCollector
    BaseCollector <|-- OpenCLICollector
    BaseCollector <|-- WechatCollector
    BaseCollector ..> ContentItem : produces
```

Sources: [core/recommend/collectors.py](core/recommend/collectors.py#L1-L279)

### RSSCollector

Parses RSS/Atom feeds using the `feedparser` library. Handles standard Dublin Core metadata, automatic thumbnail extraction from `media_thumbnail`, `media_content`, `enclosures`, or inline `<img>` tags, and tag extraction from `dc_subject`, `category`, and RSS `<category>` elements. HTML content in descriptions is stripped to plain text.

Key behavior: maximum items is capped by `max_items` (default 20), entries are validated for non-empty title and URL before inclusion.

Sources: [core/recommend/collectors.py](core/recommend/collectors.py#L70-L140)

### OpenCLICollector

Invokes the external `opencli-rs` binary — a Rust-based tool that aggregates content from multiple platforms including Hacker News, Reddit, Bilibili, Zhihu, YouTube, Twitter/X, dev.to, Lobsters, and Stack Overflow. The source URL encodes a platform-command-limit tuple (e.g., `"hackernews:top:10"`).

The collector parses this source string, executes `opencli-rs <platform> <command> --limit <limit>` as a subprocess with a 60-second timeout, parses the JSON stdout, and maps the response into `ContentItem` instances.

Supported platform-command combinations:

| Platform | Available Commands |
|---|---|
| Hacker News | top, new, best, ask, show, job |
| Reddit | hot, new, top, rising |
| Bilibili | hot, new, week, month |
| Zhihu | hot, new |
| YouTube | trending, hot |
| Twitter/X | home, user, search, trending |
| dev.to | top, recent |
| Lobsters | hot, new, top |
| Stack Overflow | questions, questions tagged |

Sources: [core/recommend/collectors.py](core/recommend/collectors.py#L142-L200)

### WechatCollector

Bridges to the existing `WxGather` module (`core.wx.base`) to scrape articles from WeChat Official Accounts. The `source_url` parameter stores the account's `faker_id` (a unique identifier for the WeChat public platform). It iterates through up to 1000 pages (5000 articles total) via the synchronous `get_Articles()` callback mechanism, then converts each article dictionary to a `ContentItem`.

The article dictionary fields map as follows: `title` → title, `url` → url, `description` or `digest` → description, `author` → author, `publish_time` (UNIX timestamp) → published_at, `pic_url` → thumbnail. Tags are left empty since WeChat articles do not carry topic metadata natively.

Sources: [core/recommend/collectors.py](core/recommend/collectors.py#L210-L279)

## Scheduled Collection & Ingestion Pipeline

Content collection operates through two parallel mechanisms:

### Background Job: `check_and_fetch_sources()`

The `jobs/recommend_source_fetch.py` module provides `check_and_fetch_sources()`, designed to be called by APScheduler on a regular cadence (e.g., hourly). This function iterates over all enabled `RecommendSource` rows, compares `last_fetched_at` against `fetch_interval`, and triggers a fetch for any source whose interval has elapsed.

```python
def check_and_fetch_sources():
    sources = session.query(RecommendSource).filter(enabled=True)
    for source in sources:
        elapsed = (now - source.last_fetched_at).total_seconds() / 3600
        if elapsed >= source.fetch_interval:
            fetch_recommend_source(source.id)
```

Each fetch operation within `fetch_recommend_source()`:
1. Instantiates the appropriate collector based on `source.source_type`
2. Runs the async fetch synchronously via `asyncio.run()`
3. Deduplicates against existing `RecommendContent` by URL
4. Scores each new item using `RecommenderEngine.calculate_score()`
5. Sets the initial `status` based on score thresholds
6. Updates `last_fetched_at` on the source

Sources: [jobs/recommend_source_fetch.py](jobs/recommend_source_fetch.py#L1-L126)

### Ad-Hoc Fetch via API

The `POST /recommend/sources/{source_id}/fetch` endpoint enqueues the same `_fetch_source_task` function into the `ContentTaskQueue` for asynchronous background execution. The `POST /recommend/sources/fetch-all` endpoint iterates over all enabled sources and performs the fetch inline (awaiting the async collector directly), making it suitable for on-demand bulk refresh.

Sources: [apis/recommend.py](apis/recommend.py#L425-L485)

## REST API: Full CRUD for Recommendation Management

The recommendation module exposes 13 endpoints under the `/recommend` prefix, organized into five functional groups:

### Content Discovery & Status

| Method | Endpoint | Description | Key Parameters |
|---|---|---|---|
| GET | `/recommend/contents` | Ranked content list with per-item score breakdown | page, page_size, status, source_type |
| POST | `/recommend/contents/{id}/interact` | Record user feedback, update preferences | action: like/dislike/skip/view |

The contents endpoint returns each item with decomposed score components (`freshness`, `preference_match`, `quality`, `timeliness`, `recommendation_score`) and a human-readable `reason` string, enabling the frontend to display both the ranking and its justification.

### Preference Management

| Method | Endpoint | Description |
|---|---|---|
| GET | `/recommend/preferences` | Retrieve current user preference profile |
| PUT | `/recommend/preferences` | Update topic_weights, blocked_topics, novelty_preference, quality_threshold |

The `novelty_preference` (0–1) and `quality_threshold` (0–100) fields are stored but not yet consumed during scoring — they represent forward-looking hooks for dynamic weight adjustment.

### Source & Preset Management

| Method | Endpoint | Description |
|---|---|---|
| GET | `/recommend/sources` | List all content sources |
| POST | `/recommend/sources` | Create a new content source |
| GET/PUT/DELETE | `/recommend/sources/{id}` | Individual source CRUD |
| POST | `/recommend/sources/{id}/fetch` | Trigger manual fetch via task queue |
| POST | `/recommend/sources/fetch-all` | Fetch all enabled sources at once |
| GET/POST | `/recommend/presets` | List/create platform presets |

### Interaction History

| Method | Endpoint | Description |
|---|---|---|
| GET | `/recommend/interactions` | Paginated interaction log with action filtering |

### Knowledge Base

| Method | Endpoint | Description |
|---|---|---|
| GET | `/recommend/knowledge` | List saved knowledge items (filterable by category) |
| POST | `/recommend/knowledge?content_id=X` | Save content to knowledge base |
| DELETE | `/recommend/knowledge/{id}` | Remove from knowledge base |

Sources: [apis/recommend.py](apis/recommend.py#L1-L554)

## Knowledge Base: Persistent Content Retention

The `RecommendKnowledge` model serves as a personal reading archive, distinct from the transient recommendation queue. Items saved to the knowledge base retain their original content metadata — title, URL, tags — and additionally support:

- **User notes** (`user_notes`): Free-text annotations added by the user
- **AI summary** (`ai_summary`): Placeholder for automated summarization
- **Key insights** (`key_insights`): Structured JSON array for extracted highlights
- **Category** (`category`): Custom classification taxonomy
- **Access count & timestamp** (`access_count`, `last_accessed_at`): Implicit usage tracking

The knowledge base enforces a unique constraint on `content_id`, preventing duplicate saves of the same content item.

Sources: [core/recommend/models.py](core/recommend/models.py#L99-L135)

## Current Limitations & Architectural Notes

**Single-user assumption**: The entire recommendation module defaults to `user_id = "default"` throughout the API layer, with TODO markers indicating future multi-user authentication integration. The data model supports per-user preferences and interactions, but the controller layer has not yet plumbed the authenticated user context.

**WeChat collector blocking**: The `WechatCollector.fetch()` method calls the synchronous `WxGather.get_Articles()` within a `run_in_executor` shim, but the overall fetch is already wrapped in an async context. This double-async pattern reflects the adapter's transitional architecture.

**Unused preference fields**: The `RecommendPreference` model stores `novelty_preference`, `quality_threshold`, `source_trust`, and `blocked_sources` fields that are not yet consumed in scoring logic. These provide extension points for future weight recalibration or source-level filtering.

**Predictable deduplication**: Content identity is determined solely by URL equality. This works well for RSS and opencli sources where URLs are stable identifiers, but may cause missed deduplication for WeChat articles with transient or parameterized URLs.

Sources: [apis/recommend.py](apis/recommend.py#L83-L103), [core/recommend/models.py](core/recommend/models.py#L68-L98)

## Integration with the Broader System

The recommendation engine connects to surrounding subsystems at three points:

- **[Task Queue: Redis-Backed Queue with WebSocket Status Broadcasting](17-task-queue-redis-backed-queue-with-websocket-status-broadcasting)**: The `ContentTaskQueue` processes async source fetch operations, enabling non-blocking content ingestion that reports progress via WebSocket.
- **[Scheduled Jobs: APScheduler-Based Task Automation](16-scheduled-jobs-apscheduler-based-task-automation)**: The `check_and_fetch_sources()` job integrates into the APScheduler framework for periodic content refreshing.
- **[REST API Layer: Router Structure & Endpoint Design](18-rest-api-layer-router-structure-and-endpoint-design)**: The `/recommend/*` endpoints follow the same response pattern (`success_response`/`error_response`) established in the API base layer, with SQLAlchemy session dependency injection.