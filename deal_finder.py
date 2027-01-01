import json
import os
import re
import time
from urllib.parse import quote_plus
import feedparser
import requests

# --- CONFIGURATION ---
RSS_URLS = [
    "https://fr.camelcamelcamel.com/top_drops/feed?t=relative&s=relative&i=1&d=25",
    "https://fr.camelcamelcamel.com/top_drops/feed?t=relative&s=relative&i=7&d=30",
]
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL")
MIN_DISCOUNT_PERCENT = 25.0
MIN_PRICE_EUR = 15.0  # Ignore les articles sous 15€ (si le prix est détecté)
SEEN_FILE = "seen_deals.json"

# Marques qui scorent bien sur Dealabs (modifie librement cette liste)
KEYWORDS = [
    # High-Tech & PC
    "apple", "iphone", "ipad", "airpods", "macbook", "samsung", "sony", "bose",
    "sennheiser", "jbl", "marshall", "sonos", "garmin", "gopro", "dji", "anker",
    "ugreen", "logitech", "razer", "steelseries", "corsair", "asus", "msi",
    "gigabyte", "amd", "ryzen", "intel", "nvidia", "crucial", "kingston",
    "sandisk", "seagate", "western digital", "synology", "tp-link", "ubiquiti",
    "lg", "philips", "hisense", "tcl", "aoc", "benq", "dell", "lenovo", "xiaomi",
    "google pixel", "nothing",
    # Gaming
    "nintendo", "switch", "playstation", "ps5", "xbox", "dualsense", "8bitdo",
    "thrustmaster", "fanatec", "meta quest",
    # Maison & Électroménager
    "dyson", "dreame", "roborock", "ecovacs", "tineco", "shark", "ninja",
    "moulinex", "tefal", "seb", "delonghi", "krups", "breville", "kitchenaid",
    "braun", "oral-b", "rowenta", "calor", "netatmo", "tado", "somfy",
    "philips hue", "tapo", "eufy",
    # Bricolage & Jardin
    "bosch", "makita", "dewalt", "milwaukee", "ryobi", "metabo", "einhell",
    "facom", "wera", "knipex", "stanley", "karcher", "kärcher", "gardena",
    "weber", "leatherman",
    # Loisirs
    "lego", "playmobil", "ravensburger", "asmodee",
]

# Mots exclus automatiquement (accessoires bas de gamme, livres, etc.)
BLACKLIST = [
    "coque", "étui", "etui", "housse", "verre trempé", "verre trempe",
    "film de protection", "film protecteur", "protection d'écran",
    "protecteur d'écran", "bracelet de rechange", "compatible avec",
    "pour iphone", "pour samsung", "pour switch", "pour ps5", "pour xbox",
    "format kindle", "ebook", "livre de poche", "broché", "autocollant",
    "sticker", "pièce de rechange", "tête de rechange", "filtre de rechange",
]

# Mentions indiquant un vendeur tiers ou de l'occasion dans le flux
EXCLUDED_SELLERS = ["3rd party", "tiers", "used", "occasion"]


def load_seen():
    if os.path.exists(SEEN_FILE):
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_seen(seen):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(seen[-1000:], f)


def extract_asin(link):
    match = re.search(r"/product/([A-Z0-9]{10})", link)
    return match.group(1) if match else None


def extract_discount(text):
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*%", text)
    return float(match.group(1).replace(",", ".")) if match else 0.0


def extract_current_price(text):
    # Ex: "à 129,99 €", "to €129.99", "à 89€"
    patterns = [
        r"(?:à|to)\s*€?\s*(\d+(?:[.,]\d{1,2})?)\s*€?",
        r"€\s*(\d+(?:[.,]\d{1,2})?)",
        r"(\d+(?:[.,]\d{2}))\s*€",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return float(match.group(1).replace(",", "."))
    return None


def clean_product_title(title):
    cleaned = re.split(r"\s+-\s+(?:en baisse|down)\b", title, maxsplit=1, flags=re.IGNORECASE)[0]
    return cleaned.strip()


def find_matching_keyword(text):
    for kw in KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", text, re.IGNORECASE):
            return kw
    return None


def is_blacklisted(title):
    lower = title.lower()
    return any(word in lower for word in BLACKLIST)


def build_dealabs_search_url(clean_title):
    words = re.findall(r"[A-Za-zÀ-ÿ0-9\-]+", clean_title)[:5]
    return f"https://www.dealabs.com/search?q={quote_plus(' '.join(words))}"


def send_discord_alert(clean_title, discount, price, keyword, amazon_url, camel_url, keepa_url, dealabs_url):
    if not DISCORD_WEBHOOK_URL:
        print("Webhook Discord manquant.")
        return

    price_tag = f" | {price:.2f} €".replace(".", ",") if price else ""
    payload = {
        "embeds": [
            {
                "title": f"🔥 -{discount:.0f}%{price_tag} | {clean_title[:180]}",
                "url": amazon_url,
                "color": 16734296,
                "description": (
                    f"**Marque détectée :** `{keyword}`\n"
                    f"**Amazon :** {amazon_url}\n"
                    f"**Historique :** [CamelCamelCamel]({camel_url}) • [Keepa]({keepa_url})\n"
                    f"**Vérifier doublon :** [Rechercher sur Dealabs]({dealabs_url})"
                ),
            }
        ]
    }
    resp = requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=10)
    resp.raise_for_status()


def check_deals():
    seen = load_seen()
    seen_set = set(seen)
    headers = {"User-Agent": "Mozilla/5.0 (compatible; DealFinder/2.0)"}

    for rss_url in RSS_URLS:
        try:
            resp = requests.get(rss_url, headers=headers, timeout=15)
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)
        except Exception as e:
            print(f"Erreur lecture flux {rss_url} : {e}")
            continue

        for entry in feed.entries:
            camel_url = entry.link
            asin = extract_asin(camel_url)
            deal_id = asin or camel_url

            if deal_id in seen_set:
                continue

            raw_title = entry.title
            summary = entry.get("summary", "")
            full_text = f"{raw_title} {summary}"

            # Exclure les mentions explicites de vendeurs tiers / occasion
            if any(term in full_text.lower() for term in EXCLUDED_SELLERS):
                continue

            discount = extract_discount(full_text)
            if discount < MIN_DISCOUNT_PERCENT:
                continue

            clean_title = clean_product_title(raw_title)
            if is_blacklisted(clean_title):
                continue

            keyword = find_matching_keyword(clean_title)
            if KEYWORDS and not keyword:
                continue

            price = extract_current_price(full_text)
            if price is not None and price < MIN_PRICE_EUR:
                continue

            amazon_url = f"https://www.amazon.fr/dp/{asin}" if asin else camel_url
            keepa_url = f"https://keepa.com/#!product/4-{asin}" if asin else camel_url
            dealabs_url = build_dealabs_search_url(clean_title)

            print(f"[DEAL] -{discount:.1f}% ({keyword}) : {clean_title}")
            try:
                send_discord_alert(
                    clean_title, discount, price, keyword or "général",
                    amazon_url, camel_url, keepa_url, dealabs_url
                )
                seen.append(deal_id)
                seen_set.add(deal_id)
                time.sleep(1)  # Évite le rate-limit Discord si plusieurs deals sortent ensemble
            except Exception as e:
                print(f"Erreur envoi Discord : {e}")

    save_seen(seen)


if __name__ == "__main__":
    check_deals()
