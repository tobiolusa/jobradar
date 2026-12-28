import time
import json
import re
import threading
from pathlib import Path
from datetime import datetime, timezone
import os

import requests
import feedparser

# ── Credentials ────────────────────────────────────────────────
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("CHAT_ID", "")
GROUP_CHAT_ID = os.environ.get("GROUP_CHAT_ID", "")     # optional
SOCIALDATA_API_KEY = os.environ.get("SOCIALDATA_API_KEY", "")
SERPAPI_KEY = os.environ.get("SERPAPI_KEY", "")
JOBSPIPE_API_KEY = os.environ.get("JOBSPIPE_API_KEY", "")

# ── WordPress RSS config ────────────────────────────────────────
FEED_URL = "https://jobs.wordpress.net/feed/"
STATE_FILE = "last_seen_job.json"

# ── WP Remote Work RSS config ───────────────────────────────────
# One feed covering only the developer categories
WPRW_FEED_URL = (
    "https://wpremotework.com/remote-jobs/category/"
    "wordpress-developer,front-end-programming,"
    "back-end-programming,full-stack-programming/feed/"
)
# Project manager jobs are filed under "product" with other roles,
# so these are also filtered by title
WPRW_PM_FEED_URL = "https://wpremotework.com/remote-jobs/category/product/feed/"
WPRW_STATE_FILE = "last_seen_wpremotework.json"

# ── Wellfound config ────────────────────────────────────────────
# Wellfound has no feed, so jobs are read from the data in these pages
WELLFOUND_URLS = [
    "https://wellfound.com/role/r/wordpress-developer",
    "https://wellfound.com/role/r/shopify-developer",
    "https://wellfound.com/role/r/web-developer",
    "https://wellfound.com/role/r/software-developer",
]
WELLFOUND_STATE_FILE = "last_seen_wellfound.json"
WELLFOUND_CHECK_INTERVAL = 3600     # 1 hour
WELLFOUND_MAX_AGE_DAYS = 7
# The pages mix in unrelated roles, so titles must match this
WELLFOUND_TITLE_PATTERN = re.compile(
    r"wordpress|shopify|woocommerce|\bphp\b|laravel"
    r"|\bweb(site)? (developer|engineer|designer)"
    r"|\bsoftware (developer|engineer)"
    r"|front[- ]?end|back[- ]?end|full[- ]?stack",
    re.IGNORECASE,
)

# ── Google Jobs config (via SerpApi) ────────────────────────────
GOOGLE_JOBS_QUERIES = [
    "wordpress developer",
    "web developer",
    "software developer",
]
# One country is searched per check, in this order. Germany and Belgium return
# nothing in English, and Google Jobs does not support Sweden.
GOOGLE_JOBS_COUNTRIES = [
    {"location": "United States", "gl": "us", "hl": "en"},
    {"location": "United Kingdom", "gl": "uk", "hl": "en"},
    {"location": "Canada", "gl": "ca", "hl": "en"},
    {"location": "Germany", "gl": "de", "hl": "de"},
    {"location": "Belgium", "gl": "be", "hl": "nl"},
]
GOOGLE_JOBS_STATE_FILE = "last_seen_google_jobs.json"
# 3 searches every 12 hours is at most 186 a month; SerpApi's free plan has 250
GOOGLE_JOBS_CHECK_INTERVAL = 12 * 3600
GOOGLE_JOBS_MAX_AGE_DAYS = 7

# ── Platsbanken config (Sweden) ─────────────────────────────────
# Free job search from Sweden's public employment service, no key needed
PLATSBANKEN_API_URL = "https://jobsearch.api.jobtechdev.se/search"
PLATSBANKEN_QUERIES = [
    "wordpress developer",
    "web developer",
    "software developer",
]
PLATSBANKEN_STATE_FILE = "last_seen_platsbanken.json"
PLATSBANKEN_CHECK_INTERVAL = 3600   # 1 hour
PLATSBANKEN_MAX_AGE_DAYS = 7
# The search also returns loosely related jobs, so titles must match this
PLATSBANKEN_TITLE_PATTERN = re.compile(
    r"wordpress|shopify|woocommerce|\bphp\b|laravel"
    r"|\bweb(site)? (developer|engineer|designer)|\bwebb?utvecklare"
    r"|\bsoftware (developer|engineer)|mjukvaruutvecklare"
    r"|front[- ]?end|back[- ]?end|full[- ]?stack",
    re.IGNORECASE,
)

