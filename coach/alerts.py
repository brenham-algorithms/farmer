"""
Alerts: what the coach tells you. Each is published as JSON to Redis channel
coach:alerts (coach_client.py shows and speaks them) and appended to
{alerts_dir}/{trade_date}.jsonl, so every alert can be compared later with what
price did next.

type is "group.name", e.g. "context.above" or "setup.failing". delivery (speak,
notify or off) comes from coach.alerts in the config, by type, then by group, then
the default.
"""

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from api.models import CoachAlertParams
from core.session import trade_date

ALERTS_CHANNEL = "coach:alerts"

Publisher = Callable[[str, str], Any]


@dataclass
class Alert:
    type: str
    t: datetime  # Tick time it is about
    text: str  # One or two lines to read
    speech: str  # One short sentence to say
    symbol: Optional[str] = None
    setup_id: Optional[str] = None
    data: Dict[str, Any] = field(default_factory=dict)
    delivery: str = "speak"

    @property
    def group(self) -> str:
        return self.type.split(".", 1)[0]

    def to_json(self) -> str:
        d = asdict(self)
        t = self.t if self.t.tzinfo else self.t.replace(tzinfo=timezone.utc)
        d["t"] = t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        return json.dumps(d, default=str)


# Used when the config doesn't set a type or its group: the zones list is long to
# hear, the moving levels are untested, and the bands repeat every checkpoint
DEFAULT_DELIVERY = {
    "zones.list": "notify",
    "level": "notify",
    "context.bands": "notify",
}


def delivery_for(params: CoachAlertParams, alert_type: str) -> str:
    group = alert_type.split(".", 1)[0]
    for table in (params.delivery, DEFAULT_DELIVERY):
        value = table.get(alert_type, table.get(group))
        if value is not None:
            return str(value)
    return params.default


class AlertSink:
    """Publishes, logs and journals alerts. Publishing never raises."""

    def __init__(
        self,
        params: CoachAlertParams,
        logger: logging.Logger,
        publisher: Optional[Publisher] = None,
        alerts_dir: Optional[str] = None,
    ) -> None:
        self.params = params
        self.logger = logger
        self.publisher = publisher
        self.alerts_dir = alerts_dir
        if alerts_dir:
            os.makedirs(alerts_dir, exist_ok=True)

    def emit(self, alert: Alert) -> None:
        alert.delivery = delivery_for(self.params, alert.type)
        self.logger.info(f"ALERT {alert.type}: {alert.text}")
        line = alert.to_json()
        if alert.delivery != "off" and self.publisher is not None:
            try:
                self.publisher(ALERTS_CHANNEL, line)
            except Exception as e:
                self.logger.error(f"coach: publish to {ALERTS_CHANNEL} failed: {e}")
        if self.alerts_dir:
            path = os.path.join(self.alerts_dir, f"{trade_date(alert.t)}.jsonl")
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
