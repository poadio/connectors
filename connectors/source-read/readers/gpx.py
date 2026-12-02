# Lecteur GPX (traces GPS) : une ligne par point de passage (wpt), itinéraire (rte) ou trace (trk).
#
# Construit sur xmlpull (DOCTYPE et entités refusés), en flux : une trace de 100 000 points ne garde que ses
# coordonnées, pas un objet par point.
#
# Champs : kind (wpt, rte, trk), name, desc, cmt, type, src, number, sym (wpt), ele (wpt), time (wpt : son heure ;
# rte, trk : l'heure du premier point), start_time et end_time (rte, trk), points (nombre de points), geometry :
# Point (wpt), LineString (rte, et trk d'un seul segment), MultiLineString (trk de plusieurs segments), en 2D,
# compatible avec transform: geojson. Lien (link href) : url.
#
# Option (bloc gpx: de la déclaration) : kinds, les sortes gardées, par défaut [wpt, rte, trk].

from .base import Failure, option_keys
from .xmlpull import XmlPull, local

OPTIONS = ("kinds",)
KINDS = ("wpt", "rte", "trk")
TEXT_FIELDS = ("name", "desc", "cmt", "type", "src", "number", "sym")
MAX_POINTS = 5_000_000


def parse_options(raw):
    raw = option_keys(raw, OPTIONS, "gpx")
    kinds = raw.get("kinds")
    if kinds in (None, []):
        return {"kinds": KINDS}
    if isinstance(kinds, str):
        kinds = [k.strip() for k in kinds.split(",") if k.strip()]
    if not isinstance(kinds, list) or not kinds or any(k not in KINDS for k in kinds):
        raise Failure("gpx.kinds : une liste parmi wpt (points de passage), rte (itinéraires), trk (traces).")
    return {"kinds": tuple(kinds)}


def _point(attrs):
    try:
        lat = float(attrs.get("lat"))
        lon = float(attrs.get("lon"))
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return [lon, lat]


def _number(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return int(value) if value.is_integer() else value


def read(src, options, ctx):
    kinds = options.get("kinds") or KINDS
    pull = XmlPull(src.binary(), "GPX")
    depth = 0
    item = None  # enregistrement en cours
    field = None  # champ texte en cours (enfant direct de l'élément, ou du point d'un wpt)
    buffer = []
    point_time = None  # heure du point de trace en cours
    in_point = False
    segments = None
    current = None
    number = 0
    for event in pull.events():
        kind = event[0]
        if kind == "start":
            depth += 1
            name = local(event[1])
            if depth == 1:
                if name != "gpx":
                    raise Failure("GPX illisible : la racine du document est <%s>, pas <gpx>." % name)
                continue
            if depth == 2 and name in KINDS:
                item = {"kind": name, "name": None, "desc": None, "cmt": None, "type": None, "src": None, "number": None, "url": None}
                segments = []
                current = None
                if name == "wpt":
                    item.update({"sym": None, "ele": None, "time": None})
                    item["geometry"] = None
                    point = _point(event[2])
                    if point is not None:
                        item["geometry"] = {"type": "Point", "coordinates": point}
                    else:
                        ctx.problems.add(number + 1, "geometry", "%s,%s" % (event[2].get("lat"), event[2].get("lon")), "point GPX sans lat/lon lisibles")
                else:
                    item.update({"time": None, "start_time": None, "end_time": None, "points": 0})
                    if name == "rte":
                        current = []
                        segments.append(current)
                continue
            if item is None:
                continue
            if depth == 3:
                if name in TEXT_FIELDS or (item["kind"] == "wpt" and name in ("ele", "time")):
                    field = name
                    buffer = []
                elif name == "link" and item["url"] is None:
                    item["url"] = event[2].get("href")
                elif name == "trkseg" and item["kind"] == "trk":
                    current = []
                    segments.append(current)
                elif name == "rtept" and item["kind"] == "rte":
                    point = _point(event[2])
                    if point is not None:
                        current.append(point)
                        item["points"] += 1
                    in_point = True
            elif depth == 4 and name == "trkpt" and item["kind"] == "trk" and current is not None:
                point = _point(event[2])
                if point is not None:
                    current.append(point)
                    item["points"] += 1
                in_point = True
            elif in_point and name == "time":
                field = "point_time"
                buffer = []
            if item is not None and item.get("points", 0) > MAX_POINTS:
                raise Failure("GPX : une trace a plus de %d points." % MAX_POINTS)
        elif kind == "text":
            if field is not None:
                buffer.append(event[1])
        else:
            name = local(event[1])
            if field is not None and name in (field, "time"):
                text = "".join(buffer).strip() or None
                if field == "point_time":
                    point_time = text
                    if text and item is not None:
                        if item.get("start_time") is None:
                            item["start_time"] = text
                            item["time"] = text
                        item["end_time"] = text
                elif field == "ele":
                    item["ele"] = _number(text)
                elif field == "number":
                    item["number"] = _number(text)
                else:
                    item[field] = text
                field = None
            elif name in ("trkpt", "rtept"):
                in_point = False
                point_time = None
            elif depth == 2 and item is not None and name == item["kind"]:
                if item["kind"] != "wpt":
                    lines = [s for s in segments if len(s) >= 2]
                    if not lines:
                        single = [p for s in segments for p in s]
                        item["geometry"] = {"type": "Point", "coordinates": single[0]} if single else None
                    elif len(lines) == 1:
                        item["geometry"] = {"type": "LineString", "coordinates": lines[0]}
                    else:
                        item["geometry"] = {"type": "MultiLineString", "coordinates": lines}
                if item["kind"] in kinds:
                    number += 1
                    yield number, item
                    if ctx.late():
                        return
                item = None
                segments = None
                current = None
            depth -= 1
    ctx.details["kinds"] = list(kinds)
