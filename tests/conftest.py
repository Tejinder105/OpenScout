import os

# Settings and engine construction need a URL even when tests never connect.
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://localhost/openscout_test")
