"""
Shows and speaks the coach's alerts. Standalone (Python 3.9+ and the redis package),
so it can be copied to the machine you trade on:

  pip install redis
  python coach_client.py --redis 192.168.1.50:6379

Speech: Windows (and WSL, through powershell.exe) uses the built-in Windows voice,
macOS uses say, Linux uses spd-say or espeak-ng. --mute prints only. Each alert says
how to deliver it (speak, notify or off, from coach.alerts in the server config).
Alerts older than --max-age seconds when their turn to speak comes are only printed.
"""

import argparse
import json
import queue
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from typing import List, Optional

import redis

CHANNEL = "coach:alerts"

COLORS = {
    "working": "\033[32m",
    "target": "\033[32m",
    "done": "\033[36m",
    "failing": "\033[33m",
    "stalling": "\033[33m",
    "failed": "\033[31m",
    "called": "\033[1;37m",
}
RESET = "\033[0m"

_POWERSHELL_SPEAK = (
    "Add-Type -AssemblyName System.Speech; "
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "$s.Speak([Console]::In.ReadToEnd())"
)


def speech_command() -> Optional[List[str]]:
    """The command that speaks text given on stdin, for this machine."""
    if sys.platform == "win32":
        return ["powershell", "-NoProfile", "-Command", _POWERSHELL_SPEAK]
    if shutil.which("powershell.exe"):  # WSL
        return ["powershell.exe", "-NoProfile", "-Command", _POWERSHELL_SPEAK]
    if sys.platform == "darwin":
        return ["say", "-f", "-"]
    for cmd in (
        ["spd-say", "-w", "-e"],
        ["espeak-ng", "--stdin"],
        ["espeak", "--stdin"],
    ):
        if shutil.which(cmd[0]):
            return cmd
    return None


class Speaker:
    """Speaks one alert at a time, in order, on a background thread."""

    def __init__(self, command: List[str], max_age: float) -> None:
        self.command = command
        self.max_age = max_age
        self.queue: "queue.Queue[tuple[float, str]]" = queue.Queue()
        threading.Thread(target=self._run, daemon=True).start()

    def say(self, text: str) -> None:
        self.queue.put((time.monotonic(), text))

    def _run(self) -> None:
        while True:
            queued, text = self.queue.get()
            if time.monotonic() - queued > self.max_age:
                continue
            try:
                subprocess.run(
                    self.command,
                    input=text.encode(),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                )
            except Exception as e:
                print(f"(speech failed: {e})", file=sys.stderr)


RED, GREEN, DIM = "\033[31m", "\033[32m", "\033[2m"


def zone_ladder(data: dict) -> Optional[List[str]]:
    """A zones.list as a price ladder: resistance above price, support below, nearest
    zones next to price, with the distance to each zone's near edge. None if the
    alert has no zone data (an older server)."""
    price = data.get("price")
    if price is None or "support" not in data or "resistance" not in data:
        return None

    def row(name: str, z: dict, color: str, distance: float) -> str:
        new = " NEW" if z.get("new") else ""
        reasons = " · ".join(z.get("reasons", []))
        return (
            f"  {color}{name:<3} {z['low']:.2f}-{z['high']:.2f}{RESET} "
            f"{distance:+7.1f}{new}  {DIM}{reasons}{RESET}"
        )

    above = sorted(data["resistance"], key=lambda z: z["low"])
    below = sorted(data["support"], key=lambda z: -z["high"])
    lines = [
        row(f"R{i}", z, RED, z["low"] - price)
        for i, z in reversed(list(enumerate(above, 1)))
    ]
    if not above:
        lines.append(f"  {DIM}no resistance nearby{RESET}")
    lines.append(f"  --- price {price:.2f} ---")
    lines += [row(f"S{i}", z, GREEN, z["high"] - price) for i, z in enumerate(below, 1)]
    if not below:
        lines.append(f"  {DIM}no support nearby{RESET}")
    return lines


def show(alert: dict) -> None:
    t = datetime.fromisoformat(alert["t"].replace("Z", "+00:00"))
    local = t.astimezone().strftime("%H:%M:%S")
    status = alert["type"].split(".", 1)[-1]
    color = COLORS.get(status)
    label = f"{color}[{alert['type']}]{RESET}" if color else f"[{alert['type']}]"
    bell = "\a" if alert.get("delivery") == "notify" else ""
    ladder = zone_ladder(alert.get("data") or {}) if status == "list" else None
    if ladder is not None:
        symbol = alert["text"].split(" ", 1)[0]
        print(f"{bell}{local} {label} {symbol} zones", flush=True)
        print("\n".join(ladder), flush=True)
        return
    print(f"{bell}{local} {label} {alert['text']}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Show and speak coach alerts")
    parser.add_argument("--redis", default="localhost:6379", help="HOST[:PORT]")
    parser.add_argument("--mute", action="store_true", help="Print only")
    parser.add_argument("--max-age", type=float, default=60.0)
    args = parser.parse_args()

    host, _, port = args.redis.partition(":")
    client = redis.Redis(host=host, port=int(port or 6379))

    speaker = None
    if not args.mute:
        command = speech_command()
        if command is None:
            print("no speech command found: printing only", file=sys.stderr)
        else:
            speaker = Speaker(command, args.max_age)

    pubsub = client.pubsub()
    pubsub.subscribe(CHANNEL)
    print(f"listening on {args.redis} {CHANNEL} (Ctrl+C to stop)", flush=True)
    try:
        for message in pubsub.listen():
            if message["type"] != "message":
                continue
            try:
                alert = json.loads(message["data"])
            except ValueError:
                continue
            show(alert)
            if speaker is not None and alert.get("delivery") == "speak":
                speaker.say(alert.get("speech") or alert["text"])
    except KeyboardInterrupt:
        pass
    finally:
        pubsub.close()


if __name__ == "__main__":
    main()
