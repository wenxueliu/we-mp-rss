# FQA

## autocli bilibili favorite-items 子命令不存在导致 B 站收藏夹采不到

### 现象

`shiji` 启动 B 站采集器后，日志显示收藏夹列表能拉到，但**每个收藏夹内的视频/内容全是 0 条**。

```bash
$ autocli bilibili favorite-items 3554553797 --limit 5 -f json
error: unrecognized subcommand 'favorite-items'
  tip: some similar subcommands exist: 'favorite-folders', 'favorite'
```

### 根因

`collectors/bilibili/collector.py:104` 直接 subprocess 调用了：

```python
"bilibili", "favorite-items", str(folder_id),
```

但 `autocli` 二进制（Rust 编译，硬编码 site 列表）只注册了 `bilibili/favorite-folders` 和 `bilibili/favorite` 两个子命令，**没有 `favorite-items`**。每次调用 `autocli bilibili favorite-items` 都会报 `unrecognized subcommand`，`_run_autocli` 收到 `[]`，collector 把空数据当 `NO_MORE` 跳过，**实际抓到 0 条内容**——而且不抛错（fail-silent），所以排查时极易误判为 B 站接口问题或 cookie 失效。

### 修复

不需要改 autocli 二进制。autocli 是**动态发现** site 下子命令的：site 列表硬编码，但每个 site 的子命令是 `~/.autocli/adapters/<site>/<name>.yaml` 自动加载的（这个目录是 `services/shiji/adapters/` 的 symlink）。

只需要新建 `adapters/bilibili/favorite-items.yaml` 即可。collector.py 的字段契约和翻页协议本来就对（`id`/`type`/`title`/`url`/`cover`/`author`/`created_at` + `_cursor`/`_is_end`），这次只是补齐数据源。

**文件**: `adapters/bilibili/favorite-items.yaml`

走 B 站官方 API（`/x/v3/fav/resource/list?media_id=<id>&pn=<page>&ps=20&order=0`）而不是 DOM 抓取。evaluate 脚本里把 B 站原始字段归一化为 collector 期望的契约：`upper.name` → `author`、`pub_time`（unix 秒）→ ISO 8601 `created_at`、`jump_url` → `url`、type code（2/12/21/5）→ 字符串 `"video"`/`"audio"`/`"collection"`/`"short_video"`。

### 关键点

| 项目 | 说明 |
|------|------|
| **autocli 子命令发现机制** | site 列表（`bilibili`/`zhihu`/...）硬编码在二进制里；每个 site 下的子命令是 `~/.autocli/adapters/<site>/<name>.yaml` 动态加载，命名 yaml 文件就等于注册了子命令 |
| **数据源** | B 站官方 API `/x/v3/fav/resource/list` 替代 DOM 抓取——稳定、字段明确、pn/ps 翻页原生支持 |
| **字段归一化位置** | 在 YAML 适配器的 `evaluate` 里做，不要在 collector.py 里做。保持 collector 与所有 site 适配器的契约统一 |
| **翻页协议** | `pn` 是页号、`ps` 是页大小（上限 20）；adapter 把 `offset` 折算为 `startPn = floor(offset/ps) + 1`，并在最后一个 item 上挂 `_cursor`/`_is_end` 供 collector 翻页 |
| **降级策略** | B 站风控码（`code != 0`，如 `-352` 风控、`-101` 未登录、`-403` 拒绝）时若已抓到部分数据则优雅终止并返回已抓部分，否则抛错 |

### 排查命令

```bash
# 1. 确认子命令已被 autocli 发现
autocli bilibili --help | grep favorite-items

# 2. 拉真实数据验证（用任意已知的 folder_id）
autocli bilibili favorite-items <folder_id> --limit 5 -f json

# 3. 一次性走通 folders + items 链路
autocli bilibili favorite-folders --limit 3 -f json
# 拿到 folder id 后调上面那条
```

### 已知问题

1. **`created_at` 偶发为空** —— B 站 `pub_time` 对视频类型语义是**收藏时间**而非发布时间，且部分内容类型（动态、专栏）该字段缺失。collector 的 `_save_item` 已用 `if ts:` 兜底，`published_at` 为 NULL 不影响入库。
2. **autocli daemon flake** ✅ 已修复 —— 首次调用概率性报 `Tab no longer exists` / `Failed to fetch`，重试就过。autocli 自身 bug，长期需在 autocli 仓库修。**修复**：在 `collectors/framework/autocli.py:run_autocli()` 统一加 retry 兜底，bilibili / zhihu 的 `_run_autocli` 改为调用它。`returncode != 0` 或 `subprocess.TimeoutExpired` 触发指数退避重试（默认 3 次、1s/2s/4s，总计 7s 兜底窗口）；用尽重试后返回最后一次结果，调用方仍按失败处理（bilibili 返回 `[]`、zhihu 返回 `{}`），不会因为瞬时 flake 把 folder 当 `NO_MORE` 跳过。烟测（`/tmp/bilibili_run/run_bilibili_smoke.py`）已验证：mock subprocess 在前两次 `favorite-items` 返回 flake，第三次返回真实数据，最终 1 条记录成功入库。单元测试 `tests/unit/test_autocli_retry.py` 覆盖 9 个场景（成功路径、flake 恢复、超时恢复、用尽重试、退避序列 1/2/4 和 2/4/8、max_retries=0、FileNotFoundError）。

