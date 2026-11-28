#!/usr/bin/env python3
"""
Aktien-Screener: S&P 500, Nasdaq-100 und DAX

Prüft für jede Aktie tagesaktuell drei Bedingungen:
  1. Schlusskurs > 200-Tage-Linie (einfacher Durchschnitt der letzten 200 Schlusskurse)
  2. Schlusskurs > Schlusskurs des Vorjahres (letzter Handelstag des Vorjahres)
  3. Positive erste 5 Handelstage: Schlusskurs am 5. Handelstag des Jahres
     > Schlusskurs des Vorjahres

Ergebnis: docs/index.html (filterbare Tabelle), docs/ergebnis.csv
und docs/aenderungen.html (Indexaufnahmen/-herausnahmen, siehe indexaenderungen.py)

Aufruf:  python screener.py                 -> alles
         python screener.py --nur-meldungen -> nur Ankündigungen prüfen (schnell)
"""

from __future__ import annotations

import datetime as dt
import html
import io
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")

import pandas as pd
import requests

import indexaenderungen as ia

try:
    import yfinance as yf
except ImportError:  # erlaubt Tests der Rechenlogik ohne yfinance
    yf = None

AUSGABE = Path(__file__).parent / "docs"  # "docs" = Ordner für GitHub Pages
HEADERS = {"User-Agent": "Mozilla/5.0 (Aktien-Screener, privat)"}

QUELLEN = {
    "S&P 500": "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
    "Nasdaq-100": "https://en.wikipedia.org/wiki/Nasdaq-100",
    "DAX": "https://en.wikipedia.org/wiki/DAX",
}


# --------------------------------------------------------------------------
# 1) Index-Mitglieder laden
# --------------------------------------------------------------------------
def _tabellen(url: str) -> list[pd.DataFrame]:
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    return pd.read_html(io.StringIO(r.text))


def _finde_tabelle(tabellen, spalten_kandidaten, min_zeilen):
    for t in tabellen:
        if isinstance(t.columns, pd.MultiIndex):
            t.columns = [c[-1] for c in t.columns]
        cols = {str(c).strip(): c for c in t.columns}
        for ticker_spalte in spalten_kandidaten:
            if ticker_spalte in cols and len(t) >= min_zeilen:
                return t, cols[ticker_spalte]
    raise RuntimeError("Konstituenten-Tabelle nicht gefunden")


def _name_spalte(t):
    for c in t.columns:
        if str(c).strip() in ("Security", "Company", "Name", "Unternehmen"):
            return c
    return None


def _nasdaq100_api() -> dict[str, str]:
    """Offizielle Liste von nasdaq.com (JSON)."""
    r = requests.get(
        "https://api.nasdaq.com/api/quote/list-type/nasdaq100",
        headers={**HEADERS, "Accept": "application/json, text/plain, */*",
                 "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"},
        timeout=30,
    )
    r.raise_for_status()
    daten = r.json()["data"]
    zeilen = (daten.get("data") or daten).get("rows") or []
    erg = {str(z["symbol"]).strip().upper().replace(".", "-"): str(z.get("companyName", z["symbol"])).strip()
           for z in zeilen if z.get("symbol")}
    if len(erg) < 90:
        raise RuntimeError(f"nur {len(erg)} Einträge von nasdaq.com")
    return erg


def _aus_wikipedia(url, ticker_spalten, min_zeilen, dax=False) -> dict[str, str]:
    t, col = _finde_tabelle(_tabellen(url), ticker_spalten, min_zeilen)
    nc = _name_spalte(t)
    erg = {}
    for _, r in t.iterrows():
        sym = str(r[col]).strip().upper()
        if not sym or sym == "NAN":
            continue
        if dax:
            if not sym.endswith(".DE"):
                sym = sym.split(".")[0] + ".DE"
        else:
            sym = sym.replace(".", "-")  # BRK.B -> BRK-B
        erg[sym] = str(r[nc]) if nc is not None else sym
    return erg


def _lade_index(idx: str) -> dict[str, str]:
    """Gibt {ticker (Yahoo-Format): name} für einen Index zurück."""
    if idx == "S&P 500":
        return _aus_wikipedia(QUELLEN[idx], ["Symbol"], 400)
    if idx == "DAX":
        return _aus_wikipedia(QUELLEN[idx], ["Ticker", "Ticker symbol", "Symbol"], 35, dax=True)
    # Nasdaq-100: mehrere Quellen nacheinander probieren
    fehler = []
    for quelle in (
        _nasdaq100_api,
        lambda: _aus_wikipedia("https://de.wikipedia.org/wiki/Nasdaq-100", ["Symbol", "Ticker", "Kürzel"], 90),
        lambda: _aus_wikipedia(QUELLEN[idx], ["Ticker", "Symbol"], 90),
    ):
        try:
            return quelle()
        except Exception as e:
            fehler.append(str(e)[:120])
    raise RuntimeError(" | ".join(fehler))


