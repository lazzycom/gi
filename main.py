"""
Klein Giveaways — Telegram bot + Mini App (FastAPI) для розыгрышей NFT-подарков.
Запуск: python main.py  (бот и веб-сервер стартуют одновременно через asyncio.gather)
"""
import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
import random
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

import uvicorn
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    WebAppInfo,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import database as db

# ============================ НАСТРОЙКИ ============================
# Всё можно задать через переменные окружения (на Render — вкладка Environment).
BOT_TOKEN = os.getenv("BOT_TOKEN", "")                       # токен от @BotFather
ADMIN_ID = 8883514557                                          # главный админ
EXTRA_ADMIN_IDS = os.getenv("EXTRA_ADMIN_IDS", "")            # доп. админы через запятую (необязательно)
CHANNEL_ID_RAW = os.getenv("CHANNEL_ID", "")                  # -100xxxxxxxxxx или @username канала
WEBAPP_URL = (os.getenv("WEBAPP_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
MINIAPP_SHORTNAME = os.getenv("MINIAPP_SHORTNAME", "")        # short name из BotFather /newapp (необязательно)
CHANNEL_URL_ENV = os.getenv("CHANNEL_URL", "")                # ссылка на канал для кнопки «Подписаться» (необязательно)
PORT = int(os.getenv("PORT", "8000"))
# ====================================================================

ADMIN_IDS = {ADMIN_ID} | {int(x) for x in EXTRA_ADMIN_IDS.replace(" ", "").split(",") if x.isdigit()}

if CHANNEL_ID_RAW.lstrip("-").isdigit():
    CHANNEL_ID: int | str = int(CHANNEL_ID_RAW)
else:
    CHANNEL_ID = CHANNEL_ID_RAW

try:
    KYIV = ZoneInfo("Europe/Kyiv")
except Exception:  # старые базы часовых поясов
    KYIV = ZoneInfo("Europe/Kiev")
MSK = ZoneInfo("Europe/Moscow")
# В каком часовом поясе админ вводит время (переменная INPUT_TZ: "MSK" по умолчанию или "KYIV")
INPUT_TZ_NAME = os.getenv("INPUT_TZ", "MSK").strip().upper()
INPUT_TZ = KYIV if INPUT_TZ_NAME in ("KYIV", "KIEV", "KYIV") else MSK
INPUT_TZ_LABEL = "Киеву" if INPUT_TZ is KYIV else "Москве (МСК)"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
UPLOAD_DIR = os.path.join(db.DATA_DIR, "static", "uploads") if db.DATA_DIR != BASE_DIR else os.path.join(STATIC_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(STATIC_DIR, exist_ok=True)
TEMPLATE_PATH = os.path.join(BASE_DIR, "templates", "index.html")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("klein")

bot = Bot(BOT_TOKEN or "000000:placeholder", default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher(storage=MemoryStorage())
scheduler = AsyncIOScheduler(timezone="UTC")
BOT_USERNAME = ""
_channel_url_cache: str | None = None


# ============================ УТИЛИТЫ ============================
def esc(s) -> str:
    return html.escape(str(s or ""))


def fmt_dt(ts: int) -> str:
    k = datetime.fromtimestamp(ts, KYIV)
    m = datetime.fromtimestamp(ts, MSK)
    if INPUT_TZ is KYIV:
        return f"{k:%d.%m.%Y %H:%M} (Киев) / {m:%H:%M} (МСК)"
    return f"{m:%d.%m.%Y %H:%M} (МСК) / {k:%H:%M} (Киев)"


def user_fullname(u: dict) -> str:
    return " ".join(x for x in [u.get("first_name"), u.get("last_name")] if x) or "Без имени"


def mention(u: dict) -> str:
    if u.get("username"):
        return "@" + esc(u["username"])
    return f'<a href="tg://user?id={u["user_id"]}">{esc(u.get("name") or "Участник")}</a>'


def miniapp_link(gid: int) -> str:
    if MINIAPP_SHORTNAME:
        return f"https://t.me/{BOT_USERNAME}/{MINIAPP_SHORTNAME}?startapp={gid}"
    return f"https://t.me/{BOT_USERNAME}?startapp={gid}"


def post_caption(g: dict) -> str:
    return (
        "🎁 <b>НОВЫЙ РОЗЫГРЫШ ОТ KLEIN GIVEAWAYS!</b>\n\n"
        f"🏆 Приз: <b>{esc(g['prize'])}</b>\n"
        f"👥 Призовых мест: <b>{g['winners_count']}</b>\n"
        f"⏰ Итоги: <b>{fmt_dt(g['end_at'])}</b>\n\n"
        "Нажми кнопку ниже, чтобы участвовать 👇"
    )


MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}


def finished_caption(g: dict, winners: list[dict], total: int) -> str:
    head = (
        "🏁 <b>РОЗЫГРЫШ ЗАВЕРШЁН!</b>\n\n"
        f"🏆 Приз: <b>{esc(g['prize'])}</b>\n"
        f"👥 Участников: <b>{total}</b>\n\n"
    )
    if not winners:
        return head + "😔 Никто не участвовал — победителей нет."
    lines, used = [], len(head) + 40
    for i, w in enumerate(winners):
        line = f"{MEDALS.get(w['place'], str(w['place']) + '.')} {mention(w)}"
        if used + len(line) + 1 > 950:
            lines.append(f"…и ещё {len(winners) - i}")
            break
        lines.append(line)
        used += len(line) + 1
    return head + "🎉 <b>Победители:</b>\n" + "\n".join(lines)


def channel_kb(gid: int, finished: bool) -> InlineKeyboardMarkup:
    text = "🏆 Посмотреть итоги" if finished else "🎉 Участвовать / Итоги"
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=text, url=miniapp_link(gid))]])


async def notify_admins(text: str):
    for aid in ADMIN_IDS:
        try:
            await bot.send_message(aid, text)
        except Exception as e:  # админ мог не запускать бота
            log.warning("notify admin %s failed: %s", aid, e)


