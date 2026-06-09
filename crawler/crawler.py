"""
crawler.py — Finalny silnik scrapera cen gier wideo
=====================================================
Sklepy PC oficjalne:  Steam, GOG, Epic Games
Agregator kluczy/PC:  CheapShark API (Steam, GOG, GreenManGaming, Humble,
                      Fanatical, Epic, Uplay, WinGameStore, GameBillet,
                      Gamesplanet, IndieGala, 2Game i inne — 15 sklepów)
Konsole:             PlayStation Store (HTML), Xbox (Microsoft API),
                     Nintendo eShop (EU Solr API)

Architektura:
  - multiprocessing: osobny proces na każdą grupę sklepów
  - asyncio + aiohttp: asynchroniczne HTTP z rate-limitingiem
  - BeautifulSoup: parsowanie HTML dla PS Store
  - motor: async zapis do MongoDB
"""

import argparse
import asyncio
import logging
import os
import random
import re
import time
from datetime import datetime, timezone
from multiprocessing import Pool, cpu_count
from pathlib import Path
from typing import Optional

import aiohttp
from bs4 import BeautifulSoup
from motor.motor_asyncio import AsyncIOMotorClient

# =============================================================
# KONFIGURACJA
# =============================================================

MONGO_URI = os.getenv(
    "MONGO_URI",
    "mongodb://admin:securepassword@localhost:27017/game_prices?authSource=admin"
)
SCAN_INTERVAL_HOURS  = float(os.getenv("SCAN_INTERVAL_HOURS", "6"))
LOG_LEVEL            = os.getenv("LOG_LEVEL", "INFO")
TRIGGER_FILE         = Path("/app/trigger/scan_now.flag")

RATE_LIMIT_MIN = 1.0
RATE_LIMIT_MAX = 2.5
MAX_CONCURRENT = 5

# Limity paginacji
STEAM_MAX_PAGES      = 10   # ~500 gier
GOG_MAX_PAGES        = 10   # ~480 gier
CHEAPSHARK_MAX_PAGES = 15   # 15 stron × 60 = ~900 dealów
PS_MAX_SCROLL        = 8    # ~300 gier PS
XBOX_MAX_PAGES       = 8    # ~300 gier Xbox
NINTENDO_MAX_PAGES   = 8    # ~300 gier Switch

# ID sklepów CheapShark (aktywne)
CHEAPSHARK_STORES = {
    "1":  "Steam",
    "2":  "GamersGate",
    "3":  "GreenManGaming",
    "7":  "GOG",
    "11": "Humble Store",
    "13": "Uplay",
    "15": "Fanatical",
    "21": "WinGameStore",
    "23": "GameBillet",
    "25": "Epic Games Store",
    "27": "Gamesplanet",
    "29": "2Game",
    "30": "IndieGala",
    "35": "DreamGame",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pl-PL,pl;q=0.9,en-US;q=0.8",
    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
}

# =============================================================
# LOGGER
# =============================================================

