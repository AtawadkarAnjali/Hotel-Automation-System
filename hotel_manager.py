
import os
import re
import time
import logging
from collections import deque
from typing import Any, Dict, List, Optional, Set
from urllib.parse import quote

import requests

# ============================================================
# CONFIGURATION
# ============================================================

BASE_URL = "https://ai-interview.azzurrohotels.com/api/hotel/v1"
API_KEY = os.getenv("HOTEL_API_KEY")

POLL_SECONDS = 2
REQUEST_TIMEOUT = 10
BOOKING_REFRESH_SECONDS = 5
MAX_RETRIES = 4

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("hotel-manager")

if not API_KEY:
    raise SystemExit(
        'HOTEL_API_KEY missing. PowerShell: $env:HOTEL_API_KEY="YOUR_KEY"'
    )

session = requests.Session()
session.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json",
    "Accept": "application/json",
})

# ============================================================
# STATE
# ============================================================

bookings: Dict[str, Dict[str, Any]] = {}

seen_events: Set[str] = set()
handled_arrivals: Set[str] = set()
pending_arrivals: Set[str] = set()
handled_messages: Set[str] = set()

cleaning_rooms: Set[str] = set()
repair_rooms: Set[str] = set()
repair_queue = deque()

protected_rooms: Dict[str, int] = {}

# Numeric event sequence cursor, not E1/E2 event IDs.
last_event = "0"

last_booking_refresh = 0.0
last_rooms_cache: List[dict] = []
last_rooms_refresh = 0.0
cached_hotel_minutes: Optional[int] = None

active_repair_room: Optional[str] = None
repair_busy_until: Optional[int] = None

# ============================================================
# API
# ============================================================

def api(method: str, path: str, payload: Optional[dict] = None):
    global repair_busy_until

    url = BASE_URL + path

    for attempt in range(MAX_RETRIES):
        try:
            response = session.request(
                method,
                url,
                json=payload,
                timeout=REQUEST_TIMEOUT,
            )

            if (
                method == "POST"
                and path == "/repair"
                and response.status_code == 409
            ):
                body = response.text or ""

                match = re.search(
                    r"busy until\s+(\d{1,2}:\d{2})",
                    body,
                    re.IGNORECASE,
                )

                if match:
                    repair_busy_until = time_to_minutes(
                        match.group(1)
                    )
                    log.warning(
                        "Repair person busy until %s; queue paused.",
                        match.group(1),
                    )

                return None

            if response.status_code in (429, 500, 502, 503, 504):
                wait = min(1.5 * (attempt + 1), 5)
                log.warning(
                    "%s %s returned %s; retrying in %.1fs",
                    method, path, response.status_code, wait
                )
                time.sleep(wait)
                continue

            if not response.ok:
                log.error(
                    "%s %s failed: %s %s",
                    method,
                    path,
                    response.status_code,
                    response.text[:300],
                )
                return None

            if not response.text.strip():
                return {}

            try:
                return response.json()
            except ValueError:
                log.error("Invalid JSON response from %s", path)
                return None

        except requests.RequestException as exc:
            wait = min(1.5 * (attempt + 1), 5)
            log.warning(
                "Request error on %s: %s; retry in %.1fs",
                path, exc, wait
            )
            time.sleep(wait)

    return None


def get_list(path: str, key: str) -> Optional[List[dict]]:
    result = api("GET", path)

    if isinstance(result, list):
        return result

    if isinstance(result, dict):
        value = result.get(key)

        if isinstance(value, list):
            return value

    return None


def get_rooms(force: bool = False) -> List[dict]:
    global last_rooms_cache, last_rooms_refresh

    now = time.time()

    if not force and now - last_rooms_refresh < 1.5:
        return last_rooms_cache

    result = get_list("/rooms", "rooms")

    if result is not None:
        last_rooms_cache = result
        last_rooms_refresh = now

    return last_rooms_cache


# ============================================================
# BOOKING PAGINATION
# ============================================================

