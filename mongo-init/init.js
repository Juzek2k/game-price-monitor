// =============================================================
// Skrypt inicjalizacji MongoDB
// Tworzy kolekcje z walidacją i indeksami dla wydajności
// =============================================================

db = db.getSiblingDB('game_prices');

// Kolekcja: gry (dane podstawowe)
db.createCollection('games', {
    validator: {
        $jsonSchema: {
            bsonType: "object",
            required: ["title", "slug"],
            properties: {
                title:       { bsonType: "string", description: "Tytuł gry" },
                slug:        { bsonType: "string", description: "URL-friendly identyfikator" },
                description: { bsonType: "string" },
                genres:      { bsonType: "array" },
                platforms:   { bsonType: "array" },
                developer:   { bsonType: "string" },
                publisher:   { bsonType: "string" },
                release_date:{ bsonType: "string" },
                cover_url:   { bsonType: "string" },
                requirements:{ bsonType: "object" },
                created_at:  { bsonType: "date" },
                updated_at:  { bsonType: "date" }
            }
        }
    }
});

// Kolekcja: aktualne ceny (jedna na sklep na grę)
db.createCollection('prices');

// Kolekcja: historia cen (wpis przy każdej zmianie ceny)
db.createCollection('price_history');

// Kolekcja: dane społeczności (oceny, gracze online)
db.createCollection('community_data');

// Kolekcja: status zadań crawlera
db.createCollection('crawler_jobs');

// =============================================================
// Indeksy dla wydajnych zapytań
// =============================================================

// Indeks unikalny na slug gry
db.games.createIndex({ "slug": 1 }, { unique: true });
db.games.createIndex({ "title": "text" });  // Indeks pełnotekstowy do wyszukiwania

// Indeksy dla cen
db.prices.createIndex({ "game_slug": 1, "store": 1 }, { unique: true });
db.prices.createIndex({ "discount_percent": -1 });  // Sortowanie po promocjach

// Indeksy dla historii cen
db.price_history.createIndex({ "game_slug": 1, "store": 1, "timestamp": -1 });

// Indeksy dla danych społeczności
db.community_data.createIndex({ "game_slug": 1 }, { unique: true });

// =============================================================
// Dane przykładowe (seed data) do testowania
// =============================================================

const now = new Date();

db.games.insertMany([
    {
        title: "Cyberpunk 2077",
        slug: "cyberpunk-2077",
        description: "Gra RPG z otwartym światem osadzona w dystopicznej przyszłości Night City.",
        genres: ["RPG", "Action", "Open World"],
        platforms: ["PC", "PS5", "Xbox Series X"],
        developer: "CD Projekt RED",
        publisher: "CD Projekt",
        release_date: "2020-12-10",
        cover_url: "https://via.placeholder.com/300x400?text=Cyberpunk+2077",
        requirements: {
            minimum: { cpu: "Intel Core i5-3570K", ram: "8 GB", gpu: "NVIDIA GTX 780" },
            recommended: { cpu: "Intel Core i7-4790", ram: "12 GB", gpu: "NVIDIA GTX 1060" }
        },
        created_at: now,
        updated_at: now
    },
    {
        title: "The Witcher 3: Wild Hunt",
        slug: "witcher-3",
        description: "Nagradzana gra RPG z otwartym światem, śledź Geralta z Rivii.",
        genres: ["RPG", "Action", "Open World"],
        platforms: ["PC", "PS4", "PS5", "Xbox One", "Switch"],
        developer: "CD Projekt RED",
        publisher: "CD Projekt",
        release_date: "2015-05-19",
        cover_url: "https://via.placeholder.com/300x400?text=Witcher+3",
        requirements: {
            minimum: { cpu: "Intel Core i5-2500K", ram: "6 GB", gpu: "NVIDIA GTX 660" },
            recommended: { cpu: "Intel Core i7-3770", ram: "8 GB", gpu: "NVIDIA GTX 770" }
        },
        created_at: now,
        updated_at: now
    },
    {
        title: "Baldur's Gate 3",
        slug: "baldurs-gate-3",
        description: "Epicka gra RPG bazująca na D&D 5. edycji od studia Larian.",
        genres: ["RPG", "Turn-based", "Fantasy"],
        platforms: ["PC", "PS5"],
        developer: "Larian Studios",
        publisher: "Larian Studios",
        release_date: "2023-08-03",
        cover_url: "https://via.placeholder.com/300x400?text=BG3",
        requirements: {
            minimum: { cpu: "Intel Core i7-8700K", ram: "16 GB", gpu: "NVIDIA GTX 1060" },
            recommended: { cpu: "Intel Core i9-9900K", ram: "32 GB", gpu: "NVIDIA RTX 2060 Super" }
        },
        created_at: now,
        updated_at: now
    }
]);

print("✅ Baza danych game_prices zainicjalizowana pomyślnie!");
