"""Fleet wiring shared by offline requests and online dispatchers."""
import os

import yaml


def fleet() -> dict:
    """This fleet's wiring (hosts, paths, accounts), kept out of this public repo:
    one file for the whole fleet, $HUMANIZE_FLEET_CONFIG, else ~/.humanize/fleet.yaml."""
    path = os.environ.get("HUMANIZE_FLEET_CONFIG") or os.path.expanduser("~/.humanize/fleet.yaml")
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except FileNotFoundError:
        return {}


FLEET = fleet()
