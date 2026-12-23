FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    USE_BGE=false \
    LLM_ENABLED=false

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8000

CMD ["sh", "-c", "python -m app.nl2sql.seed && exec python -m uvicorn app.api.main:app --host 0.0.0.0 --port 8000"]
