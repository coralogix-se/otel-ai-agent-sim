"""Per-model USD pricing for simulated LLM cost (input/output/cache tokens).

Rates are USD per 1M tokens, aligned with vendor list prices (checked 2026-11-17):
- Anthropic: https://platform.claude.com/docs/en/about-claude/pricing
- OpenAI / Codex: https://developers.openai.com/api/docs/pricing
- Google Gemini: https://ai.google.dev/gemini-api/docs/pricing
- Cursor list prices: https://cursor.com/docs/models
- GitHub Copilot ``github.copilot.cost`` uses the same API-equivalent rates for the routed model.

Promo windows move often — re-check before major demo refreshes.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ModelRates:
    """USD per 1M tokens."""

    input: float
    output: float
    cache_read: float | None = None  # default: 10% of input (Anthropic-style)
    cache_write: float | None = None  # default: 125% of input (5-min cache write)

    def cache_read_rate(self) -> float:
        return self.input * 0.10 if self.cache_read is None else self.cache_read

    def cache_write_rate(self) -> float:
        return self.input * 1.25 if self.cache_write is None else self.cache_write


def _r(inp: float, out: float, *, cache_read: float | None = None, cache_write: float | None = None) -> ModelRates:
    return ModelRates(inp, out, cache_read=cache_read, cache_write=cache_write)


# Explicit ids used in sim pools (and common aliases).
_EXACT: dict[str, ModelRates] = {
    # --- Anthropic Claude (checked 2026-11-17) ---
    # Fable/Mythos 5.2: $8/$40, cache hits 0.025× ($0.20). 5.1 stays $10/$50 ($0.25 hits).
    # Fable 5 / Mythos 5: cache hits 0.1× ($1).
    "claude-fable-5-2": _r(8.0, 40.0, cache_read=0.20, cache_write=10.0),
    "claude-mythos-5-2": _r(8.0, 40.0, cache_read=0.20, cache_write=10.0),
    "claude-fable-5": _r(10.0, 50.0, cache_read=1.0, cache_write=12.50),
    "claude-fable-5-1": _r(10.0, 50.0, cache_read=0.25, cache_write=12.50),
    "claude-mythos-5": _r(10.0, 50.0, cache_read=1.0, cache_write=12.50),
    "claude-mythos-5-1": _r(10.0, 50.0, cache_read=0.25, cache_write=12.50),
    # Opus 5.5: $4/$20 (0.05× cache reads). Older Opus 5 / 4.x stay $5/$25.
    "claude-opus-5-5": _r(4.0, 20.0, cache_read=0.20, cache_write=5.0),
    "claude-opus-5-5[1m]": _r(4.0, 20.0, cache_read=0.20, cache_write=5.0),
    "claude-opus-5": _r(5.0, 25.0, cache_read=0.50, cache_write=6.25),
    "claude-opus-4-8": _r(5.0, 25.0, cache_read=0.50, cache_write=6.25),
    "claude-opus-4-7": _r(5.0, 25.0, cache_read=0.50, cache_write=6.25),
    "claude-opus-4-6": _r(5.0, 25.0, cache_read=0.50, cache_write=6.25),
    "claude-opus-4-20250514": _r(15.0, 75.0),  # legacy Opus 4 snapshot
    # Sonnet 5 / 5.5: $2/$10 standard. 5.5 cache reads are 0.05× ($0.10); Sonnet 5 is 0.1× ($0.20).
    "claude-sonnet-5": _r(2.0, 10.0, cache_read=0.20, cache_write=2.50),
    "claude-sonnet-5-5": _r(2.0, 10.0, cache_read=0.10, cache_write=2.50),
    "claude-sonnet-4-6": _r(3.0, 15.0, cache_read=0.30, cache_write=3.75),
    "claude-sonnet-4-5": _r(3.0, 15.0, cache_read=0.30, cache_write=3.75),
    "claude-sonnet-4-5-20250929": _r(3.0, 15.0, cache_read=0.30, cache_write=3.75),
    "claude-sonnet-4-20250514": _r(3.0, 15.0, cache_read=0.30, cache_write=3.75),
    # Haiku 5.5 (≤100k prompts): $0.10/$0.50. Haiku 4.5 remains $1/$5.
    "claude-haiku-5-5": _r(0.10, 0.50, cache_read=0.01, cache_write=0.125),
    "claude-haiku-4-5": _r(1.0, 5.0, cache_read=0.10, cache_write=1.25),
    "claude-haiku-4.5": _r(1.0, 5.0, cache_read=0.10, cache_write=1.25),
    "claude-haiku-4-5-20251001": _r(1.0, 5.0, cache_read=0.10, cache_write=1.25),
    "claude-sonnet-4.6": _r(3.0, 15.0, cache_read=0.30, cache_write=3.75),
    "claude-sonnet-4.5": _r(3.0, 15.0, cache_read=0.30, cache_write=3.75),
    "claude-opus-4.8": _r(5.0, 25.0, cache_read=0.50, cache_write=6.25),
    "claude-opus-4.7": _r(5.0, 25.0, cache_read=0.50, cache_write=6.25),
    "claude-opus-4.6": _r(5.0, 25.0, cache_read=0.50, cache_write=6.25),
    "claude-opus-4.5": _r(5.0, 25.0, cache_read=0.50, cache_write=6.25),
    # --- OpenAI / Codex (checked 2026-11-17) ---
    # GPT-6 family is current; GPT-5.6 Sol promo $4/$20 through 2026-11-30 (OpenAI docs).
    "gpt-6-astra": _r(10.0, 50.0, cache_read=1.00, cache_write=12.50),
    "gpt-6.1-sol": _r(2.0, 10.0, cache_read=0.10, cache_write=2.50),
    "gpt-6.1-terra": _r(1.0, 5.0, cache_read=0.05, cache_write=1.25),
    "gpt-6-sol": _r(2.0, 10.0, cache_read=0.20, cache_write=2.50),
    "gpt-6-luna": _r(0.10, 0.50, cache_read=0.01, cache_write=0.125),
    "gpt-5.6": _r(4.0, 20.0, cache_read=0.40, cache_write=5.00),
    "gpt-5.6-sol": _r(4.0, 20.0, cache_read=0.40, cache_write=5.00),
    "gpt-5.6-terra": _r(2.0, 12.0, cache_read=0.20, cache_write=2.50),
    "gpt-5.6-luna": _r(0.20, 1.20, cache_read=0.02, cache_write=0.25),
    "gpt-5.5": _r(5.0, 30.0, cache_read=0.50),
    "gpt-5.5-pro": _r(30.0, 180.0),
    "gpt-5.4": _r(2.50, 15.0, cache_read=0.25),
    "gpt-5.4-pro": _r(30.0, 180.0),
    "gpt-5.4-codex": _r(2.50, 15.0, cache_read=0.25),
    "gpt-5.4-mini": _r(0.75, 4.50, cache_read=0.075),
    "gpt-5.4-nano": _r(0.20, 1.25, cache_read=0.02),
    # ChatGPT / Codex family: 5.3 and 5.2 share the $1.75/$14 list line.
    "gpt-5.3": _r(1.75, 14.0, cache_read=0.175),
    "gpt-5.3-codex": _r(1.75, 14.0, cache_read=0.175),
    "gpt-5.3-codex-spark": _r(1.75, 14.0, cache_read=0.175),
    "gpt-5.2": _r(1.75, 14.0, cache_read=0.175),
    "gpt-5.2-pro": _r(21.0, 168.0),
    "gpt-5.2-codex": _r(1.75, 14.0, cache_read=0.175),
    "gpt-5.1-codex": _r(1.75, 14.0, cache_read=0.175),
    "gpt-5-codex": _r(1.75, 14.0, cache_read=0.175),
    "codex-mini-latest": _r(0.75, 4.50, cache_read=0.075),
    "o4-mini": _r(0.55, 2.20),
    "o3": _r(2.0, 8.0, cache_read=0.50),
    "gpt-5-mini": _r(0.25, 2.00, cache_read=0.025),
    "gpt-4o": _r(2.50, 10.0, cache_read=1.25),
    "gpt-4o-mini": _r(0.15, 0.60, cache_read=0.075),
    "gpt-4.1-mini": _r(0.40, 1.60, cache_read=0.10),
    "gpt-4.1": _r(2.0, 8.0, cache_read=0.50),
    # --- Google Gemini (checked 2026-11-17) ---
    # 3.8 / 3.7 / 3.6 Flash intro rate through 2026-12-31 ($1.50/$7.50 after).
    # Gemini 4 Argon / Carbon intro $2/$10 through 2026-11-30 (then $4/$20).
    "gemini-4-argon": _r(2.00, 10.00, cache_read=0.10),
    "gemini-4-carbon": _r(2.00, 10.00, cache_read=0.10),
    "gemini-4-hydrogen": _r(1.50, 7.50, cache_read=0.075),
    "gemini-3.8-flash": _r(0.75, 3.75, cache_read=0.075),
    "gemini-3.7-flash": _r(0.75, 3.75, cache_read=0.075),
    "gemini-3.6-flash": _r(0.75, 3.75, cache_read=0.075),
    "gemini-3.5-flash": _r(1.50, 9.00, cache_read=0.15),
    "gemini-3.1-pro-preview": _r(2.00, 12.00),
    "gemini-3.1-pro": _r(2.00, 12.00),
    "gemini-3.1-pro-preview-customtools": _r(2.00, 12.00),
    "gemini-3-pro-preview": _r(2.00, 12.00),
    "gemini-3-flash-preview": _r(0.50, 3.00),
    "gemini-3.1-flash-lite": _r(0.25, 1.50, cache_read=0.025),
    "gemini-3.1-flash-lite-preview": _r(0.25, 1.50, cache_read=0.025),
    "gemini-2.5-pro": _r(1.25, 10.00),
    "gemini-2.5-flash": _r(0.30, 2.50, cache_read=0.03),
    "gemini-2.5-flash-lite": _r(0.10, 0.40, cache_read=0.01),
    "gemini-2.0-flash": _r(0.10, 0.40),
    "gemini-3-flash": _r(0.50, 3.00),
    # Gemma 4 has no paid Gemini API rate (free tier only).
    "gemma-4-31b-it": _r(0.0, 0.0),
    "gemma-4-26b-a4b-it": _r(0.0, 0.0),
    # --- Copilot / Cursor / misc routed ids ---
    "mai-code-1-flash": _r(0.75, 4.50),
    "mai-code-1.1-flash": _r(0.75, 4.50),
    "raptor-mini": _r(0.75, 4.50),
    "kimi-k2.7-code": _r(0.95, 4.00, cache_read=0.19),
    "kimi-k3": _r(3.00, 15.00, cache_read=0.30),
    "composer-2": _r(0.50, 2.50, cache_read=0.20),  # legacy Cursor-native
    "composer-2.5": _r(0.50, 2.50, cache_read=0.20),
    "composer-2.5-fast": _r(3.00, 15.00, cache_read=0.50),
    # --- Third-party models routable via Cursor / Claude Code ---
    "grok-4.7-fast": _r(4.00, 12.00, cache_read=1.00),
    "grok-4.7": _r(2.00, 6.00, cache_read=0.50),
    "grok-4.6-fast": _r(4.00, 12.00, cache_read=1.00),
    "grok-4.5-fast": _r(4.00, 18.00, cache_read=1.00),
    "grok-4.6": _r(2.00, 6.00, cache_read=0.50),
    "grok-4.5": _r(2.00, 6.00, cache_read=0.50),
    "grok-4.3": _r(1.25, 2.50, cache_read=0.20),
    "grok-4.20": _r(2.00, 6.00, cache_read=0.20),
    "grok-build-0.1": _r(1.00, 2.00, cache_read=0.20),
    "qwen3.7-max": _r(2.50, 7.50, cache_read=0.25),
}

# Longest-prefix / pattern fallbacks (order matters).
_PREFIX_RULES: tuple[tuple[str, ModelRates], ...] = (
    # Cursor Admin API / Usage dashboard ids (cursor.com/docs/models, Nov 2026).
    ("cursor-grok-4.7", _r(4.00, 12.00, cache_read=1.00)),
    ("cursor-grok-4.6", _r(4.00, 12.00, cache_read=1.00)),
    ("cursor-grok-4.5", _r(4.00, 18.00, cache_read=1.00)),
    ("cursor-grok-", _r(2.00, 6.00, cache_read=0.50)),
    ("claude-fable-5-2", _r(8.0, 40.0, cache_read=0.20, cache_write=10.0)),
    ("claude-mythos-5-2", _r(8.0, 40.0, cache_read=0.20, cache_write=10.0)),
    ("claude-fable-5-1", _r(10.0, 50.0, cache_read=0.25, cache_write=12.50)),
    ("claude-fable", _r(10.0, 50.0, cache_read=1.0, cache_write=12.50)),
    ("claude-mythos-5-1", _r(10.0, 50.0, cache_read=0.25, cache_write=12.50)),
    ("claude-mythos", _r(10.0, 50.0, cache_read=1.0, cache_write=12.50)),
    ("claude-4.6-opus", _r(5.0, 25.0, cache_read=0.50, cache_write=6.25)),
    ("claude-4.5-opus", _r(5.0, 25.0, cache_read=0.50, cache_write=6.25)),
    ("claude-4.6-sonnet", _r(3.0, 15.0, cache_read=0.30, cache_write=3.75)),
    ("claude-opus-5-5", _r(4.0, 20.0, cache_read=0.20, cache_write=5.0)),
    ("claude-opus", _r(5.0, 25.0, cache_read=0.50, cache_write=6.25)),
    ("claude-sonnet-5-5", _r(2.0, 10.0, cache_read=0.10, cache_write=2.50)),
    ("claude-sonnet-5", _r(2.0, 10.0, cache_read=0.20, cache_write=2.50)),
    ("claude-sonnet", _r(3.0, 15.0, cache_read=0.30, cache_write=3.75)),
    ("claude-haiku-5-5", _r(0.10, 0.50, cache_read=0.01, cache_write=0.125)),
    ("claude-haiku", _r(1.0, 5.0, cache_read=0.10, cache_write=1.25)),
    ("gpt-6-astra", _r(10.0, 50.0, cache_read=1.00, cache_write=12.50)),
    ("gpt-6.1-sol", _r(2.0, 10.0, cache_read=0.10, cache_write=2.50)),
    ("gpt-6.1-terra", _r(1.0, 5.0, cache_read=0.05, cache_write=1.25)),
    ("gpt-6-sol", _r(2.0, 10.0, cache_read=0.20, cache_write=2.50)),
    ("gpt-6-luna", _r(0.10, 0.50, cache_read=0.01, cache_write=0.125)),
    ("gpt-5.6-sol", _r(4.0, 20.0, cache_read=0.40, cache_write=5.00)),
    ("gpt-5.6-terra", _r(2.0, 12.0, cache_read=0.20, cache_write=2.50)),
    ("gpt-5.6-luna", _r(0.20, 1.20, cache_read=0.02, cache_write=0.25)),
    ("gpt-5.6", _r(4.0, 20.0, cache_read=0.40, cache_write=5.00)),
    ("gpt-5.5-pro", _r(30.0, 180.0)),
    ("gpt-5.5", _r(5.0, 30.0, cache_read=0.50)),
    ("gpt-5.4-mini", _r(0.75, 4.50, cache_read=0.075)),
    ("gpt-5.4-nano", _r(0.20, 1.25, cache_read=0.02)),
    ("gpt-5.4-codex", _r(2.50, 15.0, cache_read=0.25)),
    ("gpt-5.4", _r(2.50, 15.0, cache_read=0.25)),
    ("gpt-5.3-codex", _r(1.75, 14.0, cache_read=0.175)),
    ("gpt-5.3", _r(1.75, 14.0, cache_read=0.175)),
    ("gpt-5.2-codex", _r(1.75, 14.0, cache_read=0.175)),
    ("gpt-5.2", _r(1.75, 14.0, cache_read=0.175)),
    ("gpt-5-codex", _r(1.75, 14.0, cache_read=0.175)),
    ("gemini-4-hydrogen", _r(1.50, 7.50, cache_read=0.075)),
    ("gemini-4-carbon", _r(2.00, 10.00, cache_read=0.10)),
    ("gemini-4", _r(2.00, 10.00, cache_read=0.10)),
    ("gemini-3.8", _r(0.75, 3.75, cache_read=0.075)),
    ("gemini-3.7", _r(0.75, 3.75, cache_read=0.075)),
    ("gemini-3.6", _r(0.75, 3.75, cache_read=0.075)),
    ("gemini-3.5", _r(1.50, 9.00, cache_read=0.15)),
    ("gemini-3.1-pro", _r(2.00, 12.00)),
    ("gemini-3-pro", _r(2.00, 12.00)),
    ("gemini-3-flash", _r(0.50, 3.00)),
    ("gemma-4", _r(0.0, 0.0)),
    ("kimi-k3", _r(3.00, 15.00, cache_read=0.30)),
    ("kimi-k2", _r(0.95, 4.00, cache_read=0.19)),
    ("grok-4.7-fast", _r(4.00, 12.00, cache_read=1.00)),
    ("grok-4.7", _r(2.00, 6.00, cache_read=0.50)),
    ("grok-4.6-fast", _r(4.00, 12.00, cache_read=1.00)),
    ("grok-4.5-fast", _r(4.00, 18.00, cache_read=1.00)),
    ("grok-4.6", _r(2.00, 6.00, cache_read=0.50)),
    ("grok-4.5", _r(2.00, 6.00, cache_read=0.50)),
    ("grok-build", _r(1.00, 2.00, cache_read=0.20)),
    ("gemini-3.1-flash", _r(0.25, 1.50, cache_read=0.025)),
    ("gemini-2.5-pro", _r(1.25, 10.00)),
    ("gemini-2.5-flash-lite", _r(0.10, 0.40)),
    ("gemini-2.5-flash", _r(0.30, 2.50, cache_read=0.03)),
    ("gemini-2.0", _r(0.10, 0.40)),
    ("gpt-4o-mini", _r(0.15, 0.60, cache_read=0.075)),
    ("gpt-4o", _r(2.50, 10.0, cache_read=1.25)),
    ("gpt-4.1-mini", _r(0.40, 1.60, cache_read=0.10)),
    ("gpt-4.1", _r(2.0, 8.0, cache_read=0.50)),
    ("gpt-5-mini", _r(0.25, 2.00, cache_read=0.025)),
    ("o4-mini", _r(0.55, 2.20)),
    ("o3-mini", _r(0.55, 2.20)),
    ("o3", _r(2.0, 8.0, cache_read=0.50)),  # o3 / o3-2025-04-16 (after o3-mini so mini wins)
    ("composer", _r(2.50, 15.0)),
    ("grok-", _r(1.25, 2.50, cache_read=0.20)),
    ("qwen3.7", _r(2.50, 7.50, cache_read=0.25)),
    ("qwen", _r(2.50, 7.50, cache_read=0.25)),
)

_DEFAULT = _r(2.0, 10.0)  # Sonnet 5 / 5.5-shaped default (current daily-coding tier)


def model_rates(model: str) -> ModelRates:
    """Resolve pricing for a ``gen_ai.request.model`` id (unknown → Sonnet-tier default)."""
    key = (model or "").strip().lower()
    if not key:
        return _DEFAULT
    if key in _EXACT:
        return _EXACT[key]
    for prefix, rates in _PREFIX_RULES:
        if key.startswith(prefix):
            return rates
    if re.search(r"fable-5-2|mythos-5-2|fable 5\.2|mythos 5\.2", key):
        return _r(8.0, 40.0, cache_read=0.20, cache_write=10.0)
    if re.search(r"fable|mythos", key):
        return _r(10.0, 50.0, cache_read=0.25, cache_write=12.50)
    if re.search(r"opus-5-5|opus 5\.5", key):
        return _r(4.0, 20.0, cache_read=0.20, cache_write=5.0)
    if re.search(r"opus", key):
        return _r(5.0, 25.0, cache_read=0.50, cache_write=6.25)
    if re.search(r"haiku-5-5|haiku 5\.5", key):
        return _r(0.10, 0.50, cache_read=0.01, cache_write=0.125)
    if re.search(r"haiku", key):
        return _r(1.0, 5.0, cache_read=0.10, cache_write=1.25)
    if re.search(r"sonnet-5", key):
        return _r(2.0, 10.0, cache_read=0.10, cache_write=2.50)
    if re.search(r"sonnet", key):
        return _r(3.0, 15.0, cache_read=0.30, cache_write=3.75)
    if re.search(r"flash", key):
        return _r(0.15, 0.60)
    if re.search(r"mini|nano|luna", key):
        return _r(0.75, 4.50)
    return _DEFAULT


def estimate_llm_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
    jitter_usd: float = 0.0,
) -> float:
    """Total USD for a turn (matches Claude ``cost_usd`` / Copilot ``github.copilot.cost`` semantics)."""
    rates = model_rates(model)
    inp = max(0, int(input_tokens))
    out = max(0, int(output_tokens))
    cr = max(0, int(cache_read_tokens))
    cc = max(0, int(cache_creation_tokens))
    # Bill non-cache input at full rate; cache read/write at discounted/premium cache rates.
    billable_input = max(0, inp - cr)
    cost = (
        billable_input * rates.input
        + out * rates.output
        + cr * rates.cache_read_rate()
        + cc * rates.cache_write_rate()
    ) / 1_000_000.0
    if jitter_usd:
        cost += jitter_usd
    return round(max(0.0, cost), 8)


def estimate_span_prices(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    price_jitter: bool = True,
) -> tuple[float, float]:
    """``gen_ai.prompt_price`` / ``gen_ai.response_price`` for dashboard spans."""
    rates = model_rates(model)
    inp = max(0, int(input_tokens))
    out = max(0, int(output_tokens))
    j_in = random.uniform(0.0, 1e-4) if price_jitter else 0.0
    j_out = random.uniform(0.0, 1e-4) if price_jitter else 0.0
    prompt_price = round(inp * rates.input / 1_000_000.0 + j_in, 10)
    response_price = round(out * rates.output / 1_000_000.0 + j_out, 10)
    return prompt_price, response_price
