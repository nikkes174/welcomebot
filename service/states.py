from aiogram.fsm.state import State, StatesGroup


class AdminUploadState(StatesGroup):
    waiting_for_file = State()
