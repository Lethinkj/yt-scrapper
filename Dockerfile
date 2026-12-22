FROM denoland/deno:bin AS deno
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=10000
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* && useradd -m downloader
COPY --from=deno /deno /usr/local/bin/deno
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && deno --version && yt-dlp --version
COPY app.py media.py ./
COPY public ./public
USER downloader
EXPOSE 10000
CMD ["sh", "-c", "exec gunicorn --workers 1 --threads 6 --timeout 120 --bind 0.0.0.0:$PORT app:app"]
