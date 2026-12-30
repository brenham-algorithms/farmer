from coach_client import zone_ladder


def zone(low: float, high: float, new: bool = False) -> dict:
    return {"low": low, "high": high, "score": 1.0, "reasons": ["flip"], "new": new}


def test_zone_ladder_puts_nearest_zones_next_to_price() -> None:
    lines = zone_ladder(
        {
            "price": 100.0,
            "resistance": [zone(130, 140), zone(110, 120, new=True)],
            "support": [zone(60, 70), zone(80, 90)],
        }
    )
    assert lines is not None
    names = [line.split()[0][-2:] for line in lines]
    assert names == ["R2", "R1", "--", "S1", "S2"]
    assert "110.00-120.00" in lines[1] and "+10.0 NEW" in lines[1]
    assert "price 100.00" in lines[2]
    assert "80.00-90.00" in lines[3] and "-10.0" in lines[3]


def test_zone_ladder_says_when_a_side_is_empty() -> None:
    lines = zone_ladder({"price": 100.0, "resistance": [], "support": [zone(80, 90)]})
    assert lines is not None and "no resistance nearby" in lines[0]
    assert zone_ladder({"price": 100.0}) is None  # An older server
