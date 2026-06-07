# FQA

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
