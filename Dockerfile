# Solo il server: il gioco e il .env restano fuori (vedi .dockerignore).
FROM python:3.14-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd app && chown -R app /app
USER app
ENV LIMITE_GIORNALIERO=300
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8010}"]