# ── JobsPipe config ─────────────────────────────────────────────
JOBSPIPE_API_URL = "https://api.jobspipe.dev/v1/jobs/search"
JOBSPIPE_TITLES = ["wordpress engineer", "wordpress developer"]
JOBSPIPE_COUNTRIES = ["US", "GB", "BE", "SE", "CA", "DE"]
JOBSPIPE_STATE_FILE = "last_seen_jobspipe.json"
# Each new job costs 1 credit and the free plan has 1,000 in total, so
# 10 jobs every 15 hours makes them last at least 60 days
JOBSPIPE_CHECK_INTERVAL = 15 * 3600
JOBSPIPE_MAX_JOBS = 10
JOBSPIPE_MAX_AGE_DAYS = 7

# ── SocialData/Twitter config ───────────────────────────────────
X_STATE_FILE = "last_seen_tweet.json"

X_KEYWORD_BATCHES = [
    [
        "wordpress developer needed",
        "need wordpress developer",
        "hire wordpress developer",
        "python developer",
    ],
    [
        "shopify developer needed",
        "need shopify developer",
        "hire shopify developer",
        "shopify freelancer",
    ],
    [
        "web developer needed",
        "looking for web developer",
        "website developer needed",
        "need a web developer",
    ],
    [
        "web developer",
        "need wordpress help",
        "wordpress website needed",
        "need shopify help",
    ],
]

# ── General ─────────────────────────────────────────────────────
CHECK_INTERVAL = 600        # 10 minutes
TWEET_MAX_AGE_MINUTES = 60
SEEN_TWEET_IDS: set = set()
_batch_index = 0
_last_wellfound_check = None
_last_platsbanken_check = None

# ── Pause/Resume state ───────────────────────────────────────────
is_paused = False
_last_update_id = None      # tracks Telegram updates so we don't re-process old ones


# ── Telegram ────────────────────────────────────────────────────
def send_to_chat(chat_id: str, text: str):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {"chat_id": chat_id, "text": text}

    # Errors from requests include the URL, which would put the token in the logs
    for attempt in range(3):
        try:
            response = requests.post(url, data=payload, timeout=20)
        except requests.RequestException as e:
            raise RuntimeError(f"Telegram request failed: {type(e).__name__}") from None

        if response.status_code == 200:
            return

        try:
            error = response.json()
        except ValueError:
            error = {}
        details = error.get("parameters") or {}

        # Telegram limits how fast a bot can post, especially in groups
        if response.status_code == 429 and attempt < 2:
            time.sleep(min(details.get("retry_after", 5), 60) + 1)
            continue

        reason = error.get("description") or f"status {response.status_code}"
        if "migrate_to_chat_id" in details:
            reason += f" (new chat ID: {details['migrate_to_chat_id']})"
        raise RuntimeError(f"Telegram error: {reason}")


def send_telegram_message(text: str):
    """Send to the private chat, and to the group if one is set."""
    send_to_chat(CHAT_ID, text)

    if GROUP_CHAT_ID and GROUP_CHAT_ID != CHAT_ID:
        # Not raised, or the retry would send the private chat a duplicate
        try:
            send_to_chat(GROUP_CHAT_ID, text)
        except Exception as e:
            print(f"Failed to send to group: {e}")


def get_telegram_updates(offset=None):
    """Poll Telegram for new messages sent to the bot."""
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"
    params = {"timeout": 5, "allowed_updates": ["message"]}
    if offset:
        params["offset"] = offset
    try:
        response = requests.get(url, params=params, timeout=10)
        response.raise_for_status()
        return response.json().get("result", [])
    except Exception as e:
        print(f"Failed to fetch Telegram updates: {e}")
        return []