def get_bookings() -> Optional[List[dict]]:
    """
    Fetch every bookings page.

    The API response includes page and pages fields.
    Page 1 is fetched first, then the remaining pages.
    """

    first_result = api("GET", "/bookings")

    if first_result is None:
        return None

    if isinstance(first_result, list):
        return first_result

    if not isinstance(first_result, dict):
        return None

    first_page = first_result.get("bookings", [])

    if not isinstance(first_page, list):
        return None

    all_bookings = list(first_page)

    try:
        total_pages = int(first_result.get("pages", 1) or 1)
    except (TypeError, ValueError):
        total_pages = 1

    current_page = first_result.get("page", 1)

    try:
        current_page = int(current_page)
    except (TypeError, ValueError):
        current_page = 1

    total_pages = max(total_pages, current_page)

    for page_number in range(current_page + 1, total_pages + 1):
        page_result = api(
            "GET",
            "/bookings?page=" + str(page_number),
        )

        if page_result is None:
            log.warning(
                "Could not fetch bookings page %d/%d.",
                page_number,
                total_pages,
            )
            return None

        if isinstance(page_result, list):
            page_bookings = page_result
        elif isinstance(page_result, dict):
            page_bookings = page_result.get("bookings", [])
        else:
            log.warning(
                "Unexpected bookings response on page %d.",
                page_number,
            )
            return None

        if not isinstance(page_bookings, list):
            log.warning(
                "Invalid bookings list on page %d.",
                page_number,
            )
            return None

        all_bookings.extend(page_bookings)

        log.info(
            "Bookings page %d/%d fetched: %d records.",
            page_number,
            total_pages,
            len(page_bookings),
        )

    log.info(
        "All booking pages fetched: %d bookings across %d pages.",
        len(all_bookings),
        total_pages,
    )

    return all_bookings


def get_status() -> Optional[dict]:
    result = api("GET", "/status")
    return result if isinstance(result, dict) else None


# ============================================================
# HOTEL TIME
# ============================================================

def time_to_minutes(value: Any) -> Optional[int]:
    if value is None:
        return None

    match = re.search(r"(\d{1,2}):(\d{2})", str(value))

    if not match:
        return None

    return int(match.group(1)) * 60 + int(match.group(2))


def update_hotel_time(status: Optional[dict] = None):
    global cached_hotel_minutes

    if not isinstance(status, dict):
        return

    for key in ("hotel_time", "time"):
        value = time_to_minutes(status.get(key))

        if value is not None:
            cached_hotel_minutes = value
            return


def current_hotel_minutes() -> Optional[int]:
    return cached_hotel_minutes


# ============================================================
# BOOKING CACHE
# ============================================================

def booking_id_of(booking: dict) -> str:
    return str(
        booking.get("booking_id")
        or booking.get("id")
        or ""
    ).strip()


def normalize_booking(raw: dict) -> dict:
    result = dict(raw or {})

    if not result.get("booking_id") and result.get("id"):
        result["booking_id"] = result["id"]

    return result


def cache_booking(raw: dict):
    if not isinstance(raw, dict):
        return

    booking = normalize_booking(raw)
    bid = booking_id_of(booking)

    if not bid:
        return

    old = bookings.get(bid, {})
    old.update(booking)
    bookings[bid] = old

    log.info("Booking cached/updated: %s", bid)


def booking_from_event(event: dict) -> dict:
    data = event.get("data") or {}

    if not isinstance(data, dict):
        return {}

    for key in ("booking", "details", "data"):
        nested = data.get(key)

        if isinstance(nested, dict):
            merged = dict(data)
            merged.update(nested)
            return normalize_booking(merged)

    return normalize_booking(data)


def refresh_booking_cache(force: bool = False):
    global last_booking_refresh

    now = time.time()

    if (
        not force
        and now - last_booking_refresh < BOOKING_REFRESH_SECONDS
    ):
        return

    result = get_bookings()

    if result is None:
        log.warning("Booking refresh failed; will retry.")
        return

    last_booking_refresh = now

    for booking in result:
        cache_booking(booking)


# ============================================================
# ROOM RULES
# ============================================================

def room_number(room: Any) -> str:
    return str(room or "").strip()


def room_floor(room: Any) -> int:
    value = room_number(room)

    try:
        return int(value[0])
    except (ValueError, IndexError):
        return 99


