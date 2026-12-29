# Study Bot — ربات جزوه‌ها

A Telegram bot that saves your course materials and sends them back whenever you ask for the course by name.

## Features

- Send any file, photo, text, voice or video — the bot asks which course it belongs to and saves it
- Tap a course button or just type the course name to get all its materials back
- Beautiful inline-keyboard menu with course list and item counts
- Per-user storage in SQLite, no external database needed
- Persian UI

## Setup

1. Talk to [@BotFather](https://t.me/BotFather) on Telegram, send `/newbot`, pick a name and username, copy the token.
2. Install dependencies:

```bash
pip install -r requirements.txt
```

3. Run:

```bash
BOT_TOKEN=your-token-here python bot.py
```

On Windows PowerShell:

```powershell
$env:BOT_TOKEN="your-token-here"; python bot.py
```

4. Open your bot in Telegram and send `/start`.

## Usage

- Save: send a material, then reply with the course name (or tap an existing course button).
- Retrieve: type the course name, or tap its button in the menu.
- `/courses` lists all your courses with counts.

Built by Mani Niazi with Cooper.
