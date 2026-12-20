import os
import time

import asyncpg

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# DATA_DIR нужен только для картинок (если потеряются — бот скачает их заново из Telegram)
DATA_DIR = os.getenv("DATA_DIR", BASE_DIR)
os.makedirs(DATA_DIR, exist_ok=True)

# Внешняя бесплатная база (Neon / Supabase): postgresql://user:pass@host/db?sslmode=require
DATABASE_URL = os.getenv("DATABASE_URL", "")

_pool: asyncpg.Pool | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS giveaways (
    id SERIAL PRIMARY KEY,
    prize TEXT NOT NULL,
    winners_count INTEGER NOT NULL,
    image_file_id TEXT,
    image_name TEXT,
    start_at BIGINT NOT NULL,
    end_at BIGINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    channel_message_id BIGINT,
    created_at BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS participants (
    giveaway_id INTEGER NOT NULL,
    user_id BIGINT NOT NULL,
    username TEXT,
    name TEXT,
    joined_at BIGINT NOT NULL,
    PRIMARY KEY (giveaway_id, user_id)
);
CREATE TABLE IF NOT EXISTS winners (
    giveaway_id INTEGER NOT NULL,
    place INTEGER NOT NULL,
    user_id BIGINT NOT NULL,
    username TEXT,
    name TEXT,
    PRIMARY KEY (giveaway_id, place)
);
"""


async def init_db():
    global _pool
    if not DATABASE_URL:
        raise SystemExit("❌ Не задан DATABASE_URL (строка подключения к Neon/Postgres).")
    # statement_cache_size=0 — чтобы работало и через pooler Neon (pgbouncer)
    _pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5, statement_cache_size=0)
    async with _pool.acquire() as c:
        await c.execute(SCHEMA)


def _d(row):
    return dict(row) if row else None


async def create_giveaway(prize, winners_count, image_file_id, image_name, start_at, end_at) -> int:
    async with _pool.acquire() as c:
        return await c.fetchval(
            "INSERT INTO giveaways (prize, winners_count, image_file_id, image_name, start_at, end_at, status, created_at) "
            "VALUES ($1,$2,$3,$4,$5,$6,'scheduled',$7) RETURNING id",
            prize, winners_count, image_file_id, image_name, start_at, end_at, int(time.time()),
        )


async def get_giveaway(gid: int):
    async with _pool.acquire() as c:
        return _d(await c.fetchrow("SELECT * FROM giveaways WHERE id = $1", gid))


async def list_by_status(statuses):
    async with _pool.acquire() as c:
        rows = await c.fetch("SELECT * FROM giveaways WHERE status = ANY($1::text[]) ORDER BY id", list(statuses))
        return [dict(r) for r in rows]


async def recent_giveaways(limit: int = 10):
    async with _pool.acquire() as c:
        rows = await c.fetch("SELECT * FROM giveaways ORDER BY id DESC LIMIT $1", limit)
        return [dict(r) for r in rows]


async def latest_active():
    async with _pool.acquire() as c:
        return _d(await c.fetchrow("SELECT * FROM giveaways WHERE status = 'active' ORDER BY id DESC LIMIT 1"))


async def set_published(gid: int, message_id: int):
    async with _pool.acquire() as c:
        await c.execute("UPDATE giveaways SET status = 'active', channel_message_id = $1 WHERE id = $2", message_id, gid)


async def add_participant(gid: int, user_id: int, username, name: str) -> bool:
    async with _pool.acquire() as c:
        res = await c.execute(
            "INSERT INTO participants (giveaway_id, user_id, username, name, joined_at) VALUES ($1,$2,$3,$4,$5) "
            "ON CONFLICT DO NOTHING",
            gid, user_id, username, name, int(time.time()),
        )
        return res.endswith(" 1")


async def is_participant(gid: int, user_id: int) -> bool:
    async with _pool.acquire() as c:
        return await c.fetchval(
            "SELECT 1 FROM participants WHERE giveaway_id = $1 AND user_id = $2", gid, user_id
        ) is not None


async def count_participants(gid: int) -> int:
    async with _pool.acquire() as c:
        return await c.fetchval("SELECT COUNT(*) FROM participants WHERE giveaway_id = $1", gid) or 0


async def recent_participants(gid: int, limit: int = 50):
    async with _pool.acquire() as c:
        rows = await c.fetch(
            "SELECT user_id, username, name FROM participants WHERE giveaway_id = $1 ORDER BY joined_at DESC LIMIT $2",
            gid, limit,
        )
        return [dict(r) for r in rows]


async def all_participants(gid: int):
    async with _pool.acquire() as c:
        rows = await c.fetch("SELECT user_id, username, name FROM participants WHERE giveaway_id = $1", gid)
        return [dict(r) for r in rows]


async def finish_giveaway(gid: int, winners: list[dict]):
    async with _pool.acquire() as c:
        async with c.transaction():
            await c.execute("DELETE FROM winners WHERE giveaway_id = $1", gid)
            for w in winners:
                await c.execute(
                    "INSERT INTO winners (giveaway_id, place, user_id, username, name) VALUES ($1,$2,$3,$4,$5)",
                    gid, w["place"], w["user_id"], w.get("username"), w.get("name"),
                )
            await c.execute("UPDATE giveaways SET status = 'finished' WHERE id = $1", gid)


async def get_winners(gid: int):
    async with _pool.acquire() as c:
        rows = await c.fetch(
            "SELECT place, user_id, username, name FROM winners WHERE giveaway_id = $1 ORDER BY place", gid
        )
        return [dict(r) for r in rows]
