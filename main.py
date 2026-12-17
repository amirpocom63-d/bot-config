"""Alias so ``python main.py`` behaves exactly like ``python -m bot.main``."""

from bot.main import main

if __name__ == "__main__":
    main()