def setup_logger(name: str) -> logging.Logger:
    log_dir = Path("/app/logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))
    fmt = logging.Formatter(
        "%(asctime)s | %(name)-24s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    fh = logging.FileHandler(log_dir / f"{name}.log", encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    logger.addHandler(ch)
    return logger


# =============================================================
# BAZA DANYCH
# =============================================================

class DatabaseClient:
    def __init__(self, mongo_uri: str):
        self.client = AsyncIOMotorClient(mongo_uri)
        self.db     = self.client["game_prices"]

    async def upsert_game(self, game_data: dict) -> None:
        await self.db.games.update_one(
            {"slug": game_data["slug"]},
            {
                "$set":         {**game_data, "updated_at": datetime.now(timezone.utc)},
                "$setOnInsert": {"created_at": datetime.now(timezone.utc)},
            },
            upsert=True,
        )

    async def upsert_price(self, price_data: dict) -> bool:
        existing = await self.db.prices.find_one(
            {"game_slug": price_data["game_slug"], "store": price_data["store"]}
        )
        changed = (
            existing is None
            or existing.get("price_current") != price_data.get("price_current")
        )
        await self.db.prices.update_one(
            {"game_slug": price_data["game_slug"], "store": price_data["store"]},
            {
                "$set":         {**price_data, "updated_at": datetime.now(timezone.utc)},
                "$setOnInsert": {"first_seen_at": datetime.now(timezone.utc)},
            },
            upsert=True,
        )
        return changed

    async def add_price_history(self, slug: str, store: str, price: float, currency: str = "USD") -> None:
        await self.db.price_history.insert_one({
            "game_slug": slug, "store": store,
            "price": price, "currency": currency,
            "timestamp": datetime.now(timezone.utc),
        })

    async def upsert_community(self, data: dict) -> None:
        await self.db.community_data.update_one(
            {"game_slug": data["game_slug"]},
            {
                "$set":         {**data, "updated_at": datetime.now(timezone.utc)},
                "$setOnInsert": {"created_at": datetime.now(timezone.utc)},
            },
            upsert=True,
        )

    async def log_job(self, store: str, status: str, games_found: int = 0, error: str = "") -> None:
        await self.db.crawler_jobs.insert_one({
            "store": store, "status": status,
            "games_found": games_found, "error": error,
            "timestamp": datetime.now(timezone.utc),
        })

    def close(self):
        self.client.close()


# =============================================================
# KLASA BAZOWA
# =============================================================

class BaseScraper:
    def __init__(self, store_name: str):
        self.store_name = store_name
        self.logger     = setup_logger(f"crawler.{store_name.lower().replace(' ', '_')}")
        self.semaphore  = asyncio.Semaphore(MAX_CONCURRENT)

    def _slug(self, title: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")

    def _price(self, val) -> float:
        try:
            return float(re.sub(r"[^\d.,]", "", str(val)).replace(",", ".") or 0)
        except ValueError:
            return 0.0

    async def _get(self, session: aiohttp.ClientSession, url: str,
                   headers: dict = None, json_mode: bool = False):
        async with self.semaphore:
            await asyncio.sleep(random.uniform(RATE_LIMIT_MIN, RATE_LIMIT_MAX))
            try:
                h = headers or HEADERS
                async with session.get(
                    url, headers=h, timeout=aiohttp.ClientTimeout(total=25)
                ) as resp:
                    if resp.status == 429:
                        self.logger.warning(f"Rate limit 429 — czekam 60s")
                        await asyncio.sleep(60)
                        return None
                    if resp.status not in (200, 206):
                        self.logger.debug(f"HTTP {resp.status}: {url[:80]}")
                        return None
                    return await resp.json(content_type=None) if json_mode else await resp.text()
            except asyncio.TimeoutError:
                self.logger.error(f"Timeout: {url[:80]}")
                return None
            except Exception as e:
                self.logger.error(f"Błąd GET: {e}")
                return None

    async def scrape(self, db: DatabaseClient) -> int:
        raise NotImplementedError


# =============================================================
# STEAM
# =============================================================

class SteamScraper(BaseScraper):
    SEARCH  = "https://store.steampowered.com/search/?filter=topsellers&cc=pl&start={start}&count=50"
    DETAILS = "https://store.steampowered.com/api/appdetails?appids={app_id}&cc=pl&l=polish"

    def __init__(self): super().__init__("Steam")

    async def _ids_page(self, session, start: int) -> list[str]:
        html = await self._get(session, self.SEARCH.format(start=start))
        if not html: return []
        soup = BeautifulSoup(html, "lxml")
        return [
            lnk.get("data-ds-appid", "").split(",")[0]
            for lnk in soup.select("a.search_result_row[data-ds-appid]")
            if lnk.get("data-ds-appid", "").split(",")[0].isdigit()
        ]

    async def _process(self, session, app_id: str, db: DatabaseClient) -> bool:
        data = await self._get(session, self.DETAILS.format(app_id=app_id), json_mode=True)
        if not data or not data.get(app_id, {}).get("success"):
            return False
        d = data[app_id]["data"]
        if d.get("type") not in ("game", "dlc"):
            return False

        title = d.get("name", "")
        slug  = self._slug(title)

        await db.upsert_game({
            "title": title, "slug": slug,
            "description": BeautifulSoup(d.get("short_description",""), "lxml").get_text(strip=True),
            "genres":   [g["description"] for g in d.get("genres", [])],
            "platforms":[p for p, v in d.get("platforms", {}).items() if v],
            "developer":  ", ".join(d.get("developers", [])),
            "publisher":  ", ".join(d.get("publishers", [])),
            "release_date": d.get("release_date", {}).get("date", "") or "",
            "cover_url":  d.get("header_image", ""),
            "platform_type": "pc", "store_type": "official", "requirements": {
                "minimum":     d.get("pc_requirements", {}).get("minimum", ""),
                "recommended": d.get("pc_requirements", {}).get("recommended", ""),
            },
        })
        po = d.get("price_overview", {})
        if po:
            pc  = po.get("final", 0) / 100
            pr  = po.get("initial", 0) / 100
            cur = po.get("currency", "PLN")
            if await db.upsert_price({
                "game_slug": slug, "store": "Steam",
                "price_current": pc, "price_original": pr,
                "discount_percent": po.get("discount_percent", 0),
                "currency": cur,
                "store_url": f"https://store.steampowered.com/app/{app_id}/",
                "is_free": d.get("is_free", False), "store_type": "official",
            }):
                await db.add_price_history(slug, "Steam", pc, cur)

        mc = d.get("metacritic", {})
        await db.upsert_community({
            "game_slug": slug,
            "metacritic_score": mc.get("score"),
            "recommendations": d.get("recommendations", {}).get("total", 0),
            "source": "Steam",
        })
        return True

    async def scrape(self, db: DatabaseClient) -> int:
        self.logger.info(f"[Steam] Start — {STEAM_MAX_PAGES} stron")
        count, all_ids = 0, []

        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=10)) as session:
            for page in range(STEAM_MAX_PAGES):
                ids = await self._ids_page(session, page * 50)
                if not ids: break
                all_ids.extend(ids)
                self.logger.info(f"[Steam] Strona {page+1}: {len(ids)} (łącznie: {len(all_ids)})")
                await asyncio.sleep(1)

            seen, unique = set(), []
            for x in all_ids:
                if x not in seen: seen.add(x); unique.append(x)

            for i, app_id in enumerate(unique):
                if await self._process(session, app_id, db): count += 1
                if (i+1) % 25 == 0:
                    self.logger.info(f"[Steam] {i+1}/{len(unique)} ({count} zapisanych)")

        self.logger.info(f"[Steam] Zakończono: {count}")
        return count


# =============================================================
# GOG
# =============================================================

class GOGScraper(BaseScraper):
    API = ("https://catalog.gog.com/v1/catalog"
           "?productType=in:game,pack&limit=48&order=desc:trending"
           "&countryCode=PL&locale=pl-PL&currencyCode=PLN&page={page}")

    def __init__(self): super().__init__("GOG")

    async def scrape(self, db: DatabaseClient) -> int:
        self.logger.info(f"[GOG] Start — {GOG_MAX_PAGES} stron")
        count = 0

        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=10)) as session:
            for page in range(1, GOG_MAX_PAGES + 1):
                data = await self._get(session, self.API.format(page=page), json_mode=True)
                if not data or not data.get("products"): break

                for p in data["products"]:
                    try:
                        title = p.get("title", "")
                        slug  = self._slug(title)
                        await db.upsert_game({
                            "title": title, "slug": slug,
                            "description": p.get("description", ""),
                            "genres":   [g.get("name","") if isinstance(g,dict) else g for g in p.get("genres",[])],
                            "platforms":[o if isinstance(o,str) else o.get("os","") for o in p.get("operatingSystems",[])],
                            "developer":  (p.get("developers") or [""])[0],
                            "publisher":  (p.get("publishers") or [""])[0],
                            "release_date": p.get("releaseDate","") or "",
                            "cover_url":  p.get("coverHorizontal",""),
                            "platform_type": "pc", "store_type": "official", "requirements": {},
                        })
                        pi = p.get("price", {})
                        if pi:
                            pc = self._price(pi.get("finalMoney",{}).get("amount","0"))
                            po = self._price(pi.get("baseMoney",{}).get("amount","0"))
                            try: disc = int(re.sub(r"[^0-9]","",str(pi.get("discount","0"))))
                            except ValueError: disc = 0
                            if await db.upsert_price({
                                "game_slug": slug, "store": "GOG",
                                "price_current": pc, "price_original": po,
                                "discount_percent": disc, "currency": "PLN",
                                "store_url": f"https://www.gog.com/game/{p.get('slug','')}",
                                "is_free": pc==0, "store_type": "official",
                            }):
                                await db.add_price_history(slug, "GOG", pc, "PLN")
                        await db.upsert_community({"game_slug": slug,
                            "gog_rating": p.get("reviewsRating"),
                            "reviews_count": p.get("reviewsCount",0), "source": "GOG"})
                        count += 1
                    except Exception as e:
                        self.logger.error(f"[GOG] '{p.get('title')}': {e}")

                self.logger.info(f"[GOG] Strona {page}: łącznie {count}")
                if page >= data.get("pages", 999): break
                await asyncio.sleep(1)

        self.logger.info(f"[GOG] Zakończono: {count}")
        return count


