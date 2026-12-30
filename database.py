import os

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from . import team_models, tour_models  # noqa: F401  (register tables)
from .models import Base

url = os.getenv("DATABASE_URL", "").strip() or "sqlite+aiosqlite:///cricket.db"
for prefix in ("postgres://", "postgresql://"):
    if url.startswith(prefix):
        url = "postgresql+asyncpg://" + url[len(prefix):]
        break

engine = create_async_engine(url, pool_pre_ping=True)
Session = async_sessionmaker(engine, expire_on_commit=False)


async def init():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
