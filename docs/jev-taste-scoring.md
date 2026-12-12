# JEV 兴趣打分（标题级）

用点赞/点踩历史提炼兴趣画像，交给 JEV（System One）决策模型预测「用户是否会喜欢这篇文章」。
结论只做展示，不参与过滤；不读取文章正文。

## 数据流

```
recommend_interactions (like/save/dislike，skip/view 为弱信号)
        │  TasteProfileBuilder（版本 + TTL 缓存，低频重建；只用 like/dislike）
        ▼
recommend_taste_profiles.profile_json
        │  作为 JEV state
        ▼
JEV /provider/v1/systemone （每篇一个 noul 问题，批量 20）
        │  answers.like_<content_id>.noul
        ▼
recommend_contents.jev_like_prob / jev_decision / jev_scored_at / jev_profile_version
        │
        ▼
GET /recommend/contents 返回标签 → 前端 RecommendationCard 展示
        │
        └── 用户动作 → extra_data 快照当时的预测 → tools/jev_calibration.py 离线校准
```

## 画像内容

只使用列表元信息（标题、来源、标签），不包含正文/摘要：

```json
{
  "version": "i123-45",
  "stats": {"like": 42, "dislike": 17, "like_ratio": 0.71},
  "liked": {"top_tags": {}, "top_sources": {}, "examples": [{"title": "…", "source": "…", "tags": []}]},
  "disliked": {"top_tags": {}, "top_sources": {}, "examples": []}
}
```

- `version` = 交互最大 ID + 交互数量；变化才重建。
- TTL 默认 24 小时。
- 交互历史少于 `min_history`（默认 5）时跳过，不影响原有推荐逻辑。

## 用户交互与预测快照

用户对推荐卡片的动作写入 `recommend_interactions`，同时把**动作发生时的 JEV 预测**
存进 `extra_data`，重打分覆盖 `recommend_contents` 之后仍能回溯校准样本。

| action | weight（置信度） | 校准标签 | 内容 status | 从列表隐藏 |
|---|---|---|---|---|
| like | 1.0 | 1 | accepted | 是 |
| save（收藏） | 1.2 | 1 | accepted | 否 |
| dislike | 1.0 | 0 | rejected | 是 |
| skip | 0.2 | 弱信号 | 不变 | 是 |
| view（点开原文） | 0.5 | 弱信号 | 不变 | 否 |

- 跳过/浏览不进主校准集：跳过常常只是"没看"，当成"不喜欢"会让 JEV 学到偏差；
- 同一内容允许先跳过后喜欢：交互表改为历史追加；
  画像只认 like/dislike，校准取最近一条带标签的动作（"喜欢后又点开原文"不会丢样本）；
- `extra_data` 内容：`jev_like_prob`、`jev_decision`、`jev_scored_at`、
  `jev_profile_version`、`content_status`、`recommendation_score`、`source_name`、
  `rank`（列表位置，用于后续位置偏差分析）、`scored`（当时是否已有预测）。

## 离线校准

```bash
PYTHONPATH=. python tools/jev_calibration.py                     # 用配置里的 db
PYTHONPATH=. python tools/jev_calibration.py --db sqlite:///test/data/db_test.db
PYTHONPATH=. python tools/jev_calibration.py --since 2026-12-01 --user default --json
```

输出：Brier（越低越好）、AUC（0.5 = 无区分度）、ECE（分桶校准误差）、
分桶校准表、阈值扫描（当前 `like_threshold` 的 precision/recall）、覆盖率与警告。

- 只统计"预测早于动作"的样本；动作之后才打分的条目标记为**事后重打分**并排除，避免泄漏；
- 主样本 < 100 时只给趋势，不据此调阈值；
- 覆盖率低于 50% 说明打分没跑在展示之前，应让新内容入库时就打分。

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/recommend/contents` | 列表新增 `jev_like_prob`、`jev_decision`、`jev_scored_at` |
| POST | `/recommend/contents/{id}/interact` | 用户交互（body: `{action, rank?}`），返回 `scored`/`weight`/`status` |
| PUT | `/recommend/contents/{id}` | 更新 `status` / `jev_like_prob` / `jev_decision`（内容更新接口） |
| POST | `/recommend/contents/score` | 手动触发一次批量打分（低频，body: `{limit, force}`） |
| GET | `/recommend/taste-profile` | 查看当前兴趣画像（`?force=true` 强制重建） |
| POST | `/recommend/knowledge` | 收藏（body: `{content_id}`），同时记一条 `save` 交互 |

## 配置

```yaml
recommend:
  jev:
    enabled: ${RECOMMEND_JEV_ENABLED:-False}
    base_url: ${JEV_BASE_URL:-https://api.commandcode.ai/provider/v1/systemone}
    api_key: ${CMD_API_KEY:-}
    model: ${JEV_MODEL:-typesafe/jev}
    batch_size: 20
    score_limit: 200
    timeout: 15
    like_threshold: 0.65
    dislike_threshold: 0.35
    min_history: 5
    max_interactions: 300
    max_exemplars: 15
    profile_ttl_hours: 24
```

`config.yaml` 不入库，真实 key 用环境变量 `CMD_API_KEY` 注入。

## 触发方式

- 定时任务 `recommend_jev_score`：每 30 分钟一次（整点/半点），仅处理 `is_processed=false` 且未按当前画像打分的条目；
  任务在服务启动时注册，未启用时空转，页面启用后下一轮生效；
- 手动：`POST /api/v1/wx/recommend/contents/score`；
- 进程内互斥，失败两批即中止，不影响推荐列表与调度器。

## 数据库迁移

```bash
PYTHONPATH=. python migrations/add_jev_taste_fields.py
PYTHONPATH=. python migrations/interaction_history_and_snapshot.py
```

- `add_jev_taste_fields.py`：新增 `jev_like_prob` / `jev_decision` / `jev_scored_at` /
  `jev_profile_version` 字段与 `recommend_taste_profiles` 表；
- `interaction_history_and_snapshot.py`：把 `(user_id, content_id)` 唯一索引改为非唯一
  （允许保留"先跳过、后喜欢"的历史），并补 `content_id` 索引。

## 阈值

初始 `like >= 0.65`、`dislike <= 0.35`，其余为 `neutral`。
调整前先跑 `tools/jev_calibration.py`：样本 ≥ 100 且覆盖率正常时，再参考
阈值扫描的 precision/recall 与 ECE 决定是否移动阈值。

## 页面配置

侧边栏「配置信息」（`/configs`）可在线修改 JEV 配置：

- 即使 `config.yaml` 没有 `jev` 段，页面也会展示 JEV 默认字段；
- `api_key` 等敏感字段只显示掩码（如 `****7890`），留空表示保持原值；
- 保存写入 `config.overrides.yaml`（默认放在 SQLite 数据文件同目录，随 data 卷持久化），
  不回写 `config.yaml`，因此不会丢失注释；保存后热重载；
- 支持「恢复默认」删除单个覆盖项；
- 「测试连接」会用当前表单值（含未保存的新 Key）真实请求一次 JEV，并返回耗时/模型/tokens。