# =============================================================
# EPIC
# =============================================================

class EpicScraper(BaseScraper):
    URL = ("https://store-site-backend-static-ipv4.ak.epicgames.com/freeGamesPromotions"
           "?locale=pl&country=PL&allowCountries=PL")

    def __init__(self): super().__init__("Epic")

    async def scrape(self, db: DatabaseClient) -> int:
        self.logger.info("[Epic] Start")
        count = 0
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=5)) as session:
            data = await self._get(session, self.URL, json_mode=True)
            if not data: return 0
            elements = (data.get("data",{}).get("Catalog",{})
                       .get("searchStore",{}).get("elements",[]))
            for el in elements:
                try:
                    title = el.get("title","")
                    slug  = self._slug(title)
                    cover = next((i.get("url","") for i in el.get("keyImages",[])
                                 if i.get("type") in ("DieselStoreFrontWide","Thumbnail")), "")
                    await db.upsert_game({
                        "title": title, "slug": slug,
                        "description": el.get("description",""),
                        "genres":[], "platforms":["PC"],
                        "developer": el.get("seller",{}).get("name",""),
                        "publisher": el.get("seller",{}).get("name",""),
                        "release_date": (el.get("effectiveDate","") or "")[:10],
                        "cover_url": cover,
                        "platform_type":"pc","store_type":"official","requirements":{},
                    })
                    pt = el.get("price",{}).get("totalPrice",{})
                    if pt:
                        pc = pt.get("discountPrice",0)/100
                        po = pt.get("originalPrice",0)/100
                        disc = int(((po-pc)/po)*100) if po>0 and pc<po else 0
                        ps = el.get("productSlug","") or el.get("urlSlug","")
                        if await db.upsert_price({
                            "game_slug": slug, "store": "Epic",
                            "price_current": pc, "price_original": po,
                            "discount_percent": disc,
                            "currency": pt.get("currencyCode","USD"),
                            "store_url": f"https://store.epicgames.com/pl/p/{ps}",
                            "is_free": pc==0, "store_type":"official",
                        }):
                            await db.add_price_history(slug,"Epic",pc,pt.get("currencyCode","USD"))
                    await db.upsert_community({"game_slug":slug,"source":"Epic"})
                    count += 1
                except Exception as e:
                    self.logger.error(f"[Epic] '{el.get('title')}': {e}")
        self.logger.info(f"[Epic] Zakończono: {count}")
        return count


