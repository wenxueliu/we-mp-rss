This guide covers everything you need to set up, configure, and run the Vue 3 frontend for the WeChat Official Account RSS Subscription Assistant. The frontend is built with **Vue 3 + Vite 2 + TypeScript** and uses **ArcoDesign Vue** as its UI component library. It communicates with a FastAPI backend via RESTful APIs proxied through Vite's development server. Sources: [package.json](web_ui/package.json#L1-L31), [README.md](web_ui/README.md#L1-L71)

---

## Prerequisites & Tech Stack

Before beginning, ensure you have **Node.js >= 16** and a package manager (npm or yarn) installed. The frontend is fully typed with TypeScript 4.5+ and uses the following core dependencies:

| Category | Library | Version | Purpose |
|---|---|---|---|
| Framework | Vue 3 | ^3.2.0 | Reactive component model |
| Build Tool | Vite | ^2.9.18 | Dev server with HMR, optimized builds |
| Language | TypeScript | ^4.5.0 | Static type checking |
| UI Library | ArcoDesign Vue | ^2.57.0 | Component system (forms, tables, menus, modals) |
| Icons | @ant-design/icons-vue | ^7.0.0 | Icon set complementing ArcoDesign |
| HTTP Client | Axios | ^1.12.0 | API communication with interceptors |
| Router | vue-router | ^4.0.0 | Client-side routing with guards |
| Testing | Vitest + Playwright | ^4.1 / ^1.59 | Unit + e2e testing |
| Code Editor | Monaco Editor | ^0.54.0 | Source code editing in config views |

