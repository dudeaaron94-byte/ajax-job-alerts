```python
import os
import re
import json
import time
import hashlib
import logging
import urllib.request
import urllib.parse
import urllib.error
import xml.etree.ElementTree as ET

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime


# ==========================================
# CONFIGURATION
# ==========================================

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

FEED_URLS = [
    url.strip()
    for url in os.getenv("JOB_FEED_URLS", "").split(",")
    if url.strip()
]

CITIES = [
    "pickering",
    "ajax",
    "whitby"
]

MAX_AGE_DAYS = 4
STATE_FILE = "seen_jobs.json"

TELEGRAM_MAX_LENGTH = 4000

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)


# ==========================================
# JOB CATEGORIES
# ==========================================

JOB_CATEGORIES = [
    "retail",
    "sales associate",
    "store associate",
    "stock associate",
    "merchandiser",
    "cashier",

    "grocery",
    "grocery clerk",
    "produce clerk",
    "stock clerk",
    "bakery clerk",
    "deli clerk",

    "warehouse",
    "order picker",
    "packer",
    "material handler",
    "shipping and receiving"
]

PART_TIME_PATTERNS = [
    r"\bpart[\s-]?time\b"
]

AGE_RESTRICTIONS = [
    r"\bmust be 18\b",
    r"\bmust be at least 18\b",
    r"\bminimum age of 18\b",
    r"\bminimum age:\s*18\b",
    r"\b18 years of age or older\b",
    r"\b18 years old or older\b",
    r"\b18\+\s*(?:only|applicants)?\b",
    r"\bat least 18 years old\b"
]


# ==========================================
# TEXT HELPERS
# ==========================================

def clean_text(value):
    if not value:
        return ""

    return re.sub(
        r"\s+",
        " ",
        str(value)
    ).strip()


def contains_keyword(text, keywords):
    text = text.lower()

    for keyword in keywords:
        pattern = (
            r"(?<!\w)"
            + re.escape(keyword.lower())
            + r"(?!\w)"
        )

        if re.search(pattern, text):
            return True

    return False


def contains_pattern(text, patterns):
    return any(
        re.search(pattern, text, re.IGNORECASE)
        for pattern in patterns
    )


# ==========================================
# DATE PARSING
# ==========================================

def parse_date(value):

    if not value:
        return None

    value = clean_text(value)

    try:
        result = parsedate_to_datetime(value)

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result.astimezone(timezone.utc)

    except (ValueError, TypeError, OverflowError):
        pass

    try:
        result = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result.astimezone(timezone.utc)

    except (ValueError, TypeError, OverflowError):
        return None


# ==========================================
# XML / RSS / ATOM PARSING
# ==========================================

def local_name(element):
    return element.tag.split("}")[-1].lower()


def get_child_text(element, names):

    for child in element:

        name = local_name(child)

        if name not in names:
            continue

        if name == "link":

            link = (
                child.attrib.get("href")
                or child.text
                or ""
            )

            return clean_text(link)

        return clean_text(
            "".join(child.itertext())
        )

    return ""


def get_job_date(element):

    date_names = [
        "pubdate",
        "published",
        "updated",
        "date",
        "issued",
        "created"
    ]

    for child in element:

        if local_name(child) not in date_names:
            continue

        result = parse_date(
            "".join(child.itertext())
        )

        if result:
            return result

    return None


def fetch_feed(feed_url):

    request = urllib.request.Request(
        feed_url,
        headers={
            "User-Agent": "AjaxJobAlerts/2.0",
            "Accept": (
                "application/rss+xml, "
                "application/atom+xml, "
                "application/xml, "
                "text/xml, */*"
            )
        }
    )

    with urllib.request.urlopen(
        request,
        timeout=30
    ) as response:

        content = response.read()

    root = ET.fromstring(content)

    jobs = []

    for element in root.iter():

        if local_name(element) not in ("item", "entry"):
            continue

        title = get_child_text(
            element,
            ["title"]
        )

        link = get_child_text(
            element,
            ["link"]
        )

        description = get_child_text(
            element,
            [
                "description",
                "summary",
                "content",
                "encoded"
            ]
        )

        # Include all available entry text so that
        # location and employment details aren't missed.
        full_text = clean_text(
            " ".join(element.itertext())
        )

        date = get_job_date(element)

        jobs.append({
            "title": title,
            "link": link,
            "description": description,
            "full_text": full_text,
            "date": date
        })

    return jobs


# ==========================================
# LINK VALIDATION
# ==========================================

def valid_job_link(link):

    if not link:
        return False

    try:
        parsed = urllib.parse.urlsplit(link)

        return (
            parsed.scheme in ("http", "https")
            and bool(parsed.netloc)
        )

    except ValueError:
        return False


def normalize_link(link):

    parsed = urllib.parse.urlsplit(link.strip())

    # Remove fragments but preserve query parameters,
    # since some job sites use them for job IDs.

    return urllib.parse.urlunsplit((
        parsed.scheme.lower(),
        parsed.netloc.lower(),
        parsed.path,
        parsed.query,
        ""
    ))


# ==========================================
# JOB FILTERING
# ==========================================

def matches(job):

    title = job["title"].lower()

    searchable_text = (
        title + " "
        + job["description"].lower() + " "
        + job["full_text"].lower()
    )

    # Must have a title and valid application link.

    if not title:
        return False

    if not valid_job_link(job["link"]):
        return False

    # Must match one of the target cities.

    if not contains_keyword(
        searchable_text,
        CITIES
    ):
        return False

    # Must explicitly mention part-time work.

    if not contains_pattern(
        searchable_text,
        PART_TIME_PATTERNS
    ):
        return False

    # Must match one of the requested job categories.

    if not contains_keyword(
        searchable_text,
        JOB_CATEGORIES
    ):
        return False

    # Exclude explicit 18+ requirements.

    if contains_pattern(
        searchable_text,
        AGE_RESTRICTIONS
    ):
        return False

    # Require a verifiable posting date.

    posted = job["date"]

    if posted is None:
        return False

    now = datetime.now(timezone.utc)

    if posted > now + timedelta(days=1):
        return False

    if posted < now - timedelta(days=MAX_AGE_DAYS):
        return False

    return True


# ==========================================
# DUPLICATE DETECTION
# ==========================================

def create_job_id(link):

    normalized = normalize_link(link)

    return hashlib.sha256(
        normalized.encode("utf-8")
    ).hexdigest()


def load_seen():

    try:
        with open(
            STATE_FILE,
            "r",
            encoding="utf-8"
        ) as file:

            data = json.load(file)

            if isinstance(data, list):
                return set(data)

            if isinstance(data, dict):
                return set(data.keys())

            return set()

    except FileNotFoundError:
        return set()

    except (json.JSONDecodeError, OSError) as error:

        logging.error(
            "Could not load saved jobs: %s",
            error
        )

        return set()


def save_seen(seen):

    temporary_file = STATE_FILE + ".tmp"

    with open(
        temporary_file,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            sorted(seen),
            file,
            indent=2
        )

        file.flush()
        os.fsync(file.fileno())

    os.replace(
        temporary_file,
        STATE_FILE
    )


# ==========================================
# TELEGRAM NOTIFICATIONS
# ==========================================

def telegram(message):

    url = (
        "https://api.telegram.org/"
        f"bot{BOT_TOKEN}/sendMessage"
    )

    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message,
        "disable_web_page_preview": False
    }).encode("utf-8")

    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded"
        }
    )

    with urllib.request.urlopen(
        request,
        timeout=30
    ) as response:

        result = json.loads(
            response.read().decode("utf-8")
        )

    if not result.get("ok"):
        raise RuntimeError(
            "Telegram rejected the message: "
            + str(result)
        )

    return True


def create_message(job):

    title = job["title"][:500]
    link = job["link"]

    message = (
        "🆕 NEW PART-TIME JOB\n\n"
        f"💼 {title}\n\n"
        f"📍 {link}\n\n"
        "👤 Age eligibility:\n"
        "Check the employer's requirements "
        "for applicants aged 17.\n\n"
        f"🔗 APPLY HERE:\n{link}"
    )

    return message[:TELEGRAM_MAX_LENGTH]


# ==========================================
# MAIN PROGRAM
# ==========================================

def main():

    if not BOT_TOKEN or not CHAT_ID:
        logging.error("Telegram credentials are missing.")
        return

    if not FEED_URLS:
        logging.error(
            "No job feeds configured. "
            "Set JOB_FEED_URLS."
        )
        return

    seen = load_seen()

    found = 0
    downloaded = 0
    matched = 0

    # Prevent duplicate alerts across multiple feeds
    # during the same execution.

    processed_this_run = set()

    logging.info(
        "Starting job search. Feeds configured: %s",
        len(FEED_URLS)
    )

    for feed_url in FEED_URLS:

        try:

            logging.info(
                "Checking feed: %s",
                feed_url
            )

            jobs = fetch_feed(feed_url)

            downloaded += len(jobs)

            logging.info(
                "Downloaded %s jobs",
                len(jobs)
            )

            for job in jobs:

                try:

                    if not matches(job):
                        continue

                    matched += 1

                    job_id = create_job_id(
                        job["link"]
                    )

                    if job_id in seen:
                        continue

                    if job_id in processed_this_run:
                        continue

                    processed_this_run.add(job_id)

                    message = create_message(job)

                    # Retry temporary Telegram failures.
                    sent = False

                    for attempt in range(3):

                        try:

                            telegram(message)

                            sent = True
                            break

                        except Exception as error:

                            logging.warning(
                                "Telegram attempt %s failed: %s",
                                attempt + 1,
                                error
                            )

                            if attempt < 2:
                                time.sleep(3 * (attempt + 1))

                    if not sent:

                        logging.error(
                            "Could not send job: %s",
                            job["title"]
                        )

                        continue

                    # Only save the job after successful delivery.

                    seen.add(job_id)
                    save_seen(seen)

                    found += 1

                    logging.info(
                        "Telegram alert sent: %s",
                        job["title"]
                    )

                except Exception as error:

                    logging.exception(
                        "Error processing individual job: %s",
                        error
                    )

        except Exception as error:

            logging.exception(
                "Could not process feed %s: %s",
                feed_url,
                error
            )

    logging.info("==============================")
    logging.info("JOB SEARCH FINISHED")
    logging.info("Downloaded: %s", downloaded)
    logging.info("Matching jobs: %s", matched)
    logging.info("New alerts sent: %s", found)
    logging.info("==============================")


if __name__ == "__main__":
    main()
```