def process_telegram_commands():
    """Check for /pause, /resume, /status commands sent to the bot."""
    global is_paused, _last_update_id

    updates = get_telegram_updates(offset=_last_update_id)

    for update in updates:
        _last_update_id = update["update_id"] + 1  # advance offset so we don't re-read
        message = update.get("message", {})
        text = message.get("text", "").strip().lower()
        from_id = str(message.get("chat", {}).get("id", ""))

        # Only accept commands from the authorised CHAT_ID
        if from_id != str(CHAT_ID):
            continue

        if text == "/pause":
            if is_paused:
                send_to_chat(CHAT_ID, "⏸ JobRadar is already paused.")
            else:
                is_paused = True
                send_to_chat(
                    CHAT_ID,
                    "⏸ JobRadar paused.\n\nSend /resume to start again."
                )
                print("Bot paused via Telegram command.")

        elif text == "/resume":
            if not is_paused:
                send_to_chat(CHAT_ID, "▶️ JobRadar is already running.")
            else:
                is_paused = False
                send_to_chat(
                    CHAT_ID,
                    "▶️ JobRadar resumed!\n\nWatching for new jobs and leads."
                )
                print("Bot resumed via Telegram command.")

        elif text == "/status":
            state = "⏸ PAUSED" if is_paused else "▶️ RUNNING"
            send_to_chat(
                CHAT_ID,
                f"JobRadar status: {state}\n\n"
                f"Commands:\n"
                f"/pause  — stop sending alerts\n"
                f"/resume — start sending alerts\n"
                f"/status — check current state"
            )


# ── WordPress RSS ────────────────────────────────────────────────
def load_last_seen():
    path = Path(STATE_FILE)
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("last_link")
    except Exception:
        return None


def save_last_seen(link: str):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_link": link}, f)


def get_feed_entries():
    feed = feedparser.parse(FEED_URL)
    if feed.bozo and not feed.entries:
        raise ValueError(f"Feed error: {feed.bozo_exception}")
    return feed.entries if feed.entries else []


def check_new_jobs():
    entries = get_feed_entries()

    if not entries:
        print("No jobs found in feed.")
        return

    latest_entry = entries[0]
    latest_link = latest_entry.link
    last_seen = load_last_seen()

    if last_seen is None:
        save_last_seen(latest_link)
        print("First run: WordPress baseline saved.")
        return

    if latest_link == last_seen:
        print("No new WordPress jobs.")
        return

    new_entries = []
    for entry in entries:
        if entry.link == last_seen:
            break
        new_entries.append(entry)

    if not new_entries:
        save_last_seen(latest_link)
        return

    for entry in reversed(new_entries):
        title = entry.title
        link = entry.link
        published = getattr(entry, "published", "No date")

        message = (
            f"🆕 New WordPress Job Posted\n\n"
            f"Title: {title}\n"
            f"Date: {published}\n"
            f"Link: {link}"
        )

        try:
            send_telegram_message(message)
            print(f"Sent: {title}")
        except Exception as e:
            print(f"Failed to send '{title}': {e}")
            return

    save_last_seen(latest_link)


# ── WP Remote Work RSS ───────────────────────────────────────────
def load_wprw_seen_ids():
    """Return seen job IDs (oldest first), or None if there is no saved state."""
    path = Path(WPRW_STATE_FILE)
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return list(json.load(f)["seen_ids"])
    except Exception:
        return None


def save_wprw_seen_ids(seen_ids: list):
    with open(WPRW_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"seen_ids": seen_ids[-500:]}, f)


def fetch_wprw_feed(url: str) -> list:
    response = requests.get(url, timeout=20)
    response.raise_for_status()
    feed = feedparser.parse(response.content)
    if feed.bozo and not feed.entries:
        raise ValueError(f"Feed error: {feed.bozo_exception}")
    return feed.entries


def get_wprw_entries() -> list:
    entries = fetch_wprw_feed(WPRW_FEED_URL)
    for entry in fetch_wprw_feed(WPRW_PM_FEED_URL):
        if "project" in entry.title.lower():
            entries.append(entry)
    # A job can be in both feeds, so keep one copy of each ID
    return list({entry.id: entry for entry in entries}.values())


