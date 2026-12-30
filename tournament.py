"""Tournament engine: teams, squads, fixtures, points table (with NRR), leaderboards, scheduled matches."""
import itertools
import logging
import re

from aiogram import Bot
from sqlalchemy import delete, func, select

from database import database as db
from database.models import User, utcnow
from database.team_models import TInnings, TeamMatch, TeamPlayer
from database.tour_models import TAdjust, TAuction, TFixture, TReg, TTeam, Tournament
from . import progression, settings as cfg, team_engine as te, team_flow
from .engine import _safe_send, _tag, _users, clear_timer
from .media import send_event
from .team_stats import motm_score
from .util import esc, mention

log = logging.getLogger(__name__)
CODE = re.compile(r"^[Tt](\d+)$")
OPEN = ("setup", "registration", "auction", "live")
ROLE = {"bat": "Batter", "bowl": "Bowler", "ar": "All-rounder"}


def code(t) -> str:
    return f"T{t.id}"


def norm(s: str) -> str:
    return s.replace("_", " ").strip().lower()


# ───────────── lookup ─────────────
async def find_tour(s, ref: str):
    ref = ref.strip()
    m = CODE.match(ref)
    if m:
        return await s.get(Tournament, int(m.group(1)))
    return await s.scalar(select(Tournament).where(func.lower(Tournament.name) == ref.lower(), Tournament.status != "cancelled")
                          .order_by(Tournament.id.desc()))


async def resolve(s, chat_id: int, uid: int, args: list[str]):
    """-> (tournament|None, remaining_args, explicit). A leading T12 selects the tournament explicitly;
    otherwise the group's open tournament, else the sender's latest open one."""
    if args and CODE.match(args[0]):
        return await s.get(Tournament, int(args[0][1:])), args[1:], True
    t = None
    if chat_id < 0:
        t = await s.scalar(select(Tournament).where(Tournament.group_id == chat_id, Tournament.status.in_(OPEN))
                           .order_by(Tournament.id.desc()))
    if not t:
        t = await s.scalar(select(Tournament).where(Tournament.host_id == uid, Tournament.status.in_(OPEN))
                           .order_by(Tournament.id.desc()))
    return t, args, False


async def find_team(s, tour_id: int, token: str):
    n = norm(token)
    for t in (await s.scalars(select(TTeam).where(TTeam.tour_id == tour_id))).all():
        if norm(t.name) == n:
            return t
    return None


async def teams_of(s, tour_id):
    return (await s.scalars(select(TTeam).where(TTeam.tour_id == tour_id).order_by(TTeam.id))).all()


async def squad(s, team: TTeam):
    """Ordered squad user ids: captain, vice captain, then bought/retained/manual players."""
    ids = [x for x in (team.cap_id, team.vc_id) if x]
    rows = (await s.scalars(select(TReg).where(TReg.team_id == team.id, TReg.status.in_(("sold", "retained", "manual")))
                            .order_by(TReg.id))).all()
    for r in rows:
        if r.tg_id not in ids:
            ids.append(r.tg_id)
    return ids


async def names(s, ids):
    ids = [i for i in set(ids) if i]
    return {u.tg_id: u.name for u in await s.scalars(select(User).where(User.tg_id.in_(ids)))} if ids else {}


async def ensure_user(s, uid: int, name: str | None = None, username=None):
    return await progression.upsert_user(s, uid, name, username)