# ============================ ПУБЛИКАЦИЯ / ИТОГИ ============================
async def publish_giveaway(gid: int):
    g = await db.get_giveaway(gid)
    if not g or g["status"] != "scheduled":
        return
    try:
        msg = await bot.send_photo(
            CHANNEL_ID, g["image_file_id"], caption=post_caption(g), reply_markup=channel_kb(gid, False)
        )
        await db.set_published(gid, msg.message_id)
        await notify_admins(f"✅ Розыгрыш #{gid} опубликован в канале.\n⏰ Итоги: {fmt_dt(g['end_at'])}")
    except Exception as e:
        log.exception("publish failed")
        await notify_admins(
            f"❌ Не удалось опубликовать розыгрыш #{gid}: <code>{esc(e)}</code>\n"
            "Проверьте CHANNEL_ID и что бот — админ канала с правом публикации."
        )


async def finish_giveaway(gid: int):
    g = await db.get_giveaway(gid)
    if not g or g["status"] != "active":
        return
    parts = await db.all_participants(gid)
    k = min(g["winners_count"], len(parts))
    chosen = random.sample(parts, k) if k else []
    winners = [
        {"place": i + 1, "user_id": p["user_id"], "username": p["username"], "name": p["name"]}
        for i, p in enumerate(chosen)
    ]
    await db.finish_giveaway(gid, winners)

    # 1) редактируем пост в канале
    try:
        await bot.edit_message_caption(
            chat_id=CHANNEL_ID,
            message_id=g["channel_message_id"],
            caption=finished_caption(g, winners, len(parts)),
            reply_markup=channel_kb(gid, True),
        )
    except Exception as e:
        log.exception("edit caption failed")
        await notify_admins(f"⚠️ Не удалось изменить пост розыгрыша #{gid}: <code>{esc(e)}</code>")

    # 2) уведомляем победителей
    failed = []
    for w in winners:
        try:
            await bot.send_message(
                w["user_id"],
                "🎉 <b>Поздравляем! Вы выиграли!</b>\n\n"
                f"🏆 Розыгрыш: <b>{esc(g['prize'])}</b>\n"
                f"{MEDALS.get(w['place'], '')} Место: <b>{w['place']}</b>\n\n"
                "Администратор скоро свяжется с вами для передачи приза.",
            )
        except Exception:
            failed.append(w)
        await asyncio.sleep(0.05)

    # 3) отчёт админам
    lines = [f"{w['place']}. {mention(w)} (<code>{w['user_id']}</code>)" for w in winners] or ["— победителей нет —"]
    report = (
        f"🏁 <b>Розыгрыш #{gid} завершён</b>\n"
        f"🏆 {esc(g['prize'])}\n👥 Участников: {len(parts)}\n\n<b>Победители:</b>\n" + "\n".join(lines)
    )
    if failed:
        report += "\n\n⚠️ Не удалось написать в личку (не запускали бота):\n" + "\n".join(
            mention(w) for w in failed
        )
    await notify_admins(report)


def schedule_publish(gid: int, ts: int):
    scheduler.add_job(
        publish_giveaway, "date", run_date=datetime.fromtimestamp(ts, timezone.utc),
        args=[gid], id=f"pub_{gid}", replace_existing=True, misfire_grace_time=3600,
    )


def schedule_finish(gid: int, ts: int):
    ts = max(ts, int(time.time()) + 15)
    scheduler.add_job(
        finish_giveaway, "date", run_date=datetime.fromtimestamp(ts, timezone.utc),
        args=[gid], id=f"fin_{gid}", replace_existing=True, misfire_grace_time=86400,
    )


async def restore_jobs():
    """После перезапуска сервера (Render) заново ставим задачи из БД."""
    now = int(time.time())
    for g in await db.list_by_status(("scheduled", "active")):
        if g["status"] == "scheduled":
            if g["start_at"] <= now:
                asyncio.create_task(publish_giveaway(g["id"]))
            else:
                schedule_publish(g["id"], g["start_at"])
        schedule_finish(g["id"], g["end_at"])
    for a in await db.list_auctions_by_status(("active",)):
        if a["end_at"] < NO_END:
            schedule_auction_finish(a["id"], a["end_at"])
    log.info("Jobs restored")


# ============================ ТЕКСТ ИНСТРУКЦИИ ДЛЯ АДМИНОВ ============================
def admin_help() -> str:
    return (
        "🔐 <b>Инструкция для админов — Klein Giveaways</b>\n"
        f"<i>Видна только админам. Ваш доступ: ID {ADMIN_ID}</i>\n\n"
        "<b>Команды</b>\n"
        "/create — создать розыгрыш\n"
        "/list — последние розыгрыши, аукционы и статусы\n"
        "/auction — создать аукцион (ставки в ⭐)\n"
        "/cancel — отменить создание\n"
        "/admin — эта инструкция\n\n"
        "<b>Как создать розыгрыш (/create)</b>\n"
        "1️⃣ Название приза (например: <i>Plush Pepe NFT</i>)\n"
        "2️⃣ Количество победителей — целое число больше 0\n"
        "3️⃣ Фото NFT — отправьте как <b>фото</b> (не файлом)\n"
        f"4️⃣ Время публикации: «Сейчас» или дата <code>ДД.ММ.ГГГГ ЧЧ:ММ</code> по {INPUT_TZ_LABEL}, например <code>20.12.2026 19:00</code>\n"
        "5️⃣ Длительность: 15 мин / 1 ч / 3 ч / 24 ч или своё значение в минутах\n"
        "6️⃣ Проверьте предпросмотр и нажмите «✅ Запустить»\n\n"
        "<b>Что происходит дальше</b>\n"
        "• В нужное время пост уходит в канал с кнопкой «Участвовать / Итоги»\n"
        "• По окончании бот сам выбирает победителей случайно, правит пост, пишет победителям в личку и присылает отчёт сюда\n\n"
        "<b>🔨 Как сделать аукцион (/auction)</b>\n"
        "1️⃣ Название лота\n"
        "2️⃣ Фото лота (как фото, не файлом)\n"
        "3️⃣ Стартовая ставка в ⭐ (например 10)\n"
        "4️⃣ Длительность: 1 ч / 3 ч / 24 ч, своё в минутах или ♾ «Без лимита»\n"
        "5️⃣ Предпросмотр → «✅ Запустить»: пост сразу уходит в канал\n"
        "• Участник жмёт «🔨 Сделать ставку», вписывает число ⭐ и оплачивает. Ставка всегда выше текущей минимум на 1 ⭐ (лидер 60 → можно от 61)\n"
        "• ♾ «Без лимита»: у аукциона нет конца, после каждой ставки идут 3 минуты на перебив. Если никто не перебил — лидер выигрывает\n"
        "• Звёзды списываются сразу. Когда ставку перебивают, предыдущему лидеру звёзды сами возвращаются\n"
        "• В конце побеждает самая высокая ставка: бот правит пост, пишет победителю и присылает вам отчёт. Приз отправляете вы\n"
        "• Баланс звёзд бота смотрите в @BotFather; условия вывода — в правилах Telegram\n\n"
        "<b>Важно</b>\n"
        "• Бот должен быть админом канала (публикация и редактирование сообщений)\n"
        "• Участвовать могут только подписчики канала\n"
        "• Победителям бот сможет написать, только если они хоть раз запускали бота; остальных он перечислит в отчёте — свяжитесь вручную\n"
        "• Приз победителям отправляете вы сами — бот подарки не передаёт\n"
        "• Не делитесь токеном бота и этой инструкцией с посторонними"
    )


