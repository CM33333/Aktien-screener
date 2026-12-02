#!/usr/bin/env python3
"""
Aktien-Screener: S&P 500, Nasdaq-100 und DAX

Prüft für jede Aktie tagesaktuell drei Bedingungen:
  1. Schlusskurs > 200-Tage-Linie (einfacher Durchschnitt der letzten 200 Schlusskurse)
  2. Schlusskurs > Schlusskurs des Vorjahres (letzter Handelstag des Vorjahres)
  3. Positive erste 5 Handelstage: Schlusskurs am 5. Handelstag des Jahres
     > Schlusskurs des Vorjahres
     (Jahreswechsel: bis der 5. Handelstag des neuen Jahres feststeht,
      gilt das 5-Tage-Ergebnis des Vorjahres weiter)

Zusätzlich: Marktübersicht (S&P 500, Nasdaq-100, DAX, EUR/USD, Gold, Silber),
Tage in Folge mit allen 3 Haken, nächste Quartalszahlen, TradingView-Links,
Favoriten (im Browser gespeichert).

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
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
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

# Marktübersicht: (Yahoo-Ticker, Anzeigename, TradingView-Symbol, Nachkommastellen)
MARKT = [
    ("^GSPC", "S&P 500", "SP:SPX", 2),
    ("^NDX", "Nasdaq-100", "NASDAQ:NDX", 2),
    ("^GDAXI", "DAX", "XETR:DAX", 2),
    ("EURUSD=X", "EUR/USD", "FX:EURUSD", 4),
    ("GC=F", "Gold", "TVC:GOLD", 2),
    ("SI=F", "Silber", "TVC:SILVER", 2),
]
ZAHLEN_WARNUNG_TAGE = 15  # Zeile gelb, wenn Quartalszahlen in höchstens so vielen Tagen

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
    """Schlusskurse (Spalten = Ticker) ab 1. Januar vor zwei Jahren."""
    if yf is None:
        sys.exit("Bitte zuerst installieren:  pip install -r requirements.txt")
    start = dt.date(heute.year - 2, 1, 1)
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
# 3) Bedingungen prüfen (für jeden Tag, damit auch "Tage in Folge" stimmt)
# --------------------------------------------------------------------------
def taegliche_bedingungen(s: pd.Series) -> pd.DataFrame:
    """
    Für jeden Handelstag: b1, b2, b3 (True/False/NaN) plus Hilfswerte.
    s: bereinigte Schlusskurse mit DatetimeIndex.
    """
    jahre = pd.Series(s.index.year, index=s.index)
    sma = s.rolling(200).mean()

    jahresschluss = s.groupby(jahre).last()            # letzter Kurs je Jahr
    vj = jahre.map(lambda y: jahresschluss.get(y - 1, float("nan")))

    tag5 = s.groupby(jahre).apply(lambda x: x.iloc[4] if len(x) >= 5 else float("nan"))
    perf5 = {y: tag5[y] / jahresschluss[y - 1] - 1
             for y in tag5.index if (y - 1) in jahresschluss.index and pd.notna(tag5[y])}

    nr = s.groupby(jahre).cumcount()                   # 0 = erster Handelstag des Jahres
    # vor dem 5. Handelstag gilt das Ergebnis des Vorjahres
    jahr_5t = jahre.where(nr >= 4, jahre - 1)
    e5 = jahr_5t.map(lambda y: perf5.get(y, float("nan")))

    def bed(werte, bedingung):
        return bedingung.where(werte.notna())

    out = pd.DataFrame({
        "kurs": s, "sma200": sma, "vorjahr": vj, "erste5": e5,
        "b1": bed(sma, s > sma), "b2": bed(vj, s > vj), "b3": bed(e5, e5 > 0),
        "e5_vorjahr": nr < 4, "jahr_5t": jahr_5t,
    })
    out["alle3"] = (out.b1 == True) & (out.b2 == True) & (out.b3 == True)  # noqa: E712
    return out


def bewerte(serie: pd.Series, jahr: int | None = None) -> dict:
    """Bewertet eine Schlusskurs-Serie zum letzten verfügbaren Tag."""
    s = serie.dropna()
    s.index = pd.to_datetime(s.index)
    erg = dict(datum=None, kurs=None, sma200=None, vorjahr=None, b1=None, b2=None, b3=None,
               abst_sma=None, ytd=None, erste5=None, e5_vorjahr=False, jahr_5t=None, serie=0)
    if s.empty:
        return erg
    t = taegliche_bedingungen(s)
    z = t.iloc[-1]

    def wert(x):
        return None if pd.isna(x) else x

    erg.update(
        datum=s.index[-1].date(), kurs=float(z.kurs), sma200=wert(z.sma200), vorjahr=wert(z.vorjahr),
        b1=wert(z.b1), b2=wert(z.b2), b3=wert(z.b3), erste5=wert(z.erste5),
        e5_vorjahr=bool(z.e5_vorjahr), jahr_5t=int(z.jahr_5t),
    )
    if erg["sma200"]:
        erg["abst_sma"] = erg["kurs"] / erg["sma200"] - 1
    if erg["vorjahr"]:
        erg["ytd"] = erg["kurs"] / erg["vorjahr"] - 1
    # Tage in Folge mit allen 3 Haken (bis heute)
    a = t.alle3.values
    n = 0
    for x in a[::-1]:
        if not x:
            break
        n += 1
    erg["serie"] = n
    return erg


def screene(mitglieder: pd.DataFrame, kurse: pd.DataFrame, jahr: int | None = None) -> pd.DataFrame:
    zeilen = []
    for _, m in mitglieder.iterrows():
        serie = kurse[m.ticker] if m.ticker in kurse.columns else pd.Series(dtype=float)
        e = bewerte(serie)
        e.update(ticker=m.ticker, name=m["name"], index=m["index"])
        e["alle3"] = bool(e["b1"] and e["b2"] and e["b3"])
        zeilen.append(e)
    df = pd.DataFrame(zeilen)
    return df.sort_values(["alle3", "ytd"], ascending=[False, False], na_position="last")


# --------------------------------------------------------------------------
# Quartalszahlen (Termine werden zwischengespeichert, damit es schnell bleibt)
# --------------------------------------------------------------------------
def _termin_von_yahoo(ticker: str, heute: dt.date):
    cal = yf.Ticker(ticker).calendar
    werte = []
    if isinstance(cal, dict):
        v = cal.get("Earnings Date")
        werte = v if isinstance(v, (list, tuple)) else ([v] if v is not None else [])
    elif isinstance(cal, pd.DataFrame) and "Earnings Date" in cal.index:
        werte = list(cal.loc["Earnings Date"].values)
    daten = []
    for w in werte:
        try:
            daten.append(pd.Timestamp(w).date())
        except (ValueError, TypeError):
            pass
    zukunft = sorted(d for d in daten if d >= heute)
    return zukunft[0].isoformat() if zukunft else None


def lade_quartalszahlen(tickers: list[str], ordner: Path, heute: dt.date) -> dict[str, str | None]:
    pfad = ordner / "quartalszahlen.json"
    try:
        cache = json.loads(pfad.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        cache = {}

    def veraltet(t):
        e = cache.get(t)
        if not e:
            return True
        if e.get("datum") and e["datum"] < heute.isoformat():
            return True
        return (heute - dt.date.fromisoformat(e["abgerufen"])).days >= 7

    offen = [t for t in tickers if veraltet(t)]
    if offen and yf is not None:
        print(f"  Quartalszahlen-Termine für {len(offen)} Aktien abrufen ...")

        def hole(t):
            try:
                return t, _termin_von_yahoo(t, heute), True
            except Exception:
                return t, None, False

        with ThreadPoolExecutor(max_workers=8) as ex:
            for t, datum, ok in ex.map(hole, offen):
                if ok:
                    cache[t] = {"datum": datum, "abgerufen": heute.isoformat()}
        pfad.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    return {t: (cache.get(t) or {}).get("datum") for t in tickers}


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


def _num(x, stellen=2):
    if x is None or pd.isna(x):
        return ""
    return f"{x:,.{stellen}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def tv_link(ticker: str, tv_symbol: str | None = None) -> str:
    """Link zum TradingView-Chart (öffnet die TradingView-App, falls installiert)."""
    if not tv_symbol:
        if ticker.endswith(".DE"):
            tv_symbol = "XETR:" + ticker[:-3]
        else:
            tv_symbol = ticker.replace("-", ".")  # BRK-B -> BRK.B
    return "https://de.tradingview.com/chart/?symbol=" + urllib.parse.quote(tv_symbol, safe="")


def _zelle(ok, wert, zusatz=""):
    """Symbol mit Prozentwert darunter; data-v = Wert zum Sortieren."""
    v = wert if wert is not None and pd.notna(wert) else -9
    if ok is None or pd.isna(ok):
        return f'<td data-v="{v}"><span class="b na">–</span></td>'
    klasse, zeichen = ("ok", "✓") if ok else ("no", "✕")
    return f'<td data-v="{v}"><span class="b {klasse}">{zeichen}</span><br><small>{_pct(wert)}{zusatz}</small></td>'


def _symbol(ok):
    if ok is None or pd.isna(ok):
        return '<span class="b s na">–</span>'
    return '<span class="b s ok">✓</span>' if ok else '<span class="b s no">✕</span>'


def _tage(n):
    return "1 Tag" if n == 1 else f"{n} Tagen"


def markt_karten(markt: list[dict]) -> str:
    karten = []
    for m in markt:
        if m["kurs"] is None:
            continue
        serie = (f'<div class="serie">✓ alle 3 seit {_tage(m["serie"])}</div>' if m["alle3"]
                 else '<div class="serie nein">nicht alle 3 erfüllt</div>')
        vj = f' <small>({m["jahr_5t"]})</small>' if m["e5_vorjahr"] else ""
        karten.append(
            f'<a class="karte{" gruen" if m["alle3"] else ""}" href="{tv_link("", m["tv"])}" target="_blank" rel="noopener">'
            f'<div class="kn">{html.escape(m["anzeige"])}</div><div class="kk">{_num(m["kurs"], m["stellen"])}</div>'
            f'<div class="kz"><span>{_symbol(m["b1"])}<br>200T<br><small>{_pct(m["abst_sma"])}</small></span>'
            f'<span>{_symbol(m["b2"])}<br>VJ<br><small>{_pct(m["ytd"])}</small></span>'
            f'<span>{_symbol(m["b3"])}<br>5T{vj}<br><small>{_pct(m["erste5"])}</small></span></div>'
            f'{serie}</a>'
        )
    return '<div class="markt">' + "".join(karten) + "</div>"


def schreibe_html(df: pd.DataFrame, jahr: int, stand: str, pfad: Path, vgl: dict | None = None,
                  markt: list[dict] | None = None, heute: dt.date | None = None):
    vgl = vgl or {"neu": set(), "raus": set(), "vortag": None}
    heute = heute or dt.date.today()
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
        t = html.escape(r.ticker)
        kurs = _num(r.kurs)
        waehrung = "€" if str(r.ticker).endswith(".DE") else "$"
        neu = r.ticker in vgl["neu"]

        # Quartalszahlen
        zahlen_html, gelb = "", False
        zd = r.get("zahlen")
        if isinstance(zd, str) and zd:
            d = dt.date.fromisoformat(zd)
            tage = (d - heute).days
            gelb = 0 <= tage <= ZAHLEN_WARNUNG_TAGE
            wann = "heute" if tage == 0 else ("morgen" if tage == 1 else f"in {tage} T.")
            zahlen_html = f'<br><small class="z">📅 Zahlen {d.strftime("%d.%m.%Y")} ({wann})</small>'

        serie_html = (f'<br><small class="se">✓ alle 3 seit {_tage(r.serie)}</small>' if r.alle3 else "")
        vj = f' <small>({r.jahr_5t})</small>' if r.e5_vorjahr and pd.notna(r.jahr_5t) else ""
        zeilen.append(
            f'<tr data-t="{t}" data-idx="{idx}" data-alle="{int(r.alle3)}" data-neu="{int(neu)}"'
            f'{" class=gelb" if gelb else ""}>'
            f'<td data-v="{int(r.serie)}"><button class="herz" data-t="{t}" aria-label="Favorit">♡</button>'
            f'<a class="tv" href="{tv_link(r.ticker)}" target="_blank" rel="noopener"><b>{t}</b></a>'
            f'{" <span class=tag>NEU</span>" if neu else ""} <span class="k">{kurs} {waehrung if kurs else ""}</span>'
            f'<br><small>{html.escape(r["name"])}</small><br><small class="i">{idx}</small>'
            f'{serie_html}{zahlen_html}</td>'
            f'{_zelle(r.b1, r.abst_sma)}{_zelle(r.b2, r.ytd)}{_zelle(r.b3, r.erste5, vj)}'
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
 h1{{font-size:1.2rem;margin:0 0 4px}} h2{{font-size:1rem;margin:14px 0 8px}}
 .meta{{color:#666;font-size:.85rem;margin-bottom:12px}}
 .markt{{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:14px}}
 .karte{{display:block;background:#fff;border-radius:10px;padding:9px 10px;box-shadow:0 1px 3px #0002;color:inherit;text-decoration:none;border-top:4px solid #ccc}}
 .karte.gruen{{border-top-color:#1e9e45}}
 .kn{{font-weight:700;font-size:.9rem}} .kk{{font-size:.85rem;color:#444;margin-bottom:6px}}
 .kz{{display:flex;justify-content:space-between;text-align:center;font-size:.7rem;color:#555;line-height:1.35}}
 .kz small{{font-size:.68rem}}
 .serie{{font-size:.72rem;color:#1e9e45;font-weight:600;margin-top:6px}} .serie.nein{{color:#999;font-weight:400}}
 .filter{{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}}
 .filter button{{border:1px solid #ccc;background:#fff;border-radius:16px;padding:6px 12px;font-size:.9rem;color:#1a1a1a}}
 .filter button.aktiv{{background:#1a73e8;color:#fff;border-color:#1a73e8}}
 .wrap{{background:#fff;border-radius:8px;box-shadow:0 1px 3px #0002}}
 table{{border-collapse:collapse;width:100%;font-size:.9rem;table-layout:fixed}}
 th,td{{padding:8px 6px;border-bottom:1px solid #eee;vertical-align:middle}}
 th:first-child,td:first-child{{width:48%;text-align:left;word-wrap:break-word}}
 th{{background:#fafafa;cursor:pointer;position:sticky;top:0;font-weight:600;font-size:.8rem;text-align:center;z-index:1}}
 td{{text-align:center}} small{{color:#777;font-weight:400}} td:not(:first-child) small{{white-space:nowrap;font-size:.74rem}} .i{{color:#1a73e8;font-size:.72rem}}
 .k{{color:#444;font-size:.82rem;white-space:nowrap}}
 a.tv{{color:#1a1a1a;text-decoration:none;border-bottom:1px dotted #999}}
 .se{{color:#1e9e45;font-weight:600}} .z{{color:#8a6d00}}
 .herz{{background:none;border:none;font-size:1.15rem;color:#c62828;padding:0 6px 0 0;cursor:pointer;vertical-align:-1px}}
 .b{{display:inline-block;width:22px;height:22px;line-height:22px;border-radius:50%;color:#fff;font-weight:700;font-size:.85rem;text-align:center}}
 .b.s{{width:18px;height:18px;line-height:18px;font-size:.72rem}}
 .b.ok{{background:#1e9e45}} .b.no{{background:#d93025}} .b.na{{background:#ddd;color:#777}}
 .tag{{display:inline-block;background:#1a73e8;color:#fff;font-size:.65rem;font-weight:700;padding:2px 6px;border-radius:8px;vertical-align:middle}}
 .tag.raus{{background:#888}}
 .neu-box{{background:#fff;border-left:4px solid #1a73e8;border-radius:8px;padding:10px 12px;margin-bottom:12px;font-size:.88rem;line-height:1.5;box-shadow:0 1px 3px #0002}}
 tr[data-alle="1"]{{background:#f0faf3}}
 tr.gelb{{background:#fff4b8 !important}}
 #anz{{font-size:.85rem;color:#444;margin:4px 0 8px}}
</style></head><body>
<h1>Aktien-Screener</h1>
<div class="meta">Stand {stand} · <a href="aenderungen.html">Indexänderungen →</a></div>
<h2>Markt</h2>
{markt_karten(markt or [])}
<h2>Aktien <small>({n_alle} von {len(df)} erfüllen alle 3)</small></h2>
{kasten}
<div class="filter" id="f-alle">
 <button data-v="1" class="aktiv">Alle 3 erfüllt</button><button data-v="neu">Nur neue</button>
 <button data-v="fav">♥ Favoriten</button><button data-v="0">Alle Aktien</button>
</div>
<div class="filter" id="f-idx">
 <button data-v="" class="aktiv">Alle</button><button data-v="S&amp;P 500">S&amp;P 500</button>
 <button data-v="Nasdaq-100">Nasdaq-100</button><button data-v="DAX">DAX</button>
</div>
<div id="anz"></div>
<div class="wrap"><table id="t"><thead><tr>
 <th>Aktie · Tage ✓</th><th>200 T</th><th>Vorjahr</th><th>5 Tage</th>
</tr></thead><tbody>
{''.join(zeilen)}
</tbody></table></div>
<p class="meta">Tippen auf das Kürzel öffnet den Chart bei TradingView. ♡ antippen = Favorit (wird auf diesem Gerät gespeichert).
Gelb = Quartalszahlen in den nächsten {ZAHLEN_WARNUNG_TAGE} Tagen. „Tage ✓“ sortiert nach Anzahl Börsentage in Folge mit allen 3 Haken.<br>
Prozentwerte: Abstand zur 200‑Tage‑Linie · Entwicklung seit Vorjahresschluss · Entwicklung bis zum 5. Handelstag.
Eine Jahreszahl in Klammern beim 5‑Tage‑Wert bedeutet: Der 5. Handelstag des neuen Jahres steht noch nicht fest, es gilt das Ergebnis dieses Jahres.
Kurse in USD bzw. EUR, nicht dividendenbereinigt. Gold/Silber: Terminkontrakte. Daten: Yahoo Finance. Keine Anlageberatung.</p>
<script>
 let fav=new Set();
 try{{fav=new Set(JSON.parse(localStorage.getItem("fav")||"[]"));}}catch(e){{}}
 function speichern(){{try{{localStorage.setItem("fav",JSON.stringify([...fav]));}}catch(e){{}}}}
 function herzen(){{document.querySelectorAll(".herz").forEach(h=>{{h.textContent=fav.has(h.dataset.t)?"♥":"♡";}});}}
 document.querySelectorAll(".herz").forEach(h=>h.onclick=e=>{{e.preventDefault();
   const t=h.dataset.t; if(fav.has(t))fav.delete(t); else fav.add(t); speichern(); herzen(); zeige();}});
 const st={{alle:"1",idx:""}};
 function passt(tr){{
   if(st.alle==="0")return true;
   if(st.alle==="neu")return tr.dataset.neu==="1";
   if(st.alle==="fav")return fav.has(tr.dataset.t);
   return tr.dataset.alle==="1";}}
 function zeige(){{let n=0;document.querySelectorAll("#t tbody tr").forEach(tr=>{{
   const ok=passt(tr)&&(!st.idx||tr.dataset.idx.split(", ").includes(st.idx));
   tr.style.display=ok?"":"none"; if(ok)n++;}});
   document.getElementById("anz").textContent=n+" Aktien angezeigt";}}
 [["f-alle","alle"],["f-idx","idx"]].forEach(([id,k])=>document.querySelectorAll("#"+id+" button").forEach(b=>b.onclick=()=>{{
   document.querySelectorAll("#"+id+" button").forEach(x=>x.classList.remove("aktiv"));b.classList.add("aktiv");st[k]=b.dataset.v;zeige();}}));
 document.querySelectorAll("#t th").forEach((th,i)=>{{let asc=false;th.onclick=()=>{{
   const tb=document.querySelector("#t tbody");const rows=[...tb.rows];
   rows.sort((a,b)=>{{const vx=a.cells[i].dataset.v,vy=b.cells[i].dataset.v;
     const nx=parseFloat(vx),ny=parseFloat(vy);
     const c=(!isNaN(nx)&&!isNaN(ny))?nx-ny:String(vx).localeCompare(vy);return asc?c:-c;}});
   rows.forEach(r=>tb.appendChild(r));asc=!asc;}};}});
 herzen(); zeige();
</script></body></html>"""
    pfad.write_text(seite, encoding="utf-8")


