"""Owner commands and player cards."""
import asyncio

from sqlalchemy import func, select

from database import database as db
from database.models import BotBan, Career, EventMedia, Group, Setting, User
from services import media, settings as cfg
from services.util import OWNERS, esc

COMMANDS = {"maintenance", "botban", "botunban", "broadcast", "setcaption", "delcaption", "addmedia", "delmedia",
            "set", "stats", "events"}
PROFILE = {"profile", "mystats", "wallet", "card", "mycard", "usercard"}


async def profile(message):
    async with db.Session() as s:
        c = await s.get(Career, message.from_user.id)
    if not c:
        return await message.reply("No matches played yet.")
    xp = c.matches * 50 + c.wins * 100 + c.runs + c.wickets * 20
    gems = cfg.geti("start_gems") + c.matches * 10 + c.wins * 25
    level, need = 1, cfg.geti("xp_level_base")
    while need > 0 and xp >= need:
        xp, level, need = xp - need, level + 1, need + cfg.geti("xp_level_step")
    sr = c.runs * 100 / c.balls if c.balls else 0
    eco = c.conceded * 6 / c.bowl_balls if c.bowl_balls else 0
    await message.reply(f"🏏 <b>{esc(message.from_user.full_name)}</b>\n⭐ Level {level} · XP {xp}/{need} · 💎 {gems}\n"
                        f"Matches {c.matches} · Wins {c.wins}\nRuns {c.runs} · HS {c.high_score} · SR {sr:.1f}\n"
                        f"Wickets {c.wickets} · Eco {eco:.2f}")


async def command(message, cmd, args, find_user):
    if message.from_user.id not in OWNERS:
        return
    say = message.reply
    async with db.Session() as s:
        if cmd == "stats":
            users = await s.scalar(select(func.count(User.tg_id)))
            groups = await s.scalar(select(func.count(Group.id)))
            return await say(f"👤 Users: {users}\n👥 Groups: {groups}")
        if cmd == "events":
            return await say(", ".join(sorted(media.EVENTS)))
        if cmd in ("botban", "botunban"):
            who = await find_user(s, message, args[0] if args else None)
            if not who:
                return await say("Reply to the user or give an id.")
            row = await s.get(BotBan, who.tg_id)
            if cmd == "botban" and not row:
                s.add(BotBan(tg_id=who.tg_id))
                cfg.BANNED.add(who.tg_id)
            elif cmd == "botunban":
                if row:
                    await s.delete(row)
                cfg.BANNED.discard(who.tg_id)
            await s.commit()
            return await say("✅ Done.")
        if cmd in ("maintenance", "set"):
            if cmd == "maintenance":
                key, value = "maintenance", "1" if args[:1] == ["on"] else "0"
            elif len(args) >= 2 and args[0] in cfg.DEFAULTS:
                key, value = args[0], " ".join(args[1:])
                if cfg.DEFAULTS[key].isdigit() and not value.isdigit():
                    return await say("That setting needs a number.")
            else:
                return await say("Use: /set <key> <value>\nKeys: " + ", ".join(sorted(cfg.DEFAULTS)))
            await s.merge(Setting(key=key, value=value))
            await s.commit()
            cfg.CACHE[key] = value
            return await say(f"✅ {key} = {esc(value)}")
        if cmd in ("setcaption", "delcaption", "addmedia", "delmedia"):
            if not args or args[0] not in media.EVENTS:
                return await say("Unknown event. See /events")
            row = await s.get(EventMedia, args[0])
            if not row:
                row = EventMedia(event=args[0])
                s.add(row)
            r = message.reply_to_message
            if cmd == "setcaption":
                parts = message.html_text.split(None, 2)
                if len(parts) < 3:
                    return await say("Use: /setcaption <event> <text>")
                row.caption = parts[2]
            elif cmd == "delcaption":
                row.caption = None
            elif cmd == "delmedia":
                row.file_id = row.kind = None
            elif r and r.animation:
                row.file_id, row.kind = r.animation.file_id, "animation"
            elif r and r.video:
                row.file_id, row.kind = r.video.file_id, "video"
            elif r and r.photo:
                row.file_id, row.kind = r.photo[-1].file_id, "photo"
            else:
                return await say("Reply to a photo, video or GIF.")
            await s.commit()
            media.CACHE[row.event] = (row.caption, row.file_id, row.kind)
            return await say("✅ Saved.")
        if cmd == "broadcast":
            if not message.reply_to_message:
                return await say("Reply to the message you want to broadcast.")
            targets = list((await s.scalars(select(Group.id))).all()) + list((await s.scalars(select(User.tg_id))).all())
    sent = 0
    for chat_id in targets:
        try:
            await message.reply_to_message.copy_to(chat_id)
            sent += 1
        except Exception:
            pass
        await asyncio.sleep(0.05)
    await say(f"📣 Sent to {sent} chats.")


async def load():
    async with db.Session() as s:
        cfg.CACHE.update({r.key: r.value for r in await s.scalars(select(Setting))})
        cfg.BANNED.update((await s.scalars(select(BotBan.tg_id))).all())
        media.CACHE.update({r.event: (r.caption, r.file_id, r.kind) for r in await s.scalars(select(EventMedia))})
