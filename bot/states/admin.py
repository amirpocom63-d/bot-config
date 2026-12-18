from aiogram.fsm.state import State, StatesGroup


class AdminStates(StatesGroup):
    broadcast = State()
    broadcast_confirm = State()
    set_price = State()
    discount_create = State()
    gift_new = State()
    user_search = State()
    reply = State()
    setting_value = State()
    user_balance = State()


__all__ = ["AdminStates"]
