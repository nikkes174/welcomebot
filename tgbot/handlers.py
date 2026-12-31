from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from aiogram import BaseMiddleware, Router, F
from aiogram.filters import CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from .schedule import local_time, next_occurrence

UTC = timezone.utc
LABELS = {"once": "Одноразовое", "daily": "Каждый день", "weekly": "Каждую неделю",
          "monthly": "Каждый месяц", "yearly": "Каждый год", "hours": "Каждые N часов",
          "days": "Каждые N дней"}
STATUS = {"active": "Активно", "paused": "Приостановлено", "completed": "Выполнено"}


class Flow(StatesGroup):
    text = State()
    kind = State()
    periodic = State()
    spec = State()
    first = State()
    confirm = State()
    zone = State()


class AdminOnly(BaseMiddleware):
    def __init__(self, admins):
        self.admins = admins

    async def __call__(self, handler, event, data):
        user = event.from_user
        chat = event.chat if hasattr(event, "chat") else getattr(event.message, "chat", None)
        if not user or user.id not in self.admins or not chat or chat.type != "private":
            if hasattr(event, "answer") and not hasattr(event, "chat"):
                await event.answer()
            return
        return await handler(event, data)


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=value) for label, value in row]
        for row in rows])


def menu():
    return keyboard([[("➕ Создать напоминание", "new")],
                     [("📋 Мои напоминания", "list")], [("⚙️ Настройки", "settings")]])


def nav():
    return keyboard([[("⬅️ Назад", "back"), ("Отмена", "home")]])


def describe(kind, params):
    label = LABELS[kind]
    if kind in ("hours", "days"):
        return label + " (" + str(params["interval"]) + ")"
    if kind == "once":
        return label
    clock = f'{params["hour"]:02}:{params["minute"]:02}'
    if kind == "weekly":
        return label + " (" + ["пн", "вт", "ср", "чт", "пт", "сб", "вс"][params["weekday"]] + " " + clock + ")"
    if kind == "monthly":
        return label + f' ({params["day"]:02} {clock})'
    if kind == "yearly":
        return label + f' ({params["day"]:02}.{params["month"]:02} {clock})'
    return label + " (" + clock + ")"


def show_time(value, tz):
    return value.astimezone(ZoneInfo(tz)).strftime("%d.%m.%Y %H:%M")


def parse_local(value, tz):
    dt = datetime.strptime(value, "%d.%m.%Y %H:%M")
    zone = ZoneInfo(tz)
    candidate = dt.replace(tzinfo=zone, fold=0)
    if candidate.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != dt:
        raise ValueError("Такого местного времени нет")
    return candidate.astimezone(UTC)


def parse_spec(kind, value):
    parts = value.split()
    if kind == "once":
        return {}, None
    if kind in ("hours", "days"):
        interval = int(value)
        if not 1 <= interval <= 10000:
            raise ValueError()
        return {"interval": interval}, None
    if kind == "daily":
        clock = datetime.strptime(value, "%H:%M")
        return {"hour": clock.hour, "minute": clock.minute}, None
    if len(parts) != 2:
        raise ValueError()
    clock = datetime.strptime(parts[1], "%H:%M")
    params = {"hour": clock.hour, "minute": clock.minute}
    if kind == "weekly":
        day = int(parts[0])
        if not 1 <= day <= 7:
            raise ValueError()
        params["weekday"] = day - 1
    elif kind == "monthly":
        day = int(parts[0])
        if not 1 <= day <= 31:
            raise ValueError()
        params["day"] = day
    else:
        date = datetime.strptime(parts[0] + ".2000", "%d.%m.%Y")
        params.update(day=date.day, month=date.month)
    return params, None


