"""Solo match engine: rotation, delivery flow, timeouts, recovery.

Concurrency: one asyncio.Lock per match (lobbies use the negative id). Every handler
re-reads state inside the lock and re-validates phase/actor/delivery, so stale or
duplicate submissions can never change the current delivery. Deadlines live in the
active_timers table and are driven by a single ticker, so they survive restarts and
obsolete timers cannot fire (a valid submission just rewrites the row)."""
import asyncio
import logging
from collections import defaultdict
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from database import database as db
from database.models import (Achievement, ActiveTimer, AdminLog, Ban, Delivery, Lobby, LobbyPlayer,
                             Match, MatchPlayer, User, utcnow)
from . import commentary, progression, settings as cfg
from .media import send_event
from .scoring import build_scorecard, pick_awards
from .util import esc, mention

log = logging.getLogger(__name__)
BOT = {"username": ""}
_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
_inflight: set = set()


# ───────────────────────── helpers ─────────────────────────
async def set_timer(s, kind, ref, seconds, stage=0):
    t = await s.scalar(select(ActiveTimer).where(ActiveTimer.kind == kind, ActiveTimer.ref_id == ref))
    dl = utcnow() + timedelta(seconds=seconds)
    if t:
        t.deadline, t.stage = dl, stage
    else:
        s.add(ActiveTimer(kind=kind, ref_id=ref, deadline=dl, stage=stage))


async def clear_timer(s, kind, ref):
    await s.execute(delete(ActiveTimer).where(ActiveTimer.kind == kind, ActiveTimer.ref_id == ref))


async def _players(s, mid):
    return (await s.scalars(select(MatchPlayer).where(MatchPlayer.match_id == mid)
                            .order_by(MatchPlayer.order))).all()


async def _users(s, ids):
    rows = await s.scalars(select(User).where(User.tg_id.in_(list(ids))))
    return {u.tg_id: u for u in rows}


def _tag(um, uid):
    u = um.get(uid)
    return mention(uid, u.name if u else "Player")


async def is_banned(s, gid: int, uid: int) -> bool:
    return bool(await s.scalar(select(Ban.id).where(
        Ban.user_id == uid, Ban.scope == "solo", Ban.group_id.in_([gid, 0]), Ban.until > utcnow())))


async def add_ban(s, gid, uid, minutes, reason="", by=None):
    s.add(Ban(group_id=gid, user_id=uid, scope="solo", until=utcnow() + timedelta(minutes=minutes),
              reason=reason, created_by=by))


def next_batter(players, after_order):
    n = len(players)
    for i in range(1, n + 1):
        p = players[(after_order + i) % n]
        if not p.is_out:
            return p


def next_bowler(players, after_order, batter_id):
    n = len(players)
    for i in range(1, n + 1):  # i == n lets the same bowler start a fresh spell if he is the last one left
        p = players[(after_order + i) % n]
        if p.bowl_ok and p.tg_id != batter_id:
            return p


def bowl_prompt(m, um) -> str:
    return (f"🏏 <b>𝗬𝗢𝗨𝗥 𝗧𝗨𝗥𝗡 𝗧𝗢 𝗕𝗢𝗪𝗟!</b>\n──┈┄┄╌╌╌╌┄┄┈──\n"
            f"👤 Batter: {_tag(um, m.batter_id)}\n🔢 Send a number (1–6) to bowl.\n"
            f"🎯 Spell Ball: {m.spell_ball + 1}/{m.spell_size}")


async def _dm(bot: Bot, uid: int, text: str):
    try:
        await bot.send_message(uid, text)
    except (TelegramForbiddenError, TelegramAPIError) as e:
        log.info("DM to %s failed: %s", uid, e)


# ───────────────────────── lobby → match ─────────────────────────
async def start_match_from_lobby(bot: Bot, lid: int):
    async with _locks[-lid]:
        async with db.Session() as s:
            lob = await s.get(Lobby, lid)
            if not lob or lob.status != "open":
                return False, "Lobby is not open."
            gid = lob.group_id
            lps = (await s.scalars(select(LobbyPlayer).where(LobbyPlayer.lobby_id == lid)
                                   .order_by(LobbyPlayer.join_order))).all()
            need = max(2, cfg.geti("min_players", gid))
            if len(lps) < need:
                return False, f"Need at least {need} players."
            m = Match(group_id=gid, host_id=lob.host_id, spell_size=lob.spell_size, spam_free=lob.spam_free,
                      batter_id=lps[0].tg_id, bowler_id=lps[1].tg_id)
            s.add(m)
            try:
                await s.flush()
            except IntegrityError:
                await s.rollback()
                return False, "A match is already active in this group."
            for i, lp in enumerate(lps):
                s.add(MatchPlayer(match_id=m.id, tg_id=lp.tg_id, order=i))
            lob.status = "started"
            await clear_timer(s, "lobby", lid)
            await s.commit()
            players = await _players(s, m.id)
            um = await _users(s, [p.tg_id for p in players])
            await send_event(bot, gid, "match_start", gid, player_count=len(players),
                             batter=_tag(um, m.batter_id), bowler=_tag(um, m.bowler_id),
                             spell_size=m.spell_size, spam="Yes ✅" if m.spam_free else "No ❌")
            await send_event(bot, gid, "batting_intro", gid, batter=_tag(um, m.batter_id))
            await _start_delivery(bot, s, m, players, um)
    return True, ""


