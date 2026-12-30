import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.types import CallbackQuery, Message
from aiohttp import web
from sqlalchemy import func, select

from database import database as db
from database.models import User
from handlers import admin, common, solo, tour
from services import engine, progression, settings as cfg, team_engine, team_flow
from services.util import OWNERS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("main")
dp = Dispatcher()
HELP = ("🏏 <b>OMNI CRICKET</b>\n/start · /joingame · /leavegame · /score · /cancel · /mystats\n"
        "Host: /add /remove /extend /forcestart\n\n<b>Tournament</b>\n/tournament name · /tset · /addcap_team · /add_vc_team\n"
        "/cap /vc /sq /teamdp · /register bat|bowl|ar · /registercap\n/abid /bid /next /nextset /sold · /rtm_team\n"
        "/fixer /addmatch /delmatch /schedule /points\n/win /unwin /noresult /postpone /pdate /addruns /addwkts\n"
        "/tstats /orange /purple /mvp /teamlist /purse /finishtour /endtour /tmatch /xi\n\n<b>Team Mode</b>\n"
        "/create_lobby /join_x /join_y /leave_team /close_teams /rejointeams /cap_selection /set_captain\n"
        "/add_player /remove_player /overs /batting /bowler /members /score /endmatch")


async def find_user(s, message: Message, token: str | None):
    """Player from @username / numeric id, a text mention, or the replied-to message."""
    if token and token.isdigit() and len(token) >= 5:
        return await progression.upsert_user(s, int(token))
    if token and token.startswith("@"):
        return await s.scalar(select(User).where(func.lower(User.username) == token[1:].lower()))
    for e in message.entities or []:
        if e.type == "text_mention" and e.user:
            return await s.get(User, e.user.id)
    r = message.reply_to_message
    if r and r.from_user and not r.from_user.is_bot:
        return await s.get(User, r.from_user.id)


@dp.message(F.left_chat_member)
async def left(message: Message):
    await engine.drop_player(message.bot, message.chat.id, message.left_chat_member.id)
    await team_flow.drop(message.bot, message.chat.id, message.left_chat_member.id)


@dp.message(F.text | F.caption)
async def on_message(message: Message):
    u = message.from_user
    if not u or u.is_bot:
        return
    text = (message.text or message.caption or "").strip()
    private = message.chat.type == "private"
    if not text.startswith("/"):
        if text.isdigit():
            if private:
                reply = await team_engine.handle_bowl(message.bot, u.id, text)
                if reply is None:
                    _, reply = await engine.handle_bowl(message.bot, u.id, text)
                await message.reply(reply)
            elif not await team_engine.handle_bat(message.bot, message):
                await engine.handle_bat(message.bot, message)
        return
    head, *args = text.split()
    cmd, _, mentioned = head[1:].partition("@")
    if mentioned and mentioned.lower() != engine.BOT["username"].lower():
        return
    low = cmd.lower()
    if u.id not in OWNERS and (u.id in cfg.BANNED or cfg.getb("maintenance")):
        return await message.reply("⛔ The bot is not available to you right now.")
    await common.remember(message)
    if low in admin.COMMANDS:
        return await admin.command(message, low, args, find_user)
    if low in admin.PROFILE:
        return await admin.profile(message)

    for prefix, _name in tour.PREFIXES:
        if low.startswith(prefix):
            name, targs = tour.split(prefix + cmd[len(prefix):], args)
            return await tour.command(message, name, targs, find_user)
    if low in tour.COMMANDS:
        return await tour.command(message, low, args, find_user)
    if low == "help":
        return await message.reply(HELP)
    if low == "start" and private:
        if args and args[0].startswith("bowl_"):
            return await message.reply("🔢 Send a number (1–6) here to bowl.")
        if args and args[0].startswith("tbowl_"):
            return await message.reply("🔢 Send a number (1–6) here to bowl.")
        return await message.reply("🏏 <b>Welcome!</b> Add me to a group and send /start there. /help")
    if private:
        return await message.reply("That command works in a group. /help")
    if low == "start":
        return await solo.mode_menu(message)
    async with db.Session() as s:
        live = await team_flow.active_match(s, message.chat.id)
    if low in team_flow.COMMANDS:
        return await team_flow.command(message, low, args, find_user)
    if live and low in ("add", "remove", "score", "scorecard", "cancel", "endmatch"):
        low = {"add": "add_player", "remove": "remove_player", "scorecard": "score"}.get(low, low)
        return await team_flow.command(message, low, args, find_user)
    low = {"add_solo": "add", "remove_solo": "remove", "scorecard": "score"}.get(low, low)
    if low in ("joingame", "leavegame", "add", "remove", "extend", "forcestart", "cancel", "endmatch", "score"):
        async with db.Session() as s:
            target = await find_user(s, message, args[0] if args else None)
        return await solo.command(message, low, args, target)


@dp.callback_query(F.data == "mode:team")
async def on_mode(cb: CallbackQuery):
    await team_flow.selected(cb)


@dp.callback_query(F.data.startswith("tm:"))
async def on_team(cb: CallbackQuery):
    await team_flow.callback(cb)


@dp.callback_query(F.data.startswith("solo:"))
async def on_solo(cb: CallbackQuery):
    await solo.callback(cb)


@dp.callback_query(F.data.startswith("ts:"))
async def on_stats(cb: CallbackQuery):
    await tour.callback(cb)


async def health_server():
    app = web.Application()
    app.router.add_get("/", lambda _: web.Response(text="ok"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "10000"))).start()


async def main():
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("BOT_TOKEN environment variable is missing")
    await health_server()
    await db.init()
    await admin.load()
    bot = Bot(token, default=DefaultBotProperties(parse_mode="HTML", link_preview_is_disabled=True))
    engine.BOT["username"] = (await bot.me()).username
    await bot.delete_webhook()
    await engine.recover(bot)
    ticker = asyncio.create_task(engine.ticker(bot))
    log.info("Bot @%s started", engine.BOT["username"])
    try:
        await dp.start_polling(bot)
    finally:
        ticker.cancel()


if __name__ == "__main__":
    asyncio.run(main())
