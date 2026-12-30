"""Tournament and auction commands."""
import re

from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import delete, select

from database import database as db
from database.tour_models import TAdjust, TFixture, TReg, TTeam, Tournament
from services import auction, settings as cfg, team_flow, tournament as tm
from services.media import send_event
from services.util import OWNERS, esc, mention

COMMANDS = {"tournament", "tset", "cap", "vc", "sq", "teamdp", "tname", "setpurse", "addpurse", "register", "registercap",
            "teamlist", "purse", "abid", "bid", "next", "nextset", "sold", "addmatch", "delmatch", "fixer", "schedule",
            "points", "pdate", "postpone", "win", "unwin", "noresult", "addruns", "addwkts", "tstats", "orange",
            "purple", "mvp", "finishtour", "endtour", "tmatch"}
PREFIXES = (("add_vc_", "vc"), ("addcap_", "cap"), ("rtm_", "rtm"))
PUBLIC = {"register", "registercap", "teamlist", "purse", "schedule", "points", "tstats", "orange", "purple", "mvp", "bid"}
USER_ARG = {"cap", "vc", "sq"}


def split(cmd: str, args: list[str]):
    """/addcap_Delhi @x -> ("cap", ["Delhi", "@x"]); a leading tournament id stays first."""
    for prefix, name in PREFIXES:
        if cmd.startswith(prefix):
            team = cmd[len(prefix):]
            head = args[:1] if args and tm.CODE.match(args[0]) else []
            return name, head + [team] + args[len(head):]
    return cmd, args


