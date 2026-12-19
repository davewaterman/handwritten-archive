"""What each model call cost, appended to `data/usage.tsv`.

Prices are US dollars per million tokens (Anthropic list prices). Thinking
tokens are billed as output and are included in `output_tokens`.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

PRICES: dict[str, dict[str, float]] = {
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_read": 0.10, "cache_write": 2.50},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_read": 0.20, "cache_write": 5.00},
}

COLUMNS = (
    "time", "page", "step", "model",
    "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cost_usd",
)


@dataclass(frozen=True)
class Call:
    step: str  # "orientation" | "transcription"
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def cost(self) -> float | None:
        price = PRICES.get(self.model)
        if price is None:
            return None
        return (
            self.input_tokens * price["input"]
            + self.output_tokens * price["output"]
            + self.cache_read_tokens * price["cache_read"]
            + self.cache_write_tokens * price["cache_write"]
        ) / 1_000_000

    @classmethod
    def from_response(cls, step: str, response) -> Call:
        u = response.usage
        return cls(
            step=step,
            model=response.model,
            input_tokens=u.input_tokens or 0,
            output_tokens=u.output_tokens or 0,
            cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
        )


def append(path: Path, page: str, calls: list[Call], now: dt.datetime | None = None) -> None:
    if not calls:
        return
    now = now or dt.datetime.now()
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a") as f:
        if new:
            f.write("\t".join(COLUMNS) + "\n")
        for c in calls:
            cost = "" if c.cost is None else f"{c.cost:.6f}"
            f.write("\t".join(map(str, (
                now.isoformat(timespec="seconds"), page, c.step, c.model,
                c.input_tokens, c.output_tokens, c.cache_read_tokens, c.cache_write_tokens, cost,
            ))) + "\n")
