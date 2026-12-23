from pathlib import Path

import pytest

from api.models import CoachAccountType, CoachSizing
from coach import sizing_hint
from config import load_coach_settings

SIZING = CoachSizing(
    accounts=[
        CoachAccountType(name="25k PA", max_micros=10),
        CoachAccountType(name="50k PA", max_micros=20),
    ]
)


def test_high_volatility_sizes_down_in_proportion() -> None:
    hint = sizing_hint(60, 40, SIZING)  # 1.5x
    assert hint.direction == "down" and hint.atr_ratio == 1.5
    assert hint.max_scale_in == {"25k PA": 6, "50k PA": 13}
    assert "sizing down" in hint.text and "25k PA 6" in hint.text


def test_extreme_volatility_never_below_the_starting_size() -> None:
    hint = sizing_hint(400, 40, SIZING)  # 10x
    assert hint.max_scale_in == {"25k PA": 1, "50k PA": 2}


def test_normal_and_quiet() -> None:
    normal = sizing_hint(42, 40, SIZING)
    assert normal.direction == "normal"
    assert normal.max_scale_in == {"25k PA": 10, "50k PA": 20}
    quiet = sizing_hint(28, 40, SIZING)  # 0.7x
    assert quiet.direction == "up" and "size up" in quiet.text


def test_bad_input() -> None:
    with pytest.raises(ValueError):
        sizing_hint(0, 40, SIZING)


def test_settings_load(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("""
coach:
  sizing:
    accounts:
      - {name: 25k PA, max_micros: 10}
""")
    settings = load_coach_settings(str(config))
    assert settings.sizing.accounts[0].max_micros == 10
    assert settings.sizing.start_micros == 1

    empty = tmp_path / "empty.yaml"
    empty.write_text("farmers: []\n")
    assert load_coach_settings(str(empty)).sizing.accounts == []