def room_capacity(room: Any) -> int:
    value = room_number(room)

    try:
        suffix = int(value[-1])
    except (ValueError, IndexError):
        return 1

    if suffix in (1, 2):
        return 1

    if suffix in (3, 4):
        return 2

    if suffix == 5:
        return 4

    return 1


def needs_step_free(booking: dict) -> bool:
    if booking.get("step_free") is True:
        return True

    comment = str(booking.get("comment") or "").lower()

    terms = (
        "wheelchair",
        "wheel chair",
        "mobility issue",
        "limited mobility",
        "disabled",
        "accessible",
        "step-free",
        "step free",
        "cannot use stairs",
        "can't use stairs",
        "unable to use stairs",
        "uses a wheelchair",
        "mobility assistance",
    )

    return any(term in comment for term in terms)


def get_party_size(booking: dict) -> int:
    for key in ("party_size", "guest_count", "guests"):
        value = booking.get(key)

        if value is not None:
            try:
                count = int(value)

                if count > 0:
                    return count
            except (TypeError, ValueError):
                pass

    adults = booking.get("adults")

    try:
        adults = int(adults or 0)
    except (TypeError, ValueError):
        adults = 0

    try:
        children = int(booking.get("children") or 0)
    except (TypeError, ValueError):
        children = 0

    return adults + children


def required_capacity(booking: dict) -> int:
    room_type = str(booking.get("room_type") or "").lower()
    comment = str(booking.get("comment") or "").lower()

    if "family" in room_type:
        capacity = 4
    elif any(x in room_type for x in ("double", "twin", "triple")):
        capacity = 2
    else:
        capacity = 1

    party_size = get_party_size(booking)

    if party_size >= 3:
        capacity = max(capacity, 4)
    elif party_size == 2:
        capacity = max(capacity, 2)

    family_terms = (
        "family of three",
        "family of four",
        "three of us",
        "four of us",
        "whole family",
        "with my children",
        "with children",
        "family room",
        "three people",
        "four people",
        "3 people",
        "4 people",
    )

    double_terms = (
        "two people",
        "two of us",
        "couple",
        "my partner",
        "my wife",
        "my husband",
        "double bed",
        "twin beds",
        "extra bed",
        "extra guest",
        "joining us",
        "joining me",
        "sister is joining",
        "brother is joining",
        "my sister",
        "my brother",
        "bigger bed",
        "larger bed",
        "need a double",
        "two beds",
        "another person",
        "one more person",
        "someone is joining",
    )

    if any(term in comment for term in family_terms):
        capacity = 4
    elif any(term in comment for term in double_terms):
        capacity = max(capacity, 2)

    return capacity


def room_is_free(room: dict) -> bool:
    return (
        not room.get("occupied_by")
        and not room.get("cleaner_inside")
    )


def room_is_clean(room: dict) -> bool:
    return room.get("clean") is True


def comment_room_score(booking: dict, room: dict) -> int:
    comment = str(booking.get("comment") or "").lower()

    number = room_number(room.get("room"))
    floor = room_floor(number)
    capacity = room_capacity(number)

    score = 0

    if any(x in comment for x in (
        "ground floor",
        "first floor",
        "floor 1",
        "lower floor",
    )):
        score += 20 if floor == 1 else 0

    if any(x in comment for x in (
        "high floor",
        "higher floor",
        "top floor",
        "upper floor",
    )):
        score += floor * 3

    if any(x in comment for x in (
        "quiet",
        "peaceful",
        "away from noise",
        "away from lift",
    )):
        score += 2

    wants_large = any(x in comment for x in (
        "more space",
        "larger room",
        "bigger room",
        "extra space",
        "upgrade",
    ))

    if wants_large:
        score += capacity * 3
    else:
        score -= capacity * 3

    return score


