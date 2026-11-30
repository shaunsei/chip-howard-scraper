import requests
from requests.adapters import HTTPAdapter
from bs4 import BeautifulSoup, SoupStrainer
import re
import subprocess
import warnings
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
import argparse
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

SCRIPT_START = time.perf_counter()

# Hide the harmless urllib3 LibreSSL warning
warnings.filterwarnings("ignore", message=".*LibreSSL.*")


# ============================================================
# PEOPLE
# These are the usernames exactly as they appear on the site.
# ============================================================

PEOPLE = [
    "Reece Rose",
    "Shaun Seidenberger",
    "Blearn",
    "Bovsta",
    "bradenwink",
    "CharlieClark",
    "caskweres",
    "Keybort",
    "Ric",
    "Fro",
    "GigEm3",
    "gskweres2",
    "Astro",
    "Wilson361",
    "Michael W",
    "Niclanas",
    "rrose1988",
    "Cumster69",
    "KSculley",
    "TJ",
]


# ============================================================
# DISPLAY NAME MAPPING
#
# LEFT SIDE = username used by the website
# RIGHT SIDE = name shown in Google Sheets
# ============================================================

DISPLAY_NAMES = {
    "Blearn": "Ben",
    "Bovsta": "Bova",
    "bradenwink": "Braden",
    "CharlieClark": "Charlie",
    "caskweres": "Chase",
    "Keybort": "Chris",
    "Ric": "Erik",
    "Fro": "Fro",
    "GigEm3": "Geoff",
    "gskweres2": "Grayson",
    "Astro": "Jason",
    "Wilson361": "Matthew",
    "Michael W": "Michael",
    "Niclanas": "Nic",
    "Reece Rose": "Reece",
    "rrose1988": "Ronnie",
    "Cumster69": "Ryan",
    "KSculley": "Sculley",
    "Shaun Seidenberger": "Shaun",
    "TJ": "TJ",
}


STANDINGS_URL = "http://www.chiphoward.com/ContestStandings.aspx"
CACHED_STANDINGS_URL = "https://chip-howard-standings.pages.dev/standings.json"
MAX_CACHE_AGE_HOURS = 168
CENTRAL = ZoneInfo("America/Chicago")
REFRESH_GRACE_MINUTES = 10
# Estimated regular season: Week 1 is the Friday before Labor Day.
# Bowl/holiday deadlines may differ; manual override remains latest-week only.
def season_calendar(now):
    local = now.astimezone(CENTRAL)
    year = local.year if local.month >= 8 else local.year - 1
    september = datetime(year, 9, 1, 17, tzinfo=CENTRAL)
    labor_day = september + timedelta(days=(-september.weekday()) % 7)
    first = labor_day - timedelta(days=3)
    week = (local.date() - first.date()).days // 7 + 1
    if local < first + timedelta(weeks=week-1):
        week -= 1
    return year, week


def expected_week(now):
    return season_calendar(now)[1]


def has_week_entries(index, week):
    return any(info and info["week"] == week and info["entry_id"]
               for info in (find_latest_entry(index, person) for person in PEOPLE))


def latest_expected_refresh(now):
    local = now.astimezone(CENTRAL)
    cutoff = local - timedelta(minutes=REFRESH_GRACE_MINUTES)
    for offset in range(8):
        day = cutoff.date() - timedelta(days=offset)
        if day.weekday() < 3:
            times = [(11, 1), (17, 1)]
        elif day.weekday() < 5:
            times = [(h, 1) for h in range(9, 17)] + [(16, m) for m in (45, 50, 55)] + [(17, m) for m in (0, 5, 10, 15)] + [(18, 1)]
        else:
            continue
        for hour, minute in sorted(times, reverse=True):
            scheduled = datetime(day.year, day.month, day.day, hour, minute, tzinfo=CENTRAL)
            if scheduled <= cutoff:
                return scheduled.astimezone(timezone.utc)
    raise RuntimeError("Unable to determine expected refresh")


