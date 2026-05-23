The HTML content filtering subsystem provides a **two-tier cleaning pipeline** that strips unwanted elements from collected WeChat article HTML before storage and display. The first tier applies user-configurable, database-backed per-source filter rules (global or per-public-account); the second tier applies a hardcoded global cleanup set gated by a configuration flag. Together, they ensure that the final rendered content in RSS feeds, web UI, and exports is free of advertisements, navigation bars, interactive widgets, and other irrelevant page furniture.

## Architectural Overview

The filtering architecture follows a **rule-matching → sequential application → fallback cleanup** pattern, where user-defined rules stored in a dedicated database table are matched against the article's source identifier (`mp_id`), applied in priority order, and then optionally followed by a built-in global cleaning step.

```mermaid
flowchart TB
    subgraph "Content Collection Pipeline"
        A[Article HTML Fetched] --> B[fix_images - Proxy Image URLs]
        B --> C{Filter Rules Active?}
    end

    subgraph "Tier 1: Per-Source Filter Rules"
        C -->|Yes| D[Query FilterRule Table<br/>status=1, sorted by priority desc]
        D --> E{Match mp_id?}
        E -->|Global Rule<br/>mp_ids=[]| F[Apply Rule]
        E -->|Per-MP Rule<br/>mp_id in mp_ids| F
        E -->|No Match| G[Skip Rule]
        F --> H[htmltools.clean_html]
        H --> I{More Rules?}
        I -->|Yes| F
        I -->|No| J
    end

    subgraph "Tier 2: Global Config Cleanup"
        J --> K{gather.clean_html?}
        K -->|True| L[Apply Built-in Cleanup]
        L --> M[Remove IDs: activity-name,<br/>meta_content, js_article_bottom_bar...]
        M --> N[Remove Selectors: script, link, head]
        N --> O[Remove Invisible Styles<br/>display:none, aria-hidden]
        O --> P[Remove Common Tags<br/>script, style, comments]
        K -->|False| Q[Skip Global Cleanup]
    end

    P --> R[Cleaned Article HTML]
    Q --> R
```

