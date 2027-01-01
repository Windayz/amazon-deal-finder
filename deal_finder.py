import json
import os
import re
import time
from urllib.parse import quote_plus
import feedparser
import requests

# --- CONFIGURATION ---
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL")
SEEN_FILE = "seen_deals.json"

MIN_DISCOUNT_STANDARD = 25.0   # Seuil normal (%)
MIN_DISCOUNT_PRIORITY = 15.0   # Seuil abaissé pour les marques très recherchées (%)

# Pays surveillés (min_price plus élevé à l'étranger pour amortir les ~5-7€ de port)
COUNTRIES = [
    {"code": "FR", "flag": "🇫🇷", "amazon": "amazon.fr", "camel": "fr.camelcamelcamel.com", "keepa_id": 4, "min_price": 15.0},
    {"code": "DE", "flag": "🇩🇪", "amazon": "amazon.de", "camel": "de.camelcamelcamel.com", "keepa_id": 3, "min_price": 30.0},
    {"code": "ES", "flag": "🇪🇸", "amazon": "amazon.es", "camel": "es.camelcamelcamel.com", "keepa_id": 9, "min_price": 30.0},
    {"code": "IT", "flag": "🇮🇹", "amazon": "amazon.it", "camel": "it.camelcamelcamel.com", "keepa_id": 8, "min_price": 30.0},
]

# Marques prioritaires (alerte dès -15%)
PRIORITY_KEYWORDS = [
    "apple", "iphone", "ipad", "airpods", "macbook", "nintendo", "switch",
    "playstation", "ps5", "xbox", "meta quest", "dyson", "dreame", "roborock",
    "makita", "milwaukee", "dewalt", "bosch professional", "lego", "rtx",
    "ryzen", "sonos", "garmin", "gopro", "dji", "steam deck",
]

# Autres marques qui chauffent bien sur Dealabs (alerte dès -25%)
STANDARD_KEYWORDS = [
    # High-Tech & PC
    "samsung", "sony", "bose", "sennheiser", "jbl", "marshall", "anker",
    "ugreen", "logitech", "razer", "steelseries", "corsair", "asus", "msi",
    "gigabyte", "amd", "intel", "nvidia", "crucial", "kingston", "sandisk",
    "seagate", "western digital", "synology", "tp-link", "ubiquiti", "lg",
    "philips", "hisense", "tcl", "aoc", "benq", "dell", "lenovo", "xiaomi",
    "google pixel", "nothing", "dualsense", "8bitdo", "thrustmaster", "fanatec",
    # Maison & Électroménager
    "ecovacs", "tineco", "shark", "ninja", "moulinex", "tefal", "seb",
    "delonghi", "krups", "breville", "kitchenaid", "braun", "oral-b",
    "rowenta", "calor", "netatmo", "tado", "somfy", "philips hue", "tapo", "eufy",
    # Bricolage & Jardin
    "bosch", "ryobi", "metabo", "einhell", "facom", "wera", "knipex",
    "stanley", "karcher", "kärcher", "gardena", "weber", "leatherman",
    # Loisirs
    "playmobil", "ravensburger", "asmodee",
]

# Blacklist multilingue (FR / DE / ES / IT)
BLACKLIST = [
    # FR
    "coque", "étui", "etui", "housse", "verre trempé", "verre trempe",
    "film de protection", "film protecteur", "protection d'écran",
    "protecteur d'écran", "bracelet de rechange", "compatible avec",
    "pour iphone", "pour samsung", "pour switch", "pour ps5", "pour xbox",
    "format kindle", "ebook", "livre de poche", "broché", "autocollant",
    "sticker", "pièce de rechange", "tête de rechange", "filtre de rechange",
    # DE
    "hülle", "schutzhülle", "panzerglas", "schutzfolie", "displayschutz",
    "ersatzteil", "ersatzband", "kompatibel mit", "taschenbuch", "gebundene ausgabe",
    "für iphone", "für samsung", "für switch", "für ps5",
    # ES
    "funda", "carcasa", "protector de pantalla", "cristal templado",
    "repuesto", "recambio", "compatible con", "tapa blanda", "tapa dura",
    "para iphone", "para samsung", "para switch", "para ps5",
    # IT
    "custodia", "cover", "vetro temperato", "pellicola protettiva",
    "ricambio", "compatibile con", "copertina flessibile", "copertina rigida",
    "per iphone", "per samsung", "per switch", "per ps5",
]

EXCLUDED_SELLERS = [
    "3rd party", "tiers", "used", "occasion",
    "drittanbieter", "gebraucht",
    "terceros", "usado",
    "terzi", "usato",
]


def load_seen():
    if os.path.exists(SEEN_FILE):
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_seen(seen):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(seen[-2000:], f)


def extract_asin(link):
    match = re.search(r"/product/([A-Z0-9]{10})", link)
    return match.group(1) if match else None


def extract_discount(text):
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*%", text)
    return float(match.group(1).replace(",", ".")) if match else 0.0


def parse_price(raw):
    raw = raw.strip()
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        parts = raw.split(",")
        raw = raw.replace(",", ".") if len(parts[-1]) <= 2 else raw.replace(",", "")
    return float(raw)


