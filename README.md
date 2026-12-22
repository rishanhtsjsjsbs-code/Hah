# Student Helper Bot: setup

1. Telegram par @BotFather se `/newbot` karke token lo.
2. neon.com par free Postgres database banao aur connection string copy karo.
3. GitHub par private repo banao, `bot.py` aur `requirements.txt` upload karo.
4. render.com par New > Web Service, repo chuno, instance type **Free**.
   - Build command: `pip install -r requirements.txt`
   - Start command: `python bot.py`
5. Environment variables:
   - `BOT_TOKEN`: BotFather wala token
   - `DATABASE_URL`: Neon wali connection string
   - `ADMIN_ID`: zarurat nahi, code mein pehle se hai
   - `WEBHOOK_SECRET`: koi lamba random word (sirf A-Z, a-z, 0-9, _ , -)
   - `PYTHON_VERSION`: `3.12.8`
   - `ADMIN_ID`: zarurat nahi, code mein pehle se hai

## Admin commands

- `/addjob SSC form shuru... official link`
- `/adddeal Product naam + link`
- `/addlocal Tuition, area, phone number`
- `/addquiz Bharat ki rajdhani? | Mumbai | Delhi | Pune | 2`
- `/del 5` (ID se delete)
- `/stats`
- `/broadcast Aapka message`
