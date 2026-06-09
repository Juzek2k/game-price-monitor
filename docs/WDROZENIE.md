# Instrukcja wdrożenia — Proxmox LXC + Docker Compose
## Projekt: Rozproszony agregator cen gier wideo

---

## ETAP 1: Przygotowanie kontenera LXC w Proxmoxie

### 1.1 Tworzenie kontenera LXC (przez interfejs Proxmox lub CLI)

W Proxmox Shell (na hoście) utwórz kontener LXC:

```bash
# Pobierz szablon Ubuntu 22.04 jeśli nie masz
pveam update
pveam download local ubuntu-22.04-standard_22.04-1_amd64.tar.zst

# Utwórz kontener LXC (dostosuj ID, hasło, ilość RAM i dysk do swoich potrzeb)
pct create 200 local:vztmpl/ubuntu-22.04-standard_22.04-1_amd64.tar.zst \
    --hostname game-monitor \
    --password TwojeBezpieczneHaslo \
    --memory 2048 \
    --swap 512 \
    --cores 2 \
    --rootfs local-lvm:20 \
    --net0 name=eth0,bridge=vmbr0,ip=dhcp \
    --unprivileged 1
```

### 1.2 KLUCZOWE: Włączenie Nestingu i funkcji Docker w LXC

Docker wymaga specjalnych uprawnień wewnątrz LXC. Uruchom na hoście Proxmox:

```bash
# Edytuj konfigurację kontenera LXC
nano /etc/pve/lxc/200.conf
```

Dodaj na końcu pliku następujące linie:

```
# Wymagane do uruchomienia Dockera wewnątrz LXC
lxc.apparmor.profile: unconfined
lxc.cgroup2.devices.allow: a
lxc.cap.drop:
features: nesting=1,keyctl=1
```

Uruchom i wejdź do kontenera:

```bash
pct start 200
pct enter 200
```

---

## ETAP 2: Instalacja Dockera wewnątrz kontenera LXC

```bash
# Aktualizacja systemu
apt-get update && apt-get upgrade -y

# Instalacja zależności
apt-get install -y \
    ca-certificates \
    curl \
    gnupg \
    lsb-release \
    git

# Dodanie oficjalnego klucza GPG Dockera
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | \
    gpg --dearmor -o /etc/apt/keyrings/docker.gpg
chmod a+r /etc/apt/keyrings/docker.gpg

# Dodanie repozytorium Docker
echo \
  "deb [arch="$(dpkg --print-architecture)" signed-by=/etc/apt/keyrings/docker.gpg] \
  https://download.docker.com/linux/ubuntu \
  "$(. /etc/os-release && echo "$VERSION_CODENAME")" stable" | \
  tee /etc/apt/sources.list.d/docker.list > /dev/null

# Instalacja Dockera i Docker Compose
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# Weryfikacja instalacji
docker --version
docker compose version

# Uruchom Docker i włącz autostart
systemctl enable docker
systemctl start docker

# Sprawdź czy Docker działa
docker run hello-world
```

---

## ETAP 3: Wdrożenie projektu

### 3.1 Pobranie kodu projektu

```bash
# Sklonuj repozytorium (lub prześlij pliki przez scp/sftp)
cd /opt
git clone https://github.com/twoj-uzytkownik/game-price-monitor.git
# LUB skopiuj pliki ręcznie:
# scp -r ./game-price-monitor root@IP_LXC:/opt/

cd /opt/game-price-monitor
```

### 3.2 Konfiguracja środowiska

```bash
# Skopiuj przykładowy plik .env i uzupełnij hasła
cp .env.example .env
nano .env
```

Ustaw wartości w pliku `.env`:

```
MONGO_ROOT_USER=admin
MONGO_ROOT_PASSWORD=BARDZO_SILNE_HASLO_2024
SECRET_KEY=losowy_ciag_min_32_znaki
GUI_PORT=5000
SCAN_INTERVAL_HOURS=6
```

### 3.3 Budowanie i uruchomienie kontenerów

```bash
# Zbuduj obrazy i uruchom wszystkie kontenery w tle
docker compose up -d --build

# Sprawdź czy wszystkie kontenery działają
docker compose ps
```

Oczekiwany wynik:
```
NAME                    STATUS      PORTS
game_monitor_db         running     0.0.0.0:27017->27017/tcp
game_monitor_crawler    running
game_monitor_gui        running     0.0.0.0:5000->5000/tcp
```

