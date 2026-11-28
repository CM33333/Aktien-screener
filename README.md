# Aktien-Screener: S&P 500 · Nasdaq-100 · DAX

Prüft jeden Börsentag alle Aktien der drei Indizes auf drei Bedingungen:

| # | Bedingung | Berechnung |
|---|-----------|------------|
| 1 | Über der 200-Tage-Linie | letzter Schlusskurs > Durchschnitt der letzten 200 Schlusskurse |
| 2 | Über dem Vorjahresschluss | letzter Schlusskurs > Schlusskurs am letzten Handelstag des Vorjahres |
| 3 | Positive erste 5 Tage | Schlusskurs am 5. Handelstag des Jahres > Schlusskurs am letzten Handelstag des Vorjahres |

Dazu kommen **Indexänderungen**: neu aufgenommene und entfernte Aktien. Angekündigte Änderungen werden stündlich in den Nachrichten gesucht, und es gibt eine Push-Nachricht aufs Handy.

Ergebnisse:
- `docs/index.html` – Tabelle mit Filtern (nur „alle 3 ✔“, je Index), sortierbar
- `docs/aenderungen.html` – Indexaufnahmen/-herausnahmen
- `docs/ergebnis.csv` – für Excel (Semikolon, deutsches Komma)

---

## Variante A: Auf dem eigenen PC

1. Python 3.10+ installieren (python.org).
2. Im Ordner ausführen:
   ```
   pip install -r requirements.txt
   python screener.py
   ```
3. `docs/index.html` im Browser öffnen.

## Variante B: Automatisch in der Cloud (empfohlen, fürs Handy)

1. Kostenloses Konto auf github.com anlegen → **New repository** (Typ *Public*: dann ist GitHub Pages kostenlos; die Seite enthält nur öffentliche Kursdaten).
2. Alle Dateien dieses Ordners hochladen (auch den Ordner `.github`).
3. **Settings → Pages**: Source „Deploy from a branch“, Branch `main`, Ordner `/docs`.
4. **Actions** → „Aktien-Screener“ → **Run workflow** (erster Lauf).
5. Danach läuft alles automatisch. Deine Seite: `https://DEINNAME.github.io/REPONAME/`

### Push-Nachrichten bei Indexänderungen
1. App **ntfy** installieren (iOS/Android, kostenlos).
2. In der App ein Thema abonnieren, z. B. `aktien-` + ein langer zufälliger Name (wirkt wie ein Passwort).
3. Im GitHub-Repo: **Settings → Secrets and variables → Actions → New secret**, Name `NTFY_TOPIC`, Wert = dein Thema.

---

## Hinweise
- Kursdaten: Yahoo Finance über `yfinance` (kostenlos, inoffiziell; selten fehlen einzelne Werte).
- Indexlisten: Wikipedia. Fällt eine Liste aus, wird der Index für diesen Lauf übersprungen.
- Indexänderungen „vollzogen“ werden ab dem 2. Lauf erkannt (Vergleich mit dem Vortag).
- Bedingung 3 steht ab dem 5. Handelstag im Januar für das ganze Jahr fest. Vorher steht dort „–“.
- Kurse sind nicht dividendenbereinigt (wie im normalen Chart). Keine Anlageberatung.
