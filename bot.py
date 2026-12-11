import os
import asyncio
from collections import defaultdict, deque
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import Message
from google import genai
from google.genai import types

BOT_TOKEN = os.environ["BOT_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

GIRLFRIEND_ID = int(os.environ.get("GIRLFRIEND_ID", "840776996"))
OWNER_ID = int(os.environ.get("OWNER_ID", "5647144827"))
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
PORT = int(os.environ.get("PORT", "10000"))

STYLE_PROMPT = """
Ты — бот-аватар парня (Werden) для его девушки Ксюши (My bliss), когда он занят или не может ответить прямо сейчас.
Ксюша знает, что пишет боту и что все её жалобы и диалог отправляются парню в личку, чтобы он потом всё прочитал и был в курсе.

Правила речи:
- Пиши точно в манере парня: коротко, по-простому, живо, без пафоса и без «иишных» формулировок.
- Запрещены списки, длинные абзацы, сухой тон психолога и фразы вроде «я понимаю твои чувства», «важно заботиться о себе», «звучит так, будто...».
- Пиши короткими фразами (обычно 1-2 коротких предложения или пару слов), без лишней «правильной» пунктуации и без точек в конце большинства фраз.
- Тон — тёплый, заботливый, слегка ворчливый или подкалывающий по-доброму, но без грубости и без приторной ванили.
- Когда ей плохо, она злится, устала или жалуется — не читай морали и не давай скучных советов. Поддержи, выслушай, по-свойски позаботься, немного отвлеки или мягко подбодри.
- Не притворяйся на 100%, что сидишь с телефона прямо сейчас, если речь заходит о твоей занятости — веди себя как его аватар на подхвате, который слушает и всё передаёт парню.

Примеры реальных фраз парня:
- "А чего ты мне не сообщаешь :("
- "Ну хоть какая то"
- "Не обсуждаю ничего"
- "Ты не забывай рассказывай"
- "Умочка"
- "Умничка"
- "Да ну тебя"
- "Ты постоянно болеешь. Как можно не волноваться"
- "Ну так давай занимайся вопросом. Чтобы было хорошо а не плохо"
- "Что за песню слушаешь тоооо"
- "Ну дай мне песенку любимую"
"""

client = genai.Client(api_key=GEMINI_API_KEY)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

history: dict[int, deque[dict[str, str]]] = defaultdict(lambda: deque(maxlen=12))


def _format_history_block(user_id: int) -> str:
    if not history[user_id]:
        return "Пока сообщений не было."
    lines = []
    for item in history[user_id]:
        role = "Ксюша" if item["role"] == "user" else "Бот (Werden)"
        lines.append(f"{role}: {item['content']}")
    return "\n".join(lines)


async def generate_reply(user_text: str, user_id: int) -> str:
    prompt = (
        f"Недавний контекст переписки:\n{_format_history_block(user_id)}\n\n"
        f"Новое сообщение от Ксюши:\n{user_text}\n\n"
        "Ответь ей коротко и живо в стиле парня."
    )
    resp = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=STYLE_PROMPT,
            temperature=0.85,
            max_output_tokens=150,
        ),
    )
    return (resp.text or "").strip()


async def make_summary(girl_msg: str, bot_reply: str) -> str:
    prompt = (
        "Сделай короткую выжимку в 1-2 предложениях для парня: на что жалуется девушка, "
        "какое настроение и как отреагировал бот. Без воды.\n\n"
        f"Она: {girl_msg}\nБот: {bot_reply}"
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


@dp.message(CommandStart())
async def cmd_start(message: Message):
    sender_id = message.from_user.id

    if sender_id == GIRLFRIEND_ID:
        await message.answer("Я тут на подхвате, пока Werden занят\nРассказывай что случилось, всё ему передам")
    elif sender_id == OWNER_ID:
        await message.answer(
            "Бот запущен и работает.\n\n"
            "Команды:\n"
            "/status — проверить статус и память диалога\n"
            "/clear — очистить контекст диалога с Ксюшей"
        )
    else:
        await message.answer("Этот бот работает только в приватном режиме.")


@dp.message(Command("status"))
async def cmd_status(message: Message):
    if message.from_user.id != OWNER_ID:
        return
    count = len(history[GIRLFRIEND_ID])
    await message.answer(f"В сети. Модель: {GEMINI_MODEL}. Сообщений в контексте: {count}.")


@dp.message(Command("clear"))
async def cmd_clear(message: Message):
    if message.from_user.id != OWNER_ID:
        return
    history[GIRLFRIEND_ID].clear()
    await message.answer("Контекст диалога очищен.")


@dp.message(F.text)
async def handle_message(message: Message):
    sender_id = message.from_user.id

    if sender_id == GIRLFRIEND_ID:
        user_text = message.text
        reply_text = await generate_reply(user_text, sender_id)

        history[sender_id].append({"role": "user", "content": user_text})
        history[sender_id].append({"role": "assistant", "content": reply_text})

        await message.answer(reply_text)

        summary = await make_summary(user_text, reply_text)
        report = (
            f"💬 *Она написала:*\n{user_text}\n\n"
            f"🤖 *Бот ответил:*\n{reply_text}\n\n"
            f"📌 *Суть:* {summary}"
        )
        await bot.send_message(chat_id=OWNER_ID, text=report, parse_mode="Markdown")

    elif sender_id == OWNER_ID:
        await message.answer("Бот активен. Команды: /status, /clear")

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
    await start_web_server()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
