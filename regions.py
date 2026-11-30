"""Representative forecast points, with approximate city-centre coordinates."""

from places import Place, normalized


# Every state and union territory has a representative point. Large states used
# in the demo have multiple points, not a statewide spatial average.
REGION_POINTS = {
    "Andaman and Nicobar Islands": (("Sri Vijaya Puram", 11.67, 92.74),),
    "Andhra Pradesh": (("Amaravati", 16.57, 80.36),),
    "Arunachal Pradesh": (("Itanagar", 27.09, 93.61),),
    "Assam": (("Guwahati", 26.14, 91.74),),
    "Bihar": (("Patna", 25.59, 85.14),),
    "Chandigarh": (("Chandigarh", 30.73, 76.78),),
    "Chhattisgarh": (("Raipur", 21.25, 81.63),),
    "Dadra and Nagar Haveli and Daman and Diu": (("Daman", 20.42, 72.83),),
    "Delhi": (("New Delhi", 28.61, 77.21),),
    "Goa": (("Panaji", 15.49, 73.83),),
    "Gujarat": (("Gandhinagar", 23.22, 72.64),),
    "Haryana": (("Karnal", 29.69, 76.99),),
    "Himachal Pradesh": (("Shimla", 31.10, 77.17),),
    "Jammu and Kashmir": (("Srinagar", 34.08, 74.80), ("Jammu", 32.73, 74.86)),
    "Jharkhand": (("Ranchi", 23.34, 85.31),),
    "Karnataka": (("Bengaluru", 12.97, 77.59),),
    "Kerala": (("Thiruvananthapuram", 8.52, 76.94),),
    "Ladakh": (("Leh", 34.15, 77.58),),
    "Lakshadweep": (("Kavaratti", 10.57, 72.64),),
    "Madhya Pradesh": (("Bhopal", 23.26, 77.41),),
    "Maharashtra": (("Mumbai", 19.08, 72.88),),
    "Manipur": (("Imphal", 24.82, 93.94),),
    "Meghalaya": (("Shillong", 25.58, 91.89),),
    "Mizoram": (("Aizawl", 23.73, 92.72),),
    "Nagaland": (("Kohima", 25.67, 94.11),),
    "Odisha": (("Bhubaneswar", 20.30, 85.82),),
    "Puducherry": (("Puducherry", 11.94, 79.81),),
    "Punjab": (("Ludhiana", 30.90, 75.86),),
    "Rajasthan": (("Jaipur", 26.91, 75.79), ("Jodhpur", 26.24, 73.02), ("Udaipur", 24.58, 73.71)),
    "Sikkim": (("Gangtok", 27.33, 88.61),),
    "Tamil Nadu": (("Chennai", 13.08, 80.27),),
    "Telangana": (("Hyderabad", 17.39, 78.49),),
    "Tripura": (("Agartala", 23.83, 91.29),),
    "Uttar Pradesh": (("Lucknow", 26.85, 80.95), ("Agra", 27.18, 78.01), ("Varanasi", 25.32, 82.97)),
    "Uttarakhand": (("Dehradun", 30.32, 78.03),),
    "West Bengal": (("Kolkata", 22.57, 88.36),),
}
REGION_NAMES = {normalized(name): name for name in REGION_POINTS}
REGION_NAMES.update({
    "up": "Uttar Pradesh", "u.p.": "Uttar Pradesh", "u.p": "Uttar Pradesh",
    "uttarpradesh": "Uttar Pradesh", "उत्तर प्रदेश": "Uttar Pradesh", "यूपी": "Uttar Pradesh",
    "पश्चिम बंगाल": "West Bengal", "महाराष्ट्र": "Maharashtra", "दिल्ली": "Delhi",
    "मध्य प्रदेश": "Madhya Pradesh", "गुजरात": "Gujarat", "बिहार": "Bihar", "पंजाब": "Punjab",
    "rj": "Rajasthan", "राजस्थान": "Rajasthan",
    "mp": "Madhya Pradesh", "m.p.": "Madhya Pradesh", "m.p": "Madhya Pradesh",
    "jk": "Jammu and Kashmir", "j&k": "Jammu and Kashmir", "jammu & kashmir": "Jammu and Kashmir",
    "andaman & nicobar islands": "Andaman and Nicobar Islands",
    "pondicherry": "Puducherry", "orissa": "Odisha", "tamilnadu": "Tamil Nadu",
    "uttranchal": "Uttarakhand", "uttaranchal": "Uttarakhand",
})
CITY_ALIASES = {
    "calcutta": "Kolkata", "kolkatta": "Kolkata", "kolkotta": "Kolkata", "कोलकाता": "Kolkata",
    "bombay": "Mumbai", "mumbay": "Mumbai", "मुंबई": "Mumbai",
    "bangalore": "Bengaluru", "bengalore": "Bengaluru", "madras": "Chennai",
    "banaras": "Varanasi", "benares": "Varanasi", "allahabad": "Prayagraj",
    "cochin": "Kochi", "कोच्चि": "Kochi",
}
EXTRA_POINTS = {
    "Kochi": ("Kerala", 9.93, 76.27),
    "Pune": ("Maharashtra", 18.52, 73.86),
    "Ahmedabad": ("Gujarat", 23.02, 72.57),
    "Mirzapur": ("Uttar Pradesh", 25.15, 82.57),
    "Prayagraj": ("Uttar Pradesh", 25.44, 81.85),
}


def region_places(query):
    region = REGION_NAMES.get(normalized(query))
    if not region:
        return None
    places = [
        Place(name=city, admin1=region, latitude=lat, longitude=lon)
        for city, lat, lon in REGION_POINTS[region]
    ]
    return region, places


def canonical_search(query):
    city, sep, qualifier = query.partition(",")
    name = CITY_ALIASES.get(normalized(city), city.strip())
    if not sep and normalized(name) not in LOCAL_PLACES:
        lowered = normalized(name)
        for state in REGION_POINTS:
            suffix = " " + normalized(state)
            if lowered.endswith(suffix):
                city = name[:-len(suffix)].strip()
                name = CITY_ALIASES.get(normalized(city), city)
                return f"{name}, {state}"
    if sep:
        state = REGION_NAMES.get(normalized(qualifier), qualifier.strip())
        return f"{name}, {state}"
    return name


LOCAL_PLACES = {
    normalized(city): Place(name=city, admin1=region, latitude=lat, longitude=lon)
    for region, points in REGION_POINTS.items()
    for city, lat, lon in points
}
LOCAL_PLACES.update({
    normalized(city): Place(name=city, admin1=state, latitude=lat, longitude=lon)
    for city, (state, lat, lon) in EXTRA_POINTS.items()
})


def local_place(query):
    city, _, qualifier = canonical_search(query).partition(",")
    place = LOCAL_PLACES.get(normalized(city))
    if place and (not qualifier or normalized(qualifier) == normalized(place.admin1)):
        return place
    return None
