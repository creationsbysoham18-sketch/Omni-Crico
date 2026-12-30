from .util import esc


def motm_score(p) -> float:
    return p.runs + 25 * p.wickets + 15 * p.hat_tricks - 0.5 * p.conceded


def pick_awards(players):
    winner = max(players, key=lambda p: (p.runs, p.wickets))
    purple = max(players, key=lambda p: (p.wickets, -p.conceded))
    motm = max(players, key=motm_score)
    return winner, (winner if winner.runs > 0 else None), (purple if purple.wickets > 0 else None), motm


def build_scorecard(players, names, orange, purple, motm, total_balls) -> str:
    def nm(p):
        return esc(names.get(p.tg_id, "Player")) if p else "—"
    out = ["<b>≪━─━─━◈ Sᴏʟᴏ Fɪɴᴀʟ Sᴄᴏʀᴇ ◈━─━─━≫</b>", ""]
    for p in sorted(players, key=lambda x: (-x.runs, x.order)):
        sr = p.runs * 100 / p.balls if p.balls else 0
        eco = p.conceded * 6 / p.balls_bowled if p.balls_bowled else 0
        out += [f"❖ <b>{nm(p)}</b> — {p.runs} ({p.balls})",
                f"   4s: {p.fours} · 6s: {p.sixes} · SR: {sr:.1f}",
                f"   Balls: {p.balls_bowled} · Wkts: {p.wickets} · Runs: {p.conceded} · Eco: {eco:.1f}"]
    out += ["", f"🟠 Orange Cap: {nm(orange)}", f"🟣 Purple Cap: {nm(purple)}", f"🌟 MOTM: {nm(motm)}",
            f"╰⊚ Total: {sum(p.runs for p in players)} in {total_balls // 6}.{total_balls % 6} overs"]
    return "\n".join(out)
