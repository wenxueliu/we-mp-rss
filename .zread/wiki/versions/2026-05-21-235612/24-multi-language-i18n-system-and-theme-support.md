The Shiji frontend implements a unique approach to internationalization that diverges sharply from traditional i18n patterns. Rather than maintaining language-specific JSON/YAML resource files with key-value pairs, the system uses **runtime DOM auto-translation** via the `i18n-jsautotranslate` (translate.js) library. Theme support follows a complementary philosophy: a single, meticulously crafted **Expo-inspired light theme** defined entirely through CSS custom properties, with no dark mode toggle or dynamic theme switching. This page documents how both systems work, their integration points, and their architectural rationale.

Sources: [package.json](web_ui/package.json#L14), [style.css](web_ui/src/style.css#L32-L88)

---

## Architecture Overview: The Declarative i18n Pattern

The diagram below illustrates how the i18n system interacts with the application at runtime:

```mermaid
flowchart TB
    User([User]) --> |Selects Language| Select[Language Selector\n&lt;a-select&gt; in App.vue]
    Select --> |calls| SetLang[setCurrentLanguage()]
    SetLang --> |1. Calls| TranslateJS[translate.changeLanguage()]
    SetLang --> |2. Writes| LS[localStorage\n'language' key]
    TranslateJS --> |3. Triggers| Execute[translate.execute()]
    Execute --> |4. Scans DOM| DOM[Entire DOM Tree]
    Execute --> |5. Detects text nodes| TextNodes[Text Nodes]
    TextNodes --> |6. Sends to API| API[Translation API\nclient.edge or cloud]
    API --> |7. Returns translated text| DOM
    DOM --> |8. Re-renders| Render[Translated Page]

    subgraph "Persistence Check"
        Init[App.vue onMounted] --> |checks| translatePage[]
        translatePage --> |reads| LS
        translatePage --> |hash comparison| HashCheck{Has text changed?}
        HashCheck --> |Yes| Execute
        HashCheck --> |No| Skip[Skip translation]
    end
```

The fundamental insight here is **shift from compile-time to runtime translation**. Traditional i18n requires developers to:
1. Create key-value translation files for every supported language
2. Replace all hardcoded strings with template interpolation (`{{ $t('key') }}`)
3. Build with all language bundles included

The Shiji approach eliminates step 1 and 2 entirely. The library scans the **rendered DOM**, identifies translatable text nodes, sends them to a cloud translation service, and replaces them with the translated version — all without touching the source templates. This means every string rendered by Vue, Arco Design, or hardcoded in templates is automatically translatable.

Sources: [App.vue](web_ui/src/App.vue#L221-L231), [translate.ts](web_ui/src/utils/translate.ts#L1-L46)

---

## The `i18n-jsautotranslate` Library

The core dependency is `i18n-jsautotranslate` (translate.js) v3.17.0, an MIT-licensed library by 管雷鸣 (xnx3). It is vendored directly into the project at `web_ui/src/utils/i18n/` — a self-contained `index.js` file of ~8000 lines that implements the entire translation engine.

### Key Characteristics

| Property | Implementation Detail |
|---|---|
| **Version** | 3.17.0 (2025-07-03) |
| **License** | MIT |
| **Translation Engine** | Cloud-based API (`client.edge`) via `translate.service.use('client.edge')` |
| **DOM Scanning** | Recursive walk of all child nodes, text-only nodes (skips scripts, styles, hidden elements) |
| **Caching** | Three-tier: browser localStorage (primary), session memory, preloaded translations |
| **Language Support** | ~90+ languages (configured via the `<a-select>` options in App.vue) |
| **Configuration Files** | None required — language resource files are not used |

The library is imported in `App.vue` at the top level:

```typescript
import translate from 'i18n-jsautotranslate'
```

And also imported via the local vendored copy in `translate.ts`:

```typescript
import { trans as translate } from "./i18n/index.js";
```

The vendored copy is the **same codebase** as the npm package — it is stored locally to ensure version stability and allow offline customization without depending on npm registry availability.

Sources: [package.json](web_ui/package.json#L14), [translate.ts](web_ui/src/utils/translate.ts#L1), [i18n/index.js](web_ui/src/utils/i18n/index.js#L9-L13)

---

## Language Selection UI

The language selector is rendered in the `App.vue` header as an Arco Design `<a-select>` component. It is positioned in the **header-left** area, adjacent to the application logo and title.

### Selector Implementation

```html
<a-select :defaultValue="currentLanguage" v-model:value="currentLanguage" @change="handleLanguageChange">
  <a-option value="">禁用</a-option>
  <a-option value="chinese_simplified">简体中文</a-option>
  <a-option value="chinese_traditional">繁體中文</a-option>
  <a-option value="english" selected="selected">English</a-option>
  <!-- 80+ additional language options follow the same pattern -->
</a-select>
```

The selector provides **90+ language options**, including major languages (English, Chinese, Japanese, French, German, Russian, Spanish, Arabic, Hindi, Korean) and less common ones (Guarani, Kinyarwanda, Hausa, Yoruba, Bambara, Ewe, Oromo). The first option — value `""` — is explicitly labeled "禁用" (Disable), allowing users to revert to the original untranslated state.

### Language Value Convention

The language values use **lowercase English identifiers** (e.g., `chinese_simplified`, `chinese_traditional`, `english`, `russian`, `japanese`), not ISO language codes (which would be `zh-CN`, `zh-TW`, `en`, `ru`, `ja`). This is the convention required by translate.js v2/v3 API. The library internally maps these identifiers to the appropriate translation service parameters.

Sources: [App.vue](web_ui/src/App.vue#L22-L125), [App.vue](web_ui/src/App.vue#L225-L231)

---

## Language Persistence & Lifecycle Management

The language preference is managed through the `translate.ts` utility module, which provides three exported functions that wrap translate.js with project-specific persistence logic.

### `setCurrentLanguage(language: string)`

Called when the user selects a language from the dropdown:

```typescript
export const setCurrentLanguage = (language: string) => {
  translate.changeLanguage(language);
  localStorage.setItem("language", language);
};
```

This performs two actions atomically:
1. **Triggers the translation engine** via `translate.changeLanguage()` — which calls `translate.execute()` and may reload the page depending on translation state
2. **Persists the selection** to `localStorage` under the key `"language"`

### `translatePage()`

Called during `onMounted` lifecycle hook in `App.vue` to restore the user's previous language selection:

```typescript
export const translatePage = () => {
  const savedLanguage = localStorage.getItem("language");
  if (savedLanguage) {
    setTimeout(() => {
      if (!Has_Change()) {
        return;
      }
      translate.changeLanguage(savedLanguage);
      set_hash();
    }, 1000);
  }
};
```

This introduces a **1-second delay** (using `setTimeout`) before attempting translation — allowing Vue to complete its initial render cycle so the DOM is fully populated. It also includes a **hash-based change detection** mechanism to avoid re-translating if the DOM content hasn't changed since the last translation.

### Hash-Based Change Detection

The `translate.ts` module implements a content fingerprinting system:

| Function | Purpose |
|---|---|
| `hash(str: string)` | Computes a 32-bit integer hash from a string (Fowler-Noll-Vo variant) |
| `set_hash()` | Computes hash of `document.body.innerText` and stores in `localStorage` key `"c-Hash-Body"` |
| `get_hash()` | Retrieves the stored hash |
| `Has_Change()` | Compares current body text hash against stored hash — returns `true` if different |

This prevents redundant API calls when navigating between views that share the same DOM content structure.

Sources: [translate.ts](web_ui/src/utils/translate.ts#L1-L46)

---

## Integration Points Across the Application

The i18n system is integrated at two levels in the component hierarchy:

### Level 1: Root Component (`App.vue`)

The primary integration point. `App.vue` handles:
- **Importing** the library and utility functions
- **Rendering** the language selector in the header
- **Initializing** translation on mount via `translatePage()`
- **Providing** translation change handler (`handleLanguageChange`)

```typescript
// App.vue <script setup>
import translate from 'i18n-jsautotranslate'
import { translatePage, setCurrentLanguage } from '@/utils/translate';

const currentLanguage = ref(localStorage.getItem('language') || 'chinese_simplified');

const handleLanguageChange = (language: string) => {
  setCurrentLanguage(language);
  currentLanguage.value = language;
};

onMounted(() => {
  translatePage();  // Restore previous language selection
});
```

### Level 2: Article List View (`ArticleListDesktop.vue`)

The desktop article list explicitly imports and calls `translatePage` to ensure translations are applied after dynamic content loading. This is necessary because article lists are fetched asynchronously and rendered after the initial page load — the root `onMounted` hook completes before the API response arrives, so a secondary translation trigger is needed.

```typescript
import { translatePage, setCurrentLanguage } from '@/utils/translate';
```

Sources: [App.vue](web_ui/src/App.vue#L221-L334), [ArticleListDesktop.vue](web_ui/src/views/article/ArticleListDesktop.vue#L272)

---

## The Hidden Select Widget

The translate.js library automatically creates a `<select>` language widget inside an element with id `"translate"`. In the Shiji project, this default widget is **hidden via CSS**, replaced entirely by the Arco Design `<a-select>` in the header:

```css
#translate {
  display: none !important;
  position: fixed;
  top: 105px;
  right: 40px;
  z-index: 1000;
}

@media screen and (max-width: 768px) {
  #translate {
    position: fixed;
    top: 135px;
    left: 44px;
  }
}
```

The `!important` flag ensures the library cannot programmatically show its widget. The positioning rules (`top: 105px`, `right: 40px`) are vestigial — they would only take effect if the `display: none` rule were somehow removed. The responsive override (`top: 135px`, `left: 44px` on mobile) follows the same pattern, suggesting defensive styling for edge cases.

The library's `selectLanguageTag.show` property is implicitly set to `true` (the default), but since the target `#translate` element is hidden via CSS, the default widget never appears. The actual language switching is driven entirely through `translate.changeLanguage()` calls.

Sources: [style.css](web_ui/src/style.css#L535-L552)

---

## Expo-Inspired Design System: Theme Architecture

The project employs a **single, fixed light theme** — there is no dark mode toggle, no dynamic theme switching, and no user-selectable theme preference. The theme is defined through CSS custom properties (design tokens) in `style.css`, organized into semantic categories.

### Design Token Categories

```css
:root {
  /* Primary Colors */
  --expo-black: #000000;
  --near-black: #1c2024;

  /* Links & Accents */
  --link-cobalt: #0d74ce;
  --legal-blue: #476cff;
  --widget-sky: #47c2ff;

  /* Surfaces */
  --cloud-gray: #f0f0f3;
  --pure-white: #ffffff;
  --widget-dark: #1a1a1a;

  /* Neutrals */
  --slate-gray: #60646c;
  --silver: #b0b4ba;
  --light-silver: #cccccc;
  --charcoal: #333333;

  /* Semantic Colors */
  --warning-amber: #ab6400;
  --destructive-rose: #eb8e90;
  --success-color: #00B42A;
  --danger-color: #F53F3F;

  /* Shadows */
  --shadow-whisper: 0px 3px 6px rgba(0,0,0,0.08), 0px 2px 4px rgba(0,0,0,0.07);
  --shadow-elevated: 0px 10px 20px rgba(0,0,0,0.1), 0px 3px 6px rgba(0,0,0,0.05);

  /* Spacing Scale (4px base unit) */
  --space-1: 1px;
  --space-4: 4px;
  --space-8: 8px;
  --space-16: 16px;
  --space-24: 24px;
  --space-32: 32px;
  --space-48: 48px;
  --space-64: 64px;
  --space-96: 96px;

  /* Border Radius */
  --radius-squared: 4px;
  --radius-subtle: 6px;
  --radius-comfortable: 8px;
  --radius-generous: 16px;
  --radius-pill: 9999px;
}
```

### Arco Design Compatibility Layer

The theme also defines a set of **legacy Arco Design variables** (`--color-text-1` through `--color-fill-4`, `--color-primary-light-1` through `--color-primary-light-3`, etc.) mapped to the Expo design tokens. This ensures that Arco Design components (tables, cards, buttons, modals, inputs) automatically inherit the project's design language without requiring per-component style overrides.

| Arco Variable | Expo Token Equivalent | Purpose |
|---|---|---|
| `--color-bg-1` | `--cloud-gray` (#f0f0f3) | Primary page background |
| `--color-bg-2` | `--pure-white` (#ffffff) | Card/surface background |
| `--color-text-1` | `--near-black` (#1c2024) | Primary text color |
| `--color-text-2` | `--slate-gray` (#60646c) | Secondary/muted text |
| `--color-border` | `--border-lavender` (#e0e1e6) | Border color |
| `--color-link` | `--link-cobalt` (#0d74ce) | Link color |

### Expo-Style Component Classes

The design system includes a set of reusable CSS classes implementing the "Expo-inspired" visual language:

| Class | Purpose | Visual Characteristics |
|---|---|---|
| `.card-expo` | Content cards | White background, soft shadow, hover elevation |
| `.headline-display` | Hero titles | 64px, bold, tight letter-spacing |
| `.headline-section` | Section headers | 48px, semi-bold, -2px letter-spacing |
| `.btn-pill` | Secondary buttons | Pill-shaped, white bg, subtle shadow |
| `.btn-pill-dark` | Primary CTA buttons | Pill-shaped, black bg, white text |
| `.badge-pill` | Status indicators | Pill-shaped, with colored dot (success/warning/danger) |
| `.input-expo` | Text inputs | Subtle border, focus ring with blue glow |

Sources: [style.css](web_ui/src/style.css#L1-L552)

---

## Theme Consistency Across Components

The theme is enforced consistently across all views through a combination of:

### 1. Global CSS Variables in `:root`

Defined once in `style.css`, consumed by all components via `var(--token-name)`. This includes both Expo tokens and Arco compatibility variables.

### 2. Scoped Component Styles

Each `.vue` component defines its own scoped styles but references the global CSS variables. For example, `App.vue` uses:

```css
.app-container {
  min-height: 100vh;
  background: var(--cloud-gray);
}

.app-header {
  background: var(--pure-white);
  border-bottom: 1px solid var(--border-lavender);
}
```

### 3. Arco Design Overrides

Global overrides in `style.css` reshape Arco Design defaults to match the Expo aesthetic:

```css
.arco-card {
  border-radius: var(--radius-comfortable) !important;
  border-color: var(--border-lavender) !important;
}

.arco-table-th {
  background: var(--cloud-gray) !important;
  color: var(--slate-gray) !important;
}

.arco-btn {
  border-radius: var(--radius-subtle) !important;
}
```

### 4. Responsive Adjustments

The theme includes responsive breakpoints for mobile optimization:

| Breakpoint | Adjustments |
|---|---|
| `max-width: 768px` | Reduced headline sizes (64px → 36px), tighter card padding, section spacing halved |
| `max-width: 1024px` | Navbar text hidden, icons-only navigation |
| `max-width: 720px` | Header right section (user menu) hidden |

Sources: [style.css](web_ui/src/style.css#L499-L552), [App.vue](web_ui/src/App.vue#L340-L356), [Navbar.vue](web_ui/src/components/Layout/Navbar.vue#L197-L200)

---

## Notable Absence: Dark Mode

The codebase contains **no dark mode infrastructure**. Specifically, there is:

- No `@media (prefers-color-scheme: dark)` media query
- No `[data-theme="dark"]` or `.dark-mode` CSS selector pattern
- No theme toggle component or button
- No `useTheme()` composable or theme store
- No CSS variable redefinition for dark color palettes

This is an intentional architectural decision. The Expo-inspired design system is designed as a **single, maximal-light aesthetic** — analogous to the Apple or Stripe design languages that commit to light surfaces with high-contrast typography. The `--widget-dark` and `--banner-dark` variables (both dark grays) are used for specific accent elements (e.g., `.btn-pill-dark` primary buttons), not as foundations for a dark mode color scheme.

---

## Dependency Graph Summary

```
package.json
  └── i18n-jsautotranslate ^3.17.0
        └── src/utils/i18n/index.js (vendored copy, ~8000 lines)
              └── src/utils/translate.ts (wrapper with persistence + hash detection)
                    ├── src/App.vue (language selector + onMounted init)
                    └── src/views/article/ArticleListDesktop.vue (post-fetch re-translation)

style.css
  ├── :root CSS custom properties (design tokens)
  ├── Arco Design compatibility variables
  ├── Expo-style component classes
  └── Arco Design global overrides
        └── Consumed by all .vue components via var() and scoped styles
```

Sources: [package.json](web_ui/package.json#L14), [style.css](web_ui/src/style.css#L32-L88)

---

## Next Steps

To understand how the i18n system integrates with the broader frontend architecture, continue to:
- [Vue 3 Web UI: Component Architecture & Page Routing](23-vue-3-web-ui-component-architecture-and-page-routing) — covers the component hierarchy that the i18n system operates on
- [Cache System: View Cache, RSS Cache & Redis/Memory Backends](25-cache-system-view-cache-rss-cache-and-redis-memory-backends) — the caching layer that parallels translate.js's three-tier cache