The notification system provides two complementary subsystems for sending alerts from the WeRSS platform: a **system-level broadcast** for operational events (token expiration, authorization failures, article export completion), and a **template-driven message task** subsystem for scheduled content delivery. Both converge on a unified routing engine that auto-detects the target platform from webhook URLs.

## Architecture Overview

The notification system follows a layered architecture with three tiers:

```mermaid
graph TB
    subgraph "Trigger Sources"
        A1["System Events<br/>(Auth failure, export,<br/>token switch)"]
        A2["Scheduled Jobs<br/>(APScheduler tasks)"]
        A3["Message Tasks<br/>(Database-persisted<br/>cron jobs)"]
        A4["Manual API Calls<br/>(Test/Run endpoints)"]
    end

    subgraph "Routing Layer"
        B1["sys_notice()<br/>Broadcasts to all<br/>configured channels"]
        B2["notice()<br/>Auto-detects channel<br/>from webhook URL"]
        B3["web_hook()<br/>Template-rendered<br/>payload delivery"]
    end

    subgraph "Channel Adapters"
        C1["dingtalk.py<br/>Markdown format<br/>@mentions support"]
        C2["wechat.py<br/>WeCom Markdown<br/>2048-char truncation"]
        C3["feishu.py<br/>Interactive card<br/>blue header template"]
        C4["bark.py<br/>iOS push notification<br/>200/2000 char limits"]
        C5["custom.py<br/>Generic JSON POST<br/>title + content"]
    end

    subgraph "Template Engine"
        D1["LAX TemplateParser<br/>{{ var }}, {% if %},<br/>{% for %} syntax"]
    end

    A1 --> B1
    A2 --> B1
    A3 --> B3
    A4 --> B3
    B1 --> B2
    B3 --> B2
    B2 --> C1
    B2 --> C2
    B2 --> C3
    B2 --> C4
    B2 --> C5
    B3 -.-> D1
```

