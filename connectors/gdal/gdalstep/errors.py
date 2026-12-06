# Erreurs de GDAL rendues lisibles (gdal 1.2.1).
#
# GDAL parle à qui le lance : chemins du conteneur (/work/gdal-…/src/faux.zip), préfixes /vsizip/, /vsicurl/…,
# conseils pour la ligne de commande (« Changing the filename to /vsizip/… may help », « Set SHAPE_RESTORE_SHX config
# option… »). Rien de cela ne dit quoi que ce soit à l'utilisateur de l'application. Ici :
#   - explain(brut) rend (code, message) : code stable (CODES) et message en français, avec le nom que l'utilisateur
#     connaît (fichier ou objet de la source, adresse sans query string), sans conseil technique ;
#   - detail(brut) rend le message brut pour le développeur (ligne debug du puits de logs) : chemins internes gardés,
#     query strings retirées, secrets masqués (step.mask).
#
# Les noms connus sont déclarés par run.py au fil de l'étape (alias : chemin interne → nom montré) ; un chemin interne
# qui n'a pas d'alias est réduit à son nom de fichier (ou à son chemin sous /files/in).

import os
import re

from .step import mask

# Codes stables de la ligne d'erreur et du résultat { error: { message, code } }. « step » : refus du connecteur
# lui-même (paramètre, limite, réseau), sans GDAL.
CODES = ("archive", "no_layer", "layer_missing", "format", "crs", "geometry", "not_found", "gdal", "step")

VECTOR_READ = "Shapefile, GeoPackage, GeoJSON, FlatGeobuf, CSV, KML, GPX, MapInfo, FileGDB, DXF"
RASTER_READ = "GeoTIFF, PNG, JPEG, JPEG 2000, ASCII Grid, XYZ, EHdr, Erdas Imagine, GeoPackage"
RASTER_TOOLS = ("gdalinfo", "gdal_translate", "gdalwarp")

_aliases = {}  # chemin interne → nom montré


def alias(internal, shown):
    """Déclare le nom que l'utilisateur connaît pour un chemin interne (et pour son chemin réel)."""
    if not internal or not shown:
        return
    for path in {internal.rstrip("/"), os.path.realpath(internal).rstrip("/")}:
        if path:
            _aliases[path] = shown


def reset():
    _aliases.clear()


def _roots():
    out = ["/work", "/tmp", "/files/in", "/files/out", "/poad"]
    for name in ("POAD_WORKDIR", "POAD_FILES_IN", "POAD_FILES_OUT", "GEO_TMPDIR"):
        value = (os.environ.get(name) or "").rstrip("/")
        if value.startswith("/") and value not in out:
            out.append(value)
    return out


_VSI = re.compile(r"/vsi[a-z0-9_]+/")
_QUERY = re.compile(r"(https?://[^\s?#'\"`«»]+)[?#][^\s'\"`«»]*?(?=[.,;:]?(?:$|[\s'\"`«»]))")
_PATH_CHARS = r"[^\s'\"`«»,;()]"


def _no_query(text):
    return _QUERY.sub(r"\1", text)


def _files_in():
    return (os.environ.get("POAD_FILES_IN") or "/files/in").rstrip("/")


def _shown_path(path):
    """Chemin interne sans alias : son chemin sous /files/in, sinon son nom de fichier."""
    for base in {_files_in(), "/files/in"}:
        if path.startswith(base + "/"):
            return path[len(base) + 1:]
    name = path.rstrip("/").rsplit("/", 1)[-1]
    return name or path


def strip_paths(text):
    """Chemins internes et préfixes /vsi…/ remplacés par le nom connu ; adresses sans query string."""
    text = _no_query(str(text))
    text = _VSI.sub("/", text)  # « /vsizip//work/… » → « //work/… », réduit plus bas
    text = re.sub(r"(?<!:)/{2,}(?=[A-Za-z0-9_.-])", "/", text)
    text = re.sub(r"(?<![:/A-Za-z0-9])/(https?:/)/?", r"\1/", text)  # « /vsicurl/https://… » → « https://… »
    for internal in sorted(_aliases, key=len, reverse=True):
        shown = _aliases[internal]
        text = re.sub(re.escape(internal) + r"(?=$|[/\s'\"`«»,;:)])", lambda _m, s=shown: s, text)
    roots = "|".join(re.escape(r) for r in sorted(_roots(), key=len, reverse=True))
    pattern = re.compile(r"(?<![A-Za-z0-9_.-])(?:%s)(?:/%s+)+" % (roots, _PATH_CHARS))

    def shorten(match):
        path = match.group(0)
        tail = ""
        while path and path[-1] in ".:":
            tail = path[-1] + tail
            path = path[:-1]
        return _shown_path(path) + tail

    return pattern.sub(shorten, text)


