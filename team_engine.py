"""Team Mode gameplay: deliveries, overs, innings, result, timeouts. One lock per match."""
import asyncio
import math
from collections import defaultdict
from datetime import timedelta

from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select

from database import database as db
from database.models import ActiveTimer, Career, utcnow
from database.team_models import TInnings, TeamMatch, TeamPlayer
from . import commentary, settings as cfg
from .engine import BOT, _dm, _safe_send, add_ban, clear_timer, set_timer, _tag as tag, _users
from .media import send_event
from .util import esc

_locks = defaultdict(asyncio.Lock)
ENDED = ("finished", "cancelled")


def L(mid):
    return _locks[mid]


def other(t):
    return "Y" if t == "X" else "X"


def label(m, t):
    return esc(m.name_x if t == "X" else m.name_y)


def leaders(m, t):
    return {u for u in ((m.cap_x, m.vc_x) if t == "X" else (m.cap_y, m.vc_y)) if u}


def cap_of(m, t):
    return m.cap_x if t == "X" else m.cap_y


def overs(balls):
    return f"{balls // 6}.{balls % 6}"


async def players(s, mid):
    return (await s.scalars(select(TeamPlayer).where(TeamPlayer.match_id == mid)
                            .order_by(TeamPlayer.team, TeamPlayer.pos))).all()


async def innings(s, mid):
    return await s.scalar(select(TInnings).where(TInnings.match_id == mid).order_by(TInnings.no.desc()))


async def umap(s, m, ps):
    return await _users(s, [i for i in [p.tg_id for p in ps] + [m.host_id, m.cap_x, m.cap_y] if i])


def nm(um, i):
    return esc(um[i].name) if i in um else "Player"


def roster(ps, t, um):
    return "\n".join(f"<code>{p.pos}</code>. {nm(um, p.tg_id)}" for p in ps if p.team == t and p.active) or "—"


def next_batter(ps, team, exclude):
    return next((p for p in ps if p.team == team and p.active and not p.is_out and p.tg_id not in exclude), None)


def max_bowler_balls(m, n):
    lim = cfg.geti("team_max_bowler_overs", m.group_id)
    if lim <= 0:
        lim = max(math.ceil(m.overs / 5), math.ceil(m.overs / max(1, n)))
    return lim * 6


def eligible(m, inn, ps):
    team = [p for p in ps if p.team == inn.bowl_team and p.active]
    cap = max_bowler_balls(m, len(team))
    return [p for p in team if p.bowl_ok and p.tg_id != inn.last_over_bowler_id and p.bowl_balls < cap]


async def idle(s, m):
    await set_timer(s, "tidle", m.id, cfg.geti("team_idle_minutes", m.group_id) * 60)


_idle = idle


def bowl_prompt(inn, um):
    return (f"🏏 <b>YOUR TURN TO BOWL!</b>\n👤 Striker: {tag(um, inn.striker_id)}\n"
            f"🔢 Send a number (1–6) to bowl.\n🎯 Over {inn.balls // 6}.{inn.balls % 6 + 1}")


async def start_delivery(bot, s, m, inn, um):
    inn.phase, inn.bowl_number = "bowl", None
    await set_timer(s, "tmatch", m.id, cfg.geti("response_seconds", m.group_id), 0)
    await clear_timer(s, "tidle", m.id)
    await s.commit()
    kb = InlineKeyboardBuilder()
    kb.button(text="📩 Deliver Ball", url=f"https://t.me/{BOT['username']}?start=tbowl_{m.id}")
    await send_event(bot, m.group_id, "team_delivery", m.group_id, kb.as_markup(), bowler_tag=tag(um, inn.bowler_id),
                     striker_tag=tag(um, inn.striker_id), over_ball=f"{inn.balls // 6}.{inn.balls % 6 + 1}")
    await _dm(bot, inn.bowler_id, bowl_prompt(inn, um))


async def pending(s, uid):
    return (await s.execute(select(TInnings, TeamMatch).join(TeamMatch, TeamMatch.id == TInnings.match_id).where(
        TeamMatch.status == "active", TInnings.status == "active", TInnings.phase == "bowl",
        TInnings.bowler_id == uid).order_by(TInnings.id))).first()


