import logging
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

logger = logging.getLogger(__name__)


async def send_photo(bot: Bot, chat_id: int, photo_url: str, caption: str = None) -> bool:
    """
    Отправляет фото пользователю в Telegram.
    
    :генератор: Bot экземпляр aiogram
    :param chat_id: ID чата пользователя
    :param photo_url: Ссылка или file_id фотографии
    :param caption: Подпись к фото (опционально)
    :return: True в случае успеха, False в случае ошибки
    """
    try:
        await bot.send_photo(chat_id=chat_id, photo=photo_url, caption=caption)
        return True
    except TelegramAPIError as e:
        logger.error(f"Не удалось отправить фото пользователю {chat_id}: {e}")
        return False