from __future__ import annotations

import os
from pathlib import Path

from bot.main import main

if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    main()
