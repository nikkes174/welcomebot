from aiogram import Bot
from config import CHANNEL_USERNAME, CHANNEL_ID


async def is_subscribed(bot: Bot, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(CHANNEL_ID, user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception as e:
        print("SUB CHECK ERROR:", e)
        return False



from aiogram import Bot
from config import CHECK_GROUP


async def is_in_group(bot: Bot, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(CHECK_GROUP, user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception:
        return False
