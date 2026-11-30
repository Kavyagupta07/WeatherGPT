"""Indian place lookup using the Open-Meteo geocoder."""

import unicodedata

import httpx
from pydantic import BaseModel, Field


BASE = "https://geocoding-api.open-meteo.com/v1"


class Place(BaseModel):
    id: int = Field(gt=0)
    name: str = Field(min_length=1)
    admin1: str = ""
    admin2: str = ""
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)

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
    response = httpx.get(
        f"{BASE}/search",
        params={
            "name": query, "countryCode": "IN", "count": 20,
            "language": "hi" if any("\u0900" <= char <= "\u097f" for char in query) else "en",
        },
        timeout=7,
    )
    response.raise_for_status()
    places = {}
    for row in response.json().get("results", []):
        if row.get("country_code") == "IN":
            place = Place.model_validate(row)
            places.setdefault(place.id, place)

    # An exact match is preferred to longer names sharing its prefix.
    base_name = normalized(query.split(",", 1)[0])
    exact = [place for place in places.values() if normalized(place.name) == base_name]
    candidates = exact or list(places.values())
    return candidates[:8]


def get_indian_place(place_id):
    response = httpx.get(f"{BASE}/get", params={"id": place_id}, timeout=7)
    if response.status_code in {400, 404}:
        return None
    response.raise_for_status()
    record = response.json()
    if record.get("country_code") != "IN" or record.get("id") != place_id:
        return None
    return Place.model_validate(record)