## autocli twitter following/followers 获取不到关注列表

### 现象

```bash
autocli twitter following @username
# (empty)  -- 21秒超时后返回空
```

### 根因

`autocli` 内置的 `twitter/following.yaml` 和 `twitter/followers.yaml` adapter 存在两个问题：

1. **intercept 策略时序问题** — adapter 使用 CDP 网络拦截（`strategy: intercept`），依赖在页面完成 SPA 导航后拦截 GraphQL 请求。但拦截器设置时机晚于 API 请求发出，导致捕获不到数据，最终返回空。

2. **GraphQL query ID 过期** — adapter 内置的 Twitter GraphQL query ID 已过期，即使捕获到请求也会返回 `Query not found` (404)。

### 修复

在 `~/.autocli/adapters/twitter/` 下创建用户 adapter 覆盖内置版本，改用 `cookie` 策略 + `fetch()` 直接调用 Twitter GraphQL API。

**文件**: `~/.autocli/adapters/twitter/following.yaml`

```yaml
site: twitter
name: following
description: Get accounts a Twitter/X user is following
domain: x.com
strategy: cookie
browser: true
args:
  user:
    type: str
    positional: true
    description: Twitter screen name (defaults to logged-in user)
  limit:
    type: int
    default: 50
columns: [screen_name, name, bio, followers]
pipeline:
  - navigate:
      url: https://x.com/home
      settleMs: 5000
  - evaluate: |
      (async () => {
        function getCookie(name) {
          var match = document.cookie.match(new RegExp('(^|; )' + name + '=([^;]+)'));
          return match ? decodeURIComponent(match[2]) : null;
        }
        var ct0 = getCookie('ct0');
        if (!ct0) throw new Error('Missing ct0 cookie. Are you logged into x.com?');
        var targetUser = args.user.replace(/^@/, '');
        var limit = args.limit || 50;
        var bearer = 'Bearer AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs=1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA';
        var commonHeaders = {
          'authorization': bearer,
          'x-twitter-auth-type': 'OAuth2Session',
          'x-twitter-active-user': 'yes',
          'x-csrf-token': ct0
        };

        // Step 1: Resolve screen name to user ID
        var resolveVars = { screen_name: targetUser, withSafetyModeUserFields: true };
        var resolveFeatures = {"hidden_profile_subscriptions_enabled":true,"profile_label_improvements_pcf_label_in_post_enabled":true,"responsive_web_profile_redirect_enabled":false,"rweb_tipjar_consumption_enabled":false,"verified_phone_label_enabled":false,"subscriptions_verification_info_is_identity_verified_enabled":true,"subscriptions_verification_info_verified_since_enabled":true,"highlights_tweets_tab_ui_enabled":true,"responsive_web_twitter_article_notes_tab_enabled":true,"subscriptions_feature_can_gift_premium":true,"creator_subscriptions_tweet_preview_api_enabled":true,"responsive_web_graphql_skip_user_profile_image_extensions_enabled":false,"responsive_web_graphql_timeline_navigation_enabled":true};
        var resolveUrl = 'https://x.com/i/api/graphql/IGgvgiOx4QZndDHuD3x9TQ/UserByScreenName?variables=' + encodeURIComponent(JSON.stringify(resolveVars)) + '&features=' + encodeURIComponent(JSON.stringify(resolveFeatures));
        var resolveResp = await fetch(resolveUrl, { credentials: 'include', headers: commonHeaders });
        var resolveJson = await resolveResp.json();
        var userId = resolveJson.data && resolveJson.data.user && resolveJson.data.user.result && resolveJson.data.user.result.rest_id;
        if (!userId) throw new Error('Could not resolve user ID for @' + targetUser + '. API status: ' + resolveResp.status);

        // Step 2: Fetch following list
        var followVars = { userId: userId, count: Math.min(limit, 100), includePromotedContent: false };
        var followFeatures = {"rweb_video_screen_enabled":false,"rweb_cashtags_enabled":true,"profile_label_improvements_pcf_label_in_post_enabled":true,"responsive_web_profile_redirect_enabled":false,"rweb_tipjar_consumption_enabled":false,"verified_phone_label_enabled":false,"creator_subscriptions_tweet_preview_api_enabled":true,"responsive_web_graphql_timeline_navigation_enabled":true,"responsive_web_graphql_skip_user_profile_image_extensions_enabled":false,"premium_content_api_read_enabled":false,"communities_web_enable_tweet_community_results_fetch":true,"c9s_tweet_anatomy_moderator_badge_enabled":true,"responsive_web_grok_analyze_button_fetch_trends_enabled":false,"responsive_web_grok_analyze_post_followups_enabled":true,"rweb_cashtags_composer_attachment_enabled":true,"responsive_web_jetfuel_frame":true,"responsive_web_grok_share_attachment_enabled":true,"responsive_web_grok_annotations_enabled":true,"articles_preview_enabled":true,"responsive_web_edit_tweet_api_enabled":true,"rweb_conversational_replies_downvote_enabled":false,"graphql_is_translatable_rweb_tweet_is_translatable_enabled":true,"view_counts_everywhere_api_enabled":true,"longform_notetweets_consumption_enabled":true,"responsive_web_twitter_article_tweet_consumption_enabled":true,"content_disclosure_indicator_enabled":true,"content_disclosure_ai_generated_indicator_enabled":true,"responsive_web_grok_show_grok_translated_post":true,"responsive_web_grok_analysis_button_from_backend":true,"post_ctas_fetch_enabled":true,"freedom_of_speech_not_reach_fetch_enabled":true,"standardized_nudges_misinfo":true,"tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled":true,"longform_notetweets_rich_text_read_enabled":true,"longform_notetweets_inline_media_enabled":false,"responsive_web_grok_image_annotation_enabled":true,"responsive_web_grok_imagine_annotation_enabled":true,"responsive_web_grok_community_note_auto_translation_is_enabled":true,"responsive_web_enhance_cards_enabled":false};
        var followUrl = 'https://x.com/i/api/graphql/F42cDX8PDFxkbjjq6JrM2w/Following?variables=' + encodeURIComponent(JSON.stringify(followVars)) + '&features=' + encodeURIComponent(JSON.stringify(followFeatures));
        var followResp = await fetch(followUrl, { credentials: 'include', headers: commonHeaders });
        var followJson = await followResp.json();

        // Step 3: Parse results
        var results = [];
        var seen = {};
        var instructions = (followJson.data && followJson.data.user && followJson.data.user.result && followJson.data.user.result.timeline && followJson.data.user.result.timeline.timeline && followJson.data.user.result.timeline.timeline.instructions) || [];
        for (var j = 0; j < instructions.length; j++) {
          var inst = instructions[j];
          if (inst.type !== 'TimelineAddEntries' && !inst.entries) continue;
          var entries = inst.entries || [];
          for (var k = 0; k < entries.length; k++) {
            var entry = entries[k];
            if (!entry.entryId || !entry.entryId.startsWith('user-')) continue;
            var item = entry.content && entry.content.itemContent && entry.content.itemContent.user_results && entry.content.itemContent.user_results.result;
            if (!item || item.__typename !== 'User') continue;
            var core = item.core || {};
            var legacy = item.legacy || {};
            var sn = core.screen_name || legacy.screen_name || 'unknown';
            if (seen[sn]) continue;
            seen[sn] = true;
            results.push({
              screen_name: sn,
              name: core.name || legacy.name || 'unknown',
              bio: (legacy.description || (item.profile_bio && item.profile_bio.description) || '').substring(0, 120),
              followers: legacy.followers_count || legacy.normal_followers_count || 0
            });
            if (results.length >= limit) break;
          }
          if (results.length >= limit) break;
        }
        return results;
      })()
  - limit: ${{ args.limit }}
```

### 关键点

| 项目 | 说明 |
|------|------|
| **strategy** | `cookie` — 使用浏览器 cookie 认证，通过 `evaluate` 在页面上下文中直接 `fetch()` 调用 GraphQL API |
| **同源请求** | 在 `x.com` 页面上 fetch `x.com` 的 API，自动携带 cookies，无 CORS 问题 |
| **两步 API** | `UserByScreenName` (queryId: `IGgvgiOx4QZndDHuD3x9TQ`) → `Following` (queryId: `F42cDX8PDFxkbjjq6JrM2w`) |
| **query ID 来源** | [fa0311/twitter-openapi](https://github.com/fa0311/twitter-openapi) — Twitter GraphQL query ID 会定期过期，需关注更新 |

### query ID 更新方法

当 Twitter API 再次返回 `Query not found` (404) 时，更新 adapter 中的 queryId 和 features：

```bash
# 获取最新 query ID
curl -s "https://raw.githubusercontent.com/fa0311/twitter-openapi/refs/heads/main/src/config/placeholder.json" | \
  python3 -c "import sys,json; d=json.load(sys.stdin); [print(f'{k}: {d[k][\"queryId\"]}') for k in ['UserByScreenName','Following']]"
```
