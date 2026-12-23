"""
General sizing hints. The coach doesn't track balances or compute exact sizes: it
compares volatility with normal (ATR against its median) and suggests sizing down,
the usual size, or room to size up, with a rough cap on the total scale-in for each
account type you trade.
"""

import math
from dataclasses import dataclass, field
from typing import Dict, Literal

from api.models import CoachSizing


@dataclass
class SizingHint:
    direction: Literal["down", "normal", "up"]
    atr_ratio: float  # ATR / its median
    text: str
    # Account type -> a rough cap on the total scale-in, in micros
    max_scale_in: Dict[str, int] = field(default_factory=dict)


def sizing_hint(atr: float, atr_median: float, sizing: CoachSizing) -> SizingHint:
    if atr <= 0 or atr_median <= 0:
        raise ValueError("atr and atr_median must be positive")
    ratio = atr / atr_median

    # Above the size-down level, shrink the cap in proportion, so a full scale-in
    # risks about what it would in normal conditions
    factor = 1 / ratio if ratio >= sizing.size_down_above else 1.0
    caps = {
        a.name: max(sizing.start_micros, math.floor(a.max_micros * factor))
        for a in sizing.accounts
    }
    cap_text = ", ".join(f"{name} {n}" for name, n in caps.items())

    if ratio >= sizing.size_down_above:
        direction: Literal["down", "normal", "up"] = "down"
        text = f"Volatility is high, ATR {ratio:.1f}x normal: consider sizing down"
        if caps:
            text += f". Keep a full scale-in to about {cap_text} micros"
    elif ratio <= sizing.size_up_below:
        direction = "up"
        text = (
            f"Quiet market, ATR {ratio:.1f}x normal: sweeps tend to be smaller, "
            "so there's room to size up toward your usual max"
        )
    else:
        direction = "normal"
        text = f"Normal volatility, ATR {ratio:.1f}x normal: your usual size"
    return SizingHint(
        direction=direction, atr_ratio=round(ratio, 2), text=text, max_scale_in=caps
    )