async def command(message, cmd, args, find_user):
    bot, chat, u = message.bot, message.chat.id, message.from_user
    say = message.reply
    async with db.Session() as s:
        if cmd == "tournament":
            return await create(message, s, args)
        t, args, _ = await tm.resolve(s, chat, u.id, args)
        if not t and cmd in ("register", "registercap"):
            t = await s.scalar(select(Tournament).where(Tournament.status.in_(("setup", "registration")))
                               .order_by(Tournament.id.desc()))
        if cmd == "tstats" and args:
            t = await tm.find_tour(s, " ".join(args))
        if not t:
            return await say("No tournament found. Start one with /tournament <name>")
        host = u.id == t.host_id or u.id in OWNERS
        if cmd not in PUBLIC and cmd != "tmatch" and not host:
            return await say("Only the tournament host can do this.")
        if t.status in ("finished", "cancelled") and cmd not in ("schedule", "points", "tstats", "orange", "purple", "mvp", "teamlist"):
            return await say("This tournament is closed.")
        if cmd == "tmatch":
            if chat > 0:
                return await say("Start the match in a group.")
            # Without an explicit T id only the host can start the match.
            if len(args) > 1:
                t = await tm.find_tour(s, " ".join(args[:-1])) or t
                host = u.id == t.host_id or u.id in OWNERS
            if not host and (message.text or "").upper().split()[1:2] != [tm.code(t)]:
                return await say("Use /tmatch T<id> <match no>")
            fx = await tm.get_fixture(s, t, int(args[-1])) if args and args[-1].isdigit() else None
            if not fx:
                return await say("Use: /tmatch [tournament] <match no>")
            await s.commit()
            why = await tm.start_match(bot, chat, u.id, u.full_name, u.username, t, fx)
            return why and await say(why)

        teams = await tm.teams_of(s, t.id)
        by_id = {x.id: x.name for x in teams}

        if cmd == "tset":
            keys = {"size": "team_size", "purse": "purse", "base": "base_price", "step": "bid_step", "overs": "overs",
                    "seconds": "bid_seconds"}
            pairs = list(zip(args[::2], args[1::2]))
            if not pairs or len(args) % 2 or any(k not in keys or not v.isdigit() or int(v) < 1 for k, v in pairs):
                return await say("Use: /tset size 6 purse 1000 base 50")
            for k, v in pairs:
                setattr(t, keys[k], int(v))
                if k == "purse" and t.status != "live":
                    for team in teams:
                        team.purse = int(v)
            await s.commit()
            return await say("✅ Settings saved.")

        if cmd in USER_ARG or cmd == "rtm":
            price = 0
            if cmd == "rtm" and len(args) > 2 and args[-1].isdigit() and len(args[-1]) < 7:
                price, args = int(args[-1]), args[:-1]
            target = await find_user(s, message, args[-1] if len(args) > 1 else None)
            if not args or not target:
                return await say("Give the team and the player (reply, @username or user id). Example: /cap Delhi 123456")
            explicit = len(args) > 1 and (args[-1].startswith("@") or args[-1].isdigit())
            name_parts = args[:-1] if explicit else args
            name = " ".join(name_parts).replace("_", " ").strip()[:32]
            team = await tm.find_team(s, t.id, name)
            if not team:
                if cmd != "cap":
                    return await say("No such team. Create it with /addcap_<team> first.")
                team = TTeam(tour_id=t.id, name=name, purse=t.purse)
                s.add(team)
                await s.flush()
            reg = await s.scalar(select(TReg).where(TReg.tour_id == t.id, TReg.tg_id == target.tg_id))
            for other in teams:
                if other.id != team.id and target.tg_id in await tm.squad(s, other):
                    return await say(f"That player is already in {other.name}.")
            if cmd == "cap":
                team.cap_id = target.tg_id
                if team.vc_id == target.tg_id:
                    team.vc_id = None
            elif target.tg_id == team.cap_id:
                return await say("That player is already the captain.")
            elif target.tg_id not in await tm.squad(s, team) and len(await tm.squad(s, team)) >= t.team_size:
                return await say("That squad is full.")
            elif cmd == "vc":
                team.vc_id = target.tg_id
            if cmd in ("sq", "rtm"):
                if price > team.purse:
                    return await say("Not enough purse.")
                if not reg:
                    reg = TReg(tour_id=t.id, tg_id=target.tg_id)
                    s.add(reg)
                team.purse -= price
                reg.team_id, reg.price, reg.status = team.id, price, "manual" if cmd == "sq" else "retained"
            elif reg:
                reg.status = "skipped"  # captains and vice captains leave the auction pool
                reg.team_id = None
            await s.commit()
            return await say(f"✅ {esc(team.name)} updated: {mention(target.tg_id, target.name)}")

        if cmd == "teamdp":
            photo = message.reply_to_message and message.reply_to_message.photo or message.photo
            team = await tm.find_team(s, t.id, " ".join(args))
            if not photo or not team:
                return await say("Reply to a photo with /teamdp <team>")
            team.logo_file_id = photo[-1].file_id
            await s.commit()
            return await say("✅ Team picture saved.")

        if cmd == "tname":
            team = await tm.find_team(s, t.id, args[0]) if len(args) == 2 else None
            if not team or await tm.find_team(s, t.id, args[1]):
                return await say("Use: /tname <old> <new> (new name must be unused; use _ for spaces)")
            team.name = args[1].replace("_", " ")[:32]
            await s.commit()
            return await say("✅ Renamed.")

        if cmd in ("setpurse", "addpurse"):
            if not args or not re.fullmatch(r"[+-]?\d{1,9}", args[-1]):
                return await say(f"Use: /{cmd} [team] <amount>")
            chosen = [await tm.find_team(s, t.id, " ".join(args[:-1]))] if len(args) > 1 else teams
            if not all(chosen):
                return await say("No such team.")
            for team in chosen:
                team.purse = max(0, int(args[-1]) + (team.purse if cmd == "addpurse" else 0))
            await s.commit()
            return await say("✅ Purse updated.")

        if cmd in ("register", "registercap"):
            if t.status not in ("setup", "registration"):
                return await say("Registration is closed.")
            role = args[0].lower() if args else "bat"
            if cmd == "register" and (not args or role not in tm.ROLE):
                return await say("Use: /register bat|bowl|ar")
            if any([u.id in await tm.squad(s, x) for x in teams]):
                return await say("You are already in a team.")
            reg = await s.scalar(select(TReg).where(TReg.tour_id == t.id, TReg.tg_id == u.id))
            if not reg:
                reg = TReg(tour_id=t.id, tg_id=u.id)
                s.add(reg)
            reg.role = role if role in tm.ROLE else "bat"
            reg.kind = "captain" if cmd == "registercap" else "player"
            reg.status, t.status = "registered", "registration"
            await s.commit()
            return await say(f"✅ Registered in <b>{esc(t.name)}</b> ({tm.code(t)}).")

        if cmd in ("teamlist", "purse"):
            if not teams:
                return await say("No teams yet.")
            lines = []
            for i, team in enumerate(teams, 1):
                sq = await tm.squad(s, team)
                nm = await tm.names(s, sq)
                lines.append(f"{i}. <b>{esc(team.name)}</b> · purse {team.purse} · {len(sq)}/{t.team_size}")
                if cmd == "teamlist":
                    lines.append("   " + ", ".join(esc(nm.get(x, str(x))) for x in sq))
            return await say("\n".join(lines))

        if cmd == "abid":
            if chat > 0:
                return await say("Start the auction in a group.")
            t.group_id = t.group_id or chat
            await s.commit()
            why = await auction.start(bot, t.id, chat)
            return why and await say(why)
        if cmd == "bid":
            if not args or not args[0].isdigit():
                return await say("Use: /bid <amount>")
            why = await auction.bid(bot, t.id, u.id, int(args[0]))
            return why and await say(why)
        if cmd in ("next", "nextset", "sold"):
            why = await auction.control(bot, t.id, cmd)
            return why and await say(why)

        if cmd == "addmatch":
            raw = " ".join(args)
            pair = re.split(r"\s+vs\s+", raw, flags=re.I) if re.search(r"\s+vs\s+", raw, re.I) else args
            found = [await tm.find_team(s, t.id, x) for x in pair] if len(pair) == 2 else []
            if len(found) != 2 or not all(found) or found[0].id == found[1].id:
                return await say("Use: /addmatch TeamA vs TeamB")
            fx = await tm.add_fixture(s, t, found[0].id, found[1].id)
            t.status = "live"
            await s.commit()
            return await say(f"✅ Match {fx.match_no} added.")

        if cmd == "fixer":
            text = (message.text or "").split(None, 1)
            body = text[1] if len(text) > 1 else ""
            body = re.sub(r"^\s*[Tt]\d+\s*", "", body)
            pairs, bad = [], []
            if body.strip().lower() == "all":
                pairs = tm.round_robin([x.id for x in teams])
            else:
                for line in filter(str.strip, body.splitlines()):
                    parts = re.split(r"\s+vs\s+", line.strip(), flags=re.I)
                    found = [await tm.find_team(s, t.id, x) for x in parts] if len(parts) == 2 else []
                    if len(found) == 2 and all(found) and found[0].id != found[1].id:
                        pairs.append((found[0].id, found[1].id))
                    else:
                        bad.append(line)
            if bad or not pairs:
                return await say("Use /fixer all, or one 'TeamA vs TeamB' per line." +
                                 ("\nNot understood: " + esc(", ".join(bad)) if bad else ""))
            for a, b in pairs:
                await tm.add_fixture(s, t, a, b)
            t.status = "live"
            await s.commit()
            return await say(f"✅ {len(pairs)} matches added. See /schedule")

        fixtures = (await s.scalars(select(TFixture).where(TFixture.tour_id == t.id).order_by(TFixture.match_no))).all()
        if cmd == "schedule":
            if not fixtures:
                return await say("No matches scheduled.")
            chunk = ""
            for line in (tm.fx_line(f, by_id) for f in fixtures):
                if len(chunk) + len(line) > 3800:
                    await say(chunk)
                    chunk = ""
                chunk += line + "\n"
            return await say(chunk)
        if cmd == "points":
            return await say(await tm.table_text(s, t))

        def by_no(value):
            return next((f for f in fixtures if value.isdigit() and f.match_no == int(value)), None)

        if cmd == "win":
            no = args[-1] if len(args) > 1 and args[-1].isdigit() else None
            team = await tm.find_team(s, t.id, " ".join(args[:-1] if no else args))
            if not team:
                return await say("Use: /win <team> [match no]")
            fx = by_no(no) if no else next((f for f in fixtures if f.status != "done" and team.id in (f.t1, f.t2)), None)
            if not fx or fx.status == "done" or team.id not in (fx.t1, fx.t2):
                return await say("No open match found for that team.")
            await stop_live(bot, s, fx)
            fx.status, fx.result, fx.winner_id = "done", "walkover", team.id
            await s.commit()
            await tm.announce_result(bot, s, t, fx, chat)
            return

        if cmd in ("unwin", "noresult", "delmatch", "pdate", "postpone", "addruns", "addwkts"):
            fx = by_no(args[0]) if args else None
            if not fx:
                return await say(f"Give a valid match number: /{cmd} <match no>")
            if cmd == "unwin":
                if fx.result != "walkover":
                    return await say("That match has no free win.")
                fx.status, fx.result, fx.winner_id = "scheduled", None, None
            elif cmd == "noresult":
                if fx.status == "done":
                    return await say("That match is already finished.")
                await stop_live(bot, s, fx)
                fx.status, fx.result = "done", "noresult"
                await s.commit()
                await tm.announce_result(bot, s, t, fx, chat)
                return
            elif cmd == "delmatch":
                await stop_live(bot, s, fx)
                await s.execute(delete(TAdjust).where(TAdjust.fixture_id == fx.id))
                await s.delete(fx)
            elif cmd in ("pdate", "postpone"):
                if fx.status == "done":
                    return await say("That match is already finished.")
                if cmd == "pdate" and len(args) < 2:
                    return await say("Use: /pdate <match no> <date>")
                await stop_live(bot, s, fx)
                fx.date = " ".join(args[1:])[:32] or fx.date
                fx.status = "postponed" if cmd == "postpone" else "scheduled"
            else:
                target = await find_user(s, message, None)
                nums = args[1:]
                if not target or not nums or not all(x.lstrip("-").isdigit() for x in nums):
                    return await say(f"Reply to the player: /{cmd} <match no> <number> ...")
                v = [int(x) for x in nums] + [0, 0]
                adj = TAdjust(fixture_id=fx.id, tg_id=target.tg_id, runs=0, balls=0, wickets=0, conceded=0, bowl_balls=0)
                if cmd == "addruns":
                    adj.runs, adj.balls = v[0], v[1]
                else:
                    adj.wickets, adj.conceded, adj.bowl_balls = v[0], v[1], v[2]
                s.add(adj)
            await s.commit()
            return await say("✅ Done.")

        kinds = {"orange": "runs", "purple": "wkts", "mvp": "mvp"}
        if cmd in kinds:
            return await say(await tm.leaderboard(s, t, kinds[cmd]))
        if cmd == "tstats":
            return await say(await tm.leaderboard(s, t, "runs"), reply_markup=stats_kb(t.id))
        if cmd == "finishtour":
            return await say(esc(t.name) + ": " + ("finished ✅" if await finish(bot, t.id) else "add teams first"))
        if cmd == "endtour":
            t.status = "cancelled"
            await s.commit()
            return await say("🛑 Tournament ended.")


