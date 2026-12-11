import os
import re
import json
import asyncio
from pathlib import Path
from collections import defaultdict, deque
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message, BufferedInputFile
from google import genai
from google.genai import types

BOT_TOKEN = os.environ["BOT_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

GIRLFRIEND_ID = int(os.environ.get("GIRLFRIEND_ID", "840776996"))
OWNER_ID = int(os.environ.get("OWNER_ID", "5647144827"))
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
PORT = int(os.environ.get("PORT", "10000"))

STICKERS_FILE = Path("stickers.json")
EXAMPLES_FILE = Path("learned_examples.json")

stickers_db: dict[str, dict[str, str]] = {}
learned_examples: list[dict[str, str]] = []

recent_exchanges: deque[dict] = deque(maxlen=30)
exchange_counter = 0


def load_json_file(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default
    return default


def save_json_file(path: Path, data) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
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


def _format_learned_examples_block() -> str:
    if not learned_examples:
        return "Дополнительных разборов пока нет."
    tail = learned_examples[-15:]
    lines = []
    for ex in tail:
        lines.append(
            f"- Она: \"{ex['her']}\" -> Правильно ответить как парень: \"{ex['ideal']}\" "
            f"(урок: {ex['lesson']})"
        )
    return "\n".join(lines)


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


async def extract_lesson(her_msg: str, bot_reply: str, ideal_reply: str) -> str:
    resp = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=(
            "Сформулируй в 1 короткой фразе (до 12 слов) правило стиля парня на основе правки:\n"
            f"Она сказала: {her_msg}\n"
            f"Бот ответил: {bot_reply}\n"
            f"Парень сказал бы так: {ideal_reply}\n"
            "Только само правило, без лишних слов."
        ),
        config=types.GenerateContentConfig(temperature=0.3, max_output_tokens=60),
    )
    return (resp.text or "отвечать короче и ближе к живому стилю парня").strip().strip('"')


async def generate_raw_reply(user_text: str, user_id: int) -> str:
    prompt = (
        f"Контекст диалога:\n{_format_history_block(user_id)}\n\n"
        f"Живые примеры правильных ответов парня (учитывай их стиль и логику):\n{_format_learned_examples_block()}\n\n"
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


def _parse_owner_correction(text: str) -> tuple[int | None, str] | None:
    stripped = text.strip()
    m = re.match(r"^#?(\d+)\s*[:\-]\s*(.+)$", stripped, flags=re.DOTALL)
    if m:
        return int(m.group(1)), m.group(2).strip()

    triggers = [
        r"^(?:я бы ответил(?:\s+бы)?(?:\s+вот)?(?:\s+так)?\s*[:\-—]?\s*)(.+)$",
        r"^(?:надо было ответить(?:\s+так)?\s*[:\-—]?\s*)(.+)$",
        r"^(?:лучше ответить(?:\s+так)?\s*[:\-—]?\s*)(.+)$",
    ]
    for pat in triggers:
        tm = re.match(pat, stripped, flags=re.IGNORECASE | re.DOTALL)
        if tm:
            return None, tm.group(1).strip()

    return None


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
    save_json_file(STICKERS_FILE, stickers_db)
    await message.answer(f"Запомнил как `{key}` → *{tag}* (всего: {len(stickers_db)})", parse_mode="Markdown")


@dp.message(Command("status"), F.from_user.id == OWNER_ID)
async def cmd_status(message: Message):
    count = len(history[GIRLFRIEND_ID])
    await message.answer(
        f"В сети. Модель: {GEMINI_MODEL}. Сообщений в контексте: {count}. "
        f"Стикеров: {len(stickers_db)}. Примеров-разборов: {len(learned_examples)}."
    )


@dp.message(Command("clear"), F.from_user.id == OWNER_ID)
async def cmd_clear(message: Message):
    history[GIRLFRIEND_ID].clear()
    await message.answer("Контекст диалога очищен.")


@dp.message(Command("examples"), F.from_user.id == OWNER_ID)
async def cmd_examples(message: Message):
    if not learned_examples:
        await message.answer("Сохранённых разборов пока нет.")
        return
    lines = []
    for i, ex in enumerate(learned_examples[-10:], start=max(1, len(learned_examples) - 9)):
        lines.append(f"{i}. Она: «{ex['her']}» → Ты: «{ex['ideal']}» ({ex['lesson']})")
    await message.answer("Последние разборы:\n" + "\n".join(lines))


@dp.message(Command("export"), F.from_user.id == OWNER_ID)
async def cmd_export(message: Message):
    stickers_bytes = json.dumps(stickers_db, ensure_ascii=False, indent=2).encode("utf-8")
    await message.answer_document(
        BufferedInputFile(stickers_bytes, filename="stickers.json"),
        caption=f"Стикеры ({len(stickers_db)} шт.) — залей в корень репозитория",
    )

    examples_bytes = json.dumps(learned_examples, ensure_ascii=False, indent=2).encode("utf-8")
    await message.answer_document(
        BufferedInputFile(examples_bytes, filename="learned_examples.json"),
        caption=f"Разборы ({len(learned_examples)} шт.) — тоже можно залить в корень репозитория",
    )


@dp.message(F.text)
async def handle_message(message: Message):
    global exchange_counter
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

        exchange_counter += 1
        ex_id = exchange_counter
        recent_exchanges.append({"idx": ex_id, "her": user_text, "bot": joined_for_memory})

        summary = await make_summary(user_text, joined_for_memory)
        report = (
            f"💬 *Реплика #{ex_id} — Она написала:*\n{user_text}\n\n"
            f"🤖 *Бот ответил:*\n{joined_for_memory}{sticker_note}\n\n"
            f"📌 *Суть:* {summary}\n\n"
            f"_Правка: напиши `{ex_id}: я бы ответил...` или просто `я бы ответил...`_"
        )
        await bot.send_message(chat_id=OWNER_ID, text=report, parse_mode="Markdown")

    elif sender_id == OWNER_ID:
        parsed = _parse_owner_correction(message.text)
        if parsed is not None:
            target_idx, ideal_text = parsed
            target_item = None
            if target_idx is not None:
                for item in recent_exchanges:
                    if item["idx"] == target_idx:
                        target_item = item
                        break
            else:
                if recent_exchanges:
                    target_item = recent_exchanges[-1]

            if not target_item:
                await message.answer("Не нашёл такую реплику в недавних — проверь номер или сначала пусть будет диалог.")
                return

            lesson = await extract_lesson(target_item["her"], target_item["bot"], ideal_text)
            learned_examples.append({
                "her": target_item["her"],
                "bot": target_item["bot"],
                "ideal": ideal_text,
                "lesson": lesson,
            })
            save_json_file(EXAMPLES_FILE, learned_examples)
            await message.answer(
                f"Запомнил разбор к #{target_item['idx']} (всего: {len(learned_examples)}).\n"
                f"Правило: {lesson}"
            )
        else:
            await message.answer(
                "Бот активен. Кидай стикеры сюда для базы, либо напиши:\n"
                "`я бы ответил: ...` (или `3: я бы ответил: ...`)\n"
                "Команды: /status, /clear, /examples, /export",
                parse_mode="Markdown",
            )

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
    global stickers_db, learned_examples
    stickers_db = load_json_file(STICKERS_FILE, {})
    learned_examples = load_json_file(EXAMPLES_FILE, [])
    await start_web_server()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