def load_cached_standings(target_week, season, manual=False):
    response = SESSION.get(CACHED_STANDINGS_URL, timeout=8,
                           headers={"Cache-Control": "no-cache"})
    response.raise_for_status()
    data = response.json()
    updated = datetime.fromisoformat(data["last_updated"].replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    age = (now - updated).total_seconds() / 3600
    if not -0.1 <= age <= MAX_CACHE_AGE_HOURS:
        raise ValueError(f"Cache timestamp outside allowed range ({age:.2f} hours)")
    week = data["latest_week"]
    if type(week) is not int or not 1 <= week <= 60:
        raise ValueError("Invalid latest week")
    if data["year"] != season:
        raise ValueError(f"Cache season {data['year']}; expected {season}")
    if (manual and week != target_week) or (not manual and week < target_week):
        raise ValueError(f"Cache contains W{week}; expected W{target_week}")
    people = data["participants"]
    if not people or len(people) != data["participant_count"]:
        raise ValueError("Invalid participant count")
    entries = {}
    for person in people:
        name = person["name"]
        entry = person["weeks"][str(week)]["entry_id"]
        if entry is not None and not re.fullmatch(r"[0-9]+", str(entry)):
            raise ValueError("Invalid entry ID")
        entries.setdefault(name, {"week": week, "entry_id": str(entry) if entry else ""})
    if not any(entries.get(name, {}).get("entry_id") for name in PEOPLE):
        raise ValueError("No current-week entries for tracked participants")
    print(f"Cached standings: {data['year']} W{week}, age {age:.2f} hours", flush=True)
    print("Last standings synchronization: " +
          updated.astimezone(CENTRAL).strftime("%Y-%m-%d %I:%M %p %Z"), flush=True)
    expected = latest_expected_refresh(now)
    if updated < expected:
        print("WARNING: Expected standings refresh at " +
              expected.astimezone(CENTRAL).strftime("%Y-%m-%d %I:%M %p %Z") +
              " has not appeared in the cache. Checking live standings.", flush=True)
        raise ValueError("Expected scheduled refresh missing")
    return entries



# ============================================================
# GET A WEB PAGE
# ============================================================

# Number of entry pages downloaded at the same time.
MAX_WORKERS = 10

# One shared session = connections to the site are kept open and
# reused instead of doing a brand-new connection for every request.
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0"})
SESSION.mount(
    "http://",
    HTTPAdapter(pool_connections=1, pool_maxsize=MAX_WORKERS)
)
SESSION.mount(
    "https://",
    HTTPAdapter(pool_connections=1, pool_maxsize=MAX_WORKERS)
)


def get_page(url):

    start = time.perf_counter()

    try:
        response = SESSION.get(
            url,
            timeout=60
        )

        response.raise_for_status()

        return response.text

    finally:
        elapsed = time.perf_counter() - start

        print(
            f"[PERFORMANCE] Download: {elapsed:.2f}s | {url}",
            flush=True
        )


# ============================================================
# FIND MOST RECENT WEEK / ENTRY
#
# IMPORTANT:
#
# We ONLY use the newest week shown on the standings page.
#
# If the person has an entry link for that newest week,
# we use it.
#
# If the newest week has no entry link (for example "-"),
# we consider that person MISSING for the current week.
#
# We DO NOT fall back to an older week's picks.
# ============================================================

def build_standings_index(soup):
    """
    Read the standings tables ONCE (instead of once per person).

    For every table that has W1, W2, W3... headers this stores:
      - the newest week number
      - which row each name is on
      - the cells sitting under the newest-week header, per row
    """

    index = []

    for table in soup.find_all("table"):

        rows = table.find_all("tr")

        if not rows:
            continue

        # Build a visual table grid so colspan/rowspan cells do not
        # shift the week-column positions.
        grid = {}
        row_cells = {}

        for row_index, row in enumerate(rows):

            cells = row.find_all(
                ["th", "td"],
                recursive=False
            )

            if not cells:
                cells = row.find_all(
                    ["th", "td"]
                )

            current_column = 0

            for cell in cells:

                while (
                    row_index,
                    current_column
                ) in grid:
                    current_column += 1

                try:
                    colspan = int(
                        cell.get("colspan", "1")
                    )
                except (TypeError, ValueError):
                    colspan = 1

                try:
                    rowspan = int(
                        cell.get("rowspan", "1")
                    )
                except (TypeError, ValueError):
                    rowspan = 1

                colspan = max(1, colspan)
                rowspan = max(1, rowspan)

                for r in range(
                    row_index,
                    row_index + rowspan
                ):
                    for c in range(
                        current_column,
                        current_column + colspan
                    ):
                        grid[(r, c)] = cell

                row_cells.setdefault(
                    row_index, []
                ).append(
                    (current_column, cell)
                )

                current_column += colspan

        # Each cell's text is only computed once.
        text_cache = {}

        def text_of(cell):
            key = id(cell)
            if key not in text_cache:
                text_cache[key] = cell.get_text(
                    " ",
                    strip=True
                )
            return text_cache[key]

        # Find W1, W2, W3, etc. headers and their actual visual
        # positions.
        weekly_headers = {}

        for (row_index, column_index), cell in grid.items():

            match = re.fullmatch(
                r"W(\d+)",
                text_of(cell)
            )

            if match:
                weekly_headers[int(match.group(1))] = (
                    row_index,
                    column_index,
                    cell
                )

        if not weekly_headers:
            continue

        latest_week = max(weekly_headers.keys())

        header_row, _, header_cell = weekly_headers[latest_week]

        header_columns = {
            column_index
            for (row_index, column_index), cell in grid.items()
            if row_index == header_row and cell is header_cell
        }

        # Name -> row lookup (first match wins, same as before).
        name_to_row = {}

        for row_index, cells in row_cells.items():

            for _, cell in cells:

                name_to_row.setdefault(
                    text_of(cell),
                    row_index
                )

        # Cells sitting under the newest-week header, per row.
        header_cells_by_row = {}

        for (row_index, column_index), cell in grid.items():

            if column_index not in header_columns:
                continue

            bucket = header_cells_by_row.setdefault(
                row_index, []
            )

            if not any(cell is seen for seen in bucket):
                bucket.append(cell)

        index.append({
            "latest_week": latest_week,
            "name_to_row": name_to_row,
            "header_cells_by_row": header_cells_by_row,
        })

    return index


def find_latest_entry(standings_index, person):

    if isinstance(standings_index, dict):
        return standings_index.get(person)

    for table_info in standings_index:

        person_row_index = table_info["name_to_row"].get(person)

        if person_row_index is None:
            continue

        # Look only underneath the newest-week header.
        for latest_cell in table_info["header_cells_by_row"].get(
            person_row_index, []
        ):

            match = re.search(
                r"ContestEntryView\.aspx\?id=(\d+)",
                str(latest_cell),
                re.IGNORECASE
            )

            if match:
                return {
                    "week": table_info["latest_week"],
                    "entry_id": match.group(1)
                }

        # No entry in the newest week means blank. Never fall back
        # to an older week.
        return {
            "week": table_info["latest_week"],
            "entry_id": ""
        }

    return None


# ============================================================
# CLEAN UP PICK
# ============================================================

def clean_pick(pick):

    pick = re.sub(
        r"\([^)]*\)",
        "",
        pick
    )

    pick = " ".join(
        pick.split()
    )

    pick = pick.lower().title()

    exceptions = {
        "Smu": "SMU",
        "Lsu": "LSU",
        "Ucla": "UCLA",
        "Tcu": "TCU",
        "Usc": "USC",
        "Ucf": "UCF",
        "Utsa": "UTSA",
        "Fsu": "FSU",
        "Byu": "BYU",
        "Nyu": "NYU",
        "Nc State": "NC State",
        "Lc Thomas": "LC Thomas",
        "Uab": "UAB",
        "Ecu": "ECU",
        "Etsu": "ETSU",
        "Fau": "FAU",
        "Fiu": "FIU",
        "Ulm": "ULM",
        "Mtsu": "MTSU",
        "Wku": "WKU",
        "Utep": "UTEP",
        "Sdsu": "SDSU",
        "Sjsu": "SJSU",
        "Unt": "UNT",
        "Usf": "USF",
        "Usa": "USA",
        "Unlv": "UNLV",
        "Gt": "GT",
        "Jmu": "JMU",
        "Odu": "ODU",
        "Cmu": "CMU",
        "Emu": "EMU",
        "Wmu": "WMU",
        "Niu": "NIU",
        "Uconn": "UConn",
    }

    if pick in exceptions:
        pick = exceptions[pick]

    return pick


# ============================================================
# EXTRACT A SCORE LIKE "(21)" FROM A CHUNK OF HTML/TEXT
# ============================================================

def extract_score(team_soup):

    text = team_soup.get_text(
        " ",
        strip=True
    )

    match = re.search(
        r"\((\d+)\)",
        text
    )

    if match:
        return match.group(1)

    return ""


# ============================================================
# PARSE ENTRY PAGE
# ============================================================

def parse_entry(html):

    # Only build objects for the lblEntry span, not the whole page.
    soup = BeautifulSoup(
        html,
        "html.parser",
        parse_only=SoupStrainer(
            "span",
            id="lblEntry"
        )
    )

    entry_label = soup.find(
        "span",
        id="lblEntry"
    )

    if not entry_label:
        raise Exception(
            "Could not find entry information."
        )

    entry_html = str(
        entry_label
    )

    game_matches = re.findall(
        r"Game\s+(\d+):\s*(.*?)(?:<br\s*/?>|$)",
        entry_html,
        re.IGNORECASE | re.DOTALL
    )

    picks = {}

    tiebreaker_1 = ""
    tiebreaker_2 = ""

    warnings = []

    for game_number, game_html in game_matches:

        game_number = int(
            game_number
        )

        # ====================================================
        # GAME 1
        # ====================================================

        if game_number == 1:

            parts = re.split(
                r"vs\.",
                game_html,
                flags=re.IGNORECASE
            )

            if len(parts) != 2:

                parts = re.split(
                    r"@",
                    game_html,
                    flags=re.IGNORECASE
                )

            if len(parts) == 2:

                team1_soup = BeautifulSoup(
                    parts[0],
                    "html.parser"
                )

                team2_soup = BeautifulSoup(
                    parts[1],
                    "html.parser"
                )

                tiebreaker_1 = extract_score(
                    team1_soup
                )

                tiebreaker_2 = extract_score(
                    team2_soup
                )

                if team1_soup.find("strong"):

                    selected_text = (
                        team1_soup.get_text(
                            " ",
                            strip=True
                        )
                    )

                else:

                    selected_text = (
                        team2_soup.get_text(
                            " ",
                            strip=True
                        )
                    )

                selected_team = re.sub(
                    r"\s*\(\d+\)",
                    "",
                    selected_text
                )

                picks[game_number] = clean_pick(
                    selected_team
                )

            else:

                warnings.append(
                    "Game 1 didn't match 'vs.' or '@' format - "
                    "tiebreaker and Game 1 pick left blank."
                )

        # ====================================================
        # ALL OTHER GAMES
        # ====================================================

        else:

            selected_team = None

            game_soup = BeautifulSoup(
                game_html,
                "html.parser"
            )

            strong_tags = game_soup.find_all(
                "strong"
            )

            for strong in strong_tags:

                text = strong.get_text(
                    " ",
                    strip=True
                )

                if text.upper() not in [
                    "W",
                    "L"
                ]:

                    selected_team = text

                    break

            if selected_team:

                picks[game_number] = clean_pick(
                    selected_team
                )

    return {
        "picks": picks,
        "tiebreaker_1": tiebreaker_1,
        "tiebreaker_2": tiebreaker_2,
        "warnings": warnings
    }


# ============================================================
# MAIN
# ============================================================

print()
print("Chip Howard Pick Scraper")
print()


# ============================================================
# GET LIVE STANDINGS
# ============================================================

parser = argparse.ArgumentParser()
parser.add_argument("--week", type=int, choices=range(1, 61))
args = parser.parse_args()
now = datetime.now(timezone.utc)
season, estimated_week = season_calendar(now)
manual = args.week is not None
# Regular season estimates stop at Week 15; January bowl deadlines are irregular.
if not manual and (now.astimezone(CENTRAL).month in range(2, 8) or estimated_week < 1):
    print("[WAITING] Outside the estimated contest season. Select the latest week manually if picks are available.", flush=True)
    raise SystemExit(0)
target_week = args.week if manual else min(estimated_week, 15)
print(f"Expected week: W{target_week} (season {season}; {'manual' if manual else 'estimated'})", flush=True)
start = time.perf_counter()
try:
    print("Getting cached standings from Cloudflare...", flush=True)
    standings_index = load_cached_standings(target_week, season, manual)
    latest_week = max(info["week"] for info in standings_index.values())
    print("Cached standings loaded. Newer official weeks may not yet be synchronized.", flush=True)
except Exception as error:
    print(f"Cache unavailable: {error}. Falling back to live standings.", flush=True)
    standings_html = get_page(STANDINGS_URL)
    standings_soup = BeautifulSoup(standings_html, "html.parser")
    title = standings_soup.find(id="ctl00_main_lblTitle")
    match = re.search(r"\b20\d{2}\b", title.get_text(strip=True)) if title else None
    if not match:
        raise RuntimeError("No valid live contest season found")
    if int(match.group()) != season:
        print(f"[WAITING] Official standings are for season {match.group()}, not {season}. No picks copied.", flush=True)
        raise SystemExit(0)
    table = standings_soup.find("table", id="ctl00_main_tbl")
    standings_index = build_standings_index(BeautifulSoup(str(table), "html.parser")) if table else []
    if not standings_index:
        raise RuntimeError("No valid live standings found")
    latest_week = max(info["latest_week"] for info in standings_index)

if (manual and latest_week != target_week) or (not manual and latest_week < target_week) or not has_week_entries(standings_index, latest_week):
    print(f"[WAITING] Season {season}, Week {target_week} picks are not available as the latest official picks. No picks copied.", flush=True)
    raise SystemExit(0)
target_week = latest_week
print(f"Selected picks: {season} W{target_week}", flush=True)

print(f"[PERFORMANCE] Standings retrieval and indexing: {time.perf_counter() - start:.2f}s", flush=True)


# ============================================================
# GET EACH PERSON
# ============================================================

results = []


def prepare_person(person):
    """Find the newest entry and download/parse that entry if present."""

    week = ""
    entry_id = ""
    tiebreaker_1 = ""
    tiebreaker_2 = ""
    picks = {}

    try:

        entry_info = find_latest_entry(
            standings_index,
            person
        )

        if (
            not entry_info
            or entry_info["week"] != target_week
            or not entry_info["entry_id"]
        ):

            if entry_info:

                week = entry_info["week"]

                message = (
                    f"Latest week: W{week} - "
                    "no picks submitted; blank placeholder."
                )

            else:
                message = (
                    "No available entry found - "
                    "using blank placeholder."
                )

            return {
                "username": person,
                "display_name": DISPLAY_NAMES[person],
                "week": week,
                "entry_id": entry_id,
                "tiebreaker_1": tiebreaker_1,
                "tiebreaker_2": tiebreaker_2,
                "picks": picks,
                "message": message,
                "warnings": []
            }

        week = entry_info["week"]
        entry_id = entry_info["entry_id"]

        entry_url = (
            "http://www.chiphoward.com/"
            f"ContestEntryView.aspx?id={entry_id}"
        )

        entry_html = get_page(entry_url)

        start = time.perf_counter()

        parsed = parse_entry(entry_html)

        print(
            f"[PERFORMANCE] Parsing {DISPLAY_NAMES[person]}: "
            f"{time.perf_counter() - start:.3f}s",
            flush=True
        )

        tiebreaker_1 = parsed["tiebreaker_1"]
        tiebreaker_2 = parsed["tiebreaker_2"]
        picks = parsed["picks"]

        return {
            "username": person,
            "display_name": DISPLAY_NAMES[person],
            "week": week,
            "entry_id": entry_id,
            "tiebreaker_1": tiebreaker_1,
            "tiebreaker_2": tiebreaker_2,
            "picks": picks,
            "message": (
                f"Latest week: W{week}, Entry ID: {entry_id}, "
                f"Successfully read: {DISPLAY_NAMES[person]}"
            ),
            "warnings": parsed["warnings"]
        }

    except Exception as error:

        return {
            "username": person,
            "display_name": DISPLAY_NAMES[person],
            "week": "",
            "entry_id": "",
            "tiebreaker_1": "",
            "tiebreaker_2": "",
            "picks": {},
            "message": (
                f"Error reading {person}: {error} - "
                "using blank placeholder."
            ),
            "warnings": []
        }


# Download entry pages concurrently. The standings page is still
# downloaded exactly once, and each person is still restricted to
# the newest week only. MAX_WORKERS is set near the top of the file.

print(
    f"Downloading and parsing entries with up to "
    f"{MAX_WORKERS} simultaneous requests..."
)
print()

entries_start = time.perf_counter()

with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:

    future_to_person = {
        executor.submit(prepare_person, person): person
        for person in PEOPLE
    }

    completed = 0

    for future in as_completed(future_to_person):

        person = future_to_person[future]
        completed += 1

        result = future.result()

        print(
            f"[{completed}/{len(PEOPLE)}] "
            f"{person}: {result['message']}"
        )

        for warning in result["warnings"]:
            print(
                f"  Warning: {warning}"
            )

        results.append(result)

print(
    f"[PERFORMANCE] All entries completed: "
    f"{time.perf_counter() - entries_start:.2f}s",
    flush=True
)

print()


# ============================================================
# SORT EVERYTHING BY DISPLAY NAME
# ============================================================

results = sorted(
    results,
    key=lambda result: result[
        "display_name"
    ].lower()
)


# ============================================================
# SHOW THE FINAL ORDER
# ============================================================

print()
print(
    "FINAL ALPHABETICAL ORDER:"
)

print()

for number, result in enumerate(
    results,
    start=1
):

    print(
        f"{number}. "
        f"{result['display_name']} "
        f"({result['username']})"
    )

print()


# ============================================================
# BUILD GOOGLE SHEETS TABLE
# ============================================================

if not any(result["picks"] for result in results):
    raise RuntimeError("No picks could be parsed from the latest entries. No picks copied.")

output_rows = []


# ============================================================
# TIEBREAKER ROW
# ============================================================

tiebreaker_row = []

for result in results:

    tiebreaker_row.append(
        result["tiebreaker_1"]
    )

    tiebreaker_row.append(
        result["tiebreaker_2"]
    )

output_rows.append(
    tiebreaker_row
)


# ============================================================
# GAME ROWS
# ============================================================

highest_game_number = 0

for result in results:

    if result["picks"]:

        highest_in_entry = max(
            result["picks"].keys()
        )

        if (
            highest_in_entry
            > highest_game_number
        ):

            highest_game_number = (
                highest_in_entry
            )


if highest_game_number == 0:

    highest_game_number = 10


print(
    f"Building "
    f"{highest_game_number} game row(s)."
)

print()


for game_number in range(
    1,
    highest_game_number + 1
):

    row = []

    for result in results:

        pick = result["picks"].get(
            game_number,
            ""
        )

        row.append(
            pick
        )

        row.append(
            ""
        )

    output_rows.append(
        row
    )


# ============================================================
# BUILD GOOGLE SHEETS TEXT
# ============================================================

clipboard_text = "\n".join(
    "\t".join(row)
    for row in output_rows
)


# ============================================================
# MAC CLIPBOARD
#
# If running on your Mac, pbcopy exists and the picks will
# still be copied directly to your Mac clipboard.
#
# On the online server, pbcopy does not exist, so this section
# simply gets skipped.
# ============================================================

if shutil.which("pbcopy"):

    subprocess.run(
        ["pbcopy"],
        input=clipboard_text.encode(
            "utf-8"
        ),
        check=True
    )

    print()

    print(
        "Copied to clipboard. "
        "Click the FIRST tiebreaker cell "
        "(top-left), then paste "
        "(Command + V)."
    )

    print()


# ============================================================
# ONLINE VERSION DATA
#
# The web app will read the data between these two markers.
# This does NOT interfere with the Mac version.
# ============================================================

print(
    "=== CLIPBOARD_DATA_START ==="
)

print(
    clipboard_text
)

print(
    "=== CLIPBOARD_DATA_END ==="
)


# ============================================================
# DONE
# ============================================================

print()
print("DONE")
print()


for result in results:

    if result["entry_id"]:

        print(
            f"{result['display_name']}: "
            f"W{result['week']} "
            f"(Entry {result['entry_id']})"
        )

    else:

        print(
            f"{result['display_name']}: "
            f"MISSING - blank placeholder used"
        )


print()


missing = [
    result["display_name"]
    for result in results
    if not result["entry_id"]
]


if missing:

    print(
        "Heads up - these people had no picks found "
        "and were left blank so the columns still line up:"
    )

    for name in missing:

        print(
            f"  - {name}"
        )

    print()


print(
    f"[PERFORMANCE] TOTAL EXECUTION TIME: "
    f"{time.perf_counter() - SCRIPT_START:.2f}s",
    flush=True
)
