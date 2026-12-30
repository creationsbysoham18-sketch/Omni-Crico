"""Auction: one lot at a time, driven by the persistent 'tauc' timer."""
import asyncio
from collections import defaultdict

from sqlalchemy import func, select

from database import database as db
from database.models import ActiveTimer, utcnow
from database.tour_models import TAuction, TReg, TTeam, Tournament
from . import tournament as tm
from .engine import clear_timer, set_timer
from .media import send_event
from .util import esc

_locks = defaultdict(asyncio.Lock)
ROLE_SET = {"bat": 1, "bowl": 2, "ar": 3}


async def _auction(s, tour_id):
    return await s.scalar(select(TAuction).where(TAuction.tour_id == tour_id))


async def _pool(s, tour_id):
    return (await s.scalars(select(TReg).where(TReg.tour_id == tour_id, TReg.kind == "player",
                                               TReg.status == "registered").order_by(TReg.set_no, TReg.ord, TReg.id))).all()


async def start(bot, tour_id: int, chat_id: int):
    async with _locks[tour_id]:
        async with db.Session() as s:
            tour = await s.get(Tournament, tour_id)
            a = await _auction(s, tour_id)
            if a and a.status == "running":
                return "The auction is already running."
            if sum(1 for t in await tm.teams_of(s, tour_id) if t.cap_id) < 2:
                return "Need at least 2 teams with captains (/addcap_<team>)."
            pool = await _pool(s, tour_id)
            if not pool:
                return "No players registered. Players use /register bat|bowl|ar"
            for i, r in enumerate(pool):
                r.set_no, r.ord = ROLE_SET[r.role], i
            if not a:
                a = TAuction(tour_id=tour_id, chat_id=chat_id)
                s.add(a)
            a.chat_id, a.status, a.current_id, a.bid, a.bid_team_id = chat_id, "running", None, 0, None
            tour.status = "auction"
            await set_timer(s, "tauc", tour_id, tour.gap_seconds)
            await s.commit()
            await send_event(bot, chat_id, "auction_start", chat_id, name=esc(tour.name), count=len(pool),
                             seconds=tour.bid_seconds)


async def _close_lot(bot, s, tour, a):
    r = await s.get(TReg, a.current_id)
    nm = await tm.names(s, [r.tg_id])
    player = esc(nm.get(r.tg_id, "Player"))
    if a.bid_team_id:
        team = await s.get(TTeam, a.bid_team_id)
        team.purse -= a.bid
        r.status, r.team_id, r.price = "sold", team.id, a.bid
        cap = await tm.names(s, [team.cap_id])
        event, values = "auction_sold", dict(player=player, team=esc(team.name), amount=a.bid,
                                             captain=esc(cap.get(team.cap_id, "—")), purse=team.purse)
    else:
        r.status = "unsold"
        event, values = "auction_unsold", dict(player=player, base=tour.base_price)
    a.current_id, a.bid, a.bid_team_id = None, 0, None
    await set_timer(s, "tauc", tour.id, tour.gap_seconds)
    await s.commit()
    await send_event(bot, a.chat_id, event, a.chat_id, **values)


async def _open_lot(bot, s, tour, a):
    pool = await _pool(s, tour.id)
    teams = await tm.teams_of(s, tour.id)
    room = False
    for t in teams:
        if t.cap_id and len(await tm.squad(s, t)) < tour.team_size and t.purse >= tour.base_price:
            room = True
    if not pool or not room:
        a.status, tour.status = "done", "live"
        await clear_timer(s, "tauc", tour.id)
        await s.commit()
        lines = []
        for t in teams:
            lines.append(f"<b>{esc(t.name)}</b>: {len(await tm.squad(s, t))} players · purse {t.purse}")
        await send_event(bot, a.chat_id, "auction_end", a.chat_id, summary="\n".join(lines))
        return
    r = pool[0]
    r.status, a.current_id, a.bid, a.bid_team_id = "current", r.id, 0, None
    await set_timer(s, "tauc", tour.id, tour.bid_seconds)
    await s.commit()
    total = await s.scalar(select(func.count(TReg.id)).where(TReg.tour_id == tour.id, TReg.set_no > 0))
    nm = await tm.names(s, [r.tg_id])
    await send_event(bot, a.chat_id, "auction_player", a.chat_id, player=esc(nm.get(r.tg_id, "Player")),
                     role=tm.ROLE[r.role], base=tour.base_price, set_no=r.set_no, idx=r.ord + 1, total=total,
                     seconds=tour.bid_seconds)


async def on_timer(bot, tour_id: int):
    async with _locks[tour_id]:
        async with db.Session() as s:
            t = await s.scalar(select(ActiveTimer).where(ActiveTimer.kind == "tauc", ActiveTimer.ref_id == tour_id))
            if not t or t.deadline > utcnow():
                return
            tour, a = await s.get(Tournament, tour_id), await _auction(s, tour_id)
            if not a or a.status != "running" or tour.status != "auction":
                await clear_timer(s, "tauc", tour_id)
                await s.commit()
            elif a.current_id:
                await _close_lot(bot, s, tour, a)
            else:
                await _open_lot(bot, s, tour, a)


async def bid(bot, tour_id: int, uid: int, amount: int):
    async with _locks[tour_id]:
        async with db.Session() as s:
            tour, a = await s.get(Tournament, tour_id), await _auction(s, tour_id)
            if not a or a.status != "running" or not a.current_id:
                return "No player is up for auction."
            team = next((t for t in await tm.teams_of(s, tour_id) if uid in (t.cap_id, t.vc_id)), None)
            if not team:
                return "Only captains and vice captains can bid."
            if a.bid_team_id == team.id:
                return "Your team already holds the highest bid."
            need = a.bid + tour.bid_step if a.bid_team_id else tour.base_price
            if amount < need:
                return f"Minimum bid is {need}."
            if amount > team.purse:
                return f"Not enough purse ({team.purse} left)."
            if len(await tm.squad(s, team)) >= tour.team_size:
                return "Your squad is full."
            a.bid, a.bid_team_id = amount, team.id
            await set_timer(s, "tauc", tour_id, tour.bid_seconds)
            await s.commit()
            r = await s.get(TReg, a.current_id)
            nm = await tm.names(s, [r.tg_id, uid])
            await send_event(bot, a.chat_id, "auction_bid", a.chat_id, player=esc(nm.get(r.tg_id, "Player")),
                             amount=amount, team=esc(team.name), captain=esc(nm.get(uid, "Captain")),
                             seconds=tour.bid_seconds)


async def control(bot, tour_id: int, action: str):
    """Host controls: next | nextset | sold."""
    async with _locks[tour_id]:
        async with db.Session() as s:
            tour, a = await s.get(Tournament, tour_id), await _auction(s, tour_id)
            if not a or a.status != "running":
                return "No auction is running."
            if action == "nextset":
                pool = await _pool(s, tour_id)
                cur = await s.get(TReg, a.current_id) if a.current_id else (pool[0] if pool else None)
                if cur:
                    for r in pool:
                        if r.set_no == cur.set_no:
                            r.status = "skipped"
                    cur.status = "skipped"
                    a.current_id, a.bid, a.bid_team_id = None, 0, None
                    await s.flush()
            elif a.current_id:
                await _close_lot(bot, s, tour, a)
                if action == "sold":
                    return
            elif action == "sold":
                return "No player is up for auction."
            await _open_lot(bot, s, tour, a)
