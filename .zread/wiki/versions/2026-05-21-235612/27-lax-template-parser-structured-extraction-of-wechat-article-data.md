The LAX Template Parser is a **lightweight, sandboxed template engine** embedded within the Shiji ecosystem, purpose-built for rendering structured data (articles, feeds, user information) into customizable output formats — RSS/XML, JSON, Markdown, HTML, and webhook payloads. Unlike general-purpose template engines (Jinja2, Mako), LAX is **architecturally constrained**: it operates without filesystem write access, restricts Python builtins to a safe subset, and is designed specifically for transforming database-model data into presentation strings. Its name — "LAX" — reflects its **lenient extraction** paradigm: template failures produce graceful fallbacks, never system crashes.

---

## Architecture & Design Philosophy

The parser operates on a **compilation → rendering** two-phase pipeline, deliberately separated to enable template pre-validation and reuse.

```mermaid
flowchart LR
    T["Raw Template String<br/>{% if ... %} {{ var }} {% endif %}"]
    C["compile_template()"]
    IR["Intermediate Representation<br/>[static_text, control_block, ...]"]
    R["render(context)"]
    O["Output String"]

    T --> C
    C --> IR
    IR --> R
    R --> O

    style C fill:#e1f5fe
    style R fill:#e1f5fe
```

**Phase 1 — Compilation** (`compile_template`, line 41-51): The raw template string is first processed for `{% include %}` directives (recursively loading referenced files from a designated template directory), then split into an ordered list of tokens via regex:

```python
pattern = re.compile(
    r'(\{\%.*?\%\})|'   # control blocks {% ... %}
    r'(\{\{.*?\}\})'     # variables {{ ... }}
)
```

This produces an intermediate representation — a flat list of static text strings, variable expressions, and control block tokens. No AST is built; the parser uses **depth tracking with integer counters** to handle nesting of `{% if %}` and `{% for %}` blocks during rendering.

**Phase 2 — Rendering** (`render`, line 53-496): The compiled IR is iterated linearly. Control blocks (`{% if %}`, `{% for %}`, `{% set %}`) spawn recursive sub-renders — each `{% if %}` branch creates a child `TemplateParser` instance with its own compiled slice, preserving encapsulation of scope. The render loop tracks nesting depth via `_skip_control_block` (line 968-1005), which counts opening tags (`if`, `for`) and decrements on matching `endif`/`endfor` tokens.

