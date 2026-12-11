import asyncio
import logging
import os
import re
import aiosqlite
import yt_dlp
from aiogram import Bot, Dispatcher, Router, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode, ChatMemberStatus
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton, FSInputFile, ReplyKeyboardRemove
)

# ==========================================
# ۱. تنظیمات اولیه
# ==========================================
BOT_TOKEN = "9052195773:AAF2HdB5noEt2cpwnVhn_NdiV26i3Hxlukg"
ADMIN_IDS = [8102997684]
DB_PATH = "bot.db"

router = Router()
logging.basicConfig(level=logging.INFO)

# ==========================================
# ۲. دیتابیس
# ==========================================
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("CREATE TABLE IF NOT EXISTS channels (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, title TEXT, invite_link TEXT)")
        await db.execute("CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY)")
        await db.commit()

async def add_channel(chat_id, title, invite_link):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT INTO channels (chat_id, title, invite_link) VALUES (?, ?, ?)", (chat_id, title, invite_link))
        await db.commit()

async def list_channels():
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id, chat_id, title, invite_link FROM channels") as cur:
            return await cur.fetchall()

async def delete_channel(cid):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM channels WHERE id = ?", (cid,))
        await db.commit()

async def add_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
        await db.commit()

async def get_all_users():
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id FROM users") as cur:
            return await cur.fetchall()

# ==========================================
# ۳. کیبوردها و بررسی عضویت
# ==========================================
def admin_kb():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="➕ افزودن کانال"), KeyboardButton(text="➖ حذف کانال")],
        [KeyboardButton(text="📋 لیست کانال‌ها"), KeyboardButton(text="📢 پیام همگانی")],
    ], resize_keyboard=True)

def channels_del_kb(channels):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"❌ {title}", callback_data=f"del_ch:{cid}")] 
        for cid, chat_id, title, link in channels
    ])