async def handle_bowl(bot, uid, text):
    """Returns the reply text, or None when the user has no Team delivery pending."""
    async with db.Session() as s:
        row = await pending(s, uid)
    if not row:
        return None
    mid = row[1].id
    async with L(mid):
        async with db.Session() as s:
            m, inn = await s.get(TeamMatch, mid), await innings(s, mid)
            if m.status != "active" or inn.phase != "bowl" or inn.bowler_id != uid:
                return "⛔ That delivery is no longer active."
            if not text.isdigit() or not 1 <= int(text) <= 6:
                return "⚠️ Send a number from 1 to 6."
            n = int(text)
            ps = await players(s, mid)
            me = next(p for p in ps if p.tg_id == uid)
            if m.spam_free and me.last_num == n:
                return f"🛡 Spam-Free is ON — you can't bowl {n} twice in a row."
            inn.bowl_number, me.last_num, inn.phase = n, n, "bat"
            await set_timer(s, "tmatch", mid, cfg.geti("response_seconds", m.group_id), 0)
            await s.commit()
            um = await umap(s, m, ps)
            await send_event(bot, m.group_id, "team_ball_delivered", m.group_id,
                             over_ball=f"{inn.balls // 6}.{inn.balls % 6 + 1}", striker_tag=tag(um, inn.striker_id))
    return f"✅ <b>Ball Delivered:</b> {n}\nReturn to the group!"


async def handle_bat(bot, message):
    """True when the number belonged to a Team match."""
    uid, gid, text = message.from_user.id, message.chat.id, message.text.strip()
    async with db.Session() as s:
        mid = await s.scalar(select(TeamMatch.id).where(TeamMatch.group_id == gid, TeamMatch.status == "active"))
    if not mid:
        return False
    async with L(mid):
        async with db.Session() as s:
            m, inn = await s.get(TeamMatch, mid), await innings(s, mid)
            if m.status != "active" or not inn or inn.phase != "bat" or inn.striker_id != uid:
                return False
            if not text.isdigit() or int(text) > 6:
                await message.reply("⚠️ Send a number from 0 to 6.")
                return True
            await resolve(bot, s, m, inn, await players(s, mid), int(text))
    return True