def lade_mitglieder() -> tuple[pd.DataFrame, dict[str, dict[str, str]]]:
    """DataFrame (ticker, name, index) + Rohlisten je Index (für Änderungsvergleich)."""
    je_index = {}
    for idx in QUELLEN:
        try:
            je_index[idx] = _lade_index(idx)
            print(f"  {idx}: {len(je_index[idx])} Aktien")
        except Exception as e:
            print(f"  {idx}: Liste konnte nicht geladen werden ({e}) – wird übersprungen")
    zeilen = [(t, n, idx) for idx, d in je_index.items() for t, n in d.items()]
    df = pd.DataFrame(zeilen, columns=["ticker", "name", "index"])
    # Aktien in S&P 500 UND Nasdaq-100 zu einer Zeile zusammenfassen
    df = (
        df.groupby("ticker", as_index=False)
        .agg(name=("name", "first"), index=("index", lambda s: ", ".join(sorted(set(s)))))
    )
    return df, je_index


# --------------------------------------------------------------------------
# 2) Kurse laden
# --------------------------------------------------------------------------
def lade_kurse(tickers: list[str], heute: dt.date) -> pd.DataFrame:
    """Schlusskurse (Spalten = Ticker) ab 1. Januar des Vorjahres."""
    if yf is None:
        sys.exit("Bitte zuerst installieren:  pip install -r requirements.txt")
    start = dt.date(heute.year - 1, 1, 1)
    daten = yf.download(
        tickers,
        start=start.isoformat(),
        end=(heute + dt.timedelta(days=1)).isoformat(),
        auto_adjust=False,  # echte Schlusskurse, wie im Chart (nicht dividendenbereinigt)
        group_by="column",
        progress=False,
        threads=True,
    )
    close = daten["Close"]
    if isinstance(close, pd.Series):
        close = close.to_frame(tickers[0])
    return close


# --------------------------------------------------------------------------
# 3) Bedingungen prüfen
# --------------------------------------------------------------------------
def bewerte(serie: pd.Series, jahr: int) -> dict:
    """Bewertet eine Schlusskurs-Serie (Index = Datum). Fehlende Werte = None."""
    s = serie.dropna()
    s.index = pd.to_datetime(s.index)
    erg = dict(datum=None, kurs=None, sma200=None, vorjahr=None, tag5=None,
               b1=None, b2=None, b3=None, abst_sma=None, ytd=None, erste5=None)
    if s.empty:
        return erg

    erg["datum"] = s.index[-1].date()
    erg["kurs"] = float(s.iloc[-1])

    if len(s) >= 200:
        erg["sma200"] = float(s.iloc[-200:].mean())
        erg["b1"] = erg["kurs"] > erg["sma200"]
        erg["abst_sma"] = erg["kurs"] / erg["sma200"] - 1

    vorjahr = s[s.index.year < jahr]
    if not vorjahr.empty:
        erg["vorjahr"] = float(vorjahr.iloc[-1])
        erg["b2"] = erg["kurs"] > erg["vorjahr"]
        erg["ytd"] = erg["kurs"] / erg["vorjahr"] - 1

        dieses_jahr = s[s.index.year == jahr]
        if len(dieses_jahr) >= 5:
            erg["tag5"] = float(dieses_jahr.iloc[4])
            erg["b3"] = erg["tag5"] > erg["vorjahr"]
            erg["erste5"] = erg["tag5"] / erg["vorjahr"] - 1
    return erg


def screene(mitglieder: pd.DataFrame, kurse: pd.DataFrame, jahr: int) -> pd.DataFrame:
    zeilen = []
    for _, m in mitglieder.iterrows():
        serie = kurse[m.ticker] if m.ticker in kurse.columns else pd.Series(dtype=float)
        e = bewerte(serie, jahr)
        e.update(ticker=m.ticker, name=m["name"], index=m["index"])
        e["alle3"] = bool(e["b1"] and e["b2"] and e["b3"])
        zeilen.append(e)
    df = pd.DataFrame(zeilen)
    return df.sort_values(["alle3", "ytd"], ascending=[False, False], na_position="last")