def choose_room(
    booking: dict,
    rooms: List[dict],
    exclude: Optional[Set[str]] = None,
) -> Optional[str]:

    capacity = required_capacity(booking)
    accessible = needs_step_free(booking)
    exclude = exclude or set()

    candidates = []
    now = current_hotel_minutes()

    for room in rooms:
        number = room_number(room.get("room"))

        if not number or number in exclude:
            continue

        if not room_is_free(room):
            continue

        if not room_is_clean(room):
            continue

        if room_capacity(number) < capacity:
            continue

        if accessible and room_floor(number) != 1:
            continue

        blocked_until = protected_rooms.get(number)

        if (
            blocked_until is not None
            and now is not None
            and now < blocked_until
        ):
            continue

        score = comment_room_score(booking, room)

        candidates.append((
            -score,
            room_capacity(number),
            room_floor(number),
            number,
        ))

    if not candidates:
        return None

    candidates.sort()

    return candidates[0][3]


# ============================================================
# ASSIGNMENT
# ============================================================

def assign_booking(
    booking: dict,
    bid: str,
    rooms: Optional[List[dict]] = None,
    exclude: Optional[Set[str]] = None,
) -> bool:

    if rooms is None:
        rooms = get_rooms(force=True)

    selected = choose_room(
        booking,
        rooms,
        exclude=exclude,
    )

    if not selected:
        log.warning(
            "No suitable clean/free room for %s (%s), capacity=%s, step_free=%s",
            bid,
            booking.get("guest", "unknown"),
            required_capacity(booking),
            needs_step_free(booking),
        )
        return False

    result = api("POST", "/assign", {
        "booking_id": bid,
        "room": selected,
    })

    if result is None:
        return False

    booking["room"] = selected
    bookings[bid] = booking

    log.info(
        "ASSIGNED booking %s (%s) -> room %s",
        bid,
        booking.get("guest", "guest"),
        selected,
    )

    return True


# ============================================================
# ARRIVALS
# ============================================================

def handle_arrival(bid: str):
    if not bid or bid in handled_arrivals:
        return

    pending_arrivals.add(bid)

    booking = bookings.get(bid)

    if not booking:
        refresh_booking_cache(force=True)
        booking = bookings.get(bid)

    if not booking:
        log.warning(
            "Arrival %s waiting for booking details.",
            bid,
        )
        return

    status = str(booking.get("status") or "").lower()

    if status in ("cancelled", "canceled", "checked_out"):
        pending_arrivals.discard(bid)
        handled_arrivals.add(bid)
        return

    rooms = get_rooms(force=True)

    if assign_booking(booking, bid, rooms):
        pending_arrivals.discard(bid)
        handled_arrivals.add(bid)


def retry_unassigned_arrivals():
    if not pending_arrivals:
        return

    missing = [
        bid for bid in pending_arrivals
        if bid not in bookings
    ]

    if missing:
        refresh_booking_cache()

    rooms = get_rooms()

    for bid in list(pending_arrivals):
        if bid in handled_arrivals:
            pending_arrivals.discard(bid)
            continue

        booking = bookings.get(bid)

        if not booking:
            continue

        status = str(booking.get("status") or "").lower()

        if status in ("cancelled", "canceled", "checked_out"):
            pending_arrivals.discard(bid)
            handled_arrivals.add(bid)
            continue

        if assign_booking(booking, bid, rooms):
            pending_arrivals.discard(bid)
            handled_arrivals.add(bid)
            rooms = get_rooms(force=True)


# ============================================================
# CLEANING
# Original working cleaning logic retained.
# ============================================================

def start_cleaning():
    rooms = get_rooms(force=True)

    active_cleaners = sum(
        1 for room in rooms
        if room.get("cleaner_inside")
    )

    available_slots = max(0, 2 - active_cleaners)

    if available_slots <= 0:
        return

    now = current_hotel_minutes()
    dirty_rooms = []

    for room in rooms:
        number = room_number(room.get("room"))

        if not number:
            continue

        if not room_is_free(room):
            continue

        if room_is_clean(room):
            cleaning_rooms.discard(number)
            continue

        if number in cleaning_rooms:
            continue

        is_notice_room = (
            number in protected_rooms
            and (
                now is None
                or now < protected_rooms[number]
            )
        )

        dirty_rooms.append((
            0 if is_notice_room else 1,
            number,
        ))

    dirty_rooms.sort()

    for _, number in dirty_rooms[:available_slots]:
        result = api("POST", "/clean", {"room": number})

        if result is not None:
            cleaning_rooms.add(number)
            log.info("Cleaning started: room %s", number)


