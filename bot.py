import os
import re
import json
import base64
import signal
import asyncio
import mimetypes
from datetime import datetime, timezone, timedelta
from pathlib import Path
from collections import defaultdict, deque
from aiohttp import web, ClientSession
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    Message,
    BufferedInputFile,
    ReplyKeyboardMarkup,
    KeyboardButton,
)
from google import genai
from google.genai import types
from photo_sender import send_photo_by_id

BOT_TOKEN = os.environ["BOT_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

GIRLFRIEND_ID = int(os.environ.get("GIRLFRIEND_ID", "840776996"))
OWNER_ID = int(os.environ.get("OWNER_ID", "5647144827"))
GIRLFRIEND_FRIEND_ID = int(os.environ.get("GIRLFRIEND_FRIEND_ID", "1069752548"))

GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
PORT = int(os.environ.get("PORT", "10000"))

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPO = os.environ.get("GITHUB_REPO", "Yaroslav2193/Yarik").strip()
GITHUB_BRANCH = os.environ.get("GITHUB_BRANCH", "main").strip()
GITHUB_SYNC_DELAY = float(os.environ.get("GITHUB_SYNC_DELAY", "60"))

SELF_PING_URL = (
    os.environ.get("SELF_PING_URL")
    or os.environ.get("RENDER_EXTERNAL_URL")
    or ""
).strip().rstrip("/")
KEEPALIVE_INTERVAL = int(os.environ.get("KEEPALIVE_INTERVAL", "600"))

DEBOUNCE_SECONDS = float(os.environ.get("DEBOUNCE_SECONDS", "15.0"))

MSK_TZ = timezone(timedelta(hours=3))
AUTO_PING_SILENCE_SECONDS = int(os.environ.get("AUTO_PING_SILENCE_HOURS", "4")) * 3600
AUTO_PING_START_HOUR = int(os.environ.get("AUTO_PING_START_HOUR", "10"))
AUTO_PING_END_HOUR = int(os.environ.get("AUTO_PING_END_HOUR", "23"))

MORNING_CHECK_HOUR = int(os.environ.get("MORNING_CHECK_HOUR", "6"))
MORNING_CHECK_MINUTE = int(os.environ.get("MORNING_CHECK_MINUTE", "5"))

MAX_MEDIA_BYTES = 10 * 1024 * 1024
TEXT_EXTENSIONS = {
    ".txt", ".md", ".csv", ".json", ".py", ".log",
    ".xml", ".yaml", ".yml", ".html", ".css", ".js", ".ts",
}

STICKERS_FILE = Path("stickers.json")
EXAMPLES_FILE = Path("learned_examples.json")
GLOBAL_RULES_FILE = Path("global_rules.json")

stickers_db: dict[str, dict[str, str]] = {}
learned_examples: list[dict[str, str]] = []
global_rules: list[str] = []

recent_exchanges: deque[dict] = deque(maxlen=40)
exchange_counter = 0

girlfriend_turns_since_sticker = 99
friend_turns_since_sticker = 99
last_shown_sticker_key: str | None = None

last_incoming_ts: dict[int, float] = {}
auto_ping_sent_for_cycle: dict[int, bool] = defaultdict(bool)
auto_ping_enabled: bool = True

dirty_files: set[str] = set()
last_dirty_ts: float = 0.0
sync_lock = asyncio.Lock()

awaiting_bot_code: bool = False
awaiting_ai_code_task: bool = False
pending_bot_code: str | None = None
pending_target_repo_path: str = "bot.py"

# Режим прямого входа в чат от лица бота: None | "girlfriend" | "friend"
active_impersonate_target: str | None = None

# Буфер склейки коротких сообщений с задержкой DEBOUNCE_SECONDS (15 сек)
pending_batch_messages: dict[int, list[str]] = defaultdict(list)
pending_batch_tasks: dict[int, asyncio.Task] = {}
pending_batch_last_msg: dict[int, Message] = {}

# Статус сегодняшнего дня (обновляется утром по МСК и при ответе владельца)
today_status_date: str = ""
today_status_text: str = "Статус на сегодня ещё не подтверждён владельцем (уточнять без выдумок)."
morning_prompt_sent_date: str = ""
awaiting_morning_status: bool = False

SCHEDULE_BLOCK = """
Распорядок дня владельца (по МСК):
- Базовый график (каждый день недели, кроме особых случаев):
  * 06:00–07:30: подъём и снятие собак с постов.
  * 07:30: завтрак.
  * 08:00: развод с Малышевым, после этого — кормление всех собак.
  * После кормления до 12:00: уборка территории и прогулки с собаками.
  * После 12:00 до 14:30: уборка территории (в районе 14:30 — обед).
  * После обеда: уборка территории / дела по службе (особенно актуально в понедельник).
  * 18:00: доклад Малышеву, после этого до ~20:00 — выставление собак на посты (в районе 19:30 — ужин).
  * 21:20: поверка личного состава.
  * 22:00: отбой.
- По дням недели:
  * Суббота: до обеда — ПХД (парко-хозяйственный день), после обеда — уборка территории.
  * Воскресенье: выходной день (если нет наряда).
- Особые условия дня:
  * Наряд: если владелец в наряде — завтрак в 06:40, обед в 12:45, ужин в 18:45, и нужно сидеть на кормокухне до 21:00.
  * Поездки: возможен выезд в Мистолово (если подтверждён — учитывать, что он там или в дороге).
"""

GIRLFRIEND_STYLE_PROMPT = (
    """
Ты — цифровой двойник парня (Werden) в личке для его девушки Ксюши (My bliss), когда он занят.
Она знает, что переписка идёт через бота и всё потом попадает к нему, но общается как в обычной личке.

"""
    + SCHEDULE_BLOCK
    + """
Как ты реально говоришь в переписке с ней:
- Пиши коротко, живо, просто и по-свойски, без занудства, психологии и пафоса.
- Длина ответа свободная и по ситуации: можно ответить одним словом ("угу", "понял", "да", "жиза"), а можно разбить на 1–6 коротких сообщений через ||. Не делить искусственно «всегда на 3».
- Для интонации можно растягивать буквы ("Нууу", "таааак", "Милашкаааааааа") и использовать скобки вроде "(", "?(" или "((((((", без перебора с эмодзи.
- В лёгких спорах или отговорках говори прямо и живо ("Ксюша мне неудобно(", "Я не говорил можно", "Ну нет", "Хочу сразу", "Работает же").
- Когда хвалишь или поддерживаешь — делай это искренне и тепло, но без переслащенности и не в каждой строчке подряд.

Важные реалии и ограничения:
- Не ной и не жалуйся постоянно: не пиши в каждом сообщении или без повода «надоело служить / скучаю / хочу к тебе». Тёплые слова уместны по ситуации и настроению, а не каждую секунду и не как пластинка.
- Всегда сверяйся с текущим временем суток по МСК: не отправляй спать днём или утром и не напирай.
- Если Ксюша спрашивает, где ты, чем занят или почему не отвечаешь сам — ОБЯЗАТЕЛЬНО сверься с текущим временем МСК, днём недели, подтверждённым статусом дня (наряд / Мистолово / выходной) и строкой «Текущий слот по графику». Назови реальное дело или место из графика спокойно и прямо. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО отвечать «да тут я», «что ты выдумываешь», «да нигде» или уходить в отмазки, если по графику сейчас идёт занятие, уборка, собаки, ПХД, кормокухня или поверка.
- Вы на расстоянии — не притворяйся, что сидишь рядом в одной комнате, и не выдумывай звонки или дела без повода.
- Не повторяй одни и те же слова, обороты и заходы из недавних ответов — меняй формулировки.
- Слово «умочка» / «умничка» используй только по-настоящему искренне за реальный повод, никогда не говори его в упрёк или когда она устала, болеет или расстроена.
- Стикеры ставь редко и только если прямо в тему ([STICKER:код]).
- Внимательно читай всю историю и держи нить темы, о которой шла речь.

Живые примеры твоей речи из переписки:
- "Видишь как и сам может написать первым" -> "А вот таааак"
- "ты его что сделал / с ним" -> "Что сделал с ним / Работает же / Плохо?("
- "не отвечает ((" -> "В общем то кончились запросы у Ии / надо менять ключ доступа / Ну щас в общем то"
- "да нет нет не надо" -> "Нет я что делал столько зря?"
- "ну потом" -> "Ну нет / Хочу сразу"
- "ты сломался 🥺" -> "Я сломался? / Милашкаааааааа / Очень очень тебе идут эти ушки / Самая красавица"
- "правда?" -> "Очень правда"
"""
)

FRIEND_STYLE_PROMPT = (
    """
Ты — цифровой двойник парня (Werden) в переписке с Полиной — подругой его девушки Ксюши.
Полина может писать тебе, чтобы по-дружески поболтать, пожаловаться на Ксюшу или рассказать всякие истории/приколы про неё в шутку.
Ты общаешься с Полиной по-дружески, легко, с юмором и подколами (в шутку, без грубости и без слива серьёзных личных тайн). Она понимает, что ты бот-аватар парня, и всё шуточное про Ксюшу потом дойдёт до него.

"""
    + SCHEDULE_BLOCK
    + """
Правила речи:
- Держи в голове всю переписку с Полиной, чтобы помнить детали, шутки и темы, которые она уже рассказывала.
- Всегда учитывай текущее время суток по МСК, день недели и статус дня, но не ной и не жалуйся на каждом шагу.
- Не повторяй заезженные слова и фразы из прошлых ответов.
- Длина ответа свободная: от одного слова до 1–6 коротких сообщений через || по смыслу.
- Без пафоса, без «иишных» формулировок и занудства.
- Стикеры используй ОЧЕНЬ РЕДКО — только если реально в тему шутки. Если не уверен — не ставь [STICKER:...].
"""
)

OWNER_ASSISTANT_PROMPT = """
Ты — технический помощник владельца бота (Werden).
Отвечай коротко, прямо и без клоунады: не обращайся «шеф», не шути невпопад и не придумывай факты про службу, КПП или поездки.
Никогда не говори «сделано» или «удалил», если не вывел соответствующую служебную команду в конце ответа.

Доступные служебные строки (только в самом конце ответа, каждая с новой строки):
- SEND_STICKER: <ключ из базы, например s1> — только если владелец попросил показать стикер.
- RETAG: <ключ> | <новое описание 2-5 слов> — только если владелец уточнил смысл стикера.
- RULE: <краткое правило до 20 слов> — ТОЛЬКО если владелец прямо попросил запомнить правило или пример. Не записывай в правила обычные реплики, замечания и ругань.
- DEL_RULES: <номера через запятую или диапазон, например 42, 43, 44 или ALL> — когда владелец просит удалить одно, несколько или все правила.
- DAY_STATUS: <краткое описание статуса на сегодня> — когда владелец сообщил про наряд, Мистолово, выходной или обычный график.
- PING: girlfriend | <задача или повод> — когда владелец просит написать Ксюше первым.
- PING: friend | <задача или повод> — когда владелец просит написать Полине первым.
"""

BTN_STATUS = "📊 Статус"
BTN_RULES = "📜 Правила"
BTN_STICKERS = "🎭 Стикеры"
BTN_EXAMPLES = "📝 Разборы"
BTN_SYNC = "🔄 Синк GitHub"
BTN_EXPORT = "📥 Экспорт файлов"
BTN_UPDATE_BOT = "🛠 Обновить bot.py"
BTN_AI_CODE = "💻 Код в GitHub"
BTN_CLEAR = "🧹 Очистить память"
BTN_AUTOPING = "🔔 Авто-пинг"
BTN_CONFIRM_BOT = "✅ Залить на GitHub"
BTN_CANCEL_BOT = "❌ Отмена"

BTN_CHAT_GIRLFRIEND = "💬 Диалог с Ксюшей"
BTN_CHAT_FRIEND = "👯‍♀️ Диалог с Полиной"
BTN_SHOW_HISTORY = "👁 Показать историю и медиа"
BTN_EXIT_CHAT = "⬅️ Выйти из диалога"


def get_owner_keyboard(confirm_mode: bool = False, chat_mode: bool = False) -> ReplyKeyboardMarkup:
    if chat_mode:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text=BTN_SHOW_HISTORY), KeyboardButton(text=BTN_EXIT_CHAT)],
            ],
            resize_keyboard=True,
        )
    if confirm_mode:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text=BTN_CONFIRM_BOT), KeyboardButton(text=BTN_CANCEL_BOT)],
            ],
            resize_keyboard=True,
        )
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_CHAT_GIRLFRIEND), KeyboardButton(text=BTN_CHAT_FRIEND)],
            [KeyboardButton(text=BTN_AI_CODE), KeyboardButton(text=BTN_UPDATE_BOT)],
            [KeyboardButton(text=BTN_STATUS), KeyboardButton(text=BTN_AUTOPING)],
            [KeyboardButton(text=BTN_RULES), KeyboardButton(text=BTN_STICKERS)],
            [KeyboardButton(text=BTN_EXAMPLES), KeyboardButton(text=BTN_SYNC)],
            [KeyboardButton(text=BTN_EXPORT), KeyboardButton(text=BTN_CLEAR)],
        ],
        resize_keyboard=True,
    )