# ============================ БОТ: АДМИН-ПАНЕЛЬ ============================
class Create(StatesGroup):
    prize = State()
    winners = State()
    photo = State()
    start_choice = State()
    start_time = State()
    duration = State()
    duration_custom = State()
    confirm = State()


admin_router = Router()
admin_router.message.filter(F.from_user.id.in_(ADMIN_IDS), F.chat.type == "private")
admin_router.callback_query.filter(F.from_user.id.in_(ADMIN_IDS))
user_router = Router()


def parse_dt(text: str) -> int | None:
    try:
        d = datetime.strptime(text.strip(), "%d.%m.%Y %H:%M").replace(tzinfo=INPUT_TZ)
        return int(d.timestamp())
    except ValueError:
        return None


@admin_router.message(Command("admin", "help"))
async def cmd_admin(message: Message):
    await message.answer(admin_help())


@admin_router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Отменено. Для нового розыгрыша — /create")


@admin_router.message(Command("list"))
async def cmd_list(message: Message):
    items = await db.recent_giveaways(10)
    auctions = await db.recent_auctions(5)
    if not items and not auctions:
        await message.answer("Розыгрышей и аукционов пока нет. Создайте первый: /create или /auction")
        return
    names = {"scheduled": "⏳ запланирован", "active": "🟢 идёт", "finished": "🏁 завершён"}
    lines = []
    for g in items:
        n = await db.count_participants(g["id"])
        lines.append(f"<b>#{g['id']}</b> {esc(g['prize'])}\n{names.get(g['status'], g['status'])} • 👥 {n} • до {fmt_dt(g['end_at'])}")
    for a in auctions:
        lead = await db.auction_leader(a["id"])
        st = "🟢 идёт" if a["status"] == "active" else "🏁 завершён"
        lines.append(f"🔨 <b>Аукцион #{a['id']}</b> {esc(a['prize'])}\n{st} • " + (f"лидер {lead['amount']} ⭐" if lead else "ставок нет") + f" • до {auction_end_text(a)}")
    await message.answer("\n\n".join(lines))


@admin_router.message(Command("create"))
async def cmd_create(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(Create.prize)
    await message.answer("🎁 <b>Шаг 1/5.</b> Введите название NFT или описание розыгрыша\n(например: <i>Plush Pepe NFT</i>)\n\nОтмена: /cancel")


@admin_router.message(Create.prize, F.text)
async def st_prize(message: Message, state: FSMContext):
    text = message.text.strip()
    if not text or len(text) > 200:
        await message.answer("Введите текст до 200 символов.")
        return
    await state.update_data(prize=text)
    await state.set_state(Create.winners)
    await message.answer("👥 <b>Шаг 2/5.</b> Сколько будет победителей? (целое число, например 1, 3, 5)")


@admin_router.message(Create.winners, F.text)
async def st_winners(message: Message, state: FSMContext):
    t = message.text.strip()
    if not t.isdigit() or int(t) < 1 or int(t) > 100:
        await message.answer("❗ Введите целое число от 1 до 100.")
        return
    await state.update_data(winners=int(t))
    await state.set_state(Create.photo)
    await message.answer("🖼 <b>Шаг 3/5.</b> Отправьте фото NFT-подарка (как фото, не файлом).")


@admin_router.message(Create.photo, F.photo)
async def st_photo(message: Message, state: FSMContext):
    photo = message.photo[-1]
    name = f"{uuid.uuid4().hex}.jpg"
    path = os.path.join(UPLOAD_DIR, name)
    await bot.download(photo, destination=path)
    await state.update_data(file_id=photo.file_id, image_name=name)
    await state.set_state(Create.start_choice)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🚀 Сейчас", callback_data="start:now"),
        InlineKeyboardButton(text="🗓 Указать время", callback_data="start:custom"),
    ]])
    await message.answer("⏱ <b>Шаг 4/5.</b> Когда опубликовать пост в канале?", reply_markup=kb)


@admin_router.message(Create.photo)
async def st_photo_bad(message: Message):
    await message.answer("❗ Нужно отправить именно фотографию.")


@admin_router.callback_query(Create.start_choice, F.data == "start:now")
async def cb_start_now(cb: CallbackQuery, state: FSMContext):
    await state.update_data(start_mode="now", start_ts=None)
    await cb.answer()
    await ask_duration(cb.message, state)


@admin_router.callback_query(Create.start_choice, F.data == "start:custom")
async def cb_start_custom(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Create.start_time)
    await cb.answer()
    await cb.message.answer(
        f"Введите дату и время публикации по {INPUT_TZ_LABEL} в формате <code>ДД.ММ.ГГГГ ЧЧ:ММ</code>\nнапример <code>20.12.2026 19:00</code>"
    )


