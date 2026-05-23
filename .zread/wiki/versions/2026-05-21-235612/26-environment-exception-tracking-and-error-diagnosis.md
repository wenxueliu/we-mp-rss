The Environment Exception Tracking system provides **real-time monitoring and diagnostic visibility** into WeChat article collection failures caused by platform environmental blocks. When the Playwright-based content fetcher encounters WeChat's anti-crawler challenge page (displaying "当前环境异常，完成验证后即可继续访问"), the system automatically records the incident with multi-dimensional granularity — then surfaces this data through a dedicated REST API and an admin-only Vue 3 dashboard. This page documents the complete data pipeline: from the detection trigger in the driver layer, through Redis-backed statistical aggregation, to the visual frontend interface.

---

## System Architecture

The exception tracking system follows a **passive recording → active querying** pattern. It does not poll for errors; instead, exceptions are recorded at the point of failure in the content collection pipeline, and statistics are computed on-demand from Redis counters.

```mermaid
flowchart LR
    subgraph Detection["Detection Layer"]
        A[WXArticleFetcher<br/>driver/wxarticle.py] --> B{Body contains<br/>"environment exception"?}
        B -->|Yes| C[record_env_exception<br/>core/redis_client.py]
    end
    
    subgraph Storage["Redis Storage Layer"]
        C --> D[Daily Total Counter<br/>werss:env_exception:total:{date}]
        C --> E[URL Hash Map<br/>werss:env_exception:url:{date}]
        C --> F[MP Hash Map<br/>werss:env_exception:mp:{date}]
        C --> G[Recent Logs List<br/>werss:env_exception:logs]
    end
    
    subgraph Query["Query Layer"]
        H[get_env_exception_stats<br/>core/redis_client.py] --> D & E & F & G
        I[clear_env_exception<br/>core/redis_client.py] --> F & E & D
    end
    
    subgraph API["REST API Layer"]
        J[GET /env-exception/stats<br/>apis/env_exception.py] --> H
        K[GET /env-exception/today<br/>apis/env_exception.py] --> H
    end
    
    subgraph Frontend["Frontend Layer"]
        L[EnvExceptionStats.vue<br/>web_ui/src/views] --> J & K
        M[envException.ts<br/>web_ui/src/api] --> J & K
    end
    
    subgraph Recovery["Recovery Path"]
        N[jobs/mps.py<br/>on collection success] --> I
    end
```

The diagram above illustrates the four-layer architecture: detection at the Playwright driver level triggers Redis writes; the `RedisClient` singleton manages atomic pipeline transactions; REST API endpoints serve aggregated data; and the Vue 3 dashboard visualizes it for administrators. A **recovery path** exists — when a scheduled job successfully collects articles from a previously-failing MP, it automatically clears that MP's exception records.

