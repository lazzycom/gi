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
CREATE TABLE IF NOT EXISTS auctions (
    id SERIAL PRIMARY KEY,
    prize TEXT NOT NULL,
    image_file_id TEXT,
    image_name TEXT,
    min_bid INTEGER NOT NULL,
    step INTEGER NOT NULL,
    start_at BIGINT NOT NULL,
    end_at BIGINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    channel_message_id BIGINT,
    created_at BIGINT NOT NULL,
    window_sec INTEGER NOT NULL DEFAULT 0
);
ALTER TABLE auctions ADD COLUMN IF NOT EXISTS window_sec INTEGER NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS bids (
    id SERIAL PRIMARY KEY,
    auction_id INTEGER NOT NULL,
    user_id BIGINT NOT NULL,
    username TEXT,
    name TEXT,
    amount INTEGER NOT NULL,
    charge_id TEXT UNIQUE NOT NULL,
    status TEXT NOT NULL,
    created_at BIGINT NOT NULL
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


# ============================ АУКЦИОНЫ ============================
async def create_auction(prize, image_file_id, image_name, min_bid, step, start_at, end_at, window_sec=0) -> int:
    async with _pool.acquire() as c:
        return await c.fetchval(
            "INSERT INTO auctions (prize, image_file_id, image_name, min_bid, step, start_at, end_at, status, created_at, window_sec) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7,'active',$8,$9) RETURNING id",
            prize, image_file_id, image_name, min_bid, step, start_at, end_at, int(time.time()), window_sec,
        )


async def get_auction(aid: int):
    async with _pool.acquire() as c:
        return _d(await c.fetchrow("SELECT * FROM auctions WHERE id = $1", aid))


async def set_auction_published(aid: int, message_id: int):
    async with _pool.acquire() as c:
        await c.execute("UPDATE auctions SET channel_message_id = $1 WHERE id = $2", message_id, aid)


async def auction_leader(aid: int):
    async with _pool.acquire() as c:
        return _d(await c.fetchrow(
            "SELECT * FROM bids WHERE auction_id = $1 AND status IN ('leading','won') ORDER BY amount DESC LIMIT 1", aid))


async def auction_bids(aid: int, limit: int = 20):
    async with _pool.acquire() as c:
        rows = await c.fetch(
            "SELECT user_id, username, name, amount, created_at FROM bids WHERE auction_id = $1 "
            "AND status IN ('leading','outbid','refunded','won') ORDER BY amount DESC LIMIT $2", aid, limit)
        return [dict(r) for r in rows]


async def place_bid(aid, user_id, username, name, amount, charge_id, now):
    """Атомарно принимает оплаченную ставку. Возвращает (ok, предыдущий_лидер, причина)."""
    async with _pool.acquire() as c:
        async with c.transaction():
            a = await c.fetchrow("SELECT * FROM auctions WHERE id = $1 FOR UPDATE", aid)
            if await c.fetchval("SELECT 1 FROM bids WHERE charge_id = $1", charge_id):
                return False, None, "dup"
            if not a or a["status"] != "active" or a["end_at"] <= now:
                return False, None, "closed"
            prev = await c.fetchrow("SELECT * FROM bids WHERE auction_id = $1 AND status = 'leading'", aid)
            need = a["min_bid"] if not prev else prev["amount"] + a["step"]
            if amount < need:
                return False, None, "low"
            if prev:
                await c.execute("UPDATE bids SET status = 'outbid' WHERE id = $1", prev["id"])
            await c.execute(
                "INSERT INTO bids (auction_id, user_id, username, name, amount, charge_id, status, created_at) "
                "VALUES ($1,$2,$3,$4,$5,$6,'leading',$7)", aid, user_id, username, name, amount, charge_id, now)
            if a["window_sec"]:  # режим «без лимита»: после каждой ставки заново N секунд на перебив
                await c.execute("UPDATE auctions SET end_at = $1 WHERE id = $2", now + a["window_sec"], aid)
            return True, (dict(prev) if prev else None), ""


async def set_bid_status(bid_id: int, status: str):
    async with _pool.acquire() as c:
        await c.execute("UPDATE bids SET status = $1 WHERE id = $2", status, bid_id)


async def bids_by_status(aid: int, status: str):
    async with _pool.acquire() as c:
        rows = await c.fetch("SELECT * FROM bids WHERE auction_id = $1 AND status = $2", aid, status)
        return [dict(r) for r in rows]


async def finish_auction(aid: int, now: int):
    async with _pool.acquire() as c:
        async with c.transaction():
            a = await c.fetchrow("UPDATE auctions SET status = 'finished' WHERE id = $1 AND status = 'active' AND end_at <= $2 RETURNING *", aid, now + 1)
            if not a:
                return None
            w = await c.fetchrow("SELECT * FROM bids WHERE auction_id = $1 AND status = 'leading'", aid)
            if w:
                await c.execute("UPDATE bids SET status = 'won' WHERE id = $1", w["id"])
                w = dict(w)
                w["status"] = "won"
            return dict(a), w


async def list_auctions_by_status(statuses):
    async with _pool.acquire() as c:
        rows = await c.fetch("SELECT * FROM auctions WHERE status = ANY($1::text[]) ORDER BY id", list(statuses))
        return [dict(r) for r in rows]


async def recent_auctions(limit: int = 5):
    async with _pool.acquire() as c:
        rows = await c.fetch("SELECT * FROM auctions ORDER BY id DESC LIMIT $1", limit)
        return [dict(r) for r in rows]