@admin_router.message(Create.start_time, F.text)
async def st_start_time(message: Message, state: FSMContext):
    ts = parse_dt(message.text)
    if ts is None:
        await message.answer("❗ Неверный формат. Пример: <code>20.12.2026 19:00</code>")
        return
    if ts <= int(time.time()):
        await message.answer("❗ Это время уже прошло. Укажите время в будущем.")
        return
    await state.update_data(start_mode="custom", start_ts=ts)
    await ask_duration(message, state)


async def ask_duration(message: Message, state: FSMContext):
    await state.set_state(Create.duration)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="15 минут", callback_data="dur:15"),
         InlineKeyboardButton(text="1 час", callback_data="dur:60")],
        [InlineKeyboardButton(text="3 часа", callback_data="dur:180"),
         InlineKeyboardButton(text="24 часа", callback_data="dur:1440")],
        [InlineKeyboardButton(text="✏️ Своё время (в минутах)", callback_data="dur:custom")],
    ])
    await message.answer("⏳ <b>Шаг 5/5.</b> Сколько длится розыгрыш?", reply_markup=kb)


@admin_router.callback_query(Create.duration, F.data.startswith("dur:"))
async def cb_duration(cb: CallbackQuery, state: FSMContext):
    val = cb.data.split(":")[1]
    await cb.answer()
    if val == "custom":
        await state.set_state(Create.duration_custom)
        await cb.message.answer("Введите длительность в минутах числом (например: <code>90</code>)")
        return
    await state.update_data(duration=int(val))
    await show_preview(cb.message, state)


@admin_router.message(Create.duration_custom, F.text)
async def st_duration_custom(message: Message, state: FSMContext):
    t = message.text.strip()
    if not t.isdigit() or int(t) < 1 or int(t) > 525600:
        await message.answer("❗ Введите целое число минут (от 1 до 525600).")
        return
    await state.update_data(duration=int(t))
    await show_preview(message, state)


async def show_preview(target: Message, state: FSMContext):
    d = await state.get_data()
    now = int(time.time())
    start = now if d["start_mode"] == "now" else d["start_ts"]
    end = start + d["duration"] * 60
    g = {"prize": d["prize"], "winners_count": d["winners"], "end_at": end}
    caption = (
        post_caption(g)
        + "\n\n— — — — —\n👁 <b>Предпросмотр</b>\n"
        + f"▶️ Старт: {'сразу после подтверждения' if d['start_mode'] == 'now' else fmt_dt(start)}\n"
        + f"🏁 Конец: {fmt_dt(end)}"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Запустить", callback_data="launch"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="abort"),
    ]])
    await state.set_state(Create.confirm)
    await target.answer_photo(d["file_id"], caption=caption, reply_markup=kb)


@admin_router.callback_query(Create.confirm, F.data == "abort")
async def cb_abort(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await cb.answer("Отменено")
    try:
        await cb.message.edit_reply_markup()
    except Exception:
        pass
    await cb.message.answer("❌ Создание розыгрыша отменено.")


@admin_router.callback_query(Create.confirm, F.data == "launch")
async def cb_launch(cb: CallbackQuery, state: FSMContext):
    d = await state.get_data()
    await state.clear()
    now = int(time.time())
    start = now if d["start_mode"] == "now" else max(d["start_ts"], now)
    end = start + d["duration"] * 60
    gid = await db.create_giveaway(d["prize"], d["winners"], d["file_id"], d["image_name"], start, end)
    await cb.answer("Запускаю…")
    try:
        await cb.message.edit_reply_markup()
    except Exception:
        pass
    schedule_finish(gid, end)
    if start <= now + 1:
        await publish_giveaway(gid)
        await cb.message.answer(f"🚀 Розыгрыш #{gid} запущен!")
    else:
        schedule_publish(gid, start)
        await cb.message.answer(f"✅ Розыгрыш #{gid} запланирован на {fmt_dt(start)}")


# ============================ БОТ: ОБЫЧНЫЕ ПОЛЬЗОВАТЕЛИ ============================
def open_kb(gid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎁 Открыть розыгрыш", web_app=WebAppInfo(url=f"{WEBAPP_URL}/?giveaway_id={gid}"))
    ]])


@user_router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, state: FSMContext):
    arg = (command.args or "").strip()
    if arg.startswith("a") and arg[1:].isdigit():
        await show_auction(message, state, int(arg[1:]))
        return
    gid = int(arg) if arg.isdigit() else None
    if gid is None:
        g = await db.latest_active()
        gid = g["id"] if g else None
    if gid is None:
        await message.answer("👋 Привет! Это бот <b>Klein Giveaways</b>.\nСейчас активных розыгрышей нет — следите за каналом!")
        return
    await message.answer("👋 Привет! Нажмите кнопку, чтобы открыть розыгрыш:", reply_markup=open_kb(gid))


@user_router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer("Участвуйте в розыгрышах NFT-подарков от Klein Giveaways: нажмите кнопку под постом в канале.")


# ============================ FASTAPI (Mini App + API) ============================
app = FastAPI(title="Klein Giveaways")
app.mount("/static/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def verify_init_data(init_data: str) -> dict | None:
    """Проверка подписи Telegram WebApp initData."""
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        recv_hash = pairs.pop("hash", None)
        if not recv_hash or "user" not in pairs:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, recv_hash):
            return None
        if time.time() - int(pairs.get("auth_date", "0")) > 3 * 86400:
            return None
        return json.loads(pairs["user"])
    except Exception:
        return None


def auth(request: Request) -> dict:
    user = verify_init_data(request.headers.get("X-Init-Data", ""))
    if not user:
        raise HTTPException(status_code=401, detail="Откройте розыгрыш через Telegram")
    return user


def public_user(u: dict) -> dict:
    return {"user_id": u["user_id"], "username": u.get("username"), "name": u.get("name") or "Участник"}


async def is_subscribed(user_id: int) -> bool:
    m = await bot.get_chat_member(CHANNEL_ID, user_id)
    status = getattr(m.status, "value", m.status)
    if status in ("member", "administrator", "creator"):
        return True
    if status == "restricted" and getattr(m, "is_member", False):
        return True
    return False


