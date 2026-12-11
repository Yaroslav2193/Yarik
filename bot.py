import os
import json
import asyncio
from pathlib import Path
from collections import defaultdict, deque
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message
from google import genai
from google.genai import types

BOT_TOKEN = os.environ["BOT_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

GIRLFRIEND_ID = int(os.environ.get("GIRLFRIEND_ID", "840776996"))
OWNER_ID = int(os.environ.get("OWNER_ID", "5647144827"))
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
PORT = int(os.environ.get("PORT", "10000"))

STICKERS_FILE = Path("stickers.json")

# Формат: {"s1": {"file_id": "...", "tag": "угар/смех"}, ...}
stickers_db: dict[str, dict[str, str]] = {}


def load_stickers() -> None:
    global stickers_db
    if STICKERS_FILE.exists():
        try:
            stickers_db = json.loads(STICKERS_FILE.read_text(encoding="utf-8"))
        except Exception:
            stickers_db = {}


def save_stickers() -> None:
    STICKERS_FILE.write_text(
        json.dumps(stickers_db, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


STYLE_PROMPT = """
Ты — цифровой двойник парня (Werden) в личке для его девушки Ксюши (My bliss), когда он занят.
Она знает, что переписка идёт через бота и всё потом попадает к нему, но общается как в обычной личке.

Правила:
- Пиши как парень из переписки: коротко, живо, просто, без пафоса и без «иишных» клише.
- Разбивай мысль на 1-3 коротких сообщения, разделяя их символом || (например: "ну вот\n||ты чего опять\n||рассказывай"). Каждая часть короткая (обычно 1-6 слов), без точек в конце большинства фраз.
- Обычные смайлики/эмодзи — в меру, по-живому, без спама.
- Не читай лекций и морали, не веди себя как психолог. Поддерживай, ворчи по-доброму, шути/подкалывай или проявляй заботу по-свойски.
- Если в списке стикеров есть подходящий по смыслу/настроению к ситуации — в самом конце ответа допиши [STICKER:s1] (подставив нужный код из списка). Если ни один стикер по смыслу не подходит или был уже недавно — не ставь тег.

Примеры реального стиля парня:
- "А чего ты мне не сообщаешь :("
- "Ну хоть какая то"
- "Не обсуждаю ничего"
- "Ты не забывай рассказывай"
- "Умочка"
- "Умничка"
- "Да ну тебя"
- "Ты постоянно болеешь. Как можно не волноваться"
- "Что за песню слушаешь тоооо"
- "Ну дай мне песенку любимую"
"""

client = genai.Client(api_key=GEMINI_API_KEY)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

history: dict[int, deque[dict[str, str]]] = defaultdict(lambda: deque(maxlen=14))


def _format_history_block(user_id: int) -> str:
    if not history[user_id]:
        return "Пока сообщений не было."
    lines = []
    for item in history[user_id]:
        role = "Ксюша" if item["role"] == "user" else "Werden"
        lines.append(f"{role}: {item['content']}")
    return "\n".join(lines)


def _format_stickers_block() -> str:
    if not stickers_db:
        return "Стикеров пока нет."
    return "\n".join(f"- {k}: {v['tag']}" for k, v in stickers_db.items())


async def describe_sticker(emoji: str | None) -> str:
    hint = f"Эмодзи стикера в Telegram: {emoji}" if emoji else "Эмодзи не указан."
    resp = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=(
            f"{hint}\n"
            "Придумай короткое описание эмоции/ситуации для этого мемного стикера (2-5 слов, по-русски), "
            "например: 'угар и смех', 'обида или надулся', 'устал и хочет спать', 'нежность и забота'. "
            "Только описание, без лишних слов."
        ),
        config=types.GenerateContentConfig(temperature=0.4, max_output_tokens=40),
    )
    return (resp.text or "эмоция").strip().strip('"')


async def generate_raw_reply(user_text: str, user_id: int) -> str:
    prompt = (
        f"Контекст диалога:\n{_format_history_block(user_id)}\n\n"
        f"Доступные стикеры (выбирай строго по смыслу/настроению):\n{_format_stickers_block()}\n\n"
        f"Сообщение от Ксюши:\n{user_text}\n\n"
        "Дай ответ пачкой коротких сообщений через ||."
    )
    resp = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=STYLE_PROMPT,
            temperature=0.9,
            max_output_tokens=180,
        ),
    )
    return (resp.text or "").strip()


