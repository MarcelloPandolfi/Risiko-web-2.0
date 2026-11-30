# Risk Web 2.0

Piattaforma web multiplayer real-time di **Risiko** sviluppata per i corsi di *Tecnologie Web* e *Ingegneria del Software* (UNIMORE).

Il progetto evolve da un precedente prototipo client-side in HTML/CSS/JS (`progetto_javascript-main`) verso un'architettura client-server autorevole in **Django**.

## Funzionalità principali
- **Accounts & Ranking**: autenticazione utenti, profili personalizzabili e sistema di classifica a punti LP con gradi militari (da *Recluta* a *Generale*).
- **Matchmaking (Lobby)**: creazione e ricerca di stanze multiplayer, accesso tramite codice stanza e supporto a partite miste Umani + Bot AI.
- **Core Game (`GameCore`)**: motore di regole server-side in Python strutturato secondo Clean Architecture e Design Pattern (*Strategy*, *State*, *Repository*, *Factory*, *Observer*), con modalità **Conquista Tutto** e **Missione Segreta** e **AI Bot euristico**.
- **Real-Time & Interfaccia**: sincronizzazione live di mappa SVG, overlay dadi/carte e chat globale in-game via **Django Channels (WebSocket) + Redis**.

## Stack tecnologico
- **Backend**: Python, Django 6, Django Channels (ASGI)
- **Database & Real-Time**: PostgreSQL, Redis
- **Frontend**: HTML5, CSS3, JavaScript, mappa interattiva SVG
- **Deploy**: Docker Compose, Cloudflare Tunnel (HTTPS / WSS)

## Struttura del repository
- `apps/Risk2_0/` — progetto Django principale (`Accounts`, `Lobby`, `GameCore`)
- `progetto_javascript-main/` — prototipo JavaScript originale di partenza

## Stato del progetto
🚧 **In sviluppo** — completati lo schema dati PostgreSQL, le migrazioni e le fixture iniziali (mappa 42 territori, carte, missioni segrete e ranghi); in corso lo sviluppo del motore di gioco (`GameCore/domain/`), della comunicazione WebSocket e dell'interfaccia.