def extract_current_price(text):
    patterns = [
        r"\b(?:to|à|auf|a)\s*€\s*(\d[\d.,]*)",
        r"\b(?:to|à|auf|a)\s*(\d[\d.,]*)\s*€",
        r"€\s*(\d[\d.,]*)",
        r"(\d+(?:[.,]\d{2}))\s*€",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            try:
                return parse_price(match.group(1))
            except ValueError:
                continue
    return None


def clean_product_title(title):
    cleaned = re.split(
        r"\s+-\s+(?:down|en baisse|gesunken|baja|in calo)\b",
        title,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    return cleaned.strip()


def match_keyword(text):
    for kw in PRIORITY_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", text, re.IGNORECASE):
            return kw, True
    for kw in STANDARD_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", text, re.IGNORECASE):
            return kw, False
    return None, False


def is_blacklisted(title):
    lower = title.lower()
    return any(word in lower for word in BLACKLIST)


def build_dealabs_search_url(clean_title):
    words = re.findall(r"[A-Za-zÀ-ÿ0-9\-]+", clean_title)[:5]
    return f"https://www.dealabs.com/search?q={quote_plus(' '.join(words))}"


def send_discord_alert(country, clean_title, discount, price, keyword, is_priority, asin, amazon_url, camel_url):
    if not DISCORD_WEBHOOK_URL:
        print("Webhook Discord manquant.")
        return

    price_tag = f" | {price:.2f} €".replace(".", ",") if price else ""
    badge = "⭐ " if is_priority else "🔥 "
    color = 15844367 if is_priority else 16734296  # Or pour prioritaire, Orange sinon

    keepa_local = f"https://keepa.com/#!product/{country['keepa_id']}-{asin}" if asin else camel_url
    keepa_fr = f"https://keepa.com/#!product/4-{asin}" if asin else None
    hagglezon_url = f"https://www.hagglezon.com/fr/s/{asin}" if asin else None
    dealabs_url = build_dealabs_search_url(clean_title)

    links = [f"[Camel]({camel_url})", f"[Keepa {country['code']}]({keepa_local})"]
    if country["code"] != "FR" and keepa_fr:
        links.append(f"[Keepa FR]({keepa_fr})")
    if hagglezon_url:
        links.append(f"[Comparer EU]({hagglezon_url})")

    shipping_note = "\n*⚠️ Pense à ajouter ~5–7 € de port vers la France.*" if country["code"] != "FR" else ""

    payload = {
        "embeds": [
            {
                "title": f"{badge}[{country['flag']} {country['code']}] -{discount:.0f}%{price_tag} | {clean_title[:160]}",
                "url": amazon_url,
                "color": color,
                "description": (
                    f"**Marque :** `{keyword}`\n"
                    f"**Amazon {country['code']} :** {amazon_url}\n"
                    f"**Analyse :** {' • '.join(links)}\n"
                    f"**Doublon :** [Rechercher sur Dealabs]({dealabs_url})"
                    f"{shipping_note}"
                ),
            }
        ]
    }
    resp = requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=10)
    resp.raise_for_status()


def check_deals():
    seen = load_seen()
    seen_set = set(seen)
    headers = {"User-Agent": "Mozilla/5.0 (compatible; DealFinder/3.0)"}
    new_deals = 0

    for country in COUNTRIES:
        rss_urls = [
            f"https://{country['camel']}/top_drops/feed?t=relative&s=relative&i=1&d=15",
            f"https://{country['camel']}/top_drops/feed?t=relative&s=relative&i=7&d=25",
        ]

        for rss_url in rss_urls:
            try:
                resp = requests.get(rss_url, headers=headers, timeout=15)
                resp.raise_for_status()
                feed = feedparser.parse(resp.content)
            except Exception as e:
                print(f"[{country['code']}] Erreur flux {rss_url} : {e}")
                continue

            for entry in feed.entries:
                camel_url = entry.link
                asin = extract_asin(camel_url)
                deal_id = f"{country['code']}:{asin}" if asin else camel_url

                if deal_id in seen_set:
                    continue

                raw_title = entry.title
                summary = entry.get("summary", "")
                full_text = f"{raw_title} {summary}"

                if any(term in full_text.lower() for term in EXCLUDED_SELLERS):
                    continue

                clean_title = clean_product_title(raw_title)
                if is_blacklisted(clean_title):
                    continue

                keyword, is_priority = match_keyword(clean_title)
                if not keyword:
                    continue

                discount = extract_discount(full_text)
                min_discount = MIN_DISCOUNT_PRIORITY if is_priority else MIN_DISCOUNT_STANDARD
                if discount < min_discount:
                    continue

                price = extract_current_price(full_text)
                if price is not None and price < country["min_price"]:
                    continue

                amazon_url = f"https://www.{country['amazon']}/dp/{asin}" if asin else camel_url
                print(f"[{country['code']}] -{discount:.1f}% ({keyword}) : {clean_title}")

                try:
                    send_discord_alert(
                        country, clean_title, discount, price, keyword,
                        is_priority, asin, amazon_url, camel_url
                    )
                    seen.append(deal_id)
                    seen_set.add(deal_id)
                    new_deals += 1
                    time.sleep(1)
                except Exception as e:
                    print(f"Erreur envoi Discord : {e}")

            time.sleep(1.5)  # Pause courtoise entre chaque flux

    save_seen(seen)
    print(f"Terminé : {new_deals} nouveau(x) deal(s) envoyé(s).")


if __name__ == "__main__":
    check_deals()
