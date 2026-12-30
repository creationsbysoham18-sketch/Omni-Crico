"""Tournament / auction defaults and captions (all editable with /setcaption, media with /addmedia)."""
LINE = "━━━━━━━━━━━━━━━━━━"
TOUR_DEFAULTS = {
    "tour_size": "6", "tour_purse": "1000", "tour_base": "50", "tour_step": "10",
    "tour_overs": "5", "tour_bid_seconds": "15", "tour_gap_seconds": "6",
}
TOUR_EVENTS = {
    "tour_created": "🏆 <b>TOURNAMENT CREATED</b>\n{LINE}\n🏷 <b>{name}</b>  ·  ID <code>{code}</code>\n👑 Host: {host}\n\n👥 Squad size {size} · 💰 Purse {purse} · 🎯 Base {base}\n\nPlayers: open @{bot} → /register",
    "auction_start": "🔨 <b>AUCTION BEGINS!</b>\n{LINE}\n🏆 {name}\n👥 Players in the pool: {count}\n⏱ {seconds}s per player — every bid resets the clock!\n\nCaptains & vice captains bid with <code>/bid &lt;amount&gt;</code>",
    "auction_player": "🔨 <b>PLAYER UP FOR AUCTION</b>\n{LINE}\n🏏 <b>{player}</b>\n🎯 Role: {role}\n💰 Base price: <b>{base}</b>\n\n📦 Set {set_no} · Player {idx}/{total}\n⏱ <b>{seconds} seconds</b> — bid with /bid &lt;amount&gt;",
    "auction_bid": "💥 <b>NEW BID!</b>\n🏏 {player}\n💰 <b>{amount}</b> by {team} ({captain})\n⏱ Timer reset to {seconds}s",
    "auction_sold": "✅ <b>SOLD!</b>\n{LINE}\n🏏 {player}\n🏷 {team}\n💰 {amount}\n👑 Captain: {captain}\n💼 Purse left: {purse}",
    "auction_unsold": "❌ <b>UNSOLD</b>\n🏏 {player} (base {base}) finds no buyer.",
    "auction_end": "🏁 <b>AUCTION COMPLETE!</b>\n{LINE}\n{summary}\n\nHost: build the schedule with /fixer or /addmatch.",
    "tour_result": "🏆 <b>MATCH {no} RESULT</b>\n{LINE}\n{result}\n\n{table}",
    "tour_champion": "🏆🏆 <b>CHAMPIONS!</b>\n{LINE}\n🥇 <b>{team}</b> win <b>{name}</b>!\n\n{table}\n\n🟠 Orange Cap: {orange}\n🟣 Purple Cap: {purple}\n🌟 MVP: {mvp}",
}
