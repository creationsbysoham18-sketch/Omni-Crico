"""Event captions and media (global, set by the owner)."""
import logging

from aiogram.exceptions import TelegramAPIError

from .settings import DATA
from .tour_texts import LINE, TOUR_EVENTS
from .util import render

log = logging.getLogger(__name__)
EVENTS = {**DATA["EVENTS"], **TOUR_EVENTS}


CACHE: dict[str, tuple] = {}


async def pick(key: str, gid: int):
    caption, file_id, kind = CACHE.get(key, (None, None, None))
    return (file_id, kind) if file_id else None, caption or EVENTS.get(key, key)


async def send_event(bot, chat_id, key, gid, markup=None, /, **values):
    asset, tpl = await pick(key, gid)
    body = render(tpl, {"LINE": LINE, **values})
    try:
        if asset and len(body) <= 1024:
            file_id, kind = asset
            return await getattr(bot, f"send_{kind}")(chat_id, file_id, caption=body, reply_markup=markup)
        return await bot.send_message(chat_id, body, reply_markup=markup)
    except TelegramAPIError as e:
        log.warning("event %s to %s failed: %s", key, chat_id, e)
