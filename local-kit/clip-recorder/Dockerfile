# Clip recorder: a normal browser that plays official uploads and records the player. No credentials inside.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg xvfb xauth && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir playwright==1.63.0 && playwright install --with-deps chromium
COPY record.py /app/record.py
WORKDIR /work
CMD ["xvfb-run", "-a", "-s", "-screen 0 1920x1080x24", "python", "-u", "/app/record.py", "--watch", "/work/queue.txt", "/work/clips"]