Sources: [redis_client.py](core/redis_client.py#L90-L135), [wxarticle.py](driver/wxarticle.py#L270-L295), [env_exception.py](apis/env_exception.py#L1-L71)

---

## Detection Trigger: Where Exceptions Are Recorded

The recording entry point resides in `WXArticleFetcher`, the Playwright-based article content extractor. After navigating to a WeChat article URL, the driver reads the page body text content. If it detects the substring `"当前环境异常，完成验证后即可继续访问"`, the fetcher:

1. Clears the `content` field in the article info dictionary
2. Calls `record_env_exception(url, mp_name, mp_id)` with the current URL — note that `mp_name` and `mp_id` are passed as empty strings at this trigger point due to the low-level nature of the detection
3. Pauses execution via `Wait(tips=...)` to signal the operator
4. Raises an `Exception` to propagate the failure up the call stack

```python
# driver/wxarticle.py (lines 278-290) — simplified
body = page.locator("body").text_content().strip()
info["content"] = body

if "当前环境异常，完成验证后即可继续访问" in body:
    info["content"] = ""
    record_env_exception(url=url, mp_name="", mp_id="")
    Wait(tips="当前环境异常，完成验证后即可继续访问")
    raise Exception("当前环境异常，完成验证后即可继续访问")
```

This is a **best-effort detection** — it pattern-matches a specific Chinese error string rendered by WeChat's WAF (Web Application Firewall). If WeChat changes the phrasing of this challenge page, the detection would silently miss the exception. The same method also detects `"该内容已被发布者删除"`, `"内容审核中"`, and `"该内容暂时无法查看"` — though only the environment exception case triggers Redis recording.

Sources: [wxarticle.py](driver/wxarticle.py#L270-L295)

---

## Redis Data Model: Multi-Dimensional Statistical Storage

The `RedisClient` class (a singleton) manages four distinct Redis keys for each exception event, all within a single **pipeline transaction** to ensure atomicity. The design uses **TTL-based expiration** to automatically purge stale data.

| Redis Key Pattern | Data Structure | Purpose | TTL | Example Value |
|---|---|---|---|---|
| `werss:env_exception:total:{date}` | String (counter) | Daily total exception count | 30 days | `42` |
| `werss:env_exception:url:{date}` | Hash (URL → timestamp) | Per-URL exception tracking | 30 days | `{"url1": "2024-01-15 10:30:00", ...}` |
| `werss:env_exception:mp:{date}` | Hash (MP_ID → count) | Per-MP exception aggregation | 30 days | `{"MP_WXS_abc": 15, ...}` |
| `werss:env_exception:logs` | List (JSON strings) | Recent exception log (capped at 1000) | 7 days | `[{"url":"...", "mp_name":"...", ...}]` |

The **pipeline transaction** executes all four operations atomically: incrementing the daily counter, updating the URL hash, incrementing the MP hash, and pushing to the log list. The log list is trimmed to the most recent 1000 entries after each push (`LTRIM`), preventing unbounded growth.

```python
# core/redis_client.py (lines 114-133) — conceptual flow
pipe = self._client.pipeline()

# 1. Total daily counter
pipe.incr(f"werss:env_exception:total:{today}")
pipe.expire(f"werss:env_exception:total:{today}", 86400 * 30)

# 2. URL-dimension (hash)
pipe.hset(f"werss:env_exception:url:{today}", url, timestamp)
pipe.expire(f"werss:env_exception:url:{today}", 86400 * 30)

# 3. MP-dimension (hash, conditional on mp_id presence)
if mp_id:
    pipe.hincrby(f"werss:env_exception:mp:{today}", mp_id, 1)
    pipe.expire(f"werss:env_exception:mp:{today}", 86400 * 30)

# 4. Recent logs (capped list)
pipe.lpush(f"werss:env_exception:logs", str(log_data))
pipe.ltrim(f"werss:env_exception:logs", 0, 999)
pipe.expire(f"werss:env_exception:logs", 86400 * 7)

pipe.execute()
```

**Critical design decision**: the log key (`werss:env_exception:logs`) has a **7-day TTL** while counter keys have **30-day TTLs**. This means detailed log records expire faster than aggregated statistics — a sensible trade-off between storage efficiency and historical trend analysis. When the `mp_id` is empty (as happens in the current driver trigger), the MP hash counter is simply skipped, leaving that dimension empty.

Sources: [redis_client.py](core/redis_client.py#L90-L145), [redis_client.py](core/redis_client.py#L153-L207)

---

## Recovery Path: Clearing Exceptions on Successful Collection

The system includes a **self-healing mechanism**: when a scheduled collection job successfully retrieves articles from a previously-failing MP, it proactively clears that MP's exception records.

In `jobs/mps.py`, after a successful `do_job` execution (where `success=True` and `count > 0`), the code calls:

```python
clear_env_exception(mp_id=mp.id)
```

The `clear_env_exception` method in `RedisClient` performs the inverse of recording:

1. Reads the current exception count for the given `mp_id` from the MP hash
2. **Decrements** the daily total counter by that amount (not set to zero — accounts for other concurrent exceptions)
3. **Removes** the MP entry from the hash
4. Optionally removes individual URL entries if a `url` parameter is provided

This operation also uses a **pipeline transaction** to maintain atomicity. The effect is that an MP that has recovered from environmental blocks will gradually disappear from the exception dashboard — giving operators a clean signal that the issue is resolved.

Sources: [redis_client.py](core/redis_client.py#L209-L271), [mps.py](jobs/mps.py#L88-L92)

---

## REST API: Querying Exception Statistics

Two API endpoints are exposed under the `/api/env-exception` prefix, both protected by authentication middleware (`get_current_user_or_ak`).

| Endpoint | Method | Parameters | Description |
|---|---|---|---|
| `/api/env-exception/stats` | GET | `date` (optional, format YYYY-MM-DD, default today) | Get exception stats for a specific date |
| `/api/env-exception/today` | GET | None (shorthand) | Get today's exception stats |

Both endpoints delegate to `get_env_exception_stats(date)` in `core/redis_client.py`, which queries all four Redis keys for the given date and returns a unified response structure:

```python
{
    "date": "2024-01-15",
    "total": 42,              # Daily total counter
    "urls": {                 # URL → timestamp mapping
        "https://...": "2024-01-15 10:30:00"
    },
    "mp_stats": {             # MP_ID → count mapping
        "MP_WXS_abc": "15"
    },
    "recent_logs": [          # Recent log entries (up to 100)
        '{"url":"...", "mp_name":"...", "timestamp":"..."}'
    ]
}
```

When Redis is unreachable or the connection fails during query, the method returns a **graceful default** — all-zero counters with the requested date — rather than raising an error. This ensures the frontend never sees a 500 error when Redis is temporarily down.

The router is registered in `web.py` as `env_exception_router` with the prefix `/env-exception`:

```python
# web.py line 104
api_router.include_router(env_exception_router)
```

Sources: [env_exception.py](apis/env_exception.py#L1-L71), [redis_client.py](core/redis_client.py#L288-L298), [web.py](web.py#L104)

---

## Frontend: Admin Dashboard for Exception Visualization

The Vue 3 frontend provides a dedicated admin page at `/env-exception` (lazy-loaded with `admin` permission requirement).

### Component Architecture

The `EnvExceptionStats.vue` component (built with Arco Design Vue) consists of four card sections:

```
┌─────────────────────────────────────────────────────┐
│  Environment Exception Statistics  (header)         │
├─────────────────────────────────────────────────────┤
│  [Date Picker]  [Query]  [Today]  [Refresh]         │
├─────────────────────────────────────────────────────┤
│  Overview Cards                                      │
│  ┌──────────────┐  ┌──────────────┐                 │
│  │ Total: 42    │  │ URLs: 15     │                 │
│  │ (red if >0)  │  │              │                 │
│  └──────────────┘  └──────────────┘                 │
├─────────────────────────────────────────────────────┤
│  MP Exception Table (sortable by count)             │
│  │ MP_ID          │ Count │ Percentage │            │
│  │ MP_WXS_abc     │  15   │  35.71%    │ [red]     │
│  │ MP_WXS_def     │   8   │  19.05%    │ [orange]  │
│  └────────────────┴───────┴────────────┘            │
├─────────────────────────────────────────────────────┤
│  Exception URL Table (paginated)                    │
│  │ URL (clickable)           │ Timestamp            │
│  │ https://mp.weixin.qq...   │ 2024-01-15 10:30    │
│  └───────────────────────────┴──────────────────────┘
└─────────────────────────────────────────────────────┘
```

### Visual Severity Indicators

The component implements a **color-coded severity system** for MP exception counts:

| Exception Count | Tag Color | Interpretation |
|---|---|---|
| > 10 | Red | High frequency — suspected blocked or restricted account |
| > 5 | Orange | Moderate frequency — requires investigation |
| ≤ 5 | Blue | Low frequency — possibly transient environmental issue |

### API Client Layer

The `envException.ts` API module wraps both endpoints with TypeScript interfaces and **defensive error handling**. On any network or API error, it returns a default zero-value response rather than propagating the exception — ensuring the UI never crashes due to a failed stats query.

```typescript
// web_ui/src/api/envException.ts (conceptual)
export const getEnvExceptionStats = async (date?: string): Promise<EnvExceptionStats> => {
  try {
    const response = await http.get('wx/env-exception/stats', { params: { date } })
    return { date: data.date, total: data.total || 0, ... }
  } catch (error) {
    return { date: today, total: 0, urls: {}, mp_stats: {}, recent_logs: [] }
  }
}
```

Sources: [EnvExceptionStats.vue](web_ui/src/views/EnvExceptionStats.vue#L1-L332), [envException.ts](web_ui/src/api/envException.ts#L1-L71), [router/index.ts](web_ui/src/router/index.ts#L153-L161)

---

## Redis Connection Resilience

The `RedisClient` singleton implements a **lazy initialization** pattern with automatic reconnection. During construction, it tests connectivity via `ping()` and gracefully degrades if Redis is unavailable — logging specific error types (connection refused, authentication failure, timeout) with actionable diagnostic messages.

```python
# core/redis_client.py — initialization fallback
if not redis_url:
    print_info("Redis URL未配置，统计功能将禁用")
    return

try:
    self._client = redis.from_url(redis_url, decode_responses=True, ...)
    self._client.ping()
except redis.exceptions.ConnectionError:
    print_error("Redis连接失败 - 无法连接到Redis服务")
    print_error("  运行诊断: python diagnose_redis.py")
    self._client = None
```

The `reconnect()` method attempts to re-establish the connection on-the-fly. Both `record_env_exception()` and `get_env_exception_stats()` call `reconnect()` when they detect a disconnected state, allowing the system to recover automatically after a Redis restart without requiring a full application restart.

Sources: [redis_client.py](core/redis_client.py#L30-L88)

---

## Data Retention & Lifecycle

| Data Type | Retention | Eviction Mechanism |
|---|---|---|
| Daily total counters | 30 days | Redis TTL (`EXPIRE`) |
| URL hash maps | 30 days | Redis TTL (`EXPIRE`) |
| MP hash maps | 30 days | Redis TTL (`EXPIRE`) |
| Recent log entries | 7 days | Redis TTL (`EXPIRE`) |
| Log list capacity | 1000 entries max | `LTRIM` on each push |

The 30-day retention for counters and 7-day for logs represents a **pragmatic trade-off**: long enough to identify weekly or monthly anomaly patterns, short enough to prevent Redis memory bloat in high-traffic scenarios.

---

## Diagnostic Workflow

For operators troubleshooting WeChat environment blocks, the recommended workflow is:

1. **Check the dashboard**: Navigate to `/env-exception` in the Web UI — if Redis is misconfigured, the dashboard will show all zeros with a quiet default (no error visible)
2. **Verify Redis connectivity**: Run `python diagnose_redis.py` from the project root if the dashboard shows no data despite known collection failures
3. **Examine MP-level patterns**: Sort the MP table by count descending — a single MP with 50+ exceptions suggests it has been permanently blocked and needs credential rotation
4. **Cross-reference with collection logs**: Look at timestamps in the URL table to identify peak-block periods (e.g., late-night crawling might trigger less aggressive WAF rules)
5. **Confirm recovery**: After rotating credentials or adjusting proxy configuration, check that the MP's count decreases as successful collections trigger `clear_env_exception`

---

## Cross-References

- [Driver System: Web & API Content Extraction Strategies](10-driver-system-web-and-api-content-extraction-strategies) — details on the Playwright fetcher that triggers exception recording
- [REST API Layer: Router Structure & Endpoint Design](18-rest-api-layer-router-structure-and-endpoint-design) — context for how the env-exception router integrates with the broader API
- [Anti-Crawler & Browser Automation with Playwright](11-anti-crawler-and-browser-automation-with-playwright) — understanding the WAF challenges that generate these exceptions
- [Configuration Management: YAML with Environment Variable Injection](7-configuration-management-yaml-with-environment-variable-injection) — configuring the `redis.url` setting required for exception tracking