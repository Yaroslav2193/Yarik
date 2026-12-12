from aiogram import Bot
from aiogram.exceptions import TelegramAPIError


async def send_photo_by_id(bot: Bot, chat_id: int | str, photo_file_id: str, caption: str | None = None) -> bool:
    """Асинхронно отправляет фото по file_id через aiogram Bot."""
    try:
        await bot.send_photo(
            chat_id=chat_id,
            photo=photo_file_id,
            caption=caption,
        )
        return True
    except TelegramAPIError as e:
        print(f"Ошибка при отправке фото в чат {chat_id}: {e}")
        return False