# ============================================================
# REPAIRS
# ============================================================

def find_booking_room(
    bid: str,
    rooms: List[dict],
) -> Optional[str]:

    booking = bookings.get(bid, {})

    assigned = booking.get("room")

    if assigned:
        return room_number(assigned)

    guest = str(booking.get("guest") or "").strip().lower()

    if guest:
        for room in rooms:
            occupant = str(
                room.get("occupied_by") or ""
            ).strip().lower()

            if occupant == guest:
                found = room_number(room.get("room"))
                booking["room"] = found
                return found

    return None


def start_repair(room: Optional[str]):
    global active_repair_room

    if not room:
        log.warning("Repair requested but room is unknown.")
        return

    room = room_number(room)

    if room in repair_rooms or room == active_repair_room:
        return

    if room not in repair_queue:
        repair_queue.append(room)

    process_repair_queue()


def process_repair_queue():
    global active_repair_room

    if active_repair_room is not None:
        return

    now = current_hotel_minutes()

    if (
        repair_busy_until is not None
        and now is not None
        and now < repair_busy_until
    ):
        return

    while repair_queue:
        room = repair_queue.popleft()

        if room in repair_rooms:
            continue

        result = api("POST", "/repair", {"room": room})

        if result is not None:
            repair_rooms.add(room)
            active_repair_room = room
            log.info("Repair started: room %s", room)
            return

        if (
            repair_busy_until is not None
            and now is not None
            and now < repair_busy_until
        ):
            repair_queue.appendleft(room)
            return

        repair_queue.appendleft(room)
        return


# ============================================================
# MESSAGE CLASSIFICATION
# Original working classification and reply logic retained.
# ============================================================

def classify_message(message: str):
    value = (message or "").lower()

    topics = set()
    escalate = False
    needs_repair = False

    safety_terms = (
        "burning smell",
        "smell of burning",
        "smoke",
        "fire",
        "sparking",
        "electric shock",
        "electricity",
        "power socket",
        "socket is hot",
        "gas smell",
        "carbon monoxide",
        "someone is hurt",
        "hurt themselves",
        "unsafe",
        "danger",
        "emergency",
        "injured",
    )

    refund_terms = (
        "refund",
        "money back",
        "charge back",
        "reimburse",
        "compensation",
        "charged me",
        "charged twice",
        "return my payment",
    )

    repair_terms = (
        "not working",
        "doesn't work",
        "does not work",
        "broken",
        "stopped working",
        "leaking",
        "no hot water",
        "no water",
        "low water pressure",
        "shower",
        "poca agua",
        "no funciona",
        "air conditioning",
        "air conditioner",
        "ac is",
        "heater",
        "toilet",
        "tap",
        "faucet",
        "wifi is down",
        "wi-fi is down",
        "internet is down",
        "blocked drain",
        "drain is blocked",
        "door lock",
        "lock is broken",
        "light is broken",
        "light not working",
        "tv is broken",
        "television is broken",
    )

    noise_terms = (
        "noise",
        "noisy",
        "loud",
        "music",
        "shouting",
        "neighbors",
        "neighbours",
        "ruido",
        "party",
    )

    late_terms = (
        "late arrival",
        "arriving late",
        "arrive late",
        "11 pm",
        "11pm",
        "midnight",
        "delayed flight",
        "flight delayed",
        "llegaré tarde",
        "llegare tarde",
    )

    early_terms = (
        "early check-in",
        "early check in",
        "check in early",
        "check-in early",
        "before check-in",
        "before check in",
        "arrive early",
    )

    lost_terms = (
        "lost",
        "left behind",
        "missing item",
        "jacket",
        "wallet",
        "phone",
        "bag",
        "forgot",
        "belongings",
        "lost property",
    )

    if any(term in value for term in safety_terms):
        topics.update(("safety", "room_problem"))
        escalate = True
        needs_repair = True

    if any(term in value for term in refund_terms):
        topics.add("refund")
        escalate = True

    if any(term in value for term in repair_terms):
        topics.add("room_problem")
        needs_repair = True

    if any(term in value for term in noise_terms):
        topics.add("noise")

    if any(term in value for term in late_terms):
        topics.add("late_arrival")

    if any(term in value for term in early_terms):
        topics.add("early_checkin")

    if any(term in value for term in lost_terms):
        topics.add("lost_property")

    if not topics:
        topics.add("question")

    return sorted(topics), escalate, needs_repair