# =============================================================
# CHEAPSHARK — agregator 14 sklepów PC
# =============================================================

class CheapSharkScraper(BaseScraper):
    """
    CheapShark API agreguje ceny z 14 sklepów:
    Steam, GOG, GreenManGaming, Humble Store, Fanatical,
    Epic, Uplay, WinGameStore, GameBillet, Gamesplanet,
    IndieGala, 2Game, DreamGame i innych.
    API jest darmowe, nie wymaga klucza.
    """
    DEALS_URL  = ("https://www.cheapshark.com/api/1.0/deals"
                  "?pageSize=60&pageNumber={page}&sortBy=Savings&desc=1&onSale=1")
    CS_HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "pl-PL,pl;q=0.9",
        "Referer": "https://www.cheapshark.com/",
        "Origin": "https://www.cheapshark.com",
    }
    LOOKUP_URL = "https://www.cheapshark.com/api/1.0/games?id={game_id}"

    def __init__(self): super().__init__("CheapShark")

    async def scrape(self, db: DatabaseClient) -> int:
        self.logger.info(f"[CheapShark] Start — {CHEAPSHARK_MAX_PAGES} stron, 14 sklepów")
        count = 0

        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=8)) as session:
            for page in range(CHEAPSHARK_MAX_PAGES):
                url  = self.DEALS_URL.format(page=page)
                data = await self._get(session, url, json_mode=True)

                if not data:
                    self.logger.info(f"[CheapShark] Brak danych str.{page} — kończę")
                    break

                if not isinstance(data, list) or len(data) == 0:
                    break

                for deal in data:
                    try:
                        title     = deal.get("title", "")
                        if not title: continue
                        slug      = self._slug(title)
                        store_id  = deal.get("storeID", "1")
                        store_name = CHEAPSHARK_STORES.get(store_id, f"Store_{store_id}")


                        pc   = float(deal.get("salePrice",   "0") or 0)
                        po   = float(deal.get("normalPrice",  "0") or 0)
                        disc = int(float(deal.get("savings",  "0") or 0))
                        cover = deal.get("thumb", "")

                        # Metacritic score z CheapShark
                        mc_score = deal.get("metacriticScore")
                        try: mc_score = int(mc_score) if mc_score and mc_score != "0" else None
                        except (ValueError, TypeError): mc_score = None

                        # Steam rating
                        steam_rating = deal.get("steamRatingPercent")

                        await db.upsert_game({
                            "title": title, "slug": slug,
                            "description": "",
                            "genres": [], "platforms": ["PC"],
                            "developer": "", "publisher": "",
                            "release_date": "",
                            "cover_url": cover,
                            "platform_type": "pc",
                            "store_type": "key_or_official",
                            "requirements": {},
                        })

                        deal_id = deal.get("dealID","")
                        if await db.upsert_price({
                            "game_slug": slug,
                            "store": store_name,
                            "price_current": pc,
                            "price_original": po,
                            "discount_percent": disc,
                            "currency": "USD",
                            "store_url": f"https://www.cheapshark.com/redirect?dealID={deal_id}",
                            "is_free": pc == 0,
                            "store_type": "key_or_official",
                        }):
                            await db.add_price_history(slug, store_name, pc, "USD")

                        if mc_score or steam_rating:
                            await db.upsert_community({
                                "game_slug": slug,
                                "metacritic_score": mc_score,
                                "steam_rating_percent": steam_rating,
                                "source": "CheapShark",
                            })
                        count += 1

                    except Exception as e:
                        self.logger.error(f"[CheapShark] '{deal.get('title')}': {e}")

                self.logger.info(f"[CheapShark] Strona {page+1}: {len(data)} dealów (łącznie: {count})")
                await asyncio.sleep(random.uniform(1.0, 2.0))

        self.logger.info(f"[CheapShark] Zakończono: {count} dealów z 14 sklepów")
        return count


