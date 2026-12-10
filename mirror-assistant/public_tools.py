"""Public information providers, independent of Home Assistant device controls."""
from datetime import datetime, timezone
import json
import math
import time
from urllib.parse import urlencode


def condition(code):
    if code == 0: return "Klart"
    if code in (1, 2): return "Delvis molnigt"
    if code == 3: return "Mulet"
    if code in (45, 48): return "Dimma"
    if code in (51, 53, 55, 56, 57): return "Duggregn"
    if code in (61, 63, 65, 66, 67, 80, 81, 82): return "Regn"
    if code in (71, 73, 75, 77, 85, 86): return "Snö"
    if code in (95, 96, 99): return "Åska"
    return "Väderuppgift"


def weather(runtime, location="", days=3):
    from assistant_runtime import request_json, normalize
    defaults = runtime.profile()
    place = dict(defaults.get("location") or {})
    local = not location.strip() or normalize(location) in ("har", "hemma", "utomhus", "outside", "here", "home")
    if not local:
        geo_key = "geocode_" + normalize(location)
        place = runtime.get(geo_key, {})
        if not place:
            found = request_json("https://geocoding-api.open-meteo.com/v1/search?" + urlencode({"name":location[:100],"count":5,"language":"sv"})).get("results", [])
            if not found:
                return {"status":"needs_input","question":"Vilken ort menar du? Jag hittade ingen plats med det namnet."}
            selected=found[0]
            place={"latitude":selected["latitude"],"longitude":selected["longitude"],"label":", ".join(str(selected[k]) for k in ("name","admin1","country") if selected.get(k)),"timezone":selected.get("timezone")}
            runtime.set(geo_key,place)
    if not all(isinstance(place.get(k),(int,float)) and math.isfinite(place[k]) for k in ("latitude","longitude")):
        return {"status":"needs_input","question":"Vilken ort vill du ha vädret för? Ingen hemort är konfigurerad ännu."}
    days=max(1,min(7,int(days)))
    cache_key="public_weather_"+json.dumps([round(place["latitude"],4),round(place["longitude"],4),days])
    cached=runtime.get(cache_key,{})
    if time.time()-cached.get("at",0)<300:
        data=cached["data"]
    else:
        url="https://api.open-meteo.com/v1/forecast?"+urlencode({"latitude":place["latitude"],"longitude":place["longitude"],
             "current":"temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
             "daily":"weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
             "temperature_unit":"celsius","wind_speed_unit":"ms","timezone":"auto","forecast_days":days})
        data=request_json(url,timeout=12)
        runtime.set(cache_key,{"at":time.time(),"data":data})
        cached={"at":time.time(),"data":data}
    current=data.get("current",{})
    temperature=current.get("temperature_2m")
    if not isinstance(temperature,(float,int)) or not math.isfinite(temperature):
        raise ValueError("Weather provider did not return a temperature; use another public source")
    if data.get("current_units",{}).get("temperature_2m") != "°C":
        raise ValueError("Weather provider returned unexpected units; use another public source")
    observed=datetime.fromisoformat(current["time"]).replace(tzinfo=timezone.utc).timestamp()-float(data.get("utc_offset_seconds",0))
    if abs(time.time()-observed)>7200:
        raise ValueError("Weather provider returned stale observations; use another public source")
    label=place.get("label") or "Här"
    daily=data.get("daily",{})
    forecast=[]
    for i,date in enumerate(daily.get("time",[])[:days]):
        def item(key):
            values=daily.get(key) or []
            return values[i] if i<len(values) else None
        low,high=item("temperature_2m_min"),item("temperature_2m_max")
        if not all(isinstance(v,(int,float)) and math.isfinite(v) for v in (low,high)):continue
        forecast.append({"date":date,"min_c":low,"max_c":high,
                         "condition":condition(item("weather_code")),"rain_probability_percent":item("precipitation_probability_max")})
    result={"status":"success","location":label,"temperature_c":temperature,"feels_like_c":current.get("apparent_temperature"),
            "condition":condition(current.get("weather_code")),"wind_m_s":current.get("wind_speed_10m"),"humidity_percent":current.get("relative_humidity_2m"),
            "time":current.get("time"),"timezone":data.get("timezone"),"forecast":forecast,"source":"https://open-meteo.com/","retrieved_at":cached["at"],"units":"Celsius"}
    rows=[{"label":d["date"],"value":f"{d['min_c']:g}–{d['max_c']:g} °C · {d['condition']}"} for d in forecast]
    details=[]
    if isinstance(result["feels_like_c"],(int,float)):details.append(f"Känns som {result['feels_like_c']:g} °C")
    if isinstance(result["wind_m_s"],(int,float)):details.append(f"Vind {result['wind_m_s']:g} m/s")
    runtime.publish({"kind":"answer","title":"Väder · "+label,"text":f"{temperature:g} °C · {result['condition']}"+("\n"+" · ".join(details) if details else ""), "rows":rows,
                     "sources":[{"title":"Open-Meteo · uppdaterat "+datetime.fromtimestamp(cached["at"]).strftime("%H:%M"),"url":"https://open-meteo.com/"}]})
    return result


def information(runtime, action="capabilities", text=""):
    if action=="profile":
        return {"status":"success",**runtime.profile()}
    if action=="capabilities":
        from assistant_runtime import SCHEMAS
        try:
            home=runtime.home({"action":"catalog","operation":"status"})
        except OSError:
            home={"status":"blocked"}
        return {"status":"success","tools":[{"name":s["name"],"purpose":s["description"]} for s in SCHEMAS],
                "public_web_search":"Available directly through the API backend for public/current facts", "home_assistant":home.get("status"),"profile":runtime.profile(),
                "limitations":"Only connected services can perform private actions. Public knowledge/research is not limited to the home-device catalog."}
    raise ValueError("Unsupported information request")