def make_router(store, admins):
    router = Router()
    guard = AdminOnly(admins)
    router.message.outer_middleware(guard)
    router.callback_query.outer_middleware(guard)

    async def home(message, state):
        await state.clear()
        await message.answer("📋 Панель управления", reply_markup=menu())

    @router.message(CommandStart())
    async def start(message, state: FSMContext):
        await home(message, state)

    async def prompt_kind(message, state):
        await state.set_state(Flow.kind)
        await message.answer("Выберите тип напоминания", reply_markup=keyboard(
            [[("Одноразовое", "kind:once")], [("Периодическое", "periodic")],
             [("⬅️ Назад", "back"), ("Отмена", "home")]]))

    @router.callback_query(Flow.kind, F.data == "periodic")
    async def periodic(call, state: FSMContext):
        await call.answer()
        await state.set_state(Flow.periodic)
        await call.message.answer("Выберите периодичность", reply_markup=keyboard(
            [[(label, "kind:" + key)] for key, label in LABELS.items() if key != "once"] +
            [[("⬅️ Назад", "back"), ("Отмена", "home")]]))

    async def preview(message, state):
        data = await state.get_data()
        await state.set_state(Flow.confirm)
        await message.answer(
            "Проверьте напоминание\n\n" + data["text"] + "\n" + describe(data["kind"], data["params"])
            + "\nСледующее: " + show_time(datetime.fromisoformat(data["due"]), data["tz"]),
            reply_markup=keyboard([[("✅ Подтвердить", "save")],
                                   [("⬅️ Назад", "back"), ("Отмена", "home")]]))

    @router.callback_query(F.data == "home")
    async def go_home(call, state: FSMContext):
        await call.answer()
        await home(call.message, state)

    @router.callback_query(F.data == "new")
    async def new(call, state: FSMContext):
        await call.answer()
        await state.clear()
        await state.update_data(tz=await store.timezone(call.from_user.id))
        await state.set_state(Flow.text)
        await call.message.answer("Введите текст напоминания", reply_markup=nav())

    @router.callback_query(F.data.startswith("edit:"))
    async def edit(call, state: FSMContext):
        await call.answer()
        try:
            rid = int(call.data.split(":")[1])
        except ValueError:
            return
        if not await store.get(call.from_user.id, rid):
            return
        await state.clear()
        await state.update_data(rid=rid, tz=await store.timezone(call.from_user.id))
        await state.set_state(Flow.text)
        await call.message.answer("Введите новый текст напоминания", reply_markup=nav())

    @router.message(Flow.text, F.text)
    async def text(message, state: FSMContext):
        value = message.text.strip()
        if not 1 <= len(value) <= 3500:
            await message.answer("Введите от 1 до 3500 символов.")
            return
        await state.update_data(text=value)
        await prompt_kind(message, state)

    @router.callback_query(Flow.kind, F.data == "kind:once")
    @router.callback_query(Flow.periodic, F.data.startswith("kind:"))
    async def kind(call, state: FSMContext):
        await call.answer()
        value = call.data.split(":")[1]
        if value not in LABELS:
            return
        await state.update_data(kind=value)
        if value == "once":
            await state.set_state(Flow.first)
            await call.message.answer("Введите дату и время ДД.ММ.ГГГГ ЧЧ:ММ", reply_markup=nav())
        else:
            await state.set_state(Flow.spec)
            hint = {"daily": "ЧЧ:ММ", "weekly": "день недели (1–7) ЧЧ:ММ",
                    "monthly": "число (1–31) ЧЧ:ММ", "yearly": "ДД.ММ ЧЧ:ММ",
                    "hours": "число часов", "days": "число дней"}[value]
            await call.message.answer("Введите " + hint, reply_markup=nav())

    @router.message(Flow.spec, F.text)
    async def spec(message, state: FSMContext):
        data = await state.get_data()
        try:
            params, _ = parse_spec(data["kind"], message.text.strip())
            await state.update_data(params=params)
            if data["kind"] in ("hours", "days"):
                await state.set_state(Flow.first)
                await message.answer("Введите дату первого срабатывания ДД.ММ.ГГГГ ЧЧ:ММ", reply_markup=nav())
                return
            due = next_occurrence(data["kind"], params, datetime.now(UTC), data["tz"])
        except (ValueError, KeyError, OverflowError):
            await message.answer("Проверьте формат и значения.")
            return
        await state.update_data(due=due.isoformat())
        await preview(message, state)

    @router.message(Flow.first, F.text)
    async def first(message, state: FSMContext):
        data = await state.get_data()
        try:
            due = parse_local(message.text.strip(), data["tz"])
            if due <= datetime.now(UTC):
                raise ValueError()
        except ValueError:
            await message.answer("Введите будущую дату в формате ДД.ММ.ГГГГ ЧЧ:ММ.")
            return
        params = data.get("params", {}) if data["kind"] != "once" else {}
        if data["kind"] in ("hours", "days"):
            params["anchor"] = due.isoformat()
        await state.update_data(params=params, due=due.isoformat())
        await preview(message, state)

    @router.callback_query(Flow.confirm, F.data == "save")
    async def save(call, state: FSMContext):
        await call.answer()
        data = await state.get_data()
        args = (data["text"], data["kind"], data["params"], datetime.fromisoformat(data["due"]), data["tz"])
        if "rid" in data:
            await store.update(call.from_user.id, data["rid"], *args)
        else:
            await store.create(call.from_user.id, *args)
        await state.clear()
        await call.message.answer("✅ Сохранено", reply_markup=menu())

    @router.callback_query(F.data == "back")
    async def back(call, state: FSMContext):
        await call.answer()
        current = await state.get_state()
        if current in (Flow.confirm.state, Flow.spec.state, Flow.first.state):
            await prompt_kind(call.message, state)
        elif current == Flow.periodic.state:
            await prompt_kind(call.message, state)
        elif current == Flow.kind.state:
            await state.set_state(Flow.text)
            await call.message.answer("Введите текст напоминания", reply_markup=nav())
        else:
            await home(call.message, state)

    @router.callback_query(F.data == "list")
    async def listing(call, state: FSMContext):
        await call.answer()
        await state.clear()
        rows = await store.list(call.from_user.id)
        tz = await store.timezone(call.from_user.id)
        if not rows:
            await call.message.answer("Напоминаний пока нет.", reply_markup=menu())
        for row in rows:
            label = f'{row["text"][:35]} · {STATUS[row["status"]]}'
            await call.message.answer(label + "\n" + describe(row["kind"], row["params"]) + "\n" + show_time(row["due"], tz),
                reply_markup=keyboard([[( "Открыть", "open:" + str(row["id"]))]]))
        if rows:
            await call.message.answer("Панель управления", reply_markup=menu())

    @router.callback_query(F.data.startswith("open:"))
    async def details(call):
        await call.answer()
        try:
            rid = int(call.data.split(":")[1])
        except ValueError:
            return
        row = await store.get(call.from_user.id, rid)
        if not row:
            return
        tz = await store.timezone(call.from_user.id)
        actions = [[("Редактировать", f"edit:{rid}")]]
        if row["status"] == "active":
            actions.append([("Приостановить", f"pause:{rid}")])
        elif row["status"] == "paused":
            actions.append([("Возобновить", f"resume:{rid}")])
        actions += [[("Удалить", f"delete:{rid}")], [("Назад", "list")]]
        await call.message.answer(row["text"] + "\n" + describe(row["kind"], row["params"]) + "\n"
            + show_time(row["due"], tz) + "\n" + STATUS[row["status"]], reply_markup=keyboard(actions))

    @router.callback_query(F.data.regexp(r"^(pause|resume|delete):[0-9]+$"))
    async def action(call):
        await call.answer()
        action_name, rid = call.data.split(":")
        rid = int(rid)
        owner = call.from_user.id
        if action_name == "pause":
            await store.pause(owner, rid)
        elif action_name == "resume":
            await store.resume(owner, rid, datetime.now(UTC))
        else:
            await store.delete(owner, rid)
        await call.message.answer("Готово", reply_markup=keyboard([[("Мои напоминания", "list")], [("Меню", "home")]]))

    @router.callback_query(F.data == "settings")
    async def settings(call, state: FSMContext):
        await call.answer()
        await state.clear()
        await state.set_state(Flow.zone)
        await call.message.answer("Часовой пояс: " + await store.timezone(call.from_user.id)
            + "\nВведите название IANA, например Europe/Moscow", reply_markup=nav())

    @router.message(Flow.zone, F.text)
    async def zone(message, state: FSMContext):
        try:
            await store.set_timezone(message.from_user.id, message.text.strip())
        except (ValueError, ZoneInfoNotFoundError):
            await message.answer("Неизвестный часовой пояс.")
            return
        await home(message, state)

    return router