Sources: [template_parser.py](core/lax/template_parser.py#L41-L51), [template_parser.py](core/lax/template_parser.py#L53-L496), [template_parser.py](core/lax/template_parser.py#L968-L1005)

---

## Template Syntax Reference

### Variable Interpolation

| Syntax | Description | Example |
|--------|-------------|---------|
| `{{ var }}` | Simple variable lookup | `{{ article.title }}` |
| `{{ var.attr }}` | Nested attribute/dict access | `{{ user.address.city }}` |
| `{{ var or 'default' }}` | Default value via `or` operator | `{{ mp_name or 'Unknown' }}` |
| `{{= expression }}` | Evaluated expression (sanitized `eval`) | `{{= price * (1 - discount/100) }}` |

**Safety mechanism for eval expressions**: The `{{= }}` syntax passes through `_is_safe_expression` (line 857-866), which rejects keywords such as `import`, `open`, `exec`, `eval`, `system`, `subprocess`, `__import__`, `getattr`, `setattr`, `globals`, `locals`, `vars`, and `dir`. This prevents template injections from escalating to arbitrary code execution.

Sources: [template_parser.py](core/lax/template_parser.py#L92-L100), [template_parser.py](core/lax/template_parser.py#L857-L866)

### Control Flow

**Conditionals** (`{% if %}`, `{% elif %}`, `{% else %}`, `{% endif %}`):
- Supports comparison operators (`==`, `!=`, `>=`, `<=`, `>`, `<`)
- Supports `is defined` / `is not defined` checks: `{% if feed is defined %}`
- Supports truthiness: `{% if articles %}` evaluates to true if the list is non-empty
- Multi-line code blocks with `__result__` convention: complex conditions can span multiple lines, with the final boolean stored in `__result__`
- Nested attribute access in conditions: `{{ user.is_admin }}` resolves via `getattr` or dict lookup

**Looping** (`{% for item in items %}`, `{% endfor %}`):
- Iterates over any iterable from the context
- Provides `loop` variable with metadata: `loop.index` (1-based), `loop.index0` (0-based), `loop.first`, `loop.last`, `loop.length`, `loop.parentloop` (for nested loops)
- Loop body is rendered per-item with independent scope — `{% set %}` and `{% let %}` inside loops create per-iteration bindings
- Loop output items are joined with newlines, preserving template indentation

**Variable Assignment** (`{% set %}`, `{% let %}`):
- `{% set var = expression %}`: Assigns a variable in the current context scope, visible to subsequent template code
- `{% let var = expression %}`: Similarly assigns a variable, but semantically scoped as a temporary binding
- Both support evaluated expressions: `{% set total = price * quantity %}`

Sources: [template_parser.py](core/lax/template_parser.py#L208-L257), [template_parser.py](core/lax/template_parser.py#L260-L480), [template_parser.py](core/lax/template_parser.py#L159-L206)

### Template Composition

The `{% include 'filename' %}` directive (line 1037-1068) loads external template files relative to `template_dir`. Includes are processed **recursively during compilation**, meaning included files can themselves contain `{% include %}` directives. File not found errors produce inline `[Error: ...]` messages rather than exceptions.

Sources: [template_parser.py](core/lax/template_parser.py#L1037-L1068)

---

## Sandbox & Security Architecture

The parser implements a **defense-in-depth** security model across three layers:

```mermaid
flowchart TD
    EXP["Expression Input<br/>{{= 2+2 }} or {% if x %}"]
    SAFE{"_is_safe_expression()<br/>Rejects: import, exec,<br/>open, eval, system,<br/>__import__, getattr..."}
    GLOBALS["_get_safe_globals()<br/>Whitelisted functions only:<br/>str, upper, lower, len,<br/>sum, min, max, abs...<br/>NO filesystem, NO subprocess"]
    EVAL["eval(expr, globals, locals)<br/>Restricted globals dict<br/>No __builtins__ access"]

    EXP --> SAFE
    SAFE -- pass --> GLOBALS
    SAFE -- fail --> ERROR["Returns False / Error msg"]
    GLOBALS --> EVAL

    style SAFE fill:#ffe0b0
    style GLOBALS fill:#ffe0b0
    style EVAL fill:#ffe0b0
```

**Layer 1 — Expression Filtering** (`_is_safe_expression`, line 857): A pre-evaluation check scans the expression string (lowercased) for a blacklist of dangerous keywords. This is a simple substring check — fast, but intentionally conservative.

**Layer 2 — Restricted Globals** (`_get_safe_globals`, line 498-855): Instead of exposing Python's `__builtins__`, the parser provides a curated dictionary of ~60 safe functions organized into categories:
- **String operations**: `upper`, `lower`, `strip`, `split`, `join`, `replace`, `slice`, `length`, `contains`, `startswith`, `endswith`
- **List operations**: `first`, `last`, `rest`, `take`, `reverse`, `sort`, `unique`, `concat`
- **Type conversion**: `to_string`, `to_int`, `to_float`, `to_list`
- **Math**: `sqrt`, `ceil`, `floor`, `mean`, `median`, `range`, `sum`, `min`, `max`, `abs`, `round`, `pow`
- **Datetime**: `now`, `today`, `year`, `month`, `day`
- **Logic**: `coalesce`, `default`, `conditional`, `is_empty`, `is_numeric`, `type_of`
- **URL/encoding**: `quote`, `unquote`, `json_encode`, `json_decode`

**Layer 3 — Controlled Evaluation** (`_evaluate_calculation`, line 1070-1166): The actual `eval()` call passes the restricted globals dict and the context (as local variables) separately, preventing scope leakage. The `set()` and `let()` function-call syntax variants (`set('var', value)`, `let('var', value)`) are parsed via regex and evaluated within the same sandboxed environment.

**Key architectural decision**: The parser uses `eval()` rather than `ast.literal_eval()` because it needs to support function calls (e.g., `upper(text)`, `sqrt(16)`). The sandboxing relies on globals restriction rather than AST validation, which is a pragmatic trade-off: it enables rich expression support while accepting that determined attackers with template-write access could potentially bypass the filters. In the Shiji context, templates are controlled by the system administrator, not end users, making this an acceptable risk surface.

Sources: [template_parser.py](core/lax/template_parser.py#L498-L855), [template_parser.py](core/lax/template_parser.py#L1070-L1166)

---

## Integration Points & Usage Patterns

The `TemplateParser` is used across five distinct subsystems, each with a different calling convention:

| Subsystem | File | Data Shape | Use Case |
|-----------|------|------------|----------|
| **RSS Generator** | `core/rss.py:316-319` | `{"articles": [...], "title", "link", ...}` | Custom RSS/XML/JSON output format |
| **Webhook Sender** | `jobs/webhook.py:41,160` | `{"feed": Feed, "articles": [Article], "task": Task, "now": str}` | Push notifications with dynamic JSON/Markdown payloads |
| **View Renderer** | `views/base.py:169` | `{"site": {...}, "error": str, "breadcrumb": [...]}` | Error page rendering with template composition |
| **Article Views** | `views/articles.py:214`, `views/mps.py:40,52` | Mix of Feed, Article model data | Dynamic HTML page generation |
| **Webhook Parse** | `core/webhook/parse.py:29` | `{"feed": Feed, "articles": [Article]}` | Template-based message formatting |

**The RSS integration** (line 316-319) is the most architecturally significant: `generate_by_template` receives a raw template string from the API layer (which can read it from the configuration or user settings) and a list of article dictionaries. The parser transforms structured data into the wire format for RSS/Atom/JSON feeds. This enables **per-source custom feed formatting** — one subscription can output JSON, another Markdown, simply by changing the template.

**The Webhook integration** (line 41, 160) demonstrates the parser's role in the notification pipeline. `send_message` uses templates for Markdown-style notifications, while `call_webhook` uses JSON templates with conditional comma handling (`{% if not loop.last %},{% endif %}`) to produce valid JSON arrays. The webhook system also handles content format conversion — when a template references `{{ article.content }}`, the system pre-processes it (HTML→plain text or vice versa) before passing to the parser.

**Custom function registration** (`register_function`, line 22-30) allows subsystems to inject domain-specific logic. The func_parser example (line 1386-1405) demonstrates registering `greet`, `calculate`, `format_date`, and `is_premium_user` functions that become available within `{{= }}` expressions. This bridges the gap between the limited sandbox and real-world formatting needs.

Sources: [rss.py](core/rss.py#L316-L319), [webhook.py](jobs/webhook.py#L41-L48), [webhook.py](jobs/webhook.py#L160-L162), [template_parser.py](core/lax/template_parser.py#L22-L39)

---

## Edge Cases & Error Handling

The parser prioritizes **graceful degradation over crash-on-failure**, a design choice critical for an automated content pipeline that must never drop articles due to formatting errors.

| Scenario | Behavior | Code Location |
|----------|----------|---------------|
| Undefined variable `{{ missing }}` | Renders empty string `""` | Line 129-153 |
| Invalid eval expression `{{= 1/0 }}` | Renders `[Error: division by zero]` | Line 99-100 |
| Dangerous expression `{{= __import__('os') }}` | `_is_safe_expression` returns False → renders error | Line 857-866 |
| Template file not found in include | Renders `[Error: Include file '...' not found]` | Line 1065-1066 |
| `{% if %}` without matching `{% endif %}` | `_skip_control_block` returns `len(compiled)`, loop continues | Line 1005 |
| Missing loop variable | Empty string iterable → no output | Line 1035 |
| Unclosed `{% for %}` | Rendered as-is, no crash | Line 486-487 |

Sources: [template_parser.py](core/lax/template_parser.py#L99-L100), [template_parser.py](core/lax/template_parser.py#L857-L866), [template_parser.py](core/lax/template_parser.py#L1065-L1066)

---

## Performance Characteristics & Optimization Notes

The compilation phase is O(n) where n is template length — the regex split is linear. Rendering is O(n × m) where m is the number of control blocks (each `{% if %}` or `{% for %}` triggers a recursive sub-render by creating child `TemplateParser` instances). For typical feed templates (< 100 lines with < 50 articles), rendering completes in sub-millisecond time.

**Key optimization considerations** from the optimization notes (template_parser_optimization_notes.md):
- Filter chains (`{{ text|upper|truncate(10) }}`) are evaluated left-to-right with no intermediate copies
- The `elif` chain support (`{% elif %}`) reuses the same `_skip_control_block` depth-tracking logic
- The parser maintains **full backward compatibility** — no existing template needs modification to benefit from filter support or elif chaining

The optimization notes document planned enhancements including enhanced filter support (default, length, safe/escape, truncate, wordcount), filter chains, and a `register_filter(name, func)` API — though these represent aspirational design rather than current implementation state.

Sources: [template_parser_optimization_notes.md](core/lax/template_parser_optimization_notes.md#L1-L84)

---

## Comparison: LAX vs. Jinja2

| Dimension | LAX Template Parser | Jinja2 |
|-----------|--------------------|--------|
| **Scope** | ~1,625 lines, single file | ~50,000+ lines, multi-module |
| **Security model** | Custom sandbox with globals restriction | Sandbox with `SandboxedEnvironment` |
| **Template inheritance** | Not supported | `{% extends %}`, `{% block %}` |
| **Whitespace control** | `_clean_output` collapses multiple newlines | `{%- -%}` fine-grained control |
| **Filter system** | None (functions serve similar role) | Rich built-in + custom filter pipeline |
| **Macros** | Not supported | `{% macro %}` |
| **i18n** | None | `{% trans %}` |
| **Performance** | Sub-ms for typical feed templates | Sub-ms, better optimized for complex templates |
| **Dependencies** | None (pure Python + re) | Standalone package |

LAX's design philosophy is **intentional minimalism** — it provides exactly the features needed for structured data extraction (variables, conditions, loops, includes, safe expressions) and nothing more. This keeps the attack surface small and the integration footprint zero (pure Python stdlib). For a system whose primary rendering task is transforming database rows into RSS/JSON strings, Jinja2 would be overkill; LAX is purpose-fit.

---

## Testing & Debugging

The test suite (`test_template_parser.py`) covers 8 test cases: basic variable substitution, nested variables, if conditions (true/false/else), for loops, custom functions, safe expression checking, and a full feed+articles template. The debug script (`debug_template_parser.py`) targets a specific edge case — trailing comma detection in JSON array generation within `{% for %}` loops — demonstrating the real-world usage pattern where `{% if not loop.last %},{% endif %}` must correctly avoid dangling commas.

Sources: [test_template_parser.py](core/lax/test_template_parser.py#L1-L119), [debug_template_parser.py](debug_template_parser.py#L1-L54)

---

## Next Steps

- For a broader understanding of the content collection pipeline, see [Article Content Extraction: Dual-Mode (Web/API) Fetch Engine](12-article-content-extraction-dual-mode-web-api-fetch-engine)
- To understand how templates drive RSS output, see [RSS Feed Generation: Format-Agnostic Caching & Rendering](13-rss-feed-generation-format-agnostic-caching-and-rendering)
- For the webhook system that uses templates for notification payloads, see [Notification System: Multi-Channel Alerts](19-notification-system-multi-channel-alerts-dingtalk-wechat-feishu-bark)