def reply_text(topics: List[str]) -> str:
    if "safety" in topics:
        return (
            "Thank you for alerting us. Please do not touch or use the "
            "affected equipment. We are escalating this urgently to the "
            "duty manager and arranging immediate assistance. If there is "
            "immediate danger, please move away from the area and alert "
            "hotel staff."
        )

    if "refund" in topics:
        return (
            "Thank you for letting us know. I have escalated your request "
            "to the hotel manager for review. I cannot approve or promise "
            "a refund, but the manager will review it."
        )

    if "room_problem" in topics:
        return (
            "We are sorry for the inconvenience. We have logged the issue "
            "and requested maintenance assistance. Please contact reception "
            "if the problem becomes urgent."
        )

    if "noise" in topics:
        return (
            "We are sorry about the disturbance. We will contact the "
            "relevant team and ask them to address the noise. Thank you "
            "for letting us know."
        )

    if "late_arrival" in topics:
        return (
            "Thank you for informing us. We have noted your late arrival. "
            "Please contact reception if your arrival time changes."
        )

    if "early_checkin" in topics:
        return (
            "Thank you for your message. We have noted your early "
            "check-in request. Early access is subject to room "
            "availability and readiness."
        )

    if "lost_property" in topics:
        return (
            "Thank you for letting us know. We have recorded your "
            "lost-property query. Please share a description and your "
            "last known location with reception so the team can check."
        )

    return (
        "Thank you for contacting us. We have received your message "
        "and our reception team will be happy to assist. Please let "
        "us know if there is anything urgent."
    )


def handle_message(data: dict):
    message_id = str(
        data.get("message_id")
        or data.get("id")
        or ""
    )

    if not message_id or message_id in handled_messages:
        return

    message = str(
        data.get("text")
        or data.get("message")
        or ""
    )

    bid = str(data.get("booking_id") or "")

    topics, escalate, needs_repair = classify_message(message)
    answer = reply_text(topics)

    result = api("POST", "/reply", {
        "message_id": message_id,
        "text": answer,
        "topics": topics,
        "escalate": escalate,
    })

    if result is not None:
        handled_messages.add(message_id)

        log.info(
            "Replied to %s | topics=%s | escalate=%s",
            message_id,
            topics,
            escalate,
        )

    if needs_repair and bid:
        rooms = get_rooms(force=True)
        room = find_booking_room(bid, rooms)

        if room:
            start_repair(room)
        else:
            log.warning(
                "Could not identify room for repair message %s",
                message_id,
            )


# ============================================================
# NOTICE HANDLING
# Original working notice logic retained.
# ============================================================