# =============================================================
# PLAYSTATION STORE
# =============================================================

class PlayStationScraper(BaseScraper):
    """
    PlayStation Store — gry PS4/PS5 w promocji.
    Używa GraphQL API Sony.
    """
    # Nowe API PS Store (GraphQL)
    GQL_URL = "https://web.np.playstation.com/api/graphql/v1/op"
    GQL_QUERY = """
    query categoryGrid($id: String!, $pageArgs: PageArgs, $sortBy: SortBy, $filterBy: [FilterBy]) {
      categoryGrid(id: $id, pageArgs: $pageArgs, sortBy: $sortBy, filterBy: $filterBy) {
        products {
          id name media { role url } platforms
          price { basePrice discountedPrice discountPercentage }
        }
        totalResults
      }
    }
    """

    def __init__(self): super().__init__("PlayStation")

    async def _fetch_ps_page(self, session, offset: int) -> Optional[list]:
        """Pobiera stronę gier PS Store przez GraphQL."""
        params = {
            "operationName": "categoryGrid",
            "variables": f'{{"id":"STORE-MSF75508-PSGAMESDISCOUNT","pageArgs":{{"size":36,"offset":{offset}}},"sortBy":{{"name":"productDiscountPercentage","isAscending":false}},"filterBy":[]}}',
        }
        headers = {**HEADERS, "Accept": "application/json",
                   "x-psn-store-locale-override": "pl-PL"}
        url = self.GQL_URL + "?" + "&".join(f"{k}={v}" for k, v in params.items())

        async with self.semaphore:
            await asyncio.sleep(random.uniform(2.0, 4.0))  # PS wymaga crawl-delay: 5
            try:
                async with session.get(url, headers=headers,
                                       timeout=aiohttp.ClientTimeout(total=25)) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json(content_type=None)
                    return (data.get("data", {})
                           .get("categoryGrid", {})
                           .get("products", []))
            except Exception as e:
                self.logger.error(f"[PS] GQL błąd: {e}")
                return None

    async def _fallback_html(self, session, offset: int) -> list:
        """Fallback: scraping HTML strony PS Deals."""
        url  = f"https://store.playstation.com/pl-pl/pages/deals?offset={offset}"
        html = await self._get(session, url)
        if not html: return []

        soup  = BeautifulSoup(html, "lxml")
        items = []

        # PS Store renderuje przez JS — szukamy JSON w skrypcie
        for script in soup.find_all("script", type="application/json"):
            try:
                import json
                d = json.loads(script.string or "")
                # Szukaj produktów w zagnieżdżonej strukturze
                text = str(d)
                if "salePrice" in text or "discountedPrice" in text:
                    items.append({"_raw": d})
                    break
            except Exception:
                pass

        return items

    async def scrape(self, db: DatabaseClient) -> int:
        self.logger.info(f"[PS] Start — {PS_MAX_SCROLL} stron")
        count = 0

        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=3)) as session:
            for page in range(PS_MAX_SCROLL):
                offset   = page * 36
                products = await self._fetch_ps_page(session, offset)

                if products is None:
                    products = await self._fallback_html(session, offset)

                if not products:
                    self.logger.info(f"[PS] Brak danych str.{page+1} — kończę")
                    break

                for product in products:
                    if "_raw" in product: continue  # pomiń surowy JSON fallback
                    try:
                        title    = product.get("name", "")
                        if not title: continue
                        slug     = self._slug(title)
                        platforms = product.get("platforms", ["PS5"])
                        cover    = next((m.get("url","") for m in product.get("media",[])
                                        if m.get("role") in ("MASTER","SCREENSHOT")), "")
                        price_d  = product.get("price", {})
                        pc       = self._price(price_d.get("discountedPrice", "0"))
                        po       = self._price(price_d.get("basePrice", str(pc)))
                        disc     = int(price_d.get("discountPercentage", 0) or 0)
                        pid      = product.get("id", "")

                        await db.upsert_game({
                            "title": title, "slug": slug,
                            "description": "", "genres": [],
                            "platforms": platforms,
                            "developer": "", "publisher": "",
                            "release_date": "", "cover_url": cover,
                            "platform_type": "console",
                            "console_platform": "PlayStation",
                            "store_type": "official", "requirements": {},
                        })
                        if await db.upsert_price({
                            "game_slug": slug, "store": "PlayStation Store",
                            "price_current": pc, "price_original": po,
                            "discount_percent": disc, "currency": "PLN",
                            "store_url": f"https://store.playstation.com/pl-pl/product/{pid}",
                            "is_free": pc==0, "store_type": "official",
                        }):
                            await db.add_price_history(slug, "PlayStation Store", pc, "PLN")
                        await db.upsert_community({"game_slug": slug, "source": "PlayStation"})
                        count += 1
                    except Exception as e:
                        self.logger.error(f"[PS] '{product.get('name')}': {e}")

                self.logger.info(f"[PS] Strona {page+1}: {len(products)} produktów (łącznie: {count})")
                await asyncio.sleep(3)  # PS robots.txt: crawl-delay 5s

        self.logger.info(f"[PS] Zakończono: {count}")
        return count