async def resolve(bot, s, m, inn, ps, n):
    gid, um = m.group_id, await umap(s, m, ps)
    by = {p.tg_id: p for p in ps}
    st, bw, b = by[inn.striker_id], by[inn.bowler_id], inn.bowl_number
    wicket = n != 0 and n == b
    runs = 0 if wicket else n
    over_no, ball_no = inn.balls // 6, inn.balls % 6 + 1
    inn.balls += 1
    st.balls += 1
    bw.bowl_balls += 1
    inn.p_balls += 1
    bw.dots += int(runs == 0)
    events, new_batter, all_out, milestone = [], None, False, None
    mark = "W" if wicket else (str(runs) if runs else "•")
    inn.recent = mark if ball_no == 1 else f"{inn.recent} {mark}".strip()[-32:]
    if wicket:
        st.is_out, st.out_reason, st.dismissal = True, "wicket", f"b {um[bw.tg_id].name}"[:96]
        bw.wickets += 1
        inn.wickets += 1
        inn.over_wkts += 1
        inn.hat_count = inn.hat_count + 1 if inn.hat_bowler_id == bw.tg_id else 1
        inn.hat_bowler_id = bw.tg_id
        if inn.hat_count == 3:
            bw.hat_tricks += 1
            inn.hat_count = 0
            events.append(("team_hattrick", bw.tg_id, "hattrick"))
        if bw.wickets in (3, 5):
            events.append((f"team_w{bw.wickets}", bw.tg_id, f"haul{bw.wickets}"))
        inn.p_runs = inn.p_balls = inn.p_ms = 0
        nb = next_batter(ps, inn.bat_team, [inn.non_striker_id, st.tg_id])
        if nb:
            inn.striker_id, new_batter = nb.tg_id, nb
        else:
            all_out = True
    else:
        inn.hat_count, inn.hat_bowler_id = 0, None
        before = st.runs
        st.runs += runs
        bw.conceded += runs
        inn.runs += runs
        inn.over_runs += runs
        inn.p_runs += runs
        st.fours += int(runs == 4)
        st.sixes += int(runs == 6)
        if before < 50 <= st.runs:
            events.append(("team_fifty", st.tg_id, "fifty"))
        if before < 100 <= st.runs:
            events.append(("team_century", st.tg_id, "century"))
        step = cfg.geti("team_partnership_milestone", gid)
        if step > 0 and inn.p_runs // step > inn.p_ms:
            inn.p_ms = inn.p_runs // step
            milestone = dict(b1=tag(um, st.tg_id), b2=tag(um, inn.non_striker_id), runs=inn.p_runs, balls=inn.p_balls)
        if runs % 2:
            inn.striker_id, inn.non_striker_id = inn.non_striker_id, inn.striker_id
    inn.bowl_number, inn.phase = None, "wait"
    over_done = inn.balls % 6 == 0
    over_runs, over_wkts = inn.over_runs, inn.over_wkts
    if over_done:
        if not inn.over_multi and over_runs == 0:
            bw.maidens += 1
        inn.last_over_bowler_id = bw.tg_id
        inn.over_runs = inn.over_wkts = 0
        inn.over_multi = False
        if not all_out:
            inn.striker_id, inn.non_striker_id = inn.non_striker_id, inn.striker_id
    end = ("all out" if all_out else "overs completed" if inn.balls >= m.overs * 6
           else "target chased" if inn.no == 2 and inn.runs >= inn.target else None)
    await s.commit()
    await send_event(bot, gid, "team_out" if wicket else f"team_run_{runs}", gid,
                     commentary=await commentary.pick("out" if wicket else f"run_{runs}", gid),
                     striker_tag=tag(um, st.tg_id), bowler_tag=tag(um, bw.tg_id), bat=n, bowl=b,
                     team=label(m, inn.bat_team), score=f"{inn.runs}/{inn.wickets}", overs=overs(inn.balls),
                     s_runs=st.runs, s_balls=st.balls, over_ball=f"{over_no}.{ball_no}")
    for event, who, ck in events:
        await send_event(bot, gid, event, gid, player=tag(um, who), commentary=await commentary.pick(ck, gid))
    if milestone:
        await send_event(bot, gid, "team_partnership", gid, commentary=await commentary.pick("partnership", gid), **milestone)
    if new_batter and not end:
        await send_event(bot, gid, "team_new_batter", gid, player=tag(um, new_batter.tg_id),
                         commentary=await commentary.pick("new_batter", gid))
    if over_done:
        await over_message(bot, m, inn, bw, over_runs, over_wkts, um)
    if end:
        await finish_innings(bot, s, m, inn, ps, um, end)
    elif over_done:
        await prompt_bowler(bot, s, m, inn, ps, um)
    else:
        await start_delivery(bot, s, m, inn, um)


async def over_message(bot, m, inn, bw, over_runs, over_wkts, um):
    crr = inn.runs * 6 / inn.balls
    if inn.no == 2:
        need, left = max(0, inn.target - inn.runs), m.overs * 6 - inn.balls
        extra, key = f"🎯 Need <b>{need}</b> from {left} balls", "rrr"
    else:
        extra, key = f"📈 Projected: {round(crr * m.overs)}", "over_end"
    await send_event(bot, m.group_id, "team_over_end", m.group_id, over=inn.balls // 6, bowler=tag(um, bw.tg_id),
                     figs=f"{overs(bw.bowl_balls)}-{bw.maidens}-{bw.conceded}-{bw.wickets}", over_runs=over_runs,
                     over_wkts=over_wkts, team=label(m, inn.bat_team), score=f"{inn.runs}/{inn.wickets}",
                     overs=overs(inn.balls), crr=f"{crr:.2f}", extra=extra,
                     commentary=await commentary.pick(key, m.group_id))


async def prompt_bowler(bot, s, m, inn, ps, um):
    elig = eligible(m, inn, ps)
    if not elig:
        return await finish_innings(bot, s, m, inn, ps, um, "no legal bowler")
    inn.phase, inn.bowl_number = "bowler", None
    await clear_timer(s, "tmatch", m.id)
    await idle(s, m)
    await s.commit()
    lines = "\n".join(f"<code>{p.pos}</code>. {nm(um, p.tg_id)} ({overs(p.bowl_balls)} ov)" for p in elig)
    await _safe_send(bot, m.group_id, f"⚾ {tag(um, cap_of(m, inn.bowl_team))}, choose the bowler with <code>/bowler X</code>\n\n{lines}")


async def prompt_openers(bot, s, m, inn, ps, um):
    inn.phase = "openers"
    await idle(s, m)
    await s.commit()
    await send_event(bot, m.group_id, "team_batting_intro", m.group_id, team=label(m, inn.bat_team),
                     captain=tag(um, cap_of(m, inn.bat_team)))
    await _safe_send(bot, m.group_id, f"🏏 Choose openers: <code>/batting X Y</code> (striker first)\n\n{roster(ps, inn.bat_team, um)}")


