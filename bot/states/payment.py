from aiogram.fsm.state import State, StatesGroup


class PaymentStates(StatesGroup):
    awaiting_topup_amount = State()
    awaiting_topup_receipt = State()
    awaiting_receipt = State()
    entering_order_discount = State()
    awaiting_gift_code = State()


__all__ = ["PaymentStates"]