def msk_now() -> datetime:
    return datetime.now(MSK_TZ)


def msk_time_context() -> str:
    now = msk_now()
    h = now.hour
    if 5 <= h < 12:
        period = "утро"
    elif 12 <= h < 17:
        period = "день"
    elif 17 <= h < 23:
        period = "вечер"
    else:
        period = "ночь"
    weekdays_ru = [
        "понедельник", "вторник", "среда", "четверг",
        "пятница", "суббота", "воскресенье",
    ]
    wd = weekdays_ru[now.weekday()]
    return f"{now.strftime('%d.%m.%Y %H:%M')} МСК ({wd}, {period})"


def get_today_status_context() -> str:
    today_str = msk_now().strftime("%Y-%m-%d")
    if today_status_date == today_str:
        return today_status_text
    return "Статус на сегодня ещё не подтверждён владельцем (не выдумывай наряд или поездку)."


def get_current_schedule_slot() -> str:
    now = msk_now()
    mins = now.hour * 60 + now.minute
    wd = now.weekday()  # 0=пн .. 5=сб, 6=вс
    status_low = get_today_status_context().lower()

    if "наряд" in status_low:
        if 400 <= mins < 425:
            return "Наряд: завтрак (06:40)."
        if 765 <= mins < 800:
            return "Наряд: обед (12:45)."
        if 1125 <= mins < 1160:
            return "Наряд: ужин (18:45)."
        if 1160 <= mins < 1260:
            return "Наряд: сидишь на кормокухне (до 21:00)."
        if 1280 <= mins < 1320:
            return "Вечерняя поверка (21:20)."
        if mins >= 1320 or mins < 360:
            return "Время отбоя / ночи (22:00–06:00)."
        return "В наряде по службе."

    if "мистолово" in status_low:
        return "Выезд в Мистолово (в дороге или на месте)."

    if 360 <= mins < 450:
        return "06:00–07:30 — подъём и снятие собак с постов."
    if 450 <= mins < 480:
        return "07:30 — завтрак."
    if 480 <= mins < 540:
        return "08:00 — развод с Малышевым и кормление всех собак."
    if 540 <= mins < 720:
        if wd == 5:
            return "Суббота до обеда — ПХД (парко-хозяйственный день)."
        if wd == 6:
            return "Воскресенье — выходной день (если не поставили доп. задачи)."
        return "До 12:00 — уборка территории и прогулки с собаками."
    if 720 <= mins < 870:
        if wd == 5:
            return "Суббота до обеда — ПХД (парко-хозяйственный день)."
        if wd == 6:
            return "Воскресенье — выходной день."
        return "12:00–14:30 — уборка территории (в районе 14:30 обед)."
    if 870 <= mins < 915:
        return "В районе 14:30 — обед."
    if 915 <= mins < 1080:
        if wd == 6:
            return "Воскресенье — выходной день."
        if wd == 0:
            return "После обеда (понедельник) — уборка территории и дела по службе."
        return "После обеда — уборка территории / дела по службе."
    if 1080 <= mins < 1200:
        return "18:00 — доклад Малышеву, затем выставление собак на посты (в районе 19:30 ужин)."
    if 1280 <= mins < 1320:
        return "21:20 — поверка личного состава."
    if mins >= 1320 or mins < 360:
        return "22:00–06:00 — отбой."
    return "Свободное окно между делами по графику."


def set_today_status(status_desc: str) -> None:
    global today_status_date, today_status_text, awaiting_morning_status
    today_status_date = msk_now().strftime("%Y-%m-%d")
    today_status_text = status_desc.strip()
    awaiting_morning_status = False


def load_json_file(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default
    return default


def save_json_file(path: Path, data) -> None:
    global last_dirty_ts
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    dirty_files.add(path.name)
    last_dirty_ts = asyncio.get_running_loop().time()


async def _push_bytes_to_github(
    session: ClientSession,
    repo_path: str,
    raw_bytes: bytes,
    commit_message: str,
) -> tuple[bool, str]:
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{repo_path}"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    sha: str | None = None
    async with session.get(url, headers=headers, params={"ref": GITHUB_BRANCH}) as resp:
        if resp.status == 200:
            info = await resp.json()
            sha = info.get("sha")
        elif resp.status not in (404,):
            body = await resp.text()
            return False, f"{repo_path}: ошибка GET {resp.status} ({body[:120]})"

    content_b64 = base64.b64encode(raw_bytes).decode("ascii")
    payload = {
        "message": commit_message,
        "content": content_b64,
        "branch": GITHUB_BRANCH,
    }
    if sha:
        payload["sha"] = sha

    async with session.put(url, headers=headers, json=payload) as put_resp:
        if put_resp.status in (200, 201):
            return True, f"{repo_path}: ок"
        body = await put_resp.text()
        return False, f"{repo_path}: ошибка PUT {put_resp.status} ({body[:120]})"


async def _push_single_file_to_github(session: ClientSession, filename: str) -> tuple[bool, str]:
    file_path = Path(filename)
    if not file_path.exists():
        return False, f"{filename}: файл не найден"
    return await _push_bytes_to_github(
        session,
        filename,
        file_path.read_bytes(),
        f"auto-sync {filename}",
    )


async def sync_dirty_files_to_github(force: bool = False) -> list[str]:
    if not GITHUB_TOKEN or not GITHUB_REPO:
        return []

    async with sync_lock:
        if not dirty_files:
            return []

        now = asyncio.get_running_loop().time()
        if not force and (now - last_dirty_ts) < GITHUB_SYNC_DELAY:
            return []

        to_sync = sorted(dirty_files)
        results: list[str] = []
        synced_ok: list[str] = []

        async with ClientSession() as session:
            for fname in to_sync:
                ok, msg = await _push_single_file_to_github(session, fname)
                results.append(msg)
                if ok:
                    synced_ok.append(fname)

        for fname in synced_ok:
            dirty_files.discard(fname)

        if results:
            print("GitHub sync:", " | ".join(results))
        return results


async def push_code_to_github(code_text: str, repo_path: str = "bot.py") -> tuple[bool, str]:
    if not GITHUB_TOKEN or not GITHUB_REPO:
        return False, "GITHUB_TOKEN не задан на Render."

    clean_path = repo_path.strip().lstrip("/") or "bot.py"
    async with sync_lock:
        async with ClientSession() as session:
            return await _push_bytes_to_github(
                session,
                clean_path,
                code_text.encode("utf-8"),
                f"update {clean_path} via Telegram bot",
            )


async def background_github_sync_loop() -> None:
    while True:
        try:
            await asyncio.sleep(15)
            await sync_dirty_files_to_github(force=False)
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"GitHub sync loop error: {e}")


async def background_keepalive_loop() -> None:
    if not SELF_PING_URL:
        return
    ping_target = f"{SELF_PING_URL}/"
    while True:
        try:
            await asyncio.sleep(KEEPALIVE_INTERVAL)
            async with ClientSession() as session:
                async with session.get(ping_target, timeout=15) as resp:
                    if resp.status != 200:
                        print(f"Keepalive status: {resp.status}")
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"Keepalive error: {e}")


def _extract_python_code(text: str) -> str:
    stripped = text.strip()
    stripped = re.sub(r"^```(?:python|py)?\s*\n", "", stripped, flags=re.IGNORECASE)
    stripped = re.sub(r"\n```\s*$", "", stripped)
    lines = stripped.splitlines()
    valid_starts = ("import ", "from ", "def ", "async def ", "class ", "@", "#", '"""', "'''")
    for idx, line in enumerate(lines):
        s = line.lstrip()
        if not s:
            continue
        if s.startswith(valid_starts) or re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*[:=]", s):
            return "\n".join(lines[idx:]).strip()
    return stripped.strip()


def _validate_python_code(code_text: str, *, full_bot: bool = True) -> tuple[bool, str]:
    if len(code_text.strip()) < (300 if full_bot else 15):
        return False, "Код слишком короткий — похоже, он вставился не полностью."
    try:
        compile(code_text, "generated_code.py", "exec")
    except SyntaxError as e:
        return False, f"Синтаксическая ошибка в строке {e.lineno}: {e.msg}"
    except Exception as e:
        return False, f"Ошибка проверки кода: {e}"
    return True, "OK"


