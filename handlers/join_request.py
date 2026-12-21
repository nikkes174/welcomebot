from aiogram import F, Router, types
from config import CHANNEL_ID
from service.access import allow_user

router = Router()


@router.chat_join_request(F.chat.id == CHANNEL_ID)
async def on_join_request(event: types.ChatJoinRequest):
    print("JOIN REQUEST:", event.from_user.id, "CHAT:", event.chat.id)

    if event.chat.id != CHANNEL_ID:
        return

    allow_user(event.from_user.id)
    await event.approve()



