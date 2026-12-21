"""Fleet wiring shared by offline requests and online dispatchers."""
import os

import yaml

CONFIG = os.environ.get("HUMANIZE_FLEET_CONFIG") or os.path.expanduser("~/.humanize/fleet.yaml")


def fleet() -> dict:
    """This fleet's wiring (hosts, paths, accounts), kept out of this public repo:
    one file for the whole fleet, CONFIG."""
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except FileNotFoundError:
        return {}


FLEET = fleet()