async def get_channel_url() -> str:
    global _channel_url_cache
    if CHANNEL_URL_ENV:
        return CHANNEL_URL_ENV
    if _channel_url_cache:
        return _channel_url_cache
    try:
        chat = await bot.get_chat(CHANNEL_ID)
        if chat.username:
            _channel_url_cache = f"https://t.me/{chat.username}"
        elif chat.invite_link:
            _channel_url_cache = chat.invite_link
        else:
            _channel_url_cache = await bot.export_chat_invite_link(CHANNEL_ID)
    except Exception as e:
        log.warning("channel url failed: %s", e)
        if isinstance(CHANNEL_ID, str) and CHANNEL_ID.startswith("@"):
            _channel_url_cache = f"https://t.me/{CHANNEL_ID[1:]}"
        else:
            _channel_url_cache = ""
    return _channel_url_cache or ""


@app.get("/")
async def index():
    return FileResponse(TEMPLATE_PATH, headers={"Cache-Control": "no-store"})


@app.get("/health")
async def health():
    return {"ok": True, "time": int(time.time())}


@app.get("/api/giveaway/{gid}")
async def api_giveaway(gid: int, request: Request):
    user = auth(request)
    g = await db.get_giveaway(gid)
    if not g:
        raise HTTPException(status_code=404, detail="Розыгрыш не найден")
    winners = await db.get_winners(gid) if g["status"] == "finished" else []
    parts = await db.recent_participants(gid, 50)
    return {
        "id": g["id"],
        "prize": g["prize"],
        "winners_count": g["winners_count"],
        "image_url": f"/static/uploads/{g['image_name']}" if g["image_name"] else f"/api/giveaway/{gid}/image",
        "status": g["status"],
        "start_at": g["start_at"],
        "end_at": g["end_at"],
        "server_time": int(time.time()),
        "participants_count": await db.count_participants(gid),
        "joined": await db.is_participant(gid, user["id"]),
        "is_winner": any(w["user_id"] == user["id"] for w in winners),
        "winners": [public_user(w) | {"place": w["place"]} for w in winners],
        "participants": [public_user(p) for p in parts],
    }


@app.post("/api/giveaway/{gid}/join")
async def api_join(gid: int, request: Request):
    user = auth(request)
    g = await db.get_giveaway(gid)
    if not g:
        raise HTTPException(status_code=404, detail="Розыгрыш не найден")
    now = time.time()
    if g["status"] != "active" or now >= g["end_at"]:
        return {"ok": False, "error": "closed", "message": "Розыгрыш не принимает участников"}
    try:
        subscribed = await is_subscribed(user["id"])
    except Exception as e:
        log.warning("get_chat_member failed: %s", e)
        await notify_admins(f"⚠️ Не удалось проверить подписку: <code>{esc(e)}</code>\nПроверьте CHANNEL_ID и что бот — админ канала.")
        return {"ok": False, "error": "check_failed", "message": "Не удалось проверить подписку. Попробуйте позже."}
    if not subscribed:
        return {"ok": False, "error": "not_subscribed", "channel_url": await get_channel_url()}
    name = user_fullname({"first_name": user.get("first_name"), "last_name": user.get("last_name")})
    await db.add_participant(gid, user["id"], user.get("username"), name)
    return {"ok": True, "participants_count": await db.count_participants(gid)}


@app.get("/api/giveaway/{gid}/image")
async def api_image(gid: int):
    """Запасной вариант: если файла нет на диске (перезапуск), заново скачиваем из Telegram по file_id."""
    g = await db.get_giveaway(gid)
    if not g:
        raise HTTPException(status_code=404)
    name = g["image_name"] or f"{uuid.uuid4().hex}.jpg"
    path = os.path.join(UPLOAD_DIR, name)
    if not os.path.exists(path):
        try:
            await bot.download(g["image_file_id"], destination=path)
        except Exception:
            raise HTTPException(status_code=404)
    return FileResponse(path, media_type="image/jpeg")


# ============================ АУКЦИОН ============================
BID_STEP = 1  # ставка должна быть минимум на 1 ⭐ выше текущей
NO_END = 4102444800  # «конца пока нет» (режим без лимита до первой ставки)
CHAIN_SECONDS = 180  # режим без лимита: 3 минуты на перебив


def fmt_t(ts: int) -> str:
    return f"{datetime.fromtimestamp(ts, INPUT_TZ):%H:%M:%S} ({'Киев' if INPUT_TZ is KYIV else 'МСК'})"


def auction_end_text(a: dict) -> str:
    if a.get("window_sec") and a["end_at"] >= NO_END:
        return f"без лимита — {a['window_sec'] // 60} мин на перебив после каждой ставки"
    return fmt_dt(a["end_at"])


def auction_link(aid: int) -> str:
    if MINIAPP_SHORTNAME:
        return f"https://t.me/{BOT_USERNAME}/{MINIAPP_SHORTNAME}?startapp=a{aid}"
    return f"https://t.me/{BOT_USERNAME}?start=a{aid}"


def need_bid(a: dict, leader: dict | None) -> int:
    return a["min_bid"] if not leader else leader["amount"] + a["step"]


def auction_caption(a: dict, leader: dict | None, finished: bool = False) -> str:
    if finished:
        res = f"🥇 Победитель: {mention(leader)} — <b>{leader['amount']} ⭐</b>" if leader else "😔 Ставок не было."
        return f"🏁 <b>АУКЦИОН ЗАВЕРШЁН!</b>\n\n🏆 Лот: <b>{esc(a['prize'])}</b>\n{res}"
    lead = f"🔥 Лидер: {mention(leader)} — <b>{leader['amount']} ⭐</b>" if leader else "🔥 Ставок пока нет"
    if a.get("window_sec"):
        tail = (f"⏳ Лидер выиграет, если никто не перебьёт до <b>{fmt_t(a['end_at'])}</b>" if leader
                else f"⏱ Время не ограничено: после каждой ставки <b>{a['window_sec'] // 60} мин</b> на перебив")
    else:
        tail = f"⏰ Конец: <b>{fmt_dt(a['end_at'])}</b>"
    return (
        "🔨 <b>АУКЦИОН ОТ KLEIN GIVEAWAYS!</b>\n\n"
        f"🏆 Лот: <b>{esc(a['prize'])}</b>\n"
        f"💰 Стартовая ставка: <b>{a['min_bid']} ⭐</b>\n"
        f"{lead}\n"
        f"{tail}\n\n"
        "Ставки — в Mini App по кнопке ниже 👇"
    )


