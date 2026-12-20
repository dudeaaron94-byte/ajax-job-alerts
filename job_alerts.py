
import os
import json
import hashlib
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

FEED_URLS = [
    url.strip()
    for url in os.getenv("JOB_FEED_URLS", "").split(",")
    if url.strip()
]

CITIES = ["pickering", "ajax", "whitby"]
MAX_AGE_DAYS = 4

RETAIL_WORDS = [
    "retail", "sales associate", "store associate",
    "stock associate", "merchandiser", "cashier"
]

GROCERY_WORDS = [
    "grocery", "grocery clerk", "produce clerk",
    "stock clerk", "bakery clerk", "deli clerk"
]

WAREHOUSE_WORDS = [
    "warehouse", "order picker", "packer",
    "material handler", "shipping and receiving"
]

PART_TIME_WORDS = [
    "part-time", "part time"
]

STATE_FILE = "seen_jobs.json"


def telegram(message):
    url = (
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    )

    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message,
        "disable_web_page_preview": False
    }).encode()

    request = urllib.request.Request(url, data=data)

    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read()


def load_seen():
    try:
        with open(STATE_FILE, "r") as file:
            return set(json.load(file))
    except (FileNotFoundError, json.JSONDecodeError):
        return set()


def save_seen(seen):
    with open(STATE_FILE, "w") as file:
        json.dump(sorted(seen), file, indent=2)


def get_text(element, names):
    for child in element:
        name = child.tag.split("}")[-1].lower()

        if name in names:
            if name == "link":
                return child.attrib.get("href") or child.text or ""
            return "".join(child.itertext()).strip()

    return ""


def parse_date(value):
    if not value:
        return None

    try:
        result = parsedate_to_datetime(value)
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result
    except (ValueError, TypeError):
        pass

    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result
    except (ValueError, TypeError):
        return None


def fetch_feed(feed_url):
    request = urllib.request.Request(
        feed_url,
        headers={"User-Agent": "AjaxJobAlerts/1.0"}
    )

    with urllib.request.urlopen(request, timeout=25) as response:
        root = ET.fromstring(response.read())

    jobs = []

    for element in root.iter():
        if element.tag.split("}")[-1].lower() not in ("item", "entry"):
            continue

        title = get_text(element, ["title"])
        link = get_text(element, ["link"])
        description = get_text(
            element, ["description", "summary", "content"]
        )

        date_text = get_text(
            element,
            ["pubdate", "published", "updated", "date"]
        )

        jobs.append({
            "title": title,
            "link": link,
            "description": description,
            "date": parse_date(date_text)
        })

    return jobs


def matches(job):
    title = job["title"].lower()
    text = (title + " " + job["description"]).lower()

    # Require one of the three target cities.
    if not any(city in text for city in CITIES):
        return False

    # Require part-time work.
    if not any(word in text for word in PART_TIME_WORDS):
        return False

    # Only the requested job categories.
    category_words = RETAIL_WORDS + GROCERY_WORDS + WAREHOUSE_WORDS

    if not any(word in text for word in category_words):
        return False

    # Exclude postings explicitly requiring applicants to be 18+.
    age_restrictions = [
        "must be 18",
        "18 years of age or older",
        "minimum age of 18",
        "18+ applicants only"
    ]

    if any(word in text for word in age_restrictions):
        return False

    # Only accept listings with a verifiable posting date.
    if job["date"] is None:
        return False

    now = datetime.now(timezone.utc)

    if job["date"] > now + timedelta(days=1):
        return False

    if now - job["date"] > timedelta(days=MAX_AGE_DAYS):
        return False

    return True

def main():
    seen = load_seen()
    found = 0

    if not FEED_URLS:
        print("ERROR: No job feeds configured.")
        return

    print(f"Job feeds configured: {len(FEED_URLS)}")

    for feed_url in FEED_URLS:
        try:
            print(f"Checking feed: {feed_url}")

            jobs = fetch_feed(feed_url)
            print(f"Jobs downloaded: {len(jobs)}")

            matched = 0

            for job in jobs:
                if not matches(job):
                    continue

                matched += 1

                job_id = hashlib.sha256(
                    job["link"].encode()
                ).hexdigest()

                if job_id in seen:
                    continue

                message = (
                    "🆕 NEW PART-TIME JOB\n\n"
                    f"💼 {job['title']}\n\n"
                    f"📍 {job['link']}\n\n"
                    "👤 Age eligibility: Check the employer's "
                    "requirements for applicants aged 17.\n\n"
                    f"🔗 Apply: {job['link']}"
                )

                telegram(message)
                print(f"Telegram message sent: {job['title']}")

                seen.add(job_id)
                found += 1

            print(f"Jobs matching your filters: {matched}")

        except Exception as error:
            print(f"ERROR checking feed: {error}")

    save_seen(seen)
    print(f"Finished. New jobs sent: {found}")


