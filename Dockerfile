FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GT_BOT_DATABASE_PATH=/data/gt_bot.sqlite3

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . ./

# Bind a persistent volume to /data; never rely on container disk for SQLite.
CMD ["python", "main.py"]