# ───────────── points table ─────────────
def compute_table(teams, fixtures):
    st = {t.id: dict(team=t, p=0, w=0, l=0, t=0, nr=0, pts=0, rf=0, bf=0, ra=0, ba=0) for t in teams}
    for fx in fixtures:
        if fx.status != "done" or fx.t1 not in st or fx.t2 not in st:
            continue
        a, b = st[fx.t1], st[fx.t2]
        a["p"] += 1; b["p"] += 1
        if fx.result in ("win", "walkover") and fx.winner_id in st:
            win, lose = (a, b) if fx.winner_id == fx.t1 else (b, a)
            win["w"] += 1; win["pts"] += 2; lose["l"] += 1
        elif fx.result == "tie":
            for x in (a, b): x["t"] += 1; x["pts"] += 1
        elif fx.result == "noresult":
            for x in (a, b): x["nr"] += 1; x["pts"] += 1
        if fx.result in ("win", "tie"):  # NRR uses real innings only (not walkovers / no results)
            a["rf"] += fx.t1_runs; a["bf"] += fx.t1_balls; a["ra"] += fx.t2_runs; a["ba"] += fx.t2_balls
            b["rf"] += fx.t2_runs; b["bf"] += fx.t2_balls; b["ra"] += fx.t1_runs; b["ba"] += fx.t1_balls
    rows = list(st.values())
    for r in rows:
        r["nrr"] = (r["rf"] / (r["bf"] / 6) if r["bf"] else 0.0) - (r["ra"] / (r["ba"] / 6) if r["ba"] else 0.0)
    rows.sort(key=lambda r: (-r["pts"], -r["w"], -r["nrr"], r["team"].id))
    return rows


def format_table(rows) -> str:
    out = ["<pre>#  Team        P  W  L  T NR Pts   NRR"]
    for i, r in enumerate(rows, 1):
        out.append(f"{i:<2} {esc(r['team'].name[:10]):<11} {r['p']:>1}  {r['w']:>1}  {r['l']:>1}  {r['t']:>1} {r['nr']:>2} {r['pts']:>3} {r['nrr']:>+6.2f}")
    return "\n".join(out) + "</pre>" if rows else "No teams yet."


async def table_text(s, tour) -> str:
    teams = await teams_of(s, tour.id)
    fxs = (await s.scalars(select(TFixture).where(TFixture.tour_id == tour.id))).all()
    return format_table(compute_table(teams, fxs))


def round_robin(team_ids):
    return list(itertools.combinations(team_ids, 2))


async def add_fixture(s, tour, t1: int, t2: int) -> TFixture:
    n = (await s.scalar(select(func.max(TFixture.match_no)).where(TFixture.tour_id == tour.id))) or 0
    fx = TFixture(tour_id=tour.id, match_no=n + 1, t1=t1, t2=t2)
    s.add(fx)
    await s.flush()
    return fx


async def get_fixture(s, tour, no: int):
    return await s.scalar(select(TFixture).where(TFixture.tour_id == tour.id, TFixture.match_no == no))


def fx_line(fx, tm: dict) -> str:
    st = {"scheduled": "🕒", "live": "🔴 LIVE", "done": "✅", "postponed": "⏸"}[fx.status]
    res = ""
    if fx.status == "done":
        w = tm.get(fx.winner_id)
        res = {"win": f" — {w} won", "walkover": f" — {w} (free win)", "tie": " — tied", "noresult": " — no result"}.get(fx.result, "")
    d = f" · {esc(fx.date)}" if fx.date else ""
    return f"{fx.match_no}. {esc(tm.get(fx.t1, '?'))} vs {esc(tm.get(fx.t2, '?'))} {st}{res}{d}"


