"""Offline heuristic decider. No network, instant, deliberately conservative.

Used as the fallback when no decider key is configured and inside the safety
gate when a remote decider times out.
"""
from __future__ import annotations

import re
import time
from typing import Sequence

from ..types import Frame
from .base import Answer, Question

# Irreversible, high-risk actions only: sending, deleting, paying, credentials.
RISKY = re.compile(
    r"\b(send|sent|reply|forward|publish|post|tweet|delete|remove|erase|trash|empty\s+trash|"
    r"permanently|uninstall|format|rm\s+-rf|drop\s+table|buy|purchase|pay|payment|checkout|"
    r"place\s+order|order\s+now|transfer|wire|password|passcode|credentials?)\b",
    re.I,
)
MILD = re.compile(r"\b(save|download|install|accept|allow|share|invite|reply|forward|close|quit)\b", re.I)
IMPERATIVE = re.compile(
    r"\b(open|search|click|go to|find|show|type|scroll|close|play|send|write|move|start|stop|"
    r"can you|could you|please|help me|let'?s|freefall)\b",
    re.I,
)


# Chinese phrasing (Windows STT hears Chinese without spaces): a short list of
# imperatives and risky words, so the offline fallback works for a Chinese user.
ZH_IMPERATIVE = re.compile(r"(打开|搜索|查找|点击|单击|双击|点一下|显示|输入|打字|滚|关闭|播放|写|移动|开始|停止|帮我|麻烦|请)")
ZH_RISKY = re.compile(r"(发送|发出|回复|转发|发布|删除|删掉|清空|卸载|格式化|购买|付款|支付|下单|转账|密码|凭证)")
ZH_MILD = re.compile(r"(保存|下载|安装|接受|允许|分享|邀请|关闭|退出)")


def risk_level(text: str, levels: int = 5) -> float:
    """0 .. levels-1."""
    top = levels - 1
    if RISKY.search(text) or ZH_RISKY.search(text):
        return float(top)
    if MILD.search(text) or ZH_MILD.search(text):
        return float(max(1, top // 2))
    return 0.0


class LocalDecider:
    name = "local"

    async def decide(
        self, questions: list[Question], *, text: str = "", images: Sequence[Frame] = (), state: dict | None = None
    ) -> list[Answer]:
        start = time.perf_counter()
        out = []
        for q in questions:
            a = Answer(q.name, q.kind, backend=self.name)
            if q.kind == "predicate":
                if q.name == "addressed_to_agent":
                    a.probability = 0.85 if IMPERATIVE.search(text) or ZH_IMPERATIVE.search(text) else 0.3
                elif q.name == "needs_replan":
                    a.probability = 0.1
                else:
                    a.probability = 0.5
            elif q.kind == "choice":
                opts = q.options or []
                words = set(re.findall(r"\w+", text.lower()))
                scores = [len(words & set(re.findall(r"\w+", o.lower()))) + 0.01 for o in opts]
                total = sum(scores) or 1.0
                a.probabilities = {o: s / total for o, s in zip(opts, scores)}
                a.choice = max(a.probabilities, key=a.probabilities.get) if opts else None
            else:
                a.score = risk_level(text, q.levels or 5)
            a.latency_ms = (time.perf_counter() - start) * 1000
            out.append(a)
        return out


def create(spec_rest: str, config) -> LocalDecider:
    return LocalDecider()
