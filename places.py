"""Indian place lookup using the Open-Meteo geocoder."""

import logging
import unicodedata

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator


BASE = "https://geocoding-api.open-meteo.com/v1"
logger = logging.getLogger(__name__)


class Place(BaseModel):
    id: int | None = Field(default=None, gt=0)
    name: str = Field(min_length=1)
    admin1: str = ""
    admin2: str = ""
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)

    @field_validator("admin1", "admin2", mode="before")
    @classmethod
    def missing_admin_to_blank(cls, value):
        return "" if value is None else value

    @property
    def label(self):
        parts = (self.name, self.admin2, self.admin1)
        seen = set()
        labels = []
        for part in parts:
            key = normalized(part)
            if key and key not in seen:
                labels.append(part)
                seen.add(key)
        return ", ".join(labels)


def normalized(value):
    value = unicodedata.normalize("NFKC", value.casefold())
    return " ".join(value.split())


def search_india(query):
    params = {
        "name": query, "countryCode": "IN", "count": 20,
        "language": "hi" if any("\u0900" <= char <= "\u097f" for char in query) else "en",
    }
    response = geocoder_get("search", params)
    places = {}
    for row in response.json().get("results") or []:
        if not isinstance(row, dict) or row.get("country_code") != "IN" or not row.get("id"):
            continue
        try:
            place = Place.model_validate(row)
        except ValidationError:
            logger.info("Skipping malformed geocoder record")
            continue
        places.setdefault(place.id, place)

    # An exact match is preferred to longer names sharing its prefix.
    base_name = normalized(query.split(",", 1)[0])
    exact = [place for place in places.values() if normalized(place.name) == base_name]
    candidates = exact or list(places.values())
    return candidates[:8]


def get_indian_place(place_id):
    try:
        response = geocoder_get("get", {"id": place_id})
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in {400, 404}:
            return None
        raise
    record = response.json()
    if record.get("country_code") != "IN" or record.get("id") != place_id:
        return None
    return Place.model_validate(record)


def geocoder_get(endpoint, params):
    for attempt in range(2):
        try:
            response = httpx.get(f"{BASE}/{endpoint}", params=params, timeout=5)
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as exc:
            if attempt or exc.response.status_code < 500:
                raise
        except httpx.TransportError:
            if attempt:
                raise
