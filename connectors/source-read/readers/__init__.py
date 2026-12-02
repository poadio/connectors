# Lecteurs de source-read : un module par format, même contrat (voir base.py).
#
#   READERS[format] = (module des options, fonction de lecture)
#   read_with(format, src, options, ctx) → générateur de (rang, ligne)
#
# json, geojson, jsonl, csv : formats d'origine (lus aussi par meta pour l'échantillon) ; ics, xlsx, ods, xml, kml,
# kmz, gpx : lus seulement ici (l'échantillon de meta passe par le mode sample de source-read).

from . import csvfile, gpx, ics, jsonfile, kml, ods, xlsx, xml

READERS = {
    "json": (jsonfile, jsonfile.read),
    "geojson": (jsonfile, jsonfile.read),
    "csv": (csvfile, csvfile.read),
    "jsonl": (jsonfile, jsonfile.read),
    "ics": (ics, ics.read),
    "xlsx": (xlsx, xlsx.read),
    "ods": (ods, ods.read),
    "xml": (xml, xml.read),
    "kml": (kml, kml.read),
    "kmz": (kml, kml.read_kmz),
    "gpx": (gpx, gpx.read),
}

# Formats dont les options passent par le paramètre « options » (les autres ont root, csv)
OPTION_FORMATS = ("ics", "xlsx", "ods", "xml", "kml", "kmz", "gpx")
# Archives zip : lues depuis un fichier (copie sur le disque de l'étape pour une adresse ou un fichier envoyé)
ZIP_FORMATS = ("xlsx", "ods", "kmz")


def parse_options(fmt, raw):
    module = READERS[fmt][0]
    return module.parse_options(raw) if fmt in OPTION_FORMATS else {}


def read_with(fmt, src, options, ctx):
    return READERS[fmt][1](src, options, ctx)
