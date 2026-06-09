# 🎮 GameTrack — Rozproszony Agregator Cen Gier Wideo

> Projekt akademicki | Python | Flask | MongoDB | Docker Compose | Proxmox LXC

---

## Opis projektu

GameTrack to rozproszony system monitorowania i agregacji cen gier wideo
ze sklepów **Steam**, **GOG** i **Epic Games**. System działa jako trzy niezależne
kontenery Docker zarządzane przez Docker Compose wewnątrz jednego kontenera LXC na Proxmoxie.

## Architektura

| Moduł | Technologia | Rola |
|-------|-------------|------|
| **GUI** | Flask 3 + Bootstrap 5 + Chart.js | Interfejs użytkownika, API REST |
| **Crawler** | Python 3.12 + multiprocessing + asyncio + aiohttp | Silnik scrapowania |
| **Baza danych** | MongoDB 7.0 | Przechowywanie danych |

## Kluczowe funkcje

- **multiprocessing** — osobny proces OS na każdy sklep (Steam, GOG, Epic)
- **asyncio + aiohttp** — asynchroniczne HTTP z rate-limitingiem wewnątrz każdego procesu
- **BeautifulSoup** — parsowanie HTML (Steam sale page)
- **4 typy danych** w MongoDB: dane gry, ceny, społeczność, historia cen
- **Wykresy historii cen** z Chart.js (interaktywne, wielosklepowe)
- **Trigger skanowania** przez współdzielony wolumin Docker (bez dodatkowej kolejki)
- **Panel admina** z logami zadań crawlera i statystykami bazy

## Struktura plików

```
game-price-monitor/
├── docker-compose.yml          # Definicja 3 kontenerów
├── .env                        # Zmienne środowiskowe (NIE commituj!)
├── mongo-init/
│   └── init.js                 # Inicjalizacja MongoDB (kolekcje, indeksy, seed data)
├── crawler/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── crawler.py              # Silnik scrapera (multiprocessing + asyncio)
├── gui/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── app.py                  # Backend Flask + API
│   └── templates/
│       ├── base.html           # Szablon bazowy (navbar, style)
│       ├── index.html          # Lista gier z promocjami
│       ├── game_detail.html    # Szczegóły gry + wykres cen
│       ├── admin.html          # Panel administracyjny
│       └── error.html          # Strona błędu
└── docs/
    └── WDROZENIE.md            # Instrukcja wdrożenia na Proxmox
```

## Szybki start (lokalne testy)

```bash
# 1. Sklonuj/skopiuj projekt
cd game-price-monitor

# 2. Skonfiguruj środowisko
cp .env.example .env
# Edytuj .env — ustaw hasła

# 3. Uruchom
docker compose up -d --build

# 4. Otwórz przeglądarkę
open http://localhost:5000

# 5. Pierwsze skanowanie
curl -X POST http://localhost:5000/api/trigger-scan
```

## Wdrożenie na Proxmox

Zobacz pełną instrukcję: [`docs/WDROZENIE.md`](docs/WDROZENIE.md)

## API Endpoints

| Metoda | URL | Opis |
|--------|-----|------|
| GET | `/` | Lista gier z filtrowaniem |
| GET | `/game/<slug>` | Szczegóły gry |
| GET | `/admin` | Panel administracyjny |
| POST | `/api/trigger-scan` | Uruchom skanowanie |
| GET | `/api/price-history/<slug>` | Historia cen (JSON dla Chart.js) |
| GET | `/api/games` | Lista gier (JSON) |
| GET | `/api/stats` | Statystyki bazy (JSON) |

---

*Projekt akademicki — Python/Flask/MongoDB/Docker | Czerwiec 2026*
