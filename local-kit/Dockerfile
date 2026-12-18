FROM python:3.12-slim
WORKDIR /app
# The code arrives as one archive made from the repository (see make-kit.sh); nothing is fetched from GitHub.
ADD creatoros-src.tar.gz /app/
RUN pip install --no-cache-dir /app
COPY start.sh /app/start.sh
CMD ["sh", "/app/start.sh"]