# ───────────── leaderboards ─────────────
async def player_stats(s, tour):
    fxs = (await s.scalars(select(TFixture).where(TFixture.tour_id == tour.id))).all()
    pm: dict[tuple, dict] = {}

    def row(fid, uid):
        return pm.setdefault((fid, uid), dict(runs=0, balls=0, fours=0, sixes=0, wk=0, conc=0, bb=0, hat=0, maid=0))
    for fx in fxs:
        if fx.match_id and fx.status == "done":
            for p in (await s.scalars(select(TeamPlayer).where(TeamPlayer.match_id == fx.match_id))).all():
                r = row(fx.id, p.tg_id)
                r.update(runs=p.runs, balls=p.balls, fours=p.fours, sixes=p.sixes, wk=p.wickets, conc=p.conceded,
                         bb=p.bowl_balls, hat=p.hat_tricks, maid=p.maidens)
    for a in (await s.scalars(select(TAdjust).where(TAdjust.fixture_id.in_([f.id for f in fxs] or [0])))).all():
        r = row(a.fixture_id, a.tg_id)
        r["runs"] += a.runs; r["balls"] += a.balls; r["wk"] += a.wickets; r["conc"] += a.conceded; r["bb"] += a.bowl_balls
    agg: dict[int, dict] = {}
    for (fid, uid), r in pm.items():
        a = agg.setdefault(uid, dict(runs=0, balls=0, fours=0, sixes=0, hs=0, wk=0, conc=0, bb=0, best=(0, 0), mvp=0.0, m=0))
        a["runs"] += r["runs"]; a["balls"] += r["balls"]; a["fours"] += r["fours"]; a["sixes"] += r["sixes"]
        a["wk"] += r["wk"]; a["conc"] += r["conc"]; a["bb"] += r["bb"]; a["m"] += 1
        a["hs"] = max(a["hs"], r["runs"])
        if (r["wk"], -r["conc"]) > (a["best"][0], -a["best"][1]):
            a["best"] = (r["wk"], r["conc"])
        a["mvp"] += r["runs"] + 25 * r["wk"] + 15 * r["hat"] + 5 * r["maid"] - 0.5 * r["conc"]
    return agg


KINDS = {"runs": "🟠 Most Runs", "wkts": "🟣 Most Wickets", "hs": "💯 Highest Score", "best": "🎯 Best Bowling",
         "fours": "4️⃣ Most Fours", "sixes": "6️⃣ Most Sixes", "mvp": "🌟 MVP"}


async def leaderboard(s, tour, kind: str, limit=10):
    agg = await player_stats(s, tour)
    keyf = {"runs": lambda a: (a["runs"], -a["balls"]), "wkts": lambda a: (a["wk"], -a["conc"]), "hs": lambda a: a["hs"],
            "best": lambda a: (a["best"][0], -a["best"][1]), "fours": lambda a: a["fours"], "sixes": lambda a: a["sixes"],
            "mvp": lambda a: a["mvp"]}[kind]
    fmt = {"runs": lambda a: f"{a['runs']} runs ({a['balls']})", "wkts": lambda a: f"{a['wk']} wkts · {a['conc']} runs",
           "hs": lambda a: f"{a['hs']}", "best": lambda a: f"{a['best'][0]}/{a['best'][1]}", "fours": lambda a: f"{a['fours']}",
           "sixes": lambda a: f"{a['sixes']}", "mvp": lambda a: f"{a['mvp']:.1f} pts"}[kind]
    top = sorted(((u, a) for u, a in agg.items() if keyf(a) not in (0, (0, 0))), key=lambda x: keyf(x[1]), reverse=True)[:limit]
    nm = await names(s, [u for u, _ in top])
    lines = [f"{i}. {esc(nm.get(u, 'Player'))} — {fmt(a)}" for i, (u, a) in enumerate(top, 1)]
    return KINDS[kind] + "\n" + ("\n".join(lines) if lines else "No data yet.")


