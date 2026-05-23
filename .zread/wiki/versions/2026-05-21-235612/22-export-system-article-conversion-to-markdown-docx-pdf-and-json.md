The Shiji export system provides a **multi-format conversion pipeline** that transforms HTML article content — as stored in the database by the [Article Content Extraction](12-article-content-extraction-dual-mode-web-api-fetch-engine) engine — into five distinct output formats: Markdown, Word (DOCX), PDF, JSON metadata, and CSV index files. It operates as an **asynchronous, thread-based batch exporter** triggered through the REST API and orchestrated by a centralized conversion workflow in `tools/mdtools/export.py`.

## Architecture Overview

The export system separates concerns into three layers: a **REST API surface** for user-facing export operations, a **conversion orchestrator** that manages the batch pipeline, and **dedicated converters** for each target format. The distinction between *metadata export* (CSV/OPML for subscription lists and tags) and *article content export* (MD/DOCX/PDF/JSON for individual articles) is architecturally significant — they share the same API module (`apis/export.py` and `apis/tools.py`) but diverge completely in their data flow and conversion machinery.

```mermaid
flowchart TB
    subgraph API["REST API Layer"]
        E1["apis/export.py<br/>Metadata Export"]
        E2["apis/tools.py<br/>Article Export"]
    end

    subgraph Orchestrator["Conversion Orchestrator"]
        O1["tools/mdtools/export.py<br/>export_md_to_doc()"]
        O2["tools/mdtools/export.py<br/>process_articles()"]
        O3["tools/mdtools/export.py<br/>process_single_article()"]
    end

    subgraph Pipeline["Format Pipeline"]
        C1["core/content_format.py<br/>format_content()<br/>HTML → Markdown"]
        C2["tools/mdtools/md2doc.py<br/>MarkdownToWordConverter<br/>MD → DOCX"]
        C3["doc2pdf/dpdf.py<br/>docx_to_pdf()<br/>DOCX → PDF"]
    end

    subgraph Output["Output Formats"]
        OMD["*.md"]
        ODOCX["*.docx"]
        OPDF["*.pdf"]
        OJSON["*.json"]
        OCSV["articles.csv"]
    end

    DB[(Database<br/>Articles)] --> O2
    E1 -->|CSV/OPML| METADATA["MP Lists & Tags"]
    E2 -->|POST /tools/export/articles| O1
    O1 --> O2
    O2 --> O3
    O3 --> C1 --> C2
    C2 -->|if export_pdf| C3
    C2 --> ODOCX
    C3 --> OPDF
    C1 --> OMD
    O3 --> OJSON
    O3 --> OCSV
    OMD & ODOCX & OPDF & OJSON & OCSV --> ZIP["zip archive<br/>for download"]
```