async def on_lobby_deadline(bot: Bot, lid: int):
    async with _locks[-lid]:
        async with db.Session() as s:
            t = await s.scalar(select(ActiveTimer).where(ActiveTimer.kind == "lobby", ActiveTimer.ref_id == lid))
            lob = await s.get(Lobby, lid)
            if not t or t.deadline > utcnow():
                return
            if not lob or lob.status not in ("open", "config_spell", "config_spam"):
                await clear_timer(s, "lobby", lid); await s.commit(); return
            gid, status = lob.group_id, lob.status
            count = len((await s.scalars(select(LobbyPlayer.id).where(LobbyPlayer.lobby_id == lid))).all())
            if status == "open" and count >= max(2, cfg.geti("min_players", gid)):
                pass  # start below, outside this session's transaction
            else:
                lob.status = "cancelled"
                await clear_timer(s, "lobby", lid)
                await s.commit()
                msg = ("❌ Solo lobby cancelled — not enough players." if status == "open"
                       else "❌ Solo setup timed out.")
                await _safe_send(bot, gid, msg)
                return
    ok, why = await start_match_from_lobby(bot, lid)
    if not ok:
        await _safe_send(bot, gid, f"❌ Could not start: {why}")


async def _safe_send(bot, chat_id, text):
    try:
        await bot.send_message(chat_id, text)
    except TelegramAPIError as e:
        log.warning("send to %s failed: %s", chat_id, e)


# ───────────────────────── delivery flow ─────────────────────────
async def _start_delivery(bot, s, m, players, um):
    m.phase, m.bowl_number = "bowl", None
    await set_timer(s, "match", m.id, cfg.geti("response_seconds", m.group_id), 0)
    await s.commit()
    kb = InlineKeyboardBuilder()
    kb.button(text="📩 Deliver Ball", url=f"https://t.me/{BOT['username']}?start=bowl_{m.id}")
    await send_event(bot, m.group_id, "delivery", m.group_id, kb.as_markup(),
                     bowler_tag=_tag(um, m.bowler_id), batter_tag=_tag(um, m.batter_id),
                     current_ball=m.spell_ball + 1, spell_size=m.spell_size)
    await _dm(bot, m.bowler_id, bowl_prompt(m, um))


async def handle_bowl(bot: Bot, uid: int, text: str):
    """Private-chat submission from the current bowler. -> (ok, reply_text)."""
    async with db.Session() as s:
        ids = (await s.scalars(select(Match.id).where(Match.status == "active", Match.bowler_id == uid,
                                                      Match.phase == "bowl").order_by(Match.id))).all()
    if not ids:
        return False, "⛔ You have no delivery to bowl right now."
    mid = ids[0]
    async with _locks[mid]:
        async with db.Session() as s:
            m = await s.get(Match, mid)
            if m.status != "active" or m.phase != "bowl" or m.bowler_id != uid:
                return False, "⛔ That delivery is no longer active."
            try:
                n = int(text.strip())
            except ValueError:
                return False, "⚠️ Send a number from 1 to 6."
            if not 1 <= n <= 6:
                return False, "⚠️ Send a number from 1 to 6."
            players = await _players(s, mid)
            me = next(p for p in players if p.tg_id == uid)
            if m.spam_free and me.last_num == n:
                return False, f"🛡 Spam-Free is ON — you can't bowl {n} twice in a row in a spell."
            m.bowl_number, me.last_num, m.phase = n, n, "bat"
            await set_timer(s, "match", mid, cfg.geti("response_seconds", m.group_id), 0)
            await s.commit()
            um = await _users(s, [p.tg_id for p in players])
            await send_event(bot, m.group_id, "ball_delivered", m.group_id,
                             current_ball=m.spell_ball + 1, spell_size=m.spell_size,
                             batter_tag=_tag(um, m.batter_id))
    return True, f"✅ <b>Ball Delivered:</b> {n}\nReturn to the group!"