def schreibe_csv(df: pd.DataFrame, pfad: Path):
    aus = df.rename(columns={
        "b1": "ueber_200T", "b2": "ueber_vorjahr", "b3": "erste5_positiv",
        "alle3": "alle_3_erfuellt", "abst_sma": "abstand_200T", "ytd": "ytd_perf",
        "erste5": "erste5_perf", "vorjahr": "kurs_vorjahr", "serie": "tage_in_folge",
        "zahlen": "naechste_quartalszahlen",
    })
    spalten = ["ticker", "name", "index", "datum", "kurs", "sma200", "ueber_200T",
               "abstand_200T", "kurs_vorjahr", "ueber_vorjahr", "ytd_perf",
               "erste5_positiv", "erste5_perf", "alle_3_erfuellt", "tage_in_folge",
               "naechste_quartalszahlen"]
    for c in spalten:
        if c not in aus.columns:
            aus[c] = None
    aus[spalten].to_csv(pfad, index=False, sep=";", decimal=",", encoding="utf-8-sig")


def bewerte_markt(kurse: pd.DataFrame) -> list[dict]:
    erg = []
    for yt, name, tv, stellen in MARKT:
        serie = kurse[yt] if yt in kurse.columns else pd.Series(dtype=float)
        e = bewerte(serie)
        e.update(anzeige=name, tv=tv, stellen=stellen, alle3=bool(e["b1"] and e["b2"] and e["b3"]))
        erg.append(e)
    return erg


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

    alle_ticker = mitglieder.ticker.tolist() + [m[0] for m in MARKT]
    print(f"Lade Kurse für {len(alle_ticker)} Werte von Yahoo Finance (1–3 Minuten) ...")
    kurse = lade_kurse(alle_ticker, heute)
    df = screene(mitglieder, kurse)
    markt = bewerte_markt(kurse)

    fehlend = df[df.kurs.isna()].ticker.tolist()
    if fehlend:
        print(f"  Keine Kurse für {len(fehlend)} Ticker: {', '.join(fehlend[:20])}")

    try:
        zahlen = lade_quartalszahlen(df.ticker.tolist(), AUSGABE, heute)
    except Exception as e:  # Quartalszahlen sind optional
        print(f"  Quartalszahlen nicht verfügbar: {e}")
        zahlen = {}
    df["zahlen"] = df.ticker.map(zahlen)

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
    schreibe_html(df, jahr, stand, AUSGABE / "index.html", vgl, markt, heute)
    schreibe_csv(df, AUSGABE / "ergebnis.csv")
    print(f"Fertig: {int(df.alle3.sum())} von {len(df)} Aktien erfüllen alle 3 Bedingungen.")
    print(f"Ergebnis: {(AUSGABE / 'index.html').resolve()}")


if __name__ == "__main__":
    main()