async def finish_innings(bot, s, m, inn, ps, um, reason):
    inn.status, inn.phase, inn.end_reason, inn.bowl_number = "done", "done", reason, None
    await clear_timer(s, "tmatch", m.id)
    await clear_timer(s, "tidle", m.id)
    if inn.no == 2:
        return await finish_match(bot, s, m, ps, um)
    target = max(1, inn.runs + 1)
    nxt = TInnings(match_id=m.id, no=2, bat_team=inn.bowl_team, bowl_team=inn.bat_team, target=target)
    s.add(nxt)
    await s.commit()
    gid = m.group_id
    await send_event(bot, gid, "team_innings_break", gid, team=label(m, inn.bat_team), score=f"{inn.runs}/{inn.wickets}",
                     overs=overs(inn.balls), chase_team=label(m, nxt.bat_team), target=target,
                     rrr=f"{target / m.overs:.2f}", commentary=await commentary.pick("target", gid))
    await send_event(bot, gid, "team_second_innings", gid, bat_team=label(m, nxt.bat_team), bowl_team=label(m, nxt.bowl_team))
    await prompt_openers(bot, s, m, nxt, ps, um)


async def scorecard(s, m, ps, um):
    inns = (await s.scalars(select(TInnings).where(TInnings.match_id == m.id).order_by(TInnings.no))).all()
    out = [f"📋 <b>SCORECARD</b> · match #{m.id} · {m.overs} overs"]
    for i in inns:
        out.append(f"\n<b>{label(m, i.bat_team)} {i.runs}/{i.wickets}</b> ({overs(i.balls)} ov)"
                   + (f" · penalty -{i.penalty}" if i.penalty else ""))
        for p in ps:
            if p.team == i.bat_team and (p.balls or p.is_out or p.tg_id in (i.striker_id, i.non_striker_id)):
                out.append(f"🏏 {nm(um, p.tg_id)} {p.runs} ({p.balls}) {p.fours}x4 {p.sixes}x6 · "
                           f"{esc(p.dismissal) if p.is_out else 'not out'}")
        for p in ps:
            if p.team == i.bowl_team and p.bowl_balls:
                out.append(f"⚾ {nm(um, p.tg_id)} {overs(p.bowl_balls)}-{p.maidens}-{p.conceded}-{p.wickets}")
    if m.status == "finished":
        out.append("\n🏆 " + ("Match tied" if m.winner == "T" else f"{label(m, m.winner)} won {m.margin}"))
    return "\n".join(out)


def motm_score(p, winner):
    return p.runs + 25 * p.wickets + 15 * p.hat_tricks + 5 * p.maidens - 0.5 * p.conceded + (10 if p.team == winner else 0)


async def finish_match(bot, s, m, ps, um):
    if m.status in ENDED:
        return
    i1, i2 = (await s.scalars(select(TInnings).where(TInnings.match_id == m.id).order_by(TInnings.no))).all()
    if i2.runs >= i2.target:
        left = max(0, sum(1 for p in ps if p.team == i2.bat_team and p.active and not p.is_out) - 1)
        m.winner, m.margin = i2.bat_team, f"by {left} wicket(s)"
    elif i2.runs == i2.target - 1:
        m.winner, m.margin = "T", "Scores level"
    else:
        m.winner, m.margin = i1.bat_team, f"by {i2.target - 1 - i2.runs} run(s)"
    m.status, m.ended_at = "finished", utcnow()
    played = [p for p in ps if p.balls or p.bowl_balls or p.is_out]
    for p in played:
        c = await s.get(Career, p.tg_id)
        if not c:
            c = Career(tg_id=p.tg_id, matches=0, wins=0, runs=0, balls=0, high_score=0, wickets=0, conceded=0, bowl_balls=0)
            s.add(c)
        c.matches += 1
        c.wins += int(p.team == m.winner)
        c.runs += p.runs
        c.balls += p.balls
        c.high_score = max(c.high_score, p.runs)
        c.wickets += p.wickets
        c.conceded += p.conceded
        c.bowl_balls += p.bowl_balls
    await clear_timer(s, "tmatch", m.id)
    await clear_timer(s, "tidle", m.id)
    card = await scorecard(s, m, ps, um)
    m.summary = card
    await s.commit()
    gid = m.group_id
    line = f"{label(m, i1.bat_team)} {i1.runs}/{i1.wickets} vs {label(m, i2.bat_team)} {i2.runs}/{i2.wickets}"
    com = await commentary.pick("result", gid)
    if m.winner == "T":
        await send_event(bot, gid, "team_tied", gid, score_line=line, commentary=com)
    else:
        await send_event(bot, gid, "team_won", gid, winner=label(m, m.winner), margin=m.margin, score_line=line, commentary=com)
        await send_event(bot, gid, "team_lost", gid, loser=label(m, other(m.winner)))
    await _safe_send(bot, gid, card)
    if played:
        best = max(played, key=lambda p: motm_score(p, m.winner))
        await send_event(bot, gid, "team_potm", gid, player=tag(um, best.tg_id), runs=best.runs, wickets=best.wickets)
    if m.fixture_id:
        from .tournament import on_match_done
        await on_match_done(bot, s, m)