async def stop_live(bot, s, fx):
    if fx.status == "live" and fx.match_id:
        await team_flow.cancel_id(bot, fx.match_id, "⏸ The host stopped this match.")
        await s.refresh(fx)


async def finish(bot, tour_id):
    return not (await tm.finish_tour(bot, tour_id)).startswith("No teams")


def stats_kb(tour_id):
    kb = InlineKeyboardBuilder()
    for key, label in tm.KINDS.items():
        kb.button(text=label, callback_data=f"ts:{tour_id}:{key}")
    kb.adjust(2)
    return kb.as_markup()


async def callback(cb):
    _, tid, kind = cb.data.split(":")
    async with db.Session() as s:
        t = await s.get(Tournament, int(tid))
        if t and kind in tm.KINDS:
            text = await tm.leaderboard(s, t, kind)
            if text != cb.message.html_text:
                try:
                    await cb.message.edit_text(text, reply_markup=stats_kb(t.id))
                except Exception:
                    pass
    await cb.answer()


async def create(message, s, args):
    u, chat = message.from_user, message.chat.id
    if not args:
        t, _, _ = await tm.resolve(s, chat, u.id, [])
        if not t:
            return await message.reply("Use: /tournament <name>")
        return await message.reply(f"🏆 <b>{esc(t.name)}</b> ({tm.code(t)}) — {t.status}\n"
                                   "Next: /tset → /addcap_<team> → /register → /abid → /fixer")
    if chat < 0 and await s.scalar(select(Tournament.id).where(Tournament.group_id == chat, Tournament.status.in_(tm.OPEN))):
        return await message.reply("This group already has an open tournament (/endtour to close it).")
    t = Tournament(name=" ".join(args)[:64], host_id=u.id, group_id=chat if chat < 0 else None, status="registration",
                   team_size=cfg.geti("tour_size"), purse=cfg.geti("tour_purse"), base_price=cfg.geti("tour_base"),
                   bid_step=cfg.geti("tour_step"), overs=cfg.geti("tour_overs"),
                   bid_seconds=cfg.geti("tour_bid_seconds"), gap_seconds=cfg.geti("tour_gap_seconds"))
    s.add(t)
    await s.commit()
    me = await message.bot.me()
    await send_event(message.bot, chat, "tour_created", chat, name=esc(t.name), code=tm.code(t),
                     host=mention(u.id, u.full_name), size=t.team_size, purse=t.purse, base=t.base_price, bot=me.username)
