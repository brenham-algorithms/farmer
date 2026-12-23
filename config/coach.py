import yaml

from api.models import CoachSettings


def load_coach_settings(path: str) -> CoachSettings:
    """The coach: section of a config file (empty settings if there is none)."""
    with open(path, "r") as f:
        raw = yaml.safe_load(f) or {}
    return CoachSettings(**(raw.get("coach") or {}))