async def handle_bat(bot: Bot, message):
    uid, gid = message.from_user.id, message.chat.id
    async with db.Session() as s:
        mid = await s.scalar(select(Match.id).where(Match.group_id == gid, Match.status == "active",
                                                    Match.batter_id == uid, Match.phase == "bat"))
    if not mid:
        return  # not the current batter / not awaiting a shot: ignore silently
    try:
        n = int(message.text.strip())
    except ValueError:
        return
    if not 1 <= n <= 6:
        await message.reply("⚠️ Send a number from 1 to 6.")
        return
    async with _locks[mid]:
        async with db.Session() as s:
            m = await s.get(Match, mid)
            if m.status != "active" or m.phase != "bat" or m.batter_id != uid or m.bowl_number is None:
                return
            players = await _players(s, mid)
            um = await _users(s, [p.tg_id for p in players])
            await _resolve(bot, s, m, players, um, n)


async def _grant_ach(s, m, uid, kind) -> bool:
    if await s.scalar(select(Achievement.id).where(Achievement.match_id == m.id, Achievement.tg_id == uid,
                                                   Achievement.kind == kind)):
        return False
    s.add(Achievement(match_id=m.id, tg_id=uid, kind=kind))
    return True


async def _resolve(bot, s, m, players, um, bat_num):
    by = {p.tg_id: p for p in players}
    bat, bow, bowl_num = by[m.batter_id], by[m.bowler_id], m.bowl_number
    m.delivery_no += 1
    m.spell_ball += 1
    bow.balls_bowled += 1
    bat.balls += 1
    wicket = bowl_num == bat_num
    events = []  # (unique kind, event key, uid)
    if wicket:
        runs = 0
        bat.is_out, bat.out_reason = True, "wicket"
        bow.wickets += 1
        bow.consec_w += 1
        if bow.consec_w == 3:
            bow.hat_tricks += 1
            bow.consec_w = 0
            events.append((f"hattrick{bow.hat_tricks}", "achv_hattrick", bow.tg_id))
        if bow.wickets in (3, 4, 5):
            events.append((f"w{bow.wickets}", f"achv_w{bow.wickets}", bow.tg_id))
    else:
        runs = bat_num
        before = bat.runs
        bat.runs += runs
        bow.conceded += runs
        bow.consec_w = 0
        bat.fours += int(runs == 4)
        bat.sixes += int(runs == 6)
        if before < 50 <= bat.runs: events.append(("fifty", "achv_fifty", bat.tg_id))
        if before < 100 <= bat.runs: events.append(("century", "achv_century", bat.tg_id))
    s.add(Delivery(match_id=m.id, delivery_no=m.delivery_no, bowler_id=bow.tg_id, batter_id=bat.tg_id,
                   bowl_num=bowl_num, bat_num=bat_num, runs=runs, is_wicket=wicket))
    m.bowl_number = None
    m.phase = "bowl"
    fresh = [e for e in events if await _grant_ach(s, m, e[2], e[0])]
    try:
        await s.commit()
    except IntegrityError:  # duplicate delivery processing
        await s.rollback()
        log.warning("duplicate delivery %s/%s ignored", m.id, m.delivery_no)
        return
    await send_event(bot, m.group_id, "out" if wicket else f"run_{bat_num}", m.group_id,
                     batter_tag=_tag(um, bat.tg_id), bowler_tag=_tag(um, bow.tg_id),
                     bat=bat_num, bowl=bowl_num, batter_runs=bat.runs, batter_balls=bat.balls,
                     commentary=await commentary.pick("out" if wicket else f"run_{bat_num}", m.group_id))
    for _, ev, uid in fresh:
        await send_event(bot, m.group_id, ev, m.group_id, player=_tag(um, uid))
    await advance(bot, s, m, players, um, batter_out=wicket, rotate_bowler=False)


