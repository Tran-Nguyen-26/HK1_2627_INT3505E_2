# Gắn analytics vào API của Lab 1
import sys
from pathlib import Path

from sqlalchemy import create_engine

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lab1"))

from app import app  # noqa: E402  (app của Lab 1)
from analytics import install_analytics  # noqa: E402

install_analytics(app, create_engine(f"sqlite:///{HERE / 'analytics.db'}"))
