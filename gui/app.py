"""
app.py — Backend Flask dla monitora cen gier
============================================
Funkcjonalności:
  - Przeglądanie gier z aktualnymi promocjami
  - Filtrowanie po sklepie, rabacie, tytule
  - API JSON dla wykresów historii cen (Chart.js)
  - Panel admina z przyciskiem "Uruchom skanowanie"
  - Trigger scrapera przez plik na współdzielonym wolumenie Docker
"""

import os
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, render_template, request
from pymongo import MongoClient, DESCENDING, TEXT
from pymongo.errors import ConnectionFailure, ServerSelectionTimeoutError

# =============================================================
# KONFIGURACJA APLIKACJI
# =============================================================

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "dev-secret-key-change-in-prod")

MONGO_URI = os.getenv(
    "MONGO_URI",
    "mongodb://admin:securepassword@localhost:27017/game_prices?authSource=admin",
)

# Ścieżka do pliku trigger (współdzielony wolumin z crawlerem)
TRIGGER_FILE = Path("/app/trigger/scan_now.flag")

# =============================================================
# POŁĄCZENIE Z BAZĄ DANYCH
# =============================================================

def get_db():
    """
    Zwraca kolekcje MongoDB. Używa prostego klienta synchronicznego
    (pymongo) — dla Flask jest to wystarczające.
    """
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
    return client["game_prices"]


def check_db_connection() -> bool:
    """Sprawdza czy połączenie z MongoDB jest aktywne."""
    try:
        client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000)
        client.admin.command("ping")
        return True
    except (ConnectionFailure, ServerSelectionTimeoutError):
        return False


# =============================================================
# HELPERS
# =============================================================

def get_games_with_prices(
    search: str = "",
    store: str = "",
    min_discount: int = 0,
    page: int = 1,
    per_page: int = 20,
) -> dict:
    """
    Pobiera listę gier z aktualnymi cenami z bazy danych.
    Łączy dane z kolekcji 'games' i 'prices' przez pipeline agregacji.
    """
    db = get_db()

    # Pipeline agregacji MongoDB — łączy gry z cenami
    pipeline = [
        # Złącz games z prices
        {
            "$lookup": {
                "from": "prices",
                "localField": "slug",
                "foreignField": "game_slug",
                "as": "store_prices",
            }
        },
        # Złącz z danymi społecznościowymi
        {
            "$lookup": {
                "from": "community_data",
                "localField": "slug",
                "foreignField": "game_slug",
                "as": "community",
            }
        },
        {
            "$addFields": {
                "community": {"$arrayElemAt": ["$community", 0]},
                # Znajdź najniższą aktualną cenę spośród wszystkich sklepów
                "best_price": {
                    "$min": "$store_prices.price_current"
                },
                # Znajdź najwyższy rabat
                "best_discount": {
                    "$max": "$store_prices.discount_percent"
                },
            }
        },
    ]

    # Filtr tekstowy (wyszukiwanie po tytule)
    if search:
        pipeline.insert(0, {
            "$match": {"$text": {"$search": search}}
        })

    # Filtr po sklepie
    if store:
        pipeline.append({
            "$match": {
                "store_prices": {
                    "$elemMatch": {"store": store}
                }
            }
        })

    # Filtr po minimalnym rabacie
    if min_discount > 0:
        pipeline.append({
            "$match": {"best_discount": {"$gte": min_discount}}
        })

    # Sortuj po najwyższym rabacie
    pipeline.append({"$sort": {"best_discount": -1}})

    # Paginacja
    pipeline.append({"$skip": (page - 1) * per_page})
    pipeline.append({"$limit": per_page})

    try:
        games = list(db.games.aggregate(pipeline))
        # Zlicz wszystkie wyniki (bez paginacji) dla paginatora
        count_pipeline = [p for p in pipeline if "$skip" not in p and "$limit" not in p]
        count_pipeline.append({"$count": "total"})
        count_result = list(db.games.aggregate(count_pipeline))
        total = count_result[0]["total"] if count_result else 0
    except Exception as e:
        app.logger.error(f"Błąd zapytania do MongoDB: {e}")
        games = []
        total = 0

    return {"games": games, "total": total, "page": page, "per_page": per_page}


def get_recent_crawler_jobs(limit: int = 10) -> list:
    """Pobiera ostatnie logi zadań crawlera."""
    db = get_db()
    try:
        jobs = list(
            db.crawler_jobs.find({}, {"_id": 0})
            .sort("timestamp", DESCENDING)
            .limit(limit)
        )
        # Sformatuj daty jako string
        for job in jobs:
            if isinstance(job.get("timestamp"), datetime):
                job["timestamp"] = job["timestamp"].strftime("%Y-%m-%d %H:%M:%S")
        return jobs
    except Exception as e:
        app.logger.error(f"Błąd pobierania logów crawlera: {e}")
        return []


# =============================================================
# WIDOKI GŁÓWNE
# =============================================================

@app.route("/")
def index():
    """Strona główna — tabela gier z promocjami."""
    search = request.args.get("search", "").strip()
    store = request.args.get("store", "")
    min_discount = int(request.args.get("min_discount", 0))
    page = max(1, int(request.args.get("page", 1)))

    result = get_games_with_prices(
        search=search, store=store, min_discount=min_discount, page=page
    )

    db_status = check_db_connection()

    return render_template(
        "index.html",
        games=result["games"],
        total=result["total"],
        page=page,
        per_page=result["per_page"],
        search=search,
        store=store,
        min_discount=min_discount,
        db_status=db_status,
    )