# Conseils de GDAL destinés à qui tape la commande : retirés du message montré.
_HINTS = (
    re.compile(r"\s*Changing the filename to .*? may help it to be (?:recognized|opened)\.?", re.I),
    re.compile(r"\s*You may want to [^.]*\.?", re.I),
    re.compile(r"\s*Set \w+ config option to [^.]*\.?", re.I),
    re.compile(r"\s*\(use -skipfailures to skip errors\)", re.I),
    re.compile(r"\s*It could have been recognized by driver [^.]*\.?", re.I),
    re.compile(r"\s*(?:See|Consult) https?://\S*gdal\.org\S*\.?", re.I),
    re.compile(r"\s*Try (?:using|with|to use) [^.]*\.?", re.I),
)


def strip_hints(text):
    for pattern in _HINTS:
        text = pattern.sub("", text)
    return text


def _quotes(text):
    return re.sub(r"`([^`']*)'", r"« \1 »", text)


def clean(text):
    """Message nettoyé : chemins connus, sans conseil technique ni préfixe « ERROR n: », secrets masqués."""
    text = strip_hints(strip_paths(text))
    text = re.sub(r"\b(?:ERROR|FAILURE|Warning)\s*\d*\s*:\s*", "", text)
    text = re.sub(r"\bPROJ:\s*(?:internal_)?proj_[a-z_]+:\s*", "", text)
    text = _quotes(text)
    text = re.sub(r"\s*;\s*(?=;|$)", "", text)
    text = re.sub(r"\s{2,}", " ", text).strip(" ;")
    return mask(text)


def detail(text):
    """Le message brut pour le développeur : chemins internes gardés, sans query string, secrets masqués."""
    return mask(_no_query(str(text)))


def _tool_and_body(raw):
    m = re.match(r"^\s*([a-z_0-9]+) a échoué : (.*)$", raw, re.S)
    return (m.group(1), m.group(2)) if m else (None, raw)


def _first(pattern, text, flags=re.I):
    m = re.search(pattern, text, flags)
    return m.group(1) if m else None


_GEOM_FR = {
    "point": "point", "multipoint": "multipoint", "linestring": "ligne", "multilinestring": "multiligne",
    "polygon": "polygone", "multipolygon": "multipolygone", "geometrycollection": "collection de géométries",
    "line": "ligne", "arc": "ligne",
}


def _geom(name):
    return _GEOM_FR.get((name or "").strip().lower().replace(" ", ""), (name or "").strip())


