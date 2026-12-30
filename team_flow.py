"""Team Mode setup: host, lobby, captains, toss, overs, lineup, cancel."""
import random

from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import delete, select

from database import database as db
from database.models import ActiveTimer, Lobby, Match, utcnow
from database.team_models import TInnings, TeamMatch, TeamPlayer
from . import commentary, progression, settings as cfg, team_engine as te
from .engine import _safe_send, clear_timer, is_banned, set_timer
from .media import EVENTS, send_event
from .util import OWNERS, mention, render

COMMANDS = {"create_lobby", "join_x", "join_y", "leave_team", "rejointeams", "close_teams", "cap_selection",
            "set_captain", "add_player", "remove_player", "overs", "batting", "bowler", "members", "xi"}


def kb(*buttons, width=2):
    k = InlineKeyboardBuilder()
    for text, data in buttons:
        k.button(text=text, callback_data=data)
    k.adjust(width)
    return k.as_markup()


async def active_match(s, gid):
    return await s.scalar(select(TeamMatch).where(TeamMatch.group_id == gid, TeamMatch.status.not_in(te.ENDED)))


async def solo_busy(s, gid):
    return bool(await s.scalar(select(Match.id).where(Match.group_id == gid, Match.status == "active"))
                or await s.scalar(select(Lobby.id).where(Lobby.group_id == gid,
                                                         Lobby.status.in_(("config_spell", "config_spam", "open")))))


async def lobby_text(s, m):
    ps = await te.players(s, m.id)
    um = await te.umap(s, m, ps)
    return dict(x_count=sum(p.team == "X" for p in ps), y_count=sum(p.team == "Y" for p in ps), max_players=m.max_team,
                host=te.tag(um, m.host_id),
                reg_line="⏳ Registration is open." if m.status == "lobby" else "🔒 Registration is closed.")


async def refresh_lobby(bot, s, m):
    if not m.lobby_msg_id:
        return
    try:
        await bot.edit_message_text(render(EVENTS["team_lobby"], await lobby_text(s, m)),
                                    chat_id=m.group_id, message_id=m.lobby_msg_id)
    except Exception:
        pass  # unchanged or deleted message


async def renumber(s, mid):
    await s.flush()
    count = {"X": 0, "Y": 0}
    for p in await te.players(s, mid):
        count[p.team] += 1
        p.pos = count[p.team]


async def join(bot, s, m, uid, name, username, team):
    if m.status != "lobby":
        return "Registration is closed."
    if await is_banned(s, m.group_id, uid):
        return "🔐 This player is locked for now."
    await progression.upsert_user(s, uid, name, username)
    ps = await te.players(s, m.id)
    old = next((p for p in ps if p.tg_id == uid), None)
    if old:
        return f"Already registered in {te.label(m, old.team)}."
    mine = [p.pos for p in ps if p.team == team]
    if len(mine) >= m.max_team:
        return "That team is full."
    s.add(TeamPlayer(match_id=m.id, tg_id=uid, team=team, pos=max(mine, default=0) + 1))
    await s.commit()
    await refresh_lobby(bot, s, m)


async def close_registration(bot, s, m):
    if m.status != "lobby":
        return False
    m.status = "reg_closed"
    await clear_timer(s, "tlobby", m.id)
    await te.idle(s, m)
    await s.commit()
    await refresh_lobby(bot, s, m)
    await bot.send_message(m.group_id, "⏳ <b>Registration closed.</b> Host: reopen or confirm the teams.",
                           reply_markup=kb(("🔄 REOPEN", f"tm:reopen:{m.id}"), ("✅ CONFIRM", f"tm:confirm:{m.id}")))
    return True


async def reopen(bot, s, m):
    if m.status != "reg_closed":
        return "Registration can't be reopened now."
    m.status = "lobby"
    await set_timer(s, "tlobby", m.id, cfg.geti("team_reopen_seconds", m.group_id))
    await clear_timer(s, "tidle", m.id)
    await s.commit()
    await refresh_lobby(bot, s, m)
    await _safe_send(bot, m.group_id, "🔄 Registration reopened! /join_X or /join_Y")


