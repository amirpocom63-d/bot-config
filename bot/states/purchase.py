from aiogram.fsm.state import State, StatesGroup


class PurchaseStates(StatesGroup):
    choosing_type = State()
    choosing_volume = State()
    choosing_duration = State()
    entering_custom_volume = State()
    entering_discount = State()
    confirming = State()
    payment = State()


class RenewStates(StatesGroup):
    choosing_service = State()
    choosing_action = State()
    confirming = State()


__all__ = ["PurchaseStates", "RenewStates"]
