"""Solo lobby commands and buttons."""
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import delete, func, select

from database import database as db
from database.models import Lobby, LobbyPlayer, Match, MatchPlayer
from services import engine, progression, settings as cfg, team_flow
from services.media import send_event
from services.util import OWNERS, esc, mention

OPEN = ("config_spell", "config_spam", "open")


async def is_admin(bot, gid, uid) -> bool:
    if uid in OWNERS:
        return True
    try:
        return (await bot.get_chat_member(gid, uid)).status in ("creator", "administrator")
    except Exception:
        return False


async def mode_menu(message):
    kb = InlineKeyboardBuilder()
    kb.button(text="🎯 Solo Mode", callback_data="solo:new")
    kb.button(text="👥 Team Mode", callback_data="mode:team")
    await send_event(message.bot, message.chat.id, "welcome_group", message.chat.id, kb.as_markup())


async def add_player(s, lob, uid, name, username):
    gid = lob.group_id
    if await engine.is_banned(s, gid, uid):
        return f"{name} is banned from Solo for now."
    if await s.scalar(select(LobbyPlayer.id).where(LobbyPlayer.lobby_id == lob.id, LobbyPlayer.tg_id == uid)):
        return f"{name} has already joined."
    count, last = (await s.execute(select(func.count(LobbyPlayer.id), func.max(LobbyPlayer.join_order))
                                   .where(LobbyPlayer.lobby_id == lob.id))).one()
    if count >= cfg.geti("max_players", gid):
        return "The lobby is full."
    await progression.upsert_user(s, uid, name, username)
    s.add(LobbyPlayer(lobby_id=lob.id, tg_id=uid, join_order=(last or 0) + 1))


async def callback(cb):
    parts, uid, gid = cb.data.split(":"), cb.from_user.id, cb.message.chat.id
    async with db.Session() as s:
        if parts[1] == "new":
            busy = await s.scalar(select(Lobby.id).where(Lobby.group_id == gid, Lobby.status.in_(OPEN))) or \
                await s.scalar(select(Match.id).where(Match.group_id == gid, Match.status == "active")) or \
                await team_flow.active_match(s, gid)
            if busy:
                return await cb.answer("A game is already running here.", show_alert=True)
            await progression.upsert_user(s, uid, cb.from_user.full_name, cb.from_user.username)
            lob = Lobby(group_id=gid, host_id=uid)
            s.add(lob)
            await s.flush()
            await engine.set_timer(s, "lobby", lob.id, cfg.geti("lobby_seconds", gid))
            await s.commit()
            kb = InlineKeyboardBuilder()
            for n in cfg.get("spell_options", gid).split(","):
                kb.button(text=f"{n} balls", callback_data=f"solo:spell:{lob.id}:{n}")
            await cb.message.answer("🎯 Deliveries per bowler?", reply_markup=kb.as_markup())
            return await cb.answer()
        lob = await s.get(Lobby, int(parts[2]))
        if not lob or lob.group_id != gid or lob.host_id != uid:
            return await cb.answer("Only the host can do this.", show_alert=True)
        if parts[1] == "spell" and lob.status == "config_spell":
            lob.spell_size, lob.status = int(parts[3]), "config_spam"
            await s.commit()
            kb = InlineKeyboardBuilder()
            kb.button(text="Spam-Free ON", callback_data=f"solo:spam:{lob.id}:1")
            kb.button(text="Spam-Free OFF", callback_data=f"solo:spam:{lob.id}:0")
            await cb.message.edit_text("🛡 Spam-Free mode?", reply_markup=kb.as_markup())
        elif parts[1] == "spam" and lob.status == "config_spam":
            lob.spam_free, lob.status = parts[3] == "1", "open"
            await add_player(s, lob, uid, cb.from_user.full_name, cb.from_user.username)
            secs = cfg.geti("lobby_seconds", gid)
            await engine.set_timer(s, "lobby", lob.id, secs)
            await s.commit()
            await cb.message.delete_reply_markup()
            await send_event(cb.bot, gid, "lobby_open", gid, host=mention(uid, cb.from_user.full_name),
                             spell_size=lob.spell_size, spam="Yes ✅" if lob.spam_free else "No ❌",
                             lobby_minutes=f"{secs} seconds", min_players=cfg.geti("min_players", gid))
    await cb.answer()


async def command(message, cmd, args, target):
    bot, gid, u = message.bot, message.chat.id, message.from_user
    if cmd in ("cancel", "endmatch"):
        async with db.Session() as s:
            host = await s.scalar(select(Match.host_id).where(Match.group_id == gid, Match.status == "active")) or \
                await s.scalar(select(Lobby.host_id).where(Lobby.group_id == gid, Lobby.status.in_(OPEN)))
        if not host:
            return await message.reply("No Solo game is running.")
        if u.id != host and not await is_admin(bot, gid, u.id):
            return await message.reply("Only the host or a group admin can cancel.")
        await engine.force_stop(bot, gid, u.id)
        return await message.reply("🛑 Solo game cancelled.")
    if cmd == "score":
        async with db.Session() as s:
            m = await s.scalar(select(Match).where(Match.group_id == gid).order_by(Match.id.desc()))
            if not m:
                return await message.reply("No match yet.")
            if m.status == "finished":
                return await message.reply(m.summary)
            rows = (await s.scalars(select(MatchPlayer).where(MatchPlayer.match_id == m.id).order_by(MatchPlayer.order))).all()
            um = await engine._users(s, [p.tg_id for p in rows])
        return await message.reply("\n".join(
            f"{esc(um[p.tg_id].name)}: {p.runs} ({p.balls}) · {p.wickets}/{p.conceded}" for p in rows))
    async with db.Session() as s:
        lob = await s.scalar(select(Lobby).where(Lobby.group_id == gid, Lobby.status == "open"))
        if not lob:
            return await message.reply("No open Solo lobby. Send /start")
        boss = u.id == lob.host_id or await is_admin(bot, gid, u.id)
        if cmd == "joingame":
            why = await add_player(s, lob, u.id, u.full_name, u.username)
            await s.commit()
            return await message.reply(why or "✅ Joined!")
        if cmd == "leavegame":
            await s.execute(delete(LobbyPlayer).where(LobbyPlayer.lobby_id == lob.id, LobbyPlayer.tg_id == u.id))
            await s.commit()
            return await message.reply("📤 You left the lobby.")
        if not boss:
            return await message.reply("Only the host or a group admin can do this.")
        if cmd in ("add", "remove"):
            if not target:
                return await message.reply("Reply to the player, or give @username / user id.")
            if cmd == "add":
                why = await add_player(s, lob, target.tg_id, target.name, target.username)
            else:
                await s.execute(delete(LobbyPlayer).where(LobbyPlayer.lobby_id == lob.id, LobbyPlayer.tg_id == target.tg_id))
                why = None
            await s.commit()
            return await message.reply(why or "✅ Done.")
        if cmd == "extend":
            secs = min(int(args[0]) if args and args[0].isdigit() else 30, cfg.geti("extend_max", gid))
            await engine.set_timer(s, "lobby", lob.id, secs)
            await s.commit()
            return await message.reply(f"⏳ Lobby now closes in {secs} seconds.")
    if cmd == "forcestart":
        ok, why = await engine.start_match_from_lobby(bot, lob.id)
        if not ok:
            await message.reply(why)

