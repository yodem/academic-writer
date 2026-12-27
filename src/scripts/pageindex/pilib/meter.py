"""Counts every model call a run makes, sums tokens and cost, and refuses the call over the cap."""
from __future__ import annotations

import asyncio
import datetime
import json
import math
import os
import threading
import time

from . import config

# A dollar limit (AW_INDEX_MAX_USD, set by `aw library index` from what is left of the run): the highest cost of
# each call is set aside before it is sent, and the reply's cost takes its place. An unanswered call keeps it,
# a call the API refused unbilled does not.
REQUEST_OVERHEAD_TOKENS = 256


class CallCapExceeded(BaseException):
    """BaseException on purpose: retry loops (ours and PageIndex's) catch Exception and would swallow the abort."""


class DollarLimitExceeded(CallCapExceeded):
    """The next call may cost more than what is left of the dollar limit."""


def price_of(model: str):
    """(input, output) dollars per million tokens today, or None when thresholds.json has no price."""
    try:
        rows = json.loads(config.THRESHOLDS.read_text(encoding="utf-8"))["prices"][model.split("/", 1)[-1]]
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        row = max((r for r in rows if r["from"] <= today), key=lambda r: r["from"])
        return row["inputUsdPerMTok"], row["outputUsdPerMTok"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _usage_cost(model: str, usage):
    """Dollars of a reply from its token counts and the thresholds.json price; None when either is missing."""
    price = price_of(model)
    sent = getattr(usage, "prompt_tokens", 0) or 0
    # thinking is billed as output, and not every litellm version counts it in completion_tokens
    got = max(getattr(usage, "completion_tokens", 0) or 0, (getattr(usage, "total_tokens", 0) or 0) - sent)
    if not price or not (sent or got):
        return None
    return (sent * price[0] + got * price[1]) / 1_000_000


def _refused_unbilled(error) -> bool:
    """The API answered with a 4xx: it refused the call and bills nothing. 408 and 499 are a timeout and a cancel,
    so what they cost is not known. The same rule as refusedUnbilled in gemini.ts."""
    status = getattr(error, "status_code", None)
    return isinstance(status, int) and 400 <= status < 500 and status not in (408, 499)


def _env_limit():
    try:
        value = float(os.environ.get("AW_INDEX_MAX_USD") or "nan")
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


class LLMMeter:
    """Counts every litellm completion call (sync and async), sums usage and cost, and refuses the call that
    would exceed the cap. Patching the module functions covers every call site that goes through the module
    (litellm.completion / litellm.acompletion), which is how both our summaries and PageIndex call it."""

    def __init__(self, cap: int, max_usd: float | None = None):
        self.max_usd = _env_limit() if max_usd is None else max_usd
        self.charged = self.held = 0.0
        self.dollar_hit = False
        self.cap, self.calls, self.failures = cap, 0, 0
        self.prompt_tokens = self.completion_tokens = self.reasoning_tokens = 0
        self.cost = 0.0
        self.cost_unknown = 0
        self.exceeded = False
        self._lock = threading.Lock()
        self._orig = None

    def _reserve(self, args, kw):
        """The highest cost of this call, set aside now; None when it only fits once a call in flight settles."""
        model = kw.get("model") or args[0]
        messages = kw.get("messages") or args[1]
        price = price_of(model)
        most = None
        if price:
            if not kw.get("max_tokens"):
                kw["max_tokens"] = config.summary_max_output_tokens()
            sent = len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + REQUEST_OVERHEAD_TOKENS
            most = (sent * price[0] + kw["max_tokens"] * price[1]) / 1_000_000
        with self._lock:
            if most is not None and self.charged + self.held + most <= self.max_usd:
                self.held += most
                return most
            if most is not None and self.held > 1e-12 and self.charged + most <= self.max_usd:
                return None
            self.dollar_hit = True
        why = f"no price for model {model}" if most is None else (
            f"${self.charged:.4f} of ${self.max_usd:.4f} is spent or set aside, the next call may cost ${most:.4f}")
        raise DollarLimitExceeded(why)

    def _settle(self, held, cost):
        if held is None:
            return
        with self._lock:
            self.held = max(0.0, self.held - held)
            self.charged += held if cost is None else cost

    def _begin(self):
        with self._lock:
            if self.calls >= self.cap:
                self.exceeded = True
                raise CallCapExceeded(f"model call cap {self.cap} reached")
            self.calls += 1

    def _record(self, model, response):
        """Returns the reply's cost in dollars, or None when it is not known. The installed litellm may have no
        price for the model, or one from before a price change: never count below the thresholds.json price."""
        import litellm
        usage = getattr(response, "usage", None)
        priced = _usage_cost(model, usage)
        try:
            cost, known = float(litellm.completion_cost(completion_response=response) or 0.0), True
        except Exception:
            cost, known = 0.0, False
        if priced is not None:
            cost, known = max(cost, priced), True
        with self._lock:
            if usage is not None:
                self.prompt_tokens += getattr(usage, "prompt_tokens", 0) or 0
                self.completion_tokens += getattr(usage, "completion_tokens", 0) or 0
                details = getattr(usage, "completion_tokens_details", None)
                self.reasoning_tokens += (getattr(details, "reasoning_tokens", 0) or 0) if details else 0
            self.cost += cost
            self.cost_unknown += 0 if known else 1
        return cost if known and cost > 0 else None

    def _fail(self):
        with self._lock:
            self.failures += 1

    def __enter__(self):
        import litellm
        self._orig = (litellm.completion, litellm.acompletion)
        sync_fn, async_fn = self._orig
        meter = self

        def completion(*a, **kw):
            held = None
            if meter.max_usd is not None:
                while (held := meter._reserve(a, kw)) is None:
                    time.sleep(0.05)
            cost = None
            try:
                meter._begin()
                try:
                    r = sync_fn(*a, **kw)
                except Exception as error:
                    meter._fail()
                    if _refused_unbilled(error):
                        cost = 0.0
                    raise
                cost = meter._record(kw.get("model") or a[0], r)
                return r
            except CallCapExceeded:
                cost = 0.0  # refused by the call cap: nothing was sent
                raise
            finally:
                meter._settle(held, cost)

        async def acompletion(*a, **kw):
            held = None
            if meter.max_usd is not None:
                while (held := meter._reserve(a, kw)) is None:
                    await asyncio.sleep(0.05)
            cost = None
            try:
                meter._begin()
                try:
                    r = await async_fn(*a, **kw)
                except Exception as error:
                    meter._fail()
                    if _refused_unbilled(error):
                        cost = 0.0
                    raise
                cost = meter._record(kw.get("model") or a[0], r)
                return r
            except CallCapExceeded:
                cost = 0.0
                raise
            finally:
                meter._settle(held, cost)

        litellm.completion, litellm.acompletion = completion, acompletion
        return self

    def __exit__(self, *exc):
        import litellm
        litellm.completion, litellm.acompletion = self._orig
        return False

    def summary(self) -> dict:
        money = {} if self.max_usd is None else {"charged_usd": round(self.charged + self.held, 6)}
        return {**money, "llm_calls": self.calls, "llm_failures": self.failures, "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens, "reasoning_tokens": self.reasoning_tokens,
                "cost_usd": round(self.cost, 4), "cost_unknown_calls": self.cost_unknown, "call_cap": self.cap}