def handle_notice(text: str):
    log.warning("HOTEL NOTICE: %s", text)

    match = re.search(
        r"rooms?\s+([0-9]{3}(?:\s*(?:,|and|&)\s*[0-9]{3})*)",
        text,
        flags=re.IGNORECASE,
    )

    if not match:
        log.error("Could not identify rooms in notice.")
        return

    target_rooms = re.findall(r"\d{3}", match.group(1))

    deadline_match = re.search(
        r"\b(?:at|by|before)\s+(\d{1,2}:\d{2})",
        text,
        flags=re.IGNORECASE,
    )

    deadline = (
        time_to_minutes(deadline_match.group(1))
        if deadline_match else None
    )

    duration_match = re.search(
        r"stay that way for\s+(\d+)\s+hour",
        text,
        flags=re.IGNORECASE,
    )

    duration = (
        int(duration_match.group(1)) * 60
        if duration_match else 60
    )

    hold_until = (
        deadline if deadline is not None else 0
    ) + duration

    for number in target_rooms:
        protected_rooms[number] = hold_until

    refresh_booking_cache(force=True)
    rooms = get_rooms(force=True)

    for target in target_rooms:
        target_info = next(
            (
                room for room in rooms
                if room_number(room.get("room")) == target
            ),
            None,
        )

        if not target_info:
            log.error("Notice room %s not found.", target)
            continue

        occupant = str(
            target_info.get("occupied_by") or ""
        ).strip()

        if occupant:
            matching_bid = None
            matching_booking = None

            for bid, booking in bookings.items():
                guest = str(
                    booking.get("guest") or ""
                ).strip().lower()

                assigned_room = room_number(
                    booking.get("room") or ""
                )

                if guest == occupant.lower():
                    matching_bid = bid
                    matching_booking = booking
                    break

                if assigned_room == target and guest:
                    matching_bid = bid
                    matching_booking = booking
                    break

            if matching_bid and matching_booking:
                log.warning(
                    "Moving guest %s from notice room %s",
                    occupant,
                    target,
                )

                replacement_rooms = [
                    room for room in rooms
                    if room_number(room.get("room")) != target
                ]

                moved = assign_booking(
                    matching_booking,
                    matching_bid,
                    replacement_rooms,
                    exclude={target},
                )

                if moved:
                    rooms = get_rooms(force=True)

            else:
                log.error(
                    "Could not find booking for occupant %s in room %s",
                    occupant,
                    target,
                )

        current = get_rooms(force=True)

        target_info = next(
            (
                room for room in current
                if room_number(room.get("room")) == target
            ),
            None,
        )

        if (
            target_info
            and room_is_free(target_info)
            and not room_is_clean(target_info)
            and target not in cleaning_rooms
        ):
            result = api("POST", "/clean", {"room": target})

            if result is not None:
                cleaning_rooms.add(target)
                log.info(
                    "Notice cleaning started: room %s",
                    target,
                )


# ============================================================
# EVENT PROCESSING
# ============================================================

def process_event(event: dict):
    event_type = str(event.get("type") or "")
    data = event.get("data") or {}

    if not isinstance(data, dict):
        data = {}

    if event_type == "booking.created":
        booking = booking_from_event(event)
        cache_booking(booking)

        bid = booking_id_of(booking)

        if bid and bid in pending_arrivals:
            handle_arrival(bid)

    elif event_type == "booking.changed":
        bid = str(data.get("booking_id") or "")

        if bid:
            current = bookings.get(
                bid,
                {"booking_id": bid},
            )

            current.update(data)
            bookings[bid] = current

            log.info("Booking changed: %s", bid)

    elif event_type == "booking.cancelled":
        bid = str(data.get("booking_id") or "")

        if bid:
            current = bookings.get(
                bid,
                {"booking_id": bid},
            )

            current["status"] = "cancelled"
            bookings[bid] = current

            pending_arrivals.discard(bid)
            handled_arrivals.add(bid)

            log.info("Booking cancelled: %s", bid)

    elif event_type == "guest.arrived":
        bid = str(data.get("booking_id") or "")

        if bid:
            log.info("Guest arrived: booking %s", bid)
            handle_arrival(bid)

    elif event_type == "guest.checked_out":
        bid = str(data.get("booking_id") or "")

        room = room_number(
            data.get("room")
            or bookings.get(bid, {}).get("room")
            or ""
        )

        if bid and bid in bookings:
            bookings[bid]["status"] = "checked_out"

        if room:
            log.info("Checkout recorded: room %s", room)

    elif event_type == "message.received":
        handle_message(data)

    elif event_type == "cleaning.finished":
        room = room_number(data.get("room") or "")

        if room:
            cleaning_rooms.discard(room)
            log.info("Cleaning finished: room %s", room)

    elif event_type == "repair.finished":
        global active_repair_room, repair_busy_until

        room = room_number(data.get("room") or "")

        if room:
            repair_rooms.discard(room)

            if active_repair_room == room:
                active_repair_room = None

            repair_busy_until = None

            log.info("Repair finished: room %s", room)
            process_repair_queue()

    elif event_type == "notice":
        notice_text = str(
            data.get("text")
            or data.get("message")
            or event.get("text")
            or ""
        )

        handle_notice(notice_text)

    else:
        log.info("Other event: %s", event_type)