# ───────────── scheduled match (/tmatch) ─────────────
async def start_match(bot: Bot, chat_id: int, uid: int, uname: str, uusername, tour, fx):
    """Creates the Team match for a fixture and opens the playing-XI step. Returns an error string or None."""
    async with db.Session() as s:
        if await team_flow.active_match(s, chat_id):
            return "A Team match is already running in this group."
        from database.models import Lobby, Match
        if await s.scalar(select(Match.id).where(Match.group_id == chat_id, Match.status == "active")) or \
                await s.scalar(select(Lobby.id).where(Lobby.group_id == chat_id, Lobby.status.in_(("config_spell", "config_spam", "open")))):
            return "A Solo game is running in this group."
        fx = await s.get(TFixture, fx.id)
        if fx.status in ("done", "live"):
            return "That match is already " + ("finished." if fx.status == "done" else "live.")
        a, b = await s.get(TTeam, fx.t1), await s.get(TTeam, fx.t2)
        if not (a.cap_id and b.cap_id):
            return "Both teams need a captain first."
        await progression.upsert_user(s, uid, uname, uusername)
        from database.models import Group
        if not await s.get(Group, chat_id):
            s.add(Group(id=chat_id)); await s.flush()
        m = TeamMatch(group_id=chat_id, host_id=uid, status="xi", max_team=tour.team_size, overs=tour.overs,
                      cap_x=a.cap_id, cap_y=b.cap_id, vc_x=a.vc_id, vc_y=b.vc_id, fixture_id=fx.id,
                      tour_team_x=a.id, tour_team_y=b.id, spam_free=cfg.getb("team_spam_default", chat_id))
        s.add(m)
        try:
            await s.flush()
        except Exception:
            await s.rollback()
            return "A Team match already exists in this group."
        fx.status, fx.match_id = "live", m.id
        await te._idle(s, m)
        await s.commit()
        sa, sb = await squad(s, a), await squad(s, b)
        nm = await names(s, sa + sb)
        lst = lambda ids: "\n".join(f"<code>{i}</code>. {esc(nm.get(u, 'Player'))}" for i, u in enumerate(ids, 1))
        await bot.send_message(chat_id,
            f"🏆 <b>{esc(tour.name)} — MATCH {fx.match_no}</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"🔵 <b>{esc(a.name)}</b> vs 🔴 <b>{esc(b.name)}</b>\n🎯 {tour.overs} overs · host: {mention(uid, uname)}\n\n"
            f"🔵 {esc(a.name)} squad:\n{lst(sa)}\n\n🔴 {esc(b.name)} squad:\n{lst(sb)}\n\n"
            f"👑 Captains / vice captains: pick the playing XI (2–{tour.team_size} players, captain always plays):\n"
            f"<code>/xi 1 2 3 4 5 6</code>  (host can use <code>/xi X 1 2 3…</code> or <code>/xi Y …</code>)")
    return None


async def submit_xi(bot: Bot, chat_id: int, uid: int, args: list[str]):
    async with db.Session() as s:
        m = await team_flow.active_match(s, chat_id)
        if not m or m.status != "xi" or not m.fixture_id:
            return "No playing XI is being chosen in this group."
    async with te.L(m.id):
        async with db.Session() as s:
            m = await s.get(TeamMatch, m.id)
            if m.status != "xi":
                return "The playing XI has already been locked."
            fx = await s.get(TFixture, m.fixture_id)
            tour = await s.get(Tournament, fx.tour_id)
            side = None
            if uid in te.leaders(m, "X") and uid not in te.leaders(m, "Y"): side = "X"
            elif uid in te.leaders(m, "Y") and uid not in te.leaders(m, "X"): side = "Y"
            elif uid == m.host_id or await _admin(uid):
                if args and args[0].upper() in ("X", "Y"):
                    side, args = args[0].upper(), args[1:]
            if not side:
                return "Only a captain / vice captain can pick the XI (host: use /xi X 1 2 3 or /xi Y …)."
            team = await s.get(TTeam, m.tour_team_x if side == "X" else m.tour_team_y)
            sq = await squad(s, team)
            if not args or not all(a.isdigit() for a in args):
                return "Send numbers from your squad list, e.g. /xi 1 2 3 4 5 6"
            picks = []
            for a in args:
                n = int(a)
                if not 1 <= n <= len(sq):
                    return f"No player #{n} in your squad (1–{len(sq)})."
                if sq[n - 1] in picks:
                    return f"Player #{n} is listed twice."
                picks.append(sq[n - 1])
            if team.cap_id not in picks:
                picks.insert(0, team.cap_id)       # the captain always plays
            if not 2 <= len(picks) <= tour.team_size:
                return f"Pick between 2 and {tour.team_size} players (captain included)."
            await s.execute(delete(TeamPlayer).where(TeamPlayer.match_id == m.id, TeamPlayer.team == side))
            for i, p in enumerate(picks, 1):
                await progression.upsert_user(s, p)
                s.add(TeamPlayer(match_id=m.id, tg_id=p, team=side, pos=i))
            await s.commit()
            nm = await names(s, picks)
            await bot.send_message(chat_id, f"✅ <b>{esc(team.name)}</b> playing XI locked:\n" +
                                   "\n".join(f"{i}. {esc(nm.get(p, 'Player'))}" for i, p in enumerate(picks, 1)))
            ps = (await s.scalars(select(TeamPlayer.team).where(TeamPlayer.match_id == m.id))).all()
            if "X" in ps and "Y" in ps:
                m.status = "toss"
                await s.commit()
                await team_flow.begin_toss(bot, s, m)
    return None


