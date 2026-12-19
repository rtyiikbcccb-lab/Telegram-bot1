# OpenRouter Telegram bot

OpenRouter API yordamida savollarga javob beradigan Python Telegram bot.

## O'rnatish

1. Python 3.10 yoki yangiroq versiyani o'rnating.
2. Kutubxonalarni o'rnating:

   ```bash
   pip install -r requirements.txt
   ```

3. `.env.example` faylini `.env` ga nusxalang va qiymatlarni to'ldiring:

   ```env
   TELEGRAM_BOT_TOKEN=telegram_bot_tokeningiz
   OPENROUTER_API_KEY=openrouter_api_keyingiz
   OPENROUTER_MODEL=google/gemini-2.5-flash-lite
   OPENROUTER_IMAGE_MODEL=google/gemini-2.5-flash-image
   ```

4. Botni ishga tushiring:

   ```bash
   python bot.py
   ```

   Render Web Service sifatida deploy qilinsa, bot `PORT` muhit
   o'zgaruvchisidagi portda health endpoint ochadi. Lokal ishga
   tushirishda standart port `10000` ishlatiladi.

## API kalitlarini olish

- Telegram bot tokeni: Telegramdagi `@BotFather` orqali bot yarating.
- OpenRouter API kaliti: OpenRouter saytidan oling.

## Buyruqlar

- `/start` - botni boshlash
- `/clear` - joriy suhbat tarixini tozalash

Har qanday matnli xabar OpenRouter orqali qayta ishlanadi. Rasm yaratish uchun
masalan `Mushuk rasmini yaratib ber` deb yozing.

## Telegram proxy xatolari

Telegram `503` yoki vaqtinchalik tarmoq xatosi bersa, bot `Typing...` holatini
o'tkazib yuboradi va muhim javoblarni uch marta qayta urinib yuboradi.
Telegram ulanish timeoutlari 15 sekundga sozlangan. Ishga tushishda
`bootstrap_retries=-1` tufayli proxy `503` vaqtincha bo'lsa, bot to'xtamasdan
Telegram bilan qayta ulanishga urinadi.
