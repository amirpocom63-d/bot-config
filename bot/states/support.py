from aiogram.fsm.state import State, StatesGroup


class SupportStates(StatesGroup):
    writing = State()


__all__ = ["SupportStates"]