async def advance(bot, s, m, players, um, *, batter_out: bool, rotate_bowler: bool):
    """Pick next batter/bowler as needed, announce changes and open the next delivery."""
    by = {p.tg_id: p for p in players}
    new_batter = new_bowler = False
    if batter_out:
        nb = next_batter(players, by[m.batter_id].order)
        if nb is None:
            return await finish(bot, s, m, players, um)
        m.batter_id, new_batter = nb.tg_id, True
    bw = by[m.bowler_id]
    if rotate_bowler or m.spell_ball >= m.spell_size or bw.tg_id == m.batter_id or not bw.bowl_ok:
        nbw = next_bowler(players, bw.order, m.batter_id)
        if nbw is None:
            return await finish(bot, s, m, players, um)
        bw.last_num = None
        new_bowler = nbw.tg_id != bw.tg_id
        m.bowler_id, m.spell_ball = nbw.tg_id, 0
        by[nbw.tg_id].last_num = None
    await s.commit()
    if new_batter:
        await send_event(bot, m.group_id, "new_batter", m.group_id, player=_tag(um, m.batter_id),
                         commentary=await commentary.pick("new_batter", m.group_id))
    if new_bowler:
        await send_event(bot, m.group_id, "new_bowler", m.group_id, player=_tag(um, m.bowler_id),
                         batter=_tag(um, m.batter_id), commentary=await commentary.pick("new_bowler", m.group_id))
    await _start_delivery(bot, s, m, players, um)


async def finish(bot, s, m, players, um):
    if m.status != "active":
        return
    m.status, m.ended_at = "finished", utcnow()
    await clear_timer(s, "match", m.id)
    winner, orange, purple, motm = pick_awards(players)
    m.orange_id = orange.tg_id if orange else None
    m.purple_id = purple.tg_id if purple else None
    m.motm_id = motm.tg_id
    names = {uid: u.name for uid, u in um.items()}
    card = build_scorecard(players, names, orange, purple, motm, m.delivery_no)
    m.summary = card
    await progression.apply_match_results(s, m, players, winner, orange, purple, motm)
    await s.commit()
    gid = m.group_id
    await send_event(bot, gid, "final_scorecard", gid, scorecard=card)
    if orange:
        await send_event(bot, gid, "award_orange", gid, player=_tag(um, orange.tg_id), runs=orange.runs)
    if purple:
        await send_event(bot, gid, "award_purple", gid, player=_tag(um, purple.tg_id), wickets=purple.wickets)
    await send_event(bot, gid, "award_motm", gid, player=_tag(um, motm.tg_id), runs=motm.runs, wickets=motm.wickets)


# ───────────────────────── timeouts ─────────────────────────
async def on_match_deadline(bot: Bot, mid: int):
    async with _locks[mid]:
        async with db.Session() as s:
            t = await s.scalar(select(ActiveTimer).where(ActiveTimer.kind == "match", ActiveTimer.ref_id == mid))
            m = await s.get(Match, mid)
            if not t or t.deadline > utcnow():
                return
            if not m or m.status != "active":
                await clear_timer(s, "match", mid); await s.commit(); return
            gid = m.group_id
            resp, warn = cfg.geti("response_seconds", gid), cfg.geti("warn_seconds", gid)
            players = await _players(s, mid)
            um = await _users(s, [p.tg_id for p in players])
            role = "bowler" if m.phase == "bowl" else "batter"
            actor = m.bowler_id if role == "bowler" else m.batter_id
            pen, ban_min = cfg.geti("timeout_penalty", gid), cfg.geti("ban_minutes", gid)
            vars_ = dict(player=_tag(um, actor), penalty=pen, ban_minutes=ban_min)
            stage = t.stage
            if stage in (0, 2):
                t.stage = stage + 1
                t.deadline = utcnow() + timedelta(seconds=warn)
                await s.commit()
                key = "warn_1" if stage == 0 else "warn_final"
                if role == "bowler":
                    from .media import pick
                    _, tpl = await pick(key, gid)
                    from .util import render
                    await _dm(bot, actor, render(tpl, vars_))
                else:
                    await send_event(bot, gid, key, gid, **vars_)
                return
            if stage == 1:
                t.stage, t.deadline = 2, utcnow() + timedelta(seconds=resp)
                await s.commit()
                return
            # stage 3 → timeout elimination (applied exactly once: state is re-read under the lock)
            by = {p.tg_id: p for p in players}
            mp = by[actor]
            mp.timeouts += 1
            await add_ban(s, gid, actor, ban_min, "timeout")
            if role == "batter":
                mp.runs -= pen
                mp.is_out, mp.out_reason = True, "timeout"
                m.bowl_number = None
                line = "🏁 Match elimination confirmed."
            else:
                mp.bowl_ok = False
                policy = cfg.get("bowler_penalty_policy", gid)
                if policy == "ledger": mp.penalty += pen
                elif policy == "conceded": mp.conceded += pen
                line = "🚫 Removed from bowling for the rest of this match."
            await s.commit()
            await send_event(bot, gid, "timeout", gid, result_line=line, **vars_)
            await advance(bot, s, m, players, um, batter_out=(role == "batter"), rotate_bowler=(role == "bowler"))


