from aiogram import Bot
from aiogram.types import InputFile, BufferedInputFile
from aiogram.exceptions import TelegramError


async def send_photo_by_id(bot: Bot, chat_id: int | str, photo_file_id: str, caption: str | None = None) -> bool:
    """
    Асинхронная функция для отправки фото по его file_id через aiogram Bot.

    :Реквизиты:
        :param bot: Экземпляр бота aiogram.
        :param chat_id: ID чата (пользователя, группы, канала), куда нужно отправить фото.
        :param photo_file_id: Telegram file_id отправляемого фото.
        :param caption: Текст под фото (опционально).
        :return: True в случае успеха, False при ошибке.
    """
    try:
        await bot.send_photo(
            chat_id=chat_id,
            photo=photo_file_id,
            caption=caption
        )
        return True
    except TelegramError as e:
        print(f"Ошибка при отправке фото в чат {chat_id}: {e}")
        return False