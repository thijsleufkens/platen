#!/usr/bin/env python3
"""Postbode voor de platenkast.

Haalt ongelezen mail uit een IMAP-postbus, leest er platen uit, zoekt hoes/jaar/label
online op, kijkt eventueel bij Sounds Venlo of ze 'm hebben (link + prijs), en zet het
resultaat in <KAST_DIR>/platen.json. Alleen stdlib.

Mailvorm (onderwerp óf body, één plaat per regel):

    Vulfpeck - Hill Climber
    The Dave Brubeck Quartet - Time Out (1959)

Extra regels die voor de hele mail gelden:

    kast:          -> in de collectie in plaats van op de wishlist
    tags: funk, soul
    notitie: tip van Joost

Een meegestuurde foto wordt alleen gebruikt als er online geen hoes te vinden is.
"""
import email
import email.utils
import html
import imaplib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# De data (platen.json + covers/) staat los van de code, in KAST_DIR.
KAST_DIR = os.environ.get("KAST_DIR", "kast")
JSON_PAD = os.path.join(KAST_DIR, "platen.json")
COVER_DIR = os.path.join(KAST_DIR, "covers")
# Optioneel: bij elke geslaagde ronde een tijdstempel hierheen (voor monitoring).
HEARTBEAT = os.environ.get("HEARTBEAT_FILE", "")
# Winkel opzoeken bij Sounds Venlo (link + prijs op de wishlist). "uit" om over te slaan.
SOUNDS_VENLO = os.environ.get("SOUNDS_VENLO", "aan").strip().lower() not in ("uit", "0", "nee", "false", "off")
UA = "PlatenKast/1.0 (vinyl collection page)"
TIMEOUT = 30


def log(*a):
    print(datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), *a, flush=True)