def explain(raw):
    """(code, message lisible) pour l'échec brut d'un outil GDAL (« <outil> a échoué : ERROR … »)."""
    raw = str(raw)
    tool, body = _tool_and_body(raw)
    raster = tool in RASTER_TOOLS
    shown = strip_paths(body)

    # Système de coordonnées inconnu (PROJ)
    srs = _first(r"crs not found:\s*([A-Za-z]+:[A-Za-z0-9_.]+)", body) or _first(r"Failed to process SRS definition:\s*([^\s;]+)", body)
    if srs or re.search(r"crs not found|Failed to process SRS definition|Unable to (?:load|import) (?:PROJ|SRS|EPSG)|Failed to create coordinate transformation|unknown srs", body, re.I):
        if srs:
            return "crs", "Système de coordonnées inconnu : %s. Donnez un code connu, par exemple EPSG:2154 (Lambert 93) ou EPSG:4326 (WGS 84)." % srs.rstrip(".")
        return "crs", "Système de coordonnées inconnu ou impossible à convertir : vérifiez s_srs et t_srs (par exemple EPSG:2154 ou EPSG:4326)."

    # Fichier non reconnu : une archive (.zip, .gz) qui n'en est pas une, sinon un format que l'étape ne lit pas
    unknown = _first(r"`([^`']+)' (?:not recognized as|is not recognized as)", shown) or _first(r"Unable to open datasource `([^`']+)'", shown)
    if unknown and re.search(r"\.(?:zip|kmz|gz|tgz)$", unknown, re.I):
        kind = "ZIP" if re.search(r"\.(?:zip|kmz)$", unknown, re.I) else "gzip"
        return "archive", "Archive illisible : « %s » n'est pas une archive %s valide (fichier abîmé, incomplet, vide, ou d'un autre format renommé)." % (unknown, kind)
    if re.search(r"Unable to open (\S+\.shx) or \S+\.SHX", shown):
        shx = _first(r"Unable to open (\S+\.shx) or", shown)
        return "not_found", "Shapefile incomplet : « %s » est introuvable (un Shapefile a besoin de ses fichiers .shp, .shx et .dbf)." % shx
    missing = _first(r"(?:^|\s)(\S+): No such file or directory", shown) or _first(r"`([^`']+)' does not exist in the file system", shown)
    if missing or re.search(r"No such file or directory|does not exist in the file system", shown, re.I):
        if missing:
            return "not_found", "Fichier introuvable : « %s »." % missing
        return "not_found", "Fichier introuvable."
    if unknown or re.search(r"not recognized as (?:being in )?a supported (?:file format|dataset name)|Unable to open datasource", shown, re.I):
        what = ("« %s » n'est pas " % unknown) if unknown else "la source n'est pas "
        if raster:
            return "format", "Format non reconnu : %sun raster lisible par l'étape (formats lus : %s)." % (what, RASTER_READ)
        return "format", "Format non reconnu : %sun fichier géographique lisible par l'étape (formats lus : %s)." % (what, VECTOR_READ)

    # Couche absente, ou aucune couche
    layer = _first(r"Couldn't fetch requested layer\s+'?([^'\s]+?)'?\.?(?:;|$|\s)", body)
    if layer:
        return "layer_missing", "Couche « %s » introuvable dans la source." % layer
    if re.search(r"\bno (?:vector )?layers?\b|contains no layers?|has no layers?", body, re.I):
        return "no_layer", "La source ne contient aucune couche vecteur lisible."

    # Géométries
    mismatch = re.search(r"Feature geometry type is ([\w ]+?), expected layer geometry type is ([\w ]+?)(?:[.;]|$)", body)
    if mismatch:
        return "geometry", "Géométrie incompatible : un objet de type %s ne va pas dans une couche de type %s. Choisissez « geometry_type » (auto, keep, ou le type voulu)." % (_geom(mismatch.group(1)), _geom(mismatch.group(2)))
    shp = re.search(r"Attempt to write non-(\w+) \((\w+)\) geometry to (\w+) (?:type )?shapefile", body, re.I)
    if shp:
        return "geometry", "Géométrie incompatible : un objet de type %s ne va pas dans un Shapefile de type %s. Choisissez « geometry_type » (auto, keep, ou le type voulu)." % (_geom(shp.group(2)), _geom(shp.group(3)))
    pg = re.search(r"Geometry type \((\w+)\) does not match column type \((\w+)\)", body, re.I)
    if pg:
        return "geometry", "Géométrie incompatible : un objet de type %s ne va pas dans une colonne de type %s. Choisissez « geometry_type » (auto promeut en multi) ou une autre table." % (_geom(pg.group(1)), _geom(pg.group(2)))
    if re.search(r"Self-intersection|Ring Self-intersection|TopologyException|invalid geometry|geometry is invalid|IllegalArgumentException|Too few points|Invalid number of points|Points of LinearRing do not form a closed linestring", body, re.I):
        return "geometry", "Géométrie invalide dans la source (polygone qui se recoupe, anneau non fermé, trop peu de points…) : activez « make_valid »."
    if re.search(r"Mismatched geometry type|Attempt to write non-\w+ .*geometry", body, re.I):
        return "geometry", "Géométrie incompatible avec la couche écrite : choisissez « geometry_type » (auto, keep, ou le type voulu)."

    # Le reste : le message de GDAL, nettoyé
    text = clean(body) or "échec sans message"
    return "gdal", "GDAL : %s" % text


def own(message, code=None):
    """Échec du connecteur lui-même : code donné (ou « step »), message nettoyé par sécurité."""
    return (code if code in CODES else "step"), clean(message)
