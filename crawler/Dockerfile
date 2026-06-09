FROM python:3.12-slim

# Metadane obrazu
LABEL maintainer="student@uczelnia.pl"
LABEL description="Silnik scrapera cen gier wideo"

# Zmienne środowiskowe Pythona
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Instalacja zależności systemowych (dla lxml i aiohttp)
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libxml2-dev \
    libxslt-dev \
    && rm -rf /var/lib/apt/lists/*

# Kopiuj i zainstaluj zależności Pythona
COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

# Kopiuj kod aplikacji
COPY . .

# Utwórz katalogi na logi i trigger
RUN mkdir -p /app/logs /app/trigger

# Uruchomienie crawlera
CMD ["python", "crawler.py", "--mode", "daemon"]