async def captain_panel(bot, s, m):
    um = await te.umap(s, m, await te.players(s, m.id))
    await send_event(bot, m.group_id, "team_captain", m.group_id,
                     kb(("👑 TEAM X CAPTAIN", f"tm:cap:{m.id}:X"), ("👑 TEAM Y CAPTAIN", f"tm:cap:{m.id}:Y"), width=1),
                     cap_x=te.tag(um, m.cap_x), cap_y=te.tag(um, m.cap_y))


async def confirm_teams(bot, s, m):
    if m.status not in ("lobby", "reg_closed"):
        return "Teams can't be confirmed now."
    ps = await te.players(s, m.id)
    need = max(2, cfg.geti("team_min_players", m.group_id))
    if any(sum(p.team == t for p in ps) < need for t in "XY"):
        return f"Each team needs at least {need} players."
    m.status = "captains"
    await clear_timer(s, "tlobby", m.id)
    await te.idle(s, m)
    await renumber(s, m.id)
    await s.commit()
    ps = await te.players(s, m.id)
    um = await te.umap(s, m, ps)
    for t in "XY":
        await send_event(bot, m.group_id, f"team_{t.lower()}_intro", m.group_id,
                         count=sum(p.team == t for p in ps), roster=te.roster(ps, t, um))
    await captain_panel(bot, s, m)


async def set_captain(bot, s, m, team, uid):
    p = await s.scalar(select(TeamPlayer).where(TeamPlayer.match_id == m.id, TeamPlayer.tg_id == uid))
    if not p or not p.active or p.team != team:
        return "That player isn't in that team."
    if team == "X":
        m.cap_x = uid
    else:
        m.cap_y = uid
    await te.idle(s, m) if m.status != "active" else None
    await s.commit()
    um = await te.umap(s, m, await te.players(s, m.id))
    await _safe_send(bot, m.group_id, f"👑 {te.tag(um, uid)} is now captain of {te.label(m, team)}!")
    if m.status == "captains" and m.cap_x and m.cap_y:
        await begin_toss(bot, s, m)


async def begin_toss(bot, s, m):
    if m.fixture_id:
        from database.tour_models import TTeam
        a, b = await s.get(TTeam, m.tour_team_x), await s.get(TTeam, m.tour_team_y)
        m.name_x, m.name_y = a.name, b.name
    m.status = "toss"
    await te.idle(s, m)
    await s.commit()
    um = await te.umap(s, m, await te.players(s, m.id))
    await send_event(bot, m.group_id, "team_toss", m.group_id,
                     kb(("🪙 HEADS", f"tm:toss:{m.id}:H"), ("🪙 TAILS", f"tm:toss:{m.id}:T")),
                     cap_x=te.tag(um, m.cap_x), cap_y=te.tag(um, m.cap_y))


async def do_toss(bot, s, m, uid, call):
    if m.status != "toss":
        return "The toss is already done."
    side = "X" if uid in te.leaders(m, "X") else "Y" if uid in te.leaders(m, "Y") else None
    if not side and not (m.fixture_id and uid == m.host_id):
        return "Only the captains can call the toss."
    side = side or "X"
    result = random.choice("HT")
    m.toss_winner = side if call == result else te.other(side)
    m.status = "decision"
    await te.idle(s, m)
    await s.commit()
    um = await te.umap(s, m, await te.players(s, m.id))
    await send_event(bot, m.group_id, "team_toss_winner", m.group_id,
                     kb(("🏏 BAT", f"tm:dec:{m.id}:bat"), ("⚾ BOWL", f"tm:dec:{m.id}:bowl")),
                     result="HEADS" if result == "H" else "TAILS", winner=te.label(m, m.toss_winner),
                     loser=te.label(m, te.other(m.toss_winner)), captain=te.tag(um, te.cap_of(m, m.toss_winner)))


