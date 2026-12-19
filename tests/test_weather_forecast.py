import json

from scripts import tahuti_operator as op

WTTR = {  # shape of wttr.in ?format=j1 (independent oracle: the service's documented JSON)
    "weather": [
        {"maxtempF": "35", "mintempF": "28", "hourly": [{"weatherDesc": [{"value": "Overcast"}], "chanceofrain": "10"}] * 8},
        {"maxtempF": "41", "mintempF": "30", "hourly": [{"weatherDesc": [{"value": "Light rain"}], "chanceofrain": "70"}] * 8},
        {"maxtempF": "44", "mintempF": "33", "hourly": [{"weatherDesc": [{"value": "Sunny"}], "chanceofrain": "0"}] * 8},
    ]
}


def _fetch(url):
    assert "format=j1" in url
    return json.dumps(WTTR)


def test_tomorrow_reads_tomorrows_forecast_not_current_conditions():
    out = op.weather_line(fetch=_fetch, text="What's the weather tomorrow?")
    assert out.startswith("Tomorrow in ")
    assert "high 41" in out and "low 30" in out and "70% chance of rain" in out and "Light rain" in out
    assert "right now" not in out


def test_day_after_tomorrow_uses_the_third_day():
    assert "high 44" in op.weather_line(fetch=_fetch, text="weather the day after tomorrow")


def test_forecast_summarises_three_days():
    out = op.weather_line(fetch=_fetch, text="what's the forecast this week")
    assert "Today:" in out and "Tomorrow:" in out and "The day after:" in out


def test_plain_weather_question_still_gives_current_conditions():
    seen = {}

    def fetch(url):
        seen["url"] = url
        return "Overcast, +33°F, feels like +30°F, wind 4mph, humidity 79%"

    out = op.weather_line(fetch=fetch, text="what's the weather")
    assert "right now" in out and "format=j1" not in seen["url"]


def test_forecast_lookup_failure_says_nothing_rather_than_guess():
    assert op.weather_line(fetch=lambda u: "not json", text="weather tomorrow") is None
