"""Angebote: portables Desktop-Programm zur Suche in Supermarkt-Angeboten (Marktguru).

Alles liegt im Unterordner 'daten' neben der .exe bzw. neben diesem Skript:
  daten/angebote.db   Einstellungen (PLZ, Märkte) und Merkliste
  daten/angebote.log  Fehlerprotokoll

Start:
  angebote_app.py             Programmfenster
  angebote_app.py --pruefen   ohne Fenster: Merkliste prüfen, neue Treffer als
                              Windows-Benachrichtigung (für die Aufgabenplanung)
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Portable Pfade: VOR dem Import von kern setzen
# ---------------------------------------------------------------------------

if getattr(sys, "frozen", False):          # PyInstaller-.exe
    PROGRAMM_DIR = Path(sys.executable).resolve().parent
    RESSOURCEN = Path(getattr(sys, "_MEIPASS", PROGRAMM_DIR))
else:                                      # als Skript
    PROGRAMM_DIR = Path(__file__).resolve().parent
    RESSOURCEN = PROGRAMM_DIR
    sys.path.insert(0, str(PROGRAMM_DIR.parent))  # kern.py liegt eine Ebene höher

DATEN_DIR = PROGRAMM_DIR / "daten"
DATEN_DIR.mkdir(exist_ok=True)
os.environ["DB_PFAD"] = str(DATEN_DIR / "angebote.db")

logging.basicConfig(
    filename=DATEN_DIR / "angebote.log",
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    encoding="utf-8",
)
log = logging.getLogger("angebote")

try:
    from kern import (  # noqa: E402
        Angebot,
        Datenbank,
        Marktguru,
        MarktguruFehler,
        fasse_dubletten,
        pruefe_alarme,
    )
except Exception:
    import traceback
    log.error("kern.py nicht ladbar:\n%s", traceback.format_exc())
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, traceback.format_exc()[-1500:], "Angebote: Fehler", 0x10)
    except Exception:
        traceback.print_exc()
    sys.exit(1)

NUTZER = "desktop"
APP_NAME = "Angebote"
AUSWAHL_DATEI = DATEN_DIR / "maerkte.json"


def lade_auswahl() -> list[dict]:
    """Angehakte Märkte [{"id":..,"name":..}] aus daten/maerkte.json."""
    import json
    try:
        daten = json.loads(AUSWAHL_DATEI.read_text(encoding="utf-8"))
        return [h for h in daten.get("auswahl", []) if isinstance(h, dict) and h.get("name")]
    except (OSError, ValueError):
        return []


def speichere_auswahl(auswahl: list[dict]) -> None:
    import json
    AUSWAHL_DATEI.write_text(
        json.dumps({"auswahl": auswahl}, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def ist_standardmarkt(name: str) -> bool:
    """Für die erste Vorauswahl: die üblichen Supermärkte und Discounter."""
    from kern import _norm
    n = _norm(name)
    return any(n.startswith(p) for p in ("aldi", "rewe", "lidl", "netto", "kaufland", "edeka", "penny", "ecenter"))


def angebot_json(a: Angebot) -> dict:
    return {
        "id": a.id,
        "markt": a.markt,
        "titel": a.titel,
        "beschreibung": a.beschreibung[:300],
        "preis": a.preis_text,
        "alter_preis": f"{a.alter_preis:.2f} €".replace(".", ",") if a.alter_preis else "",
        "grundpreis": a.grundpreis_text,
        "gueltig": a.gueltig_text,
        "karte": a.nur_mit_karte,
        "bild": a.bild,
        # Rohwerte zum Sortieren und Filtern in der Oberfläche
        "preis_wert": a.preis,
        "grundpreis_wert": a.grundpreis if a.grundpreis_text else None,
        "einheit": a.einheit,
        "bis": a.gueltig_bis.isoformat() if a.gueltig_bis else "",
        "kategorien": a.kategorien,
        "alle_ids": [a.id] + a.weitere_ids,
        "link": a.link,
    }


# ---------------------------------------------------------------------------
# Schnittstelle für die Oberfläche (window.pywebview.api.*)
# ---------------------------------------------------------------------------

class Api:
    def __init__(self) -> None:
        self.db = Datenbank()
        self.mg = Marktguru()

    def start(self) -> dict:
        n = self.db.nutzer(NUTZER)
        return {"plz": n["plz"], "auswahl": lade_auswahl(), "datenordner": str(DATEN_DIR)}

    def plz_speichern(self, plz: str) -> dict:
        try:
            self.db.setze_plz(NUTZER, plz)
            return {"ok": True}
        except ValueError as ex:
            return {"ok": False, "fehler": str(ex)}

    def haendler_laden(self) -> dict:
        """Alle Händler mit aktuellen Angeboten für die gespeicherte PLZ."""
        n = self.db.nutzer(NUTZER)
        try:
            liste = self.mg.haendler_liste(n["plz"])
        except MarktguruFehler as ex:
            return {"ok": False, "fehler": str(ex)}
        except Exception as ex:
            log.exception("Händler laden")
            return {"ok": False, "fehler": f"Unerwarteter Fehler: {ex}"}
        auswahl = lade_auswahl()
        if not auswahl and not AUSWAHL_DATEI.exists():
            # allererster Start: übliche Supermärkte vorauswählen
            auswahl = [{"id": h["id"], "name": h["name"]} for h in liste if ist_standardmarkt(h["name"])]
            speichere_auswahl(auswahl)
        return {"ok": True, "haendler": liste, "auswahl": auswahl}

    def auswahl_speichern(self, auswahl: list[dict]) -> dict:
        speichere_auswahl([{"id": h.get("id"), "name": h.get("name")} for h in auswahl if h.get("name")])
        return {"ok": True}

    def suche(self, begriff: str, max_preis=None) -> dict:
        begriff = (begriff or "").strip()
        if not begriff:
            return {"ok": False, "fehler": "Suchbegriff fehlt."}
        n = self.db.nutzer(NUTZER)
        try:
            mp = float(str(max_preis).replace(",", ".")) if max_preis not in (None, "") else None
        except ValueError:
            return {"ok": False, "fehler": "Höchstpreis ist keine Zahl."}
        try:
            angebote = self.mg.suche(begriff, n["plz"], None, mp, haendler=lade_auswahl() or None)
        except MarktguruFehler as ex:
            log.error("Suche '%s': %s", begriff, ex)
            return {"ok": False, "fehler": str(ex)}
        except Exception as ex:  # Netzwerk o.ä., Programm soll nicht abstürzen
            log.exception("Suche '%s'", begriff)
            return {"ok": False, "fehler": f"Unerwarteter Fehler: {ex}"}
        return {"ok": True, "angebote": [angebot_json(a) for a in fasse_dubletten(angebote)]}

    # -- Merkliste -----------------------------------------------------------
    def merkliste(self) -> list[dict]:
        return [
            {"id": r["id"], "begriff": r["begriff"], "max_preis": r["max_preis"]}
            for r in self.db.alarme(NUTZER)
        ]

    def merken(self, begriff: str, max_preis=None) -> dict:
        try:
            mp = float(str(max_preis).replace(",", ".")) if max_preis not in (None, "") else None
            self.db.alarm_neu(NUTZER, begriff, mp)
            return {"ok": True}
        except ValueError as ex:
            return {"ok": False, "fehler": str(ex)}

    def vergessen(self, alarm_id: int) -> dict:
        return {"ok": self.db.alarm_weg(NUTZER, int(alarm_id))}

    def merkliste_pruefen(self) -> dict:
        """Neue Treffer je Eintrag. Markiert sie nicht, das macht gesehen()."""
        try:
            treffer = pruefe_alarme(self.db, self.mg, NUTZER, haendler=lade_auswahl() or None)
        except MarktguruFehler as ex:
            return {"ok": False, "fehler": str(ex)}
        except Exception as ex:
            log.exception("Merkliste prüfen")
            return {"ok": False, "fehler": f"Unerwarteter Fehler: {ex}"}
        return {
            "ok": True,
            "treffer": [
                {
                    "alarm_id": t.alarm_id,
                    "begriff": t.begriff,
                    "angebote": [angebot_json(a) for a in fasse_dubletten(t.angebote)],
                }
                for t in treffer
            ],
        }

    def gesehen(self, alarm_id: int, offer_ids: list[int]) -> dict:
        self.db.markiere_gemeldet(int(alarm_id), [int(x) for x in offer_ids])
        return {"ok": True}

    def link_oeffnen(self, url: str) -> None:
        """Öffnet die Händlerseite im Standardbrowser (nicht im Programmfenster)."""
        import re
        import webbrowser
        if isinstance(url, str) and re.match(r"(?i)^https?://", url):
            webbrowser.open(url)

    def datenordner_oeffnen(self) -> None:
        if sys.platform.startswith("win"):
            os.startfile(DATEN_DIR)  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Hintergrundprüfung ohne Fenster
# ---------------------------------------------------------------------------

def hintergrund_pruefen() -> int:
    api = Api()
    erg = api.merkliste_pruefen()
    if not erg["ok"]:
        log.error("Hintergrundprüfung: %s", erg["fehler"])
        return 2
    # Nur melden, was noch nie per Benachrichtigung gemeldet wurde. Im Programm
    # bleiben die Treffer trotzdem "neu", bis du sie dort abhakst.
    import json
    merk_datei = DATEN_DIR / "benachrichtigt.json"
    try:
        schon = set(json.loads(merk_datei.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        schon = set()
    zeilen = []
    for t in erg["treffer"]:
        neu = [a for a in t["angebote"] if f"{t['alarm_id']}:{a['id']}" not in schon]
        if not neu:
            continue
        schon.update(f"{t['alarm_id']}:{i}" for a in neu for i in a["alle_ids"])
        zeilen.append(f"{t['begriff']}: {neu[0]['markt']} {neu[0]['preis']}"
                      + (f" (+{len(neu) - 1})" if len(neu) > 1 else ""))
    if not zeilen:
        log.info("Hintergrundprüfung: nichts Neues zu melden")
        return 0
    merk_datei.write_text(json.dumps(sorted(schon)), encoding="utf-8")
    text = "\n".join(zeilen[:4])
    log.info("Hintergrundprüfung: %s", text.replace("\n", " | "))
    try:
        from win11toast import toast  # nur unter Windows installiert
        toast(f"{APP_NAME}: neue Angebote", text)
    except Exception as ex:
        log.warning("Benachrichtigung nicht möglich: %s", ex)
    return 0


def main() -> int:
    if "--pruefen" in sys.argv:
        return hintergrund_pruefen()

    import webview

    api = Api()
    html = RESSOURCEN / "ui.html"
    webview.create_window(
        APP_NAME,
        url=str(html),
        js_api=api,
        width=1150,
        height=820,
        min_size=(760, 520),
        background_color="#14171c",
    )
    webview.start(private_mode=False, storage_path=str(DATEN_DIR / "webview"))
    return 0


def fehler_anzeigen(text: str) -> None:
    """Zeigt Startfehler als Windows-Meldung, weil pythonw kein Konsolenfenster hat."""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, f"{APP_NAME}: Fehler", 0x10)
    except Exception:
        print(text, file=sys.stderr)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException:
        import traceback
        tb = traceback.format_exc()
        log.error("Absturz:\n%s", tb)
        fehler_anzeigen(tb[-1500:] + f"\n\nVollständig in: {DATEN_DIR / 'angebote.log'}")
        sys.exit(1)
