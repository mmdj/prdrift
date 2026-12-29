"""The public demo page of PRDrift.

Usage: uv run streamlit run demo/streamlit_app.py
"""

import sys
from pathlib import Path

# "streamlit run" puts only this folder on the import path. The page needs demo.* and evals.* from
# the repository root and prdrift.* from src/, which the hosting does not install.
REPOSITORY_FOLDER = Path(__file__).parents[1]
for folder in (str(REPOSITORY_FOLDER / "src"), str(REPOSITORY_FOLDER)):
    if folder not in sys.path:
        sys.path.insert(0, folder)

from demo.page import show_page

show_page()