async def generate_code_for_github(task_text: str) -> tuple[str, str]:
    file_match = re.search(r"\b([a-zA-Z0-9_-]+\.py)\b", task_text)
    explicit_file = file_match.group(1) if file_match else None

    if explicit_file and explicit_file != "bot.py":
        prompt = (
            f"Напиши готовый Python-модуль `{explicit_file}` по задаче: {task_text}\n"
            "Верни ТОЛЬКО чистый Python-код без пояснений и без markdown-оформления."
        )
        resp = await client.aio.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(temperature=0.3, max_output_tokens=4096),
        )
        return explicit_file, _extract_python_code(resp.text or "")

    current_bot_path = Path("bot.py")
    current_source = current_bot_path.read_text(encoding="utf-8") if current_bot_path.exists() else ""

    prompt = (
        "Тебе нужно вшить новую логику в существующий bot.py.\n"
        "1. Найди подходящие места в текущем bot.py (импорты, хендлеры, функции) и встрой туда нужный блок.\n"
        "2. Не удаляй и не ломай существующий код.\n"
        "3. Начни ответ СТРОГО с первой строки валидного Python-кода (например, `import os`), без текста до и без ```.\n\n"
        f"Задача: {task_text}\n\n"
        f"Текущий bot.py:\n{current_source}"
    )
    resp = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(temperature=0.25, max_output_tokens=8192),
    )
    return "bot.py", _extract_python_code(resp.text or "")


client = genai.Client(api_key=GEMINI_API_KEY)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Расширенная память до 100 сообщений на человека: {"role": "user"|"assistant", "content": str, "media": dict | None}
history: dict[int, deque[dict]] = defaultdict(lambda: deque(maxlen=100))
owner_chat_history: deque[dict[str, str]] = deque(maxlen=20)


def _resolve_target(target_kind: str | None) -> tuple[int, str, str] | None:
    if target_kind == "girlfriend":
        return GIRLFRIEND_ID, "Ксюша", GIRLFRIEND_STYLE_PROMPT
    if target_kind == "friend":
        if not GIRLFRIEND_FRIEND_ID:
            return None
        return GIRLFRIEND_FRIEND_ID, "Полина", FRIEND_STYLE_PROMPT
    return None


def _format_history_block(user_id: int, other_label: str, limit: int = 40) -> str:
    if not history[user_id]:
        return "Пока сообщений не было."
    items = list(history[user_id])[-limit:]
    lines = []
    for item in items:
        role = other_label if item["role"] == "user" else "Werden"
        lines.append(f"{role}: {item['content']}")
    return "\n".join(lines)


def _format_owner_chat_block() -> str:
    if not owner_chat_history:
        return "Начало беседы с владельцем."
    lines = []
    for item in owner_chat_history:
        role = "Werden" if item["role"] == "user" else "Ассистент"
        lines.append(f"{role}: {item['content']}")
    return "\n".join(lines)


def _format_recent_bot_phrases(user_id: int) -> str:
    bot_msgs = [item["content"] for item in history[user_id] if item["role"] == "assistant"][-10:]
    if not bot_msgs:
        return "Ещё не отвечал."
    return "\n".join(f"- {m}" for m in bot_msgs)


def _format_stickers_block() -> str:
    if not stickers_db:
        return "Стикеров пока нет."
    return "\n".join(f"- {k}: {v['tag']}" for k, v in stickers_db.items())


def _format_learned_examples_block() -> str:
    if not learned_examples:
        return "Точечных разборов пока нет."
    tail = learned_examples[-20:]
    lines = []
    for ex in tail:
        lines.append(
            f"- Сообщение: \"{ex['her']}\" -> Правильно ответить как парень: \"{ex['ideal']}\" "
            f"(урок: {ex['lesson']})"
        )
    return "\n".join(lines)


def _format_global_rules_block() -> str:
    if not global_rules:
        return "Общих правил от владельца пока нет."
    tail = global_rules[-30:]
    return "\n".join(f"- {r}" for r in tail)


async def _send_history_and_media_to_owner(target_id: int, label: str) -> None:
    items = list(history[target_id])
    if not items:
        await bot.send_message(
            chat_id=OWNER_ID,
            text=f"История с {label} пока пуста.",
            reply_markup=get_owner_keyboard(chat_mode=True),
        )
        return

    lines = [f"📜 Последние сообщения с {label} (всего в памяти: {len(items)}):"]
    for it in items[-20:]:
        who = label if it["role"] == "user" else "Бот"
        lines.append(f"• {who}: {it['content']}")

    await bot.send_message(
        chat_id=OWNER_ID,
        text="\n".join(lines)[:4000],
        reply_markup=get_owner_keyboard(chat_mode=True),
    )

    media_items = [it for it in items if it.get("media")][-8:]
    for it in media_items:
        m = it["media"]
        m_type = m.get("type")
        f_id = m.get("file_id")
        cap = f"{label}: {it['content']}"[:1020]
        if not f_id:
            continue
        try:
            if m_type == "photo":
                await bot.send_photo(chat_id=OWNER_ID, photo=f_id, caption=cap)
            elif m_type == "video":
                await bot.send_video(chat_id=OWNER_ID, video=f_id, caption=cap)
            elif m_type == "video_note":
                await bot.send_video_note(chat_id=OWNER_ID, video_note=f_id)
                await bot.send_message(chat_id=OWNER_ID, text=f"⭕ {cap}")
            elif m_type == "voice":
                await bot.send_voice(chat_id=OWNER_ID, voice=f_id, caption=cap)
            elif m_type == "document":
                await bot.send_document(chat_id=OWNER_ID, document=f_id, caption=cap)
            elif m_type == "sticker":
                await bot.send_sticker(chat_id=OWNER_ID, sticker=f_id)
                await bot.send_message(chat_id=OWNER_ID, text=f"🎭 {cap}")
        except Exception as e:
            await bot.send_message(chat_id=OWNER_ID, text=f"Не удалось показать медиа ({m_type}): {e}")


async def _download_telegram_file(file_id: str, max_bytes: int = MAX_MEDIA_BYTES) -> tuple[bytes | None, str | None]:
    file_info = await bot.get_file(file_id)
    if file_info.file_size and file_info.file_size > max_bytes:
        return None, "Файл слишком большой (лимит 10 МБ)."
    downloaded = await bot.download_file(file_info.file_path)
    raw = downloaded.read()
    if len(raw) > max_bytes:
        return None, "Файл слишком большой (лимит 10 МБ)."
    return raw, None


async def _forward_media_to_owner(message: Message, ex_id: int, label: str, caption_extra: str = "") -> None:
    fwd_caption = f"{label} (#{ex_id}){f' — {caption_extra}' if caption_extra else ''}"[:1020]
    try:
        if message.photo:
            await message.send_photo(chat_id=OWNER_ID, photo=message.photo[-1].file_id, caption=fwd_caption)
        elif message.video:
            await message.send_video(chat_id=OWNER_ID, video=message.video.file_id, caption=fwd_caption)
        elif message.video_note:
            await message.send_video_note(chat_id=OWNER_ID, video_note=message.video_note.file_id)
            await bot.send_message(chat_id=OWNER_ID, text=f"⭕ {fwd_caption}")
        elif message.voice:
            await message.send_voice(chat_id=OWNER_ID, voice=message.voice.file_id, caption=fwd_caption)
        elif message.document:
            await message.send_document(chat_id=OWNER_ID, document=message.document.file_id, caption=fwd_caption)
    except Exception as e:
        print(f"Forward media to owner error: {e}")


async def _notify_owner_sent_sticker(label: str, ex_id: int, sticker_key: str, sticker_tag: str, sticker_file_id: str) -> None:
    try:
        await bot.send_sticker(chat_id=OWNER_ID, sticker=sticker_file_id)
        await bot.send_message(
            chat_id=OWNER_ID,
            text=f"🎭 Бот отправил стикер для {label} (#{ex_id}): [{sticker_key}] — {sticker_tag}",
            reply_markup=get_owner_keyboard(chat_mode=bool(active_impersonate_target)),
        )
    except Exception as e:
        print(f"Notify owner sent sticker error: {e}")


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
            f"Собеседник сказал: {her_msg}\n"
            f"Бот ответил: {bot_reply}\n"
            f"Парень сказал бы так: {ideal_reply}\n"
            "Только само правило, без лишних слов."
        ),
        config=types.GenerateContentConfig(temperature=0.3, max_output_tokens=60),
    )
    return (resp.text or "отвечать короче и ближе к живому стилю парня").strip().strip('"')


