"""Defaults from texts.json; any key can be overridden with an environment variable of the same upper-case name."""
import json
import os
from pathlib import Path

from .tour_texts import TOUR_DEFAULTS

DATA = json.loads((Path(__file__).with_name("texts.json")).read_text(encoding="utf-8"))
DEFAULTS = {**DATA["DEFAULTS"], **TOUR_DEFAULTS}


CACHE: dict[str, str] = {}
BANNED: set[int] = set()


def get(key: str, gid=None) -> str:
    return CACHE.get(key, os.getenv(key.upper(), DEFAULTS.get(key, "")))


def geti(key: str, gid=None) -> int:
    try:
        return int(get(key, gid))
    except ValueError:
        return int(DEFAULTS.get(key, "0"))


def getb(key: str, gid=None) -> bool:
    return get(key, gid).lower() in ("1", "true", "yes", "on")
