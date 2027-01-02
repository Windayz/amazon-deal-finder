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
MIN_PRICE_EUR = 15.0

# Seuils de déclenchement
MIN_DISCOUNT_PRIORITY = 15.0   # Marques très recherchées (%)
MIN_DISCOUNT_STANDARD = 20.0   # Autres marques connues (%)
MIN_DISCOUNT_DISCOVERY = 35.0  # Toutes marques FR hors blacklist (%)
MIN_DROP_EUR_DISCOVERY = 40.0  # Ou baisse directe en euros (€) toutes marques

# 4 flux complémentaires sur Amazon.fr (tu peux aussi ajouter des flux de catégories)
FR_FEEDS = [
    ("Récentes 24h", "https://fr.camelcamelcamel.com/top_drops/feed?t=recent&s=relative&i=1&d=15"),
    ("Gros € 24h", "https://fr.camelcamelcamel.com/top_drops/feed?t=absolute&s=absolute&i=1&d=15"),
    ("Top % 24h", "https://fr.camelcamelcamel.com/top_drops/feed?t=relative&s=relative&i=1&d=20"),
    ("Gros € 7j", "https://fr.camelcamelcamel.com/top_drops/feed?t=absolute&s=absolute&i=7&d=25"),
]

# Marques prioritaires (alerte dès -15%)
PRIORITY_KEYWORDS = [
    "apple", "iphone", "ipad", "airpods", "macbook", "nintendo", "switch oled",
    "switch 2", "playstation", "ps5", "xbox", "meta quest", "steam deck",
    "dyson", "dreame", "roborock", "makita", "milwaukee", "dewalt",
    "bosch professional", "lego", "rtx", "ryzen", "sonos", "garmin",
    "gopro", "dji", "bose", "sony",
]

# Marques populaires sur Dealabs FR (alerte dès -20%)
STANDARD_KEYWORDS = [
    # High-Tech, PC & Audio
    "samsung", "sennheiser", "jbl", "marshall", "shokz", "jabra", "anker",
    "ugreen", "logitech", "razer", "steelseries", "corsair", "asus", "msi",
    "gigabyte", "asrock", "sapphire", "amd", "intel", "nvidia", "crucial",
    "kingston", "sandisk", "lexar", "kioxia", "seagate", "western digital",
    "synology", "tp-link", "ubiquiti", "netgear", "lg", "philips", "hisense",
    "tcl", "aoc", "benq", "iiyama", "dell", "lenovo", "acer", "hp", "xiaomi",
    "google pixel", "nothing", "oneplus", "motorola", "elgato", "rode",
    "shure", "noctua", "be quiet", "fractal", "nzxt", "cooler master",
    "withings", "polar", "coros", "canon", "nikon", "fujifilm", "insta360",
    # Gaming
    "dualsense", "8bitdo", "thrustmaster", "fanatec", "square enix", "capcom",
    "ubisoft", "bandai", "sega", "zelda", "mario", "pokemon", "pokémon",
    # Maison, Cuisine & Électroménager
    "ecovacs", "tineco", "shark", "bissell", "ninja", "moulinex", "tefal",
    "seb", "delonghi", "krups", "breville", "kitchenaid", "kenwood", "magimix",
    "smeg", "le creuset", "staub", "pyrex", "brita", "sodastream", "braun",
    "oral-b", "rowenta", "calor", "remington", "babyliss", "electrolux",
    "whirlpool", "siemens", "miele", "netatmo", "tado", "somfy", "legrand",
    "schneider", "shelly", "aqara", "philips hue", "tapo", "eufy", "reolink",
    "grohe", "hansgrohe",
    # Bricolage, Jardin & Auto
    "bosch", "ryobi", "metabo", "einhell", "facom", "wera", "knipex",
    "stanley", "karcher", "kärcher", "gardena", "weber", "leatherman",
    "michelin", "thule", "bosch",
    # Jouets & Loisirs
    "playmobil", "ravensburger", "asmodee", "hasbro", "mattel", "vtech",
    "clementoni", "funko", "eastpak", "samsonite", "north face", "salomon",
]

# Blacklist (produits parasites qui ne chauffent jamais sur Dealabs)
BLACKLIST = [
    "coque", "étui", "etui", "housse", "verre trempé", "verre trempe",
    "film de protection", "film protecteur", "protection d'écran",
    "protecteur d'écran", "bracelet de rechange", "compatible avec",
    "pour iphone", "pour samsung", "pour switch", "pour ps5", "pour xbox",
    "format kindle", "ebook", "livre de poche", "broché", "relié",
    "autocollant", "sticker", "pièce de rechange", "tête de rechange",
    "filtre de rechange", "cartouche d'encre compatible", "toner compatible",
    "déguisement", "perruque", "poster", "tapis de souris", "rideau de douche",
    "nappe", "taie d'oreiller", "housse de couette",
]

# Expressions exactes de vendeurs tiers / occasion (sans bloquer "boîtiers", "entiers", etc.)
EXCLUDED_SELLER_PATTERNS = [
    r"\b3rd\s*party\b",
    r"\bvendeur\s+tiers\b",
    r"\btiers\s+neuf\b",
    r"\bd['’]occasion\b",
    r"\bused\b",
]


def load_seen():
    if os.path.exists(SEEN_FILE):
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_seen(seen):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(seen[-2500:], f)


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


def extract_drop_eur(text):
    # Ex: "en baisse de 34,50% (50,00 €)" ou "down 34.50% (€50.00)"
    match = re.search(r"\(\s*€?\s*(\d[\d.,]*)\s*€?\s*\)", text)
    if match:
        try:
            return parse_price(match.group(1))
        except ValueError:
            return 0.0
    return 0.0