def auction_kb(aid: int, finished: bool) -> InlineKeyboardMarkup:
    text = "🏁 Итоги" if finished else "🔨 Сделать ставку"
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=text, url=auction_link(aid))]])


def schedule_auction_finish(aid: int, ts: int):
    ts = max(ts, int(time.time()) + 15)
    scheduler.add_job(
        finish_auction_job, "date", run_date=datetime.fromtimestamp(ts, timezone.utc),
        args=[aid], id=f"afin_{aid}", replace_existing=True, misfire_grace_time=86400,
    )


async def update_auction_post(aid: int):
    a = await db.get_auction(aid)
    if not a or not a["channel_message_id"]:
        return
    try:
        await bot.edit_message_caption(
            chat_id=CHANNEL_ID, message_id=a["channel_message_id"],
            caption=auction_caption(a, await db.auction_leader(aid), finished=a["status"] == "finished"),
            reply_markup=auction_kb(aid, a["status"] == "finished"),
        )
    except Exception as e:
        if "not modified" not in str(e):
            log.warning("auction post edit failed: %s", e)


async def refund_stars(user_id: int, charge_id: str) -> bool:
    try:
        await bot.refund_star_payment(user_id=user_id, telegram_payment_charge_id=charge_id)
        return True
    except Exception as e:
        log.warning("refund failed: %s", e)
        return False


async def refund_bid(b: dict) -> bool:
    if await refund_stars(b["user_id"], b["charge_id"]):
        await db.set_bid_status(b["id"], "refunded")
        return True
    return False


async def handle_paid_bid(user_id: int, username, name: str, aid: int, amount: int, charge_id: str) -> str:
    """Оплаченная ставка: 'ok' | 'low' | 'closed' | 'dup'."""
    ok, prev, reason = await db.place_bid(aid, user_id, username, name, amount, charge_id, int(time.time()))
    if reason == "dup":
        return "dup"
    if not ok:
        if not await refund_stars(user_id, charge_id):
            await notify_admins(f"⚠️ Не удалось вернуть {amount} ⭐ пользователю <code>{user_id}</code> (аукцион #{aid}). Charge: <code>{esc(charge_id)}</code>")
        return reason
    a = await db.get_auction(aid)
    if a.get("window_sec"):
        schedule_auction_finish(aid, a["end_at"])
    if prev:
        if await refund_bid(prev):
            try:
                await bot.send_message(prev["user_id"], f"⚠️ Вашу ставку <b>{prev['amount']} ⭐</b> в аукционе «{esc(a['prize'])}» перебили. Звёзды возвращены. Можно поставить больше!")
            except Exception:
                pass
        else:
            await notify_admins(f"⚠️ Не удалось вернуть {prev['amount']} ⭐ пользователю <code>{prev['user_id']}</code> (аукцион #{aid}). Charge: <code>{esc(prev['charge_id'])}</code>")
    await update_auction_post(aid)
    return "ok"


async def finish_auction_job(aid: int):
    res = await db.finish_auction(aid, int(time.time()))
    if not res:
        return
    a, winner = res
    for b in await db.bids_by_status(aid, "outbid"):  # добиваем невозвращённые
        await refund_bid(b)
    await update_auction_post(aid)
    if winner:
        try:
            await bot.send_message(
                winner["user_id"],
                f"🎉 <b>Поздравляем! Вы выиграли аукцион!</b>\n\n🏆 Лот: <b>{esc(a['prize'])}</b>\n💰 Ваша ставка: <b>{winner['amount']} ⭐</b>\n\nАдминистратор скоро свяжется с вами для передачи приза.",
            )
            notified = ""
        except Exception:
            notified = "\n⚠️ Не удалось написать в личку — свяжитесь вручную."
        await notify_admins(f"🏁 <b>Аукцион #{aid} завершён</b>\n🏆 {esc(a['prize'])}\n🥇 {mention(winner)} (<code>{winner['user_id']}</code>) — <b>{winner['amount']} ⭐</b>{notified}")
    else:
        await notify_admins(f"🏁 Аукцион #{aid} («{esc(a['prize'])}») завершён — ставок не было.")


async def publish_auction(aid: int):
    a = await db.get_auction(aid)
    msg = await bot.send_photo(CHANNEL_ID, a["image_file_id"], caption=auction_caption(a, None), reply_markup=auction_kb(aid, False))
    await db.set_auction_published(aid, msg.message_id)


# ---------- админ: создание аукциона ----------
class Auc(StatesGroup):
    prize = State()
    photo = State()
    min_bid = State()
    duration = State()
    duration_custom = State()
    confirm = State()