def check_wpremotework_jobs():
    entries = get_wprw_entries()

    if not entries:
        print("No jobs found in WP Remote Work feed.")
        return

    seen_ids = load_wprw_seen_ids()

    if seen_ids is None:
        save_wprw_seen_ids([entry.id for entry in reversed(entries)])
        print("First run: WP Remote Work baseline saved.")
        return

    # The site re-dates old jobs, so compare IDs instead of feed position
    new_entries = [entry for entry in entries if entry.id not in seen_ids]

    if not new_entries:
        print("No new WP Remote Work jobs.")
        return

    for entry in reversed(new_entries):
        tags = entry.get("tags") or []
        category = tags[0].term if tags else "Development"

        message = (
            f"🆕 New WP Remote Work Job\n\n"
            f"Title: {entry.title}\n"
            f"Company: {entry.get('author', 'Unknown')}\n"
            f"Category: {category}\n"
            f"Date: {entry.get('published', 'No date')}\n"
            f"Link: {entry.link}"
        )

        try:
            send_telegram_message(message)
        except Exception as e:
            print(f"Failed to send '{entry.title}': {e}")
            return

        print(f"Sent: {entry.title}")
        seen_ids.append(entry.id)
        save_wprw_seen_ids(seen_ids)


# ── Wellfound ────────────────────────────────────────────────────
def load_wellfound_seen_ids():
    """Return seen job IDs (oldest first), or None if there is no saved state."""
    path = Path(WELLFOUND_STATE_FILE)
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return list(json.load(f)["seen_ids"])
    except Exception:
        return None


def save_wellfound_seen_ids(seen_ids: list):
    with open(WELLFOUND_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"seen_ids": seen_ids[-500:]}, f)


def fetch_wellfound_jobs(url: str) -> list:
    """Read the job listings embedded as JSON in a Wellfound role page."""
    response = requests.get(url, headers={"User-Agent": "JobRadar/1.0"}, timeout=20)
    response.raise_for_status()
    match = re.search(
        r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', response.text, re.DOTALL
    )
    if not match:
        raise ValueError(f"No job data found on {url}")

    data = json.loads(match.group(1))["props"]["pageProps"]["apolloState"]["data"]

    # Companies point to their jobs, so use that to look up company names
    companies = {}
    for item in data.values():
        if isinstance(item, dict):
            for ref in item.get("highlightedJobListings") or []:
                companies[ref.get("__ref")] = item.get("name")

    jobs = []
    for key, item in data.items():
        if key.startswith("JobListingSearchResult:"):
            jobs.append({**item, "company": companies.get(key) or "Unknown"})
    return jobs


def get_wellfound_jobs() -> list:
    """Return recent jobs with a matching title, newest first."""
    oldest = time.time() - WELLFOUND_MAX_AGE_DAYS * 86400
    jobs = {}
    for url in WELLFOUND_URLS:
        for job in fetch_wellfound_jobs(url):
            is_recent = (job.get("liveStartAt") or 0) >= oldest
            if is_recent and WELLFOUND_TITLE_PATTERN.search(job["title"]):
                jobs[job["id"]] = job
    return sorted(jobs.values(), key=lambda job: job["liveStartAt"], reverse=True)


def check_wellfound_jobs():
    global _last_wellfound_check

    now = time.monotonic()
    if (
        _last_wellfound_check is not None
        and now - _last_wellfound_check < WELLFOUND_CHECK_INTERVAL
    ):
        return
    _last_wellfound_check = now

    jobs = get_wellfound_jobs()
    seen_ids = load_wellfound_seen_ids()

    if seen_ids is None:
        save_wellfound_seen_ids([job["id"] for job in reversed(jobs)])
        print("First run: Wellfound baseline saved.")
        return

    new_jobs = [job for job in jobs if job["id"] not in seen_ids]

    if not new_jobs:
        print("No new Wellfound jobs.")
        return

    for job in reversed(new_jobs):
        posted = datetime.fromtimestamp(job["liveStartAt"], timezone.utc)
        locations = (
            job.get("acceptedRemoteLocationNames") or job.get("locationNames") or []
        )

        message = (
            f"🆕 New Wellfound Job\n\n"
            f"Title: {job['title']}\n"
            f"Company: {job['company']}\n"
            f"Remote: {'Yes' if job.get('remote') else 'No'}\n"
            f"Location: {', '.join(locations) or 'Not specified'}\n"
            f"Pay: {job.get('compensation') or 'Not specified'}\n"
            f"Date: {posted:%d %b %Y}\n"
            f"Link: https://wellfound.com/jobs/{job['id']}-{job['slug']}"
        )

        try:
            send_telegram_message(message)
        except Exception as e:
            print(f"Failed to send '{job['title']}': {e}")
            return

        print(f"Sent: {job['title']}")
        seen_ids.append(job["id"])
        save_wellfound_seen_ids(seen_ids)