async def eliminate(bot, s, m, inn, ps, um, pid, reason, penalty=0):
    """Remove a batter at the crease (timeout / left). Returns False if the innings ended."""
    p = next(x for x in ps if x.tg_id == pid)
    p.is_out, p.out_reason = True, reason
    p.dismissal = "timed out" if reason == "timeout" else "left the group"
    inn.runs -= penalty
    inn.penalty += penalty
    inn.p_runs = inn.p_balls = inn.p_ms = 0
    nb = next_batter(ps, inn.bat_team, [inn.striker_id, inn.non_striker_id])
    if not nb:
        await finish_innings(bot, s, m, inn, ps, um, "all out")
        return False
    if inn.striker_id == pid:
        inn.striker_id = nb.tg_id
    else:
        inn.non_striker_id = nb.tg_id
    await s.commit()
    await send_event(bot, m.group_id, "team_new_batter", m.group_id, player=tag(um, nb.tg_id),
                     commentary=await commentary.pick("new_batter", m.group_id))
    return True


async def on_response_deadline(bot, mid):
    async with L(mid):
        async with db.Session() as s:
            t = await s.scalar(select(ActiveTimer).where(ActiveTimer.kind == "tmatch", ActiveTimer.ref_id == mid))
            if not t or t.deadline > utcnow():
                return
            m, inn = await s.get(TeamMatch, mid), await innings(s, mid)
            if not m or m.status != "active" or not inn or inn.phase not in ("bowl", "bat"):
                await clear_timer(s, "tmatch", mid)
                await s.commit()
                return
            gid, ps = m.group_id, await players(s, mid)
            um = await umap(s, m, ps)
            bowler = inn.phase == "bowl"
            actor = inn.bowler_id if bowler else inn.striker_id
            pen, ban = cfg.geti("timeout_penalty", gid), cfg.geti("ban_minutes", gid)
            values = dict(player=tag(um, actor), penalty=pen, ban_minutes=ban)
            resp, warn = cfg.geti("response_seconds", gid), cfg.geti("warn_seconds", gid)
            if t.stage in (0, 2):
                key = "warn_1" if t.stage == 0 else "warn_final"
                t.stage += 1
                t.deadline = utcnow() + timedelta(seconds=warn)
                await s.commit()
                await send_event(bot, actor if bowler else gid, key, gid, **values)
                return
            if t.stage == 1:
                t.stage, t.deadline = 2, utcnow() + timedelta(seconds=resp)
                await s.commit()
                return
            await add_ban(s, gid, actor, ban, "timeout")
            await clear_timer(s, "tmatch", mid)
            await s.commit()
            if bowler:
                me = next(p for p in ps if p.tg_id == actor)
                me.bowl_ok = False
                me.conceded += pen if cfg.get("bowler_penalty_policy", gid) == "conceded" else 0
                inn.over_multi = inn.balls % 6 > 0
                await send_event(bot, gid, "timeout", gid, result_line="🚫 Removed from bowling for this match.", **values)
                await prompt_bowler(bot, s, m, inn, ps, um)
            else:
                await send_event(bot, gid, "timeout", gid, result_line="🏁 Eliminated; penalty deducted.", **values)
                inn.bowl_number = None
                if await eliminate(bot, s, m, inn, ps, um, actor, "timeout", pen):
                    await start_delivery(bot, s, m, inn, um)
