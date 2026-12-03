# Résumé des sorties JSON d'ogrinfo et de gdalinfo : ce qu'une étape suivante lit ({{ steps.<nom>.info.layers[0].features }}…),
# borné (la sortie d'une étape est plafonnée à 1 Mio). Les noms des clés sont en snake_case.

import re

MAX_LAYERS = 200
MAX_FIELDS = 500
WKT_CHARS = 4000


def srs_of(cs):
    """{ epsg, name, wkt } d'un « coordinateSystem » de GDAL (projjson si présent) ; None sans SRS."""
    if not isinstance(cs, dict) or not (cs.get("wkt") or cs.get("projjson")):
        return None
    pj = cs.get("projjson") if isinstance(cs.get("projjson"), dict) else {}
    ident = pj.get("id") if isinstance(pj.get("id"), dict) else {}
    out = {"epsg": None, "authority": None, "name": pj.get("name")}
    if not ident:
        # gdalinfo ne donne pas toujours le projjson : l'identifiant de tête est le dernier ID[…] du WKT
        m = re.search(r'ID\["([A-Za-z]+)",(\d+)\]\]\s*$', cs.get("wkt") or "")
        if m:
            ident = {"authority": m.group(1), "code": m.group(2)}
        m = re.match(r'\s*[A-Z]+CRS\["([^"]+)"', cs.get("wkt") or "")
        if m and not out["name"]:
            out["name"] = m.group(1)
    if ident.get("authority") and ident.get("code") is not None:
        out["authority"] = "%s:%s" % (ident["authority"], ident["code"])
        if ident["authority"] == "EPSG":
            try:
                out["epsg"] = int(ident["code"])
            except (TypeError, ValueError):
                pass
    if out["authority"] is None:  # sans code : le WKT, seul moyen de savoir de quel SRS il s'agit
        wkt = cs.get("wkt") or ""
        out["wkt"] = wkt if len(wkt) <= WKT_CHARS else wkt[:WKT_CHARS] + "…"
    return out


def vector(doc):
    layers = []
    for layer in (doc.get("layers") or [])[:MAX_LAYERS]:
        geoms = []
        for g in layer.get("geometryFields") or []:
            geoms.append({"name": g.get("name") or None, "type": g.get("type"), "extent": g.get("extent"), "srs": srs_of(g.get("coordinateSystem"))})
        fields = [{"name": f.get("name"), "type": f.get("type") + ("/" + f["subType"] if f.get("subType") else "")} for f in (layer.get("fields") or [])[:MAX_FIELDS]]
        first = geoms[0] if geoms else {}
        layers.append({
            "name": layer.get("name"),
            "features": layer.get("featureCount"),
            "geometry_type": first.get("type"),
            "geometry_column": first.get("name"),
            "srs": first.get("srs"),
            "epsg": (first.get("srs") or {}).get("epsg"),
            "extent": first.get("extent"),
            "fields": fields,
            "field_count": len(layer.get("fields") or []),
            "geometry_fields": geoms if len(geoms) > 1 else None,
        })
    return {
        "kind": "vector",
        "driver": doc.get("driverShortName"),
        "layer_count": len(doc.get("layers") or []),
        "layers": layers,
    }


def raster(doc):
    size = doc.get("size") or [None, None]
    gt = doc.get("geoTransform")
    bands = []
    for b in (doc.get("bands") or [])[:64]:
        bands.append({"band": b.get("band"), "type": b.get("type"), "color": b.get("colorInterpretation"), "nodata": b.get("noDataValue")})
    corners = doc.get("cornerCoordinates") or {}
    extent = None
    if corners.get("lowerLeft") and corners.get("upperRight"):
        extent = [corners["lowerLeft"][0], corners["lowerLeft"][1], corners["upperRight"][0], corners["upperRight"][1]]
    srs = srs_of(doc.get("coordinateSystem"))
    meta = doc.get("metadata") or {}
    structure = meta.get("IMAGE_STRUCTURE") or {}
    return {
        "kind": "raster",
        "driver": doc.get("driverShortName"),
        "width": size[0],
        "height": size[1],
        "band_count": len(doc.get("bands") or []),
        "bands": bands,
        "srs": srs,
        "epsg": (srs or {}).get("epsg"),
        "resolution": [gt[1], abs(gt[5])] if isinstance(gt, list) and len(gt) == 6 else None,
        "extent": extent,
        "compression": structure.get("COMPRESSION"),
        "layout": structure.get("LAYOUT"),
    }