async def start_innings(bot, s, m, bat_first=None):
    inn = await te.innings(s, m.id)
    m.step = "openers"
    ps = await te.players(s, m.id)
    await te.prompt_openers(bot, s, m, inn, ps, await te.umap(s, m, ps))


async def decide(bot, s, m, uid, decision):
    if m.status != "decision":
        return "Already decided."
    if uid not in te.leaders(m, m.toss_winner) and uid != m.host_id:
        return "Only the toss-winning captain can decide."
    bat = m.toss_winner if decision == "bat" else te.other(m.toss_winner)
    m.status = "setup"
    m.step = "spam" if m.fixture_id else "overs"
    s.add(TInnings(match_id=m.id, no=1, bat_team=bat, bowl_team=te.other(bat)))
    await te.idle(s, m)
    await s.commit()
    await send_event(bot, m.group_id, "team_decision", m.group_id, winner=te.label(m, m.toss_winner),
                     decision=decision.upper(), bat_team=te.label(m, bat), bowl_team=te.label(m, te.other(bat)))
    if m.fixture_id:
        return await start_innings(bot, s, m)
    options = [o.strip() for o in cfg.get("team_over_options", m.group_id).split(",") if o.strip().isdigit()]
    await bot.send_message(m.group_id, "⚙️ Host, choose overs (or <code>/overs N</code>)",
                           reply_markup=kb(*[(f"{o} overs", f"tm:overs:{m.id}:{o}") for o in options], width=3))


async def set_overs(bot, s, m, n):
    if m.status != "setup" or m.step != "overs":
        return "Overs can't be changed now."
    if not 1 <= n <= cfg.geti("team_max_overs", m.group_id):
        return "Invalid number of overs."
    m.overs = n
    await te.idle(s, m)
    await _safe_send(bot, m.group_id, f"🎯 Overs set to <b>{n}</b>.")
    if cfg.getb("team_spam_ask", m.group_id):
        m.step = "spam"
        await s.commit()
        await bot.send_message(m.group_id, "🛡 Enable Spam-Free?",
                               reply_markup=kb(("YES", f"tm:spam:{m.id}:1"), ("NO", f"tm:spam:{m.id}:0")))
    else:
        m.spam_free = cfg.getb("team_spam_default", m.group_id)
        await start_innings(bot, s, m)


async def set_spam(bot, s, m, value):
    if m.status != "setup" or m.step != "spam":
        return "Already chosen."
    m.spam_free = value
    await start_innings(bot, s, m)


async def openers(bot, s, m, uid, host, args):
    inn = await te.innings(s, m.id)
    if m.status not in ("setup", "active") or not inn or inn.phase != "openers":
        return "Openers aren't being selected now."
    if uid not in te.leaders(m, inn.bat_team) and not host:
        return "Only the batting captain can do this."
    if args and args[0].lower() == "reset":
        inn.striker_id = inn.non_striker_id = None
        await s.commit()
        return "Selection cleared."
    if not args or not all(a.isdigit() for a in args):
        return "Use: /batting X Y"
    ps = await te.players(s, m.id)
    mine = {p.pos: p for p in ps if p.team == inn.bat_team}
    for a in args:
        p = mine.get(int(a))
        if not p or not p.active or p.is_out or p.tg_id == inn.striker_id:
            return f"Player #{a} can't be selected."
        if inn.striker_id is None:
            inn.striker_id = p.tg_id
        elif inn.non_striker_id is None:
            inn.non_striker_id = p.tg_id
        else:
            return "Both openers are already selected."
    await te.idle(s, m)
    await s.commit()
    um = await te.umap(s, m, ps)
    if inn.non_striker_id is None:
        return "✅ Striker set. Now send /batting for the non-striker."
    await send_event(bot, m.group_id, "team_openers", m.group_id, striker=te.tag(um, inn.striker_id),
                     non_striker=te.tag(um, inn.non_striker_id))
    await send_event(bot, m.group_id, "team_bowling_intro", m.group_id, team=te.label(m, inn.bowl_team),
                     captain=te.tag(um, te.cap_of(m, inn.bowl_team)))
    await te.prompt_bowler(bot, s, m, inn, ps, um)


