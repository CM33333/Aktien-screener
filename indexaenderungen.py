"""
Indexänderungen für S&P 500, Nasdaq-100 und DAX erkennen.

Zwei Quellen:
  A) Mitgliederlisten: Vergleich der aktuellen Liste mit der zuletzt gespeicherten
     -> tatsächliche Aufnahmen / Herausnahmen (sobald die Liste aktualisiert ist).
  B) Ankündigungen: Nachrichten-Feed (Google News RSS) nach den typischen
     Pressemitteilungen von S&P Dow Jones Indices, Nasdaq und STOXX (DAX)
     -> erfährt Änderungen meist schon Tage vor dem Wirksamwerden.

Neue Funde werden optional per Push-Nachricht (ntfy.sh) gemeldet.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import html
import json
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (Aktien-Screener, privat)"}

# Suchanfragen + Filter, damit nur echte Indexankündigungen übrig bleiben
NEWS_SUCHEN = [
    {"index": "S&P 500", "sprache": "en",
     "q": '"set to join S&P 500" OR "join the S&P 500" OR "added to the S&P 500"',
     "filter": r"(set to join|join(s|ing)?|added to|to be added|replace[sd]?|remov).{0,40}S&P 500|S&P 500.{0,40}(join|add|replace|remov)"},
    {"index": "Nasdaq-100", "sprache": "en",
     "q": '"Nasdaq-100 Index" (join OR added OR removed OR reconstitution OR replace)',
     "filter": r"Nasdaq-100.{0,60}(join|add|remov|reconstitution|replace)|(join|add|remov|replace).{0,60}Nasdaq-100"},
    {"index": "DAX", "sprache": "de",
     "q": 'DAX (Aufnahme OR Aufsteiger OR Absteiger OR "steigt in den DAX" OR "fliegt aus dem DAX" OR Indexänderung)',
     "filter": r"(steigt|steigen|rückt|aufgenommen|Aufnahme|Aufstieg|Aufsteiger|Absteiger|fliegt|verlässt|muss).{0,40}\bDAX\b|\bDAX\b.{0,40}(Aufnahme|Aufstieg|Aufsteiger|Absteiger|Abstieg|aufgenommen|verlassen|Indexänderung)"},
    {"index": "DAX", "sprache": "en",
     "q": '"DAX" STOXX index review (join OR added OR replace OR deleted)',
     "filter": r"\bDAX\b.{0,60}(join|add|replace|delet|remov|review)|(join|add|replace|delet|remov).{0,60}\bDAX\b"},
]


# --------------------------------------------------------------------------
# Hilfsfunktionen
# --------------------------------------------------------------------------
def _lies(pfad: Path, standard):
    try:
        return json.loads(pfad.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return standard


def _schreib(pfad: Path, daten):
    pfad.write_text(json.dumps(daten, ensure_ascii=False, indent=1), encoding="utf-8")


def benachrichtige(titel: str, text: str):
    """Push-Nachricht über ntfy.sh, wenn NTFY_TOPIC gesetzt ist."""
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    print(f"[Meldung] {titel}: {text}")
    if not topic:
        return
    try:
        requests.post(f"https://ntfy.sh/{topic}", data=text.encode("utf-8"),
                      headers={"Title": titel.encode("utf-8"), "Tags": "chart_with_upwards_trend"},
                      timeout=20)
    except requests.RequestException as e:
        print(f"  Push fehlgeschlagen: {e}")


# --------------------------------------------------------------------------
# A) Mitgliederlisten vergleichen
# --------------------------------------------------------------------------
def pruefe_mitglieder(aktuell: dict[str, dict[str, str]], ordner: Path) -> list[dict]:
    """
    aktuell: {"S&P 500": {ticker: name, ...}, "Nasdaq-100": {...}, "DAX": {...}}
    Indizes, deren Liste nicht geladen werden konnte, fehlen einfach im dict.
    """
    snap_pfad = ordner / "mitglieder.json"
    log_pfad = ordner / "aenderungen.json"
    vorher = _lies(snap_pfad, {})
    log = _lies(log_pfad, [])
    heute = dt.datetime.now(ZoneInfo("Europe/Berlin")).date().isoformat()
    neu = []

    for idx, mitglieder in aktuell.items():
        alt = vorher.get(idx)
        if alt is None:  # erster Lauf für diesen Index: nur speichern
            vorher[idx] = mitglieder
            continue
        # Plausibilitätsschutz: kaputte Liste nicht als Massenänderung werten
        if len(mitglieder) < 0.9 * len(alt):
            print(f"  {idx}: Liste unplausibel kurz ({len(mitglieder)} statt {len(alt)}) – übersprungen")
            continue
        for t in sorted(set(mitglieder) - set(alt)):
            neu.append(dict(datum=heute, index=idx, art="aufgenommen", ticker=t, name=mitglieder[t]))
        for t in sorted(set(alt) - set(mitglieder)):
            neu.append(dict(datum=heute, index=idx, art="entfernt", ticker=t, name=alt[t]))
        vorher[idx] = mitglieder

    _schreib(snap_pfad, vorher)
    if neu:
        log = neu + log
        _schreib(log_pfad, log)
        for idx in sorted({n["index"] for n in neu}):
            teile = [f'{"+" if n["art"] == "aufgenommen" else "−"} {n["name"]} ({n["ticker"]})'
                     for n in neu if n["index"] == idx]
            benachrichtige(f"{idx}: Zusammensetzung geändert", "\n".join(teile))
    return neu


# --------------------------------------------------------------------------
# B) Ankündigungen aus Nachrichten
# --------------------------------------------------------------------------
def _rss(q: str, sprache: str) -> list[dict]:
    land = "DE" if sprache == "de" else "US"
    url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q + " when:14d")
           + f"&hl={sprache}-{land}&gl={land}&ceid={land}:{sprache}")
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    items = []
    for it in ET.fromstring(r.content).iter("item"):
        titel = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        quelle = (it.findtext("source") or "").strip()
        try:
            datum = email.utils.parsedate_to_datetime(it.findtext("pubDate")).date().isoformat()
        except (TypeError, ValueError):
            datum = dt.date.today().isoformat()
        items.append(dict(titel=titel, link=link, quelle=quelle, datum=datum))
    return items


def pruefe_meldungen(ordner: Path) -> list[dict]:
    pfad = ordner / "meldungen.json"
    bekannt = _lies(pfad, [])
    gesehen = {m["titel"].lower() for m in bekannt}
    erster_lauf = not bekannt
    neu = []
    for s in NEWS_SUCHEN:
        try:
            items = _rss(s["q"], s["sprache"])
        except Exception as e:  # Netzfehler o. Ä. -> nächster Lauf
            print(f"  Nachrichten {s['index']}: {e}")
            continue
        for it in items:
            if not re.search(s["filter"], it["titel"], re.IGNORECASE):
                continue
            key = it["titel"].lower()
            if key in gesehen:
                continue
            gesehen.add(key)
            it["index"] = s["index"]
            neu.append(it)

    if neu:
        neu.sort(key=lambda m: m["datum"], reverse=True)
        _schreib(pfad, (neu + bekannt)[:300])
        if not erster_lauf:  # beim allerersten Lauf keine Push-Flut
            for m in neu[:10]:
                benachrichtige(f"Indexänderung angekündigt? ({m['index']})",
                               f"{m['titel']}\n{m['link']}")
    return neu


# --------------------------------------------------------------------------
# Seite mit allen Änderungen
# --------------------------------------------------------------------------
def schreibe_seite(ordner: Path):
    log = _lies(ordner / "aenderungen.json", [])
    meld = _lies(ordner / "meldungen.json", [])
    stand = dt.datetime.now(ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y %H:%M")

    def zeile_log(a):
        farbe = "ok" if a["art"] == "aufgenommen" else "no"
        zeichen = "＋ aufgenommen" if a["art"] == "aufgenommen" else "− entfernt"
        return (f'<tr><td>{dt.date.fromisoformat(a["datum"]).strftime("%d.%m.%Y")}</td>'
                f'<td>{html.escape(a["index"])}</td><td class="{farbe}">{zeichen}</td>'
                f'<td><b>{html.escape(a["ticker"])}</b> {html.escape(a["name"])}</td></tr>')

    def zeile_meld(m):
        return (f'<li><span class="d">{dt.date.fromisoformat(m["datum"]).strftime("%d.%m.%Y")} · '
                f'{html.escape(m["index"])} · {html.escape(m["quelle"])}</span><br>'
                f'<a href="{html.escape(m["link"])}" target="_blank" rel="noopener">{html.escape(m["titel"])}</a></li>')

    log_html = "".join(zeile_log(a) for a in log[:100]) or '<tr><td colspan="4" class="na">Noch keine Änderungen erkannt (Vergleich startet ab dem zweiten Lauf).</td></tr>'
    meld_html = "".join(zeile_meld(m) for m in meld[:60]) or '<li class="na">Noch keine Meldungen.</li>'

    seite = f"""<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Indexänderungen</title>