def get_membership_kb(not_joined):
    rows = []
    for cid, chat_id, title, link in not_joined:
        url = link if link else f"https://t.me/{chat_id.lstrip('@')}"
        rows.append([InlineKeyboardButton(text=title, url=url)])
    rows.append([InlineKeyboardButton(text="✅ عضو شدم | بررسی", callback_data="check_join", style="success")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

async def check_membership(bot: Bot, user_id: int):
    channels = await list_channels()
    not_joined = []
    for cid, chat_id, title, link in channels:
        try:
            member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
            if member.status not in [ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR]:
                not_joined.append((cid, chat_id, title, link))
        except Exception:
            not_joined.append((cid, chat_id, title, link))
    return not_joined

def is_admin(user_id: int):
    return user_id in ADMIN_IDS

# ==========================================
# ۴. وضعیت‌ها
# ==========================================
class AdminStates(StatesGroup):
    add_ch_link = State()
    add_ch_title = State()
    broadcast_message = State()

# ==========================================
# ۵. هندلرهای کاربران (بدون دکمه)
# ==========================================
@router.message(CommandStart())
async def start_cmd(message: Message, state: FSMContext, bot: Bot):
    await state.clear()
    await add_user(message.from_user.id)
    
    if is_admin(message.from_user.id):
        return await message.answer("پنل مدیریت:", reply_markup=admin_kb())
    
    # پیام استارت دقیقاً طبق خواسته شما
    await message.answer(
        "سلام، برای دانلود پست و استوری فقط کافیه لینک اونو از اینستاگرام کپی کنی و اینجا بفرستی تا برات ارسال کنم.",
        reply_markup=ReplyKeyboardRemove() # حذف هرگونه دکمه
    )

@router.message(F.text.regexp(r"https?://(www\.)?instagram\.com/.*"))
async def handle_link(message: Message, state: FSMContext, bot: Bot):
    # اول بررسی عضویت
    not_joined = await check_membership(bot, message.from_user.id)
    if not_joined:
        await state.update_data(pending_link=message.text)
        return await message.answer("📥 برای دانلود، ابتدا در کانال‌های زیر عضو شوید:", reply_markup=get_membership_kb(not_joined))
    
    await process_download(message, message.text, bot)

@router.callback_query(F.data == "check_join")
async def check_join_cb(callback: CallbackQuery, state: FSMContext, bot: Bot):
    not_joined = await check_membership(bot, callback.from_user.id)
    if not_joined:
        return await callback.answer("هنوز تو همه کانال‌ها عضو نشدی ❌", show_alert=True)
    
    try: await callback.message.delete()
    except Exception: pass
    
    data = await state.get_data()
    pending_link = data.get("pending_link")
    
    if pending_link:
        await state.clear()
        await callback.message.answer("حالا لینکیت رو ارسال کن.")
        await process_download(callback.message, pending_link, bot)
    else:
        await callback.message.answer("حالا لینکیت رو ارسال کن.")

async def process_download(message: Message, link: str, bot: Bot):
    msg = await message.answer("⏳ در حال دانلود از اینستاگرام... لطفاً صبر کنید.")
    
    ydl_opts = {
        'outtmpl': f'downloads/{message.from_user.id}_%(id)s.%(ext)s',
        'quiet': True,
        'no_warnings': True,
    }
    os.makedirs('downloads', exist_ok=True)
    filename = None
    
    try:
        # دانلود در یک ترد جداگانه تا ربات هنگ نکنه
        def download():
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(link, download=True)
                return ydl.prepare_filename(info)
        
        filename = await asyncio.to_thread(download)
        await msg.edit_text("📤 در حال ارسال به تلگرام...")
        
        if filename.endswith('.mp4'):
            await bot.send_video(message.chat.id, FSInputFile(filename))
        else:
            await bot.send_photo(message.chat.id, FSInputFile(filename))
            
        await msg.delete()
    except Exception as e:
        logging.error(f"Download Error: {e}")
        await msg.edit_text("❌ خطا در دانلود. شاید لینک خصوصی است یا سرور بلاک شده.")
    finally:
        if filename and os.path.exists(filename):
            os.remove(filename)

# ==========================================
# ۶. هندلرهای ادمین (با پیام همگانی)
# ==========================================
@router.message(Command("admin"))
async def admin_cmd(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        await state.clear()
        await message.answer("پنل مدیریت:", reply_markup=admin_kb())

@router.message(F.text == "➕ افزودن کانال")
async def admin_add_ch(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id): return
    await state.set_state(AdminStates.add_ch_link)
    await message.answer("لینک یا آیدی کانال را ارسال کن (مثلاً @mychannel):")

@router.message(AdminStates.add_ch_link)
async def admin_get_ch_link(message: Message, state: FSMContext, bot: Bot):
    try:
        chat = await bot.get_chat(message.text.strip())
        link = chat.invite_link or (f"https://t.me/{chat.username}" if chat.username else await bot.export_chat_invite_link(chat.id))
        await state.update_data(chat_id=str(chat.id), link=link)
        await state.set_state(AdminStates.add_ch_title)
        await message.answer(f"✅ کانال «{chat.title}» پیدا شد.\nحالا یک نام برای دکمه بفرست:")
    except Exception as e:
        await message.answer(f"❌ خطا: مطمئن شو ربات ادمین کانال است.\n{e}")

@router.message(AdminStates.add_ch_title)
async def admin_get_ch_title(message: Message, state: FSMContext):
    data = await state.get_data()
    await add_channel(data['chat_id'], message.text.strip(), data['link'])
    await state.clear()
    await message.answer("✅ کانال اضافه شد.", reply_markup=admin_kb())

@router.message(F.text == "📋 لیست کانال‌ها")
async def admin_list_ch(message: Message):
    if not is_admin(message.from_user.id): return
    channels = await list_channels()
    if not channels: return await message.answer("هیچ کانالی ثبت نشده.")
    text = "📋 لیست کانال‌ها:\n\n" + "\n".join([f"• {c[2]} — <code>{c[1]}</code>" for c in channels])
    await message.answer(text)

@router.message(F.text == "➖ حذف کانال")
async def admin_del_ch_menu(message: Message):
    if not is_admin(message.from_user.id): return
    channels = await list_channels()
    if not channels: return await message.answer("هیچ کانالی برای حذف وجود ندارد.")
    await message.answer("یک کانال را انتخاب کن:", reply_markup=channels_del_kb(channels))

@router.callback_query(F.data.startswith("del_ch:"))
async def admin_del_ch_cb(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): return
    await delete_channel(int(callback.data.split(":")[1]))
    await callback.message.edit_text("✅ کانال حذف شد.")

@router.message(F.text == "📢 پیام همگانی")
async def admin_broadcast_start(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id): return
    await state.set_state(AdminStates.broadcast_message)
    await message.answer("لطفاً پیام خود را برای ارسال به همه کاربران بفرستید:")

@router.message(AdminStates.broadcast_message)
async def admin_broadcast_send(message: Message, state: FSMContext, bot: Bot):
    if not is_admin(message.from_user.id): return
    users = await get_all_users()
    await state.clear()
    if not users: return await message.answer("هیچ کاربری ربات را استارت نکرده است.", reply_markup=admin_kb())

    await message.answer("⏳ در حال ارسال پیام همگانی...")
    success, fail = 0, 0
    for user in users:
        try:
            await message.copy_to(chat_id=user[0])
            success += 1
            await asyncio.sleep(0.05)
        except Exception:
            fail += 1
    await message.answer(f"✅ پیام همگانی تمام شد.\n\nموفق: {success}\nناموفق: {fail}", reply_markup=admin_kb())

# ==========================================
# ۷. اجرای اصلی
# ==========================================
async def main():
    await init_db()
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)
    logging.info("ربات روشن شد!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())