async def bowler(bot, s, m, uid, host, num):
    inn = await te.innings(s, m.id)
    if m.status not in ("setup", "active") or not inn or inn.phase != "bowler":
        return "A bowler isn't being selected now."
    if uid not in te.leaders(m, inn.bowl_team) and not host:
        return "Only the bowling captain can do this."
    ps = await te.players(s, m.id)
    p = next((p for p in te.eligible(m, inn, ps) if p.pos == num), None)
    if not p:
        return "That player can't bowl now. Use a number from the eligible list."
    first_ball, first_ever = inn.balls == 0, m.status == "setup"
    inn.bowler_id, p.last_num = p.tg_id, None
    if inn.balls % 6 == 0:
        inn.over_multi = False
    if first_ever:
        m.status, m.step = "active", ""
    await s.commit()
    gid, um = m.group_id, await te.umap(s, m, ps)
    striker, partner, who = te.tag(um, inn.striker_id), te.tag(um, inn.non_striker_id), te.tag(um, p.tg_id)
    if first_ball:
        await send_event(bot, gid, "team_opening_bowler", gid, bowler=who, striker=striker)
        if first_ever:
            await send_event(bot, gid, "team_match_begin", gid, overs=m.overs, striker=striker, non_striker=partner, bowler=who)
        else:
            await send_event(bot, gid, "team_chase", gid, bat_team=te.label(m, inn.bat_team), target=inn.target,
                             balls=m.overs * 6, striker=striker, non_striker=partner, bowler=who)
    else:
        await send_event(bot, gid, "team_new_bowler", gid, player=who, striker=striker,
                         commentary=await commentary.pick("new_bowler", gid))
    await te.start_delivery(bot, s, m, inn, um)


async def cancel(bot, s, m, why):
    """Caller holds the match lock."""
    m.status, m.ended_at = "cancelled", utcnow()
    for kind in ("tlobby", "tidle", "tmatch"):
        await clear_timer(s, kind, m.id)
    if m.fixture_id:
        from database.tour_models import TFixture
        fx = await s.get(TFixture, m.fixture_id)
        if fx and fx.status == "live":
            fx.status, fx.match_id = "scheduled", None
    await s.commit()
    await _safe_send(bot, m.group_id, why)


async def cancel_id(bot, mid, why):
    async with te.L(mid):
        async with db.Session() as s:
            m = await s.get(TeamMatch, mid)
            if m and m.status not in te.ENDED:
                await cancel(bot, s, m, why)


async def _due(s, kind, ref):
    t = await s.scalar(select(ActiveTimer).where(ActiveTimer.kind == kind, ActiveTimer.ref_id == ref))
    return t and t.deadline <= utcnow()


async def on_lobby_deadline(bot, mid):
    async with te.L(mid):
        async with db.Session() as s:
            if await _due(s, "tlobby", mid):
                m = await s.get(TeamMatch, mid)
                if not m or not await close_registration(bot, s, m):
                    await clear_timer(s, "tlobby", mid)
                    await s.commit()


async def on_idle(bot, mid):
    async with te.L(mid):
        async with db.Session() as s:
            if await _due(s, "tidle", mid):
                m = await s.get(TeamMatch, mid)
                if m and m.status not in te.ENDED:
                    await cancel(bot, s, m, "⌛ Team match cancelled — nobody acted for a long time.")
                else:
                    await clear_timer(s, "tidle", mid)
                    await s.commit()


