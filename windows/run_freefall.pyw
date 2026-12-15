"""Launch the Freefall for Windows panel from a checkout (pythonw run_freefall.pyw)."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
repo = HERE.parent
src = repo / "src"
if src.is_dir() and str(src) not in sys.path:
    sys.path.insert(0, str(src))

from freefall_win.app import main

sys.exit(main())