@admin_router.message(Command("auction"))
async def cmd_auction(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(Auc.prize)
    await message.answer("🔨 <b>Аукцион. Шаг 1/4.</b> Введите название лота\n\nОтмена: /cancel")


@admin_router.message(Auc.prize, F.text)
async def auc_prize(message: Message, state: FSMContext):
    t = message.text.strip()
    if not t or len(t) > 200:
        await message.answer("Введите текст до 200 символов.")
        return
    await state.update_data(prize=t)
    await state.set_state(Auc.photo)
    await message.answer("🖼 <b>Шаг 2/4.</b> Отправьте фото лота (как фото, не файлом).")


@admin_router.message(Auc.photo, F.photo)
async def auc_photo(message: Message, state: FSMContext):
    photo = message.photo[-1]
    name = f"{uuid.uuid4().hex}.jpg"
    await bot.download(photo, destination=os.path.join(UPLOAD_DIR, name))
    await state.update_data(file_id=photo.file_id, image_name=name)
    await state.set_state(Auc.min_bid)
    await message.answer("💰 <b>Шаг 3/4.</b> Стартовая ставка в ⭐ (целое число, например 10)")


@admin_router.message(Auc.photo)
async def auc_photo_bad(message: Message):
    await message.answer("❗ Нужно отправить именно фотографию.")


@admin_router.message(Auc.min_bid, F.text)
async def auc_min(message: Message, state: FSMContext):
    t = message.text.strip()
    if not t.isdigit() or not (1 <= int(t) <= 100000):
        await message.answer("❗ Введите целое число от 1 до 100000.")
        return
    await state.update_data(min_bid=int(t))
    await state.set_state(Auc.duration)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="1 час", callback_data="adur:60"),
         InlineKeyboardButton(text="3 часа", callback_data="adur:180"),
         InlineKeyboardButton(text="24 часа", callback_data="adur:1440")],
        [InlineKeyboardButton(text="✏️ Своё время (в минутах)", callback_data="adur:custom")],
        [InlineKeyboardButton(text="♾ Без лимита (3 мин на перебив)", callback_data="adur:chain")],
    ])
    await message.answer("⏳ <b>Шаг 4/4.</b> Сколько длится аукцион?\n♾ «Без лимита»: после каждой ставки 3 минуты на перебив; если никто не перебил — лидер выигрывает.", reply_markup=kb)


@admin_router.callback_query(Auc.duration, F.data.startswith("adur:"))
async def auc_duration_cb(cb: CallbackQuery, state: FSMContext):
    val = cb.data.split(":")[1]
    await cb.answer()
    if val == "custom":
        await state.set_state(Auc.duration_custom)
        await cb.message.answer("Введите длительность в минутах числом (например: <code>90</code>)")
        return
    if val == "chain":
        await state.update_data(duration=0, window=CHAIN_SECONDS)
    else:
        await state.update_data(duration=int(val), window=0)
    await auc_preview(cb.message, state)


@admin_router.message(Auc.duration_custom, F.text)
async def auc_duration_text(message: Message, state: FSMContext):
    t = message.text.strip()
    if not t.isdigit() or not (1 <= int(t) <= 525600):
        await message.answer("❗ Введите целое число минут (от 1 до 525600).")
        return
    await state.update_data(duration=int(t), window=0)
    await auc_preview(message, state)


async def auc_preview(target: Message, state: FSMContext):
    d = await state.get_data()
    end = int(time.time()) + d["duration"] * 60 if d["duration"] else NO_END
    a = {"prize": d["prize"], "min_bid": d["min_bid"], "step": BID_STEP, "end_at": end, "window_sec": d.get("window", 0)}
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Запустить", callback_data="alaunch"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="aabort"),
    ]])
    await state.set_state(Auc.confirm)
    await target.answer_photo(d["file_id"], caption=auction_caption(a, None) + "\n\n— — —\n👁 <b>Предпросмотр</b> (старт сразу после подтверждения)", reply_markup=kb)


@admin_router.callback_query(Auc.confirm, F.data == "aabort")
async def auc_abort(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await cb.answer("Отменено")
    try:
        await cb.message.edit_reply_markup()
    except Exception:
        pass
    await cb.message.answer("❌ Создание аукциона отменено.")


@admin_router.callback_query(Auc.confirm, F.data == "alaunch")
async def auc_launch(cb: CallbackQuery, state: FSMContext):
    d = await state.get_data()
    await state.clear()
    await cb.answer("Запускаю…")
    try:
        await cb.message.edit_reply_markup()
    except Exception:
        pass
    now = int(time.time())
    window = d.get("window", 0)
    end = now + d["duration"] * 60 if d["duration"] else NO_END
    aid = await db.create_auction(d["prize"], d["file_id"], d["image_name"], d["min_bid"], BID_STEP, now, end, window)
    try:
        await publish_auction(aid)
    except Exception as e:
        log.exception("auction publish failed")
        await cb.message.answer(f"❌ Не удалось опубликовать аукцион: <code>{esc(e)}</code>\nПроверьте CHANNEL_ID и права бота в канале.")
        return
    if window:
        await cb.message.answer(f"🔨 Аукцион #{aid} запущен без лимита! Таймер ({window // 60} мин) стартует после первой ставки и обновляется после каждой новой.")
    else:
        schedule_auction_finish(aid, end)
        await cb.message.answer(f"🔨 Аукцион #{aid} запущен! Итоги: {fmt_dt(end)}")


# ---------- участники: ставка в чате с ботом ----------
class Bid(StatesGroup):
    amount = State()


async def show_auction(message: Message, state: FSMContext, aid: int):
    a = await db.get_auction(aid)
    if not a:
        await message.answer("Аукцион не найден.")
        return
    leader = await db.auction_leader(aid)
    if a["status"] != "active" or time.time() >= a["end_at"]:
        await message.answer(auction_caption(a, leader, finished=True))
        return
    need = need_bid(a, leader)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔨 Открыть в Mini App", web_app=WebAppInfo(url=f"{WEBAPP_URL}/?auction_id={aid}"))
    ]])
    await state.set_state(Bid.amount)
    await state.update_data(aid=aid)
    await message.answer(
        f"🔨 <b>{esc(a['prize'])}</b>\n"
        + (f"🔥 Лидер: <b>{leader['amount']} ⭐</b>\n" if leader else "Ставок пока нет.\n")
        + f"⏰ Конец: {auction_end_text(a)}\n\n"
        f"Отправьте число — вашу ставку в ⭐ (минимум <b>{need}</b>) — или откройте Mini App.",
        reply_markup=kb,
    )


@user_router.message(Bid.amount, F.text)
async def bid_amount(message: Message, state: FSMContext):
    aid = (await state.get_data()).get("aid")
    t = message.text.strip()
    a = await db.get_auction(aid) if aid else None
    if not a or a["status"] != "active" or time.time() >= a["end_at"]:
        await state.clear()
        await message.answer("Аукцион уже завершён.")
        return
    if not t.isdigit() or int(t) > 100000:
        await message.answer("❗ Отправьте целое число звёзд, например <code>25</code>.")
        return
    need = need_bid(a, await db.auction_leader(aid))
    if int(t) < need:
        await message.answer(f"❗ Ставка должна быть не меньше <b>{need} ⭐</b>.")
        return
    amount = int(t)
    await message.answer_invoice(
        title=f"Ставка: {a['prize']}"[:32], description=f"Ставка {amount} ⭐ в аукционе «{a['prize']}»"[:250],
        payload=f"bid:{aid}:{amount}", currency="XTR", prices=[LabeledPrice(label="Ставка", amount=amount)],
    )