# ── Google Jobs (via SerpApi) ────────────────────────────────────
def load_google_jobs_state() -> dict:
    """Return the last check time, next country and seen job keys.

    The seen job keys are None before the first run.
    """
    try:
        with open(GOOGLE_JOBS_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {
            "last_check": data["last_check"],
            "next_country": data["next_country"],
            "seen_ids": data["seen_ids"],
        }
    except Exception:
        return {"last_check": 0, "next_country": 0, "seen_ids": None}


def save_google_jobs_state(state: dict):
    seen_ids = state["seen_ids"]
    if seen_ids is not None:
        seen_ids = seen_ids[-500:]
    with open(GOOGLE_JOBS_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({**state, "seen_ids": seen_ids}, f)


def search_google_jobs(query: str, country: dict) -> list:
    params = {
        "engine": "google_jobs",
        "q": query,
        "location": country["location"],
        "hl": country["hl"],
        "gl": country["gl"],
        "api_key": SERPAPI_KEY,
    }
    # requests puts the full URL in its errors, so keep the key out of the logs
    try:
        response = requests.get(
            "https://serpapi.com/search.json", params=params, timeout=60
        )
    except requests.RequestException as e:
        raise RuntimeError(f"SerpApi request failed: {type(e).__name__}") from None

    if response.status_code != 200:
        raise RuntimeError(f"SerpApi returned status {response.status_code}")
    return response.json().get("jobs_results") or []


def google_job_key(job: dict) -> str:
    """Identify a job by its details, since Google's job_id can change."""
    parts = [job.get("title"), job.get("company_name"), job.get("location")]
    return "|".join((part or "").strip().lower() for part in parts)


def is_recent_google_job(job: dict) -> bool:
    """Check text such as '3 days ago', in English, German or Dutch.

    Jobs without a date are kept.
    """
    posted = (job.get("detected_extensions") or {}).get("posted_at") or ""
    posted = posted.lower()
    if re.search(r"week|month|year|woche|monat|jahr|weken|maand|jaar", posted):
        return False
    match = re.search(r"(\d+)\+? (?:day|tag|dag)", posted)
    return not match or int(match.group(1)) <= GOOGLE_JOBS_MAX_AGE_DAYS


def check_google_jobs():
    if not SERPAPI_KEY:
        return

    state = load_google_jobs_state()
    if time.time() - state["last_check"] < GOOGLE_JOBS_CHECK_INTERVAL:
        return

    index = state["next_country"] % len(GOOGLE_JOBS_COUNTRIES)
    country = GOOGLE_JOBS_COUNTRIES[index]

    # Saved before searching so errors and restarts don't use up the quota
    state["last_check"] = time.time()
    state["next_country"] = index + 1
    save_google_jobs_state(state)

    jobs = {}
    for query in GOOGLE_JOBS_QUERIES:
        for job in search_google_jobs(query, country):
            if is_recent_google_job(job):
                jobs[google_job_key(job)] = job

    if state["seen_ids"] is None:
        state["seen_ids"] = list(jobs)
        save_google_jobs_state(state)
        print("First run: Google Jobs baseline saved.")
        return

    new_jobs = {key: job for key, job in jobs.items() if key not in state["seen_ids"]}

    if not new_jobs:
        print(f"No new Google Jobs results ({country['location']}).")
        return

    for key, job in new_jobs.items():
        details = job.get("detected_extensions") or {}
        apply_options = job.get("apply_options") or [{}]
        link = apply_options[0].get("link") or job.get("share_link") or "Not available"

        message = (
            f"🆕 New Google Jobs Result\n\n"
            f"Title: {job.get('title')}\n"
            f"Company: {job.get('company_name') or 'Unknown'}\n"
            f"Country searched: {country['location']}\n"
            f"Location: {job.get('location') or 'Not specified'}\n"
            f"Remote: {'Yes' if details.get('work_from_home') else 'Not stated'}\n"
            f"Pay: {details.get('salary') or 'Not specified'}\n"
            f"Posted: {details.get('posted_at') or 'No date'}\n"
            f"Link: {link}"
        )

        try:
            send_telegram_message(message)
        except Exception as e:
            print(f"Failed to send '{job.get('title')}': {e}")
            return

        print(f"Sent: {job.get('title')}")
        state["seen_ids"].append(key)
        save_google_jobs_state(state)


# ── Platsbanken (Sweden) ─────────────────────────────────────────
def load_platsbanken_seen_ids():
    """Return seen job IDs (oldest first), or None if there is no saved state."""
    try:
        with open(PLATSBANKEN_STATE_FILE, "r", encoding="utf-8") as f:
            return list(json.load(f)["seen_ids"])
    except Exception:
        return None


def save_platsbanken_seen_ids(seen_ids: list):
    with open(PLATSBANKEN_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"seen_ids": seen_ids[-500:]}, f)


def search_platsbanken(query: str) -> list:
    oldest = time.time() - PLATSBANKEN_MAX_AGE_DAYS * 86400
    params = {
        "q": query,
        "published-after": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(oldest)),
        "sort": "pubdate-desc",
        "limit": 100,
    }
    headers = {"User-Agent": "JobRadar/1.0", "Accept": "application/json"}
    response = requests.get(
        PLATSBANKEN_API_URL, params=params, headers=headers, timeout=20
    )
    response.raise_for_status()
    return response.json()["hits"]


