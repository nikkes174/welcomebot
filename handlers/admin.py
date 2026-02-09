from aiogram import Router, F, types
from aiogram.fsm.context import FSMContext

from config import ADMINS
from keyboards import admin_keyboard
from service.file_storage import save_file, load_file
from service.states import AdminUploadState

router = Router()


@router.message(F.text == "/admin")
async def admin_panel(message: types.Message):
    if message.from_user.id not in ADMINS:
        return

    await message.answer(
        "Админ-панель",
        reply_markup=admin_keyboard()
    )


@router.message(F.text == "/status")
async def status(message: types.Message):
    if message.from_user.id not in ADMINS:
        return

    file_data = load_file()
    if file_data:
        await message.answer(f"✅ Файл загружен\nТип: {file_data['file_type']}")
    else:
        await message.answer("❌ Файл не загружен")


@router.callback_query(F.data == "admin_upload")
async def admin_upload(callback: types.CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMINS:
        return

    await state.set_state(AdminUploadState.waiting_for_file)
    await callback.message.answer("📤 Отправь файл")
    await callback.answer()


@router.message(
    AdminUploadState.waiting_for_file,
    F.content_type.in_(
        {
            "document",
            "video",
            "audio",
            "photo",
        }
    ),
)
async def handle_admin_file(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMINS:
        await state.clear()
        return

    if message.document:
        save_file(message.document.file_id, "document")
    elif message.video:
        save_file(message.video.file_id, "video")
    elif message.audio:
        save_file(message.audio.file_id, "audio")
    elif message.photo:
        save_file(message.photo[-1].file_id, "photo")

    await message.answer("✅ Файл обновлён")
    await state.clear()