Sources: [apis/export.py](apis/export.py#L1-L362), [apis/tools.py](apis/tools.py#L1-L200), [tools/mdtools/export.py](tools/mdtools/export.py#L1-L231)

## Metadata Export: Subscription Lists & Tags

The metadata export endpoints live in `apis/export.py` and handle structured data that describes the system's *catalog* — which WeChat Official Accounts are tracked and which tags organize them. These are **not** article-content exports; they serve backup, migration, and interoperability use cases.

Three export operations are available:

| Endpoint | Format | Purpose | Key Source |
|---|---|---|---|
| `GET /export/mps/export` | CSV | Export MP list with id, name, cover, intro, status, created_at, faker_id | [apis/export.py](apis/export.py#L9-L54) |
| `POST /export/mps/import` | CSV (upload) | Import/update MP list from CSV with upsert semantics | [apis/export.py](apis/export.py#L98-L166) |
| `GET /export/mps/opml` | OPML | Export RSS subscription list for feed reader interoperability | [apis/export.py](apis/export.py#L168-L198) |
| `GET /export/tags` | CSV | Export tag list with id, name, cover, description, status, mps_id | [apis/export.py](apis/export.py#L201-L247) |
| `POST /export/tags/import` | CSV (upload) | Import/update tag list with upsert semantics | [apis/export.py](apis/export.py#L249-L318) |

All metadata endpoints are **auth-protected** via `Depends(get_current_user_or_ak)`, as documented in [Authentication: JWT Tokens & AK/SK Access Key System](9-authentication-jwt-tokens-and-ak-sk-access-key-system). The CSV files use **UTF-8-BOM encoding** (`utf-8-sig`) for seamless Excel compatibility on Windows. The MP import endpoint implements **idempotent upsert** — it matches existing records via `faker_id` and updates them, or creates new records with a base64-decoded ID. The OPML export dynamically resolves the RSS base URL from configuration or request context, generating valid `<outline>` elements with `xmlUrl` pointing to the system's Atom feed endpoints.

Sources: [apis/export.py](apis/export.py#L98-L166), [apis/export.py](apis/export.py#L168-L198), [apis/export.py](apis/export.py#L201-L318)

## Article Content Export Pipeline

The article content export is the system's most sophisticated conversion pathway. It operates as an **asynchronous batch job** — the API endpoint triggers a background thread, allowing the client to proceed without blocking while the conversion runs.

### API Surface

The article export endpoints are registered under `/tools` prefix in `apis/tools.py`:

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/tools/export/articles` | Launch async batch export job (returns immediately) |
| `GET` | `/tools/export/download` | Download a specific export file (with path traversal protection) |
| `GET` | `/tools/export/list` | List all export ZIP files for a given MP ID |
| `DELETE` | `/tools/export/delete` | Delete a specific export ZIP file |
| `DELETE` | `/tools/export/delete-by-query` | Same, using query parameters instead of body |

Sources: [apis/tools.py](apis/tools.py#L90-L147), [apis/tools.py](apis/tools.py#L149-L200)

### Export Request Schema

The `ExportArticlesRequest` Pydantic model defines all configurable parameters:

```python
class ExportArticlesRequest(BaseModel):
    mp_id: str                    # Target WeChat Official Account ID
    doc_id: Optional[List[str]]   # Specific article IDs (None = all)
    page_size: int = 10           # Articles per query batch (max 10)
    page_count: int = 1           # Number of batches (0 = unlimited)
    add_title: bool = True        # Prepend article title as H1
    remove_images: bool = True    # Strip images from output
    remove_links: bool = False    # Strip hyperlinks from output
    export_md: bool = False       # Output Markdown files
    export_docx: bool = False     # Output Word documents
    export_json: bool = False     # Output JSON metadata files
    export_csv: bool = False      # Output CSV index (title, url, time)
    export_pdf: bool = True       # Output PDF files (default True)
    zip_filename: Optional[str]   # Custom ZIP name (auto-generated if None)
```

Sources: [apis/tools.py](apis/tools.py#L20-L45)

### Concurrency Model

The export job runs in a **dedicated thread** named after the MP ID (e.g., `export_articles_MP_WXS_3892772220`). The system guards against duplicate concurrent exports for the same MP by enumerating active threads before launching:

```python
for thread in threading.enumerate():
    if thread.name == f"export_articles_{request.mp_id}":
        return error_response(400, "导出任务已在处理中")
```

This is a **single-thread-per-MP** concurrency control — different MPs can export simultaneously, but the same MP cannot trigger overlapping exports. The thread calls `_export_articles_worker()` which delegates to `export_md_to_doc()` from the tools module.

Sources: [apis/tools.py](apis/tools.py#L97-L129), [apis/tools.py](apis/tools.py#L56-L88)

### Paginated Article Retrieval

The `process_articles()` function in `tools/mdtools/export.py` implements a **dual-mode retrieval strategy**:

- **Batch mode** (default): Applies `offset(i * page_size).limit(page_size)` pagination with configurable page count. Setting `page_count=0` means "retrieve all matching articles."
- **Specific ID mode**: When `doc_id` is provided, the query filters by specific article IDs and skips pagination entirely via `is_break=True`.

The query filters for `Article.content != None` and `Article.status == 1` (active articles only), ordered by `publish_time DESC, id DESC`. Each page is fetched sequentially:

```python
query = session.query(Article).filter(
    Article.content != None
).where(Article.status == 1)
if mp_id:
    query = query.where(Article.mp_id.in_(mp_id.split(",")))
...
query = query.order_by(Article.publish_time.desc(), Article.id.desc())
```

Sources: [tools/mdtools/export.py](tools/mdtools/export.py#L48-L98)

## Conversion Pipeline: HTML → Markdown → DOCX → PDF

### Stage 1: HTML to Markdown

The first conversion step transforms raw HTML (as stored in the database's `Article.content` field) into clean Markdown. This is handled by `format_content()` in `core/content_format.py`, which performs sequential processing:

1. **HTML sanitization** via BeautifulSoup: Unwraps `<span>`, `<font>`, `<div>`, `<strong>`, `<b>` tags (preserving inner text). Strips `style`, `class`, `data-pm-slice`, and `data-title` attributes from all remaining tags.
2. **Line normalization**: Collapses excessive newlines and removes stray asterisk characters that could interfere with Markdown syntax.
3. **Image title preservation**: Copies `<img title="...">` attributes to `alt` text for compatibility with Markdown's image syntax.
4. **Final conversion** via the `markdownify` library (an HTML-to-Markdown converter), using ATX heading style (`#` format) and standard bullet markers.

```python
from markdownify import markdownify as md
content = md(content, heading_style="ATX", bullets='-*+', code_language='python')
```

Sources: [core/content_format.py](core/content_format.py#L1-L56)

### Stage 2: Markdown to DOCX

The `MarkdownToWordConverter` in `tools/mdtools/md2doc.py` is a **line-by-line Markdown parser** that builds a `python-docx` Document object. Unlike using a Markdown AST parser, it processes lines sequentially, identifying element types through prefix patterns:

| Markdown Element | Detection Method | DOCX Output |
|---|---|---|
| Heading (H1-H6) | Line starts with `#` | `document.add_heading(level)` with configurable font sizes (18–11pt) |
| Code block | Line starts with ` ``` ` | Code-formatted paragraph with Consolas font |
| Table | Line contains `|` and `---` | `document.add_table(rows, cols)` with "Table Grid" style |
| List item | Line starts with `- `, `* `, `+ `, or `\d+\. ` | `document.add_paragraph(style='List Bullet')` |
| Blockquote | Line starts with `>` | Paragraph with 'Quote' style |
| Image | Match `![alt](url)` | Download + process image, insert with auto-scaling (max 6.5×9 inches) |
| Bold text | `**text**` inside paragraph | `run.bold = True` |
| Plain paragraph | Everything else | `document.add_paragraph()` with Normal style |

The converter provides **three invocation methods**:
- `convert_file()`: Reads Markdown from a file, writes DOCX to a file
- `convert_text()`: Converts in-memory text to a file
- `convert_to_document()`: Converts to an in-memory Document object (used by the export pipeline to avoid intermediate file I/O)

Images are downloaded with **randomized delays** (1–3 seconds default) between requests to avoid rate limiting, then processed via Pillow for dimension analysis and auto-scaling within document page boundaries.

Sources: [tools/mdtools/md2doc.py](tools/mdtools/md2doc.py#L1-L200), [tools/mdtools/md2doc.py](tools/mdtools/md2doc.py#L200-L450), [tools/mdtools/md2doc.py](tools/mdtools/md2doc.py#L450-L649)

### Stage 3: DOCX to PDF

PDF conversion is **platform-dependent** via `doc2pdf/dpdf.py`:

```python
if platform.system() == "Windows":
    from docx2pdf import convert  # Uses Microsoft Word COM interface
    convert(input_path, output_path)
else:
    subprocess.run([
        "libreoffice", "--headless", "--convert-to", "pdf",
        input_path, "--outdir", output_dir
    ])
```

On **Linux** (the primary deployment target), it shells out to LibreOffice in headless mode, which provides reliable DOCX-to-PDF conversion with full layout fidelity. On **Windows**, it uses the `docx2pdf` library which leverages Microsoft Word's COM automation. The PDF step is **optional** — controlled by the `export_pdf` flag. When enabled, the pipeline generates a temporary DOCX file, converts it, then removes the temporary to leave only the final PDF.

Sources: [doc2pdf/dpdf.py](doc2pdf/dpdf.py#L1-L39)

## Single Article Processing Logic

The `process_single_article()` function orchestrates the complete conversion pipeline for one article. Its decision flow is:

```mermaid
flowchart LR
    A[Article<br/>HTML content] --> B[format_content<br/>HTML → MD]
    B --> C{export_docx<br/>or export_pdf?}
    C -->|Yes| D[md2doc converter]
    C -->|No| E[Skip DOCX/PDF]
    D --> F{export_pdf?}
    F -->|Yes| G[Save temp DOCX<br/>→ PDF conversion<br/>→ Delete temp]
    F -->|No| H[Save DOCX]
    B --> I{export_md?}
    I -->|Yes| J[Save *.md]
    B --> K{export_json?}
    K -->|Yes| L[Save *.json]
    B --> M{export_csv?}
    M -->|Yes| N[Append to<br/>articles.csv]
    G & H & J & L & N --> O[ZIP archive]
```

Each format is **independent** — enabling any combination yields only the requested files. The JSON export captures a lightweight metadata snapshot (id, url, title, pic_url, description, status, publish_time) with no content duplication. The CSV index accumulates a row per article across the batch, recording title, URL, and publish time.

Filename sanitization is critical: `sanitize_filename()` from `core/common/file_tools.py` strips characters illegal in Windows paths (`\ / : * ? " < > | @` and spaces), prefixing each file with the publication date in `YYYYMMDD_title` format.

Sources: [tools/mdtools/export.py](tools/mdtools/export.py#L3-L47), [core/common/file_tools.py](core/common/file_tools.py#L1-L29)

## File Packaging & Delivery

After all articles in a batch are processed, the orchestrator assembles the output:

1. **Directory structure**: Each export writes to `./data/docs/{mp_id}/`, creating the directory if absent.
2. **ZIP packaging**: All generated files (MD, DOCX, PDF, JSON, CSV) are compressed into a single ZIP archive using Python's `zipfile` module with `ZIP_DEFLATED` compression. The ZIP is named `exported_articles_{YYYYMMDD_HHMMSS}.zip` by default.
3. **Source cleanup**: After archiving, all individual files are deleted from the filesystem, leaving only the ZIP.
4. **Notification**: A system notification is sent via `sys_notice()` (part of the [Notification System](19-notification-system-multi-channel-alerts-dingtalk-wechat-feishu-bark)), containing a download link for the completed archive.
5. **Download security**: The `GET /tools/export/download` endpoint enforces **path traversal protection** — it converts the requested path to an absolute path and verifies it starts with the allowed `./data/docs` base directory. Optional `delete_after_download` flag enables one-time download semantics.

```python
safe_path = os.path.abspath(target_path)
if not safe_path.startswith(base_dir):
    return error_response(403, "非法的文件路径请求")
```

Sources: [tools/mdtools/export.py](tools/mdtools/export.py#L100-L231), [apis/tools.py](apis/tools.py#L149-L200)

## HTML-to-HTML Conversion (Standalone)

The `tools/mdtools/md2html.py` module provides a separate **Markdown-to-HTML converter** that is architecturally distinct from the export pipeline. It uses the `markdown` library with a full suite of extensions (`extra`, `codehilite`, `toc`, `tables`, `fenced_code`, `footnotes`, `attr_list`, `def_list`, `abbr`, `md_in_html`) and post-processes through BeautifulSoup to apply CSS classes, strip images/links based on configuration, and format code blocks and tables. While not part of the direct export flow, it serves as a building block for any future feature requiring HTML output from Markdown content, and its symmetrical relationship with the HTML→Markdown converter in `core/content_format.py` completes a round-trip conversion capability.

Sources: [tools/mdtools/md2html.py](tools/mdtools/md2html.py#L1-L200)

## Error Handling & Edge Cases

The export system handles several failure modes:

- **Missing content**: The query filters `Article.content != None`, so articles without extracted content are silently skipped.
- **PDF conversion failure**: Wrapped in try/except — the temporary DOCX is cleaned up, and an error message is logged. Other formats are unaffected.
- **File deletion during ZIP**: Each file deletion after archiving is individually wrapped in try/except, preventing a single cleanup failure from aborting the entire process.
- **Concurrent export guard**: Duplicate requests for the same MP ID are rejected with a descriptive error message.
- **Path traversal prevention**: All file download/delete operations normalize paths and verify they fall within the designated `./data/docs/` directory.

Sources: [tools/mdtools/export.py](tools/mdtools/export.py#L38-L47), [apis/tools.py](apis/tools.py#L97-L101), [apis/tools.py](apis/tools.py#L156-L174)

## Configuration Integration

The export system inherits its authentication configuration from the global config system ([Configuration Management: YAML with Environment Variable Injection](7-configuration-management-yaml-with-environment-variable-injection)), using `get_current_user_or_ak` for all endpoints. The OPML export reads `rss.base_url` from the configuration to generate correct feed URLs. The output directory `./data/docs/` is hardcoded rather than configurable — a design simplification that could be extended by reading a config key if multi-path support becomes necessary.

Sources: [apis/export.py](apis/export.py#L183-L186)

## Next Steps

The export system integrates with several other subsystems. To understand the full content lifecycle, explore:

- **[Article Content Extraction](12-article-content-extraction-dual-mode-web-api-fetch-engine)** — How articles are initially fetched and stored as HTML before export
- **[RSS Feed Generation](13-rss-feed-generation-format-agnostic-caching-and-rendering)** — The parallel content distribution pathway that shares the `format_content()` function
- **[Task Queue](17-task-queue-redis-backed-queue-with-websocket-status-broadcasting)** — For comparison with the thread-based concurrency model used here
- **[CLI Tools & Maintenance Scripts](28-cli-tools-and-maintenance-scripts-for-database-and-config-management)** — The export system can also be invoked via command-line tools for automated/scripted exports