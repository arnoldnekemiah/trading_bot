FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# Dependencies first (cached until pyproject.toml changes), then the code.
COPY pyproject.toml ./
RUN mkdir -p bot db api dashboard research \
    && touch bot/__init__.py db/__init__.py api/__init__.py dashboard/__init__.py research/__init__.py \
    && pip install --no-cache-dir ".[api,dashboard,telegram]" \
    && pip uninstall -y trading-bot

COPY bot ./bot
COPY db ./db
COPY api ./api
COPY dashboard ./dashboard
COPY .streamlit ./.streamlit
COPY research/__init__.py ./research/__init__.py
RUN pip install --no-cache-dir --no-deps .

COPY alembic.ini ./
COPY config ./config
RUN mkdir -p /app/logs