---

## ETAP 4: Weryfikacja działania

### 4.1 Sprawdź logi poszczególnych kontenerów

```bash
# Logi GUI (Flask)
docker compose logs gui --tail=30

# Logi crawlera
docker compose logs crawler --tail=30

# Logi MongoDB
docker compose logs mongodb --tail=20

# Śledzenie logów na żywo (wszystkie kontenery)
docker compose logs -f
```

### 4.2 Dostęp do aplikacji

Otwórz przeglądarkę i przejdź pod adres:

```
http://IP_KONTENERA_LXC:5000
```

Panel admina:
```
http://IP_KONTENERA_LXC:5000/admin
```

Znajdź IP kontenera LXC:
```bash
ip addr show eth0 | grep 'inet '
```

### 4.3 Manualne uruchomienie skanowania (bez GUI)

```bash
# Jednorazowe skanowanie przez CLI
docker compose exec crawler python crawler.py --mode once

# LUB przez trigger file (symulacja kliknięcia przycisku w GUI)
docker compose exec gui touch /app/trigger/scan_now.flag
```

---

## ETAP 5: Zarządzanie i utrzymanie

### Zatrzymanie projektu
```bash
docker compose down
```

### Zatrzymanie z usunięciem wolumenów (RESET danych!)
```bash
docker compose down -v
```

### Aktualizacja projektu
```bash
git pull
docker compose up -d --build
```

### Backup bazy danych
```bash
# Dump MongoDB do pliku
docker compose exec mongodb mongodump \
    --username admin \
    --password TwojHaslo \
    --authenticationDatabase admin \
    --db game_prices \
    --out /tmp/backup

# Skopiuj backup na hosta
docker compose cp mongodb:/tmp/backup ./mongodb-backup-$(date +%Y%m%d)
```

### Monitorowanie zasobów
```bash
# Zużycie CPU/RAM przez kontenery Docker
docker stats

# Sprawdzenie logów crawlera
docker compose exec crawler tail -f /app/logs/crawler.orchestrator.log
```

---

## Diagram architektury

```
┌─────────────────────────────────────────────────────┐
│                Proxmox Host                         │
│  ┌───────────────────────────────────────────────┐  │
│  │           Kontener LXC #200                   │  │
│  │         (Ubuntu 22.04, nesting=1)             │  │
│  │                                               │  │
│  │  ┌─────────────┐    ┌────────────────────┐    │  │
│  │  │   Moduł 1   │    │     Moduł 2        │    │  │
│  │  │  GUI Flask  │◄──►│  Crawler Python    │    │  │
│  │  │  :5000      │    │  multiprocessing   │    │  │
│  │  │             │    │  + asyncio/aiohttp │    │  │
│  │  └──────┬──────┘    └─────────┬──────────┘    │  │
│  │         │                     │               │  │
│  │         │    ┌────────────┐   │               │  │
│  │         └───►│  Moduł 3  │◄──┘               │  │
│  │              │  MongoDB   │                   │  │
│  │              │  :27017    │                   │  │
│  │              └────────────┘                   │  │
│  │                                               │  │
│  │  Komunikacja GUI ↔ Crawler: plik trigger      │  │
│  │  na wolumenie Docker /app/trigger/            │  │
│  └───────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────┘
```

---

## Rozwiązywanie problemów

### Docker nie startuje w LXC
```bash
# Sprawdź czy nesting jest włączony (na hoście Proxmox)
pct config 200 | grep features
# Powinno zawierać: features: nesting=1

# Sprawdź logi systemd
journalctl -u docker --no-pager
```

### MongoDB nie przyjmuje połączeń
```bash
# Sprawdź czy kontener jest zdrowy
docker compose ps mongodb

# Sprawdź logi
docker compose logs mongodb

# Połącz się manualnie
docker compose exec mongodb mongosh -u admin -p
```

### Crawler nie znajduje gier
```bash
# Uruchom jednorazowe skanowanie i obserwuj logi
docker compose exec crawler python crawler.py --mode once
docker compose logs crawler -f
```

### Brak połączenia z bazą z GUI
```bash
# Sprawdź czy GUI i MongoDB są w tej samej sieci
docker network ls
docker network inspect game-price-monitor_monitor_net
```