<style>
 body{{font-family:-apple-system,Segoe UI,Roboto,sans-serif;margin:0;padding:12px;background:#f6f7f9;color:#1a1a1a}}
 h1{{font-size:1.25rem;margin:0 0 4px}} h2{{font-size:1.05rem;margin:20px 0 8px}}
 .meta,.d{{color:#666;font-size:.82rem}} a{{color:#1a73e8}}
 .box{{background:#fff;border-radius:8px;box-shadow:0 1px 3px #0002;overflow-x:auto}}
 table{{border-collapse:collapse;width:100%;font-size:.88rem}} td{{padding:7px 8px;border-bottom:1px solid #eee}}
 ul{{list-style:none;margin:0;padding:0}} li{{padding:9px 10px;border-bottom:1px solid #eee;font-size:.9rem}}
 .ok{{color:#0a8a2e;font-weight:600}} .no{{color:#c62828;font-weight:600}} .na{{color:#999}}
</style></head><body>
<h1>Indexänderungen</h1><div class="meta">Stand: {stand} · <a href="index.html">← zum Screener</a></div>
<h2>Angekündigte Änderungen (Meldungen)</h2>
<div class="meta" style="margin-bottom:6px">Automatisch gefundene Nachrichten der letzten Tage – bitte im Artikel prüfen, welche Aktie wann wirksam rein/raus geht.</div>
<div class="box"><ul>{meld_html}</ul></div>
<h2>Vollzogene Änderungen (laut Mitgliederliste)</h2>
<div class="box"><table>{log_html}</table></div>
</body></html>"""
    (ordner / "aenderungen.html").write_text(seite, encoding="utf-8")