def get_platsbanken_jobs() -> list:
    """Return recent jobs with a matching title, newest first."""
    jobs = {}
    for query in PLATSBANKEN_QUERIES:
        for job in search_platsbanken(query):
            if PLATSBANKEN_TITLE_PATTERN.search(job["headline"]):
                jobs[job["id"]] = job
    return sorted(jobs.values(), key=lambda job: job["publication_date"], reverse=True)


def check_platsbanken_jobs():
    global _last_platsbanken_check

    now = time.monotonic()
    if (
        _last_platsbanken_check is not None
        and now - _last_platsbanken_check < PLATSBANKEN_CHECK_INTERVAL
    ):
        return
    _last_platsbanken_check = now

    jobs = get_platsbanken_jobs()
    seen_ids = load_platsbanken_seen_ids()

    if seen_ids is None:
        save_platsbanken_seen_ids([job["id"] for job in reversed(jobs)])
        print("First run: Platsbanken baseline saved.")
        return

    new_jobs = [job for job in jobs if job["id"] not in seen_ids]

    if not new_jobs:
        print("No new Platsbanken jobs.")
        return

    for job in reversed(new_jobs):
        employer = (job.get("employer") or {}).get("name") or "Unknown"
        city = (job.get("workplace_address") or {}).get("municipality")
        deadline = (job.get("application_deadline") or "")[:10] or "Not specified"

        message = (
            f"🆕 New Job in Sweden (Platsbanken)\n\n"
            f"Title: {job['headline']}\n"
            f"Company: {employer}\n"
            f"Location: {city or 'Not specified'}\n"
            f"Date: {job['publication_date'][:10]}\n"
            f"Apply by: {deadline}\n"
            f"Link: {job['webpage_url']}"
        )

        try:
            send_telegram_message(message)
        except Exception as e:
            print(f"Failed to send '{job['headline']}': {e}")
            return

        print(f"Sent: {job['headline']}")
        seen_ids.append(job["id"])
        save_platsbanken_seen_ids(seen_ids)