# =============================================================
# XBOX / MICROSOFT STORE
# =============================================================

class XboxScraper(BaseScraper):
    """
    Xbox / Microsoft Store — gry Xbox Series X/S i Xbox One.
    """
    # Microsoft Store Catalog API
    CATALOG_URL = (
        "https://catalog.gamepass.com/sigls/v2"
        "?id=f13cf6b4-57e6-4459-89df-dc3f2b9c4408"  # Xbox deals category
        "&language=pl-pl&market=PL"
    )
    # Alternatywne: MSN Store API
    STORE_API = (
        "https://storeedgefd.dsx.mp.microsoft.com/v9.0/browse"
        "?market=PL&locale=pl-PL&deviceFamily=windows.xbox"
        "&actionFilters=Deal&productFamilies=Games&$top=40&$skip={skip}"
    )

    def __init__(self): super().__init__("Xbox")

    async def scrape(self, db: DatabaseClient) -> int:
        self.logger.info(f"[Xbox] Start — {XBOX_MAX_PAGES} stron")
        count = 0

        xbox_headers = {**HEADERS, "Accept": "application/json", "MS-CV": "DGU1mcuYo0WMMp+F.1"}

        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=5)) as session:
            for page in range(XBOX_MAX_PAGES):
                skip = page * 40
                url  = self.STORE_API.format(skip=skip)
                data = await self._get(session, url, headers=xbox_headers, json_mode=True)

                if not data:
                    # Fallback: Xbox Deals strona HTML
                    html_url = "https://www.xbox.com/pl-PL/games/all-games?cat=onsale"
                    html = await self._get(session, html_url)
                    if not html:
                        break
                    soup  = BeautifulSoup(html, "lxml")
                    # Xbox używa Next.js — szukaj danych w __NEXT_DATA__
                    import json
                    next_script = soup.find("script", id="__NEXT_DATA__")
                    if next_script:
                        try:
                            next_data = json.loads(next_script.string)
                            products  = (next_data.get("props",{})
                                        .get("pageProps",{})
                                        .get("products", []))
                            for p in products[:40]:
                                title = p.get("title","")
                                slug  = self._slug(title)
                                pc    = self._price(p.get("lowestPrice","0"))
                                await self._save_xbox(db, slug, title, pc, pc, 0, "", "")
                                count += 1
                        except Exception as e:
                            self.logger.error(f"[Xbox] Next.js parse: {e}")
                    break

                products = data.get("Products", data.get("products", []))
                if not products:
                    break

                for product in products:
                    try:
                        lp    = (product.get("LocalizedProperties") or [{}])[0]
                        title = lp.get("ProductTitle", product.get("Title",""))
                        if not title: continue
                        slug  = self._slug(title)

                        cover = ""
                        for img in lp.get("Images",[]):
                            if img.get("ImagePurpose") in ("Poster","Tile","BoxArt"):
                                raw = img.get("Uri","")
                                cover = f"https:{raw}" if raw.startswith("//") else raw
                                break

                        mp   = (product.get("DisplaySkuAvailabilities") or [{}])[0]
                        cond = (mp.get("Availabilities") or [{}])[0].get("Conditions",{})
                        pc   = self._price(cond.get("ClientConditions",{}).get("AllowedPlatforms",[{}])[0].get("MaxVersion","0")) if cond else 0
                        # Uproszczona cena z DisplayPrice
                        dp   = product.get("DisplayPrice", {})
                        pc   = self._price(dp.get("SalePrice", dp.get("ListPrice","0")))
                        po   = self._price(dp.get("ListPrice", str(pc)))
                        disc = int(dp.get("DiscountPercentage", 0) or 0)
                        pid  = product.get("ProductId","")

                        await self._save_xbox(
                            db, slug, title, pc, po, disc, cover,
                            f"https://www.xbox.com/pl-PL/games/store/-/{pid}"
                        )
                        count += 1
                    except Exception as e:
                        self.logger.error(f"[Xbox] '{product.get('Title','')}': {e}")

                self.logger.info(f"[Xbox] Strona {page+1}: {len(products)} (łącznie: {count})")
                await asyncio.sleep(random.uniform(2.0, 3.5))

        self.logger.info(f"[Xbox] Zakończono: {count}")
        return count

    async def _save_xbox(self, db, slug, title, pc, po, disc, cover, url):
        await db.upsert_game({
            "title": title, "slug": slug, "description": "", "genres": [],
            "platforms": ["Xbox Series X", "Xbox Series S", "Xbox One"],
            "developer":"","publisher":"","release_date":"",
            "cover_url": cover, "platform_type":"console",
            "console_platform":"Xbox","store_type":"official","requirements":{},
        })
        if await db.upsert_price({
            "game_slug": slug,"store":"Xbox Store",
            "price_current":pc,"price_original":po,
            "discount_percent":disc,"currency":"PLN",
            "store_url":url,"is_free":pc==0,"store_type":"official",
        }):
            await db.add_price_history(slug,"Xbox Store",pc,"PLN")
        await db.upsert_community({"game_slug":slug,"source":"Xbox"})


