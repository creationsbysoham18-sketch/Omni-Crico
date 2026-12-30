from database import database as db
from database.models import Group
from services import progression


async def remember(message):
    """Store the sender, the replied-to user and the group."""
    async with db.Session() as s:
        for u in (message.from_user, message.reply_to_message and message.reply_to_message.from_user):
            if u and not u.is_bot:
                await progression.upsert_user(s, u.id, u.full_name, u.username)
        if message.chat.type != "private" and not await s.get(Group, message.chat.id):
            s.add(Group(id=message.chat.id))
        await s.commit()
