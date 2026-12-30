import random

from .settings import DATA


async def pick(event: str, gid: int) -> str:
    return random.choice(DATA["BANK"].get(event) or [""])