# =============================================================
# NINTENDO ESHOP
# =============================================================

class NintendoScraper(BaseScraper):
    """
    Nintendo eShop PL — gry Switch.
    Używa EU Solr Search API Nintendo.
    """
    SOLR_URL = (
        "https://searching.nintendo-europe.com/pl/select"
        "?q=*&fq=type:GAME+AND+price_sorting_f:[0.01+TO+999]+AND+dates_released_dts:[*+TO+NOW]"
        "&sort=popularity+desc&rows=48&start={start}&wt=json"
        "&fq=system_names_txt:%22Nintendo+Switch%22"
    )

    def __init__(self): super().__init__("Nintendo")

    async def scrape(self, db: DatabaseClient) -> int:
        self.logger.info(f"[Nintendo] Start — EU Solr API")
        count = 0

        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=5)) as session:
            for page in range(NINTENDO_MAX_PAGES):
                start = page * 48
                url   = self.SOLR_URL.format(start=start)
                data  = await self._get(session, url, json_mode=True)

                if not data:
                    break

                raw_docs = data.get("response", {}).get("docs", [])
                docs = [d for d in raw_docs if isinstance(d, dict)]
                if not docs:
                    break

                for doc in docs:
                    try:
                        title = doc.get("title", "")
                        if not title: continue
                        slug  = self._slug(title)

                        pc    = float(doc.get("price_sorting_f", 0) or 0)
                        po    = float(doc.get("price_regular_f", pc) or pc)
                        disc  = int(((po-pc)/po)*100) if po > 0 and pc < po else 0
                        cover = doc.get("image_url_sq_s","") or doc.get("image_url","")
                        if cover and not cover.startswith("http"):
                            cover = "https://assets.nintendo.eu" + cover
                        nsuid = doc.get("nsuid_txt",[""])[0] if doc.get("nsuid_txt") else ""
                        url_n = f"https://www.nintendo.com/pl-pl/Games/Nintendo-Switch-games/-{nsuid}-{nsuid}.html" if nsuid else ""

                        await db.upsert_game({
                            "title": title, "slug": slug,
                            "description": doc.get("excerpt",""),
                            "genres": doc.get("pretty_game_categories_txt",[]),
                            "platforms": ["Nintendo Switch"],
                            "developer": doc.get("developer",""),
                            "publisher": doc.get("publisher",""),
                            "release_date": (doc.get("dates_released_dts",[""])[0] or "")[:10],
                            "cover_url": cover,
                            "platform_type":"console",
                            "console_platform":"Nintendo",
                            "store_type":"official","requirements":{},
                        })
                        if await db.upsert_price({
                            "game_slug": slug,"store":"Nintendo eShop",
                            "price_current":pc,"price_original":po,
                            "discount_percent":disc,"currency":"PLN",
                            "store_url":url_n,"is_free":pc==0,"store_type":"official",
                        }):
                            await db.add_price_history(slug,"Nintendo eShop",pc,"PLN")
                        await db.upsert_community({
                            "game_slug":slug,
                            "source":"Nintendo",
                        })
                        count += 1
                    except Exception as e:
                        self.logger.error(f"[Nintendo] '{doc.get('title')}': {e}")

                self.logger.info(f"[Nintendo] Strona {page+1}: {len(docs)} gier (łącznie: {count})")
                num_found = data.get("response",{}).get("numFound", 0)
                if start + 48 >= num_found:
                    break
                await asyncio.sleep(random.uniform(1.5, 2.5))

        self.logger.info(f"[Nintendo] Zakończono: {count}")
        return count