Sources: [package.json](web_ui/package.json#L8-L27), [vite.config.ts](web_ui/vite.config.ts#L1-L72)

---

## Project Structure

The frontend lives entirely within the `web_ui/` directory. Here is the architectural layout of `src/`:

```
web_ui/
├── index.html                     # Vite HTML entry point
├── vite.config.ts                 # Vite configuration (proxy, build, plugins)
├── tsconfig.json                  # TypeScript config with @/ alias
├── .env.development               # Dev environment variables
├── .env.production                # Production environment variables
├── Dockerfile.dev                 # Containerized dev environment
├── build.sh                       # Production build → copies to ../static/
├── src/
│   ├── main.ts                    # Vue app bootstrap (ArcoDesign, Router)
│   ├── App.vue                    # Root component (layout shell + auth state)
│   ├── env.d.ts                   # Vite env type declarations
│   ├── style.css                  # Global design system (CSS custom properties)
│   ├── api/                       # Axios-based API client modules
│   │   ├── http.ts               # Axios instance with interceptors
│   │   ├── auth.ts               # Login, token verify, QR code, password reset
│   │   ├── article.ts            # Article CRUD + pagination
│   │   ├── subscription.ts       # WeChat MP subscription management
│   │   ├── cascade.ts            # Distributed node management
│   │   ├── configManagement.ts  # System configuration
│   │   ├── recommend.ts          # Recommendation engine queries
│   │   ├── filterRule.ts         # HTML content filter rules
│   │   ├── messageTask.ts        # Scheduled notification tasks
│   │   ├── export.ts             # Article export (Markdown/DOCX/PDF)
│   │   ├── tagManagement.ts      # Tag CRUD
│   │   ├── taskQueue.ts          # Task queue status
│   │   ├── sysInfo.ts            # System information
│   │   ├── tools.ts              # Utility APIs
│   │   └── user.ts               # User profile
│   ├── components/               # Reusable UI components
│   │   ├── Layout/
│   │   │   ├── BasicLayout.vue   # Watermark wrapper + layout shell
│   │   │   └── Navbar.vue        # Horizontal navigation menu
│   │   ├── SearchBar.vue         # Debounced search with IME support
│   │   ├── ACodeEditor.vue       # Monaco Editor wrapper
│   │   ├── ExportModal.vue       # Export dialog
│   │   ├── TaskList.vue          # Queue task display
│   │   ├── SystemResources.vue   # CPU/memory chart
│   │   ├── WechatAuthQrcode.vue  # WeChat QR authorization
│   │   └── ...
│   ├── views/                    # Page-level components
│   │   ├── Login.vue             # Login page (split layout)
│   │   ├── ArticleList.vue       # Responsive desktop/mobile switch
│   │   ├── article/              # Desktop + mobile article list components
│   │   ├── RecommendView.vue     # AI-scored content
│   │   ├── SourcesView.vue       # Subscription sources
│   │   ├── CascadeManagement.vue # Distributed collection nodes
│   │   ├── ConfigList.vue        # System config browser
│   │   └── ... (20+ views)
│   ├── router/index.ts           # Route definitions with lazy loading
│   ├── types/                    # TypeScript type definitions
│   └── utils/                    # Utilities
│       ├── auth.ts               # Token localStorage accessor
│       ├── translate.ts          # i18n auto-translate wrapper
│       ├── date.ts               # Date formatting
│       ├── constants.ts          # App-wide constants
│       └── i18n/                 # Third-party auto-translate engine
├── public/
│   ├── js/theme.js               # Theme switching (light/dark)
│   ├── logo.svg                  # App logo
│   └── default-avatar.png        # Default user avatar
└── dist/                         # Build output (gitignored)
```

Sources: [README.md](web_ui/README.md#L42-L71), [source tree](web_ui/src/)

---

## Development Server Configuration

### Vite Dev Server

The Vite development server runs on **port 3000** bound to `0.0.0.0` (accessible from LAN/Docker). It proxies all backend API requests to avoid CORS issues during development. Sources: [vite.config.ts](web_ui/vite.config.ts#L32-L65)

```mermaid
flowchart LR
    A[Browser<br/>:3000] --> B[Vite Dev Server<br/>port 3000]
    B --> C[Proxy /api/*<br/>Proxy /views/*<br/>Proxy /rss/*<br/>Proxy /feed/*<br/>Proxy /files/*]
    C --> D[FastAPI Backend<br/>port 8001]
    B --> E[Vue HMR<br/>Hot Module Replacement]
```

| Proxy Path | Backend Target | Purpose |
|---|---|---|
| `/api` | `http://backend:8001` | REST API (articles, auth, configs) |
| `/views` | `http://backend:8001` | Server-rendered fallback views |
| `/rss` | `http://backend:8001` | RSS feed endpoints |
| `/feed` | `http://backend:8001` | Feed management |
| `/files` | `http://backend:8001` | File uploads/downloads |
| `/proxy` | `http://backend:8001` | External proxy through backend |
| `/static` | `http://backend:8001` | Static assets (shared with backend) |

The proxy target is resolved from the environment variable chain: `VITE_PROXY_TARGET` → `VITE_API_BASE_URL` → fallback `http://backend:8001/`. Sources: [vite.config.ts](web_ui/vite.config.ts#L12-L14)

### Environment Variables

Two `.env` files provide mode-specific configuration:

```ini
# .env.development
VITE_API_BASE_URL=http://localhost:8001/
VITE_APP_TITLE=微信公众号订阅助手Dev
VITE_APP_LOGIN_TITLE=登录
VITE_DEBUG_MODE=true
```

```ini
# .env.production
VITE_API_BASE_URL=/              # Relative path — backend serves static files
VITE_APP_TITLE=拾记
VITE_APP_LOGIN_TITLE=登录
VITE_DEBUG_MODE=false
```

| Variable | Type | Default | Description |
|---|---|---|---|
| `VITE_API_BASE_URL` | string | `/` | Backend API base URL; relative `/` in production means same-origin |
| `VITE_PROXY_TARGET` | string | `VITE_API_BASE_URL` | Dev proxy target (takes priority) |
| `VITE_APP_TITLE` | string | `拾记` | Application display name |
| `VITE_DEBUG_MODE` | boolean | `false` | Enables debug logging/features |
| `VITE_APP_LOGIN_TITLE` | string | `登录` | Login page heading text |
| `VITE_APP_COPYRIGHT` | string | — | Footer copyright text (displayed in watermark) |

Type safety is enforced through `env.d.ts` declaring the `ImportMetaEnv` interface. Sources: [.env.development](web_ui/.env.development#L1-L5), [.env.production](web_ui/.env.production#L1-L5), [env.d.ts](web_ui/src/env.d.ts#L1-L11)

---

## Quick Start

### Local Development (without Docker)

```bash
cd web_ui
npm install                    # Install all dependencies
npm run dev                    # Start Vite dev server on :3000
```

The backend must be running separately (see [Installation & Configuration from Source](3-installation-and-configuration-from-source)). The dev proxy forwards `/api` requests to `http://localhost:8001/` by default (configurable in `.env.development`). Sources: [package.json](web_ui/package.json#L6)

### Docker Development

A Dockerfile.dev is provided for containerized development with hot reload:

```bash
# From project root
docker build -f web_ui/Dockerfile.dev -t shiji-webui-dev .
docker run -p 3000:3000 -v $(pwd)/web_ui/src:/app/web_ui/src shiji-webui-dev
```

The `Dockerfile.dev` uses Node 20.18.3 slim image, installs dependencies, and runs `npm run dev -- --host 0.0.0.0 --port 5173`. Note the volume mount ensures HMR works inside the container. Sources: [Dockerfile.dev](web_ui/Dockerfile.dev#L1-L8)

### Production Build

```bash
cd web_ui
npm run build                    # Outputs to web_ui/dist/
```

Then copy the built assets to the backend's static directory:

```bash
# Via build.sh
bash build.sh                    # Copies dist/* → ../static/
```

This is the key integration point: the FastAPI backend serves the Vue 3 SPA from its `static/` directory. The production build uses relative paths (`base: "/"`) so it works seamlessly when served from any subpath. Sources: [build.sh](web_ui/build.sh#L1-L13), [vite.config.ts](web_ui/vite.config.ts#L17-L18)

---

## API Layer Architecture

### Axios HTTP Client

The foundation of API communication is a configured Axios instance with **request and response interceptors**. Sources: [http.ts](web_ui/src/api/http.ts#L1-L70)

```mermaid
flowchart TD
    A[Vue Component] --> B[API Module<br/>e.g., article.ts]
    B --> C[Axios Instance<br/>baseURL: /api/v1/]
    C --> D[Request Interceptor]
    D --> E{Token exists?}
    E -->|Yes| F[Add Bearer Token<br/>to Authorization header]
    E -->|No| G[Send without auth]
    F --> H[Backend API]
    G --> H
    H --> I[Response Interceptor]
    I --> J{code === 0?}
    J -->|Yes| K[Return data field]
    J -->|No| L{Mutation type<br/>response?}
    L -->|Yes| M[Return raw data]
    L -->|No| N{code === 401?}
    N -->|Yes| O[Redirect to /login]
    N -->|No| P[Show error message<br/>via Arco Message]
```

Key design decisions:
- **baseURL** is dynamically constructed as `<VITE_API_BASE_URL> + 'api/v1/'`, so all API calls use paths like `/wx/articles` relative to `/api/v1/`
- **Request interceptor** reads the JWT token from `localStorage` (via `getToken()`) and attaches it as `Authorization: Bearer <token>`
- **Response interceptor** normalizes the response: if `response.data.code === 0`, it returns the `data` field directly; if the response lacks a `code` field (e.g., login), it returns the full response; on 401, it forces a redirect to `/login`
- **100-second timeout** for long-running article fetch operations

Sources: [http.ts](web_ui/src/api/http.ts#L6-L11), [auth.ts](web_ui/src/utils/auth.ts#L1-L3)

### API Module Pattern

Each API module follows a consistent pattern—export typed interfaces for request/response, then export functions returning Axios promise calls:

```typescript
// src/api/article.ts — example pattern
export interface ArticleListParams {
  page?: number; pageSize?: number;
  search?: string; mp_id?: string;
}

export const getArticles = (params: ArticleListParams) => {
  return http.get('/wx/articles', {
    params: { offset, limit, ...params }
  })
}
```

This pattern is replicated across all 18 API modules covering articles, auth, cascade nodes, configuration, exports, filter rules, message tasks, recommendations, subscriptions, sys info, tags, task queues, and tools. Sources: [article.ts](web_ui/src/api/article.ts#L1-L189), [directory listing](web_ui/src/api/)

---

## Routing Architecture

The router uses `createWebHistory()` (HTML5 History mode) with **lazy-loaded views** and **role-based permission guards**. Sources: [router/index.ts](web_ui/src/router/index.ts#L1-L320)

```mermaid
flowchart TD
    A[URL Change] --> B[Vue Router]
    B --> C{Has requiresAuth?}
    C -->|No| D[Render Public View<br/>Login, ForgotPassword]
    C -->|Yes| E{User logged in?}
    E -->|No| F[Redirect to /login]
    E -->|Yes| G{Has permissions?}
    G -->|No| H[403 / Redirect]
    G -->|Yes| I[Render Lazy-loaded View]
```

### Route Map

| Path | View | Auth Required | Permission |
|---|---|---|---|
| `/` | `ArticleList` | Yes | — |
| `/login` | `Login` | No | — |
| `/change-password` | `ChangePassword` | Yes | — |
| `/edit-user` | `EditUser` | Yes | — |
| `/wechat/mp` | `WeChatMpManagement` | Yes | `wechat:manage` |
| `/configs` | `ConfigList` | Yes | `config:view` |
| `/configs/:key` | `ConfigDetail` | Yes | `config:view` |
| `/message-tasks` | `MessageTaskList` | Yes | `message_task:view` |
| `/sys-info` | `SysInfo` (lazy) | Yes | `admin` |
| `/tags` | `TagList` (lazy) | Yes | `tag:view` |
| `/access-keys` | `AccessKeyManagement` (lazy) | Yes | `admin` |
| `/cascade` | `CascadeManagement` (lazy) | Yes | `admin` |
| `/filter-rules` | `FilterRuleList` | Yes | `wechat:manage` |
| `/export/records` | `ExportRecords` | Yes | `config:view` |
| `/recommend` | `RecommendView` (lazy) | Yes | — |
| `/sources` | `SourcesView` (lazy) | Yes | — |
| `/task-queue` | `TaskQueueView` | Yes | — |

Views marked as **lazy** use dynamic `import()`: `component: () => import('@/views/SysInfo.vue')`. This enables code splitting—each lazy view becomes a separate JavaScript chunk loaded on demand. Sources: [router/index.ts](web_ui/src/router/index.ts#L1-L320)

---

## UI Component Architecture

### Design System

The global stylesheet defines an **Expo-inspired design system** using CSS custom properties. Over 100+ tokens define colors, typography, spacing, shadows, and border radii. The system is fully compatible with ArcoDesign's legacy CSS variable names. Sources: [style.css](web_ui/src/style.css#L1-L200)

```css
/* Core Design Tokens */
:root {
  --cloud-gray: #f0f0f3;       /* Page background */
  --pure-white: #ffffff;        /* Card surfaces */
  --near-black: #1c2024;        /* Primary text */
  --slate-gray: #60646c;        /* Secondary text */
  --border-lavender: #e0e1e6;  /* Subtle borders */
  --link-cobalt: #0d74ce;      /* Link blue */
  
  /* Typography Scale */
  --font-family: 'Inter', -apple-system, system-ui, sans-serif;
  
  /* Shadows */
  --shadow-whisper: 0px 3px 6px rgba(0,0,0,0.08);
  --shadow-elevated: 0px 10px 20px rgba(0,0,0,0.1);
  
  /* Legacy Arco Compatibility */
  --primary-color: #0d74ce;
  --color-text-1: #1c2024;
  --color-bg-1: #f0f0f3;
}
```

Sources: [style.css](web_ui/src/style.css#L33-L117)

### Layout Shell

`App.vue` is the root component, providing:
- **ArcoDesign `<a-layout>`** with header and content sections
- **Conditional header**: visible on all pages except login
- **Language selector**: an `<a-select>` dropdown with 80+ language options using the `i18n-jsautotranslate` library
- **User dropdown**: avatar, username, profile/change password/logout actions
- **WeChat QR auth modal**: accessible from the header scan icon or dropdown
- **Responsive font-size** using viewport-relative units

`BasicLayout.vue` wraps the router-view inside a watermark container (showing the app title and server IP) for brand consistency. Sources: [App.vue](web_ui/src/App.vue#L1-L200), [BasicLayout.vue](web_ui/src/components/Layout/BasicLayout.vue#L1-L26)

### Navigation

`Navbar.vue` provides a horizontal menu with 15+ navigation items, each with an ArcoDesign icon. Menu items include: Subscription Management, Recommended Content, Interaction History, Content Sources, Authorization Management, Export Records, Tag Management, Message Tasks, Filter Rules, Task Queue, Feed Status, Cascade Management, Access Keys, Exception Stats, Configuration, and System Info. The menu uses `selectedKeys` reactive state for active highlighting. Sources: [Navbar.vue](web_ui/src/components/Layout/Navbar.vue#L1-L100)

### Reusable Components

| Component | Purpose |
|---|---|
| `SearchBar.vue` | Debounced (300ms) search with IME composition support, abortable requests via `AbortController` |
| `ACodeEditor.vue` | Monaco Editor wrapper for YAML/JSON/config editing with syntax highlighting |
| `CronExpressionPicker.vue` | Visual cron expression builder for scheduled tasks |
| `ExportModal.vue` | Article export dialog (Markdown, DOCX, PDF, JSON) |
| `ResponsiveTable.vue` | Table with automatic mobile layout adjustment |
| `MpMultiSelect.vue` | Multi-select for WeChat Official Accounts |
| `TaskList.vue` | Real-time task queue display |
| `WechatAuthQrcode.vue` | QR code-based WeChat authorization |
| `CustomPieChart.vue` | SVG-based pie chart for statistics (no chart library dependency) |
| `TextIcon.vue` | Text-based avatar/icon fallback |
| `SystemResources.vue` | Real-time CPU and memory usage display |

Sources: [components directory](web_ui/src/components/)

### Responsive Article List

`ArticleList.vue` demonstrates the responsive pattern used throughout the app. It detects `window.innerWidth < 768` and conditionally renders either **ArticleListDesktop** (table-based, multi-column) or **ArticleListMobile** (card-based, single-column). A resize listener updates the view on orientation changes. Sources: [ArticleList.vue](web_ui/src/views/ArticleList.vue#L1-L29), [article/ directory](web_ui/src/views/article/)

---

## Multi-Language & Theme System

### i18n — Client-Side Auto-Translation

The frontend uses an unconventional but effective approach: a third-party auto-translate library (`i18n-jsautotranslate` v3.17.0) that performs **client-side DOM translation** via a remote translation API. The `translate.ts` wrapper persists the selected language to `localStorage` and triggers translation on page load. Sources: [translate.ts](web_ui/src/utils/translate.ts#L1-L46), [i18n/index.js](web_ui/src/utils/i18n/index.js#L1-L200)

The language selector in `App.vue` offers 80+ languages, from common (English, Chinese, Japanese) to rare (Kinyarwanda, Dogri, Gothic). When a language is selected, `setCurrentLanguage()` saves the preference and calls the translation engine. Sources: [App.vue](web_ui/src/App.vue#L13-L106)

### Theme Switching

The `public/js/theme.js` script handles theme toggling via `data-theme` attribute on the `<html>` element. Themes are persisted to `localStorage` with the key `"theme"`. The script also manages mobile menu toggling and theme dropdown interactions. Sources: [theme.js](web_ui/public/js/theme.js#L1-L80)

---

## Testing

The project uses **Vitest** for unit testing (configured with `happy-dom` environment) and **Playwright** for end-to-end testing. Tests are placed alongside their components as `.spec.ts` or `.e2e.spec.ts` files.

```bash
npm run test            # Run unit tests once
npm run test:watch      # Watch mode
```

Current test files include `SearchBar.spec.ts`, `RecommendView.spec.ts`, `RecommendView.e2e.spec.ts`, and `SourcesView.spec.ts`. The Vitest configuration is embedded in `vite.config.ts` with `globals: true` for auto-injected test utilities. Sources: [package.json](web_ui/package.json#L9-L10), [vite.config.ts](web_ui/vite.config.ts#L69-L71)

---

## Troubleshooting

| Problem | Cause | Solution |
|---|---|---|
| API 404 errors on dev | Backend not running or wrong proxy target | Start FastAPI backend first; verify `VITE_API_BASE_URL` in `.env.development` |
| Blank page in production | Static files not copied | Run `bash build.sh` to copy `dist/` to `../static/` |
| CORS errors in dev | Direct API access without proxy | Use Vite proxy (don't call backend directly) |
| HMR not working in Docker | Volume mount missing | Mount `web_ui/src:/app/web_ui/src` in Docker run command |
| Language translation not working | Remote API unreachable | Check `i18n-jsautotranslate` has network access to its translation API |
| Monaco Editor loads slowly | Large number of language workers | Only the languages used in config editing are loaded |

---

## Next Steps

Now that your development environment is configured, explore the deeper architecture:

- [System Architecture: FastAPI Backend + Vue 3 Frontend](6-system-architecture-fastapi-backend-vue-3-frontend) — understand how frontend and backend integrate at the infrastructure level
- [Vue 3 Web UI: Component Architecture & Page Routing](23-vue-3-web-ui-component-architecture-and-page-routing) — deep dive into each view's implementation
- [Multi-Language i18n System & Theme Support](24-multi-language-i18n-system-and-theme-support) — how the auto-translate engine works under the hood
- [Configuration Management: YAML with Environment Variable Injection](7-configuration-management-yaml-with-environment-variable-injection) — how the frontend accesses system config through the API