import asyncio
import time
from collections import deque

import httpx
import config
from llm.prompts import SYSTEM_PROMPT, build_user_prompt, build_batch_prompt


class RateLimiter:
    """Sliding-window limiter: max_calls per period (seconds)."""

    def __init__(self, max_calls: int = 35, period: float = 60.0):
        self.max_calls = max_calls
        self.period = period
        self.calls: deque[float] = deque()
        self.lock = asyncio.Lock()

    async def acquire(self):
        async with self.lock:
            while True:
                now = time.monotonic()
                while self.calls and now - self.calls[0] > self.period:
                    self.calls.popleft()

                if len(self.calls) < self.max_calls:
                    self.calls.append(now)
                    return

                sleep_for = self.period - (now - self.calls[0])
                await asyncio.sleep(max(sleep_for, 0.1))


_limiter = RateLimiter(max_calls=35, period=60.0)  # headroom under the 40/min cap
_concurrency = asyncio.Semaphore(5)  # cap simultaneous in-flight requests too


async def _call_nvidia(messages: list[dict], model: str, max_tokens: int = 400, temperature: float = 0.2) -> str:
    await _limiter.acquire()
    async with _concurrency:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(
                f"{config.NVIDIA_BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {config.NVIDIA_API_KEY}"},
                json={
                    "model": model,
                    "messages": messages,
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                },
            )
            r.raise_for_status()
            data = r.json()
            content = data["choices"][0]["message"].get("content") or ""
            return content.strip() or "AI diagnosis was unavailable; review the detected logs and metrics."


async def _call_groq(messages: list[dict], max_tokens: int = 400, temperature: float = 0.2) -> str:
    await _limiter.acquire()
    async with _concurrency:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(
                f"{config.GROQ_BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {config.GROQ_API_KEY}"},
                json={
                    "model": config.GROQ_MODEL,
                    "messages": messages,
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                },
            )
            r.raise_for_status()
            data = r.json()
            return data["choices"][0]["message"]["content"].strip()

async def diagnose(alert_text: str, logs: str) -> str:
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_user_prompt(alert_text, logs)},
    ]
    if config.GROQ_API_KEY:
        return await _call_groq(messages, max_tokens=config.LLM_MAX_TOKENS)
    return await _call_nvidia(messages, model=config.NVIDIA_MODEL_DIAGNOSIS, max_tokens=config.LLM_MAX_TOKENS)

async def diagnose_batch(breaches: list[dict], logs_by_target: dict[str, str]) -> str:
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_batch_prompt(breaches, logs_by_target)},
    ]
    if config.GROQ_API_KEY:
        return await _call_groq(messages, max_tokens=config.LLM_MAX_TOKENS + 150 * len(breaches))
    return await _call_nvidia(messages, model=config.NVIDIA_MODEL_DIAGNOSIS, max_tokens=config.LLM_MAX_TOKENS + 150 * len(breaches))

async def ask(question: str, context: str) -> str:
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"QUESTION: {question}\n\nCONTEXT:\n{context}"},
    ]
    return await _call_nvidia(messages, model=config.NVIDIA_MODEL_TOOLCALL, max_tokens=config.LLM_MAX_TOKENS, temperature=0.3)
