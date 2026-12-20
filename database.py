import os
import time

import aiosqlite

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# DATA_DIR: по умолчанию папка проекта. На Render с Persistent Disk поставьте DATA_DIR=/data
DATA_DIR = os.getenv("DATA_DIR", BASE_DIR)
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "giveaways.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS giveaways (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prize TEXT NOT NULL,
    winners_count INTEGER NOT NULL,
    image_file_id TEXT,
    image_name TEXT,
    start_at INTEGER NOT NULL,
    end_at INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    channel_message_id INTEGER,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS participants (
    giveaway_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    username TEXT,
    name TEXT,
    joined_at INTEGER NOT NULL,
    PRIMARY KEY (giveaway_id, user_id)
);
CREATE TABLE IF NOT EXISTS winners (
    giveaway_id INTEGER NOT NULL,
    place INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    username TEXT,
    name TEXT,
    PRIMARY KEY (giveaway_id, place)
);
"""


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript(SCHEMA)
        await db.commit()


async def create_giveaway(prize, winners_count, image_file_id, image_name, start_at, end_at) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO giveaways (prize, winners_count, image_file_id, image_name, start_at, end_at, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'scheduled', ?)",
            (prize, winners_count, image_file_id, image_name, start_at, end_at, int(time.time())),
        )
        await db.commit()
        return cur.lastrowid


async def get_giveaway(gid: int):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM giveaways WHERE id = ?", (gid,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def list_by_status(statuses):
    q = ",".join("?" for _ in statuses)
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(f"SELECT * FROM giveaways WHERE status IN ({q}) ORDER BY id", tuple(statuses))
        return [dict(r) for r in await cur.fetchall()]


async def recent_giveaways(limit: int = 10):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM giveaways ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in await cur.fetchall()]


async def latest_active():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM giveaways WHERE status = 'active' ORDER BY id DESC LIMIT 1")
        row = await cur.fetchone()
        return dict(row) if row else None


async def set_published(gid: int, message_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE giveaways SET status = 'active', channel_message_id = ? WHERE id = ?",
            (message_id, gid),
        )
        await db.commit()


async def add_participant(gid: int, user_id: int, username: str | None, name: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT OR IGNORE INTO participants (giveaway_id, user_id, username, name, joined_at) VALUES (?, ?, ?, ?, ?)",
            (gid, user_id, username, name, int(time.time())),
        )
        await db.commit()
        return cur.rowcount > 0


async def is_participant(gid: int, user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT 1 FROM participants WHERE giveaway_id = ? AND user_id = ?", (gid, user_id)
        )
        return await cur.fetchone() is not None


async def count_participants(gid: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM participants WHERE giveaway_id = ?", (gid,))
        row = await cur.fetchone()
        return row[0] if row else 0


async def recent_participants(gid: int, limit: int = 50):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT user_id, username, name FROM participants WHERE giveaway_id = ? ORDER BY joined_at DESC LIMIT ?",
            (gid, limit),
        )
        return [dict(r) for r in await cur.fetchall()]


async def all_participants(gid: int):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT user_id, username, name FROM participants WHERE giveaway_id = ?", (gid,)
        )
        return [dict(r) for r in await cur.fetchall()]


async def finish_giveaway(gid: int, winners: list[dict]):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM winners WHERE giveaway_id = ?", (gid,))
        for w in winners:
            await db.execute(
                "INSERT INTO winners (giveaway_id, place, user_id, username, name) VALUES (?, ?, ?, ?, ?)",
                (gid, w["place"], w["user_id"], w.get("username"), w.get("name")),
            )
        await db.execute("UPDATE giveaways SET status = 'finished' WHERE id = ?", (gid,))
        await db.commit()


async def get_winners(gid: int):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT place, user_id, username, name FROM winners WHERE giveaway_id = ? ORDER BY place", (gid,)
        )
        return [dict(r) for r in await cur.fetchall()]
