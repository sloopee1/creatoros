FROM python:3.12-slim
WORKDIR /app
# Rendering tools for the production engine: ffmpeg, the placeholder voice (espeak-ng) and fonts.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg espeak-ng fonts-dejavu-core fonts-inter \
    && rm -rf /var/lib/apt/lists/*
# The code arrives as one archive made from the repository (see make-kit.sh); nothing is fetched from GitHub.
ADD creatoros-src.tar.gz /app/
RUN pip install --no-cache-dir /app
COPY start.sh worker.sh /app/
CMD ["sh", "/app/start.sh"]