# =============================================================
# PROCESY MULTIPROCESSING
# =============================================================

def _run(cls, mongo_uri: str, name: str) -> int:
    logger = setup_logger(f"process.{name}")
    logger.info(f"Proces {name} (PID: {os.getpid()})")
    async def _main():
        db = DatabaseClient(mongo_uri)
        try:
            count = await cls().scrape(db)
            await db.log_job(name, "success", games_found=count)
            return count
        except Exception as e:
            logger.error(f"Błąd {name}: {e}")
            await db.log_job(name, "error", error=str(e))
            return 0
        finally:
            db.close()
    return asyncio.run(_main())

def run_steam(u):      return _run(SteamScraper,       u, "Steam")
def run_gog(u):        return _run(GOGScraper,          u, "GOG")
def run_epic(u):       return _run(EpicScraper,         u, "Epic")
def run_cheapshark(u): return _run(CheapSharkScraper,   u, "CheapShark")
def run_ps(u):         return _run(PlayStationScraper,  u, "PlayStation")
def run_xbox(u):       return _run(XboxScraper,         u, "Xbox")
def run_nintendo(u):   return _run(NintendoScraper,     u, "Nintendo")


# =============================================================
# ORCHESTRATOR
# =============================================================

def run_full_scan() -> dict:
    log = setup_logger("crawler.orchestrator")
    log.info("=" * 70)
    log.info("PEŁNE SKANOWANIE — 7 SCRAPERÓW, ~20 SKLEPÓW")
    log.info("PC:      Steam | GOG | Epic")
    log.info("Multi:   CheapShark (GreenManGaming, Humble, Fanatical +11 sklepów)")
    log.info("Konsole: PlayStation Store | Xbox Store | Nintendo eShop")
    log.info("=" * 70)

    t0 = time.time()
    scrapers = [
        (run_steam,      MONGO_URI, "steam"),
        (run_gog,        MONGO_URI, "gog"),
        (run_epic,       MONGO_URI, "epic"),
        (run_cheapshark, MONGO_URI, "cheapshark"),
        (run_ps,         MONGO_URI, "playstation"),
        (run_xbox,       MONGO_URI, "xbox"),
        (run_nintendo,   MONGO_URI, "nintendo"),
    ]
    results = {s[2]: 0 for s in scrapers}

    with Pool(processes=min(len(scrapers), max(cpu_count(), 4))) as pool:
        ars = [pool.apply_async(fn, args=(arg,)) for fn, arg, _ in scrapers]
        for (_, _, key), ar in zip(scrapers, ars):
            try:
                results[key] = ar.get(timeout=3600)
            except Exception as e:
                log.error(f"Błąd {key}: {e}")

    elapsed = time.time() - t0
    total   = sum(results.values())
    log.info("=" * 70)
    log.info(f"ZAKOŃCZONO w {elapsed:.0f}s ({elapsed/60:.1f} min)")
    for k, v in results.items():
        log.info(f"  {k:20s}: {v} gier")
    log.info(f"  {'RAZEM':20s}: {total} gier")
    log.info("=" * 70)
    return results


def check_trigger_file() -> bool:
    if TRIGGER_FILE.exists():
        try: TRIGGER_FILE.unlink(); return True
        except FileNotFoundError: pass
    return False


def run_daemon():
    log = setup_logger("crawler.daemon")
    log.info(f"Daemon — interwał: {SCAN_INTERVAL_HOURS}h")
    interval = SCAN_INTERVAL_HOURS * 3600
    last = 0.0
    while True:
        triggered = check_trigger_file()
        if triggered or (time.time() - last) >= interval:
            log.info("Trigger z GUI" if triggered else "Zaplanowane skanowanie")
            run_full_scan()
            last = time.time()
        time.sleep(30)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["daemon","once"], default="daemon")
    args = parser.parse_args()
    run_full_scan() if args.mode == "once" else run_daemon()
