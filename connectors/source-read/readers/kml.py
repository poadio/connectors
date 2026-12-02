# Lecteurs KML et KMZ (Google Earth, uMap, Mes cartes…) : une ligne par Placemark, à toute profondeur.
#
# Construit sur le lecteur XML (xmlpull : DOCTYPE et entités refusés). Champs d'une ligne : id, name, description,
# folder (dossiers et document englobants, « Parcs / Nord »), style (styleUrl), address, snippet, when (TimeStamp),
# begin et end (TimeSpan), geometry (GeoJSON en 2 dimensions, compatible avec transform: geojson), puis les
# données étendues (ExtendedData : Data et SchemaData/SimpleData), chacune sous son nom (« data.<nom> » si le nom
# est déjà pris).
#
# Géométries : Point, LineString, LinearRing (→ LineString), Polygon (anneaux extérieur et intérieurs),
# MultiGeometry (→ MultiPoint, MultiLineString, MultiPolygon si homogène, sinon GeometryCollection), gx:Track
# (→ LineString), gx:MultiTrack (→ MultiLineString). L'altitude est écartée (colonnes geometry en 2D).
#
# KMZ : archive zip (zipsafe) ; le document lu est doc.kml, sinon le premier .kml de l'archive.

from .base import Failure, option_keys
from .xmlpull import Path, XmlPull, local, records
from .zipsafe import open_zip

OPTIONS = ()
BASE_FIELDS = ("id", "name", "description", "folder", "style", "address", "snippet", "when", "begin", "end", "geometry")


def parse_options(raw):
    option_keys(raw, OPTIONS, "kml")
    return {}


def _strip(key):
    return key.split(":", 1)[1] if ":" in key else key


def _get(node, name):
    """Enfant `name` (avec ou sans préfixe) d'un dict ; None sinon."""
    if not isinstance(node, dict):
        return None
    if name in node:
        return node[name]
    for key, value in node.items():
        if _strip(key) == name:
            return value
    return None


def _list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _text(value):
    if isinstance(value, dict):
        value = value.get("#text")
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return None


def _coords(text, separator=","):
    """« lon,lat[,alt] lon,lat… » → [[lon, lat], …] ; None si illisible."""
    text = _text(text)
    if text is None:
        return None
    out = []
    if separator == ",":
        tuples = text.replace("\n", " ").replace("\t", " ").split()
        # « lon, lat » (espace après la virgule) : rare, mais vu
        if any(t.endswith(",") for t in tuples):
            tuples = " ".join(tuples).replace(", ", ",").split()
        for item in tuples:
            parts = item.split(",")
            if len(parts) < 2:
                return None
            try:
                out.append([float(parts[0]), float(parts[1])])
            except ValueError:
                return None
    else:
        parts = text.split()
        if len(parts) < 2:
            return None
        try:
            out.append([float(parts[0]), float(parts[1])])
        except ValueError:
            return None
    return out