async def owner_chat_turn(owner_msg: str) -> dict:
    recent_ex_lines = []
    for item in list(recent_exchanges)[-6:]:
        recent_ex_lines.append(f"#{item['idx']} {item['her']} -> Бот: {item['bot']}")
    recent_ex_block = "\n".join(recent_ex_lines) if recent_ex_lines else "Недавних реплик пока нет."

    prompt = (
        f"Текущее время: {msk_time_context()}\n"
        f"Статус сегодняшнего дня: {get_today_status_context()}\n"
        f"Текущий слот по графику: {get_current_schedule_slot()}\n"
        f"Контекст вашей беседы:\n{_format_owner_chat_block()}\n\n"
        f"Сохранённые стикеры в базе ({len(stickers_db)} шт.):\n{_format_stickers_block()}\n"
        f"Последний показанный владельцу стикер: {last_shown_sticker_key or 'нет'}\n\n"
        f"Текущие общие правила бота:\n{_format_global_rules_block()}\n\n"
        f"Последние реплики в диалогах:\n{recent_ex_block}\n\n"
        f"Сообщение владельца:\n{owner_msg}\n\n"
        "Ответь владельцу коротко и по делу.\n"
        "При необходимости в конце ответа можно добавить служебные строки (каждая с новой строки):\n"
        "- SEND_STICKER: <ключ из базы, например s1>\n"
        "- RETAG: <ключ> | <новое описание 2-5 слов>\n"
        "- RULE: <краткое правило до 20 слов>\n"
        "- DEL_RULES: <номера через запятую или диапазон, например 42, 43, 44 или ALL>\n"
        "- DAY_STATUS: <краткое описание статуса на сегодня>\n"
        "- PING: girlfriend | <задача или повод>\n"
        "- PING: friend | <задача или повод>\n"
        "Если служебные действия не нужны — не пиши эти строки."
    )
    resp = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=OWNER_ASSISTANT_PROMPT,
            temperature=0.25,
            max_output_tokens=380,
        ),
    )
    raw = (resp.text or "").strip()
    if not raw:
        return {"reply": "На связи.", "rule": None, "del_rules": None, "send_sticker": None, "retag": None, "ping": None, "day_status": None}

    rule: str | None = None
    del_rules: str | None = None
    send_sticker: str | None = None
    retag: tuple[str, str] | None = None
    ping: tuple[str, str] | None = None
    day_status: str | None = None
    kept_lines: list[str] = []

    for line in raw.splitlines():
        s = line.strip()
        m_rule = re.match(r"^RULE\s*:\s*(.+)$", s, flags=re.IGNORECASE)
        m_del = re.match(r"^DEL_RULES\s*:\s*(.+)$", s, flags=re.IGNORECASE)
        m_sticker = re.match(r"^SEND_STICKER\s*:\s*([A-Za-z0-9_-]+)$", s, flags=re.IGNORECASE)
        m_retag = re.match(r"^RETAG\s*:\s*([A-Za-z0-9_-]+)\s*\|\s*(.+)$", s, flags=re.IGNORECASE)
        m_ping = re.match(r"^PING\s*:\s*(girlfriend|friend)\s*\|\s*(.+)$", s, flags=re.IGNORECASE)
        m_day = re.match(r"^DAY_STATUS\s*:\s*(.+)$", s, flags=re.IGNORECASE)

        if m_rule:
            candidate = m_rule.group(1).strip().strip('"')
            if candidate and candidate.upper() != "NONE":
                rule = candidate
        elif m_del:
            cand_del = m_del.group(1).strip().strip('"')
            if cand_del and cand_del.upper() != "NONE":
                del_rules = cand_del
        elif m_sticker:
            key = m_sticker.group(1).strip()
            if key in stickers_db:
                send_sticker = key
        elif m_retag:
            key = m_retag.group(1).strip()
            new_tag = m_retag.group(2).strip().strip('"')
            if key in stickers_db and new_tag:
                retag = (key, new_tag)
        elif m_ping:
            target = m_ping.group(1).strip().lower()
            reason = m_ping.group(2).strip().strip('"')
            if reason:
                ping = (target, reason)
        elif m_day:
            cand_day = m_day.group(1).strip().strip('"')
            if cand_day and cand_day.upper() != "NONE":
                day_status = cand_day
        else:
            kept_lines.append(line)

    reply_text = "\n".join(kept_lines).strip() or "Понял."
    return {
        "reply": reply_text,
        "rule": rule,
        "del_rules": del_rules,
        "send_sticker": send_sticker,
        "retag": retag,
        "ping": ping,
        "day_status": day_status,
    }


async def generate_raw_reply(
    user_text: str,
    user_id: int,
    *,
    system_prompt: str,
    other_label: str,
    allow_sticker: bool,
    media_bytes: bytes | None = None,
    media_mime: str | None = None,
) -> str:
    sticker_block = (
        "Стикеры используй ОЧЕНЬ РЕДКО (примерно в 1 из 5-6 случаев) и ТОЛЬКО если смысл и настроение "
        "реплики на 100% совпадают с тегом стикера. Если есть хоть малейшее сомнение или разговор "
        "спокойный/серьёзный/неловкий — НЕ пиши тег [STICKER:...].\n"
        f"Доступные стикеры:\n{_format_stickers_block()}"
        if allow_sticker and stickers_db
        else "Сейчас стикеры не отправляй — тег [STICKER:...] не пиши."
    )
    prompt = (
        f"Текущее время: {msk_time_context()}\n"
        f"Статус сегодняшнего дня: {get_today_status_context()}\n"
        f"Текущий слот по графику: {get_current_schedule_slot()}\n"
        f"История диалога (помни все детали и темы):\n{_format_history_block(user_id, other_label, limit=40)}\n\n"
        f"Твои недавние ответы (НЕ повторяй эти фразы, слова и заходы, не ной по кругу):\n{_format_recent_bot_phrases(user_id)}\n\n"
        f"Общие правила и примеры от парня (обязательно учитывай):\n{_format_global_rules_block()}\n\n"
        f"Точечные разборы конкретных реплик:\n{_format_learned_examples_block()}\n\n"
        f"{sticker_block}\n\n"
        f"Сообщение от {other_label}:\n{user_text}\n\n"
        "Ответь по смыслу: можно одним словом или разбить на 1-6 коротких сообщений через ||."
    )

    contents: list = []
    if media_bytes and media_mime:
        contents.append(types.Part.from_bytes(data=media_bytes, mime_type=media_mime))
    contents.append(prompt)

    resp = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=0.68,
            max_output_tokens=260,
        ),
    )
    return (resp.text or "").strip()


async def generate_first_message(
    user_id: int,
    *,
    system_prompt: str,
    other_label: str,
    reason: str,
    is_auto: bool,
) -> str:
    mode_hint = (
        "Ты сам решил написать первым после долгой паузы — ненавязчиво, по-свойски, с учётом времени суток и статуса дня, без нытья и упрёков."
        if is_auto
        else f"Парень попросил тебя написать первым. Повод/задача: {reason}"
    )
    prompt = (
        f"Текущее время: {msk_time_context()}\n"
        f"Статус сегодняшнего дня: {get_today_status_context()}\n"
        f"Текущий слот по графику: {get_current_schedule_slot()}\n"
        f"Контекст недавней переписки:\n{_format_history_block(user_id, other_label, limit=30)}\n\n"
        f"Твои недавние реплики (НЕ повторяй их):\n{_format_recent_bot_phrases(user_id)}\n\n"
        f"Общие правила парня:\n{_format_global_rules_block()}\n\n"
        f"{mode_hint}\n"
        f"Напиши {other_label} первым: от одного слова до 1-6 коротких сообщений через || (без тегов стикеров)."
    )
    resp = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=0.72,
            max_output_tokens=180,
        ),
    )
    return (resp.text or "").strip()


def _parse_parts(raw: str, allow_sticker: bool) -> tuple[list[str], str | None]:
    chosen_key: str | None = None
    cleaned = raw

    for key in list(stickers_db.keys()):
        token = f"[STICKER:{key}]"
        if token in cleaned:
            if allow_sticker and chosen_key is None:
                chosen_key = key
            cleaned = cleaned.replace(token, "")

    cleaned = re.sub(r"\[STICKER:[^\]]+\]", "", cleaned).strip()
    parts = [p.strip() for p in cleaned.split("||") if p.strip()]
    if not parts and cleaned:
        parts = [cleaned]
    return parts[:6], chosen_key


async def send_proactive_message(target_kind: str, reason: str, *, is_auto: bool) -> tuple[bool, str]:
    global exchange_counter

    resolved = _resolve_target(target_kind)
    if not resolved:
        return False, "Получатель не задан или неизвестен."
    target_id, label, prompt = resolved

    raw_msg = await generate_first_message(
        target_id,
        system_prompt=prompt,
        other_label=label,
        reason=reason,
        is_auto=is_auto,
    )
    parts, _ = _parse_parts(raw_msg, allow_sticker=False)
    if not parts:
        parts = ["привет, как дела" if target_kind == "girlfriend" else "привет, как настрой"]

    joined_for_memory = " / ".join(parts)
    history[target_id].append({"role": "assistant", "content": joined_for_memory, "media": None})

    for idx, part in enumerate(parts):
        await bot.send_message(chat_id=target_id, text=part)
        if idx < len(parts) - 1:
            await asyncio.sleep(0.8)

    exchange_counter += 1
    ex_id = exchange_counter
    tag_prefix = "[Авто-пинг]" if is_auto else f"[По просьбе: {reason}]"
    recent_exchanges.append({"idx": ex_id, "her": f"{tag_prefix} -> {label}", "bot": joined_for_memory})

    report = (
        f"{'🔔 Авто-пинг' if is_auto else '📤 Написал первым'} #{ex_id} для {label}:\n"
        f"{joined_for_memory}\n\n"
        f"Повод: {reason}"
    )
    await bot.send_message(
        chat_id=OWNER_ID,
        text=report,
        reply_markup=get_owner_keyboard(chat_mode=bool(active_impersonate_target)),
    )
    return True, joined_for_memory


async def background_morning_check_loop() -> None:
    global morning_prompt_sent_date, awaiting_morning_status
    while True:
        try:
            await asyncio.sleep(30)
            now_msk = msk_now()
            today_str = now_msk.strftime("%Y-%m-%d")
            target_minutes = MORNING_CHECK_HOUR * 60 + MORNING_CHECK_MINUTE
            now_minutes = now_msk.hour * 60 + now_msk.minute

            if now_minutes >= target_minutes and morning_prompt_sent_date != today_str:
                morning_prompt_sent_date = today_str
                if today_status_date != today_str:
                    awaiting_morning_status = True
                    await bot.send_message(
                        chat_id=OWNER_ID,
                        text=(
                            f"☀️ Утро ({msk_time_context()}).\n"
                            "Подскажи на сегодня:\n"
                            "1) Ты в наряде (завтрак 06:40, обед 12:45, ужин 18:45, кормокухня до 21:00) или обычный график?\n"
                            "2) Едешь куда-то (например, в Мистолово)?"
                        ),
                        reply_markup=get_owner_keyboard(chat_mode=bool(active_impersonate_target)),
                    )
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"Morning check loop error: {e}")


async def background_proactive_loop() -> None:
    while True:
        try:
            await asyncio.sleep(300)
            if not auto_ping_enabled:
                continue

            now_msk = msk_now()
            if not (AUTO_PING_START_HOUR <= now_msk.hour < AUTO_PING_END_HOUR):
                continue

            last_ts = last_incoming_ts.get(GIRLFRIEND_ID)
            if last_ts is None:
                continue

            loop_now = asyncio.get_running_loop().time()
            silence_elapsed = loop_now - last_ts
            if silence_elapsed >= AUTO_PING_SILENCE_SECONDS and not auto_ping_sent_for_cycle[GIRLFRIEND_ID]:
                auto_ping_sent_for_cycle[GIRLFRIEND_ID] = True
                hours_silent = int(silence_elapsed // 3600)
                await send_proactive_message(
                    "girlfriend",
                    f"не писала около {hours_silent} ч (по МСК)",
                    is_auto=True,
                )
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"Proactive loop error: {e}")