def extract_current_price(text):
    patterns = [
        r"(?:\bto\b|(?<!\w)à(?!\w))\s*€\s*(\d[\d.,]*)",
        r"(?:\bto\b|(?<!\w)à(?!\w))\s*(\d[\d.,]*)\s*€",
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
        r"\s+-\s+(?:down|en baisse)\b",
        title,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    return cleaned.strip()


def match_keyword(text):
    for kw in PRIORITY_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", text, re.IGNORECASE):
            return kw, "priority"
    for kw in STANDARD_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", text, re.IGNORECASE):
            return kw, "standard"
    return None, "discovery"


def is_blacklisted(title):
    lower = title.lower()
    return any(word in lower for word in BLACKLIST)


def is_excluded_seller(text):
    return any(re.search(pat, text, re.IGNORECASE) for pat in EXCLUDED_SELLER_PATTERNS)


def build_dealabs_search_url(clean_title):
    words = re.findall(r"[A-Za-zÀ-ÿ0-9\-]+", clean_title)[:5]
    return f"https://www.dealabs.com/search?q={quote_plus(' '.join(words))}"


def send_discord_alert(feed_name, clean_title, discount, drop_eur, price, keyword, tier, asin, amazon_url, camel_url):
    if not DISCORD_WEBHOOK_URL:
        print("Webhook Discord manquant.")
        return

    price_tag = f" | {price:.2f} €".replace(".", ",") if price else ""
    drop_tag = f" (-{drop_eur:.0f} €)" if drop_eur >= 10 else ""

    if tier == "priority":
        badge, color, label = "⭐ ", 15844367, f"`{keyword}` (prioritaire)"
    elif tier == "standard":
        badge, color, label = "🔥 ", 16734296, f"`{keyword}`"
    else:
        badge, color, label = "🔎 ", 3447003, "`Découverte FR`"

    keepa_fr = f"https://keepa.com/#!product/4-{asin}" if asin else camel_url
    hagglezon_url = f"https://www.hagglezon.com/fr/s/{asin}" if asin else None
    dealabs_url = build_dealabs_search_url(clean_title)

    links = [f"[Camel]({camel_url})", f"[Keepa FR]({keepa_fr})"]
    if hagglezon_url:
        links.append(f"[Comparer EU]({hagglezon_url})")

    payload = {
        "embeds": [
            {
                "title": f"{badge}[🇫🇷 FR] -{discount:.0f}%{drop_tag}{price_tag} | {clean_title[:155]}",
                "url": amazon_url,
                "color": color,
                "description": (
                    f"**Source :** {feed_name} • **Filtre :** {label}\n"
                    f"**Amazon FR :** {amazon_url}\n"
                    f"**Analyse :** {' • '.join(links)}\n"
                    f"**Doublon :** [Rechercher sur Dealabs]({dealabs_url})"
                ),
            }
        ]
    }
    resp = requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=10)
    resp.raise_for_status()


def check_deals():
    seen = load_seen()
    seen_set = set(seen)
    headers = {"User-Agent": "Mozilla/5.0 (compatible; DealFinder/4.0)"}
    total_sent = 0

    for feed_name, rss_url in FR_FEEDS:
        try:
            resp = requests.get(rss_url, headers=headers, timeout=15)
            if resp.status_code == 429:
                print(f"[{feed_name}] Rate-limit 429, pause 20s...")
                time.sleep(20)
                continue
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)
        except Exception as e:
            print(f"[{feed_name}] Erreur flux : {e}")
            continue

        count_total = len(feed.entries)
        count_seen = 0
        count_sent = 0

        for entry in feed.entries:
            camel_url = entry.link
            asin = extract_asin(camel_url)
            deal_id = f"FR:{asin}" if asin else camel_url

            if deal_id in seen_set:
                count_seen += 1
                continue

            raw_title = entry.title
            summary = entry.get("summary", "")
            full_text = f"{raw_title} {summary}"

            if is_excluded_seller(full_text):
                continue

            clean_title = clean_product_title(raw_title)
            if is_blacklisted(clean_title):
                continue

            price = extract_current_price(full_text)
            if price is not None and price < MIN_PRICE_EUR:
                continue

            discount = extract_discount(full_text)
            drop_eur = extract_drop_eur(full_text)
            keyword, tier = match_keyword(clean_title)

            if tier == "priority" and discount < MIN_DISCOUNT_PRIORITY:
                continue
            elif tier == "standard" and discount < MIN_DISCOUNT_STANDARD:
                continue
            elif tier == "discovery" and discount < MIN_DISCOUNT_DISCOVERY and drop_eur < MIN_DROP_EUR_DISCOVERY:
                continue

            amazon_url = f"https://www.amazon.fr/dp/{asin}" if asin else camel_url
            print(f"  -> [{tier}] -{discount:.1f}% (-{drop_eur:.0f}€) : {clean_title}")

            try:
                send_discord_alert(
                    feed_name, clean_title, discount, drop_eur, price,
                    keyword, tier, asin, amazon_url, camel_url
                )
                seen.append(deal_id)
                seen_set.add(deal_id)
                count_sent += 1
                total_sent += 1
                time.sleep(1)
            except Exception as e:
                print(f"Erreur envoi Discord : {e}")

        print(f"[{feed_name}] {count_total} lus | {count_seen} déjà vus | {count_sent} envoyé(s)")
        time.sleep(8)  # Pause entre chaque flux pour éviter le 429

    save_seen(seen)
    print(f"Terminé : {total_sent} nouveau(x) deal(s) FR envoyé(s).")


if __name__ == "__main__":
    check_deals()