async def remove(bot, s, m, uid):
    """Caller holds the match lock."""
    ps = await te.players(s, m.id)
    p = next((p for p in ps if p.tg_id == uid and p.active), None)
    if not p:
        return "That player isn't in the match."
    cleared = "X" if m.cap_x == uid else "Y" if m.cap_y == uid else None
    if cleared == "X":
        m.cap_x = None
    elif cleared == "Y":
        m.cap_y = None
    if cleared:
        await _safe_send(bot, m.group_id, f"👑 The captain left. Host: reply to a player with /set_captain {cleared}")
    if m.status not in ("setup", "active"):
        await s.delete(p)
        await renumber(s, m.id)
        if cleared and m.status in ("toss", "decision"):
            m.status = "captains"
        await s.commit()
        await refresh_lobby(bot, s, m)
        return
    p.active = p.bowl_ok = False
    inn = await te.innings(s, m.id)
    await s.commit()
    if not inn or inn.status != "active":
        return
    um = await te.umap(s, m, ps)
    at_crease = uid in (inn.striker_id, inn.non_striker_id)
    if inn.phase == "openers":
        if inn.striker_id == uid:
            inn.striker_id = None
        if inn.non_striker_id == uid:
            inn.non_striker_id = None
        await s.commit()
    elif p.team == inn.bat_team and at_crease:
        was_live = inn.phase in ("bowl", "bat")
        inn.bowl_number = None
        if await te.eliminate(bot, s, m, inn, ps, um, uid, "left") and was_live:
            await te.start_delivery(bot, s, m, inn, um)
    elif uid == inn.bowler_id and inn.phase in ("bowl", "bat"):
        inn.over_multi = inn.balls % 6 > 0
        await te.prompt_bowler(bot, s, m, inn, ps, um)


async def drop(bot, gid, uid):
    async with db.Session() as s:
        m = await active_match(s, gid)
    if m and m.status != "xi":
        async with te.L(m.id):
            async with db.Session() as s:
                m = await s.get(TeamMatch, m.id)
                if m.status not in te.ENDED:
                    await remove(bot, s, m, uid)


async def selected(cb):
    """'Team Mode' button."""
    gid = cb.message.chat.id
    async with db.Session() as s:
        if await active_match(s, gid) or await solo_busy(s, gid):
            return await cb.answer("A game is already running here.", show_alert=True)
    await send_event(cb.bot, gid, "team_intro", gid, kb(("👑 I WILL BE THE HOST", "tm:host")))
    await cb.answer()


async def callback(cb):
    bot, gid, uid, parts = cb.bot, cb.message.chat.id, cb.from_user.id, cb.data.split(":")
    if parts[1] == "host":
        async with db.Session() as s:
            if await active_match(s, gid) or await solo_busy(s, gid):
                return await cb.answer("A game is already running here.", show_alert=True)
            await progression.upsert_user(s, uid, cb.from_user.full_name, cb.from_user.username)
            m = TeamMatch(group_id=gid, host_id=uid, max_team=cfg.geti("team_max_players", gid))
            s.add(m)
            await s.flush()
            await te.idle(s, m)
            await s.commit()
        await send_event(bot, gid, "team_host_set", gid, host=mention(uid, cb.from_user.full_name))
        return await cb.answer("You are the host! Use /create_lobby")
    act, mid, value = parts[1], int(parts[2]), parts[3] if len(parts) > 3 else ""
    async with te.L(mid):
        async with db.Session() as s:
            m = await s.get(TeamMatch, mid)
            if not m or m.group_id != gid or m.status in te.ENDED:
                return await cb.answer("This match is no longer active.", show_alert=True)
            host = uid == m.host_id or uid in OWNERS
            if act in ("reopen", "confirm", "overs", "spam") and not host:
                err = "Only the host can do this."
            elif act == "reopen":
                err = await reopen(bot, s, m)
            elif act == "confirm":
                err = await confirm_teams(bot, s, m)
            elif act == "cap":
                if m.status != "captains" or te.cap_of(m, value) or uid in (m.cap_x, m.cap_y):
                    err = "You can't take that captaincy."
                else:
                    err = await set_captain(bot, s, m, value, uid)
            elif act == "toss":
                err = await do_toss(bot, s, m, uid, value)
            elif act == "dec":
                err = await decide(bot, s, m, uid, value)
            elif act == "overs":
                err = await set_overs(bot, s, m, int(value))
            elif act == "spam":
                err = await set_spam(bot, s, m, value == "1")
            else:
                err = "Unknown action."
    await cb.answer(err, show_alert=bool(err))


