# De platenkast

Een kleine, rustige webpagina voor een platencollectie: een muur van hoezen, zoeken,
een handvol sferen als filter, en een verlanglijst die je openklapt. Nieuwe platen
voeg je toe **door een mail te sturen**; een postbode zoekt er zelf de hoes, het jaar,
het label en (optioneel) de prijs bij de platenzaak bij.

- Statische site (één `index.html`, geen build, geen framework) op nginx
- Postbode in Python, alleen standaardbibliotheek
- Data (`platen.json` + hoezen) staat los van de code, in `kast/`

## Snel starten

```bash
git clone https://github.com/thijsleufkens/platen.git && cd platen
mkdir -p kast && cp voorbeeld/platen.json kast/
docker compose up -d web
# open http://127.0.0.1:8080
```

Andere poort: `PLATEN_POORT=8912 docker compose up -d web`. Liever een losse image van
de site? De `Dockerfile` bouwt pagina + nginx-config; start hem met `-v ./kast:/kast:ro`. Publiek zetten doe je
met een reverse proxy (Caddy, nginx, Nginx Proxy Manager) ervoor; de container
luistert bewust alleen op 127.0.0.1.

## De data: `kast/platen.json`

```json
{
  "bijgewerkt": "2026-12-12",
  "collectie": [ { "artiest": "…", "titel": "…", "jaar": 1959, "label": "…",
                   "hoes": "covers/bestand.jpg", "tags": ["jazz"], "notitie": "…" } ],
  "wishlist":  [ { "…": "…", "winkel": "…", "link": "https://…", "prijs": "€ 29,99" } ]
}
```

Hoezen staan in `kast/covers/`. Geef een nieuwe hoes een nieuwe bestandsnaam: nginx
laat browsers ze een week cachen.

**Sferen.** Bovenin `site/index.html` staat `SFEREN`: een paar namen met de tags die
erbij horen. Een plaat valt onder de eerste sfeer waarvan een tag voorkomt. Klopt
dat niet, zet dan `"sfeer": "soul & funk"` op de plaat zelf. Pas de lijst gerust aan
je eigen verzameling aan; de bedoeling is een stuk of zes, geen tagwolk.

Alles uit `platen.json` komt via `textContent` op de pagina, nooit als HTML, omdat er
mailinvoer in terechtkomt.

## Platen toevoegen per mail

1. Maak (of gebruik) een postbus met IMAP. Bij Gmail: een app-wachtwoord.
2. Maak een filter: *onderwerp bevat* `plaat:` → *label* `Platen`, *inbox overslaan*.
3. `cp .env.example .env && chmod 600 .env`, vul de postbus en de toegestane afzenders in.
4. `docker compose up -d`

Stuur dan bijvoorbeeld:

| Onderwerp | Resultaat |
|---|---|
| `plaat: Vulfpeck - Hill Climber` | op de wishlist |
| `plaat: kast: Ramones - Ramones (1976)` | in de collectie |
| `plaat: wishlist: D'Angelo - Voodoo` | op de wishlist |

In de tekst van de mail mag ook één plaat per regel, plus `tags: funk, soul` en
`notitie: …`. Quotes en handtekeningen worden overgeslagen. Een meegestuurde foto
wordt alleen gebruikt als er online geen hoes te vinden is.

Hoezen komen van de iTunes Search API, dan de Cover Art Archive (MusicBrainz), dan
de productfoto van de winkel. Met `SOUNDS_VENLO=aan` zoekt de postbode voor de
wishlist ook link en prijs op bij [Sounds Venlo](https://www.sounds-venlo.nl); zet
het `uit` of vervang `zoek_sounds()` door je eigen platenzaak.

### Wie mag er bijschrijven

Twee drempels, allebei nodig:

1. de afzender staat in `TOEGESTANE_AFZENDERS`, en
2. de afzender is **bewezen**: de bovenste `Authentication-Results`-kop is van
   `mx.google.com` en meldt `dmarc=pass` voor precies het domein van de afzender.
   Mail die de postbus zelf via `smtp.gmail.com` verstuurt (bijvoorbeeld een assistent
   die namens jou mailt) heeft die kop niet en wordt herkend aan de bovenste
   `Received`-regel.

Al het andere wordt als gelezen gemarkeerd en genegeerd. Dit is geschreven voor
Gmail; bij een andere provider moet `afzender_echt()` in `inbox/inbox.py` mee.

## Licentie

Code: MIT (zie `LICENSE`). Lettertype Space Grotesk: SIL Open Font License
(`site/fonts/OFL-SpaceGrotesk.txt`).