Sources: [driver/wxarticle.py](driver/wxarticle.py#L506-L542), [apis/filter_rule.py](apis/filter_rule.py#L371-L409)

## The FilterRule Model: Database Schema

Each filter rule is a self-contained row in the `filter_rules` table, carrying both **targeting metadata** (which public account(s) it applies to) and **cleaning instructions** (what to remove and how).

| Column | Type | Purpose |
|---|---|---|
| `mp_id` | `String(255)` | JSON-encoded array of public account IDs; `"[]"` designates a **global rule** |
| `rule_name` | `String(255)` | Human-readable label for the rule |
| `remove_ids` | `JSON` (List[str]) | Element `id` attribute values to find and remove |
| `remove_classes` | `JSON` (List[str]) | Element `class` attribute values to find and remove |
| `remove_selectors` | `JSON` (List[str]) | Arbitrary CSS selectors for targeting elements |
| `remove_attributes` | `JSON` (List[dict]) | Attribute-based removal: `[{name, value?, eq?}]` |
| `remove_regex` | `JSON` (List[str]) | Regex patterns for region-based removal |
| `remove_normal_tag` | `Integer` (0/1) | Whether to strip common HTML boilerplate (`script`, `style`, comments) |
| `status` | `Integer` (1=active, 2=disabled) | Rule enablement flag |
| `priority` | `Integer` | Higher values execute first; rules with equal priority are ordered by creation time |

The `mp_id` field is the linchpin of the multi-tenancy design. It stores a JSON array of public account identifiers; when the array is empty (`"[]"`), the rule is treated as **global** — it applies to every article regardless of source. When it contains one or more MP IDs, the rule only activates for articles originating from those accounts. This design elegantly supports both per-source customization and site-wide defaults from a single model.

Sources: [core/models/filter_rule.py](core/models/filter_rule.py#L1-L28)

## The Rule Matching Engine: Global vs. Per-Source Resolution

The function `get_filter_rules_for_mp(mp_id)` implements the matching logic. It queries all active rules, parses each rule's `mp_id` JSON, and applies a simple two-condition test:

```python
is_global = len(mp_ids) == 0
is_match = is_global or mp_id in mp_ids
```

A rule matches **if and only if** its `mp_ids` array is empty (global) **or** the target `mp_id` appears in the array. Rules that fail the match are silently skipped. Matched rules are returned sorted by `priority` descending — higher-priority rules execute first and their modifications are visible to lower-priority rules in the chain.

This layered matching produces three operational patterns:

| Pattern | `mp_id` Value | Behavior |
|---|---|---|
| **Global only** | `"[]"` | Affects all articles from all sources |
| **Single source** | `"[\"MP_WXS_xxx\"]"` | Affects only one specific public account |
| **Multi-source** | `"[\"MP_WXS_a\", \"MP_WXS_b\"]"` | Affects multiple selected accounts with one rule |
| **Combined** | Mixed global + per-source rules | Global rules apply first (or last, depending on priority), then per-source overrides |

The API endpoint `GET /filter-rules/mp/{mp_id}/active` exposes this matching logic to the frontend, enabling the UI to preview which rules will activate for a given public account.

Sources: [apis/filter_rule.py](apis/filter_rule.py#L274-L368)

## The Cleaning Engine: HtmlTools in Depth

The `HtmlTools` singleton (`htmltools.py`) is the execution backbone. Its `clean_html()` method orchestrates a cascade of removal strategies, each targeting HTML at a different granularity level:

### 1. Element-Level Removal (IDs, Classes, CSS, XPath)

The `remove_html_elements()` method accepts a unified list of selector descriptors, each tagged with a `type` (`id`, `class`, `css`, or `xpath`). It parses the HTML into a BeautifulSoup tree, then iterates through each selector:

- **`id` type**: Uses `soup.find_all(id=selector)` — exact match on the element's `id` attribute
- **`class` type**: Uses `soup.find_all(class_=selector)` — matches elements containing the given class
- **`css` type**: Uses `soup.select(selector)` — full CSS selector syntax for complex targeting like `div.ad-wrapper > li.item`
- **`xpath` type**: Requires `lxml` as an optional dependency; converts the BeautifulSoup tree to lxml, applies the XPath expression, removes matched elements, then converts back to BeautifulSoup

All matched elements are removed via BeautifulSoup's `decompose()` method, which removes the element and all its children from the tree entirely.

### 2. Attribute-Based Removal

The `remove_elements_by_attributes()` method targets elements based on their HTML attributes rather than structural position. Each attribute config is a dictionary with three possible keys:

| Key | Required | Behavior |
|---|---|---|
| `name` | Yes | The attribute name to match (e.g., `"style"`, `"aria-hidden"`, `"data-type"`) |
| `value` | No | If absent, removes all elements that have the attribute regardless of value |
| `eq` | No | If `True`, uses exact match on attribute value; if `False` or absent, uses CSS substring selector `[attr*=value]` |

This is particularly useful for removing elements with invisible styling (`style="display: none"`) or semantic markers (`aria-hidden="true"`), which are common in WeChat article HTML.

### 3. Regex Region Removal

The `remove_html_region()` method uses raw regex with `re.DOTALL | re.IGNORECASE` flags to strip arbitrary text regions from the HTML string. This is the most aggressive strategy — it operates on the raw string level rather than the parsed DOM — and should be used with care. Common use cases include removing script blocks, style tags, and HTML comments (though these are also handled by the `remove_normal_tag` toggle).

### 4. Common Tag Removal

When `remove_normal_tag=True`, the `remove_common_html_elements()` method is invoked. It strips `<script>`, `<style>`, and HTML comments (`<!-- ... -->`) using regex patterns. This is a conservative set — other potentially noisy elements like `<iframe>`, `<nav>`, `<footer>`, and `<aside>` are commented out in the codebase, awaiting user activation if needed.

### 5. Empty Text Element Cleanup

The `remove_empty_text_elements()` method performs a final pass that removes DOM elements containing no visible text content (whitespace-only or empty), while carefully preserving media elements (`img`, `video`, `audio`, `canvas`, `svg`, `iframe`, etc.) that have meaningful visual presence without text.

Sources: [tools/htmltools.py](tools/htmltools.py#L71-L270)

## The Two-Tier Execution Flow

When an article's content is processed, the `clean_article_content()` method in `driver/wxarticle.py` orchestrates both tiers in sequence:

```python
# Tier 1: User-defined per-source rules (database-backed)
html_content = apply_filter_rules(html_content, mp_id)

# Tier 2: Global configurable cleanup (built-in, gated by config flag)
if cfg.get("gather.clean_html", False):
    html_content = htmltools.clean_html(
        html_content,
        remove_ids=['activity-name', 'meta_content', 'js_article_bottom_bar', ...],
        remove_selectors=['link', 'head', 'script'],
        remove_attributes=[
            {'name': 'style', 'value': 'display: none;'},
            {'name': 'style', 'value': 'display:none;'},
            {'name': 'aria-hidden', 'value': 'true'},
        ],
        remove_normal_tag=True
    )
```

**Tier 1 (Per-Source)** uses `apply_filter_rules()` from `apis/filter_rule.py`, which calls `get_filter_rules_for_mp(mp_id)` to fetch matched rules sorted by priority, then applies each rule's `htmltools.clean_html()` parameters sequentially. The filtered HTML output of rule N becomes the input of rule N+1, creating a pipeline effect.

**Tier 2 (Global Config)** applies a hardcoded set of removals that have been empirically determined to be safe for all WeChat articles. This tier is gated by the `gather.clean_html` configuration key (default `False`), allowing operators to disable it entirely if it removes content they wish to preserve.

The separation into two tiers gives operators precise control: **per-source rules** handle source-specific clutter (e.g., custom ad containers for a particular public account), while **the global config tier** handles universal WeChat article cruft (interaction bars, QR code sections, progress bars).

Sources: [driver/wxarticle.py](driver/wxarticle.py#L506-L542), [config.example.yaml](config.example.yaml#L117-L131)

## Content Format Conversion (Post-Filtering)

After filtering, the content may undergo format conversion via `format_content()` for specific output channels:

- **`content_format='text'`**: Strips all HTML tags using BeautifulSoup's `get_text()`, collapsing multiple newlines
- **`content_format='markdown'`**: Strips presentation-only tags (`span`, `font`, `div`, `strong`, `b`), removes inline `style`/`class`/`data-*` attributes, then converts the cleaned HTML to Markdown via the `markdownify` library with ATX heading style
- **`content_format='html'`** (default): Returns the filtered HTML as-is

This conversion is separate from filtering but operates on the filtered output, making the combined pipeline: **fetch → filter → format → deliver**.

Sources: [core/content_format.py](core/content_format.py#L6-L56)

## CRUD API & Frontend Integration

The filter rule system exposes a full RESTful API under the `/wx/filter-rules` prefix:

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/wx/filter-rules` | List rules with optional `mp_id` filter, paginated |
| `GET` | `/wx/filter-rules/{id}` | Retrieve single rule detail with parsed `mp_ids` |
| `GET` | `/wx/filter-rules/mp/{mp_id}/active` | Preview which rules activate for a specific MP |
| `POST` | `/wx/filter-rules` | Create rule (accepts `mp_id` as JSON string, `[]` for global) |
| `PUT` | `/wx/filter-rules/{id}` | Update rule fields via partial patch (`exclude_unset=True`) |
| `DELETE` | `/wx/filter-rules/{id}` | Remove rule permanently |

The frontend (Vue 3 + Arco Design) provides two views: a **list page** (`FilterRuleList.vue`) with per-MP filtering, status toggle, and preview of each rule's config; and a **form page** (`FilterRuleForm.vue`) with dedicated inputs for each removal type — textareas for ID/class/selector/regex lists, a dynamic row editor for attribute filters with name/value/eq columns, and a simple toggle for common tag removal. The `MpMultiSelect` component enables selecting multiple public accounts for a single rule, with a "none selected" state meaning the rule is global.

Sources: [apis/filter_rule.py](apis/filter_rule.py#L14-L271), [web_ui/src/api/filterRule.ts](web_ui/src/api/filterRule.ts#L1-L86), [web_ui/src/views/FilterRuleList.vue](web_ui/src/views/FilterRuleList.vue#L1-L200), [web_ui/src/views/FilterRuleForm.vue](web_ui/src/views/FilterRuleForm.vue#L1-L310)

## Design Decisions & Constraints

**Why database-backed rules instead of config-driven rules?** Rules are dynamic — operators may want to add, remove, or adjust filters without restarting the service. A database model with a CRUD API enables live configuration changes through the Web UI. The trade-off is an extra database query per article processed (mitigated by the lightweight nature of the query and the fact that it only runs once per article, not per request).

**Why BeautifulSoup for DOM manipulation?** BeautifulSoup is a pure-Python library with no C extensions, making it universally deployable. The `lxml` backend is faster but optional; XPath support requires it and gracefully degrades with a warning if unavailable. For the typical volume of a personal RSS aggregator (hundreds to low thousands of articles), BeautifulSoup's performance is adequate.

**Why a two-tier system instead of one unified rule set?** The built-in global cleanup (Tier 2) represents baseline sanitization that every WeChat article needs — removing interaction bars, progress indicators, and QR code sections that are structurally consistent across all public accounts. Database rules (Tier 1) handle the long tail of source-specific customization. Separating them means the baseline never needs to be re-configured per-source, and the baseline can be toggled with a single config flag.

## Next Steps

To understand how filtered content flows through the rest of the system, explore:

- [RSS Feed Generation: Format-Agnostic Caching & Rendering](13-rss-feed-generation-format-agnostic-caching-and-rendering) — How the cleaned HTML is delivered to RSS readers
- [Export System: Article Conversion to Markdown, DOCX, PDF & JSON](22-export-system-article-conversion-to-markdown-docx-pdf-and-json) — How filtered and formatted content is exported
- [Article Content Extraction: Dual-Mode (Web/API) Fetch Engine](12-article-content-extraction-dual-mode-web-api-fetch-engine) — The upstream pipeline that produces the raw HTML before filtering