Sources: [notice __init__](core/notice/__init__.py#L1-L69), [jobs notice](jobs/notice.py#L1-L22), [jobs webhook](jobs/webhook.py#L1-L200)

### Design Rationale

The two-tier approach separates **operational alerts** from **content delivery**. `sys_notice()` (in `jobs/notice.py`) is the fire-and-forget broadcaster — it iterates through every webhook URL configured in `config.yaml` under the `notice` key and sends the same message to all active channels simultaneously. This is ideal for events the operator must always know about: authorization expiry, account switching, export completion, or password reset codes. In contrast, the message task system (orchestrated by `jobs/webhook.py` and `apis/message_task.py`) is a fully persisted, template-driven system that tailors content per feed, supports cron scheduling, and logs delivery outcomes to the database.

Sources: [config.example.yaml](config.example.yaml#L48-L53), [auth.py reset code](core/auth.py#L767-L799), [failauth job](jobs/failauth.py#L4-L27)

## Channel Auto-Detection: The `notice()` Router

The central routing function `notice()` in `core/notice/__init__.py` accepts a webhook URL and optionally a `notice_type` parameter. When `notice_type` is explicitly provided, it bypasses detection entirely. When omitted, the function applies **URL pattern matching** to determine the target platform:

| URL Pattern | Channel | Match Logic |
|---|---|---|
| `qyapi.weixin.qq.com` | WeChat (WeCom) | Substring match in host |
| `oapi.dingtalk.com` | DingTalk | Substring match in host |
| `open.feishu.*` | Feishu / Lark | Substring match supporting self-hosted domains |
| `*.day.app` or path ends with 16-128 char alphanumeric key | Bark | Full host match + regex on last path segment |
| Fallback | Custom | Generic JSON POST if no pattern matches |

The Bark detection includes an additional heuristic `_is_bark_url()` that validates the last URL path segment matches a 16-128 character alphanumeric device key pattern, supporting both the official `api.day.app` service and self-hosted Bark servers.

Sources: [notice __init__](core/notice/__init__.py#L7-L69)

## Channel Implementations

### DingTalk (`dingtalk.py`)

DingTalk's robot webhook API expects a markdown message wrapped in a JSON structure with optional `@mention` configuration. The `send_dingtalk_message()` function exposes two optional parameters — `is_at_all` to notify everyone in the group, and `at_mobiles` to specify individual phone numbers. The payload structure uses `msgtype: "markdown"` with a separate `title` field for notification bar display and `text` for the rendered markdown body.

```python
# DingTalk payload structure (sent as JSON POST)
{
    "msgtype": "markdown",
    "markdown": {
        "title": "项目状态通知",
        "text": "### 项目状态报告\n- **状态**: ✅正常运行\n"
    },
    "at": {
        "atMobiles": ["138xxxx"],
        "isAtAll": false
    }
}
```

Sources: [dingtalk.py](core/notice/dingtalk.py#L1-L44)

### WeChat / WeCom (`wechat.py`)

WeCom (WeChat Work) bot webhooks accept markdown content with a single `content` field — there is no separate title field in the WeCom markdown message type. The function enforces a **2048-character truncation** on the text content to comply with WeCom's 4096-character limit (using half the limit as a safety margin). The `title` parameter is accepted for API consistency but is **not included** in the payload, as WeCom markdown messages embed headings within the content itself.

Sources: [wechat.py](core/notice/wechat.py#L1-L31)

### Feishu / Lark (`feishu.py`)

Feishu uses an **interactive card** message format rather than plain markdown. The `send_feishu_message()` function constructs a card with:
- **Header**: A `blue` template header containing the title as `plain_text`
- **Body**: A single `div` element with `lark_md` tag for markdown rendering
- **Config**: `wide_screen_mode: true` and `enable_forward: true` for optimal display

This card-based approach provides richer visual presentation but requires more structured JSON than the other channels.

Sources: [feishu.py](core/notice/feishu.py#L1-L47)

### Bark (`bark.py`)

Bark is a push notification service for iOS devices that works via simple HTTP POST. The implementation applies **conservative length limits** — 200 characters for the title and 2000 for the body — to ensure reliable delivery on iOS notification banners. The payload is sent as JSON with a `markdown` field (Bark supports markdown rendering in notification body). If no title is provided, it defaults to `"WeRSS"`.

Sources: [bark.py](core/notice/bark.py#L1-L35)

### Custom Webhook (`custom.py`)

The custom channel provides the simplest contract: a JSON POST with `title` and `content` keys. This serves as a generic adapter for any system that accepts a basic JSON webhook — useful for integrating with home automation, custom notification aggregators, or internal monitoring tools.

Sources: [custom.py](core/notice/custom.py#L1-L27)

## System-Level Broadcast: `sys_notice()`

The `sys_notice()` function in `jobs/notice.py` is the global alert dispatcher. It reads all five webhook URLs from the configuration under the `notice` key (`dingding`, `wechat`, `feishu`, `custom`, `bark`) and sends the same message to every configured channel. Each channel is checked independently — if a webhook URL is empty, that channel is simply skipped. The function formats the message with a standard markdown prefix: `### {title} {type} {tag}\n{text}`, where `tag` defaults to `"系统通知"`.

This function is called by:
- **Authentication failures**: When WeChat authorization tokens expire or QR code scanning is needed (`jobs/failauth.py`)
- **Authorization success**: When a new QR code scan completes (`driver/success.py`)
- **Account switching**: When automatic token rotation occurs (`driver/wx.py`)
- **Article export**: When a bulk export job finishes (`tools/mdtools/export.py`)
- **Password reset**: When a user requests a password reset code (`core/auth.py`)

Sources: [jobs notice](jobs/notice.py#L1-L22), [failauth](jobs/failauth.py#L27), [success](driver/success.py#L81-L89), [wx driver](driver/wx.py#L202-L217), [export](tools/mdtools/export.py#L227), [auth.py](core/auth.py#L767-L799)

## Template-Driven Message Tasks

The message task system (`core/models/message_task.py`, `apis/message_task.py`) provides a fully persistent, schedule-driven notification mechanism. Each task is stored in the `message_tasks` database table with:

| Field | Type | Description |
|---|---|---|
| `id` | String(255), PK | UUID-based task identifier |
| `name` | String(100) | Human-readable task name |
| `message_template` | Text | LAX template string for payload formatting |
| `web_hook_url` | String(500) | Target webhook endpoint |
| `mps_id` | Text | Comma-separated list of monitored WeChat Official Accounts |
| `cron_exp` | String(100) | Cron expression for scheduling (default: daily at 1 AM) |
| `status` | Integer | 0=inactive, 1=active |
| `headers` | Text (JSON) | Custom HTTP headers for webhook delivery |
| `cookies` | Text | Custom cookies for authenticated webhook calls |
| `created_at` / `updated_at` | DateTime | Timestamps |

Sources: [message_task model](core/models/message_task.py#L1-L36), [message_task API](apis/message_task.py#L1-L200)

### Template Rendering Pipeline

The message task system uses the **LAX TemplateParser** (`core/lax/template_parser.py`) — a lightweight Jinja-like engine supporting variable substitution `{{ var }}`, conditional blocks `{% if %}...{% endif %}`, and loops `{% for item in items %}...{% endfor %}`.

The rendering pipeline in `jobs/webhook.py` proceeds as follows:

1. **Template selection**: If the task has a `message_template`, use it; otherwise fall back to a default markdown template (listing articles as bullet links) or a default JSON template (structured payload)
2. **Data assembly**: Build a context dictionary containing `feed`, `articles`, `task`, and `now`
3. **Content format transformation** (for JSON templates only): If the template references `content`, the raw HTML content is transformed via `format_content()` to the configured format (`html`, `text`, or `markdown`) specified by `webhook.content_format` in config
4. **JSON escaping**: Article content fields undergo JSON string escaping via `json.dumps()` to prevent payload corruption
5. **Custom headers & cookies**: If the task specifies `headers` (JSON string) or `cookies` (semicolon-delimited key=value pairs), they are merged into the outgoing HTTP request

### Default Markdown Template

```markdown
### {{feed.mp_name}} 订阅消息：
{% if articles %}
{% for article in articles %}
- [**{{ article.title }}**]({{article.url}}) ({{ article.publish_time }})
{% endfor %}
{% else %}
- 暂无文章
{% endif %}
```

### Default JSON Template

```json
{
  "feed": { "id": "{{ feed.id }}", "name": "{{ feed.mp_name }}" },
  "articles": [
    {% for article in articles %}{
      "id": "{{ article.id }}",
      "title": "{{ article.title }}",
      "url": "{{ article.url }}",
      "publish_time": "{{ article.publish_time }}"
    }{% if not loop.last %},{% endif %}{% endfor %}
  ],
  "task": { "id": "{{ task.id }}", "name": "{{ task.name }}" },
  "now": "{{ now }}"
}
```

Sources: [webhook job](jobs/webhook.py#L1-L280), [template parser](core/lax/template_parser.py#L1-L100), [parse.py](core/webhook/parse.py#L1-L40)

## REST API Endpoints

The message task system exposes four endpoints registered under the `/message_tasks` prefix:

| Method | Path | Description |
|---|---|---|
| GET | `/message_tasks` | List tasks with pagination and optional status filter |
| GET | `/message_tasks/{task_id}` | Retrieve a single task's full details |
| POST | `/message_tasks/message/test/{task_id}` | Test a task with 9 mock articles for a single feed |
| GET | `/message_tasks/{task_id}/run` | Execute the task immediately for all associated feeds |

The **test endpoint** (`/message_tasks/message/test/{task_id}`) is particularly useful for debugging: it generates 9 mock article objects with incrementing titles, placeholder images, and fake URLs, then runs them through the full `web_hook()` pipeline with `is_test=True`. This validates the template rendering, channel detection, and HTTP delivery without affecting production data.

Sources: [message_task API](apis/message_task.py#L1-L363)

## Configuration

All notification channels are configured under a single `notice` block in `config.yaml`:

```yaml
notice:
  dingding: "${DINGDING_WEBHOOK}"
  wechat: "${WECHAT_WEBHOOK}"
  feishu: "${FEISHU_WEBHOOK}"
  custom: "${CUSTOM_WEBHOOK}"
  # bark: "https://api.day.app/<device_key>"  # Add manually or via env var
```

Each value supports **environment variable injection** — the `${VAR_NAME}` syntax is resolved at config load time by the `replace_env_vars()` method in `core/config.py`. This allows operators to keep webhook URLs out of the repository by setting them via Docker environment variables or a `.env` file.

For the webhook content formatting, an additional config key controls article content transformation:

```yaml
webhook:
  content_format: "${WEBHOOK.CONTENT_FORMAT:-html}"  # html, text, or markdown
```

Sources: [config.example.yaml](config.example.yaml#L48-L53), [config.py](core/config.py#L1-L179), [config.example.yaml](config.example.yaml#L61-L62)

## Execution Flow: From Schedule to Notification

The complete end-to-end execution flow for a scheduled message task ties together the scheduler, content collection, template rendering, and channel delivery:

```
APScheduler trigger (cron)
        │
        ▼
jobs/mps.py → run(task_id)
        │
        ├── Fetch active message tasks from DB (status=1)
        ├── For each feed in task.mps_id:
        │       ├── Collect recent articles via WxGather
        │       ├── Package into MessageWebHook(feed, articles, task)
        │       └── Call web_hook(hook)
        │               │
        │               ▼
        │       jobs/webhook.py
        │               │
        │               ├── Resolve template (task or default)
        │               ├── Render via LAX TemplateParser
        │               ├── Apply content_format transformation
        │               ├── Merge headers & cookies
        │               └── HTTP POST to web_hook_url
        │                       │
        │                       ▼
        │               core/notice/notice()
        │                       │
        │                       ├── Auto-detect channel from URL
        │                       └── Dispatch to channel adapter
        │
        └── Log results to message_tasks_logs
```

Sources: [jobs mps](jobs/mps.py#L38-L86), [jobs webhook](jobs/webhook.py#L1-L200), [jobs taskmsg](jobs/taskmsg.py#L1-L34)

## Error Handling & Logging

Each channel adapter wraps its HTTP POST in a try-except block, printing the response text on success or logging `'通知发送失败'` with the exception on failure. The `web_hook()` function in `jobs/webhook.py` adds another layer of error handling via `core.log.logger` for structured logging. If a webhook delivery fails (e.g., network error or invalid URL), it raises a `ValueError` which propagates to the calling job for logging.

The `MessageTaskLog` model (`core/models/message_task_log.py`) provides persistent delivery logging with fields for `task_id`, `mps_id`, `update_count`, log text, status, and timestamps. However, the current implementation creates the log table but the `web_hook()` function does not yet write to it — this is a pending integration point.

Sources: [message_task_log](core/models/message_task_log.py#L1-L27), [webhook error handling](jobs/webhook.py#L43-L50)

## Next Steps

- To understand how message tasks are scheduled via APScheduler, see [Scheduled Jobs: APScheduler-Based Task Automation](16-scheduled-jobs-apscheduler-based-task-automation)
- For real-time status updates when tasks execute, see [WebSocket Manager: Real-Time Queue & System Status Updates](20-websocket-manager-real-time-queue-and-system-status-updates)
- To explore the template engine in depth, see [LAX Template Parser: Structured Extraction of WeChat Article Data](27-lax-template-parser-structured-extraction-of-wechat-article-data)