# ---------- оплата (общая для бота и Mini App) ----------
def parse_bid_payload(payload: str):
    try:
        kind, aid, amount = payload.split(":")
        return (int(aid), int(amount)) if kind == "bid" else None
    except Exception:
        return None


@user_router.pre_checkout_query()
async def pre_checkout(q: PreCheckoutQuery):
    parsed = parse_bid_payload(q.invoice_payload)
    ok, err = False, "Ставка устарела. Звёзды не списаны."
    if parsed:
        aid, amount = parsed
        a = await db.get_auction(aid)
        if a and a["status"] == "active" and time.time() < a["end_at"]:
            if amount >= need_bid(a, await db.auction_leader(aid)):
                ok = True
            else:
                err = "Вашу ставку уже перебили. Звёзды не списаны — поставьте больше."
        else:
            err = "Аукцион завершён. Звёзды не списаны."
    await q.answer(ok=ok, error_message=None if ok else err)


@user_router.message(F.successful_payment)
async def on_paid(message: Message, state: FSMContext):
    sp = message.successful_payment
    parsed = parse_bid_payload(sp.invoice_payload)
    if not parsed:
        return
    aid, amount = parsed
    u = message.from_user
    name = user_fullname({"first_name": u.first_name, "last_name": u.last_name})
    res = await handle_paid_bid(u.id, u.username, name, aid, amount, sp.telegram_payment_charge_id)
    if res == "ok":
        await message.answer(f"✅ Ставка <b>{amount} ⭐</b> принята — вы лидер! Если вас перебьют, звёзды вернутся автоматически.")
    elif res in ("low", "closed"):
        await message.answer("⚠️ Ставка не прошла: её успели перебить или аукцион закончился. Звёзды возвращены.")
    await state.clear()


# ---------- Mini App API ----------
async def auction_payload(a: dict, user_id: int) -> dict:
    leader = await db.auction_leader(a["id"])
    bids = await db.auction_bids(a["id"], 20)
    return {
        "id": a["id"], "prize": a["prize"], "status": a["status"], "kind": "auction",
        "image_url": f"/static/uploads/{a['image_name']}" if a["image_name"] else f"/api/auction/{a['id']}/image",
        "min_bid": a["min_bid"], "need": need_bid(a, leader), "end_at": a["end_at"], "window_sec": a["window_sec"], "server_time": int(time.time()),
        "leader": public_user(leader) | {"amount": leader["amount"]} if leader else None,
        "i_lead": bool(leader and leader["user_id"] == user_id),
        "is_winner": a["status"] == "finished" and bool(leader and leader["user_id"] == user_id),
        "bids": [public_user(b) | {"amount": b["amount"]} for b in bids],
    }


@app.get("/api/auction/{aid}")
async def api_auction(aid: int, request: Request):
    user = auth(request)
    a = await db.get_auction(aid)
    if not a:
        raise HTTPException(status_code=404, detail="Аукцион не найден")
    return await auction_payload(a, user["id"])


@app.post("/api/auction/{aid}/invoice")
async def api_auction_invoice(aid: int, request: Request):
    user = auth(request)
    a = await db.get_auction(aid)
    if not a:
        raise HTTPException(status_code=404, detail="Аукцион не найден")
    if a["status"] != "active" or time.time() >= a["end_at"]:
        return {"ok": False, "error": "closed", "message": "Аукцион завершён"}
    try:
        amount = int((await request.json()).get("amount"))
    except Exception:
        return {"ok": False, "error": "bad", "message": "Введите целое число звёзд"}
    need = need_bid(a, await db.auction_leader(aid))
    if amount > 100000:
        return {"ok": False, "error": "bad", "message": "Слишком большая ставка"}
    if amount < need:
        return {"ok": False, "error": "low", "need": need, "message": f"Минимальная ставка сейчас — {need} ⭐"}
    link = await bot.create_invoice_link(
        title=f"Ставка: {a['prize']}"[:32], description=f"Ставка {amount} ⭐ в аукционе «{a['prize']}»"[:250],
        payload=f"bid:{aid}:{amount}", currency="XTR", prices=[LabeledPrice(label="Ставка", amount=amount)],
    )
    return {"ok": True, "link": link}


@app.get("/api/auction/{aid}/image")
async def api_auction_image(aid: int):
    a = await db.get_auction(aid)
    if not a:
        raise HTTPException(status_code=404)
    path = os.path.join(UPLOAD_DIR, a["image_name"] or f"{uuid.uuid4().hex}.jpg")
    if not os.path.exists(path):
        try:
            await bot.download(a["image_file_id"], destination=path)
        except Exception:
            raise HTTPException(status_code=404)
    return FileResponse(path, media_type="image/jpeg")


# ============================ ЗАПУСК ============================
async def main():
    global BOT_USERNAME
    if not BOT_TOKEN:
        raise SystemExit("❌ Не задан BOT_TOKEN (переменная окружения).")
    if not CHANNEL_ID:
        log.warning("CHANNEL_ID не задан — публикация в канал не будет работать!")
    if not WEBAPP_URL:
        log.warning("WEBAPP_URL не задан (и нет RENDER_EXTERNAL_URL) — кнопки Mini App в личке не заработают.")

    await db.init_db()
    me = await bot.get_me()
    BOT_USERNAME = me.username
    log.info("Bot: @%s | WEBAPP_URL=%s | admins=%s", BOT_USERNAME, WEBAPP_URL, ADMIN_IDS)

    dp.include_router(admin_router)
    dp.include_router(user_router)

    scheduler.start()
    await restore_jobs()
    await bot.delete_webhook(drop_pending_updates=True)

    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=PORT, log_level="info"))
    await asyncio.gather(dp.start_polling(bot), server.serve())


if __name__ == "__main__":
    asyncio.run(main())
