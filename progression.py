from database.models import Career, User


async def upsert_user(s, uid: int, name: str | None = None, username: str | None = None):
    u = await s.get(User, uid)
    if not u:
        u = User(tg_id=uid, name=(name or "Player")[:128], username=username)
        s.add(u)
        await s.flush()
    elif name:
        u.name, u.username = name[:128], username
    return u


async def apply_match_results(s, m, players, winner, orange, purple, motm):
    for p in players:
        c = await s.get(Career, p.tg_id)
        if not c:
            c = Career(tg_id=p.tg_id, matches=0, wins=0, runs=0, balls=0, high_score=0, wickets=0, conceded=0, bowl_balls=0)
            s.add(c)
        c.matches += 1
        c.wins += int(bool(winner) and winner.tg_id == p.tg_id)
        c.runs += p.runs
        c.balls += p.balls
        c.high_score = max(c.high_score, p.runs)
        c.wickets += p.wickets
        c.conceded += p.conceded
        c.bowl_balls += p.balls_bowled