def haal(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read()


def haal_json(url):
    return json.loads(haal(url).decode("utf-8", "replace"))


def slug(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return s[:60] or "plaat"


def normaliseer(s):
    """Voor vergelijken: zonder leestekens, accenten en ruis."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


# --------------------------------------------------------------------------- mail

def afzender_echt(msg, afzender, eigen_adres):
    """Is de Van-regel echt? Die is vrij te vervalsen, dus we vertrouwen alleen
    wat Gmail zelf vaststelt. Gmails MX zet bij elke binnenkomende mail een
    Authentication-Results-kop bovenaan; koppen daaronder kan een afzender zelf
    hebben meegestuurd, dus alleen de bovenste telt. Daarin moet staan dat DMARC
    geslaagd is voor precies het domein van de afzender.

    Uitzondering: mail die het eigen account zelf via smtp.gmail.com verstuurt
    (bijvoorbeeld een assistent die vanaf deze postbus mailt) komt nooit langs de MX en heeft dus geen
    Authentication-Results. Die herkennen we aan de bovenste Received-kop:
    ingelogd verzonden (ESMTPSA) via smtp.gmail.com. Een buitenstaander kan die
    bovenste kop niet maken, want bij hem zet Gmails MX er altijd iets boven.
    """
    resultaten = msg.get_all("Authentication-Results") or []
    if not resultaten:
        ontvangen = (msg.get_all("Received") or [""])[0]
        ontvangen = " ".join(ontvangen.split()).lower()
        if afzender == eigen_adres and "by smtp.gmail.com with esmtpsa" in ontvangen:
            return True, "eigen account via smtp.gmail.com"
        return False, "geen Authentication-Results"
    bovenste = " ".join(resultaten[0].split()).lower()
    if not bovenste.startswith("mx.google.com;"):
        return False, "bovenste Authentication-Results is niet van mx.google.com"
    # commentaar tussen haakjes weg (daar staan o.a. de ARC-resultaten van
    # tussenliggende servers in), dan per resultaat kijken
    while True:
        kaal = re.sub(r"\([^()]*\)", "", bovenste)
        if kaal == bovenste:
            break
        bovenste = kaal
    domein = afzender.rpartition("@")[2]
    for stuk in bovenste.split(";"):
        m = re.search(r"\bdmarc=(\w+)\b.*\bheader\.from=([\w.-]+)", stuk)
        if m:
            if m.group(1) == "pass" and m.group(2) == domein:
                return True, "dmarc=pass"
            return False, f"dmarc={m.group(1)} voor {m.group(2)}"
    return False, "geen DMARC-uitslag"


def lees_mailbox():
    host = os.environ.get("IMAP_HOST", "imap.gmail.com")
    user = os.environ.get("IMAP_USER", "")
    wachtwoord = os.environ.get("IMAP_PASS", "")
    if not (user and wachtwoord):
        log("nog geen IMAP-gegevens (zie .env.example) — ik wacht rustig af.")
        return None
    map_naam = os.environ.get("IMAP_MAP", "INBOX")
    toegestaan = {a.strip().lower() for a in
                  os.environ.get("TOEGESTANE_AFZENDERS", "").split(",") if a.strip()}
    if not toegestaan:
        log("TOEGESTANE_AFZENDERS is leeg — dan doe ik niets, anders kan iedereen bijschrijven.")
        return []

    berichten = []
    M = imaplib.IMAP4_SSL(host)
    try:
        M.login(user, wachtwoord)
        M.select(map_naam)
        ok, data = M.search(None, "UNSEEN")
        if ok != "OK":
            log("IMAP-search mislukt:", ok)
            return []
        ids = data[0].split()
        log(f"{len(ids)} ongelezen bericht(en) in {map_naam}")
        for mid in ids:
            ok, ruw = M.fetch(mid, "(RFC822)")
            if ok != "OK" or not ruw or not ruw[0]:
                continue
            msg = email.message_from_bytes(ruw[0][1])
            afzender = email.utils.parseaddr(msg.get("From", ""))[1].lower()
            onderwerp = kop(msg.get("Subject", ""))
            if afzender not in toegestaan:
                log(f"genegeerd (afzender {afzender!r}): {onderwerp!r}")
                M.store(mid, "+FLAGS", "\\Seen")
                continue
            echt, reden = afzender_echt(msg, afzender, user.lower())
            if not echt:
                log(f"genegeerd (afzender {afzender!r} niet bewezen: {reden}): {onderwerp!r}")
                M.store(mid, "+FLAGS", "\\Seen")
                continue
            berichten.append((onderwerp, tekst_van(msg), bijlagen_van(msg)))
            M.store(mid, "+FLAGS", "\\Seen")
    finally:
        try:
            M.logout()
        except Exception:
            pass
    return berichten


def kop(waarde):
    stukken = email.header.decode_header(waarde or "")
    uit = []
    for deel, codec in stukken:
        uit.append(deel.decode(codec or "utf-8", "replace") if isinstance(deel, bytes) else deel)
    return "".join(uit).strip()


def tekst_van(msg):
    for deel in msg.walk() if msg.is_multipart() else [msg]:
        if deel.get_content_type() == "text/plain" and "attachment" not in str(deel.get("Content-Disposition", "")):
            lading = deel.get_payload(decode=True) or b""
            return lading.decode(deel.get_content_charset() or "utf-8", "replace")
    for deel in msg.walk() if msg.is_multipart() else [msg]:
        if deel.get_content_type() == "text/html":
            lading = (deel.get_payload(decode=True) or b"").decode(
                deel.get_content_charset() or "utf-8", "replace")
            return html.unescape(re.sub(r"<[^>]+>", " ", lading))
    return ""


def bijlagen_van(msg):
    uit = []
    for deel in msg.walk() if msg.is_multipart() else []:
        ct = deel.get_content_type()
        if ct.startswith("image/"):
            lading = deel.get_payload(decode=True)
            if lading:
                uit.append((ct.split("/")[-1].split("+")[0], lading))
    return uit


# ------------------------------------------------------------------- mail → platen

SCHEIDERS = re.compile(r"\s+[-–—]\s+|\s+\|\s+")
REGEL_NEGEER = re.compile(
    r"^(>|op .*schreef|verzonden vanaf|sent from|--\s*$|mvg|groet|met vriendelijke)", re.I)


def ontleed(onderwerp, body):
    """Geeft (platen, opties) terug. Eén plaat per regel: 'Artiest - Titel (jaar)'."""
    opties = {"lijst": "wishlist", "tags": [], "notitie": ""}
    # Het onderwerp draagt het label-trefwoord ('plaat: Vulfpeck - Hill Climber');
    # dat hoort niet bij de artiest.
    onderwerp = re.sub(r"^\s*(re|fwd?|doorst)\s*:\s*", "", onderwerp or "", flags=re.I)
    onderwerp = re.sub(r"^\s*(plaat|platen|plate|record|lp)\s*:\s*", "", onderwerp, flags=re.I)
    regels = [onderwerp] + body.splitlines()
    platen = []
    for ruwe in regels:
        r = ruwe.strip().strip("•*").strip()
        if not r or REGEL_NEGEER.match(r):
            continue
        laag = r.lower()
        if laag.startswith(("kast:", "gekocht:", "collectie:")) or laag in ("kast", "gekocht", "collectie"):
            opties["lijst"] = "collectie"
            r = r.split(":", 1)[1].strip() if ":" in r else ""
            if not r:
                continue
        if laag.startswith("tags:"):
            opties["tags"] = [t.strip().lower() for t in r.split(":", 1)[1].split(",") if t.strip()]
            continue
        if laag.startswith(("notitie:", "note:")):
            opties["notitie"] = r.split(":", 1)[1].strip()
            continue
        if laag.startswith("wishlist:"):
            r = r.split(":", 1)[1].strip()
            if not r:
                continue
            laag = r.lower()
        elif laag in ("wishlist", "verlanglijst"):
            continue
        jaar = None
        m = re.search(r"[\(\[]?\b(19\d{2}|20\d{2})\b[\)\]]?\s*$", r)
        if m:
            jaar = int(m.group(1))
            r = r[:m.start()].strip(" ([-–")
        delen = SCHEIDERS.split(r, maxsplit=1)
        if len(delen) == 2:
            artiest, titel = delen[0].strip(), delen[1].strip()
        else:
            m = re.match(r"^(.*?)\s+van\s+(.*)$", r, re.I)
            if not m:
                log(f"regel niet begrepen, overgeslagen: {r!r}")
                continue
            titel, artiest = m.group(1).strip(), m.group(2).strip()
        if artiest and titel:
            platen.append({"artiest": artiest, "titel": titel, "jaar": jaar})
    # Ontdubbel binnen één mail
    gezien, uniek = set(), []
    for p in platen:
        sleutel = (normaliseer(p["artiest"]), normaliseer(p["titel"]))
        if sleutel not in gezien:
            gezien.add(sleutel)
            uniek.append(p)
    return uniek, opties


# ------------------------------------------------------------------- verrijking

def schoon_label(ruw):
    """iTunes geeft de copyrightregel; daar zit het label in, met veel ruis eromheen."""
    if not ruw:
        return None
    t = ruw.strip().lstrip("℗© ").strip()
    t = re.sub(r"^(originally released|released|under exclusive license to)\s*", "", t, flags=re.I)
    t = re.sub(r"^(19|20)\d{2}\s*", "", t)
    t = re.split(r"\s+(?:in association with|under exclusive|,\s*a division|distributed by)", t, flags=re.I)[0]
    t = t.split(",")[0].strip(" .")
    return t[:60] or None


def zoek_itunes(artiest, titel):
    term = urllib.parse.quote(f"{artiest} {titel}")
    try:
        d = haal_json(f"https://itunes.apple.com/search?media=music&entity=album&limit=10&term={term}")
    except Exception as e:
        log("iTunes mislukt:", e)
        return None
    wil_a, wil_t = normaliseer(artiest), normaliseer(titel)
    for a in d.get("results", []):
        na, nt = normaliseer(a["artistName"]), normaliseer(a["collectionName"])
        if wil_t in nt and (wil_a in na or na in wil_a):
            return {
                "hoes_url": a["artworkUrl100"].replace("100x100bb", "600x600bb"),
                "jaar": int(a["releaseDate"][:4]) if a.get("releaseDate") else None,
                "label": schoon_label(a.get("copyright", "")),
            "genre": (a.get("primaryGenreName") or "").strip().lower() or None,
                "artiest": a["artistName"],
                "titel": re.sub(r"\s*[\(\[].*?(deluxe|remaster|edition|version).*?[\)\]]", "",
                                a["collectionName"], flags=re.I).strip(),
            }
    return None


def zoek_caa(artiest, titel):
    """MusicBrainz + Cover Art Archive. Geeft vaak 503 vanaf dit IP; rustig proberen."""
    q = urllib.parse.quote(f'artist:"{artiest}" AND releasegroup:"{titel}"')
    url = f"https://musicbrainz.org/ws/2/release-group/?fmt=json&limit=5&query={q}"
    d = None
    for poging in range(3):
        try:
            d = haal_json(url)
            break
        except Exception:
            time.sleep(4)
    if not d:
        return None
    for rg in d.get("release-groups", []):
        try:
            caa = haal_json(f"https://coverartarchive.org/release-group/{rg['id']}")
        except Exception:
            continue
        for im in caa.get("images", []):
            if im.get("front"):
                return {
                    "hoes_url": im["thumbnails"].get("500") or im["image"],
                    "jaar": int(rg["first-release-date"][:4]) if rg.get("first-release-date") else None,
                    "label": None,
                    "artiest": artiest,
                    "titel": rg.get("title", titel),
                }
    return None


# De zoekpagina van Sounds zet elk product in een blok; de opmaak heeft regeleindes
# middenin de tags, dus we knippen op blokken en vissen per blok de velden eruit.
BLOK = re.compile(r'<div\s+class="relative group')
B_ARTIEST = re.compile(r'<span\s+class="block font-bold[^"]*">\s*(.*?)\s*</span>', re.S)
B_LINK = re.compile(r'<a\s+href="(https://www\.sounds-venlo\.nl/[^"]+)"[^>]*>(.*?)</a>', re.S)
B_PRIJS = re.compile(
    r'<span\s+class="text-gray-700 uppercase[^"]*">\s*([^<]*?)\s*</span>\s*'
    r'\u20ac\s*([0-9]+[.,][0-9]{2})', re.S)
B_IMG = re.compile(r'data-src="(/imager/[^"]+\.(?:jpg|jpeg|png|webp))"', re.I)


def is_lp(vorm):
    """Sounds schrijft 'LP', maar ook '2-LP', '4-LP' enzovoort voor meerdere platen."""
    return re.fullmatch(r"(\d+\s*-?\s*)?LP", vorm.strip().upper()) is not None


def zoek_sounds(artiest, titel):
    """Sounds Venlo is de stamwinkel: geef link, prijs en hoes van de lp, als ze 'm hebben."""
    url = "https://www.sounds-venlo.nl/zoeken/?q=" + urllib.parse.quote(f"{artiest} {titel}")
    try:
        pagina = haal(url, {"Accept-Language": "nl"}).decode("utf-8", "replace")
    except Exception as e:
        log("Sounds Venlo mislukt:", e)
        return None
    wil_a, wil_t = normaliseer(artiest), normaliseer(titel)
    treffers = []
    for blok in BLOK.split(pagina)[1:]:
        ma, ml, mp = B_ARTIEST.search(blok), B_LINK.search(blok), B_PRIJS.search(blok)
        if not (ma and ml and mp):
            continue
        na, nt = normaliseer(html.unescape(ma.group(1))), normaliseer(html.unescape(ml.group(2)))
        if not nt or wil_t not in nt or not (wil_a in na or na in wil_a):
            continue
        mi = B_IMG.search(blok)
        treffers.append({
            "link": ml.group(1),
            "prijs": "\u20ac " + mp.group(2),
            "vorm": mp.group(1).strip().upper(),
            "hoes_url": ("https://www.sounds-venlo.nl" + mi.group(1)) if mi else None,
        })
    if not treffers:
        return None
    # Liefst een lp, en dan de goedkoopste.
    lps = [t for t in treffers if is_lp(t["vorm"])] or treffers
    lps.sort(key=lambda t: float(t["prijs"].replace("\u20ac", "").replace(",", ".").strip()))
    beste = lps[0]
    return {"winkel": "Sounds Venlo", "link": beste["link"], "prijs": beste["prijs"],
            "vorm": beste["vorm"], "hoes_url": beste["hoes_url"]}


def bewaar_hoes(naam, url=None, data=None, ext="jpg"):
    os.makedirs(COVER_DIR, exist_ok=True)
    if url:
        try:
            data = haal(url)
            ext = "webp" if url.lower().endswith(".webp") else "jpg"
        except Exception as e:
            log("hoes downloaden mislukt:", e)
            return None
    if not data:
        return None
    bestand = f"{naam}.{ext}"
    with open(os.path.join(COVER_DIR, bestand), "wb") as f:
        f.write(data)
    return "covers/" + bestand


# ------------------------------------------------------------------- opslaan

def laad():
    if not os.path.exists(JSON_PAD):
        os.makedirs(KAST_DIR, exist_ok=True)
        return {"bijgewerkt": "", "collectie": [], "wishlist": []}
    with open(JSON_PAD, encoding="utf-8") as f:
        return json.load(f)


def schrijf(data):
    data["bijgewerkt"] = datetime.now().strftime("%Y-%m-%d")
    tijdelijk = JSON_PAD + ".tmp"
    with open(tijdelijk, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tijdelijk, JSON_PAD)


def bestaat_al(data, artiest, titel):
    sleutel = (normaliseer(artiest), normaliseer(titel))
    for lijst in ("collectie", "wishlist"):
        for p in data[lijst]:
            if (normaliseer(p["artiest"]), normaliseer(p["titel"])) == sleutel:
                return lijst
    return None


def verwerk(plaat, opties, bijlagen, data):
    artiest, titel = plaat["artiest"], plaat["titel"]
    al = bestaat_al(data, artiest, titel)
    if al:
        log(f"staat al in {al}: {artiest} — {titel}")
        return False

    online = zoek_itunes(artiest, titel) or zoek_caa(artiest, titel) or {}
    winkel = zoek_sounds(artiest, titel) if SOUNDS_VENLO else None
    naam = slug(f"{artiest}-{titel}")

    # Hoes: eerst online (schone vierkante scan), dan de winkelfoto, dan de bijlage.
    hoes = None
    for bron_url in (online.get("hoes_url"), (winkel or {}).get("hoes_url")):
        if bron_url:
            hoes = bewaar_hoes(naam, url=bron_url)
            if hoes:
                break
    if not hoes and bijlagen:
        ext, lading = bijlagen[0]
        hoes = bewaar_hoes(naam, data=lading, ext="jpg" if ext == "jpeg" else ext)
        log("geen hoes online gevonden — meegestuurde foto gebruikt")

    item = {
        "artiest": online.get("artiest") or artiest,
        "titel": online.get("titel") or titel,
        "jaar": plaat.get("jaar") or online.get("jaar"),
        "label": online.get("label") or "",
        "hoes": hoes or "",
        "notitie": opties.get("notitie", ""),
        "tags": opties.get("tags") or ([online["genre"]] if online.get("genre") else []),
        "bron": "mail",
    }
    # Prijs en winkellink horen bij de wishlist; in de kast heb je 'm al.
    if winkel and opties["lijst"] == "wishlist":
        item.update({"winkel": winkel["winkel"], "link": winkel["link"], "prijs": winkel["prijs"]})
        if not is_lp(winkel["vorm"]):
            item["notitie"] = (item["notitie"] + " " if item["notitie"] else "") + \
                f"Bij Sounds staat alleen een {winkel['vorm']}."
    if not item["notitie"]:
        item.pop("notitie")
    if not item["label"]:
        item.pop("label")

    data[opties["lijst"]].append(item)
    log(f"toegevoegd aan {opties['lijst']}: {item['artiest']} — {item['titel']}"
        + (f" ({item.get('prijs')} bij Sounds)" if item.get("prijs") else "")
        + ("" if hoes else " [zonder hoes]"))
    return True


def main():
    try:
        berichten = lees_mailbox()
    except Exception as e:
        log("FOUT bij het ophalen van de mail:", e)
        return 1
    if berichten is None:   # niet ingesteld: geen hartslag, dan blijft het dashboard eerlijk
        return 0
    if not berichten:
        hartslag()
        return 0

    data = laad()
    aantal = 0
    for onderwerp, body, bijlagen in berichten:
        platen, opties = ontleed(onderwerp, body)
        if not platen:
            log(f"niets bruikbaars in bericht {onderwerp!r}")
            continue
        for plaat in platen:
            try:
                if verwerk(plaat, opties, bijlagen, data):
                    aantal += 1
            except Exception as e:
                log(f"FOUT bij {plaat['artiest']} — {plaat['titel']}: {e}")
    if aantal:
        schrijf(data)
    log(f"klaar: {aantal} plaat(en) toegevoegd")
    hartslag()
    return 0


def hartslag():
    if not HEARTBEAT:
        return
    try:
        os.makedirs(os.path.dirname(HEARTBEAT), exist_ok=True)
        with open(HEARTBEAT, "w") as f:
            f.write(datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00") + "\n")
    except Exception as e:
        log("heartbeat mislukt:", e)


if __name__ == "__main__":
    sys.exit(main())
