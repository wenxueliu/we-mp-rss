"""JEV 兴趣打分定时任务

低频任务：每 30 分钟检查一次待处理内容，用当前兴趣画像批量预测
"用户是否会喜欢"，结果只回写分数/标签，不改变内容状态。
"""
from core.config import cfg
from core.log import logger
from core.recommend.jev_scorer import score_pending_contents


def score_recommend_contents():
    """定时入口：未启用或未配置时静默跳过"""
    if not cfg.get("recommend.jev.enabled", False):
        return

    try:
        result = score_pending_contents()
        if result.get("scored"):
            logger.info(f"JEV 定时打分: {result}")
    except Exception as e:
        # 打分失败不能影响调度器
        logger.error(f"JEV 定时打分异常: {e}")