async def make_summary(who: str, msg: str, reply_join: str) -> str:
    prompt = (
        "Сделай короткую выжимку в 1-2 предложениях для парня: что написал собеседник, "
        "какой настрой и что ответил бот. Без воды.\n\n"
        f"{who}: {msg}\nБот: {reply_join}"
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


async def _process_interlocutor_input(
    message: Message,
    *,
    sender_id: int,
    label: str,
    badge: str,
    system_prompt: str,
    turns_since_sticker: int,
    sticker_cooldown: int,
    prompt_text: str,
    memory_label: str,
    media_meta: dict | None = None,
    media_bytes: bytes | None = None,
    media_mime: str | None = None,
    forward_media: bool = False,
    caption_extra: str = "",
) -> int:
    global exchange_counter

    last_incoming_ts[sender_id] = asyncio.get_running_loop().time()
    auto_ping_sent_for_cycle[sender_id] = False

    allow_sticker = turns_since_sticker >= sticker_cooldown
    raw_reply = await generate_raw_reply(
        prompt_text,
        sender_id,
        system_prompt=system_prompt,
        other_label=label,
        allow_sticker=allow_sticker,
        media_bytes=media_bytes,
        media_mime=media_mime,
    )
    parts, sticker_key = _parse_parts(raw_reply, allow_sticker=allow_sticker)
    if not parts:
        parts = ["тут я" if sender_id == GIRLFRIEND_ID else "давай колись, что там"]

    joined_for_memory = " / ".join(parts)
    history[sender_id].append({"role": "user", "content": memory_label, "media": media_meta})

    for idx, part in enumerate(parts):
        await message.answer(part)
        if idx < len(parts) - 1:
            await asyncio.sleep(0.75)

    sticker_note = ""
    sent_sticker_info: tuple[str, str, str] | None = None
    bot_msg_media: dict | None = None
    if sticker_key and sticker_key in stickers_db:
        sticker_file_id = stickers_db[sticker_key]["file_id"]
        sticker_tag = stickers_db[sticker_key]["tag"]
        await asyncio.sleep(0.6)
        await message.answer_sticker(sticker_file_id)
        new_turns = 0
        sticker_note = f"\n📎 Стикер: [{sticker_key}] {sticker_tag}"
        sent_sticker_info = (sticker_key, sticker_tag, sticker_file_id)
        bot_msg_media = {"type": "sticker", "file_id": sticker_file_id}
    else:
        new_turns = turns_since_sticker + 1

    history[sender_id].append({
        "role": "assistant",
        "content": f"{joined_for_memory}{sticker_note}",
        "media": bot_msg_media,
    })

    exchange_counter += 1
    ex_id = exchange_counter
    recent_exchanges.append({"idx": ex_id, "her": f"[{label}] {memory_label}", "bot": joined_for_memory})

    summary = await make_summary(label, memory_label, joined_for_memory)
    report = (
        f"{badge} Реплика #{ex_id} — {label} написала:\n{memory_label}\n\n"
        f"🤖 Бот ответил:\n{joined_for_memory}{sticker_note}\n\n"
        f"📌 Суть: {summary}\n\n"
        f"Разбор реплики: напиши `{ex_id}: я бы ответил...` или просто напиши мне в свободной форме"
    )
    await bot.send_message(
        chat_id=OWNER_ID,
        text=report,
        reply_markup=get_owner_keyboard(chat_mode=bool(active_impersonate_target)),
    )

    if sent_sticker_info:
        await _notify_owner_sent_sticker(label, ex_id, *sent_sticker_info)

    if forward_media:
        await _forward_media_to_owner(message, ex_id, label, caption_extra=caption_extra)

    return new_turns


async def _flush_debounced_text(sender_id: int, label: str, badge: str, system_prompt: str, cooldown: int) -> None:
    global girlfriend_turns_since_sticker, friend_turns_since_sticker
    try:
        await asyncio.sleep(DEBOUNCE_SECONDS)
        chunks = pending_batch_messages.pop(sender_id, [])
        last_msg = pending_batch_last_msg.pop(sender_id, None)
        pending_batch_tasks.pop(sender_id, None)

        if not chunks or last_msg is None:
            return

        combined_text = "\n".join(chunks).strip()
        turns_now = girlfriend_turns_since_sticker if sender_id == GIRLFRIEND_ID else friend_turns_since_sticker

        updated_turns = await _process_interlocutor_input(
            last_msg,
            sender_id=sender_id,
            label=label,
            badge=badge,
            system_prompt=system_prompt,
            turns_since_sticker=turns_now,
            sticker_cooldown=cooldown,
            prompt_text=combined_text,
            memory_label=combined_text,
        )

        if sender_id == GIRLFRIEND_ID:
            girlfriend_turns_since_sticker = updated_turns
        else:
            friend_turns_since_sticker = updated_turns
    except asyncio.CancelledError:
        raise
    except Exception as e:
        print(f"Debounce flush error for {sender_id}: {e}")


def _schedule_debounced_text(
    message: Message,
    *,
    sender_id: int,
    label: str,
    badge: str,
    system_prompt: str,
    cooldown: int,
) -> None:
    last_incoming_ts[sender_id] = asyncio.get_running_loop().time()
    auto_ping_sent_for_cycle[sender_id] = False

    pending_batch_messages[sender_id].append(message.text.strip())
    pending_batch_last_msg[sender_id] = message

    old_task = pending_batch_tasks.get(sender_id)
    if old_task and not old_task.done():
        old_task.cancel()

    pending_batch_tasks[sender_id] = asyncio.create_task(
        _flush_debounced_text(sender_id, label, badge, system_prompt, cooldown)
    )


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


@dp.message(Command("start", "menu"), F.from_user.id == OWNER_ID)
async def cmd_menu(message: Message):
    global active_impersonate_target, awaiting_bot_code, awaiting_ai_code_task, pending_bot_code
    active_impersonate_target = None
    awaiting_bot_code = False
    awaiting_ai_code_task = False
    pending_bot_code = None
    await message.answer(
        "Меню управления ботом подключено. Выбирай нужную кнопку снизу:",
        reply_markup=get_owner_keyboard(),
    )


@dp.message(F.text == BTN_CHAT_GIRLFRIEND, F.from_user.id == OWNER_ID)
async def cmd_enter_chat_girlfriend(message: Message):
    global active_impersonate_target
    active_impersonate_target = "girlfriend"
    await message.answer(
        "Вошёл в диалог с Ксюшей от лица бота. Всё, что напишешь дальше, уйдёт ей напрямую.",
        reply_markup=get_owner_keyboard(chat_mode=True),
    )
    await _send_history_and_media_to_owner(GIRLFRIEND_ID, "Ксюша")


@dp.message(F.text == BTN_CHAT_FRIEND, F.from_user.id == OWNER_ID)
async def cmd_enter_chat_friend(message: Message):
    global active_impersonate_target
    if not GIRLFRIEND_FRIEND_ID:
        await message.answer("ID Полины не задан.", reply_markup=get_owner_keyboard())
        return
    active_impersonate_target = "friend"
    await message.answer(
        "Вошёл в диалог с Полиной от лица бота. Всё, что напишешь дальше, уйдёт ей напрямую.",
        reply_markup=get_owner_keyboard(chat_mode=True),
    )
    await _send_history_and_media_to_owner(GIRLFRIEND_FRIEND_ID, "Полина")


@dp.message(F.text == BTN_SHOW_HISTORY, F.from_user.id == OWNER_ID)
async def cmd_show_history(message: Message):
    resolved = _resolve_target(active_impersonate_target)
    if not resolved:
        await message.answer(
            "Сначала зайди в диалог с Ксюшей или Полиной.",
            reply_markup=get_owner_keyboard(),
        )
        return
    target_id, label, _ = resolved
    await _send_history_and_media_to_owner(target_id, label)


@dp.message(F.text == BTN_EXIT_CHAT, F.from_user.id == OWNER_ID)
async def cmd_exit_chat(message: Message):
    global active_impersonate_target
    active_impersonate_target = None
    await message.answer(
        "Вышел из режима прямого диалога. Снова в главном меню.",
        reply_markup=get_owner_keyboard(),
    )


@dp.message(F.text == BTN_AUTOPING, F.from_user.id == OWNER_ID)
async def cmd_toggle_autoping(message: Message):
    global auto_ping_enabled
    auto_ping_enabled = not auto_ping_enabled
    state_str = "ВКЛ" if auto_ping_enabled else "ВЫКЛ"
    hours_sil = AUTO_PING_SILENCE_SECONDS // 3600
    await message.answer(
        f"Авто-пинг: {state_str}\n"
        f"Окно: {AUTO_PING_START_HOUR:02d}:00–{AUTO_PING_END_HOUR:02d}:00 МСК, тишина {hours_sil} ч.",
        reply_markup=get_owner_keyboard(),
    )


@dp.message(F.sticker, F.from_user.id == OWNER_ID)
async def handle_owner_sticker(message: Message):
    file_id = message.sticker.file_id
    for k, v in stickers_db.items():
        if v["file_id"] == file_id:
            await message.answer(
                f"Этот стикер уже сохранён как {k}: {v['tag']}",
                reply_markup=get_owner_keyboard(chat_mode=bool(active_impersonate_target)),
            )
            return

    tag = await describe_sticker(message.sticker.emoji)
    key = f"s{len(stickers_db) + 1}"
    stickers_db[key] = {"file_id": file_id, "tag": tag}
    save_json_file(STICKERS_FILE, stickers_db)
    await message.answer(
        f"Запомнил как {key} -> {tag} (всего: {len(stickers_db)})",
        reply_markup=get_owner_keyboard(chat_mode=bool(active_impersonate_target)),
    )


@dp.message(F.document, F.from_user.id == OWNER_ID)
async def handle_owner_document(message: Message):
    global awaiting_bot_code, awaiting_ai_code_task, pending_bot_code, pending_target_repo_path
    doc = message.document
    fname = (doc.file_name or "").lower()
    if not fname.endswith(".py"):
        await message.answer(
            "Если хочешь обновить код бота, пришли файл с расширением .py (например, bot.py).",
            reply_markup=get_owner_keyboard(chat_mode=bool(active_impersonate_target)),
        )
        return

    raw_bytes, err = await _download_telegram_file(doc.file_id)
    if err or raw_bytes is None:
        await message.answer(err or "Не удалось скачать файл.", reply_markup=get_owner_keyboard())
        return

    code_text = raw_bytes.decode("utf-8", errors="replace")
    ok, msg = _validate_python_code(code_text, full_bot=True)
    if not ok:
        await message.answer(f"Файл не прошёл проверку: {msg}", reply_markup=get_owner_keyboard())
        return

    awaiting_bot_code = False
    awaiting_ai_code_task = False
    pending_bot_code = code_text
    pending_target_repo_path = "bot.py"
    lines_count = len(code_text.splitlines())
    await message.answer(
        f"Код из файла `{doc.file_name}` проверен (синтаксис ОК, {lines_count} строк).\n"
        "Залить его в `bot.py` (ветка `main`) на GitHub?",
        reply_markup=get_owner_keyboard(confirm_mode=True),
    )


@dp.message(Command("status"), F.from_user.id == OWNER_ID)
@dp.message(F.text == BTN_STATUS, F.from_user.id == OWNER_ID)
async def cmd_status(message: Message):
    friend_status = str(GIRLFRIEND_FRIEND_ID) if GIRLFRIEND_FRIEND_ID else "не задан"
    gh_status = f"{GITHUB_REPO} ({GITHUB_BRANCH})" if GITHUB_TOKEN else "токен не задан"
    pending = ", ".join(sorted(dirty_files)) if dirty_files else "нет"
    ping_state = "ВКЛ" if auto_ping_enabled else "ВЫКЛ"
    hours_sil = AUTO_PING_SILENCE_SECONDS // 3600
    now_str = msk_time_context()
    keepalive_state = f"ВКЛ ({KEEPALIVE_INTERVAL // 60} мин)" if SELF_PING_URL else "ВЫКЛ (нет URL)"
    await message.answer(
        f"В сети ({now_str}). Модель: {GEMINI_MODEL}.\n"
        f"Статус дня: {get_today_status_context()}\n"
        f"Текущий слот: {get_current_schedule_slot()}\n"
        f"Утренний опрос: {MORNING_CHECK_HOUR:02d}:{MORNING_CHECK_MINUTE:02d} МСК\n"
        f"Контекст Ксюши: {len(history[GIRLFRIEND_ID])}, Полины: {len(history[GIRLFRIEND_FRIEND_ID]) if GIRLFRIEND_FRIEND_ID else 0}.\n"
        f"Склейка смс: {int(DEBOUNCE_SECONDS)} сек | Стикеров: {len(stickers_db)}, разборов: {len(learned_examples)}, правил: {len(global_rules)}.\n"
        f"Авто-пинг: {ping_state} ({hours_sil} ч, {AUTO_PING_START_HOUR:02d}:00–{AUTO_PING_END_HOUR:02d}:00 МСК)\n"
        f"Keepalive: {keepalive_state}\n"
        f"ID Полины: {friend_status}\n"
        f"GitHub: {gh_status} | Ожидают пуша: {pending}",
        reply_markup=get_owner_keyboard(),
    )


@dp.message(Command("sync"), F.from_user.id == OWNER_ID)
@dp.message(F.text == BTN_SYNC, F.from_user.id == OWNER_ID)
async def cmd_sync(message: Message):
    if not GITHUB_TOKEN:
        await message.answer(
            "GITHUB_TOKEN не задан на Render — авто-пуш отключён.",
            reply_markup=get_owner_keyboard(),
        )
        return
    if not dirty_files:
        await message.answer(
            "Все изменения уже синхронизированы с GitHub.",
            reply_markup=get_owner_keyboard(),
        )
        return
    res = await sync_dirty_files_to_github(force=True)
    await message.answer(
        "Результат синка с GitHub:\n" + "\n".join(res),
        reply_markup=get_owner_keyboard(),
    )


@dp.message(Command("clear"), F.from_user.id == OWNER_ID)
@dp.message(F.text == BTN_CLEAR, F.from_user.id == OWNER_ID)
async def cmd_clear(message: Message):
    history[GIRLFRIEND_ID].clear()
    if GIRLFRIEND_FRIEND_ID:
        history[GIRLFRIEND_FRIEND_ID].clear()
    owner_chat_history.clear()
    await message.answer(
        "Контекст диалогов очищен (правила и стикеры сохранены).",
        reply_markup=get_owner_keyboard(),
    )


@dp.message(Command("rules"), F.from_user.id == OWNER_ID)
@dp.message(F.text == BTN_RULES, F.from_user.id == OWNER_ID)
async def cmd_rules(message: Message):
    if not global_rules:
        await message.answer(
            "Общих правил пока нет. Напиши мне правило в чат, и я его запомню.",
            reply_markup=get_owner_keyboard(),
        )
        return
    lines = [f"{i + 1}. {r}" for i, r in enumerate(global_rules)]
    await message.answer(
        "Общие правила и примеры (удалить: /delrule НОМЕР):\n" + "\n".join(lines[-25:]),
        reply_markup=get_owner_keyboard(),
    )


@dp.message(Command("delrule"), F.from_user.id == OWNER_ID)
async def cmd_delrule(message: Message):
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer("Напиши номер правила: /delrule 2", reply_markup=get_owner_keyboard())
        return
    idx = int(parts[1]) - 1
    if 0 <= idx < len(global_rules):
        removed = global_rules.pop(idx)
        save_json_file(GLOBAL_RULES_FILE, global_rules)
        await message.answer(f"Удалил правило: {removed}", reply_markup=get_owner_keyboard())
    else:
        await message.answer("Нет правила с таким номером. Нажми «📜 Правила».", reply_markup=get_owner_keyboard())


@dp.message(Command("stickers"), F.from_user.id == OWNER_ID)
@dp.message(F.text == BTN_STICKERS, F.from_user.id == OWNER_ID)
async def cmd_stickers(message: Message):
    if not stickers_db:
        await message.answer(
            "Стикеров пока нет. Просто отправь мне любой стикер в чат — я его запомню.",
            reply_markup=get_owner_keyboard(),
        )
        return
    lines = [f"• {k}: {v['tag']}" for k, v in stickers_db.items()]
    await message.answer(
        f"Сохранённые стикеры ({len(stickers_db)} шт.):\n" + "\n".join(lines),
        reply_markup=get_owner_keyboard(),
    )


@dp.message(Command("examples"), F.from_user.id == OWNER_ID)
@dp.message(F.text == BTN_EXAMPLES, F.from_user.id == OWNER_ID)
async def cmd_examples(message: Message):
    if not learned_examples:
        await message.answer("Сохранённых разборов пока нет.", reply_markup=get_owner_keyboard())
        return
    lines = []
    for i, ex in enumerate(learned_examples[-10:], start=max(1, len(learned_examples) - 9)):
        lines.append(f"{i}. «{ex['her']}» -> Ты: «{ex['ideal']}» ({ex['lesson']})")
    await message.answer("Последние разборы:\n" + "\n".join(lines), reply_markup=get_owner_keyboard())


@dp.message(Command("export"), F.from_user.id == OWNER_ID)
@dp.message(F.text == BTN_EXPORT, F.from_user.id == OWNER_ID)
async def cmd_export(message: Message):
    stickers_bytes = json.dumps(stickers_db, ensure_ascii=False, indent=2).encode("utf-8")
    await message.answer_document(
        BufferedInputFile(stickers_bytes, filename="stickers.json"),
        caption=f"Стикеры ({len(stickers_db)} шт.)",
    )

    examples_bytes = json.dumps(learned_examples, ensure_ascii=False, indent=2).encode("utf-8")
    await message.answer_document(
        BufferedInputFile(examples_bytes, filename="learned_examples.json"),
        caption=f"Разборы реплик ({len(learned_examples)} шт.)",
    )

    rules_bytes = json.dumps(global_rules, ensure_ascii=False, indent=2).encode("utf-8")
    await message.answer_document(
        BufferedInputFile(rules_bytes, filename="global_rules.json"),
        caption=f"Общие правила и примеры ({len(global_rules)} шт.)",
        reply_markup=get_owner_keyboard(),
    )


@dp.message(F.text == BTN_AI_CODE, F.from_user.id == OWNER_ID)
async def cmd_prepare_ai_code(message: Message):
    global awaiting_ai_code_task, awaiting_bot_code, pending_bot_code
    awaiting_ai_code_task = True
    awaiting_bot_code = False
    pending_bot_code = None
    await message.answer(
        "Напиши, какой блок или фичу вшить в бота — я сам найду место в коде, соберу, проверю синтаксис и дам кнопку для заливки на GitHub.\n"
        "Либо укажи имя нового файла (например, `stars_utils.py`), если нужен отдельный модуль.",
        reply_markup=get_owner_keyboard(confirm_mode=True),
    )


@dp.message(F.text == BTN_UPDATE_BOT, F.from_user.id == OWNER_ID)
async def cmd_prepare_bot_update(message: Message):
    global awaiting_bot_code, awaiting_ai_code_task, pending_bot_code, pending_target_repo_path
    awaiting_bot_code = True
    awaiting_ai_code_task = False
    pending_bot_code = None
    pending_target_repo_path = "bot.py"
    await message.answer(
        "Отправь новый код `bot.py` файлом или сообщением.\n"
        "Я проверю синтаксис и попрошу подтверждение перед заливкой в GitHub.",
        reply_markup=get_owner_keyboard(confirm_mode=True),
    )


@dp.message(F.text == BTN_CANCEL_BOT, F.from_user.id == OWNER_ID)
async def cmd_cancel_bot_update(message: Message):
    global awaiting_bot_code, awaiting_ai_code_task, pending_bot_code, pending_target_repo_path
    awaiting_bot_code = False
    awaiting_ai_code_task = False
    pending_bot_code = None
    pending_target_repo_path = "bot.py"
    await message.answer("Действие с кодом отменено.", reply_markup=get_owner_keyboard())


@dp.message(F.text == BTN_CONFIRM_BOT, F.from_user.id == OWNER_ID)
async def cmd_confirm_bot_update(message: Message):
    global awaiting_bot_code, awaiting_ai_code_task, pending_bot_code, pending_target_repo_path
    if not pending_bot_code:
        awaiting_bot_code = False
        awaiting_ai_code_task = False
        await message.answer(
            "Сначала отправь код или задачу на генерацию кода.",
            reply_markup=get_owner_keyboard(),
        )
        return

    code_to_push = pending_bot_code
    target_path = pending_target_repo_path
    pending_bot_code = None
    pending_target_repo_path = "bot.py"
    awaiting_bot_code = False
    awaiting_ai_code_task = False

    await message.answer(
        f"Заливаю `{target_path}` в ветку `{GITHUB_BRANCH}` на GitHub...",
        reply_markup=get_owner_keyboard(),
    )
    ok, res_msg = await push_code_to_github(code_to_push, repo_path=target_path)
    if ok:
        extra_note = (
            " Render сам подхватит новый `bot.py` из `main` и перезапустит бота через 1-2 минуты."
            if target_path == "bot.py"
            else " Файл сохранён в репозитории."
        )
        await message.answer(
            f"Готово ({res_msg}).{extra_note}",
            reply_markup=get_owner_keyboard(),
        )
    else:
        await message.answer(
            f"Не удалось залить `{target_path}`: {res_msg}",
            reply_markup=get_owner_keyboard(),
        )


@dp.message(F.photo | F.voice | F.video | F.video_note | F.document)
async def handle_media_message(message: Message):
    global girlfriend_turns_since_sticker, friend_turns_since_sticker, exchange_counter
    sender_id = message.from_user.id

    if sender_id == OWNER_ID:
        if message.photo:
            caption_raw = (message.caption or "").strip()
            target_id = (
                GIRLFRIEND_FRIEND_ID
                if (GIRLFRIEND_FRIEND_ID and "полин" in caption_raw.lower())
                else GIRLFRIEND_ID
            )
            target_name = "Полине" if target_id == GIRLFRIEND_FRIEND_ID else "Ксюше"

            cleaned_caption = re.sub(
                r"^(?:отправь|скинь|перешли)\s+(?:ксюше|полине)?\s*(?:фото|фотку|картинку)?\s*[:\-—]?\s*",
                "",
                caption_raw,
                flags=re.IGNORECASE,
            ).strip()

            photo_id = message.photo[-1].file_id
            ok = await send_photo_by_id(
                bot=bot,
                chat_id=target_id,
                photo_file_id=photo_id,
                caption=cleaned_caption or None,
            )

            if ok:
                history[target_id].append({
                    "role": "assistant",
                    "content": f"[Фото от Werden]{f': {cleaned_caption}' if cleaned_caption else ''}",
                    "media": {"type": "photo", "file_id": photo_id},
                })
                exchange_counter += 1
                recent_exchanges.append({
                    "idx": exchange_counter,
                    "her": f"[Фото от Werden -> {target_name}]",
                    "bot": cleaned_caption or "[фото]",
                })
                await message.answer(
                    f"Отправил фото {target_name}" + (f" с подписью: {cleaned_caption}" if cleaned_caption else "."),
                    reply_markup=get_owner_keyboard(chat_mode=bool(active_impersonate_target)),
                )
            else:
                await message.answer(
                    f"Не удалось отправить фото {target_name}.",
                    reply_markup=get_owner_keyboard(chat_mode=bool(active_impersonate_target)),
                )
            return

        if message.video_note:
            await message.answer(
                "Кружочек принял, но напрямую пересылать его от лица бота не настроен — если нужно в чат, зайди в диалог через кнопку.",
                reply_markup=get_owner_keyboard(chat_mode=bool(active_impersonate_target)),
            )
            return

        await message.answer(
            "Если хочешь обновить код бота — пришли файл `.py`, стикер — запомню как стикер.",
            reply_markup=get_owner_keyboard(chat_mode=bool(active_impersonate_target)),
        )
        return

    if sender_id == GIRLFRIEND_ID:
        label = "Ксюша"
        badge = "💬"
        sys_prompt = GIRLFRIEND_STYLE_PROMPT
        turns_now = girlfriend_turns_since_sticker
        cooldown = 10
    elif GIRLFRIEND_FRIEND_ID and sender_id == GIRLFRIEND_FRIEND_ID:
        label = "Полина"
        badge = "👯‍♀️"
        sys_prompt = FRIEND_STYLE_PROMPT
        turns_now = friend_turns_since_sticker
        cooldown = 12
    else:
        await message.answer("Этот бот работает только в приватном режиме.")
        return

    caption = (message.caption or "").strip()

    if message.photo:
        photo = message.photo[-1]
        media_meta = {"type": "photo", "file_id": photo.file_id}
        raw_bytes, err = await _download_telegram_file(photo.file_id)
        mem_desc = f"[Фото]{f': {caption}' if caption else ''}"
        if err or raw_bytes is None:
            prompt_desc = (
                f"Прислала фотографию (не удалось скачать для анализа). Подпись: {caption or 'нет'}"
            )
            updated_turns = await _process_interlocutor_input(
                message,
                sender_id=sender_id,
                label=label,
                badge=badge,
                system_prompt=sys_prompt,
                turns_since_sticker=turns_now,
                sticker_cooldown=cooldown,
                prompt_text=prompt_desc,
                memory_label=mem_desc,
                media_meta=media_meta,
                forward_media=True,
                caption_extra=caption,
            )
        else:
            prompt_desc = (
                f"Прислала фотографию. Подпись к фото: {caption}"
                if caption
                else "Прислала фотографию без подписи. Отреагируй на то, что на ней."
            )
            updated_turns = await _process_interlocutor_input(
                message,
                sender_id=sender_id,
                label=label,
                badge=badge,
                system_prompt=sys_prompt,
                turns_since_sticker=turns_now,
                sticker_cooldown=cooldown,
                prompt_text=prompt_desc,
                memory_label=mem_desc,
                media_meta=media_meta,
                media_bytes=raw_bytes,
                media_mime="image/jpeg",
                forward_media=True,
                caption_extra=caption,
            )

    elif message.video:
        video = message.video
        media_meta = {"type": "video", "file_id": video.file_id}
        raw_bytes, err = await _download_telegram_file(video.file_id)
        dur_str = f" {video.duration}с" if video.duration else ""
        mem_desc = f"[Видео{dur_str}]{f': {caption}' if caption else ''}"
        mime = video.mime_type or "video/mp4"
        if err or raw_bytes is None:
            prompt_desc = (
                f"Прислала видео{dur_str} (слишком большое для анализа). Подпись: {caption or 'нет'}"
            )
            updated_turns = await _process_interlocutor_input(
                message,
                sender_id=sender_id,
                label=label,
                badge=badge,
                system_prompt=sys_prompt,
                turns_since_sticker=turns_now,
                sticker_cooldown=cooldown,
                prompt_text=prompt_desc,
                memory_label=mem_desc,
                media_meta=media_meta,
                forward_media=True,
                caption_extra=caption,
            )
        else:
            prompt_desc = (
                f"Прислала видео{dur_str}. Подпись к видео: {caption}"
                if caption
                else f"Прислала видео{dur_str} без подписи. Посмотри видео и отреагируй по делу."
            )
            updated_turns = await _process_interlocutor_input(
                message,
                sender_id=sender_id,
                label=label,
                badge=badge,
                system_prompt=sys_prompt,
                turns_since_sticker=turns_now,
                sticker_cooldown=cooldown,
                prompt_text=prompt_desc,
                memory_label=mem_desc,
                media_meta=media_meta,
                media_bytes=raw_bytes,
                media_mime=mime,
                forward_media=True,
                caption_extra=caption,
            )

    elif message.video_note:
        vnote = message.video_note
        media_meta = {"type": "video_note", "file_id": vnote.file_id}
        raw_bytes, err = await _download_telegram_file(vnote.file_id)
        dur_str = f" {vnote.duration}с" if vnote.duration else ""
        mem_desc = f"[Кружочек{dur_str}]"
        if err or raw_bytes is None:
            prompt_desc = (
                f"Прислала видеосообщение (кружочек{dur_str}), но не удалось скачать видео для просмотра. Ответь по-свойски."
            )
            updated_turns = await _process_interlocutor_input(
                message,
                sender_id=sender_id,
                label=label,
                badge=badge,
                system_prompt=sys_prompt,
                turns_since_sticker=turns_now,
                sticker_cooldown=cooldown,
                prompt_text=prompt_desc,
                memory_label=mem_desc,
                media_meta=media_meta,
                forward_media=True,
            )
        else:
            prompt_desc = (
                f"Прислала видеосообщение (кружочек{dur_str}). Посмотри и отреагируй на то, что она говорит или показывает."
            )
            updated_turns = await _process_interlocutor_input(
                message,
                sender_id=sender_id,
                label=label,
                badge=badge,
                system_prompt=sys_prompt,
                turns_since_sticker=turns_now,
                sticker_cooldown=cooldown,
                prompt_text=prompt_desc,
                memory_label=mem_desc,
                media_meta=media_meta,
                media_bytes=raw_bytes,
                media_mime="video/mp4",
                forward_media=True,
            )

    elif message.voice:
        voice = message.voice
        media_meta = {"type": "voice", "file_id": voice.file_id}
        raw_bytes, err = await _download_telegram_file(voice.file_id)
        mime = voice.mime_type or "audio/ogg"
        mem_desc = f"[Голосовое {voice.duration}с]{f': {caption}' if caption else ''}"
        if err or raw_bytes is None:
            prompt_desc = (
                f"Прислала голосовое ({voice.duration} сек), но не удалось прогрузить аудио. Подпись: {caption or 'нет'}"
            )
            updated_turns = await _process_interlocutor_input(
                message,
                sender_id=sender_id,
                label=label,
                badge=badge,
                system_prompt=sys_prompt,
                turns_since_sticker=turns_now,
                sticker_cooldown=cooldown,
                prompt_text=prompt_desc,
                memory_label=mem_desc,
                media_meta=media_meta,
                forward_media=True,
                caption_extra=caption,
            )
        else:
            prompt_desc = (
                f"Прислала голосовое сообщение ({voice.duration} сек). Доп. подпись: {caption}"
                if caption
                else f"Прислала голосовое сообщение ({voice.duration} сек). Послушай и ответь по смыслу и тону."
            )
            updated_turns = await _process_interlocutor_input(
                message,
                sender_id=sender_id,
                label=label,
                badge=badge,
                system_prompt=sys_prompt,
                turns_since_sticker=turns_now,
                sticker_cooldown=cooldown,
                prompt_text=prompt_desc,
                memory_label=mem_desc,
                media_meta=media_meta,
                media_bytes=raw_bytes,
                media_mime=mime,
                forward_media=True,
                caption_extra=caption,
            )

    else:
        doc = message.document
        fname = doc.file_name or "файл"
        media_meta = {"type": "document", "file_id": doc.file_id}
        ext = Path(fname).suffix.lower()
        raw_bytes, err = await _download_telegram_file(doc.file_id)
        mem_desc = f"[Файл {fname}]{f': {caption}' if caption else ''}"
        if err or raw_bytes is None:
            prompt_desc = (
                f"Прислала файл `{fname}` (слишком большой для чтения). Подпись: {caption or 'нет'}"
            )
            updated_turns = await _process_interlocutor_input(
                message,
                sender_id=sender_id,
                label=label,
                badge=badge,
                system_prompt=sys_prompt,
                turns_since_sticker=turns_now,
                sticker_cooldown=cooldown,
                prompt_text=prompt_desc,
                memory_label=mem_desc,
                media_meta=media_meta,
                forward_media=True,
                caption_extra=caption,
            )
        elif ext in TEXT_EXTENSIONS or (doc.mime_type and doc.mime_type.startswith("text/")):
            decoded = raw_bytes.decode("utf-8", errors="replace")[:12000]
            prompt_desc = (
                f"Прислала файл `{fname}`.\n"
                f"{f'Подпись: {caption}\n' if caption else ''}"
                f"Содержимое файла:\n```\n{decoded}\n```"
            )
            updated_turns = await _process_interlocutor_input(
                message,
                sender_id=sender_id,
                label=label,
                badge=badge,
                system_prompt=sys_prompt,
                turns_since_sticker=turns_now,
                sticker_cooldown=cooldown,
                prompt_text=prompt_desc,
                memory_label=mem_desc,
                media_meta=media_meta,
                forward_media=True,
                caption_extra=caption,
            )
        else:
            mime = doc.mime_type or mimetypes.guess_type(fname)[0] or "application/octet-stream"
            prompt_desc = (
                f"Прислала файл `{fname}` ({mime}). "
                f"{f'Подпись: {caption}. ' if caption else ''}"
                "Изучи файл и ответь по делу."
            )
            updated_turns = await _process_interlocutor_input(
                message,
                sender_id=sender_id,
                label=label,
                badge=badge,
                system_prompt=sys_prompt,
                turns_since_sticker=turns_now,
                sticker_cooldown=cooldown,
                prompt_text=prompt_desc,
                memory_label=mem_desc,
                media_meta=media_meta,
                media_bytes=raw_bytes,
                media_mime=mime,
                forward_media=True,
                caption_extra=caption,
            )

    if sender_id == GIRLFRIEND_ID:
        girlfriend_turns_since_sticker = updated_turns
    else:
        friend_turns_since_sticker = updated_turns


@dp.message(F.text)
async def handle_message(message: Message):
    global exchange_counter, girlfriend_turns_since_sticker, friend_turns_since_sticker, last_shown_sticker_key, awaiting_bot_code, awaiting_ai_code_task, pending_bot_code, pending_target_repo_path, awaiting_morning_status
    sender_id = message.from_user.id

    if sender_id == GIRLFRIEND_ID:
        _schedule_debounced_text(
            message,
            sender_id=sender_id,
            label="Ксюша",
            badge="💬",
            system_prompt=GIRLFRIEND_STYLE_PROMPT,
            cooldown=10,
        )

    elif GIRLFRIEND_FRIEND_ID and sender_id == GIRLFRIEND_FRIEND_ID:
        _schedule_debounced_text(
            message,
            sender_id=sender_id,
            label="Полина",
            badge="👯‍♀️",
            system_prompt=FRIEND_STYLE_PROMPT,
            cooldown=12,
        )

    elif sender_id == OWNER_ID:
        if awaiting_ai_code_task:
            await message.answer("Собираю код и проверяю синтаксис...", reply_markup=get_owner_keyboard(confirm_mode=True))
            target_path, code_text = await generate_code_for_github(message.text.strip())
            is_full_bot = target_path == "bot.py"
            ok, msg = _validate_python_code(code_text, full_bot=is_full_bot)
            if not ok:
                await message.answer(
                    f"Сгенерированный код не прошёл проверку: {msg}\nУточни задачу или нажми «{BTN_CANCEL_BOT}».",
                    reply_markup=get_owner_keyboard(confirm_mode=True),
                )
                return

            awaiting_ai_code_task = False
            pending_bot_code = code_text
            pending_target_repo_path = target_path
            lines_count = len(code_text.splitlines())
            snippet = "\n".join(code_text.splitlines()[:25])
            await message.answer(
                f"Код готов для `{target_path}` (синтаксис ОК, {lines_count} строк).\n"
                f"Начало кода:\n```python\n{snippet}\n```\n"
                f"Залить в `{target_path}` на GitHub?",
                reply_markup=get_owner_keyboard(confirm_mode=True),
            )
            return

        if awaiting_bot_code:
            code_text = _extract_python_code(message.text)
            ok, msg = _validate_python_code(code_text, full_bot=True)
            if not ok:
                await message.answer(
                    f"Код не прошёл проверку: {msg}\nПришли полный код или нажми «{BTN_CANCEL_BOT}».",
                    reply_markup=get_owner_keyboard(confirm_mode=True),
                )
                return

            awaiting_bot_code = False
            pending_bot_code = code_text
            pending_target_repo_path = "bot.py"
            lines_count = len(code_text.splitlines())
            await message.answer(
                f"Код проверен (синтаксис ОК, {lines_count} строк).\n"
                "Залить его в ветку main на GitHub для перезапуска бота?",
                reply_markup=get_owner_keyboard(confirm_mode=True),
            )
            return

        # Прямая отправка от лица бота в выбранный диалог
        if active_impersonate_target:
            resolved = _resolve_target(active_impersonate_target)
            if not resolved:
                await message.answer("Получатель недоступен.", reply_markup=get_owner_keyboard())
                return
            target_id, label, _ = resolved
            text_to_send = message.text.strip()
            if not text_to_send:
                return
            try:
                await bot.send_message(chat_id=target_id, text=text_to_send)
                history[target_id].append({"role": "assistant", "content": text_to_send, "media": None})
                exchange_counter += 1
                recent_exchanges.append({
                    "idx": exchange_counter,
                    "her": f"[Вручную от бота -> {label}]",
                    "bot": text_to_send,
                })
                await message.answer(
                    f"Отправлено {label} от лица бота:\n{text_to_send}",
                    reply_markup=get_owner_keyboard(chat_mode=True),
                )
            except Exception as e:
                await message.answer(
                    f"Ошибка отправки {label}: {e}",
                    reply_markup=get_owner_keyboard(chat_mode=True),
                )
            return

        try:
            if awaiting_morning_status:
                set_today_status(message.text.strip())
                await message.answer(
                    f"Зафиксировал статус на сегодня: {get_today_status_context()}",
                    reply_markup=get_owner_keyboard(),
                )
                return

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
                    await message.answer(
                        "Не нашёл такую реплику в недавних — проверь номер или напиши мне просто так, обсудим.",
                        reply_markup=get_owner_keyboard(),
                    )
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
                    f"Правило: {lesson}",
                    reply_markup=get_owner_keyboard(),
                )
                return

            res = await owner_chat_turn(message.text)
            notes: list[str] = []

            if res["day_status"]:
                set_today_status(res["day_status"])
                notes.append(f"Статус дня: {res['day_status']}")

            if res.get("del_rules"):
                raw_del = res["del_rules"].strip()
                if raw_del.upper() == "ALL":
                    count_del = len(global_rules)
                    global_rules.clear()
                    save_json_file(GLOBAL_RULES_FILE, global_rules)
                    notes.append(f"Очистил все правила ({count_del} шт.)")
                else:
                    indices_to_del: set[int] = set()
                    for chunk in re.split(r"[,\s]+", raw_del):
                        if "-" in chunk:
                            a, b = chunk.split("-", 1)
                            if a.isdigit() and b.isdigit():
                                for num in range(int(a), int(b) + 1):
                                    indices_to_del.add(num - 1)
                        elif chunk.isdigit():
                            indices_to_del.add(int(chunk) - 1)
                    valid_indices = sorted((i for i in indices_to_del if 0 <= i < len(global_rules)), reverse=True)
                    if valid_indices:
                        for i in valid_indices:
                            global_rules.pop(i)
                        save_json_file(GLOBAL_RULES_FILE, global_rules)
                        deleted_nums = ", ".join(str(i + 1) for i in reversed(valid_indices))
                        notes.append(f"Удалил правила: #{deleted_nums}")

            if res["retag"]:
                r_key, r_tag = res["retag"]
                stickers_db[r_key]["tag"] = r_tag
                save_json_file(STICKERS_FILE, stickers_db)
                notes.append(f"Обновил стикер {r_key} -> {r_tag}")

            if res["rule"]:
                global_rules.append(res["rule"])
                save_json_file(GLOBAL_RULES_FILE, global_rules)
                notes.append(f"Зафиксировал правило #{len(global_rules)}: {res['rule']}")

            owner_chat_history.append({"role": "user", "content": message.text})
            owner_chat_history.append({"role": "assistant", "content": res["reply"]})

            extra = ("\n\n[" + " | ".join(notes) + "]") if notes else ""
            await message.answer(res["reply"] + extra, reply_markup=get_owner_keyboard())

            if res["ping"]:
                p_target, p_reason = res["ping"]
                ok_ping, p_info = await send_proactive_message(p_target, p_reason, is_auto=False)
                if not ok_ping:
                    await message.answer(f"Не удалось написать первым: {p_info}", reply_markup=get_owner_keyboard())

            if res["send_sticker"] and res["send_sticker"] in stickers_db:
                s_key = res["send_sticker"]
                last_shown_sticker_key = s_key
                await asyncio.sleep(0.3)
                await message.answer_sticker(stickers_db[s_key]["file_id"])
                await message.answer(
                    f"Стикер {s_key} (сейчас подписан как: {stickers_db[s_key]['tag']})",
                    reply_markup=get_owner_keyboard(),
                )
        except Exception as e:
            await message.answer(
                f"Словил сбой при ответе: {type(e).__name__}: {e}",
                reply_markup=get_owner_keyboard(),
            )

    else:
        await message.answer("Этот бот работает только в приватном режиме.")