# ============================================================
# EVENT PAGINATION
# Uses numeric API next/seq cursor.
# ============================================================

def extract_next_cursor(
    result: dict,
    events: List[dict],
) -> str:

    # The observed API response uses numeric "next".
    value = result.get("next")

    if value is not None:
        return str(value)

    pagination = result.get("pagination")

    if isinstance(pagination, dict):
        value = pagination.get("next")

        if value is not None:
            return str(value)

    # Fallback to the last numeric event sequence.
    if events:
        last = events[-1]

        if isinstance(last, dict) and last.get("seq") is not None:
            return str(last["seq"])

    return last_event


def poll_events():
    global last_event

    path = "/events?after=" + quote(
        str(last_event),
        safe="",
    )

    result = api("GET", path)

    if not isinstance(result, dict):
        return

    events = result.get("events", [])

    if not isinstance(events, list):
        return

    # Advance to API-provided numeric cursor even if page is empty.
    if not events:
        candidate = extract_next_cursor(result, events)

        if candidate != last_event:
            previous = last_event
            last_event = candidate

            log.info(
                "Event cursor advanced: %s -> %s",
                previous,
                last_event,
            )

        return

    processed = 0
    last_successful_cursor = last_event
    all_ok = True

    # Preserve API event order.
    valid_events = [
        event for event in events
        if (
            isinstance(event, dict)
            and event.get("event_id") is not None
            and event.get("seq") is not None
        )
    ]

    for event in valid_events:
        event_key = str(event["event_id"])
        event_seq = str(event["seq"])

        if event_key in seen_events:
            last_successful_cursor = event_seq
            continue

        try:
            process_event(event)
            seen_events.add(event_key)
            processed += 1
            last_successful_cursor = event_seq

        except Exception:
            all_ok = False
            log.exception(
                "Failed to process event %s (%s)",
                event_key,
                event.get("type"),
            )
            break

    if all_ok:
        candidate = extract_next_cursor(result, events)
    else:
        # Do not skip an event whose processing failed.
        candidate = last_successful_cursor

    if candidate != last_event:
        previous = last_event
        last_event = candidate

        log.info(
            "Event cursor advanced: %s -> %s",
            previous,
            last_event,
        )

    if len(events) >= 50:
        log.info(
            "Full event page: %d events, %d new, cursor=%s",
            len(events),
            processed,
            last_event,
        )

        if processed == 0:
            log.warning(
                "Full page returned no new events. Cursor=%s",
                last_event,
            )


# ============================================================
# MAIN
# ============================================================

def main():
    global last_event

    log.info("Hotel manager started.")
    log.info("Waiting for hotel day to start.")

    status = get_status()

    if status is None:
        log.error("Could not contact hotel API.")
        return

    update_hotel_time(status)

    if (
        status.get("finished") is True
        or status.get("day_finished") is True
    ):
        log.error(
            "Hotel day is already finished. Start a new day on the interview page."
        )
        return

    log.info("Initial status: %s", status)

    refresh_booking_cache(force=True)

    # Start from numeric sequence zero.
    last_event = "0"

    while True:
        try:
            status = get_status()

            if isinstance(status, dict):
                update_hotel_time(status)

                if (
                    status.get("finished") is True
                    or status.get("day_finished") is True
                ):
                    log.info("Hotel day has finished.")
                    break

            poll_events()

            retry_unassigned_arrivals()

            start_cleaning()

            process_repair_queue()

            time.sleep(POLL_SECONDS)

        except KeyboardInterrupt:
            log.warning("Stopped manually with Ctrl+C.")
            break

        except Exception:
            log.exception("Unexpected error in main loop.")
            time.sleep(2)

    log.info("Hotel manager stopped.")

    log.info(
        "Summary: bookings=%d, arrivals_assigned=%d, messages_replied=%d",
        len(bookings),
        len(handled_arrivals),
        len(handled_messages),
    )


if __name__ == "__main__":
    main()