def _geometry(kind, node):
    kind = _strip(kind)
    if kind == "Point":
        points = _coords(_get(node, "coordinates"))
        return {"type": "Point", "coordinates": points[0]} if points else None
    if kind in ("LineString", "LinearRing"):
        points = _coords(_get(node, "coordinates"))
        return {"type": "LineString", "coordinates": points} if points and len(points) >= 2 else None
    if kind == "Polygon":
        rings = []
        outer = _get(_get(node, "outerBoundaryIs"), "LinearRing")
        ring = _coords(_get(outer, "coordinates")) if outer is not None else None
        if not ring or len(ring) < 3:
            return None
        rings.append(_closed(ring))
        for inner in _list(_get(node, "innerBoundaryIs")):
            for linear in _list(_get(inner, "LinearRing")):
                hole = _coords(_get(linear, "coordinates"))
                if hole and len(hole) >= 3:
                    rings.append(_closed(hole))
        return {"type": "Polygon", "coordinates": rings}
    if kind == "Track":
        points = []
        for coord in _list(_get(node, "coord")):
            found = _coords(coord, " ")
            if found:
                points.extend(found)
        return {"type": "LineString", "coordinates": points} if len(points) >= 2 else ({"type": "Point", "coordinates": points[0]} if points else None)
    if kind == "MultiTrack":
        lines = [g["coordinates"] for t in _list(_get(node, "Track")) for g in [_geometry("Track", t)] if g and g["type"] == "LineString"]
        return {"type": "MultiLineString", "coordinates": lines} if lines else None
    if kind == "MultiGeometry":
        parts = _geometries(node)
        if not parts:
            return None
        kinds = {g["type"] for g in parts}
        if kinds == {"Point"}:
            return {"type": "MultiPoint", "coordinates": [g["coordinates"] for g in parts]}
        if kinds <= {"LineString", "MultiLineString"}:
            return {"type": "MultiLineString", "coordinates": [c for g in parts for c in ([g["coordinates"]] if g["type"] == "LineString" else g["coordinates"])]}
        if kinds <= {"Polygon", "MultiPolygon"}:
            return {"type": "MultiPolygon", "coordinates": [c for g in parts for c in ([g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"])]}
        return {"type": "GeometryCollection", "geometries": parts}
    return None


GEOMETRY_NAMES = ("Point", "LineString", "LinearRing", "Polygon", "MultiGeometry", "Track", "MultiTrack")


def _geometries(node):
    out = []
    if not isinstance(node, dict):
        return out
    for key, value in node.items():
        if _strip(key) in GEOMETRY_NAMES:
            for item in _list(value):
                geometry = _geometry(key, item)
                if geometry is not None:
                    out.append(geometry)
    return out


def _closed(ring):
    return ring if ring[0] == ring[-1] else ring + [ring[0]]


def placemark(record, context, number, ctx):
    out = {
        "id": record.get("@id"),
        "name": _text(_get(record, "name")),
        "description": _text(_get(record, "description")),
        "folder": " / ".join(context) if context else None,
        "style": _text(_get(record, "styleUrl")),
        "address": _text(_get(record, "address")),
        "snippet": _text(_get(record, "Snippet")),
        "when": _text(_get(_get(record, "TimeStamp"), "when")),
        "begin": _text(_get(_get(record, "TimeSpan"), "begin")),
        "end": _text(_get(_get(record, "TimeSpan"), "end")),
        "geometry": None,
    }
    geometries = _geometries(record)
    if len(geometries) == 1:
        out["geometry"] = geometries[0]
    elif geometries:
        out["geometry"] = {"type": "GeometryCollection", "geometries": geometries}
    elif any(_strip(k) in GEOMETRY_NAMES for k in record):
        ctx.problems.add(number, "geometry", "", "géométrie KML illisible (coordonnées)")
    extended = _get(record, "ExtendedData")
    if isinstance(extended, dict):
        pairs = []
        for data in _list(_get(extended, "Data")):
            if isinstance(data, dict) and data.get("@name"):
                pairs.append((data["@name"], _text(_get(data, "value"))))
        for schema in _list(_get(extended, "SchemaData")):
            for simple in _list(_get(schema, "SimpleData")):
                if isinstance(simple, dict) and simple.get("@name"):
                    pairs.append((simple["@name"], _text(simple)))
        for name, value in pairs:
            key = name if name not in out else "data." + name
            out[key] = value
    return out


def read_document(stream, ctx, label):
    pull = XmlPull(stream, label)
    number = 0
    for record, _name, context in records(pull, [Path("Placemark")], ctx, context_local=("Folder", "Document")):
        number += 1
        yield number, placemark(record, context, number, ctx)
    if pull.root is not None and local(pull.root) != "kml" and number == 0:
        raise Failure("%s illisible : la racine du document est <%s>, pas <kml>." % (label, local(pull.root)))
    ctx.details["placemarks"] = number


def read(src, options, ctx):
    yield from read_document(src.binary(), ctx, "KML")


def read_kmz(src, options, ctx):
    archive, cleanup = open_zip(src, ctx, "KMZ")
    try:
        names = archive.names()
        kml = archive.find("doc.kml") or next((n for n in names if n.lower().endswith(".kml") and "/" not in n), None) or next((n for n in names if n.lower().endswith(".kml")), None)
        if kml is None:
            raise Failure("KMZ illisible : aucun document .kml dans l'archive.")
        ctx.details["document"] = kml
        handle = archive.open(kml)
        try:
            yield from read_document(handle, ctx, "KMZ")
        finally:
            handle.close()
    finally:
        cleanup()
