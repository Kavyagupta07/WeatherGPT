"""FastAPI entry point for WeatherGPT."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field, ValidationError, model_validator


from places import get_indian_place, normalized, search_india
from regions import canonical_search, local_place, region_places
from replay import DEMO_DATE, Impact, Replay


ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
OPENAI_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
IST = timezone(timedelta(hours=5, minutes=30))
REPLAY_CITIES = ("Mirzapur", "Varanasi", "Prayagraj")
CITIES_BY_ALIAS = {
    "mirzapur": "Mirzapur", "varanasi": "Varanasi", "banaras": "Varanasi",
    "prayagraj": "Prayagraj", "allahabad": "Prayagraj",
}
Mode = Literal["replay", "live"]
Tool = Literal["briefing", "forecast", "alerts", "clarify"]

app = FastAPI(title="WeatherGPT")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
replay = Replay()


class Scope(BaseModel):
    city: str = Field(min_length=1, max_length=140)
    place_id: int | None = Field(default=None, gt=0)
    start: int = Field(480, ge=0, lt=1440)
    end: int = Field(600, gt=0, le=1440)
    day_offset: int = Field(0, ge=0, le=6)
    alternate_start: int | None = Field(default=None, ge=0, le=1380)

    @model_validator(mode="after")
    def validate_interval(self):
        if self.start >= self.end:
            raise ValueError("The interval must end after it starts.")
        return self


class Request(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    mode: Mode = "replay"
    previous: Scope | None = None
    selected_place_id: int | None = Field(default=None, gt=0)


class Call(BaseModel):
    tool: Tool
    city: str | None = Field(min_length=1, max_length=140)
    start: int = Field(ge=0, lt=1440)
    end: int = Field(gt=0, le=1440)
    day_offset: int = Field(ge=0, le=6)
    alternate_start: int | None = Field(default=None, ge=0, le=1380)


class Scenario(BaseModel):
    name: str


TOOL = {
    "type": "function",
    "function": {
        "name": "weather_request",
        "description": "Resolve city and time scope and choose the backend weather tool. Use clarify for unsupported scope.",
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "tool": {"type": "string", "enum": ["briefing", "forecast", "alerts", "clarify"]},
                "city": {"type": ["string", "null"], "description": "Place name, optionally followed by a comma and an Indian state."},
                "start": {"type": "integer", "description": "Inclusive start, minutes after midnight IST."},
                "end": {"type": "integer", "description": "Exclusive end, minutes after midnight IST."},
                "day_offset": {"type": "integer", "description": "Days after the base date, 0 to 6."},
            },
            "required": ["tool", "city", "start", "end", "day_offset"],
            "additionalProperties": False,
        },
    },
}


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/state")
def state():
    return {**replay.status(), "assistant": "openai" if OPENAI_KEY else "built-in"}


@app.post("/api/scenario")
def scenario(body: Scenario):
    if body.name not in replay.scenarios:
        raise HTTPException(400, "Unknown replay scenario.")
    return replay.set_scenario(body.name)


def time_minutes(value):
    parts = value.split(":")
    return int(parts[0]) * 60 + (int(parts[1]) if len(parts) == 2 else 0)


TIME_RANGE = re.compile(r"\b(\d{1,2}(?::\d{2})?)\s*(?:–|-|to|se)\s*(\d{1,2}(?::\d{2})?)\b", re.I)
TIME_POINT = re.compile(
    r"\b(?:at\s+)(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b"
    r"|\b(\d{1,2})(?::(\d{2}))?\s*(?:(am|pm)\s*)?(?:baje|bje|बजे)(?=\W|$)"
    r"|\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b",
    re.I,
)
PROMPT_ALIASES = {
    "tomarrow": "tomorrow", "tommorow": "tomorrow", "tomorow": "tomorrow", "tmrw": "tomorrow",
    "kl": "kal", "aj": "aaj", "wealter": "weather", "wether": "weather", "weathr": "weather",
}
ALIAS_PATTERN = re.compile(r"\b(" + "|".join(PROMPT_ALIASES) + r")\b", re.I)


def normalize_prompt(message):
    return ALIAS_PATTERN.sub(lambda match: PROMPT_ALIASES[match[0].casefold()], message)


def hourly_window(message):
    match = TIME_POINT.search(message)
    if not match:
        return None
    first, second, third = (match.groups()[i:i + 3] for i in (0, 3, 6))
    hour_text, minute_text, meridiem = next(group for group in (first, second, third) if group[0])
    hour, minute = int(hour_text), int(minute_text or 0)
    if hour > 23 or minute > 59 or (meridiem and not 1 <= hour <= 12):
        raise ValueError("Invalid clock time")
    if not meridiem and 1 <= hour <= 12:
        if re.search(r"\b(morning|subah)\b", message) or "सुबह" in message:
            meridiem = "am"
        elif re.search(r"\b(afternoon|dopahar|evening|shaam|raat|night)\b", message) or any(
            word in message for word in ("दोपहर", "शाम", "रात")
        ):
            meridiem = "pm"
    # Provider readings are hourly. For 09:30 report the hour starting at 09:00.
    if meridiem:
        start = (hour % 12 + (12 if meridiem == "pm" else 0)) * 60
        return start, start + 60, None
    if 1 <= hour <= 12 and (second[0] or minute_text is None):
        start = (hour % 12) * 60
        return start, start + 60, start + 720
    return hour * 60, (hour + 1) * 60, None


WORD_CUES = re.compile(
    r"\b(?:weather|forecasts?|warnings?|alerts?|temperatures?|rainfall|rain|mausam|"
    r"chetaavni|chetavani|baarish|barish|today|tomorrow|tonight|morning|afternoon|evening|"
    r"now|abhi|aaj|kal|subah|dopahar|shaam|raat|night|bje|baje|ist)\b",
    re.I,
)
HINDI_CUES = re.compile(r"(?<!\S)(?:मौसम|तापमान|बारिश|आज|कल|अभी|सुबह|दोपहर|शाम|रात|बजे|का|की|के|में|क्या|कैसा|कैसी|है|होगी|होगा|बताओ)(?!\S)")
EDGE_WORDS = re.compile(
    r"^(?:and|any|about|what|how|will|does|it|be|is|like|the|show|me|tell|give|report|"
    r"check|get|please|in|for|of|at|from|between|ka|ki|ke|mein|me|kya|hai|batao|hoga|aur|ab)\b\s*"
    r"|\s*\b(?:and|for|from|at|in|be|like|ka|ki|ke|mein|me|kya|hai|batao|hoga|there|"
    r"please|report|now)\s*$",
    re.I,
)


def live_place_name(message):
    # A bare place, a comma-qualified name, or a short weather prompt works offline.
    text = message.strip().strip("?!।").strip()
    text = re.sub(r"\b(what|how)['’]s\b", r"\1 is", text, flags=re.I)
    text = TIME_RANGE.sub(" ", text)
    text = TIME_POINT.sub(" ", text)
    text = WORD_CUES.sub(" ", text)
    text = HINDI_CUES.sub(" ", text)
    while True:
        cleaned = EDGE_WORDS.sub("", text).strip(" ,?.!।")
        if cleaned == text:
            break
        text = cleaned
    text = " ".join(text.split())
    if text.casefold() in {"there", "वहाँ", "वहां"} or not any(char.isalpha() for char in text):
        return None
    return text


def built_in(body):
    """Resolve simple weather questions and scoped follow-ups without an API key."""
    message = normalize_prompt(body.message) if body.mode == "live" else body.message
    raw = message.lower()
    city_matches = set(
        name for alias, name in CITIES_BY_ALIAS.items() if re.search(r"\b" + alias + r"\b", raw)
    )
    previous = body.previous
    if body.mode == "live":
        city = live_place_name(message) or (previous.city if previous else None)
        if not city:
            return None
    elif len(city_matches) > 1:
        return None
    elif len(city_matches) == 1:
        city = city_matches.pop()
    elif previous and re.search(r"\b(any|still|there|ab|aur|warning|alert|forecast|rain|temperature|today|tomorrow|morning|afternoon|evening|kal|aaj)\b", raw):
        # Restrict implicit location inheritance when an explicit place is named.
        if re.search(r"\b(?:in|for|about|at)\s+[a-z]{3,}", raw) and not re.search(
            r"\b(?:in|for|about|at)\s+(?:the|today|tomorrow|there|morning|afternoon|evening)\b", raw
        ):
            return None
        city = previous.city
    else:
        return None

    default_window = (0, 1440) if body.mode == "live" else (480, 600)
    start, end = (previous.start, previous.end) if previous else default_window
    day_offset = previous.day_offset if previous else 0
    if re.search(r"\b(tomorrow|kal)\b", raw) or "कल" in raw:
        day_offset = 1
    elif re.search(r"\b(today|aaj|now|abhi)\b", raw) or "आज" in raw or "अभी" in raw:
        day_offset = 0

    interval = TIME_RANGE.search(raw)
    point = hourly_window(raw) if body.mode == "live" and not interval else None
    alternate_start = previous.alternate_start if previous else None
    if point is not None:
        start, end, alternate_start = point
    elif interval:
        alternate_start = None
        values = interval.groups()
        if any(int(value.partition(":")[2] or "0") > 59 for value in values):
            return None
        start, end = map(time_minutes, values)
    elif re.search(r"\b(morning|subah)\b", raw) or "सुबह" in raw:
        start, end, alternate_start = 360, 720, None
    elif re.search(r"\b(afternoon|dopahar)\b", raw):
        start, end, alternate_start = 720, 1020, None
    elif re.search(r"\b(evening|shaam|tonight)\b", raw) or "शाम" in raw:
        start, end, alternate_start = 1020, 1260, None

    warnings = re.search(r"\b(warnings?|alerts?|chetaavni|chetavani)\b", raw)
    weather = re.search(r"\b(forecasts?|weather|rain|temperature|mausam|baarish)\b", raw) or any(word in raw for word in ("मौसम", "तापमान", "बारिश"))
    tool = "briefing" if bool(warnings) == bool(weather) else ("alerts" if warnings else "forecast")
    if body.mode == "live" and not warnings:
        tool = "forecast"
    return Call(tool=tool, city=city, start=start, end=end, day_offset=day_offset, alternate_start=alternate_start)


def llm_call(body):
    settings = {
        "fixture_date": DEMO_DATE,
        "base_date": DEMO_DATE if body.mode == "replay" else datetime.now(IST).date().isoformat(),
        "mode": body.mode,
        "previous_confirmed_scope": body.previous.model_dump() if body.previous else None,
        "question": normalize_prompt(body.message),
    }
    instructions = (
        "Call weather_request exactly once. Interpret weather questions in English, Hindi, or Hinglish. "
        "Choose alerts for warnings, forecast for temperatures and rainfall or briefing for a general "
        "weather check or both types. Normalize Banaras to Varanasi and Allahabad to Prayagraj. "
        "For live mode, pass a city, state, or union territory, with a comma and the state for qualified city names. "
        "The server handles multiple place matches. In replay, only Mirzapur, Varanasi and Prayagraj "
        "are supported. Use clarify with city null when neither a place nor a confirmed scope is "
        "available, for other requests, or for times you cannot represent. Carry forward confirmed "
        "scope fields unless changed. All times use 24-hour IST and half-open intervals. Defaults "
        "are 00:00–24:00 in live and 08:00–10:00 in replay on the base date. Live supports days 0–6. "
        "Do not invent warning status or forecast data. Backend tools supply all facts."
    )
    response = httpx.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {OPENAI_KEY}"},
        json={
            "model": OPENAI_MODEL,
            "messages": [{"role": "system", "content": instructions},
                         {"role": "user", "content": json.dumps(settings, ensure_ascii=False)}],
            "tools": [TOOL],
            "tool_choice": {"type": "function", "function": {"name": "weather_request"}},
            "parallel_tool_calls": False,
        },
        timeout=15.0,
    )
    response.raise_for_status()
    calls = response.json()["choices"][0]["message"]["tool_calls"]
    if len(calls) != 1 or calls[0]["function"]["name"] != "weather_request":
        raise ValueError("Unexpected tool call.")
    return Call.model_validate_json(calls[0]["function"]["arguments"])


def demo_forecast(scope):
    temperatures = {"Mirzapur": 22, "Varanasi": 21, "Prayagraj": 23}
    return {
        "source": "Simulated hourly forecast", "date": DEMO_DATE, "simulated": True,
        "temperature_min": temperatures[scope.city],
        "temperature_max": temperatures[scope.city] + 2,
        "rain_probability": 30,
    }


def live_forecast(scope, place):
    day = datetime.now(IST).date() + timedelta(days=scope.day_offset)
    response = httpx.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": place.latitude, "longitude": place.longitude,
            "hourly": "temperature_2m,precipitation_probability", "timezone": "Asia/Kolkata",
            "start_date": str(day), "end_date": str(day),
            **({"current": "temperature_2m,relative_humidity_2m,wind_speed_10m"} if scope.day_offset == 0 and scope.start == 0 and scope.end == 1440 else {}),
        },
        timeout=8,
    )
    response.raise_for_status()
    weather = response.json()
    hourly = weather["hourly"]
    readings = [
        (time_minutes(timestamp[11:16]), temp, rain)
        for timestamp, temp, rain in zip(
            hourly["time"], hourly["temperature_2m"], hourly["precipitation_probability"], strict=True
        )
        if date.fromisoformat(timestamp[:10]) == day
    ]
    primary = summarize_window(readings, scope.start, scope.end)
    alternate = None
    if scope.alternate_start is not None:
        alternate = summarize_window(readings, scope.alternate_start, scope.alternate_start + 60)
    return {
        "source": "Open-Meteo", "date": str(day), "simulated": False,
        **primary, "alternate": alternate,
        "retrieved_at": datetime.now(IST).isoformat(timespec="seconds"),
        "current": weather.get("current") if scope.day_offset == 0 and scope.start == 0 and scope.end == 1440 else None,
    }


def summarize_window(readings, start, end):
    values = [(temp, rain) for minute, temp, rain in readings if start <= minute < end]
    temperatures = [temp for temp, _ in values if temp is not None]
    probabilities = [rain for _, rain in values if rain is not None]
    if not temperatures or not probabilities:
        return {"start": start, "end": end, "error": "Hourly forecast data is unavailable for this time."}
    return {
        "start": start, "end": end,
        "temperature_min": min(temperatures), "temperature_max": max(temperatures),
        "rain_probability": max(probabilities), "samples": len(values),
    }


def forecast_for_place(scope, place):
    try:
        return live_forecast(scope, place)
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return {"source": "Open-Meteo", "error": "Forecast service did not return data for this location. Try again shortly."}


def regional_forecast(scope, points):
    with ThreadPoolExecutor(max_workers=len(points)) as workers:
        results = list(workers.map(lambda point: forecast_for_place(scope, point), points))
    return {
        "source": "Open-Meteo",
        "date": (datetime.now(IST).date() + timedelta(days=scope.day_offset)).isoformat(),
        "locations": [{"city": point.name, "forecast": result} for point, result in zip(points, results)],
    }



@app.post("/api/chat")
def chat(body: Request):
    route_note = None
    route = "built-in"
    call = None
    if OPENAI_KEY:
        try:
            call = llm_call(body)
            route = "openai"
        except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError):
            route_note = "The LLM route was unavailable. Used the local parser instead."
    if call is None:
        try:
            call = built_in(body)
        except ValueError:
            return {"message": "Enter a valid IST time, for example 9 baje, 9 pm, or 08:00–10:00.", "route": route, "route_note": route_note}
    def prompt(message, choices=None):
        return {"message": message, "choices": choices, "route": route, "route_note": route_note}

    if not call or not call.city or call.tool == "clarify":
        if body.mode == "live":
            return prompt("Enter an Indian place, for example Bengaluru or Rampur, Uttar Pradesh.")
        return prompt("Choose Mirzapur, Varanasi or Prayagraj for simulated replay.")

    if call.start >= call.end:
        return prompt("Enter a valid same-day time range, for example 08:00–10:00 IST.")

    if body.mode == "live" and route == "openai":
        try:
            explicit_hour = hourly_window(normalize_prompt(body.message).lower())
        except ValueError:
            return prompt("Enter a valid IST time, for example 9 baje or 9 pm.")
        if explicit_hour and not TIME_RANGE.search(body.message):
            call.start, call.end, call.alternate_start = explicit_hour

    place = None
    points = None
    city = call.city
    if body.mode == "replay":
        city = CITIES_BY_ALIAS.get(normalized(city))
        if city not in REPLAY_CITIES:
            return prompt("Switch to Live forecast for other locations. Replay covers Mirzapur, Varanasi and Prayagraj.")
    elif call.tool != "alerts":
        place_id = body.selected_place_id
        if place_id is None and body.previous and normalized(city) == normalized(body.previous.city):
            place_id = body.previous.place_id
        regional = region_places(city) if place_id is None else None
        query = canonical_search(city)
        fallback = local_place(query)
        try:
            if regional:
                city, points = regional
            elif place_id is not None:
                place = get_indian_place(place_id)
                if not place:
                    return prompt("This location is unavailable. Enter the place and state again.")
            elif fallback and normalized(fallback.name) == "kolkata":
                # A known city-centre coordinate keeps this common query working during a geocoder outage.
                place = fallback
            else:
                places = search_india(query)
                if len(places) > 1:
                    return prompt(
                        f"Which {city} did you mean? Select a match or type the place and state.",
                        [{"id": option.id, "label": option.label} for option in places],
                    )
                place = places[0] if places else fallback
                if not place:
                    return prompt(f"No Indian location found for {city}. Try adding a state or entering a nearby town.")
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            if not fallback or place_id is not None:
                return prompt(f"Location lookup for {city} is temporarily unavailable. Try again shortly.")
            place = fallback
        if place:
            city = place.label

    try:
        scope = Scope(
            city=city, place_id=place.id if place else None, start=call.start, end=call.end,
            day_offset=call.day_offset, alternate_start=call.alternate_start,
        )
    except ValidationError:
        return {"message": "Enter a valid same-day time range, for example 08:00–10:00 IST.", "route": route, "route_note": route_note}

    if body.mode == "replay" and scope.day_offset:
        return {
            "message": f"The replay runs on the fixed scenario date {DEMO_DATE}. Use the fixture date or switch to live forecast mode.",
            "route": route, "route_note": route_note,
        }

    forecast = None
    alerts = None
    tools = []
    if call.tool in {"forecast", "briefing"}:
        tools.append("get_forecast")
        if body.mode == "replay":
            forecast = demo_forecast(scope)
        elif points:
            forecast = regional_forecast(scope, points)
        else:
            forecast = forecast_for_place(scope, place)
    if call.tool in {"alerts", "briefing"}:
        tools.append("check_alerts")
        if body.mode == "replay":
            alerts = replay.evaluate(Impact(scope.city, scope.start, scope.end))
        else:
            alerts = {"status": "unverified", "reason": "Live mode has forecast data only. No official warning source is connected."}
    if body.mode == "live" and call.tool == "alerts" and body.previous and normalized(scope.city) == normalized(body.previous.city):
        scope.place_id = body.previous.place_id
    return {
        "scope": scope.model_dump(), "alerts": alerts, "forecast": forecast,
        "mode": body.mode, "route": route, "route_note": route_note, "tools": tools,
    }
