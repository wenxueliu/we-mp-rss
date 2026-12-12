"""JEV（System One）决策模型客户端

JEV 是判定模型，不是生成模型：请求由 state（上下文）和 questions（命名问题）组成，
响应按 question id 返回结构化结论（noul / choice / score）。
参考：https://typesafe-jev.com/guides/api/
"""
import time
from typing import Any, Dict, Optional

import httpx

from core.config import cfg
from core.log import logger

DEFAULT_BASE_URL = "https://api.commandcode.ai/provider/v1/systemone"


class JevError(Exception):
    """JEV 调用失败（鉴权、参数、网络或服务异常）"""


class JevClient:
    """极简 JEV HTTP 客户端，带 429/529 退避重试"""

    RETRYABLE_STATUS = (429, 529)

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: int = 2,
    ):
        self.base_url = base_url or cfg.get("recommend.jev.base_url", DEFAULT_BASE_URL)
        self.api_key = api_key or cfg.get("recommend.jev.api_key", "")
        self.model = model or cfg.get("recommend.jev.model", "typesafe/jev")
        self.timeout = float(timeout or cfg.get("recommend.jev.timeout", 15))
        self.max_retries = max_retries

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    def judge(self, state: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        """提交一次判定，返回完整响应（answers / usage）"""
        if not self.configured:
            raise JevError("JEV 未配置 base_url 或 api_key")
        if not questions:
            raise JevError("JEV questions 不能为空")

        payload = {"model": self.model, "state": state, "questions": questions}
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        last_error: Optional[str] = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = httpx.post(
                    self.base_url,
                    headers=headers,
                    json=payload,
                    timeout=self.timeout,
                )
            except httpx.HTTPError as e:
                last_error = f"{type(e).__name__}: {e}"
                if attempt < self.max_retries:
                    time.sleep(0.5 * (2 ** attempt))
                    continue
                raise JevError(f"JEV 请求失败: {last_error}") from e

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError as e:
                    raise JevError("JEV 响应不是合法 JSON") from e
                if not isinstance(data.get("answers"), dict):
                    raise JevError("JEV 响应缺少 answers")
                usage = data.get("usage") or {}
                logger.info(
                    f"JEV 调用成功: questions={len(questions)} "
                    f"input_tokens={usage.get('input_tokens', '?')}"
                )
                return data

            # 鉴权/参数错误重试无意义
            if resp.status_code in (401, 422):
                raise JevError(
                    f"JEV 请求被拒绝 status={resp.status_code}: {resp.text[:200]}"
                )

            if resp.status_code in self.RETRYABLE_STATUS and attempt < self.max_retries:
                last_error = f"status={resp.status_code}"
                time.sleep(0.5 * (2 ** attempt))
                continue

            raise JevError(
                f"JEV 请求失败 status={resp.status_code}: {resp.text[:200]}"
            )

        raise JevError(f"JEV 请求失败: {last_error or 'unknown'}")
