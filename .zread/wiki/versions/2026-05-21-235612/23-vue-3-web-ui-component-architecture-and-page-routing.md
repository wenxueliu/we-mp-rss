The Vue 3 frontend serves as the administrative interface for the RSS subscription system, providing a responsive Single Page Application (SPA) built on **Vue 3 + TypeScript + Arco Design System**. This documentation maps the complete component hierarchy, routing architecture, and API layer design—essential knowledge for anyone extending the UI or debugging frontend behavior.

---

## Architecture Overview

The frontend follows a **layered SPA architecture** with three distinct tiers: the **View Layer** (pages and routing), the **Component Layer** (reusable UI elements), and the **API Layer** (typed HTTP client). The diagram below shows the structural relationship between these layers:

```mermaid
flowchart TB
    subgraph Entry
        main.ts[main.ts: App Bootstrap]
        App.vue[App.vue: Root Shell]
    end

    subgraph Router
        router/index.ts[Vue Router: createWebHistory]
        guard[beforeEach: Token Verification & Redirect]
    end

    subgraph Views[View Layer — 25+ Page Views]
        Login.vue
        ArticleList.vue --> article/[Desktop, Mobile]
        RecommendView.vue
        SourcesView.vue
        CascadeManagement.vue
        WechatStatus.vue
        SysInfo.vue
        TaskQueueView.vue
        MessageTaskList.vue
        FilterRuleList.vue
        TagList.vue
        ConfigList.vue
        KnowledgeView.vue
        InteractionHistoryView.vue
        ExportRecords.vue
        More[... additional admin views]
    end

    subgraph Components[Component Layer]
        Layout[Navbar.vue + BasicLayout.vue]
        Shared[SearchBar, ExportModal, TaskList, WechatAuthQrcode]
        Visualization[CustomPieChart, SystemResources]
        Editor[ACodeEditor, CronExpressionPicker]
        Reusable[RecommendationCard, ResponsiveTable, MpMultiSelect, TextIcon]
    end

    subgraph API[API Layer — Axios HTTP Client]
        http.ts[Base Instance + Interceptors]
        Services[auth, article, subscription, recommend, cascade ... 17 modules]
    end

    main.ts --> App.vue
    App.vue --> router/index.ts
    router/index.ts --> Views
    
    Views -- uses --> Components
    Views -- calls --> API
    
    App.vue -- provides --> provide('showAuthQrcode') --> Components
```

