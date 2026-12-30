from .util import OWNERS


async def can(uid: int, perm: str) -> bool:
    return uid in OWNERS