@app.route("/game/<slug>")
def game_detail(slug: str):
    """Strona szczegółów gry z wykresem historii cen."""
    db = get_db()

    try:
        game = db.games.find_one({"slug": slug}, {"_id": 0})
        if not game:
            return render_template("404.html"), 404

        prices = list(db.prices.find({"game_slug": slug}, {"_id": 0}))
        community = db.community_data.find_one({"game_slug": slug}, {"_id": 0})

        return render_template(
            "game_detail.html",
            game=game,
            prices=prices,
            community=community,
        )
    except Exception as e:
        app.logger.error(f"Błąd pobierania szczegółów gry '{slug}': {e}")
        return render_template("error.html", error=str(e)), 500


@app.route("/admin")
def admin():
    """Panel administracyjny."""
    jobs = get_recent_crawler_jobs()
    db_status = check_db_connection()

    # Pobierz statystyki
    try:
        db = get_db()
        stats = {
            "total_games": db.games.count_documents({}),
            "total_prices": db.prices.count_documents({}),
            "total_history": db.price_history.count_documents({}),
            "games_on_sale": db.prices.count_documents({"discount_percent": {"$gt": 0}}),
        }
    except Exception:
        stats = {"total_games": 0, "total_prices": 0, "total_history": 0, "games_on_sale": 0}

    return render_template("admin.html", jobs=jobs, stats=stats, db_status=db_status)


# =============================================================
# API ENDPOINTS (JSON)
# =============================================================

@app.route("/api/price-history/<slug>")
def api_price_history(slug: str):
    """
    Zwraca historię cen dla gry w formacie JSON.
    Używany przez Chart.js do renderowania wykresów.
    """
    store = request.args.get("store", "")
    db = get_db()

    try:
        query = {"game_slug": slug}
        if store:
            query["store"] = store

        history = list(
            db.price_history.find(query, {"_id": 0})
            .sort("timestamp", 1)  # Rosnąco — od najstarszego do najnowszego
            .limit(100)
        )

        # Formatuj dane dla Chart.js
        datasets = {}
        for entry in history:
            store_name = entry["store"]
            if store_name not in datasets:
                datasets[store_name] = {"labels": [], "data": []}

            ts = entry["timestamp"]
            if isinstance(ts, datetime):
                datasets[store_name]["labels"].append(ts.strftime("%Y-%m-%d %H:%M"))
            else:
                datasets[store_name]["labels"].append(str(ts))

            datasets[store_name]["data"].append(entry["price"])

        return jsonify({"success": True, "datasets": datasets, "slug": slug})

    except Exception as e:
        app.logger.error(f"Błąd API historii cen dla '{slug}': {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/trigger-scan", methods=["POST"])
def api_trigger_scan():
    """
    Wyzwala natychmiastowe skanowanie przez crawler.
    Komunikacja: zapisuje plik trigger na współdzielonym wolumenie Docker.
    Crawler w osobnym kontenerze wykrywa ten plik i startuje skanowanie.
    """
    try:
        # Utwórz katalog jeśli nie istnieje
        TRIGGER_FILE.parent.mkdir(parents=True, exist_ok=True)

        # Zapisz plik trigger z timestampem
        TRIGGER_FILE.write_text(
            f"triggered_at={datetime.now(timezone.utc).isoformat()}\n"
            f"triggered_by=gui\n"
        )

        app.logger.info(f"Trigger skanowania zapisany: {TRIGGER_FILE}")
        return jsonify({
            "success": True,
            "message": "Skanowanie zostało uruchomione. Wyniki pojawią się za kilka minut.",
            "trigger_file": str(TRIGGER_FILE),
        })

    except PermissionError as e:
        app.logger.error(f"Brak uprawnień do zapisu trigger file: {e}")
        return jsonify({
            "success": False,
            "error": "Brak uprawnień do uruchomienia skanowania.",
        }), 403
    except Exception as e:
        app.logger.error(f"Błąd trigger skanowania: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/stats")
def api_stats():
    """Zwraca aktualne statystyki bazy danych (dla dashboardu admina)."""
    try:
        db = get_db()
        stats = {
            "total_games": db.games.count_documents({}),
            "total_prices": db.prices.count_documents({}),
            "games_on_sale": db.prices.count_documents({"discount_percent": {"$gt": 0}}),
            "db_connected": True,
        }
        return jsonify(stats)
    except Exception as e:
        return jsonify({"db_connected": False, "error": str(e)}), 500


@app.route("/api/games")
def api_games():
    """REST API — lista gier w formacie JSON."""
    search = request.args.get("search", "")
    store = request.args.get("store", "")
    min_discount = int(request.args.get("min_discount", 0))
    page = max(1, int(request.args.get("page", 1)))

    result = get_games_with_prices(
        search=search, store=store, min_discount=min_discount, page=page
    )

    # Konwertuj ObjectId na string (MongoDB zwraca obiekty nie-serializowalne)
    for game in result["games"]:
        game.pop("_id", None)
        for price in game.get("store_prices", []):
            price.pop("_id", None)

    return jsonify(result)


# =============================================================
# OBSŁUGA BŁĘDÓW
# =============================================================

@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", error="Strona nie znaleziona (404)"), 404


@app.errorhandler(500)
def server_error(e):
    return render_template("error.html", error=f"Błąd serwera (500): {e}"), 500


# =============================================================
# PUNKT WEJŚCIA
# =============================================================

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
