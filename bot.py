"""Smart Yordamchi: bitta fayldagi eslatmalar boti.
O'rnatish:       pip install aiogram
Ishga tushirish: python bot.py
"""
import asyncio
import logging
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiohttp import web  # aiogram bilan birga o'rnatiladi
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery, ErrorEvent, InlineKeyboardButton, InlineKeyboardMarkup,
    KeyboardButton, Message, ReplyKeyboardMarkup,
)
from aiogram.utils.token import TokenValidationError

# ==================== SOZLAMALAR ====================
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = os.getenv("DB_PATH", str(BASE_DIR / "notes.db"))  # Render uchun o'zgartirsa bo'ladi
MAX_NOTE_LENGTH = 500
MAX_NOTES = 50


def read_token() -> str:
    """Token .env faylidan olinadi. Fayl bo'lmasa, dastur so'raydi."""
    token = os.getenv("BOT_TOKEN", "").strip()  # Render'da shu yerdan olinadi
    if token:
        return token
    env = BASE_DIR / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "BOT_TOKEN":
                return value.strip().strip("\"'")
    return input("BotFather bergan tokenni kiriting va Enter bosing: ").strip()


# ==================== BAZA (SQLite) ====================
def _connect() -> sqlite3.Connection:
    return sqlite3.connect(DB_PATH)


def init_db() -> None:
    """Jadval mavjud bo'lmasa, yaratadi."""
    # closing() ulanishni yopadi, "with conn" esa o'zgarishni saqlaydi (commit)
    with closing(_connect()) as conn, conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS notes (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER NOT NULL,
                text       TEXT    NOT NULL,
                created_at TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )


def add_note(user_id: int, text: str) -> None:
    # "?" belgilari SQL-inyeksiyadan himoya qiladi
    with closing(_connect()) as conn, conn:
        conn.execute("INSERT INTO notes (user_id, text) VALUES (?, ?)", (user_id, text))


def get_notes(user_id: int) -> list[tuple[int, str]]:
    """Faqat shu foydalanuvchining eslatmalari: [(id, matn), ...]"""
    with closing(_connect()) as conn:
        return conn.execute(
            "SELECT id, text FROM notes WHERE user_id = ? ORDER BY id", (user_id,)
        ).fetchall()


def delete_note(user_id: int, note_id: int) -> bool:
    """user_id tekshiriladi: birov boshqaning eslatmasini o'chira olmaydi."""
    with closing(_connect()) as conn, conn:
        cursor = conn.execute(
            "DELETE FROM notes WHERE id = ? AND user_id = ?", (note_id, user_id)
        )
        return cursor.rowcount > 0


# ==================== TUGMALAR ====================
BTN_ADD = "📝 Eslatma qo‘shish"
BTN_LIST = "📋 Eslatmalarim"
BTN_DELETE = "🗑 Eslatmani o‘chirish"
BTN_ABOUT = "ℹ️ Bot haqida"
BTN_CANCEL = "❌ Bekor qilish"

main_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_ADD), KeyboardButton(text=BTN_LIST)],
        [KeyboardButton(text=BTN_DELETE), KeyboardButton(text=BTN_ABOUT)],
    ],
    resize_keyboard=True,
)

cancel_menu = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=BTN_CANCEL)]],
    resize_keyboard=True,
)


