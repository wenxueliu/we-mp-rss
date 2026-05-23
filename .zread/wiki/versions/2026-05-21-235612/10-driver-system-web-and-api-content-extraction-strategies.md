The driver system is the authentication and content acquisition layer of the WeRSS platform — responsible for establishing and maintaining sessions with the WeChat Official Accounts Platform (MP), extracting article content, and supporting third-party content sources through a pluggable adapter architecture. It operates at the intersection of two fundamental extraction strategies: **browser-based automation** (Playwright) for scenarios requiring full JavaScript rendering and anti-crawler evasion, and **HTTP API-based access** (Requests) for lightweight, direct-data operations. The system's architectural decision hinges on a single boolean configuration flag — `server.auth_web` — that determines which authentication path the entire pipeline follows.

## Dual Authentication Architecture

The authentication subsystem presents a polymorphic interface through `driver/base.py`, which conditionally imports either the Web-based or API-based implementation depending on the `server.auth_web` configuration value. This conditional import pattern is the system's architectural pivot point:

```python
if bool(cfg.get("server.auth_web", False)) == True:
    from driver.wx import WX_API 
    from driver.wx import Wx as WX_InterFace
else:
    from driver.wx_api import WeChat_api as WX_API
    from driver.wx_api import WeChatAPI as WX_InterFace
```

