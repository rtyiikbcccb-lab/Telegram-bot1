import asyncio
import logging
import os
import re
import threading
from base64 import b64decode
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO

import httpx
from dotenv import load_dotenv
from openai import AsyncOpenAI, OpenAIError
from telegram import Update
from telegram.constants import ChatAction
from telegram.error import NetworkError, RetryAfter
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
OPENROUTER_MODEL = os.getenv(
    "OPENROUTER_MODEL", "google/gemini-2.5-flash-lite"
)
OPENROUTER_IMAGE_MODEL = os.getenv(
    "OPENROUTER_IMAGE_MODEL", "google/gemini-2.5-flash-image"
)
MAX_HISTORY_MESSAGES = 20
SYSTEM_PROMPT = (
    "Sen foydalanuvchiga yordam beruvchi Telegram botisan. "
    "Barcha savollarga aniq, tabiiy va o'zbek tilida javob ber. "
    "Yozishda imlo va grammatik xato qilma. "
    "Kerak bo'lsa hazil qil, ammo javobni odobli va qulay qila. "
    "Ob-havo haqida savol bersa, joylashuvni aniqlashga yordam ber va "
    "aniq ma'lumotga ega bo'lmasang, taxmin qilma. "
    "Javoblarda '*' belgisini umuman ishlatma. "
    "Seni kim yaratganini so'rasa, 'Men Alisher yosh dasturchi yaratgan' . "
    "Alisher haqida ma'lumot so'ralsa, 'Alisher 2011-yil 14-noyabrda tug'ilgan. "
    "Ismi Alisher, familiyasi Yo'ldashov' ."
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Bot ishlayapti!")

    def log_message(self, format: str, *args: object) -> None:
        return


def run_health_server() -> None:
    port = int(os.environ.get("PORT", "10000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    logger.info("Health server %s portda ishga tushdi", port)
    server.serve_forever()


WEATHER_CODES = {
    0: "ochiq osmon",
    1: "asosan ochiq",
    2: "qisman bulutli",
    3: "bulutli",
    45: "tuman",
    48: "muzlagan tuman",
    51: "yengil yomg'ir",
    53: "o'rtacha yomg'ir",
    55: "kuchli yomg'ir",
    61: "yengil yomg'ir",
    63: "o'rtacha yomg'ir",
    65: "kuchli yomg'ir",
    71: "yengil qor",
    73: "o'rtacha qor",
    75: "kuchli qor",
    80: "yengil yomg'ir",
    81: "o'rtacha yomg'ir",
    82: "kuchli yomg'ir",
    95: "chaqmoqli yomg'ir",
    96: "chaqmoqli yomg'ir va do'l",
    99: "chaqmoqli yomg'ir va do'l",
}


def require_environment() -> None:
    missing = [
        name
        for name, value in (
            ("TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN),
            ("OPENROUTER_API_KEY", OPENROUTER_API_KEY),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(
            "Quyidagi muhit o'zgaruvchilari topilmadi: " + ", ".join(missing)
        )


client: AsyncOpenAI | None = None
conversation_history = defaultdict(
    lambda: deque(maxlen=MAX_HISTORY_MESSAGES)
)


async def safe_action(chat, action: ChatAction) -> None:
    try:
        await chat.send_action(action)
    except (NetworkError, RetryAfter) as error:
        logger.warning("Chat action skipped: %s", error)


async def safe_typing(chat) -> None:
    await safe_action(chat, ChatAction.TYPING)


async def send_with_retry(coro_factory, retries: int = 3):
    for attempt in range(1, retries + 1):
        try:
            return await coro_factory()
        except RetryAfter as error:
            await asyncio.sleep(error.retry_after)
        except NetworkError as error:
            if attempt == retries:
                logger.exception(
                    "Telegram network request failed after %s attempts",
                    retries,
                )
                return False
            logger.warning(
                "Telegram network request failed, retry %s/%s: %s",
                attempt,
                retries,
                error,
            )
            await asyncio.sleep(attempt)
    return False


async def finish_status_reply(status_message, text, parse_mode=None) -> None:
    if not status_message or isinstance(status_message, bool):
        return

    try:
        await status_message.edit_text(text, parse_mode=parse_mode)
    except Exception as error:
        logger.warning("Status xabarini tahrirlab bo'lmadi: %s", error)


def normalize_question(text: str) -> str:
    normalized = re.sub(r"[^\w\s']", " ", text.lower())
    return " ".join(normalized.split())


def get_direct_answer(text: str) -> str | None:
    question = normalize_question(text)
    alisher_questions = {
        "meni haqimda",
        "meni haqimda deb javob ber",
        "men haqimda",
        "men haqimda deb javob ber",
        "alisher haqida",
        "alisher haqida malumot ber",
    }
    creator_questions = {
        "seni kim yaratgan",
        "seni kim yaratganmi",
        "seni kim yaratdi",
    }

    if question in alisher_questions:
        return (
            "Alisher 2011-yil 14-noyabrda tug'ilgan. "
            "Ismi Alisher, familiyasi Yo'ldashov."
        )
    if question in creator_questions:
        return "Men Alisher yosh dasturchi yaratganman."
    return None


def extract_image_prompt(text: str) -> str | None:
    if not re.search(
        r"(?i)(rasm|surat|foto|picture|image).*(yarat|chiz|yas|qil|"
        r"generat|draw|create)|(yarat|chiz|yas|qil|generat|draw|create)"
        r".*(rasm|surat|foto|picture|image)",
        text,
    ):
        return None

    prompt = re.sub(
        r"(?i)\b(menga|men uchun|iltiyos|iltimos|hozir|"
        r"rasm|surat|foto|picture|image|rasmini|suratini|fotoni|"
        r"rasmni|suratni|fotoni|yaratib ber|yarat|chizib ber|chiz|"
        r"yasab ber|yasa|qilib ber|qil|generate|create|draw)\b",
        " ",
        text,
    )
    prompt = re.sub(r"\s+", " ", prompt).strip(" ,.!?")
    return prompt or None


def extract_image_reference(response: object) -> str | None:
    message = response.choices[0].message
    payload = message.model_dump(exclude_none=True)

    for image in payload.get("images", []):
        if isinstance(image, str):
            return image
        if isinstance(image, dict):
            image_url = image.get("image_url")
            if isinstance(image_url, dict) and image_url.get("url"):
                return image_url["url"]
            if image.get("url"):
                return image["url"]

    content = payload.get("content")
    if isinstance(content, str):
        match = re.search(r"(data:image/[a-zA-Z0-9.+-]+;base64,[^\s]+|https?://\S+)", content)
        if match:
            return match.group(1)
    return None


async def image_reference_to_bytes(image_reference: str) -> bytes:
    if image_reference.startswith("data:image/"):
        encoded = image_reference.split(",", 1)[1]
        return b64decode(encoded)

    async with httpx.AsyncClient(timeout=30) as http_client:
        response = await http_client.get(image_reference)
        response.raise_for_status()
        return response.content


def extract_weather_location(text: str) -> str:
    cleaned = re.sub(
        r"(?i)\b(ob[- ]havo|havo|weather|bugun|hozir|qanday|nima|"
        r"ekan|uchun|bormi|yomg'ir|qor|issiq|sovuq)\b",
        "",
        text,
    )
    cleaned = cleaned.strip(" ?.,!:")
    cleaned = re.sub(r"(?i)(dagi|da|ni|ning)$", "", cleaned)
    return " ".join(cleaned.split()).strip(" ?.,!:")


async def get_current_weather(location: str) -> str:
    async with httpx.AsyncClient(timeout=15) as http_client:
        geocoding_response = await http_client.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": location, "count": 1, "language": "uz", "format": "json"},
        )
        geocoding_response.raise_for_status()
        results = geocoding_response.json().get("results", [])
        if not results:
            return f"{location} joyini topa olmadim. Shahar nomini aniqroq yozing."

        place = results[0]
        weather_response = await http_client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": place["latitude"],
                "longitude": place["longitude"],
                "current": (
                    "temperature_2m,relative_humidity_2m,"
                    "apparent_temperature,precipitation,"
                    "weather_code,wind_speed_10m"
                ),
                "timezone": "auto",
            },
        )
        weather_response.raise_for_status()

    current = weather_response.json()["current"]
    condition = WEATHER_CODES.get(current["weather_code"], "ob-havo o'zgargan")
    place_name = place.get("name", location)
    return (
        f"{place_name} uchun hozirgi ob-havo: {condition}. "
        f"Havo harorati {current['temperature_2m']} C, "
        f"his qilinishi {current['apparent_temperature']} C. "
        f"Nisbiy namlik {current['relative_humidity_2m']}%, "
        f"shamol tezligi {current['wind_speed_10m']} km/soat."
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user is None or update.effective_message is None:
        return

    await send_with_retry(
        lambda: update.effective_message.reply_text(
            "Salom! Sizga qanday yordam bera olaman? "
            "Agar boshqa savolingiz bo'lsa @Alisher2133 profiliga "
            "murojaat qilishingiz mumkin."
        )
    )


async def clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat is None or update.effective_message is None:
        return

    conversation_history.pop(update.effective_chat.id, None)
    await send_with_retry(
        lambda: update.effective_message.reply_text(
            "Suhbat tarixi tozalandi."
        )
    )


async def answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if (
        update.effective_chat is None
        or update.effective_message is None
        or not update.effective_message.text
    ):
        return

    chat_id = update.effective_chat.id
    user_message = update.effective_message.text

    image_prompt = extract_image_prompt(user_message)
    if image_prompt is not None:
        await safe_action(
            update.effective_chat,
            ChatAction.UPLOAD_PHOTO,
        )
        try:
            if client is None:
                raise RuntimeError("OpenRouter klienti ishga tushirilmagan")

            response = await client.chat.completions.create(
                model=OPENROUTER_IMAGE_MODEL,
                modalities=["image", "text"],
                messages=[{"role": "user", "content": image_prompt}],
            )
            image_reference = extract_image_reference(response)
            if image_reference is None:
                raise RuntimeError("OpenRouter rasm URLini qaytarmadi")
            image_bytes = await image_reference_to_bytes(image_reference)
            await send_with_retry(
                lambda: update.effective_message.reply_photo(
                    photo=BytesIO(image_bytes),
                    caption="Rasm tayyor!",
                )
            )
        except (OpenAIError, httpx.HTTPError, RuntimeError, ValueError):
            logger.exception("Rasm yaratishda xatolik")
            await send_with_retry(
                lambda: update.effective_message.reply_text(
                    "Kechirasiz, hozir rasm yaratib bo'lmadi. "
                    "OpenRouter hisobida rasm yaratish uchun kredit borligini "
                    "tekshiring yoki birozdan so'ng qayta urinib ko'ring."
                )
            )
        return

    direct_answer = get_direct_answer(user_message)
    if direct_answer is not None:
        await send_with_retry(
            lambda: update.effective_message.reply_text(direct_answer)
        )
        return

    if re.search(r"(?i)\b(ob[- ]havo|havo|weather)\b", user_message):
        location = extract_weather_location(user_message)
        if not location:
            await send_with_retry(
                lambda: update.effective_message.reply_text(
                    "Qaysi shahar yoki hudud uchun ob-havo ma'lumotini "
                    "xohlaysiz?"
                )
            )
            return

        await safe_typing(update.effective_chat)
        try:
            weather_text = await get_current_weather(location)
        except httpx.HTTPError:
            logger.exception("Ob-havo ma'lumotini olishda xatolik")
            weather_text = (
                "Kechirasiz, hozir ob-havo ma'lumotini olib bo'lmadi. "
                "Birozdan so'ng qayta urinib ko'ring."
            )
        await send_with_retry(
            lambda: update.effective_message.reply_text(weather_text)
        )
        return
    history = conversation_history[chat_id]
    history.append({"role": "user", "content": user_message})

    await safe_typing(update.effective_chat)

    try:
        if client is None:
            raise RuntimeError("OpenRouter klienti ishga tushirilmagan")

        response = await client.chat.completions.create(
            model=OPENROUTER_MODEL,
            temperature=0.3,
            max_tokens=500,
            messages=[
                {
                    "role": "system",
                    "content": SYSTEM_PROMPT,
                },
                *history,
            ],
        )
    except OpenAIError:
        logger.exception("OpenRouter javob yaratishda xatolik")
        history.pop()
        await send_with_retry(
            lambda: update.effective_message.reply_text(
                "Kechirasiz, hozir javob bera olmadim. "
                "Birozdan so'ng qayta urinib ko'ring."
            )
        )
        return

    answer_text = (
        (response.choices[0].message.content or "")
        .replace("*", "")
        .strip()
    )
    if not answer_text:
        history.pop()
        await send_with_retry(
            lambda: update.effective_message.reply_text(
                "Kechirasiz, javob bo'sh qaytdi. Savolingizni boshqa "
                "so'zlar bilan qayta yozib ko'ring."
            )
        )
        return

    history.append({"role": "assistant", "content": answer_text})
    status_message = await send_with_retry(
        lambda: update.effective_message.reply_text(
            "Javob tayyorlanmoqda..."
        )
    )
    if status_message and not isinstance(status_message, bool):
        await finish_status_reply(status_message, answer_text)
    else:
        await send_with_retry(
            lambda: update.effective_message.reply_text(answer_text)
        )


def main() -> None:
    global client

    require_environment()
    client = AsyncOpenAI(
        api_key=OPENROUTER_API_KEY,
        base_url="https://openrouter.ai/api/v1",
        timeout=20.0,
    )

    application = (
        Application.builder()
        .token(TELEGRAM_BOT_TOKEN)
        .connect_timeout(15.0)
        .read_timeout(15.0)
        .write_timeout(15.0)
        .pool_timeout(15.0)
        .get_updates_connect_timeout(15.0)
        .get_updates_read_timeout(15.0)
        .get_updates_write_timeout(15.0)
        .get_updates_pool_timeout(15.0)
        .build()
    )
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("clear", clear))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, answer)
    )

    threading.Thread(target=run_health_server, daemon=True).start()
    logger.info("Telegram bot ishga tushmoqda...")
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        bootstrap_retries=-1,
    )


if __name__ == "__main__":
    main()