def _parse_parts(raw: str) -> tuple[list[str], str | None]:
    chosen_key: str | None = None
    cleaned = raw

    for key in stickers_db:
        token = f"[STICKER:{key}]"
        if token in cleaned:
            chosen_key = key
            cleaned = cleaned.replace(token, "")

    parts = [p.strip() for p in cleaned.split("||") if p.strip()]
    if not parts and cleaned.strip():
        parts = [cleaned.strip()]
    return parts[:4], chosen_key


async def make_summary(girl_msg: str, reply_join: str) -> str:
    prompt = (
        "Сделай короткую выжимку в 1-2 предложениях для парня: что написала девушка, "
        "какой настрой и что ответил бот. Без воды.\n\n"
        f"Она: {girl_msg}\nБот: {reply_join}"
    )
    resp = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=0.3,
            max_output_tokens=150,
        ),
    )
    return (resp.text or "").strip()


# Когда ТЫ кидаешь стикер боту — он сохраняет file_id и присваивает смысл
@dp.message(F.sticker, F.from_user.id == OWNER_ID)
async def handle_owner_sticker(message: Message):
    file_id = message.sticker.file_id
    for k, v in stickers_db.items():
        if v["file_id"] == file_id:
            await message.answer(f"Этот стикер уже сохранён как `{k}`: *{v['tag']}*", parse_mode="Markdown")
            return

    tag = await describe_sticker(message.sticker.emoji)
    key = f"s{len(stickers_db) + 1}"
    stickers_db[key] = {"file_id": file_id, "tag": tag}
    save_stickers()
    await message.answer(f"Запомнил как `{key}` → *{tag}* (всего: {len(stickers_db)})", parse_mode="Markdown")


@dp.message(Command("status"), F.from_user.id == OWNER_ID)
async def cmd_status(message: Message):
    count = len(history[GIRLFRIEND_ID])
    await message.answer(
        f"В сети. Модель: {GEMINI_MODEL}. Сообщений в контексте: {count}. "
        f"Стикеров в базе: {len(stickers_db)}."
    )


@dp.message(Command("clear"), F.from_user.id == OWNER_ID)
async def cmd_clear(message: Message):
    history[GIRLFRIEND_ID].clear()
    await message.answer("Контекст диалога очищен.")


@dp.message(F.text)
async def handle_message(message: Message):
    sender_id = message.from_user.id

    if sender_id == GIRLFRIEND_ID:
        user_text = message.text
        raw_reply = await generate_raw_reply(user_text, sender_id)
        parts, sticker_key = _parse_parts(raw_reply)

        if not parts:
            parts = ["тут я"]

        joined_for_memory = " / ".join(parts)
        history[sender_id].append({"role": "user", "content": user_text})
        history[sender_id].append({"role": "assistant", "content": joined_for_memory})

        for idx, part in enumerate(parts):
            await message.answer(part)
            if idx < len(parts) - 1:
                await asyncio.sleep(0.8)

        sticker_note = ""
        if sticker_key and sticker_key in stickers_db:
            await asyncio.sleep(0.6)
            await message.answer_sticker(stickers_db[sticker_key]["file_id"])
            sticker_note = f"\n📎 *Стикер:* {stickers_db[sticker_key]['tag']}"

        summary = await make_summary(user_text, joined_for_memory)
        report = (
            f"💬 *Она написала:*\n{user_text}\n\n"
            f"🤖 *Бот ответил:*\n{joined_for_memory}{sticker_note}\n\n"
            f"📌 *Суть:* {summary}"
        )
        await bot.send_message(chat_id=OWNER_ID, text=report, parse_mode="Markdown")

    elif sender_id == OWNER_ID:
        await message.answer("Бот активен. Кидай стикеры сюда, чтобы я их запомнил. Команды: /status, /clear")

    else:
        await message.answer("Этот бот работает только в приватном режиме.")


async def health_handler(request: web.Request) -> web.Response:
    return web.Response(text="OK")


async def start_web_server() -> None:
    app = web.Application()
    app.router.add_get("/", health_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()


async def main() -> None:
    load_stickers()
    await start_web_server()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
