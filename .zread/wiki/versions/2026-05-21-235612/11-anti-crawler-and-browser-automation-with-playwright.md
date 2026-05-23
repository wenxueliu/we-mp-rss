WeChat Official Accounts employ sophisticated anti-crawler mechanisms — from `navigator.webdriver` detection and Canvas/WebGL fingerprinting to TLS fingerprint analysis and behavioral pattern recognition. The Shiji system's driver layer addresses this with a **three-tier anti-detection architecture** built on Playwright, combining browser configuration hardening, runtime JavaScript injection, and human behavior simulation to produce an undetectable automated browsing environment.

## Architectural Overview: Three-Layer Defense + Fingerprint Randomization

The anti-crawler subsystem operates as a layered defense stack within the `PlaywrightController` class, augmented by the `AntiCrawlerConfig` for fingerprint randomization and three JavaScript injection files for client-side evasion. The architecture follows a **progressive hardening** pattern — each layer addresses a different category of detection vectors:

```mermaid
flowchart TB
    subgraph Application_Layer["Application Layer"]
        WXArticleFetcher["WXArticleFetcher<br/>(wxarticle.py)"]
        WxAuth["Wx Auth<br/>(wx.py / wx_api.py)"]
    end

    subgraph PlaywrightController["PlaywrightController (playwright_driver.py)"]
        direction TB
        BS["Browser Startup<br/>- Browser selection (firefox/webkit/chromium)<br/>- Launch args / FF prefs<br/>- Proxy configuration"]
        AC["Anti-Crawler Config<br/>- User-Agent randomization<br/>- Viewport randomization<br/>- HTTP header spoofing<br/>- Locale/timezone/permissions"]
        JS["JavaScript Injection<br/>add_init_script() + evaluate()"]
    end

    subgraph JS_Layer["JavaScript Injection Layer"]
        AB["anti_crawler_base.js<br/>Core fingerprint masking"]
        AA["anti_crawler_advanced.js<br/>Detection bypass & randomization"]
        ABH["anti_crawler_behavior.js<br/>Human behavior simulation"]
    end

    subgraph Config_Layer["Configuration Layer"]
        ACC["AntiCrawlerConfig<br/>(anti_crawler_config.py)<br/>- User-Agent pools<br/>- Viewport pools<br/>- Header pools<br/>- Timezone/locale pools"]
    end

    subgraph Storage_Layer["Session & Credential Storage"]
        KS["KeyStore (store.py)<br/>Encrypted file + Redis<br/>Cookie persistence"]
        CT["Cookie expiry (cookies.py)<br/>Session lifecycle detection"]
        TK["Token management (token.py)<br/>Access token extraction"]
    end

    WXArticleFetcher --> PlaywrightController
    WxAuth --> PlaywrightController
    PlaywrightController --> JS_Layer
    PlaywrightController --> Config_Layer
    PlaywrightController --> Storage_Layer
```

