"""autocli subprocess wrapper with retry on transient failures.

Addresses FQA.md known issue #2:

  autocli daemon 首次调用概率性报 `Tab no longer exists` /
  `Failed to fetch`，重试就过。是 autocli 自身 bug，需在 autocli
  仓库修。本模块在 collector 这一层兜底：指数退避重试，瞬时
  flake 不再被当成 `NO_MORE` 跳过 folder/page。

retry 触发条件（与 FQA 描述对齐）：
  - subprocess 退出码非 0
  - subprocess.TimeoutExpired（autocli 卡死）

不做 stderr 内容分类：retry 真实错误（如 cookie 过期、rate limit）
的代价是几次额外重试 + 7s 延迟，远小于「瞬时 flake 误判 NO_MORE
导致整个 folder/page 漏数据」的代价。

不过 401/403 是持久错误，重试无意义。`is_auth_error()` 帮助调用方
判断是否需要走「登录态过期」友好提示分支（不短路 retry，由调用方
自行决定如何处理；当前 zhihu collector 选择仅打更清楚的日志）。
"""
import logging
import re
import subprocess
import time
from typing import Tuple

logger = logging.getLogger(__name__)

# 默认值与 twitter adapter 的 retry 节奏对齐（10s → 1s/2s/4s 更激进）
DEFAULT_MAX_RETRIES = 3
DEFAULT_TIMEOUT = 120
DEFAULT_BACKOFF_BASE = 1.0  # 1+2+4 = 7s 兜底窗口

# 401/403 鉴权错误识别。匹配：
#   - `401 Client Error: Authorization Required for url: ...`
#   - `403 Client Error: Forbidden for url: ...`
#   - `HTTP Error 401: Unauthorized`
#   - 单独的 `401 Unauthorized` / `Authorization Required`
_AUTH_ERROR_PATTERN = re.compile(
    r"(401|403)\s+(Client\s+)?Error|Authorization\s+Required|Unauthorized|HTTP\s+Error\s+(401|403)",
    re.IGNORECASE,
)

# Transient flake 错误识别（autocli daemon 浏览器 tab/CDP 异常，subprocess
# 退出码常常是 0 + 空 stdout，但实际数据未拿到）。匹配：
#   - `No tab with id: 1558321342.`  (Chrome DevTools HTTP 422)
#   - `Tab no longer exists`        (FQA 已知)
#   - `Failed to fetch`             (FQA 已知)
#   - `Browser step failed, retrying` (autocli 内部重试信号)
# 出现这些 + 空 stdout 应视为 flake 走重试路径，不要让调用方误以为成功。
_FLAKE_PATTERN = re.compile(
    r"No tab with id|Tab no longer exists|Failed to fetch|Browser step failed",
    re.IGNORECASE,
)


def is_auth_error(stderr: str) -> bool:
    """判断 autocli 错误输出是否包含 401/403 鉴权失败。

    401/403 是持久错误（cookie/token 过期），retry 无意义。
    调用方可用此函数决定是否给出「登录态过期」友好提示。

    Args:
        stderr: autocli 子进程返回的 stderr（或 stdout），字符串。

    Returns:
        True 表示错误是鉴权失败，False 表示其他错误或无错误。
    """
    if not stderr:
        return False
    return bool(_AUTH_ERROR_PATTERN.search(stderr))


def is_transient_flake(stderr: str) -> bool:
    """判断 autocli 输出是否包含 transient daemon flake。

    autocli daemon 浏览器 tab 状态失效/CDP 异常时,subprocess 常返回
    returncode=0 + stdout=[] + stderr 含上述 pattern。shell 层认为
    成功,但实际数据未拿到。调用方不应据此判定 NO_MORE/空状态。

    Args:
        stderr: autocli 子进程返回的 stderr 字符串。

    Returns:
        True 表示错误是 transient flake。
    """
    if not stderr:
        return False
    return bool(_FLAKE_PATTERN.search(stderr))


def run_autocli(
    args: list,
    *,
    max_retries: int = DEFAULT_MAX_RETRIES,
    timeout: int = DEFAULT_TIMEOUT,
    backoff_base: float = DEFAULT_BACKOFF_BASE,
) -> Tuple[int, str, str]:
    """执行 autocli 子进程，瞬时失败按指数退避重试。

    Args:
        args: 传给 autocli 的参数（不含 `autocli` 自身），例如
            `["bilibili", "favorite-folders", "-f", "json"]`
        max_retries: 最大重试次数（不含首次调用），默认 3
        timeout: 单次调用的 subprocess 超时（秒），默认 120
        backoff_base: 退避基数（秒），实际 sleep = base * 2^(attempt-1)

    Returns:
        (returncode, stdout, stderr) — 来自最后一次调用。
        成功时 returncode == 0，stdout 是原始输出。
        持续失败时 returncode != 0，stderr 保留最后一次的错误信息。
    """
    cmd = ["autocli"] + args
    max_attempts = max_retries + 1
    last_rc = -1
    last_stdout = ""
    last_stderr = ""
    summary = " ".join(args[:3])

    for attempt in range(1, max_attempts + 1):
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            logger.warning(
                "autocli timeout (attempt %d/%d, %ds): %s",
                attempt, max_attempts, timeout, summary,
            )
            last_rc = -1
            last_stdout = ""
            last_stderr = f"timeout after {timeout}s"
        except FileNotFoundError as e:
            # autocli 没装好，直接终止，不重试
            logger.error("autocli binary not found: %s", e)
            return -1, "", f"autocli not found: {e}"
        else:
            if result.returncode == 0:
                # 关键修复：autocli 内部 retry 后可能 returncode=0 + stdout=[]
                # + stderr 含 "No tab with id" 等 flake 模式 —— shell 层认
                # 为成功,实际数据未拿到。识别这种情况走重试路径,不要直接 return。
                if is_transient_flake(result.stderr) and not (result.stdout or "").strip():
                    last_rc = 0
                    last_stdout = result.stdout or ""
                    last_stderr = result.stderr or ""
                    logger.warning(
                        "autocli returned empty with flake stderr (attempt %d/%d): %s | stderr=%s",
                        attempt, max_attempts, summary,
                        last_stderr[:200].strip() or "(empty)",
                    )
                    # 落到底部 sleep + 下一轮重试
                else:
                    if attempt > 1:
                        logger.info(
                            "autocli recovered on attempt %d/%d: %s",
                            attempt, max_attempts, summary,
                        )
                    return 0, result.stdout, result.stderr
            else:
                last_rc = result.returncode
                last_stdout = result.stdout
                last_stderr = result.stderr or ""
                logger.warning(
                    "autocli failed (attempt %d/%d, rc=%d): %s | stderr=%s",
                    attempt, max_attempts, result.returncode, summary,
                    last_stderr[:200].strip() or "(empty)",
                )

        # 末次失败后不再 sleep
        if attempt >= max_attempts:
            break

        backoff = backoff_base * (2 ** (attempt - 1))
        time.sleep(backoff)

    return last_rc, last_stdout, last_stderr