Sources: [App.vue](web_ui/src/App.vue#L1-L479), [main.ts](web_ui/src/main.ts#L1-L22), [router/index.ts](web_ui/src/router/index.ts#L1-L320)

---

## Entry Point & Application Bootstrap

The application initializes from `main.ts`, which performs three critical registrations before mounting:

| Registration | Library | Purpose |
|---|---|---|
| UI Framework | `@arco-design/web-vue` | Button, Card, Table, Modal, Form — 60+ components |
| Icons | `@arco-design/web-vue/es/icon` | 100+ SVG icons used across menus and actions |
| Router | `vue-router` (v4) | SPA navigation with history mode |

The root component `App.vue` acts as the **shell layout** — it renders the persistent header (with logo, language selector, user dropdown) and conditionally shows the login page or the authenticated layout. The header is hidden on the login route via a `v-if="route.path !== '/login'"` check.

A critical architectural decision is the **provide/inject pattern** for cross-component communication: `App.vue` provides a `showAuthQrcode` function via Vue's `provide()` mechanism, allowing any descendant component to trigger the WeChat QR code authorization modal without prop drilling.

Sources: [main.ts](web_ui/src/main.ts#L1-L22), [App.vue](web_ui/src/App.vue#L1-L60)

---

## Router Architecture: Guard, Routes, and Lazy Loading

The router configuration in `router/index.ts` defines two major route groups:

### Route Hierarchy

```
/                           → BasicLayout → ArticleList (Home, requiresAuth)
/login                      → Login (no auth)
/forgot-password            → ForgotPassword (no auth)
/reader                     → NovelReader (requiresAuth)

Under BasicLayout (authenticated):
/                           → ArticleList (Home)
/change-password            → ChangePassword
/edit-user                  → EditUser
/recommend                  → RecommendView
/sources                    → SourcesView
/knowledge                  → KnowledgeView
/interaction-history        → InteractionHistoryView
/wechat/mp                  → WeChatMpManagement
/wechat-status              → WechatStatus
/configs                    → ConfigList
/configs/:key               → ConfigDetail
/export/records             → ExportRecords
/message-tasks              → MessageTaskList
/message-tasks/add          → MessageTaskForm
/message-tasks/edit/:id     → MessageTaskForm
/tags                       → TagList
/tags/add                   → TagForm
/tags/edit/:id              → TagForm
/filter-rules               → FilterRuleList
/filter-rules/add           → FilterRuleForm
/filter-rules/edit/:id      → FilterRuleForm
/task-queue                 → TaskQueueView
/access-keys                → AccessKeyManagement
/cascade                    → CascadeManagement
/cascade/feed-status        → CascadeFeedStatus
/env-exception              → EnvExceptionStats
/sys-info                   → SysInfo
```

### Navigation Guard with Token Verification

The `beforeEach` guard implements a robust authentication flow:

1. **Route classification**: Routes without `requiresAuth` metadata (login, forgot-password) pass through immediately
2. **Token presence check**: Reads `localStorage.getItem('token')` — if absent, redirects to `/login?redirect=<original_path>`
3. **Token validity verification**: Dynamically imports `verifyToken()` from `@/api/auth` and calls the backend. On failure, clears token storage and redirects with a `session_expired` error flag

```typescript
// router/index.ts (simplified guard logic)
router.beforeEach(async (to, from, next) => {
  if (!to.meta.requiresAuth) return next()
  const token = localStorage.getItem('token')
  if (!token) return next({ path: '/login', query: { redirect: to.fullPath } })
  try {
    const { verifyToken } = await import('@/api/auth')
    await verifyToken()
    next()
  } catch {
    localStorage.removeItem('token')
    next({ path: '/login', query: { redirect: to.fullPath, error: 'session_expired' } })
  }
})
```

**Lazy loading** is employed for 13 of 25+ views (using `() => import('@/views/...')`), specifically for admin-oriented pages like `SysInfo`, `AccessKeyManagement`, `CascadeManagement`, `EnvExceptionStats`, `TagForm`, and `KnowledgeView`. This keeps the initial bundle lean—only the primary views (ArticleList, Login, ConfigList, and core management pages) are eagerly loaded.

Sources: [router/index.ts](web_ui/src/router/index.ts#L1-L320)

---

## Component Layer: Layout, Shared, and Domain-Specific Components

The component layer is organized into four functional categories:

### Layout Components

| Component | File | Responsibility |
|---|---|---|
| `BasicLayout.vue` | `components/Layout/BasicLayout.vue` | Wraps content in `<a-watermark>` + renders `Navbar` + `<router-view>` |
| `Navbar.vue` | `components/Layout/Navbar.vue` | Horizontal menu with 15 navigation items, responsive (text hidden below 1024px) |

The `Navbar` component uses `watchEffect` to keep the `selectedKeys` synchronized with the current route path, and applies Arco's horizontal menu mode with custom Expo-style CSS (pill-shaped items, hover transitions). On screens narrower than 1024px, navigation text labels are hidden and only icons remain visible.

### Shared/Reusable Components

| Component | Purpose | Key Feature |
|---|---|---|
| `SearchBar.vue` | Full-text search with debounce (300ms) | `AbortController` for request cancellation, IME composition handling |
| `ExportModal.vue` | Article export configuration dialog | Multi-format selection (PDF/DOCX/MD/JSON/CSV), page range, image options |
| `TaskList.vue` | Responsive task table/list | Auto-switches between `<a-table>` (desktop) and `<a-list>` (mobile) via `isMobile` prop |
| `WechatAuthQrcode.vue` | WeChat QR code authorization | Polls QR code status every 3s, 500-retry timeout (~8.3 min) |
| `RecommendationCard.vue` | Content recommendation display | Like/dislike/skip/save actions, score badges |
| `CustomPieChart.vue` | SVG-based resource usage chart | Color gradient from green→red based on percentage |
| `SystemResources.vue` | Real-time CPU/Memory/Disk monitoring | 2s polling interval with lifecycle-aware cleanup |
| `ACodeEditor.vue` | Code editing (Monaco Editor) | Used in config detail views |
| `CronExpressionPicker.vue` | CRON expression builder | For scheduled tasks |
| `MpMultiSelect.vue` | Multi-account selector | For message task target selection |
| `ResponsiveTable.vue` | Generic responsive data table | |

The `SearchBar` component demonstrates a well-engineered pattern for real-time search: it debounces input at 300ms, uses `AbortController` to cancel in-flight requests when the query changes, and properly handles IME composition events (important for CJK text input).

Sources: [SearchBar.vue](web_ui/src/components/SearchBar.vue#L1-L149), [TaskList.vue](web_ui/src/components/TaskList.vue#L1-L197), [WechatAuthQrcode.vue](web_ui/src/components/WechatAuthQrcode.vue#L1-L113), [RecommendationCard.vue](web_ui/src/components/RecommendationCard.vue#L1-L164)

---

## View Layer: Page Composition Patterns

The view layer comprises 25+ page components, each encapsulating a distinct functional domain. Below are the key architectural patterns found across views:

### Article List: Adaptive Rendering Pattern

`ArticleList.vue` serves as a **routing switch** that detects viewport width and renders either `ArticleListDesktop` or `ArticleListMobile`. It listens to the `resize` event and uses a 768px breakpoint:

- **Desktop (`ArticleListDesktop.vue`, ~1550 lines)**: Three-column layout with left sidebar (MP list with search/filter/status toggle), center content area (article table with column customization), and embedded detail drawer
- **Mobile (`ArticleListMobile.vue`, ~754 lines)**: Single-column list with bottom-drawer MP selection, inline article reader, and infinite-scroll-style "load more" pagination

The desktop article table supports **column visibility customization** — users can toggle columns via a dropdown checkbox menu, with certain columns marked as required (non-dismissable).

### Recommendation View: State Machine Pattern

`RecommendView.vue` implements a multi-state content display machine:

```
Initial Load → Loading State → Content List (with pagination)
                           → Empty State
User Search  → Searching State → Search Results
                              → Search Error (with retry button)
                              → Search Empty
User Refresh → Clear Search → Reload Content List
```

The `SearchBar` component emits `search`, `clear`, `searching`, and `error` events, which the view uses to orchestrate state transitions. The `RecommendationCard` child component handles user interactions (like/dislike/skip/save) and emits an `interact` event to refresh the list.

### Cascade Management: Multi-Tab Dashboard

`CascadeManagement.vue` (~868 lines) demonstrates a **complex multi-tab administration interface** with four distinct data views:

| Tab | Data Source | Pagination |
|---|---|---|
| Nodes | `listNodes()` | In-memory (small datasets) |
| Sync Logs | `getSyncLogs()` | Server-side (limit/offset) |
| Allocations | `getAllocations()` | 50 items per request |
| Feed Status | `getFeedStatus()` | Server-side (limit/offset) |

Each tab manages its own loading state, error handling, and data refresh independently. A statistics banner shows pending/executing/completed/failed task counts and online node count.

Sources: [ArticleList.vue](web_ui/src/views/ArticleList.vue#L1-L29), [RecommendView.vue](web_ui/src/views/RecommendView.vue#L1-L281), [CascadeManagement.vue](web_ui/src/views/CascadeManagement.vue#L1-L200)

---

## API Layer: Typed HTTP Client Architecture

The API layer is built on a single Axios instance configured in `api/http.ts` with a clean separation of concerns:

### Axios Configuration

The base URL is constructed as `${VITE_API_BASE_URL || ''}api/v1/`, allowing the same client to work in development (with Vite proxy) and production (with backend behind same origin). The request timeout is set to 100 seconds (suitable for article fetch operations).

### Interceptor Pipeline

**Request interceptor**: Attaches the Bearer token from `localStorage.getItem('token')` to every outgoing request.

**Response interceptor** implements a multi-tier response normalization:

```
Response received
├── code === 0    → Return data or detail field
├── code === 401  → Redirect to /login, reject with message
├── No 'code' field → Return raw response (login responses)
├── JSON content-type → Show error toast, reject
└── Non-JSON → Return raw response (blob downloads, HTML)
```

This design handles three response patterns from the backend: the standard `{code: 0, data: {...}}` format, flat authentication responses, and binary file downloads.

### Service Module Organization

17 API modules each map to a backend router group:

| Module | Base Path | Key Endpoints |
|---|---|---|
| `auth.ts` | `/wx/auth` | login, verifyToken, QRCode, checkQRCodeStatus, refreshToken, logout, password reset |
| `article.ts` | `/wx/articles` | getArticles (paginated), getArticleDetail (with prev/next), CRUD, read/favorite toggle, refresh |
| `subscription.ts` | `/wx/mps` | getSubscriptions, searchBiz, add/delete/update MP, addFeaturedArticle, UpdateMps |
| `recommend.ts` | `/wx/recommend` | getContents, interact, getKnowledge, getSources, CRUD for sources, getPreferences |
| `cascade.ts` | `/wx/cascade` | create/list/update/delete nodes, generateCredentials, testConnection, getSyncLogs, getAllocations, dispatchTask, getFeedStatus |
| `taskQueue.ts` | `/wx/task-queue` | getQueueStatus, getQueueHistory, clearQueue/History, getSchedulerStatus/Jobs |
| `configManagement.ts` | `/wx/configs` | CRUD for configuration entries |
| `messageTask.ts` | `/wx/message_tasks` | CRUD, run/test, job refresh |
| `tools.ts` | `/wx/tools` | exportArticles, getExportRecords |
| `export.ts` | `/wx/export` | ExportOPML, ExportMPS (blob), ImportMPS, Tag export/import |
| `filterRule.ts` | `/wx/filter-rules` | Filter rule CRUD |
| `sysInfo.ts` | `/wx/sys` | getSysInfo, getSysResources |
| `envException.ts` | `/wx/env-exception` | getEnvExceptionStats, getTodayStats |
| `accessKey.ts` | `/wx/access-keys` | Access key management |
| `user.ts` | `/wx/user` | User profile operations |
| `tags.ts` | `/wx/tags` | Tag CRUD |
| `file.ts` | `/files` | File upload/download |

All modules import the shared `http` instance and export typed interfaces for their domain models, ensuring type safety throughout the data flow.

Sources: [http.ts](web_ui/src/api/http.ts#L1-L70), [article.ts](web_ui/src/api/article.ts#L1-L189), [auth.ts](web_ui/src/api/auth.ts#L1-L126), [recommend.ts](web_ui/src/api/recommend.ts#L1-L200), [cascade.ts](web_ui/src/api/cascade.ts#L1-L201)

---

## Internationalization & Utility Layer

### i18n System

The frontend uses a non-standard but lightweight translation approach via the `i18n-jsautotranslate` npm package, integrated in `App.vue`'s `<script setup>`. The system:

1. Stores the selected language in `localStorage` under key `"language"`
2. On route changes, checks if the body text hash has changed (via `utils/translate.ts`)
3. If changed, calls `translate.changeLanguage()` after a 1-second delay
4. The header provides a dropdown with **70+ language options** (from English to rare languages like Kinyarwanda, Bambara, and Hawaiian)

A content hash system (`utils/translate.ts`) prevents redundant translation calls by computing a hash of `document.body.innerText` and comparing it to the stored hash in `localStorage`.

### Utility Modules

| Module | Purpose |
|---|---|
| `utils/auth.ts` | Token retrieval wrapper (`getToken()`) |
| `utils/constants.ts` | Avatar URL resolution, image proxy helper |
| `utils/date.ts` | Date/time formatting utilities |
| `utils/browserNotification.ts` | Browser notification permission initialization |
| `utils/translate.ts` | Hash-based page translation triggers |

Sources: [translate.ts](web_ui/src/utils/translate.ts#L1-L46), [constants.ts](web_ui/src/utils/constants.ts#L1-L13)

---

## Build Configuration & Development Setup

The Vite configuration (`vite.config.ts`) sets up:

- **Path alias**: `@` maps to `./src` for clean imports
- **Dev proxy**: Routes `/api`, `/views`, `/proxy`, `/static`, `/files`, `/rss`, `/feed` to the backend (default: `http://backend:8001/`)
- **Build output**: `dist/` directory with flat asset structure (suitable for Flutter WebView embedding)
- **Test environment**: Vitest with happy-dom for component testing

Dependencies are minimal by design — Vue 3, Vue Router 4, Arco Design Vue 2.57+, Axios, and the translation utility. Playwright is available in dev dependencies for E2E testing.

Sources: [vite.config.ts](web_ui/vite.config.ts#L1-L72), [package.json](web_ui/package.json#L1-L31)

---

## Summary: Architectural Patterns

The Vue 3 frontend employs four key architectural patterns worth understanding as you extend it:

1. **Adaptive Rendering via Viewport Detection**: `ArticleList.vue` demonstrates how a parent component can detect mobile vs. desktop viewports and delegate to entirely different child component trees — preserving separate UX paradigms without conditional CSS complexity.

2. **Provide/Inject for Cross-Cutting Concerns**: The WeChat QR code authorization flow uses `provide()` at the root level, allowing any deeply nested component to trigger authorization without prop drilling through potentially 4-5 component layers.

3. **Response Normalization at the HTTP Layer**: The axios interceptor in `http.ts` handles three distinct response formats transparently, so individual API modules work with clean data objects rather than raw HTTP responses.

4. **Lazy Loading by Access Level**: Views are split into eagerly loaded (core user-facing pages) and lazy loaded (admin tools) bundles, optimizing initial load time while keeping admin functionality available on demand.

For the next step in understanding the frontend, explore the [Multi-Language i18n System & Theme Support](24-multi-language-i18n-system-and-theme-support) page, or dive into how the frontend connects to specific backend features by examining the [REST API Layer: Router Structure & Endpoint Design](18-rest-api-layer-router-structure-and-endpoint-design).