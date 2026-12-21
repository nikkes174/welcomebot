from aiogram.fsm.state import State, StatesGroup


class AdminUploadState(StatesGroup):
    waiting_for_file = State()


class AdminProtocolState(StatesGroup):
    waiting_for_materials = State()
    waiting_for_price = State()
