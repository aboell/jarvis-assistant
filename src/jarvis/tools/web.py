"""Internet data tools (no AI services): weather, Wikipedia, web search."""

from __future__ import annotations

import webbrowser
from urllib.parse import quote, quote_plus

import httpx

from . import ToolRegistry, params
from ..browser import hand_over

USER_AGENT = "JarvisLocalAssistant/0.1 (personal desktop assistant)"
_http = httpx.Client(timeout=10, headers={"User-Agent": USER_AGENT}, follow_redirects=True)

WEATHER_CODES = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "freezing fog", 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "freezing drizzle", 57: "heavy freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "heavy freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "violent showers",
    85: "light snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "severe thunderstorm with hail",
}


def geocode(place: str) -> dict | None:
    """Resolve 'City' or 'City, State/Country' using Open-Meteo's free geocoder."""
    parts = [p.strip() for p in place.split(",") if p.strip()]
    if not parts:
        return None
    r = _http.get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": parts[0], "count": 10, "language": "en", "format": "json"},
    )
    r.raise_for_status()
    results = r.json().get("results") or []
    if not results:
        return None
    qualifiers = [q.lower() for q in parts[1:]]
    if qualifiers:
        def matches(res):
            hay = " ".join(str(res.get(k, "")) for k in ("admin1", "admin2", "country", "country_code")).lower()
            return all(q in hay or (len(q) == 2 and q.upper() in _state_abbrev(res)) for q in qualifiers)
        filtered = [r for r in results if matches(r)]
        if filtered:
            results = filtered
    return results[0]


_US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee",
    "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}


def _state_abbrev(res: dict) -> str:
    if res.get("country_code") != "US":
        return ""
    admin1 = res.get("admin1", "")
    return next((ab for ab, name in _US_STATES.items() if name == admin1), "")


def make_get_weather(default_location: str, units: str):
    imperial = units.lower() != "metric"

    def get_weather(location: str = "") -> dict | str:
        place = (location or default_location).strip()
        if not place:
            return "No location given and no home location is configured. Ask the user where."
        geo = geocode(place)
        if not geo:
            return f"Could not find a place called {place!r}."
        p = {
            "latitude": geo["latitude"],
            "longitude": geo["longitude"],
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "timezone": "auto",
            "forecast_days": 3,
        }
        if imperial:
            p |= {"temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch"}
        r = _http.get("https://api.open-meteo.com/v1/forecast", params=p)
        r.raise_for_status()
        data = r.json()
        cur, daily = data["current"], data["daily"]
        t_unit = "°F" if imperial else "°C"
        w_unit = "mph" if imperial else "km/h"
        return {
            "location": ", ".join(x for x in (geo.get("name"), geo.get("admin1"), geo.get("country")) if x),
            "now": {
                "conditions": WEATHER_CODES.get(cur["weather_code"], "unknown"),
                "temperature": f"{round(cur['temperature_2m'])}{t_unit}",
                "feels_like": f"{round(cur['apparent_temperature'])}{t_unit}",
                "humidity": f"{cur['relative_humidity_2m']}%",
                "wind": f"{round(cur['wind_speed_10m'])} {w_unit}",
            },
            "forecast": [
                {
                    "date": daily["time"][i],
                    "conditions": WEATHER_CODES.get(daily["weather_code"][i], "unknown"),
                    "high": f"{round(daily['temperature_2m_max'][i])}{t_unit}",
                    "low": f"{round(daily['temperature_2m_min'][i])}{t_unit}",
                    "precipitation_chance": f"{daily['precipitation_probability_max'][i]}%",
                }
                for i in range(len(daily["time"]))
            ],
        }

    return get_weather


def wikipedia_lookup(topic: str) -> dict | str:
    r = _http.get(
        "https://en.wikipedia.org/w/api.php",
        params={"action": "opensearch", "search": topic, "limit": 1, "namespace": 0, "format": "json"},
    )
    r.raise_for_status()
    titles = r.json()[1]
    if not titles:
        return f"No Wikipedia article found for {topic!r}."
    title = titles[0]
    s = _http.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote(title.replace(' ', '_'))}")
    s.raise_for_status()
    d = s.json()
    return {"title": d.get("title", title), "summary": d.get("extract", ""), "url": d.get("content_urls", {}).get("desktop", {}).get("page", "")}


def open_web_search(query: str) -> str:
    url = f"https://www.google.com/search?q={quote_plus(query)}"
    if not hand_over(url):
        webbrowser.open(url)
    return f"Opened a web search for {query!r} in the browser."


def register(reg: ToolRegistry, cfg) -> None:
    home = cfg.assistant.home_location
    reg.add(
        "get_weather",
        "Current weather and 3-day forecast. " + ("Location defaults to home." if home else "Needs a location."),
        params({"location": {"type": "string"}}),
        make_get_weather(home, cfg.assistant.units),
    )
    reg.add(
        "wikipedia_lookup",
        "Wikipedia summary of a topic, for facts you are unsure of or that may be recent.",
        params({"topic": {"type": "string"}}, ["topic"]),
        wikipedia_lookup,
    )
    reg.add(
        "open_web_search",
        "Open a Google search in the browser. Only when the user wants to see search results; "
        "for news use news_headlines / news_article instead.",
        params({"query": {"type": "string"}}, ["query"]),
        open_web_search,
    )
