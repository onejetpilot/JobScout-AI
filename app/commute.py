"""Approximate rail travel from Нахабино. Static HH /metro/1 snapshot, no live schedules."""
import heapq
import json
import math
from collections import defaultdict
from pathlib import Path

from app.distance import normalize, point


def gap(a, b):
    return math.hypot((a["lat"]-b["lat"])*111, (a["lng"]-b["lng"])*63)


def network():
    lines = defaultdict(list)
    for s in json.loads(Path(__file__).with_name("transport_stations.json").read_text(encoding="utf-8-sig")):
        line = str(s["line"])
        if line not in ("11", "171"):
            lines[line].append(s)
    # HH appends some in-fill stations out of order.
    for line, name, before in [("132","Марьина Роща","Рижская"),("133","Пыхтино","Аэропорт Внуково")]:
        path = lines[line]
        node = next(s for s in path if s["name"] == name)
        path.remove(node)
        path.insert(next(i for i,s in enumerate(path) if s["name"] == before),node)
    lines["98"] = lines["98"][:4][::-1] + lines["98"][4:9] + [lines["98"][-1]]
    stations, edges = [], defaultdict(list)
    def connect(i, j, minutes):
        edges[i].append((j, minutes))
        edges[j].append((i, minutes))
    for line, path in lines.items():
        start = len(stations)
        stations.extend(path)
        duration = 3.25 if line in ("131","132","135","136") else 2.5
        for i in range(start+1,len(stations)):
            if line == "4" and i == start+11:
                connect(start+7, i, 4)
            else:
                connect(i-1, i, duration)
        if line in ("5","95","97"):
            connect(start,len(stations)-1,duration)
    # Exclude suspect coordinates from walking links, retaining the rail stops.
    usable = [i for i,s in enumerate(stations) if 54 < s["lat"] < 57 and 35 < s["lng"] < 40
              and s["name"] not in ("Покровское","Сколково")]
    for pos,i in enumerate(usable):
        for j in usable[:pos]:
            if stations[i]["line"] == stations[j]["line"]:
                continue
            walk = gap(stations[i],stations[j])
            if walk <= 0.55:
                connect(i,j,6 + 16*walk)
    origin = next(i for i,s in enumerate(stations) if s["name"] == "Нахабино")
    times = {origin: 20}  # 15 minutes on foot plus 5 waiting
    queue = [(20,origin)]
    while queue:
        t,i = heapq.heappop(queue)
        if t > times[i]:
            continue
        for j, cost in edges[i]:
            if t+cost < times.get(j,math.inf):
                times[j] = t+cost
                heapq.heappush(queue,(t+cost,j))
    times[origin] = 15
    return [(stations[i],times[i]) for i in usable if i in times]


STOPS = network()


def minutes(station, lat=None, lng=None):
    if point(lat,lng):
        end = {"lat":float(lat),"lng":float(lng)}
        options = [time+walk*16 for stop,time in STOPS if (walk := gap(stop,end)) <= 1.5]
    elif station:
        options = [time for stop,time in STOPS if normalize(stop["name"]) == normalize(station)]
    else:
        return None
    return 5 * math.ceil(min(options)/5) if options else None