def delete_menu(notes: list[tuple[int, str]]) -> InlineKeyboardMarkup:
    """Har bir eslatma uchun bittadan o'chirish tugmasi."""
    rows = []
    for number, (note_id, text) in enumerate(notes, start=1):
        preview = " ".join(text.split())  # qator uzilishlarini olib tashlaymiz
        if len(preview) > 30:
            preview = preview[:30] + "…"
        rows.append(
            [InlineKeyboardButton(text=f"🗑 {number}. {preview}", callback_data=f"del:{note_id}")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ==================== XABARLARGA JAVOBLAR ====================
router = Router()
# Bot faqat shaxsiy chatda ishlaydi (eslatmalar guruhga chiqib ketmasin)
router.message.filter(F.chat.type == "private")


class NoteForm(StatesGroup):
    waiting_text = State()  # bot eslatma matnini kutayotgan holat


@router.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        f"Assalomu alaykum, {message.from_user.first_name}! 👋\n"
        "Men Smart Yordamchiman. Eslatmalaringizni saqlab beraman.\n\n"
        "Quyidagi tugmalardan birini tanlang 👇",
        reply_markup=main_menu,
    )


@router.message(F.text == BTN_CANCEL)
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Bekor qilindi.", reply_markup=main_menu)


@router.message(F.text == BTN_ADD)
async def ask_note(message: Message, state: FSMContext):
    if len(get_notes(message.from_user.id)) >= MAX_NOTES:
        await message.answer(
            f"Eslatmalar soni {MAX_NOTES} taga yetdi. Avval birortasini o‘chiring.",
            reply_markup=main_menu,
        )
        return
    await state.set_state(NoteForm.waiting_text)
    await message.answer("Eslatma matnini yozing:", reply_markup=cancel_menu)


@router.message(F.text == BTN_LIST)
async def show_notes(message: Message, state: FSMContext):
    await state.clear()
    notes = get_notes(message.from_user.id)
    if not notes:
        await message.answer("Sizda hali eslatma yo‘q.", reply_markup=main_menu)
        return

    # Telegram xabari 4096 belgidan oshmasligi kerak, shuning uchun bo'lib yuboramiz
    chunk = "📋 Eslatmalaringiz:\n"
    for number, (_, text) in enumerate(notes, start=1):
        line = f"\n{number}. {text}\n"
        if len(chunk) + len(line) > 3500:
            await message.answer(chunk)
            chunk = ""
        chunk += line
    await message.answer(chunk, reply_markup=main_menu)


@router.message(F.text == BTN_DELETE)
async def choose_note(message: Message, state: FSMContext):
    await state.clear()
    notes = get_notes(message.from_user.id)
    if not notes:
        await message.answer("O‘chirish uchun eslatma yo‘q.", reply_markup=main_menu)
        return
    await message.answer(
        "Qaysi eslatmani o‘chiramiz? Bosishingiz bilan o‘chadi.",
        reply_markup=delete_menu(notes),
    )


@router.message(F.text == BTN_ABOUT)
async def about(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "ℹ️ Smart Yordamchi — oddiy eslatmalar boti.\n"
        "Eslatma qo‘shish, ko‘rish va o‘chirish mumkin.\n"
        "Har bir foydalanuvchi faqat o‘z eslatmalarini ko‘radi.",
        reply_markup=main_menu,
    )


@router.message(NoteForm.waiting_text)
async def save_note(message: Message, state: FSMContext):
    text = (message.text or "").strip()  # rasm/stikerda message.text bo'lmaydi

    if not text:
        await message.answer("Iltimos, faqat matn yuboring.")
    elif text.startswith("/"):
        await message.answer("Buyruqni eslatma sifatida saqlab bo‘lmaydi. Matn yozing.")
    elif len(text) > MAX_NOTE_LENGTH:
        await message.answer(f"Matn juda uzun. Eng ko‘pi {MAX_NOTE_LENGTH} ta belgi.")
    else:
        add_note(message.from_user.id, text)
        await state.clear()
        await message.answer("✅ Eslatma saqlandi!", reply_markup=main_menu)


@router.callback_query(F.data.startswith("del:"))
async def remove_note(callback: CallbackQuery):
    note_id = int(callback.data.split(":")[1])
    user_id = callback.from_user.id
    deleted = delete_note(user_id, note_id)

    # Tugmaga javob berish shart, aks holda u "aylanib" turaveradi
    await callback.answer("✅ O‘chirildi" if deleted else "Bu eslatma allaqachon o‘chirilgan")

    # Eski ro'yxatni yangilaymiz
    if isinstance(callback.message, Message):
        notes = get_notes(user_id)
        if not notes:
            await callback.message.edit_text("Eslatmalar qolmadi.")
        elif deleted:
            await callback.message.edit_reply_markup(reply_markup=delete_menu(notes))


# Yuqoridagilarning hech biriga tushmagan xabarlar (eng oxirida tursin!)
@router.message()
async def unknown(message: Message):
    await message.answer(
        "Kechirasiz, bu buyruqni tushunmadim 🤔\n"
        "Pastdagi tugmalardan foydalaning yoki /start bosing.",
        reply_markup=main_menu,
    )


@router.errors()
async def on_error(event: ErrorEvent):
    """Kutilmagan xato bo'lsa, bot to'xtamaydi: xatoni yozib, foydalanuvchiga aytadi."""
    logging.error("Xatolik yuz berdi", exc_info=event.exception)
    update = event.update
    if update.message:
        await update.message.answer("⚠️ Xatolik yuz berdi. Birozdan so‘ng urinib ko‘ring.")
    elif update.callback_query:
        await update.callback_query.answer("⚠️ Xatolik yuz berdi.", show_alert=True)


# ==================== ISHGA TUSHIRISH ====================
async def start_web_server():
    """Render Web Service port ochilishini talab qiladi."""
    port = os.getenv("PORT")
    if not port:  # kompyuterda kerak emas
        return

    async def ok(request):
        return web.Response(text="Bot ishlayapti")

    app = web.Application()
    app.router.add_get("/", ok)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(port)).start()


async def main():
    token = read_token()
    init_db()
    await start_web_server()
    dp = Dispatcher()
    dp.include_router(router)

    try:
        async with Bot(token=token) as bot:
            await bot.get_me()  # token va internetni tekshiramiz
            logging.info("Bot ishga tushdi. To'xtatish: Ctrl+C")
            await dp.start_polling(bot)
    except (TokenValidationError, TelegramUnauthorizedError):
        sys.exit("Xato: token noto'g'ri. BotFather bergan tokenni tekshiring.")
    except TelegramNetworkError:
        sys.exit("Xato: Telegramga ulanib bo'lmadi. Internetni tekshiring.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Bot to'xtatildi.")