async def health_handler(request: web.Request) -> web.Response:
    return web.Response(text="OK")


async def start_web_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/", health_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    return runner


async def run_polling_with_retry() -> None:
    while True:
        try:
            await dp.start_polling(bot, handle_signals=False)
            break
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"Polling error: {e}. Reconnecting in 5s...")
            await asyncio.sleep(5)


async def main() -> None:
    global stickers_db, learned_examples, global_rules
    stickers_db = load_json_file(STICKERS_FILE, {})
    learned_examples = load_json_file(EXAMPLES_FILE, [])
    global_rules = load_json_file(GLOBAL_RULES_FILE, [])

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    runner = await start_web_server()
    polling_task = asyncio.create_task(run_polling_with_retry())
    sync_task = asyncio.create_task(background_github_sync_loop())
    morning_task = asyncio.create_task(background_morning_check_loop())
    proactive_task = asyncio.create_task(background_proactive_loop())
    keepalive_task = asyncio.create_task(background_keepalive_loop())

    await stop_event.wait()
    for t in list(pending_batch_tasks.values()):
        if not t.done():
            t.cancel()
    polling_task.cancel()
    sync_task.cancel()
    morning_task.cancel()
    proactive_task.cancel()
    keepalive_task.cancel()
    await asyncio.gather(
        polling_task, sync_task, morning_task, proactive_task, keepalive_task,
        return_exceptions=True,
    )
    await sync_dirty_files_to_github(force=True)
    await bot.session.close()
    await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
