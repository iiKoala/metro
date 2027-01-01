import csv, io, json, os, time, zipfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests
from google.transit import gtfs_realtime_pb2 as pb

TZ = ZoneInfo("Australia/Sydney")
API = "https://api.transport.nsw.gov.au/v2/gtfs"
HEAD = {"Authorization": "apikey " + os.environ["TFNSW_API_KEY"]}
LIMIT = 180  # seconds
NW = "tallawong,rouse hill,kellyville,bella vista,norwest,hills showground,castle hill,cherrybrook,epping,macquarie university,macquarie park,north ryde,chatswood".split(",")
SW = "marrickville,dulwich hill,hurlstone park,canterbury,campsie,belmore,lakemba,wiley park,punchbowl,bankstown".split(",")

def get(path):
    r = requests.get(f"{API}/{path}", headers=HEAD, timeout=60)
    r.raise_for_status()
    return r.content

def feed(path):
    f = pb.FeedMessage()
    f.ParseFromString(get(path))
    return f

def table(z, name):
    return csv.DictReader(io.TextIOWrapper(z.open(name), "utf-8-sig"))

def station(name):
    return name.split(" Station")[0].strip()

def section(name):
    n = name.lower()
    return "Northwest" if n in NW else "Southwest" if n in SW else "City"

def clock(date, hms):
    h, m, s = map(int, hms.split(":"))
    noon = datetime.strptime(date, "%Y%m%d").replace(hour=12, tzinfo=TZ)
    return int(noon.timestamp()) - 43200 + h * 3600 + m * 60 + s

def main():
    z = zipfile.ZipFile(io.BytesIO(get("schedule/metro")))
    stops = {s["stop_id"]: station(s["stop_name"]) for s in table(z, "stops.txt")}
    heads = {t["trip_id"]: t.get("trip_headsign", "") for t in table(z, "trips.txt")}
    times = {}
    for r in table(z, "stop_times.txt"):
        times[(r["trip_id"], r["stop_id"])] = r["departure_time"]
    try:
        state = json.load(open("state.json"))
    except FileNotFoundError:
        state = {"trips": {}, "alerts": {}}
    now = int(time.time())
    today = datetime.now(TZ).strftime("%Y%m%d")

    for e in feed("realtime/metro").entity:
        if not e.HasField("trip_update"):
            continue
        u = e.trip_update
        tid, date = u.trip.trip_id, u.trip.start_date or today
        key = f"{date}|{tid}"  # one record per run; the return run has its own trip_id
        for s in u.stop_time_update:
            if not s.HasField("departure"):
                continue
            d, hms = s.departure, times.get((tid, s.stop_id))
            sched = clock(date, hms) if hms else None
            if d.HasField("delay"):
                delay = d.delay
            elif d.time and sched:
                delay = d.time - sched
            else:
                continue
            actual = d.time or (sched + delay if sched else 0)
            if not actual:
                continue
            trip = state["trips"].get(key)
            old = trip["stops"].get(s.stop_id) if trip else None
            if delay > LIMIT:
                if not trip:
                    trip = state["trips"][key] = {"date": date, "to": heads.get(tid, ""), "stops": {}}
                name = stops.get(s.stop_id, s.stop_id)
                trip["stops"][s.stop_id] = {"name": name, "section": section(name), "delay": delay, "at": actual}
            elif old and old["at"] > now - 600:
                del trip["stops"][s.stop_id]  # predicted late, then recovered

    live = set()
    for e in feed("alerts/metro").entity:
        if not e.HasField("alert"):
            continue
        a = e.alert
        if a.active_period and not any((p.start or 0) <= now <= (p.end or 2**40) for p in a.active_period):
            continue
        text = lambda t: t.translation[0].text if t.translation else ""
        live.add(e.id)
        old = state["alerts"].get(e.id, {})
        state["alerts"][e.id] = {"title": text(a.header_text), "detail": text(a.description_text),
            "first": old.get("first", now), "effect": int(a.effect), "ended": None}
    for i, a in state["alerts"].items():
        if i not in live and not a["ended"]:
            a["ended"] = now

    cutoff = (datetime.now(TZ) - timedelta(days=90)).strftime("%Y%m%d")
    state["trips"] = {k: t for k, t in state["trips"].items() if t["stops"] and t["date"] >= cutoff}

    out = []
    for t in state["trips"].values():
        # only count departures whose (last reported) time has passed
        gone = sorted((s for s in t["stops"].values() if s["at"] <= now), key=lambda s: s["at"])
        if not gone:
            continue
        out.append({"date": t["date"], "to": t["to"], "stops": gone})

    json.dump(state, open("state.json", "w"), indent=1, sort_keys=True)
    json.dump({"updated": now, "trips": out, "alerts": list(state["alerts"].values())}, open("site/data.json", "w"))

main()
