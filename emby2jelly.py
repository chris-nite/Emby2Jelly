#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
emby2jelly.py - Gesehen-Status, Wiedergabefortschritt und Favoriten
von Emby nach Jellyfin uebertragen (pro Nutzer, per API).
 
Abhaengigkeiten: Python 3.8+ und "requests"  ->  pip install requests
 
Aufruf (siehe --help):
    python emby2jelly.py --dry-run                 # Testlauf, schreibt nichts
    python emby2jelly.py                           # echte Migration
    python emby2jelly.py --create-users            # fehlende Nutzer in Jellyfin anlegen
    python emby2jelly.py --users "Max,Anna" --user-map "Max=max.m"
    python emby2jelly.py --export emby.json        # nur aus Emby lesen
    python emby2jelly.py --import emby.json        # nur nach Jellyfin schreiben
"""
 
import argparse
import configparser
import getpass
import json
import os
import re
import sys
import time
from collections import defaultdict
 
import requests
 
# Windows-Konsole: Sonderzeichen in Titeln duerfen nicht zum Absturz fuehren
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
 
PROVIDERS = ("imdb", "tmdb", "tvdb")  # IDs, die zum Abgleich genutzt werden
PAGE_SIZE = 500
TIMEOUT = 60
RESULTS_FILE = "RESULTS.txt"
 
 
# --------------------------------------------------------------------------
# Hilfsklassen und -funktionen
# --------------------------------------------------------------------------
class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message
 
 
class Server:
    """Duenner HTTP-Client mit Wiederholungen. Der API-Key steht nur im Header."""
 
    def __init__(self, label, base_url, headers):
        self.label = label
        self.base = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update(headers)
        self.session.headers["Accept"] = "application/json"
 
    def call(self, method, path, params=None, body=None, ok=(200, 204)):
        url = self.base + path
        last = None
        for attempt in range(3):
            try:
                resp = self.session.request(
                    method, url, params=params, json=body, timeout=TIMEOUT
                )
            except requests.RequestException as exc:
                last = ApiError(None, "Verbindungsfehler (%s)" % exc.__class__.__name__)
                time.sleep(1.5 * (attempt + 1))
                continue
            if resp.status_code >= 500 and attempt < 2:
                last = ApiError(resp.status_code, resp.reason)
                time.sleep(1.5 * (attempt + 1))
                continue
            if resp.status_code not in ok:
                raise ApiError(resp.status_code, resp.reason)
            if resp.content and "json" in resp.headers.get("Content-Type", ""):
                try:
                    return resp.json()
                except ValueError:
                    return None
            return None
        raise last
 
 
def explain(err, label, base):
    """Verstaendliche Fehlermeldung (ohne API-Key)."""
    if err.status in (401, 403):
        return (
            "%s: Zugriff verweigert (HTTP %s). API-Schluessel in settings.ini "
            "pruefen (Dashboard > Erweitert > API-Schluessel)." % (label, err.status)
        )
    if err.status == 404:
        return (
            "%s: Pfad nicht gefunden (HTTP 404). URL/Port/Unterpfad in settings.ini "
            "pruefen. Aktuell: %s" % (label, base)
        )
    if err.status is None:
        return "%s: %s. Server erreichbar? URL/Port: %s" % (label, err.message, base)
    return "%s: HTTP %s %s" % (label, err.status, err.message)
 
 
def die(msg, code=1):
    print("\nFEHLER: " + msg, file=sys.stderr)
    sys.exit(code)
 
 
def norm_url(url):
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        url = "http://" + url
    return url.rstrip("/")
 
 
def norm_name(text):
    return re.sub(r"[\W_]+", " ", (text or "").casefold()).strip()
 
 
def provider_ids(item):
    raw = item.get("ProviderIds") or {}
    out = {}
    for key, val in raw.items():
        k = str(key).lower()
        if k in PROVIDERS and val not in (None, ""):
            out[k] = str(val).lower()
    return out
 
 
def unique(seq):
    return list(dict.fromkeys(seq))
 
 
def label_of(rec):
    if rec["type"] == "Episode":
        s, e = rec.get("season"), rec.get("episode")
        code = "S%02dE%02d" % (s, e) if s is not None and e is not None else "?"
        return "%s %s - %s" % (rec.get("series_name") or "?", code, rec.get("name") or "?")
    year = " (%s)" % rec["year"] if rec.get("year") else ""
    return "%s%s" % (rec.get("name") or "?", year)
 
 
# --------------------------------------------------------------------------
# Konfiguration
# --------------------------------------------------------------------------
def load_config(path):
    cp = configparser.ConfigParser()
    cp.optionxform = str  # Gross-/Kleinschreibung der Schluessel erhalten
    if not os.path.exists(path):
        cp["Emby"] = {
            "EMBY_URLBASE": "http://NAS-IP:8096",
            "EMBY_APIKEY": "HIER_EMBY_API_KEY",
        }
        cp["Jelly"] = {
            "JELLY_URLBASE": "http://NAS-IP:8097",
            "JELLY_APIKEY": "HIER_JELLYFIN_API_KEY",
        }
        with open(path, "w", encoding="utf-8") as fh:
            cp.write(fh)
        print("%s wurde angelegt. Bitte ausfuellen und das Skript erneut starten." % path)
        sys.exit(0)
    cp.read(path, encoding="utf-8-sig")
    try:
        cfg = {
            "emby_url": norm_url(cp["Emby"]["EMBY_URLBASE"]),
            "emby_key": cp["Emby"]["EMBY_APIKEY"].strip(),
            "jelly_url": norm_url(cp["Jelly"]["JELLY_URLBASE"]),
            "jelly_key": cp["Jelly"]["JELLY_APIKEY"].strip(),
        }
    except KeyError as exc:
        die("In %s fehlt der Eintrag %s." % (path, exc))
    return cfg
 
 
def check_key(name, key):
    if not key or key.startswith("HIER_") or re.fullmatch(r"(a{4}b{7}c{13}d{8}|e{15}f{16}g{9})", key):
        die("%s ist noch nicht in settings.ini eingetragen." % name)
 
 
# --------------------------------------------------------------------------
# Abruf von Items (gemeinsam fuer Emby und Jellyfin)
# --------------------------------------------------------------------------
def fetch_items(server, user_id, params):
    items, start = [], 0
    while True:
        p = dict(params)
        p.update(
            {"StartIndex": start, "Limit": PAGE_SIZE, "Recursive": "true", "EnableUserData": "true"}
        )
        data = server.call("GET", "/Users/%s/Items" % user_id, params=p) or {}
        batch = data.get("Items", [])
        items.extend(batch)
        start += len(batch)
        if not batch or start >= data.get("TotalRecordCount", 0):
            break
    return items
 
 
def series_map(server, user_id):
    """Series-Id -> Provider-IDs der Serie."""
    items = fetch_items(
        server, user_id, {"IncludeItemTypes": "Series", "Fields": "ProviderIds"}
    )
    return {it["Id"]: provider_ids(it) for it in items}
 
 
# --------------------------------------------------------------------------
# Emby: Daten lesen
# --------------------------------------------------------------------------
def to_record(item, series):
    ud = item.get("UserData") or {}
    return {
        "type": item.get("Type"),
        "name": item.get("Name") or "",
        "year": item.get("ProductionYear"),
        "ids": provider_ids(item),
        "series_name": item.get("SeriesName"),
        "series_ids": series.get(item.get("SeriesId"), {}),
        "season": item.get("ParentIndexNumber"),
        "episode": item.get("IndexNumber"),
        "played": bool(ud.get("Played")),
        "play_count": int(ud.get("PlayCount") or 0),
        "last_played": ud.get("LastPlayedDate"),
        "position_ticks": int(ud.get("PlaybackPositionTicks") or 0),
        "favorite": bool(ud.get("IsFavorite")),
    }
 
 
def collect_emby_user(emby, user):
    base = {"IncludeItemTypes": "Movie,Episode", "Fields": "ProviderIds,ProductionYear"}
    merged = {}
    for flt in ("IsPlayed", "IsResumable", "IsFavorite"):
        try:
            for it in fetch_items(emby, user["Id"], dict(base, Filters=flt)):
                merged[it["Id"]] = it
        except ApiError as exc:
            print("   Warnung: Filter %s nicht abrufbar (%s %s)" % (flt, exc.status, exc.message))
    series = series_map(emby, user["Id"]) if any(
        it.get("Type") == "Episode" for it in merged.values()
    ) else {}
    return [to_record(it, series) for it in merged.values()]
 
 
def collect_emby(emby, wanted):
    try:
        users = emby.call("GET", "/Users") or []
    except ApiError as exc:
        die(explain(exc, "Emby", emby.base))
    print("Emby: %d Nutzer gefunden." % len(users))
    data = {}
    for user in users:
        if wanted and user["Name"].casefold() not in wanted:
            continue
        print(" - lese %s ..." % user["Name"])
        try:
            recs = collect_emby_user(emby, user)
        except ApiError as exc:
            print("   FEHLER: " + explain(exc, "Emby", emby.base))
            continue
        played = sum(1 for r in recs if r["played"])
        partial = sum(1 for r in recs if not r["played"] and r["position_ticks"] > 0)
        fav = sum(1 for r in recs if r["favorite"])
        print("   %d Eintraege (gesehen: %d, angefangen: %d, Favoriten: %d)" % (len(recs), played, partial, fav))
        data[user["Name"]] = recs
    return data
 
 
# --------------------------------------------------------------------------
# Jellyfin: Index und Abgleich
# --------------------------------------------------------------------------
class Index:
    def __init__(self):
        self.by_id = defaultdict(list)
        self.by_episode = defaultdict(list)
        self.by_series_name = defaultdict(list)
        self.by_name_year = defaultdict(list)
 
    def add(self, item, series):
        t, jid = item.get("Type"), item["Id"]
        for k, v in provider_ids(item).items():
            self.by_id[(t, k, v)].append(jid)
        if t == "Movie":
            if item.get("ProductionYear"):
                self.by_name_year[(norm_name(item.get("Name")), item["ProductionYear"])].append(jid)
        elif t == "Episode":
            s, e = item.get("ParentIndexNumber"), item.get("IndexNumber")
            if s is None or e is None:
                return
            for k, v in series.get(item.get("SeriesId"), {}).items():
                self.by_episode[(k, v, s, e)].append(jid)
            if item.get("SeriesName"):
                self.by_series_name[(norm_name(item["SeriesName"]), s, e)].append(jid)
 
    def find(self, rec):
        t = rec["type"]
        for k, v in rec["ids"].items():
            hit = self.by_id.get((t, k, v))
            if hit:
                return unique(hit), "%s-ID" % k.upper()
        if t == "Episode":
            s, e = rec.get("season"), rec.get("episode")
            if s is not None and e is not None:
                for k, v in rec["series_ids"].items():
                    hit = self.by_episode.get((k, v, s, e))
                    if hit:
                        return unique(hit), "Serien-ID+S/E"
                if rec.get("series_name"):
                    hit = self.by_series_name.get((norm_name(rec["series_name"]), s, e))
                    if hit:
                        return unique(hit), "Serienname+S/E"
        elif t == "Movie" and rec.get("year"):
            hit = self.by_name_year.get((norm_name(rec["name"]), rec["year"]))
            if hit:
                return unique(hit), "Titel+Jahr"
        return [], None
 
 
def build_index(jf, user_id):
    series = series_map(jf, user_id)
    items = fetch_items(
        jf, user_id, {"IncludeItemTypes": "Movie,Episode", "Fields": "ProviderIds,ProductionYear"}
    )
    idx = Index()
    for it in items:
        idx.add(it, series)
    return idx, len(items)
 
 
# --------------------------------------------------------------------------
# Jellyfin: schreiben
# --------------------------------------------------------------------------
class Writer:
    def __init__(self, jf):
        self.jf = jf
        self.use_new = True  # neuer Endpunkt (Jellyfin >= 10.9), sonst Fallback
 
    def write(self, user_id, item_id, rec):
        played = rec["played"]
        body = {
            "Played": played,
            "PlayCount": max(rec["play_count"], 1) if played else rec["play_count"],
            "IsFavorite": rec["favorite"],
            "PlaybackPositionTicks": 0 if played else rec["position_ticks"],
        }
        if rec.get("last_played"):
            body["LastPlayedDate"] = rec["last_played"]
        if self.use_new:
            try:
                self.jf.call(
                    "POST", "/UserItems/%s/UserData" % item_id,
                    params={"userId": user_id}, body=body,
                )
                return
            except ApiError as exc:
                if exc.status not in (404, 405):
                    raise
        self.jf.call("POST", "/Users/%s/Items/%s/UserData" % (user_id, item_id), body=body)
        self.use_new = False
 
 
# --------------------------------------------------------------------------
# Jellyfin-Teil: Nutzer zuordnen, abgleichen, schreiben
# --------------------------------------------------------------------------
def migrate(jf, data, args):
    try:
        jf_users = jf.call("GET", "/Users") or []
    except ApiError as exc:
        die(explain(exc, "Jellyfin", jf.base))
    print("\nJellyfin: %d Nutzer gefunden." % len(jf_users))
    by_name = {u["Name"].casefold(): u for u in jf_users}
    user_map = {}
    for entry in args.user_map or []:
        if "=" not in entry:
            die("--user-map erwartet das Format Emby-Name=Jellyfin-Name, nicht '%s'." % entry)
        a, b = entry.split("=", 1)
        user_map[a.strip().casefold()] = b.strip()
 
    writer = Writer(jf)
    report = ["### emby2jelly Bericht ###", ""]
    for emby_name, recs in data.items():
        target = user_map.get(emby_name.casefold(), emby_name)
        print("\n=== %s -> %s ===" % (emby_name, target))
        ju = by_name.get(target.casefold())
        if ju is None:
            if not args.create_users:
                msg = "Nutzer '%s' fehlt in Jellyfin (Option --create-users oder --user-map nutzen)." % target
                print("   uebersprungen: " + msg)
                report += ["--- %s ---" % emby_name, msg, ""]
                continue
            if args.dry_run:
                print("   [Testlauf] Nutzer '%s' wuerde angelegt." % target)
                report += ["--- %s ---" % emby_name, "Nutzer wuerde angelegt (Testlauf).", ""]
                continue
            pw = args.new_user_pw
            while pw is None:
                p1 = getpass.getpass("   Passwort fuer neuen Nutzer %s: " % target)
                p2 = getpass.getpass("   Wiederholen: ")
                if p1 == p2:
                    pw = p1
                    if pw == "":
                        print("   Warnung: leeres Passwort.")
                else:
                    print("   Passwoerter stimmen nicht ueberein.")
            try:
                ju = jf.call("POST", "/Users/New", body={"Name": target, "Password": pw})
            except ApiError as exc:
                print("   FEHLER beim Anlegen: " + explain(exc, "Jellyfin", jf.base))
                continue
            by_name[target.casefold()] = ju
            print("   Nutzer angelegt.")
 
        try:
            idx, total = build_index(jf, ju["Id"])
        except ApiError as exc:
            print("   FEHLER: " + explain(exc, "Jellyfin", jf.base))
            continue
        print("   Jellyfin-Bibliothek: %d Filme/Episoden indiziert." % total)
 
        ok, unmatched, failed = 0, [], []
        methods = defaultdict(int)
        for n, rec in enumerate(recs, 1):
            ids, how = idx.find(rec)
            if not ids:
                unmatched.append(label_of(rec))
                continue
            methods[how] += 1
            if args.dry_run:
                ok += 1
                continue
            try:
                for jid in ids:
                    writer.write(ju["Id"], jid, rec)
                ok += 1
            except ApiError as exc:
                failed.append("%s (HTTP %s)" % (label_of(rec), exc.status))
            if n % 100 == 0:
                print("   %d/%d verarbeitet ..." % (n, len(recs)))
 
        verb = "wuerden uebertragen" if args.dry_run else "uebertragen"
        print("   %d/%d %s, %d nicht gefunden, %d Fehler." % (ok, len(recs), verb, len(unmatched), len(failed)))
        if methods:
            print("   Treffer nach: " + ", ".join("%s=%d" % kv for kv in sorted(methods.items())))
        report.append("--- %s -> %s ---" % (emby_name, target))
        report.append("%s: %d / %d" % ("Treffer (Testlauf)" if args.dry_run else "Uebertragen", ok, len(recs)))
        if unmatched:
            report.append("Nicht gefunden (%d):" % len(unmatched))
            report += ["  - " + x for x in unmatched]
        if failed:
            report.append("Schreibfehler (%d):" % len(failed))
            report += ["  - " + x for x in failed]
        report.append("")
 
    with open(RESULTS_FILE, "w", encoding="utf-8") as fh:
        fh.write("\n".join(report))
    print("\nBericht gespeichert in %s" % RESULTS_FILE)
 
 
# --------------------------------------------------------------------------
# Hauptprogramm
# --------------------------------------------------------------------------
def parse_args():
    ap = argparse.ArgumentParser(
        description="Gesehen-Status, Fortschritt und Favoriten von Emby nach Jellyfin uebertragen."
    )
    ap.add_argument("--config", default="settings.ini", help="Pfad zur settings.ini")
    ap.add_argument("--users", help="Nur diese Emby-Nutzer, kommagetrennt")
    ap.add_argument("--user-map", action="append", metavar="EMBY=JELLYFIN",
                    help="abweichender Jellyfin-Name (mehrfach nutzbar)")
    ap.add_argument("--create-users", action="store_true", help="fehlende Nutzer in Jellyfin anlegen")
    ap.add_argument("--new-user-pw", help="Passwort fuer neu angelegte Nutzer (sonst Abfrage)")
    ap.add_argument("--dry-run", action="store_true", help="Testlauf: nichts in Jellyfin schreiben")
    ap.add_argument("--export", dest="export_file", metavar="DATEI", help="nur aus Emby lesen und in Datei speichern")
    ap.add_argument("--import", dest="import_file", metavar="DATEI", help="Daten aus Datei lesen statt aus Emby")
    args = ap.parse_args()
    if args.export_file and args.import_file:
        ap.error("--export und --import schliessen sich aus.")
    return args
 
 
def main():
    args = parse_args()
    cfg = load_config(args.config)
    wanted = {u.strip().casefold() for u in args.users.split(",")} if args.users else set()
 
    # 1) Quelle: Emby oder Datei
    if args.import_file:
        try:
            with open(args.import_file, "r", encoding="utf-8") as fh:
                data = json.load(fh).get("users", {})
        except (OSError, ValueError) as exc:
            die("Importdatei nicht lesbar: %s" % exc)
        if wanted:
            data = {k: v for k, v in data.items() if k.casefold() in wanted}
    else:
        check_key("EMBY_APIKEY", cfg["emby_key"])
        emby = Server("Emby", cfg["emby_url"], {"X-Emby-Token": cfg["emby_key"]})
        data = collect_emby(emby, wanted)
 
    if not data:
        die("Keine Nutzerdaten gefunden (Nutzername korrekt geschrieben?).")
 
    if args.export_file:
        with open(args.export_file, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "users": data}, fh, ensure_ascii=False, indent=1)
        print("\nExport gespeichert in %s" % args.export_file)
        return
 
    # 2) Ziel: Jellyfin
    check_key("JELLY_APIKEY", cfg["jelly_key"])
    jf = Server("Jellyfin", cfg["jelly_url"],
                {"Authorization": 'MediaBrowser Token="%s"' % cfg["jelly_key"]})
    if args.dry_run:
        print("\n*** TESTLAUF: es wird nichts in Jellyfin veraendert ***")
    migrate(jf, data, args)
 
 
if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nAbgebrochen.")
        sys.exit(130)
 