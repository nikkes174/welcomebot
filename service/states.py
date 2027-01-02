from aiogram.fsm.state import State, StatesGroup


class AdminUploadState(StatesGroup):
    waiting_for_file = State()


class AdminProtocolState(StatesGroup):
    waiting_for_materials = State()
    waiting_for_price = State()
    waiting_for_name = State()
    confirming_name = State()


class AdminMessageTemplateState(StatesGroup):
    waiting_for_text = State()
    reviewing_text = State()
    confirming_restore = State()


class PrivateAdminState(StatesGroup):
    waiting_for_tariff = State()
    waiting_for_tariff_field = State()
    waiting_for_photo = State()


class CryptoState(StatesGroup):
    waiting_for_receipt = State()


class CryptoAdminState(StatesGroup):
    waiting_for_currency = State()
    waiting_for_network = State()