Sources: [playwright_driver.py](driver/playwright_driver.py#L1-L60), [anti_crawler_config.py](driver/anti_crawler_config.py#L1-L15)

---

## Layer 1: Browser Configuration Hardening

The first line of defense operates at the **browser launch level** — before any page loads, the browser instance itself is configured to minimize distinguishable automation signatures. `PlaywrightController.start_browser()` takes a single entry point and branches into three distinct browser configurations depending on the `BROWSER_TYPE` environment variable (defaulting to Firefox).

### Browser Selection Matrix

Each browser type exposes a different attack surface for anti-crawler detection, and the system tailors its launch parameters accordingly:

| Browser | Detection Vectors Addressed | Key Configuration Strategy |
|---|---|---|
| **Chromium** | AutomationControlled flags, WebRTC IP leak, GPU fingerprint, site isolation | 14+ launch args targeting `--disable-blink-features=AutomationControlled`, `--disable-webrtc`, `--disable-features=IsolateOrigins` |
| **Firefox** (default) | `dom.webdriver.enabled` flag, WebRTC, telemetry, tracking protection | 10 `firefox_user_prefs` entries; uses preferences model instead of CLI args |
| **WebKit** | Minimal surface — relies on JS injection for evasion | No browser-specific args; anti-detection delegated entirely to runtime scripts |

The browser selection is environment-aware: on Windows, `handle_sigint`, `handle_sigterm`, and `handle_sighup` are explicitly set to `False` to prevent signal-based cleanup conflicts. The `NOT_HEADLESS` environment variable can override headless mode, though on non-Windows systems headless is always forced to `True`.

### Browser-Level Anti-Detection Tactics

**For Chromium**, the launch arguments systematically disable every feature that leaks automation status:

```
--disable-blink-features=AutomationControlled  # Hides the Chrome automation flag
--disable-features=IsolateOrigins,site-per-process  # Prevents site isolation fingerprinting
--disable-webrtc  # Blocks WebRTC — prevents real IP leakage via STUN requests
--disable-extensions, --disable-plugins  # Eliminates extension/plugin enumeration vector
--disable-images  # Accelerates page load (controlled independently via route abort)
--disable-background-networking, --disable-sync, --metrics-recording-only  # No telemetry
--no-first-run, --no-default-browser-check  # Skips first-run UI that real users don't see
--disable-dev-shm-usage  # Avoids /dev/shm resource limits in Docker
--disable-gpu  # Uniform rendering — removes GPU-model-based fingerprint variation
```

**For Firefox**, the same objectives are achieved through `firefox_user_prefs`:

```python
"dom.webdriver.enabled": False,          # Core WebDriver flag
"media.peerconnection.enabled": False,   # WebRTC IP leak prevention
"privacy.trackingprotection.enabled": True,  # Standard user profile
"toolkit.telemetry.enabled": False       # No telemetry — non-automated behavior
```

### Proxy Integration

The `_build_proxy_options()` method parses proxy URLs with full credential support (username/password), masking them in logs via `_mask_proxy_url()`. The proxy is injected into the launch options at the browser level — not at the page or OS level — ensuring all traffic from the browser instance (including WebSocket connections for WebRTC) routes through the proxy. This is critical for WeChat access from Chinese IP ranges and for distributing request load across multiple exit nodes.

Sources: [playwright_driver.py](driver/playwright_driver.py#L62-L190), [playwright_driver.py](driver/playwright_driver.py#L260-L300)

---

## Layer 2: JavaScript Runtime Injection — Fingerprint Masking & Detection Bypass

The second layer operates **after the browser context is created but before any page loads**, using Playwright's `add_init_script()` mechanism. This ensures anti-detection code executes in every frame before the page's own JavaScript, making it impossible for the target page to detect modifications as post-hoc tampering.

The system employs three distinct JavaScript files, each targeting a different category of detection:

### anti_crawler_base.js — Core Fingerprint Masking (226 lines)

This script targets the **fundamental browser fingerprint** — properties that anti-bot systems query to distinguish automated browsers from real users:

| Detection Vector | Bypass Strategy |
|---|---|
| `navigator.webdriver` | Deleted via `delete navigator.__proto__.webdriver` |
| `navigator.mimeTypes` | Replaced with a fake PluginArray containing Chrome PDF plugins |
| `navigator.hardwareConcurrency` | Randomized to 4–12 cores |
| `navigator.deviceMemory` | Randomized to 4GB or 8GB |
| `screen.colorDepth` / `pixelDepth` | Hardcoded to 24 (standard real display) |
| **Canvas fingerprint** | `toDataURL` overridden: adds ±2% random pixel noise to 98% of pixels |
| **WebGL fingerprint** | `getParameter(37445/37446)` returns Intel vendor/renderer strings |
| **Chrome runtime API** | Complete `chrome.runtime` facade with `onConnect`, `onMessage`, `sendMessage`, `getManifest` |
| `performance.memory` | If absent, creates with randomized heap sizes |
| `navigator.languages` | Set to `['zh-CN', 'zh', 'en']` — matches WeChat ecosystem |
| **Timezone** | `Date.prototype.getTimezoneOffset` returns -480 (UTC+8 Beijing) |
| **Automation CDP leaks** | Deletes `window.cdc_adoQpoasnfa76pfcZLmcfl_*` properties |
| `Function.prototype.toString` | Returns native code signature for `webdriver` function |

The Canvas fingerprint protection is particularly sophisticated — it applies statistical noise at sub-2% density, which is enough to break cross-session fingerprint matching while being visually imperceptible:

```javascript
for (let i = 0; i < imageData.data.length; i += 4) {
    if (Math.random() > 0.98) {
        imageData.data[i] = Math.floor(Math.random() * 256);
        imageData.data[i + 1] = Math.floor(Math.random() * 256);
        imageData.data[i + 2] = Math.floor(Math.random() * 256);
    }
}
```

Sources: [anti_crawler_base.js](driver/anti_crawler_base.js#L1-L226)

### anti_crawler_advanced.js — Detection Bypass & Fingerprint Randomization (401 lines)

While the base script provides static masking, the advanced script implements a **class-based detection bypass system** (`AntiDetectionBypass`) that targets specific bot-detection frameworks:

| Module | Target Frameworks | Technique |
|---|---|---|
| `bypassSeleniumDetection()` | Selenium IDE, WebDriver IO | Deletes 12+ Selenium-specific properties (`__driver_evaluate`, `__webdriver_evaluate`, `__selenium_evaluate`, `_Selenium_IDE_Recorder`, etc.) |
| `bypassWebDriverDetection()` | Generic WebDriver scans | Overrides `navigator.webdriver` getter, wraps `window.navigator` to strip `webdriver` prop |
| `bypassPhantomDetection()` | PhantomJS legacy detectors | Sets `callPhantom`, `_phantom`, `phantom` to `undefined` |
| `bypassHeadlessDetection()` | Headless Chrome/FF checks | Creates full `chrome.runtime` if absent, fakes `navigator.headless` to `false` |
| `browserFingerprintRandomization()` | Per-session fingerprint correlation | Randomizes User-Agent suffix, adds sub-1% Canvas noise via `getContext` override |
| `networkSpoofing()` | Request timing analysis | Adds random 0–100ms delays to 10% of `fetch()` calls, inserts extra headers |
| `timingAttackPrevention()` | Performance API timing fingerprint | Overrides `performance.now()` with noise injection |

The network spoofing module is a clever anti-forensic measure — by adding random delays to a subset of network requests, the script breaks timing-based correlation patterns that anti-bot systems use to identify automated traffic:

```javascript
const originalFetch = window.fetch;
window.fetch = function(url, options = {}) {
    if (Math.random() > 0.9) {
        return new Promise(resolve => {
            setTimeout(() => resolve(originalFetch(url, options)), Math.random() * 100);
        });
    }
    return originalFetch(url, options);
};
```

Sources: [anti_crawler_advanced.js](driver/anti_crawler_advanced.js#L1-L200)

### anti_crawler_behavior.js — Human Behavior Simulation (271 lines)

The most sophisticated layer simulates **genuine human interaction patterns** through a `BehaviorSimulator` class that hooks into DOM events and creates realistic user activity:

| Behavior | Simulation Technique | Detection Vector Addressed |
|---|---|---|
| **Mouse movement** | Hooks `mousemove`, introduces random pauses every 10+ movements, adds sub-pixel trajectory noise | Sites that track mouse jerkiness vs. human smoothness |
| **Scrolling** | Monitors `scroll` events, adds random 10px overshoot/undershoot, simulates bottom-of-page bounce-back (30% probability) | Scroll pattern analysis — bots scroll in straight linear paths |
| **Auto-scroll** | Triggers smooth scroll every ~5 seconds of inactivity (80% probability) | Prevents detection via zero-scroll activity timeout |
| **Keyboard activity** | Wraps `addEventListener('click', ...)` with 30–180ms random delay; injects random `Tab`, `Shift`, `Control` keypresses every ~8 seconds | Reaction time analysis — bots have sub-10ms click-to-action latency |
| **Focus behavior** | Simulates user distraction: 20% chance of temporary blur/refocus on `focusin`; 5% chance of `visibilitychange` events every 15 seconds | Visibility API tracking — real users alt-tab |
| **Human delays** | `querySelector` override adds 10–60ms busy-wait delay on 10% of calls | DOM access timing fingerprint |
| **Mouse hover** | Randomly hovers over `<a>`, `<button>`, `[onclick]` elements | Interaction diversity — bots only interact with target elements |

The scroll bounce-back simulation is particularly illustrative of the system's design philosophy — it doesn't simulate generic scrolling, but the specific behavioral pattern of a user reaching the bottom of an article and scrolling slightly back up to re-read:

```javascript
if (window.scrollY + window.innerHeight > document.body.scrollHeight - 100) {
    if (Math.random() > 0.7) {
        setTimeout(() => {
            window.scrollTo(window.scrollX, window.scrollY - Math.random() * 50);
        }, Math.random() * 500);
    }
}
```

Sources: [anti_crawler_behavior.js](driver/anti_crawler_behavior.js#L1-L200)

### Inline Script Injection in PlaywrightController

Beyond loading these dedicated JS files, the `PlaywrightController._apply_anti_crawler_scripts()` method injects an additional inline script (~150 lines) that covers vectors requiring Python-side orchestration:

- **WebRTC full disable**: Sets `window.RTCPeerConnection` and `window.webkitRTCPeerConnection` to `undefined` (beyond just disabling media — prevents STUN/DNS leak entirely)
- **Canvas fingerprint anti-detection**: Special handling for 220×30 canvases (known fingerprint dimension), returns a blank base64 PNG for these specific captures
- **AudioContext fingerprint nullification**: `createAnalyser().getFloatFrequencyData()` returns uniform random noise (-100 to -50 dB) instead of real frequency data, breaking audio fingerprinting
- **WebGL2 support**: Extends WebGL fingerprint protection to `WebGL2RenderingContext` (the advanced script only covers WebGL1)
- **Font fingerprint obfuscation**: `measureText()` adds ±0.05px random offset to text metrics, preventing font enumeration via width measurement
- **Permissions API override**: Short-circuits `navigator.permissions.query('notifications')` to return the actual permission state instead of the default `prompt`
- **Battery API neutralization**: Returns a static "charging/100%" state via `getBattery()`
- **Network Information API**: Hardcodes `effectiveType: '4g'`, `downlink: 10` — consistent with desktop connections
- **Framework trace cleanup**: Deletes 14 known automation properties (`__playwright`, `__puppeteer`, `__selenium`, `cdc_adoQpoasnfa76pfcZLmcfl_*`, etc.)

A second `evaluate()` call adds human delay to click events and introduces `stopImmediatePropagation()` randomness on 30% of mouse moves — ensuring that even mouse events generated by Playwright's own `page.click()` carry human-like latencies.

Sources: [playwright_driver.py](driver/playwright_driver.py#L370-L460)

---

## Layer 3: Fingerprint Randomization via AntiCrawlerConfig

While the JavaScript layers focus on hiding automation, the `AntiCrawlerConfig` class (in `anti_crawler_config.py`) focuses on **introducing controlled variability** into the browser profile. This prevents the system from presenting the same fingerprint across sessions — which would make it trivially identifiable even if each individual session is undetectable.

The configuration class maintains **pool-based randomization** for every browser attribute:

```mermaid
flowchart LR
    subgraph Pools["Fingerprint Randomization Pools"]
        UA["User-Agent Pool<br/>5 desktop + 4 mobile variants"]
        VP["Viewport Pool<br/>6 desktop + 7 mobile resolutions"]
        HP["Header Pool<br/>3 accept variants + 3 language variants"]
        TP["Timezone/Locale Pool<br/>4 timezones + 3 locales"]
        SP["Screen Properties Pool<br/>6 resolutions + DPR variants"]
    end
    
    subgraph Output["Per-Session Browser Profile"]
        R1["Random User-Agent"]
        R2["Random Viewport (±20px)"]
        R3["Random Headers"]
        R4["Random Timezone/Locale"]
        R5["Random Screen + DPR"]
        R6["Random CPU (4-12 cores)"]
        R7["Random Memory (4/8/16 GB)"]
        R8["Random Color Scheme"]
        R9["Random Permissions"]
    end
    
    UA --> R1
    VP --> R2
    HP --> R3
    TP --> R4
    SP --> R5
    Pools --> R6
    Pools --> R7
    Pools --> R8
    Pools --> R9
```

Each randomization method returns a single value from its pool, with additional **jitter** applied:

| Attribute | Pool Size | Jitter | Range |
|---|---|---|---|
| User-Agent | 5 (desktop) / 4 (mobile) | None — full string replacement | Chrome 119-120, Firefox 121, Safari 17.1-17.2 |
| Viewport width | 6 / 7 | ±20px random offset | Desktop: 1280–1920; Mobile: 360–414 |
| Viewport height | 6 / 7 | ±20px random offset | Desktop: 720–1080; Mobile: 640–915 |
| Device scale factor | 4 values | Fixed choice | 1.0, 1.25, 1.5, 2.0 |
| CPU cores | Uniform integer | `random.randint(4, 12)` | 4–12 |
| Device memory | 3 values | Fixed choice | 4, 8, 16 GB |
| Timezone | 4 values | Fixed choice | Asia/Shanghai, Asia/Beijing, Asia/Hong_Kong, Asia/Taipei |
| Locale | 3 values | Fixed choice | zh-CN, zh-TW, zh-HK |
| Color scheme | 3 values | Fixed choice | light, dark, no-preference |
| Connection type | 3 values + parameters | Random RTT (50–300ms), downlink (1–50 Mbps) | 4g, 3g, 2g |

The viewport jitter is a subtle but important touch — anti-fingerprinting systems assume viewport dimensions are exact, and the ±20px offset breaks exact matching without being large enough to trigger layout-based detection.

**Environment variable overrides** control which anti-crawler subsystems are active:

| Variable | Default | Purpose |
|---|---|---|
| `ENABLE_STEALTH` | `true` | Controls browser config hardening (Layer 1) |
| `ENABLE_BEHAVIOR_SIMULATION` | `true` | Controls human behavior JS injection (Layer 2 behavior) |
| `ENABLE_ADVANCED_DETECTION` | `true` | Controls advanced bypass scripts (Layer 2 advanced) |
| `DETECTION_SENSITIVITY` | `0.8` | Probability threshold for certain randomization triggers |
| `RANDOM_DELAY_MIN` / `RANDOM_DELAY_MAX` | `100` / `500` | Range for human delay simulation (milliseconds) |

Sources: [anti_crawler_config.py](driver/anti_crawler_config.py#L1-L239)

---

## Thread Safety & Resource Lifecycle Management

A critical architectural challenge in the anti-crawler system is **Playwright's thread-unsafe nature** — Playwright's `sync_api` is not designed for concurrent access from multiple threads, yet the Shiji system runs article fetching, authentication, and queue processing in parallel threads.

The `PlaywrightController` solves this with a **thread-local singleton pattern**:

```mermaid
flowchart TB
    subgraph Threads["Thread Access Pattern"]
        T1["Thread 1<br/>WXArticleFetcher"]
        T2["Thread 2<br/>Wx Auth"]
        T3["Thread 3<br/>Queue Processor"]
    end

    subgraph TLS["Thread-Local Storage"]
        TL1["threading.local()<br/>Thread 1 → driver_1"]
        TL2["threading.local()<br/>Thread 2 → driver_2"]
        TL3["threading.local()<br/>Thread 3 → driver_3"]
    end

    subgraph RefCount["Reference Counting"]
        RC1["Thread 1 ref count<br/>Incremented on start_browser()<br/>Decremented on cleanup()"]
        RC2["Thread 2 ref count"]
        RC3["Thread 3 ref count"]
    end

    T1 -->|"start_browser()"| TL1
    T2 -->|"start_browser()"| TL2
    T3 -->|"start_browser()"| TL3
    TL1 --> RC1
    TL2 --> RC2
    TL3 --> RC3
```

Key aspects of the thread-safe design:

1. **`_thread_local`**: A `threading.local()` instance stores one `playwright` driver per thread. Each call to `start_browser()` creates a new Playwright driver instance for the calling thread if one doesn't exist.

2. **Reference counting**: `_thread_ref_counts` (a class-level dict keyed by thread ID) tracks how many `PlaywrightController` instances reference each thread's driver. The driver is only stopped when the last reference is cleaned up.

3. **`_global_lock`**: A class-level `threading.Lock()` protects access to `_thread_local` and `_thread_ref_counts`, preventing race conditions during concurrent `start_browser()` and `cleanup()` calls.

4. **Graceful cleanup**: The `cleanup()` method closes `page`, `context`, and `browser` individually (each wrapped in try/except), introduces 100ms delays between close operations to avoid Playwright's known `memoryview` buffer issues on Windows, runs `gc.collect()` twice, and only then decrements the reference count and potentially stops the thread's Playwright driver.

5. **Event loop policy**: On Windows, `asyncio.set_event_loop_policy(WindowsProactorEventLoopPolicy())` is set before starting the Playwright driver, preventing I/O completion port conflicts.

This design ensures that `PlaywrightController` instances can be shared across threads without synchronization issues — a common pain point in Playwright applications.

Sources: [playwright_driver.py](driver/playwright_driver.py#L30-L60), [playwright_driver.py](driver/playwright_driver.py#L480-L632)

---

## Cookie & Session Management

The anti-crawler system extends beyond evasion into **session persistence** — maintaining login state across container restarts and browser instances. The cookie subsystem has three components:

### KeyStore — Encrypted Cookie Persistence

The `KeyStore` class (`store.py`) provides dual-backend storage for cookies:

- **Primary**: Redis (key `werss:key_store:cookies`) for fast access across processes
- **Fallback**: Encrypted local file (`data/key.lic`) for resilience when Redis is unavailable

Encryption uses `FileCrypto` with a configurable license key from `cfg.get("safe.lic_key")`, defaulting to `"store.csol.store.werss"`. Cookies are serialized as JSON, with `.qq.com` domain cookies filtered out (they contain session-specific data that shouldn't be persisted).

### Cookie Expiry Detection

The `cookies.py` module implements a **priority-based expiry detection algorithm** that searches cookies for session lifetime information:

1. Searches priority cookies in order: `slave_sid` → `slave_user` → `bizuin` → `uin` → `pass_ticket`
2. Checks multiple expiry field names: `expires`, `expiry`, `expire`
3. Handles three value types: Unix timestamps (int/float), digit strings, and date strings (RFC 1123, ISO 8601)
4. Falls back to a default 2-hour expiry if no cookie contains expiration data

The `success.py` module uses this expiry information to validate login status — `getStatus()` checks both the Redis login flag and the token's `remaining_seconds`, automatically setting status to `False` if the token has expired.

Sources: [store.py](driver/store.py#L1-L67), [cookies.py](driver/cookies.py#L1-L90), [success.py](driver/success.py#L1-L90)

---

## Integration with the Content Collection Pipeline

The anti-crawler system is consumed primarily by two components:

### WXArticleFetcher (wxarticle.py)

The article fetching class instantiates `PlaywrightController` during `__init__()` and uses the started browser to:

1. Navigate to WeChat article URLs with full anti-detection protection
2. Extract the `__biz` parameter from URL query strings or page source
3. Decode the base64 article ID from the URL path
4. Parse page content via BeautifulSoup for article body extraction
5. Handle timestamp conversion for WeChat's varied date formats (`%Y年%m月%d日 %H:%M`, `%m月%d日` with smart year inference)

The `FixArticle()` method demonstrates end-to-end usage — it takes a list of article URLs, calls `get_article_content()` on each (which uses the Playwright-driven browser), and updates the database via the `UpdateArticle` job.

### Wx Authentication (wx.py / wx_api.py)

The WeChat authentication flow uses `PlaywrightController` to:

1. Navigate to `https://mp.weixin.qq.com/` for QR code login
2. Monitor page state to detect successful scans
3. Extract session tokens from URL parameters, localStorage, sessionStorage, or cookies
4. Handle account switching by pausing task queues, clicking the account panel, selecting an alternative account, and re-authenticating

The `switch_account()` method in `wx.py` demonstrates the system's production hardening — before performing any browser operations, it stops the main and content task queues, waits up to 120 seconds for in-flight tasks to complete, then proceeds with the account switch. This prevents session invalidation from affecting ongoing article fetches.

Sources: [wxarticle.py](driver/wxarticle.py#L1-L80), [wx.py](driver/wx.py#L1-L120)

---

## Cross-Reference & Next Steps

The anti-crawler subsystem is the foundation for all browser-based content extraction. To understand how the protected browser session is used for content retrieval:

- [Driver System: Web & API Content Extraction Strategies](10-driver-system-web-and-api-content-extraction-strategies) — The broader driver architecture that includes both the Playwright-based web driver and API-based extraction
- [Article Content Extraction: Dual-Mode (Web/API) Fetch Engine](12-article-content-extraction-dual-mode-web-api-fetch-engine) — How `WXArticleFetcher` uses the Playwright session to extract and parse article content
- [Authentication: JWT Tokens & AK/SK Access Key System](9-authentication-jwt-tokens-and-ak-sk-access-key-system) — The token management layer that sits above the browser session
- [Environment Exception Tracking & Error Diagnosis](26-environment-exception-tracking-and-error-diagnosis) — How browser-related errors (missing Firefox, proxy failures) are tracked for diagnostic visibility