async def drop_player(bot: Bot, gid: int, uid: int):
    """Player left/was removed from the group."""
    async with db.Session() as s:
        lid = await s.scalar(select(Lobby.id).where(Lobby.group_id == gid, Lobby.status == "open"))
        if lid:
            await s.execute(delete(LobbyPlayer).where(LobbyPlayer.lobby_id == lid, LobbyPlayer.tg_id == uid))
            await s.commit()
        mid = await s.scalar(select(Match.id).where(Match.group_id == gid, Match.status == "active"))
    if not mid:
        return
    async with _locks[mid]:
        async with db.Session() as s:
            m = await s.get(Match, mid)
            if m.status != "active":
                return
            players = await _players(s, mid)
            mp = next((p for p in players if p.tg_id == uid), None)
            if not mp or (mp.is_out and not mp.bowl_ok):
                return
            was_batter, was_bowler = m.batter_id == uid, m.bowler_id == uid
            mp.is_out = True
            mp.out_reason = mp.out_reason or "left"
            mp.bowl_ok = False
            await s.commit()
            if was_batter or was_bowler:
                um = await _users(s, [p.tg_id for p in players])
                m.bowl_number = None
                await _safe_send(bot, gid, "🚪 A player left the group — they are removed from the match.")
                await advance(bot, s, m, players, um, batter_out=was_batter, rotate_bowler=was_bowler)


async def force_stop(bot: Bot, gid: int, by: int | None = None) -> bool:
    stopped = False
    async with db.Session() as s:
        for lob in (await s.scalars(select(Lobby).where(Lobby.group_id == gid, Lobby.status.in_(
                ("config_spell", "config_spam", "open"))))).all():
            lob.status = "cancelled"; await clear_timer(s, "lobby", lob.id); stopped = True
        for m in (await s.scalars(select(Match).where(Match.group_id == gid, Match.status == "active"))).all():
            async with _locks[m.id]:
                m.status, m.ended_at = "cancelled", utcnow(); await clear_timer(s, "match", m.id); stopped = True
        if stopped and by:
            s.add(AdminLog(admin_id=by, action="force_stop", detail=str(gid)))
        await s.commit()
    return stopped


# ───────────────────────── background loops ─────────────────────────
async def recover(bot: Bot):
    """After a restart: give every active match a fair 15s grace, re-prompt the bowler."""
    async with db.Session() as s:
        ms = (await s.scalars(select(Match).where(Match.status == "active"))).all()
        for m in ms:
            t = await s.scalar(select(ActiveTimer).where(ActiveTimer.kind == "match", ActiveTimer.ref_id == m.id))
            floor = utcnow() + timedelta(seconds=15)
            if t and t.deadline < floor:
                t.deadline = floor
            elif not t:
                await set_timer(s, "match", m.id, 30, 0)
        await s.commit()
        for m in ms:
            players = await _players(s, m.id)
            um = await _users(s, [p.tg_id for p in players])
            await _safe_send(bot, m.group_id, "♻️ OMNI CRICKET restarted — your match continues!")
            if m.phase == "bowl":
                await _dm(bot, m.bowler_id, bowl_prompt(m, um))


async def cleanup():
    async with db.Session() as s:
        await s.execute(delete(Ban).where(Ban.until < utcnow() - timedelta(days=7)))
        days = cfg.geti("log_retention_days")
        await s.execute(delete(AdminLog).where(AdminLog.created_at < utcnow() - timedelta(days=days)))
        await s.commit()


async def _run(bot, kind, ref):
    try:
        if kind == "match":
            await on_match_deadline(bot, ref)
        elif kind == "lobby":
            await on_lobby_deadline(bot, ref)
        else:  # Team Mode: tlobby / tidle / tmatch
            from . import team_engine, team_flow
            if kind == "tauc":
                from . import auction
                await auction.on_timer(bot, ref)
            else:
                await {"tlobby": team_flow.on_lobby_deadline, "tidle": team_flow.on_idle,
                       "tmatch": team_engine.on_response_deadline}[kind](bot, ref)
    except Exception:
        log.exception("deadline handler failed (%s %s)", kind, ref)
    finally:
        _inflight.discard((kind, ref))


async def ticker(bot: Bot):
    n = 0
    while True:
        try:
            async with db.Session() as s:
                due = (await s.execute(select(ActiveTimer.kind, ActiveTimer.ref_id)
                                       .where(ActiveTimer.deadline <= utcnow()))).all()
            for kind, ref in due:
                if (kind, ref) not in _inflight:
                    _inflight.add((kind, ref))
                    asyncio.create_task(_run(bot, kind, ref))
            n += 1
            if n % 3600 == 0:
                await cleanup()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("ticker error")
        await asyncio.sleep(1)