# --------------------------------------------------------------------------
# Verlauf: Welche Aktien sind seit dem letzten Börsentag neu dabei?
# --------------------------------------------------------------------------
def vergleiche_mit_vortag(df: pd.DataFrame, ordner: Path) -> dict:
    """
    Speichert je Kursdatum die Ticker mit allen 3 Haken (docs/verlauf.json)
    und vergleicht mit dem letzten früheren Börsentag.
    Mehrere Läufe am selben Tag überschreiben nur den Eintrag dieses Tages.
    """
    pfad = ordner / "verlauf.json"
    try:
        verlauf = json.loads(pfad.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        verlauf = {}
    daten = df["datum"].dropna()
    if daten.empty:
        return {"neu": set(), "raus": set(), "vortag": None}
    stichtag = max(daten).isoformat()
    heute = sorted(df.loc[df.alle3, "ticker"].tolist())
    verlauf[stichtag] = heute
    verlauf = dict(sorted(verlauf.items())[-60:])  # ca. 3 Monate aufheben
    pfad.write_text(json.dumps(verlauf, ensure_ascii=False, indent=1), encoding="utf-8")

    frueher = [d for d in verlauf if d < stichtag]
    if not frueher:
        return {"neu": set(), "raus": set(), "vortag": None}
    vortag = frueher[-1]
    alt = set(verlauf[vortag])
    return {"neu": set(heute) - alt, "raus": alt - set(heute), "vortag": vortag}


# --------------------------------------------------------------------------
# 4) Ausgabe
# --------------------------------------------------------------------------
def _pct(x):
    return "" if x is None or pd.isna(x) else f"{x*100:+.1f} %".replace(".", ",")


def _num(x):
    return "" if x is None or pd.isna(x) else f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _zelle(ok, wert):
    """Haken/Kreuz mit Prozentwert darunter; data-v = Wert zum Sortieren."""
    v = wert if wert is not None and pd.notna(wert) else -9
    if ok is None or pd.isna(ok):
        return f'<td data-v="{v}"><span class="b na">–</span></td>'
    klasse, zeichen = ("ok", "✓") if ok else ("no", "✕")
    return f'<td data-v="{v}"><span class="b {klasse}">{zeichen}</span><br><small>{_pct(wert)}</small></td>'


def schreibe_html(df: pd.DataFrame, jahr: int, stand: str, pfad: Path, vgl: dict | None = None):
    vgl = vgl or {"neu": set(), "raus": set(), "vortag": None}
    n_alle = int(df["alle3"].sum())
    namen = dict(zip(df.ticker, df.name))

    def liste(ticker):
        return ", ".join(f"<b>{html.escape(t)}</b> <small>{html.escape(namen.get(t, ''))}</small>"
                         for t in sorted(ticker)) or "<small>keine</small>"

    if vgl["vortag"]:
        vt = dt.date.fromisoformat(vgl["vortag"]).strftime("%d.%m.%Y")
        kasten = (f'<div class="neu-box"><div><span class="tag">NEU</span> Seit {vt} neu mit allen 3 Haken '
                  f'({len(vgl["neu"])}):<br>{liste(vgl["neu"])}</div>'
                  f'<div style="margin-top:8px"><span class="tag raus">RAUS</span> Seit {vt} nicht mehr dabei '
                  f'({len(vgl["raus"])}):<br>{liste(vgl["raus"])}</div></div>')
    else:
        kasten = ('<div class="neu-box"><small>Neuzugänge werden ab dem nächsten Börsentag angezeigt '
                  '(Vergleich mit dem Vortag).</small></div>')
    zeilen = []
    for _, r in df.iterrows():
        idx = html.escape(r["index"])
        kurs = _num(r.kurs)
        waehrung = "€" if str(r.ticker).endswith(".DE") else "$"
        zeilen.append(
            f'<tr data-idx="{idx}" data-alle="{int(r.alle3)}" data-neu="{int(r.ticker in vgl["neu"])}">'
            f'<td data-v="{html.escape(r.ticker)}"><b>{html.escape(r.ticker)}</b>{' <span class="tag">NEU</span>' if r.ticker in vgl["neu"] else ''} <span class="k">{kurs} {waehrung if kurs else ""}</span>'
            f'<br><small>{html.escape(r["name"])}</small><br><small class="i">{idx}</small></td>'
            f'{_zelle(r.b1, r.abst_sma)}{_zelle(r.b2, r.ytd)}{_zelle(r.b3, r.erste5)}'
            "</tr>"
        )
    seite = f"""<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Screener">
<title>Aktien-Screener</title>
<style>
 body{{font-family:-apple-system,Segoe UI,Roboto,sans-serif;margin:0;padding:12px;background:#f6f7f9;color:#1a1a1a}}
 h1{{font-size:1.2rem;margin:0 0 4px}} .meta{{color:#666;font-size:.85rem;margin-bottom:12px}}
 .filter{{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}}
 .filter button{{border:1px solid #ccc;background:#fff;border-radius:16px;padding:6px 12px;font-size:.9rem;color:#1a1a1a}}
 .filter button.aktiv{{background:#1a73e8;color:#fff;border-color:#1a73e8}}
 .wrap{{background:#fff;border-radius:8px;box-shadow:0 1px 3px #0002}}
 table{{border-collapse:collapse;width:100%;font-size:.9rem;table-layout:fixed}}
 th,td{{padding:8px 6px;border-bottom:1px solid #eee;vertical-align:middle}}
 th:first-child,td:first-child{{width:46%;text-align:left;word-wrap:break-word}}
 th{{background:#fafafa;cursor:pointer;position:sticky;top:0;font-weight:600;font-size:.8rem;text-align:center}}
 td{{text-align:center}} small{{color:#777;font-weight:400}} .i{{color:#1a73e8;font-size:.72rem}}
 .k{{color:#444;font-size:.82rem;white-space:nowrap}}
 .b{{display:inline-block;width:22px;height:22px;line-height:22px;border-radius:50%;color:#fff;font-weight:700;font-size:.85rem}}
 .b.ok{{background:#1e9e45}} .b.no{{background:#d93025}} .b.na{{background:#ddd;color:#777}}
 .tag{{display:inline-block;background:#1a73e8;color:#fff;font-size:.65rem;font-weight:700;padding:2px 6px;border-radius:8px;vertical-align:middle}}
 .tag.raus{{background:#888}}
 .neu-box{{background:#fff;border-left:4px solid #1a73e8;border-radius:8px;padding:10px 12px;margin-bottom:12px;font-size:.88rem;line-height:1.5;box-shadow:0 1px 3px #0002}}
 tr[data-alle="1"]{{background:#f0faf3}}
 #anz{{font-size:.85rem;color:#444;margin:4px 0 8px}}
</style></head><body>
<h1>Aktien-Screener</h1>
<div class="meta">S&amp;P 500 · Nasdaq-100 · DAX · Stand {stand}<br>{n_alle} von {len(df)} Aktien erfüllen alle 3 Bedingungen · <a href="aenderungen.html">Indexänderungen →</a></div>
{kasten}
<div class="filter" id="f-alle">
 <button data-v="1" class="aktiv">Alle 3 erfüllt</button><button data-v="neu">Nur neue</button><button data-v="0">Alle Aktien</button>
</div>
<div class="filter" id="f-idx">
 <button data-v="" class="aktiv">Alle</button><button data-v="S&amp;P 500">S&amp;P 500</button>
 <button data-v="Nasdaq-100">Nasdaq-100</button><button data-v="DAX">DAX</button>
</div>
<div id="anz"></div>
<div class="wrap"><table id="t"><thead><tr>
 <th>Aktie</th><th>200 T</th><th>Vorjahr</th><th>5 Tage</th>
</tr></thead><tbody>
{''.join(zeilen)}
</tbody></table></div>
<p class="meta">Prozentwerte: Abstand zur 200‑Tage‑Linie · Entwicklung seit Vorjahresschluss (letzter Handelstag {jahr-1}) ·
Entwicklung bis zum 5. Handelstag {jahr}. Tippen auf eine Spaltenüberschrift sortiert. Kurse in USD bzw. EUR, nicht dividendenbereinigt.
Daten: Yahoo Finance. Keine Anlageberatung.</p>
<script>
 const st={{alle:"1",idx:""}};
 function zeige(){{let n=0;document.querySelectorAll("#t tbody tr").forEach(tr=>{{
   const ok=(st.alle==="0"||(st.alle==="neu"?tr.dataset.neu==="1":tr.dataset.alle==="1"))&&(!st.idx||tr.dataset.idx.split(", ").includes(st.idx));
   tr.style.display=ok?"":"none"; if(ok)n++;}});
   document.getElementById("anz").textContent=n+" Aktien angezeigt";}}
 [["f-alle","alle"],["f-idx","idx"]].forEach(([id,k])=>document.querySelectorAll("#"+id+" button").forEach(b=>b.onclick=()=>{{
   document.querySelectorAll("#"+id+" button").forEach(x=>x.classList.remove("aktiv"));b.classList.add("aktiv");st[k]=b.dataset.v;zeige();}}));
 document.querySelectorAll("#t th").forEach((th,i)=>{{let asc=i===0;th.onclick=()=>{{
   const tb=document.querySelector("#t tbody");const rows=[...tb.rows];
   rows.sort((a,b)=>{{const vx=a.cells[i].dataset.v,vy=b.cells[i].dataset.v;
     const nx=parseFloat(vx),ny=parseFloat(vy);
     const c=(!isNaN(nx)&&!isNaN(ny))?nx-ny:String(vx).localeCompare(vy);return asc?c:-c;}});
   rows.forEach(r=>tb.appendChild(r));asc=!asc;}};}});
 zeige();
</script></body></html>"""
    pfad.write_text(seite, encoding="utf-8")


def schreibe_csv(df: pd.DataFrame, pfad: Path):
    aus = df.rename(columns={
        "b1": "ueber_200T", "b2": "ueber_vorjahr", "b3": "erste5_positiv",
        "alle3": "alle_3_erfuellt", "abst_sma": "abstand_200T", "ytd": "ytd_perf",
        "erste5": "erste5_perf", "tag5": "kurs_tag5", "vorjahr": "kurs_vorjahr",
    })
    spalten = ["ticker", "name", "index", "datum", "kurs", "sma200", "ueber_200T",
               "abstand_200T", "kurs_vorjahr", "ueber_vorjahr", "ytd_perf",
               "kurs_tag5", "erste5_positiv", "erste5_perf", "alle_3_erfuellt"]
    aus[spalten].to_csv(pfad, index=False, sep=";", decimal=",", encoding="utf-8-sig")


# --------------------------------------------------------------------------
def main():
    AUSGABE.mkdir(exist_ok=True)
    if "--nur-meldungen" in sys.argv:
        print("Prüfe Ankündigungen von Indexänderungen ...")
        neu = ia.pruefe_meldungen(AUSGABE)
        ia.schreibe_seite(AUSGABE)
        print(f"Fertig: {len(neu)} neue Meldung(en).")
        return

    heute = dt.datetime.now(BERLIN).date()
    jahr = heute.year
    print("Lade Index-Mitglieder ...")
    mitglieder, je_index = lade_mitglieder()
    if mitglieder.empty:
        sys.exit("Keine Indexlisten geladen – Internetverbindung prüfen.")
    print("Vergleiche Zusammensetzung mit letztem Lauf ...")
    ia.pruefe_mitglieder(je_index, AUSGABE)
    ia.pruefe_meldungen(AUSGABE)
    ia.schreibe_seite(AUSGABE)

    print(f"Lade Kurse für {len(mitglieder)} Aktien von Yahoo Finance (1–3 Minuten) ...")
    kurse = lade_kurse(mitglieder.ticker.tolist(), heute)
    df = screene(mitglieder, kurse, jahr)

    fehlend = df[df.kurs.isna()].ticker.tolist()
    if fehlend:
        print(f"  Keine Kurse für {len(fehlend)} Ticker: {', '.join(fehlend[:20])}")

    vgl = vergleiche_mit_vortag(df, AUSGABE)
    if vgl["vortag"] and (vgl["neu"] or vgl["raus"]):
        namen = dict(zip(df.ticker, df.name))
        teile = []
        if vgl["neu"]:
            teile.append("NEU: " + ", ".join(f"{t} ({namen.get(t, '')})" for t in sorted(vgl["neu"])))
        if vgl["raus"]:
            teile.append("RAUS: " + ", ".join(sorted(vgl["raus"])))
        ia.benachrichtige(f"Screener: {len(vgl['neu'])} neu, {len(vgl['raus'])} raus", "\n\n".join(teile))

    stand = dt.datetime.now(BERLIN).strftime("%d.%m.%Y %H:%M")
    schreibe_html(df, jahr, stand, AUSGABE / "index.html", vgl)
    schreibe_csv(df, AUSGABE / "ergebnis.csv")
    print(f"Fertig: {int(df.alle3.sum())} von {len(df)} Aktien erfüllen alle 3 Bedingungen.")
    print(f"Ergebnis: {(AUSGABE / 'index.html').resolve()}")


if __name__ == "__main__":
    main()
