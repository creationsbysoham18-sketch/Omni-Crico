# Omni Cricket (Python)

## Render
1. Push this folder to a private GitHub repo.
2. Render: New > Postgres; copy the Internal Database URL.
3. Render: New > Web Service (same region). Build: `pip install -r requirements.txt`. Start: `python main.py`.
4. Environment: BOT_TOKEN, DATABASE_URL, OWNER_IDS.
5. Run only ONE instance per bot token.

Settings can be overridden by env vars, e.g. RESPONSE_SECONDS=45.

## Owner commands (OWNER_IDS)
/stats /maintenance on|off /botban /botunban /broadcast /set /events /setcaption /delcaption /addmedia /delmedia

## Differences from the old TypeScript bot
No image cards, no per-group settings/media, no sudo/support roles, no backup/log panel, no match history,
XP/gems are calculated from career stats, no best-partnership award, old database data is not migrated.