Sources: [driver/base.py](driver/base.py#L1-L11)

This design means that the entire downstream content pipeline operates against a consistent `WX_InterFace` contract regardless of the underlying authentication mechanism. The Web path (`driver/wx.py`) employs a `PlaywrightController` instance — a full browser automation engine — while the API path (`driver/wx_api.py`) uses a `requests.Session` with custom header management and fingerprint generation. Both paths share the same session persistence layer, token storage, and status monitoring infrastructure.

### Authentication Path Comparison

| Aspect | Web Path (`driver/wx.py`) | API Path (`driver/wx_api.py`) |
|--------|--------------------------|-------------------------------|
| **Core Engine** | Playwright (sync) headless browser | `requests.Session` with request headers |
| **QR Code** | Browser-rendered login page, screenshot capture | Page HTML parsing + regex extraction of `loginqrcode` URL |
| **Token Extraction** | DOM evaluation (`localStorage`, `sessionStorage`, URL params) | Cookie-based extraction from redirect response |
| **Concurrency Model** | Thread-local Playwright instances with reference counting | `threading.Lock` for session mutation |
| **Resource Footprint** | Heavy (entire browser process per thread) | Light (HTTP session with cookie jar) |
| **Anti-Detection** | Full fingerprint spoofing, script injection, proxy support | Header randomization, fingerprint UUID generation |
| **Ideal Use Case** | Mobile simulation, JS-heavy pages, anti-crawler circumvented | High-throughput, low-latency, stable network environments |

The Web path's `Wx` class (`driver/wx.py`) implements a state machine over the Playwright browser lifecycle. It manages the login ceremony by navigating to `https://mp.weixin.qq.com/`, capturing the QR code as a static image file (`static/wx_qrcode.png`), polling for scan completion, and extracting the session token from the browser's execution context. Critically, the `switch_account()` method in the Web path demonstrates the system's ability to handle multi-account scenarios — it pauses both the main and content task queues, waits for in-flight tasks to complete (up to 120 seconds), then programmatically clicks the WeChat MP account switcher UI element to rotate to another bound account. This is essential for long-running servers where session expiry across multiple WeChat accounts must be handled gracefully.

The API path's `WeChatAPI` class (`driver/wx_api.py`) is derived from the open-source [wechat-article-exporter](https://github.com/wechat-article/wechat-article-exporter) project. It mimics a browser login flow entirely through HTTP requests: fetching the login page, extracting the QR code URL via regex from the HTML, generating the QR image using PIL, then polling the login status endpoint with the extracted UUID until the user scans the code. The API path uses a `fingerprint` (UUID-based) constant across the session, which is sent as a custom header to maintain state consistency. This approach avoids the overhead of a full browser launch but is more susceptible to WeChat's anti-bot detection mechanisms.

Sources: [driver/wx.py](driver/wx.py#L21-L200), [driver/wx_api.py](driver/wx_api.py#L1-L200)

## Session Persistence & Token Lifecycle Management

Regardless of the authentication path chosen, token and cookie data converge into a unified persistence layer implemented in `driver/token.py`. The token data structure encapsulates four critical fields:

```python
token_data = {
    "token": data.get("token", ""),          # The session token
    "cookie": data.get("cookies_str", ""),    # Serialized cookie string
    "fingerprint": data.get("fingerprint", ""), # Browser/API fingerprint
    "expiry": data.get("expiry", {}),         # Expiry info dict
}
```

Sources: [driver/token.py](driver/token.py#L34-L40)

The persistence strategy uses Redis as the primary store (key: `werss:token:data`) with a local file fallback (`data/wx.lic`) managed by the `Config` class. This dual-store design ensures session survival across service restarts while Redis provides fast, shared-state access for multi-threaded or multi-process deployments. The `store.py` module provides a complementary `KeyStore` class specifically for cookie storage, encrypting the serialized cookie JSON to `data/key.lic` using a `FileCrypto` wrapper with a configurable `lic_key` from the main configuration.

Session validity is monitored through the `success.py` module, which maintains a dual-status signal: an in-memory global `WX_LOGIN_ED` variable (thread-safe via `threading.Lock`) and a Redis key (`werss:login:status`). The `getStatus()` function reads from Redis first and falls back to the in-memory flag, then cross-validates against the stored token's expiry information:

```python
# From driver/success.py - Token expiry validation
if token_data and 'expiry' in token_data and token_data['expiry']:
    expiry = token_data['expiry']
    if 'remaining_seconds' in expiry:
        remaining = expiry['remaining_seconds']
        if remaining is not None and remaining > 0:
            return True
        else:
            print_warning("Token已过期，需要重新登录")
            setStatus(False)
            return False
```

Sources: [driver/success.py](driver/success.py#L32-L68)

The cookie expiry extraction in `driver/cookies.py` implements a priority-based search across well-known WeChat MP session cookies (`slave_sid`, `slave_user`, `bizuin`, `uin`, `pass_ticket`), supporting multiple expiry field name variants (`expires`, `expiry`, `expire`) and value types (Unix timestamps, date strings). When no valid expiry can be determined from the cookies, the system defaults to a 2-hour conservative validity window — ensuring proactive re-authentication rather than allowing silent session invalidation during content collection.

Sources: [driver/cookies.py](driver/cookies.py#L1-L90), [driver/store.py](driver/store.py#L1-L67)

## Content Extraction Pipeline

The article extraction engine is embodied in the `WXArticleFetcher` class (`driver/wxarticle.py`), which operates as a client of the authenticated session established by the authentication subsystem. Its `get_article_content()` method orchestrates a multi-step extraction sequence through the Playwright browser:

1. **Browser Launch**: Starts a new Playwright browser instance (Firefox, Chromium, or WebKit as configured via `BROWSER_TYPE` env), applying proxy settings if enabled
2. **URL Navigation**: Opens the target article URL, optionally routing through a Deno proxy (`proxy.deno_url`) for additional IP rotation
3. **Content Validation**: Checks the page body for error conditions — environment anomaly, content deleted ("该内容已被发布者删除"), content under review ("内容审核中"), or regulatory violation ("违规无法查看")
4. **Metadata Extraction**: Retrieves title (`og:title` meta tag), author (`og:article:author`), description, and cover image (`twitter:image`) via DOM attribute queries
5. **Main Content Retrieval**: Extracts `innerHTML` from the `#js_content` container (the WeChat article body div), with fallback to `#js_article` for alternative layout formats
6. **Image Processing**: Collects all `<img>` elements, preferring `data-src` over `src` (WeChat lazy-loads images), and reconstructs the image list
7. **Timestamp Parsing**: Converts the `#publish_time` element text into a Unix timestamp (milliseconds), supporting ten distinct date format variants including relative date handling for month-day formats
8. **Publisher Info Resolution**: Extracts the official account name (`$("#js_wx_follow_nickname")`), avatar logo URL, and `biz` identifier from `window.biz` or regex matching on the page source

Sources: [driver/wxarticle.py](driver/wxarticle.py#L232-L410)

The extraction pipeline recognizes a special `"DELETED"` content marker that propagates up through the `core/article_content.py` module, which implements the dual-mode fetch engine (Web/API) described in its respective documentation page. This marker triggers deletion handling in the article management layer rather than being treated as a failed fetch.

For content sources beyond WeChat MP, the system employs a **YAML-defined adapter pipeline architecture** stored in the `adapters/` directory. These adapters define a declarative extraction workflow consisting of navigation, JavaScript evaluation, field mapping, and result limiting steps. The Zhihu user posts adapter (`adapters/zhihu/user_posts.yaml`) demonstrates this pattern:

```yaml
pipeline:
  - navigate: https://www.zhihu.com
  - evaluate: |
      (async () => {
        const userToken = ${{ args.user_id | json }};
        // Fetches paginated articles via Zhihu's internal API
        const url = 'https://www.zhihu.com/api/v4/members/' + userToken
          + '/articles?limit=' + reqLimit + '&offset=' + currentOffset;
        const res = await fetch(url, { credentials: 'include' });
        // ...
      })()
  - map:
      title: ${{ item.title | truncate(100) }}
      url: ${{ item.url | default("") }}
      publish_time: ${{ item.publish_time | default("") }}
  - limit: '${{ args.all ? 99999 : args.limit }}'
```

Sources: [adapters/zhihu/user_posts.yaml](adapters/zhihu/user_posts.yaml#L1-L96), [adapters/bilibili/dynamics.yaml](adapters/bilibili/dynamics.yaml#L1-L131)

Each adapter declares its `strategy` (e.g., `cookie`), `browser` requirement flag, argument schema with types and defaults, output column definitions, and the full extraction pipeline. The pipeline's `evaluate` step runs arbitrary async JavaScript within the browser context, enabling access to the page's authenticated fetch API. Template expressions (`${{ args.user_id | json }}`) are substituted at runtime, allowing parameterized queries. This architecture means adding a new content source requires only a YAML file — no Python code changes — making the driver system extensible to any site with a web API accessible from the authenticated browser context.

The `core/wx/base.py` base class `WxGather` provides the orchestration layer that connects the driver's session to the gathering models. Its `Model()` factory method dispatches to one of three gathering strategies based on the `gather.model` configuration: `"app"` (MpsAppMsg — WeChat app message simulation), `"web"` (MpsWeb — web-based list gathering), or the default `"api"` (MpsApi — HTTP API polling). Each model shares the same token, cookie, and proxy infrastructure from the base class, ensuring consistent session handling regardless of the gathering mode.

Sources: [core/wx/base.py](core/wx/base.py#L1-L100)

## Thread Safety & Resource Management

A distinguishing characteristic of the Web-based driver path is its approach to concurrency. The `PlaywrightController` class in `driver/playwright_driver.py` implements **thread-local Playwright instances** to solve a fundamental incompatibility between Python's AsyncIO event loops and Playwright's internal threading model — specifically the greenlet "Cannot switch to a different thread" error that occurs when Playwright contexts are shared across threads.

```python
class PlaywrightController:
    _thread_local = threading.local()
    _global_lock = threading.Lock()
    _thread_ref_counts = {}

    def start_browser(self, ...):
        if not hasattr(PlaywrightController._thread_local, 'driver') or \
           PlaywrightController._thread_local.driver is None:
            PlaywrightController._thread_local.driver = sync_playwright().start()
            PlaywrightController._thread_ref_counts[thread_id] = 0
        PlaywrightController._thread_ref_counts[thread_id] += 1
```

Sources: [driver/playwright_driver.py](driver/playwright_driver.py#L35-L60)

Each thread gets its own `sync_playwright()` instance, with reference counting to ensure the driver is only stopped when all consumers within that thread have finished. The cleanup sequence in `cleanup()` follows a strict ordering — page → context → browser → driver — with explicit `gc.collect()` calls to force release of potentially leaked memory buffers (a known issue with Playwright on Windows). Each stage of cleanup is independently wrapped in try/except blocks, ensuring that a failure to close the page does not prevent the browser from being terminated.

## Browser Selection & Proxy Configuration

The driver supports three browser engines — **Chromium** (default), **Firefox**, and **WebKit** — selected via the `BROWSER_TYPE` environment variable. Each browser receives engine-specific launch arguments:

- **Chromium** receives extensive `--disable-*` flags to suppress automation detection: `--disable-blink-features=AutomationControlled`, `--disable-webrtc` (prevents real IP leakage via WebRTC), `--disable-extensions`, `--disable-plugins`, `--disable-images` (performance optimization), and `--disable-gpu`
- **Firefox** uses `firefox_user_prefs` for configuration: `dom.webdriver.enabled: False`, `media.peerconnection.enabled: False` (WebRTC disable), `privacy.trackingprotection.enabled: True`, and performance tweaks like `browser.cache.disk.enable: True`
- **WebKit** receives minimal arguments and relies primarily on JavaScript injection for anti-detection

The proxy configuration supports dual modes: a standard **HTTP proxy** (`proxy.http_url`) for all browser traffic, and a **Deno proxy** (`proxy.deno_url`) that intercepts article URLs and routes them through `deno_proxy.ts` for additional request transformation. The `_build_proxy_options()` method parses the proxy URL into Playwright's native proxy configuration format, supporting authenticated proxies with username/password extraction.

Sources: [driver/playwright_driver.py](driver/playwright_driver.py#L120-L190), [driver/playwright_driver.py](driver/playwright_driver.py#L330-L380)

## Anti-Crawler System Integration

The driver's anti-crawler capabilities are layered across three complementary components:

1. **`anti_crawler_config.py`** — A configuration data class maintaining randomized pools for User-Agents (desktop and mobile), viewport dimensions, HTTP headers, timezones, locales, hardware concurrency values, device memory, screen properties, and network connection characteristics. The `get_random_*` class methods provide stochastic selection from these pools, adding small random offsets to viewport dimensions to avoid fingerprint clustering.

2. **`anti_crawler_base.js`** — A foundational injection script that masks navigator properties (`webdriver`, `plugins`, `mimeTypes`, `hardwareConcurrency`, `deviceMemory`), screen properties (`colorDepth`, `pixelDepth`), and installs dummy plugin objects to simulate a legitimate browser fingerprint.

3. **`anti_crawler_advanced.js`** / **`anti_crawler_behavior.js`** — Additional scripts for canvas fingerprint randomization (adding sub-pixel noise to `toDataURL` and `measureText` outputs), WebGL vendor string spoofing, permission API hijacking, battery API stubbing, and automated framework property deletion (`__playwright`, `__puppeteer`, `__selenium`, and Chromium-specific `cdc_*` properties).

Sources: [driver/anti_crawler_config.py](driver/anti_crawler_config.py#L1-L239), [driver/anti_crawler_base.js](driver/anti_crawler_base.js#L1-L50)

The `PlaywrightController._apply_anti_crawler_scripts()` method injects these protections as `add_init_script()` calls — ensuring they execute before any page JavaScript, making them invisible to runtime detection. Additionally, it installs behavioral modifications: random click delays (50-150ms) and stochastic mouse event suppression (30% probability), which collectively produce a more human-like interaction pattern that resists behavioral analysis.

## Architectural Summary

```mermaid
flowchart TB
    subgraph Auth["Authentication Layer"]
        direction LR
        CFG{server.auth_web}
        CFG -->|True| WX["driver/wx.py: Wx<br/>Playwright Browser"]
        CFG -->|False| API["driver/wx_api.py: WeChatAPI<br/>requests.Session"]
        WX --> TOKEN["driver/token.py<br/>Token Persistence"]
        API --> TOKEN
        TOKEN --> REDIS[(Redis: werss:token:data)]
        TOKEN --> FILE[(File: data/wx.lic)]
    end

    subgraph Browser["Browser Engine (Playwright)"]
        BROWSER_LAUNCH["PlaywrightController.start_browser()"]
        ANTI["_apply_anti_crawler_scripts()"]
        BROWSER_LAUNCH --> ANTI
        BROWSER_LAUNCH --> PROXY["Proxy Configuration<br/>(HTTP / Deno)"]
    end

    subgraph Extraction["Content Extraction"]
        FETCHER["WXArticleFetcher.get_article_content()"]
        FETCHER --> VALIDATE["Content Validation<br/>(Deleted/Anomaly/Blocked)"]
        VALIDATE --> EXTRACT["Metadata + HTML Extraction<br/>(og:title, #js_content)"]
        EXTRACT --> PARSE["Timestamp Parsing<br/>(10 date formats)"]
        EXTRACT --> MPINFO["Publisher Info Resolution<br/>(biz, name, logo)"]
    end

    subgraph Adapters["Third-Party Sources"]
        ZHIHU["adapters/zhihu/user_posts.yaml"]
        BILI["adapters/bilibili/dynamics.yaml"]
        YAML_PIPELINE["Navigate → Evaluate JS → Map → Limit"]
        ZHIHU --> YAML_PIPELINE
        BILI --> YAML_PIPELINE
    end

    subgraph Gathering["Gathering Models"]
        MODEL{"gather.model"}
        MODEL -->|web| MPSWEB["core/wx/model/web.py"]
        MODEL -->|app| MPSAPP["core/wx/model/app.py"]
        MODEL -->|api| MPSAPI["core/wx/model/api.py"]
    end

    TOKEN --> GATHER_BASE["core/wx/base.py: WxGather"]
    GATHER_BASE --> MODEL
    BROWSER_LAUNCH --> FETCHER
    MPSAPI --> FETCHER
    MPSWEB --> FETCHER
    MPSAPP --> FETCHER
    YAML_PIPELINE --> FETCHER
```

The driver system is designed as a **pluggable transport layer** that abstracts away the complexity of WeChat MP authentication and content acquisition. The conditional import at the entry point, the dual Redis/file persistence, the thread-local browser management, and the YAML-based adapter architecture all serve a single purpose: provide reliable, maintainable access to content that would otherwise be locked behind proprietary login flows and anti-bot countermeasures. This architectural separation means changes to authentication logic, browser configuration, or content source definitions remain isolated within their respective modules — the authentication layer does not care how content is extracted, and the extraction layer does not care how authentication was established.

## Next Steps

This page details the authentication and extraction infrastructure. To understand how the browser is specifically configured to evade WeChat's anti-crawler detection — including the complete JavaScript injection strategy and fingerprint randomization techniques — proceed to [Anti-Crawler & Browser Automation with Playwright](11-anti-crawler-and-browser-automation-with-playwright). For the higher-level orchestration of Web vs. API extraction modes and how they integrate with the article database, see [Article Content Extraction: Dual-Mode (Web/API) Fetch Engine](12-article-content-extraction-dual-mode-web-api-fetch-engine).