async def _admin(uid):
    from . import perms
    return await perms.can(uid, "groups")


# ───────────── result hook (called by team_engine.finish_match) ─────────────
async def on_match_done(bot: Bot, s, m):
    fx = await s.get(TFixture, m.fixture_id)
    tour = await s.get(Tournament, fx.tour_id)
    inns = (await s.scalars(select(TInnings).where(TInnings.match_id == m.id))).all()

    def side(letter):
        i = next((i for i in inns if i.bat_team == letter), None)
        if not i:
            return 0, 0
        return i.runs, (m.overs * 6 if i.end_reason == "all out" else i.balls)  # all out => full quota for NRR
    fx.t1_runs, fx.t1_balls = side("X")
    fx.t2_runs, fx.t2_balls = side("Y")
    fx.status = "done"
    if m.winner == "T":
        fx.result, fx.winner_id = "tie", None
    else:
        fx.result, fx.winner_id = "win", (fx.t1 if m.winner == "X" else fx.t2)
    await s.commit()
    await announce_result(bot, s, tour, fx, m.group_id)


async def announce_result(bot, s, tour, fx, chat_id, extra=""):
    teams = {t.id: t.name for t in await teams_of(s, tour.id)}
    res = {"win": f"🏆 <b>{esc(teams.get(fx.winner_id, '?'))}</b> won", "tie": "🤝 Match tied — 1 point each",
           "walkover": f"🎁 <b>{esc(teams.get(fx.winner_id, '?'))}</b> awarded a free win",
           "noresult": "☁️ No result — 1 point each"}[fx.result]
    line = f"{esc(teams[fx.t1])} vs {esc(teams[fx.t2])}\n{res}{extra}"
    table = await table_text(s, tour)
    for cid in {chat_id, tour.group_id} - {None}:
        try:
            await send_event(bot, cid, "tour_result", cid, no=fx.match_no, result=line, table=table)
        except Exception:
            log.exception("result announce failed")


# ───────────── finish ─────────────
async def finish_tour(bot: Bot, tour_id: int):
    async with db.Session() as s:
        tour = await s.get(Tournament, tour_id)
        teams = await teams_of(s, tour.id)
        fxs = (await s.scalars(select(TFixture).where(TFixture.tour_id == tour.id))).all()
        rows = compute_table(teams, fxs)
        if not rows:
            return "No teams in this tournament."
        champ = rows[0]["team"]
        tour.status, tour.champion_id = "finished", champ.id
        await s.commit()
        nm = lambda txt: txt.split("\n", 1)[1].split(" — ")[0].split(". ", 1)[-1] if "\n" in txt and "No data" not in txt else "—"
        orange, purple, mvp = (nm(await leaderboard(s, tour, k, 1)) for k in ("runs", "wkts", "mvp"))
        table = format_table(rows)
        for cid in {tour.group_id} - {None}:
            await send_event(bot, cid, "tour_champion", cid, team=esc(champ.name), name=esc(tour.name), table=table,
                             orange=orange, purple=purple, mvp=mvp)
        return f"🏆 {champ.name} are the champions of {tour.name}!\n{table}"