# ── JobsPipe ─────────────────────────────────────────────────────
def load_jobspipe_state() -> dict:
    """Return the last check time and seen job IDs."""
    try:
        with open(JOBSPIPE_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {"last_check": data["last_check"], "seen_ids": data["seen_ids"]}
    except Exception:
        return {"last_check": 0, "seen_ids": []}


def save_jobspipe_state(state: dict):
    with open(JOBSPIPE_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({**state, "seen_ids": state["seen_ids"][-500:]}, f)


def search_jobspipe() -> list:
    """Return the newest matching jobs, newest first."""
    filters = {
        "job_title_or": JOBSPIPE_TITLES,
        "job_country_code_or": JOBSPIPE_COUNTRIES,
        "posted_at_max_age_days": JOBSPIPE_MAX_AGE_DAYS,
        "limit": JOBSPIPE_MAX_JOBS,
    }
    headers = {"Authorization": f"Bearer {JOBSPIPE_API_KEY}"}
    response = requests.post(
        JOBSPIPE_API_URL, json=filters, headers=headers, timeout=30
    )

    if response.status_code == 402:
        raise RuntimeError("JobsPipe credits have run out")
    response.raise_for_status()

    data = response.json()
    remaining = (data.get("metadata") or {}).get("credits_remaining", "unknown")
    print(f"JobsPipe credits remaining: {remaining}")
    return data["data"]


def check_jobspipe_jobs():
    if not JOBSPIPE_API_KEY:
        return

    state = load_jobspipe_state()
    if time.time() - state["last_check"] < JOBSPIPE_CHECK_INTERVAL:
        return

    # Saved before searching so errors and restarts don't use up credits
    state["last_check"] = time.time()
    save_jobspipe_state(state)

    # The first run sends its jobs too, since they have already cost credits
    new_jobs = [
        job for job in search_jobspipe() if str(job["id"]) not in state["seen_ids"]
    ]

    if not new_jobs:
        print("No new JobsPipe jobs.")
        return

    for job in reversed(new_jobs):
        location = job.get("location") or job.get("country") or "Not specified"
        arrangement = job.get("work_arrangement") or (
            "remote" if job.get("remote") else "not stated"
        )

        message = (
            f"🆕 New JobsPipe Job\n\n"
            f"Title: {job['job_title']}\n"
            f"Company: {job.get('company') or 'Unknown'}\n"
            f"Location: {location}\n"
            f"Work type: {arrangement.capitalize()}\n"
            f"Pay: {job.get('salary_string') or 'Not specified'}\n"
            f"Date: {(job.get('date_posted') or '')[:10] or 'No date'}\n"
            f"Link: {job.get('url') or job.get('source_url') or 'Not available'}"
        )

        try:
            send_telegram_message(message)
        except Exception as e:
            print(f"Failed to send '{job['job_title']}': {e}")
            return

        print(f"Sent: {job['job_title']}")
        state["seen_ids"].append(str(job["id"]))
        save_jobspipe_state(state)


# ── SocialData Twitter Search ────────────────────────────────────
def load_seen_ids():
    path = Path(X_STATE_FILE)
    if not path.exists():
        return set()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return set(data.get("seen_ids", []))
    except Exception:
        return set()


def save_seen_ids(seen_ids: set):
    ids_list = list(seen_ids)[-500:]
    with open(X_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"seen_ids": ids_list}, f)


def build_query(keywords: list) -> str:
    parts = [f'"{kw}"' for kw in keywords]
    return "(" + " OR ".join(parts) + ") -is:retweet lang:en"


def search_tweets(keywords: list) -> list:
    if not SOCIALDATA_API_KEY:
        print("SOCIALDATA_API_KEY not set, skipping Twitter search.")
        return []

    query = build_query(keywords)
    print(f"Querying: {query}")

    url = "https://api.socialdata.tools/twitter/search"
    headers = {
        "Authorization": f"Bearer {SOCIALDATA_API_KEY}",
        "Accept": "application/json",
    }
    params = {"query": query, "type": "Latest"}

    response = requests.get(url, headers=headers, params=params, timeout=30)

    if response.status_code == 402:
        print("SocialData: insufficient credits.")
        return []
    if response.status_code == 429:
        print("SocialData: rate limited. Skipping this cycle.")
        return []

    response.raise_for_status()
    data = response.json()

    tweets_raw = data.get("tweets") or []
    print(f"SocialData response: status={response.status_code}, tweets={len(tweets_raw)}, keys={list(data.keys())}")

    if not tweets_raw:
        return []

    now = time.time()
    recent_tweets = []
    for tweet in tweets_raw:
        created_at = tweet.get("tweet_created_at", "")
        try:
            dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            age_minutes = (now - dt.timestamp()) / 60
            if age_minutes <= TWEET_MAX_AGE_MINUTES:
                recent_tweets.append(tweet)
        except Exception:
            continue

    print(f"Tweets within {TWEET_MAX_AGE_MINUTES} mins: {len(recent_tweets)}")
    return recent_tweets


def check_new_tweets():
    global SEEN_TWEET_IDS, _batch_index

    if not SOCIALDATA_API_KEY:
        return

    keywords = X_KEYWORD_BATCHES[_batch_index % len(X_KEYWORD_BATCHES)]
    _batch_index += 1
    print(f"Checking keyword batch {_batch_index}: {keywords}")

    tweets = search_tweets(keywords)

    if not tweets:
        print("No recent tweets found.")
        return

    sent = 0
    for tweet in tweets:
        tweet_id = tweet.get("id_str", "")

        if tweet_id in SEEN_TWEET_IDS:
            continue

        username = (tweet.get("user") or {}).get("screen_name", "unknown")
        text = tweet.get("full_text") or tweet.get("text", "")
        link = f"https://twitter.com/{username}/status/{tweet_id}"
        created_at = tweet.get("tweet_created_at", "")

        message = (
            f"🐦 New Lead on X/Twitter\n\n"
            f"@{username}\n"
            f"Posted: {created_at}\n\n"
            f"{text}\n\n"
            f"Link: {link}"
        )

        try:
            send_telegram_message(message)
            SEEN_TWEET_IDS.add(tweet_id)
            sent += 1
            print(f"Sent tweet from @{username}")
        except Exception as e:
            print(f"Failed to send tweet {tweet_id}: {e}")
            break

    save_seen_ids(SEEN_TWEET_IDS)

    if sent == 0:
        print("No new tweets to send.")


# ── Main loop ────────────────────────────────────────────────────
if __name__ == "__main__":
    SEEN_TWEET_IDS = load_seen_ids()

    print("JobRadar starting...")
    print(f"BOT_TOKEN set: {bool(BOT_TOKEN)}")
    print(f"CHAT_ID set: {bool(CHAT_ID)}")
    print(f"GROUP_CHAT_ID set: {bool(GROUP_CHAT_ID)}")
    print(f"SOCIALDATA_API_KEY set: {bool(SOCIALDATA_API_KEY)}")
    print(f"SERPAPI_KEY set: {bool(SERPAPI_KEY)}")
    print(f"JOBSPIPE_API_KEY set: {bool(JOBSPIPE_API_KEY)}")
    print(f"Keyword batches: {len(X_KEYWORD_BATCHES)} (rotating each cycle)")

    google_jobs_status = "" if SERPAPI_KEY else " (off, SERPAPI_KEY not set)"
    jobspipe_status = "" if JOBSPIPE_API_KEY else " (off, JOBSPIPE_API_KEY not set)"

    try:
        send_telegram_message(
            "✅ JobRadar is live!\n\n"
            "Watching:\n"
            "• WordPress Jobs RSS\n"
            "• WP Remote Work (WordPress, web development, project manager)\n"
            "• Wellfound (WordPress, Shopify, web and software development)\n"
            f"• Google Jobs (WordPress, web and software developer){google_jobs_status}\n"
            "• Platsbanken Sweden (WordPress, web and software developer)\n"
            f"• JobsPipe (WordPress engineer and developer){jobspipe_status}\n"
            "• Twitter/X via SocialData (last 60 mins, rotating keyword batches)\n\n"
            "Commands:\n"
            "/pause  — stop sending alerts\n"
            "/resume — start sending alerts\n"
            "/status — check current state"
        )
        print("Startup message sent.")
    except Exception as e:
        print(f"Failed to send startup message: {e}")

    while True:
        # Always check for commands, even when paused
        try:
            process_telegram_commands()
        except Exception as e:
            print(f"Command polling error: {e}")

        if is_paused:
            print("Bot is paused. Skipping job and tweet checks.")
            time.sleep(CHECK_INTERVAL)
            continue

        try:
            check_new_jobs()
        except Exception as e:
            print(f"WordPress feed error: {e}")

        try:
            check_wpremotework_jobs()
        except Exception as e:
            print(f"WP Remote Work feed error: {e}")

        try:
            check_wellfound_jobs()
        except Exception as e:
            print(f"Wellfound error: {e}")

        try:
            check_google_jobs()
        except Exception as e:
            print(f"Google Jobs error: {e}")

        try:
            check_platsbanken_jobs()
        except Exception as e:
            print(f"Platsbanken error: {e}")

        try:
            check_jobspipe_jobs()
        except Exception as e:
            print(f"JobsPipe error: {e}")

        try:
            check_new_tweets()
        except Exception as e:
            print(f"Twitter search error: {e}")

        time.sleep(CHECK_INTERVAL)