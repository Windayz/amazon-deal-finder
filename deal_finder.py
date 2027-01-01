import json
import os
import re
import feedparser
import requests

RSS_URL = "https://fr.camelcamelcamel.com/top_drops/feed?t=relative&s=relative&i=1&d=25"
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL")
MIN_DISCOUNT_PERCENT = 30.0
SEEN_FILE = "seen_deals.json"
KEYWORDS = []  # ex: ["lego", "ssd", "sony", "ps5"]


def load_seen():
    if os.path.exists(SEEN_FILE):
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_seen(seen):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(seen[-500:], f)


def extract_asin(link):
    match = re.search(r"/product/([A-Z0-9]{10})", link)
    return match.group(1) if match else None


def extract_discount(title):
    match = re.search(r"(\d+[.,]\d+)\s*%", title)
    return float(match.group(1).replace(",", ".")) if match else 0.0


def send_discord_alert(title, discount, amazon_url, camel_url):
    if not DISCORD_WEBHOOK_URL:
        print("Webhook Discord manquant.")
        return
    payload = {
        "embeds": [
            {
                "title": f"🔥 -{discount:.0f}% | {title[:200]}",
                "url": amazon_url,
                "color": 16734296,
                "description": (
                    f"**Lien Amazon :** {amazon_url}\n"
                    f"**Historique des prix :** {camel_url}"
                ),
            }
        ]
    }
    requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=10)


def check_deals():
    seen = load_seen()
    seen_set = set(seen)

    headers = {"User-Agent": "Mozilla/5.0 (compatible; DealFinder/1.0)"}
    resp = requests.get(RSS_URL, headers=headers, timeout=15)
    resp.raise_for_status()
    feed = feedparser.parse(resp.content)

    for entry in feed.entries:
        camel_url = entry.link
        asin = extract_asin(camel_url)
        deal_id = asin or camel_url

        if deal_id in seen_set:
            continue

        title = entry.title
        discount = extract_discount(title)

        if discount < MIN_DISCOUNT_PERCENT:
            continue
        if KEYWORDS and not any(k.lower() in title.lower() for k in KEYWORDS):
            continue

        amazon_url = f"https://www.amazon.fr/dp/{asin}" if asin else camel_url
        print(f"[DEAL] -{discount:.1f}% : {title}")
        send_discord_alert(title, discount, amazon_url, camel_url)
        seen.append(deal_id)
        seen_set.add(deal_id)

    save_seen(seen)


if __name__ == "__main__":
    check_deals()
