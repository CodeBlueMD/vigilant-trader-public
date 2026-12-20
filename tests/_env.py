"""Import before any project module: keeps tests away from the real log and database."""
import os
import tempfile

_dir = tempfile.mkdtemp(prefix="vigilant-tests-")
os.environ["LOG_FILE"] = os.path.join(_dir, "test.log")
os.environ["DB_PATH"] = os.path.join(_dir, "test.db")