async def command(message, cmd, args, find_user):
    bot, gid, u = message.bot, message.chat.id, message.from_user
    if cmd == "xi":
        from .tournament import submit_xi
        why = await submit_xi(bot, gid, u.id, args)
        return why and await message.reply(why)
    async with db.Session() as s:
        m = await active_match(s, gid)
    if not m:
        return await message.reply("No Team match here. /start → Team Mode.")
    async with te.L(m.id):
        async with db.Session() as s:
            m = await s.get(TeamMatch, m.id)
            if m.status in te.ENDED:
                return
            host = u.id == m.host_id or u.id in OWNERS
            side = next((a.upper() for a in args if a.upper() in ("X", "Y")), None)
            err = None
            if cmd == "members":
                ps = await te.players(s, m.id)
                um = await te.umap(s, m, ps)
                err = "\n\n".join(f"<b>{te.label(m, t)}</b>\n{te.roster(ps, t, um)}" for t in "XY")
            elif cmd == "score":
                ps = await te.players(s, m.id)
                um = await te.umap(s, m, ps)
                inn = await te.innings(s, m.id)
                err = await te.scorecard(s, m, ps, um) + (f"\nThis over: {inn.recent}" if inn and inn.recent else "")
            elif cmd in ("endmatch", "cancel"):
                admin = host or (await bot.get_chat_member(gid, u.id)).status in ("creator", "administrator")
                if not admin:
                    err = "Only the host or an admin can end the match."
                else:
                    await cancel(bot, s, m, "🛑 Team match ended. No stats were saved.")
            elif cmd in ("join_x", "join_y"):
                err = await join(bot, s, m, u.id, u.full_name, u.username, cmd[-1].upper()) or "✅ Joined!"
            elif cmd == "leave_team":
                err = await remove(bot, s, m, u.id) or "📤 You left."
            elif cmd == "batting":
                err = await openers(bot, s, m, u.id, host, args)
            elif cmd == "bowler":
                err = (await bowler(bot, s, m, u.id, host, int(args[0]))
                       if args and args[0].isdigit() else "Use: /bowler X")
            elif not host:
                err = "Only the host can do this."
            elif cmd == "create_lobby":
                if m.status != "host":
                    err = "The lobby already exists."
                else:
                    m.status = "lobby"
                    await set_timer(s, "tlobby", m.id, cfg.geti("team_lobby_seconds", gid))
                    await clear_timer(s, "tidle", m.id)
                    await s.commit()
                    sent = await send_event(bot, gid, "team_lobby", gid, **await lobby_text(s, m))
                    if sent:
                        m.lobby_msg_id = sent.message_id
                        await s.commit()
            elif cmd == "rejointeams":
                err = await reopen(bot, s, m)
            elif cmd == "close_teams":
                err = None if await close_registration(bot, s, m) else "Registration isn't open."
            elif cmd == "cap_selection":
                if m.status == "captains":
                    await captain_panel(bot, s, m)
                else:
                    err = await confirm_teams(bot, s, m)
            elif cmd in ("set_captain", "add_player", "remove_player"):
                token = next((a for a in args if a.startswith("@") or (a.isdigit() and len(a) > 4)), None)
                who = await find_user(s, message, token)
                if not who or (cmd != "remove_player" and not side):
                    err = f"Reply to the player: /{cmd}" + ("" if cmd == "remove_player" else " X or Y")
                elif cmd == "set_captain":
                    err = await set_captain(bot, s, m, side, who.tg_id)
                elif cmd == "add_player":
                    err = await join(bot, s, m, who.tg_id, who.name, who.username, side) or "✅ Added."
                else:
                    err = await remove(bot, s, m, who.tg_id) or "🗑 Removed."
            elif cmd == "overs":
                err = await set_overs(bot, s, m, int(args[0])) if args and args[0].isdigit() else "Use: /overs N"
    if err:
        await message.reply(err)
