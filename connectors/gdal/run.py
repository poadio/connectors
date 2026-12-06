#!/usr/bin/env python3
# Connecteur gdal : conversions et lectures de données géographiques avec GDAL/OGR (image officielle
# ghcr.io/osgeo/gdal ubuntu-small, épinglée par son digest).
#
# Opérations (paramètre « operation ») :
#   convert  ogr2ogr, vecteur : d'un fichier (étape précédente ou adresse, ZIP et gzip lus en place) ou d'une table
#            PostGIS du projet, vers un fichier d'étape (GeoPackage, GeoJSON, Shapefile zippé, FlatGeobuf, CSV, KML) ou
#            vers une table PostGIS du projet (create, overwrite, append) ; couche, filtre, colonnes, reprojection,
#            type de géométrie, géométries rendues valides, collections éclatées, encodage, emprise. Vers un fichier :
#            couche nommée (layer_name, -nln) ; append_to ajoute la couche à un GeoPackage d'une étape précédente
#            (-update, puis layer_mode : create, overwrite ou append), pour un seul fichier à plusieurs couches.
#   raster   gdalwarp puis gdal_translate : GeoTIFF ou COG, reprojection, découpage par emprise, rééchantillonnage.
#   info     ogrinfo / gdalinfo en JSON, résumé dans la sortie de l'étape (couches, champs, SRS, emprise, nombre
#            d'objets ; taille, bandes, résolution d'un raster).
#
# Aucune commande libre : chaque paramètre est validé (gdalstep/params.py), puis devient un argument d'une liste passée
# à l'outil sans shell (gdalstep/tools.py). GDAL ne fait aucune requête réseau : une adresse est téléchargée par notre
# client vérifié (gdalstep/guard.py, garde des adresses de source-read), puis lue sur le disque de l'étape. Les
# identifiants de la base (credential project-db) restent des variables PG* : la source « PG: » est vide.
#
# Monté en /poad/run.sh (les modules en /poad/gdalstep/) et lancé par « python3 -I -u /poad/run.sh » (voir fiche.json).
# Bibliothèque standard seulement. Journal : avancement sur stdout (info), GDAL et avertissements sur stderr (warn),
# relayés par l'exécuteur au puits de logs avec flow, run_id et step.

import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.parse

# Les modules sont à côté du script (python3 -I n'ajoute pas son dossier au chemin des modules)
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from gdalstep import archive, errors, guard, params, summary, tools  # noqa: E402
from gdalstep.params import Failure  # noqa: E402
from gdalstep.step import GdalFailure, SendError, debug, info, report_failure, send_file, send_output, warn  # noqa: E402

STEP_FILE_MAX = 64 << 20  # taille maximale d'un fichier d'étape (exécuteur : MAX_EXCHANGE_FILE_BYTES)
MAX_FSIZE = 8 << 30


class Context:
    def __init__(self):
        self.started = time.monotonic()
        self.operation = params.choice("operation", "GEO_OPERATION", params.OPERATIONS)
        self.max_bytes = params.integer("max_input_mb", "GEO_MAX_INPUT_MB", params.MAX_INPUT_MB) << 20
        self.max_seconds = params.integer("max_seconds", "GEO_MAX_SECONDS", params.MAX_SECONDS)
        self.deadline = self.started + self.max_seconds
        tools.LIMIT_SECONDS[0] = self.max_seconds
        base = os.environ.get("POAD_WORKDIR") or "/work"
        if not os.path.isdir(base) or not os.access(base, os.W_OK):
            base = tempfile.gettempdir()
        self.work = tempfile.mkdtemp(prefix="gdal-", dir=base)
        os.makedirs(os.path.join(self.work, "tmp"))
        os.environ["GEO_TMPDIR"] = os.path.join(self.work, "tmp")
        free = shutil.disk_usage(self.work).free
        self.fsize = max(16 << 20, min(MAX_FSIZE, free - (16 << 20)))
        self.messages = tools.Messages()
        self.partial = []  # fichiers produits à retirer si l'étape échoue

    def run(self, argv, **kw):
        kw.setdefault("fsize", self.fsize)
        return tools.run(argv, self.deadline, self.messages, **kw)

    def cleanup(self, failed):
        shutil.rmtree(self.work, ignore_errors=True)
        if failed:
            for path in self.partial:
                try:
                    os.remove(path)
                except OSError:
                    pass


# ---------------------------------------------------------------------------
# Source : un fichier local (étape précédente, ou adresse téléchargée), ou une table de la base du projet


def has_pg():
    return bool(os.environ.get("PGHOST"))


def require_pg(what):
    if not has_pg():
        raise Failure("%s demande la base du projet : l'étape doit nommer le credential project-db (ou project-db:<rôle>)." % what)


def _local_name(name, path):
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(name or "")).strip("._-")[:100] or "source"
    nature = archive.magic(path)
    if nature == "zip" and not base.lower().endswith(".zip"):
        base += ".zip"
    if nature == "gzip" and not base.lower().endswith(".gz"):
        base += ".gz"
    return base


def open_source(ctx, kind):
    """Rend { gdal, pg, label, layer, drivers } : chemin GDAL (ou « PG: »), couche éventuelle."""
    given = [k for k, v in (("input", "GEO_INPUT"), ("object", "GEO_OBJECT"), ("url", "GEO_URL"), ("source_table", "GEO_SOURCE_TABLE")) if params.env(v) is not None]
    allowed = ("input", "object", "url") if kind == "raster" else ("input", "object", "url", "source_table")
    given_ok = [g for g in given if g in allowed]
    if not given_ok:
        raise Failure("Rien à lire : donnez %s." % " ou ".join("« %s »" % a for a in allowed))
    if len(given) > 1:
        raise Failure("Une seule source à la fois : %s (reçu : %s)." % (", ".join(allowed), ", ".join(given)))
    if given[0] not in allowed:
        raise Failure("« %s » ne sert pas pour l'opération %s (sources : %s)." % (given[0], ctx.operation, ", ".join(allowed)))
    layer = params.env("GEO_LAYER")
    layer = params.plain_name("layer", layer) if layer is not None else None
    inner = params.env("GEO_INNER_PATH")
    drivers = params.RASTER_INPUT_DRIVERS if kind == "raster" else params.VECTOR_INPUT_DRIVERS
    if given[0] == "source_table":
        schema, table = params.table("source_table", "GEO_SOURCE_TABLE")
        require_pg("« source_table »")
        if inner is not None:
            raise Failure("« inner_path » ne sert qu'avec une archive ZIP.")
        info("source : table %s.%s de la base du projet" % (schema, table))
        return {"gdal": "PG:", "pg": True, "label": "%s.%s" % (schema, table), "layer": "%s.%s" % (schema, table), "drivers": ()}
    folder = os.path.join(ctx.work, "src")
    os.makedirs(folder)
    if given[0] == "input":
        path = params.input_path(params.env("GEO_INPUT"))
        size = os.path.getsize(path)
        if size > ctx.max_bytes:
            raise Failure("Fichier trop gros : %s, %s au plus (max_input_mb)." % (guard.human(size), guard.human(ctx.max_bytes)))
        local = os.path.join(folder, _local_name(os.path.basename(path), path))
        os.symlink(path, local)
        label = os.path.relpath(path, os.path.realpath(os.environ.get("POAD_FILES_IN") or "/files/in"))
        errors.alias(path, label)
        info("source : fichier %s (%s)" % (label, guard.human(size)))
    elif given[0] == "object":
        # Objet du Stockage du projet (<bucket>/<chemin>, ou poad-sources), servi par le service flows
        name = guard.object_path(params.env("GEO_OBJECT"))
        temp = os.path.join(folder, "objet")
        info("source : objet %s" % name)
        guard.download_object(name, temp, ctx.max_bytes, ctx.deadline)
        local = os.path.join(folder, _local_name(os.path.basename(name), temp))
        os.rename(temp, local)
        label = name
    else:
        url = params.env("GEO_URL").strip()
        temp = os.path.join(folder, "telechargement")
        info("source : téléchargement de %s" % guard.shown_url(url))
        _size, final = guard.download(url, temp, ctx.max_bytes, ctx.deadline)
        local = os.path.join(folder, _local_name(urllib.parse.urlsplit(final).path, temp))
        os.rename(temp, local)
        label = guard.shown_url(final)
    # Dans un message d'erreur, le fichier se nomme comme l'utilisateur le connaît (fichier, objet, adresse)
    errors.alias(local, label)
    path, how = archive.gdal_path(local, kind, inner)
    if how:
        info("lecture : %s" % how)
    return {"gdal": path, "pg": False, "label": label, "layer": layer, "drivers": drivers}


def if_args(drivers):
    out = []
    for d in drivers:
        out += ["-if", d]
    return out


def list_layers(ctx, src):
    """Couches de la source (sans compter les objets) : [{ name, geometry_type }]."""
    argv = ["ogrinfo", "-json", "-so", "-nocount", "-noextent", "-ro"] + if_args(src["drivers"]) + [src["gdal"]]
    if src["layer"]:
        argv.append(src["layer"])
    try:
        raw = ctx.run(argv, with_pg=src["pg"], capture=True, quiet=True)
    except Failure as failure:
        if src["pg"] and "fetch requested layer" in str(failure):
            raise Failure("Table %s introuvable dans la base du projet (ou sans droit de lecture)." % src["label"], "not_found", failure.detail) from None
        if src["layer"] and "fetch requested layer" in str(failure):
            # Couche demandée absente : le dire avec les couches de la source, plutôt que l'erreur brute d'ogrinfo
            names = [l["name"] for l in list_layers(ctx, dict(src, layer=None))]
            raise Failure("Couche « %s » introuvable. Couches de la source : %s." % (params.short(src["layer"]), archive.listing(names)), "layer_missing", failure.detail) from None
        raise
    doc = parse_json(raw, "ogrinfo")
    layers = [{"name": l.get("name"), "geometry_type": ((l.get("geometryFields") or [{}])[0] or {}).get("type")} for l in doc.get("layers") or []]
    return layers


def parse_json(raw, tool):
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise Failure("%s : sortie JSON illisible." % tool) from None


def check_layer(src, layers):
    if src["pg"]:
        if not layers:
            raise Failure("Table %s introuvable dans la base du projet (ou sans droit de lecture)." % src["label"], "not_found")
        return
    names = [l["name"] for l in layers]
    if src["layer"] is not None and src["layer"] not in names:
        raise Failure("Couche « %s » introuvable. Couches de la source : %s." % (params.short(src["layer"]), archive.listing(names)), "layer_missing")
    if not layers:
        raise Failure("La source ne contient aucune couche vecteur lisible.", "no_layer")


# ---------------------------------------------------------------------------
# Opérations


def destination_file(ctx, name, ext, fallback):
    out_name = params.output_name("output", params.env("GEO_OUTPUT"), ext, fallback)
    out_dir = os.environ.get("POAD_FILES_OUT")
    deposit = not (out_dir and os.path.isdir(out_dir))
    if deposit:
        out_dir = os.path.join(ctx.work, "out")
        os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, out_name)
    if os.path.lexists(path):
        os.remove(path)
    ctx.partial.append(path)
    errors.alias(path, out_name)
    return out_name, path, deposit


def deliver(ctx, path, name, deposit):
    size = os.path.getsize(path)
    if size > STEP_FILE_MAX:
        raise Failure("Le fichier produit fait %s : un fichier d'étape fait %s au plus. Filtrez (where, bbox, select), écrivez dans une table, ou découpez." % (guard.human(size), guard.human(STEP_FILE_MAX)))
    if deposit:
        try:
            send_file(path, name)
        except SendError as error:
            raise Failure("Le fichier %s n'a pas pu être déposé : %s." % (name, error)) from None
    info("fichier produit : %s (%s)" % (name, guard.human(size)))
    return size


def vector_options(src_layers, to_table):
    """Options communes de ogr2ogr tirées des paramètres (déjà validés)."""
    out = []
    where = params.where("where", "GEO_WHERE")
    if where is not None:
        out += ["-where", where]
    cols = params.column_list("select", "GEO_SELECT")
    if cols is not None:
        out += ["-select", ",".join(cols)]
    s_srs = params.srs("s_srs", "GEO_S_SRS")
    t_srs = params.srs("t_srs", "GEO_T_SRS")
    if s_srs and t_srs:
        out += ["-s_srs", s_srs, "-t_srs", t_srs]
    elif s_srs:
        out += ["-a_srs", s_srs]  # SRS déclaré sans reprojection (ogr2ogr refuse -s_srs seul)
    elif t_srs:
        out += ["-t_srs", t_srs]
    gtype = params.choice("geometry_type", "GEO_GEOMETRY_TYPE", params.GEOMETRY_TYPES, "auto")
    if gtype == "auto":
        # Vers PostGIS, un Shapefile « Polygon » mêle souvent polygones et multipolygones : la colonne devient
        # multi pour accepter les deux (les points restent des points).
        kinds = {(l.get("geometry_type") or "").replace("3D ", "").replace(" Z", "").replace(" M", "") for l in src_layers}
        if to_table and kinds & {"Polygon", "LineString"}:
            out += ["-nlt", "PROMOTE_TO_MULTI"]
    elif gtype != "keep":
        out += ["-nlt", gtype]
    if params.boolean("make_valid", "GEO_MAKE_VALID"):
        out += ["-makevalid"]
    if params.boolean("explode_collections", "GEO_EXPLODE_COLLECTIONS"):
        out += ["-explodecollections"]
    box = params.bbox("bbox", "GEO_BBOX")
    box_srs = params.srs("bbox_srs", "GEO_BBOX_SRS")
    if box is not None:
        out += ["-spat"] + [repr(x) for x in box]
        if box_srs:
            out += ["-spat_srs", box_srs]
    elif box_srs:
        raise Failure("« bbox_srs » ne sert qu'avec « bbox ».")
    return out, {"where": where, "select": cols, "s_srs": s_srs, "t_srs": t_srs, "bbox": box}


def op_convert(ctx):
    src = open_source(ctx, "vector")
    layers = list_layers(ctx, src)
    check_layer(src, layers)
    chosen = [l for l in layers if src["layer"] is None or l["name"] == src["layer"]] if not src["pg"] else layers
    dest = params.choice("destination", "GEO_DESTINATION", ("file", "table"), "file")
    argv = ["ogr2ogr"]
    encoding = params.choice("encoding", "GEO_ENCODING", params.ENCODINGS, "auto")
    if encoding != "auto":
        argv += ["--config", "SHAPE_ENCODING", encoding]
    options, used = vector_options(chosen, dest == "table")
    if dest == "table":
        schema, table = params.table("table", "GEO_TABLE", required=True)
        require_pg("Une destination « table »")
        mode = params.choice("mode", "GEO_MODE", params.MODES, "create")
        if len(chosen) != 1:
            raise Failure("La source a %d couches : une table n'en reçoit qu'une, précisez « layer » parmi %s." % (len(chosen), archive.listing([l["name"] for l in chosen])))
        check_postgis(ctx)
        geom = params.env("GEO_GEOMETRY_COLUMN")
        geom = geom.strip() if geom else "geom"
        if not params.IDENT_RE.match(geom):
            raise Failure("Le paramètre « geometry_column » : minuscules, chiffres et _ (geom).")
        argv += ["-f", "PostgreSQL", "-nln", "%s.%s" % (schema, table), "-lco", "GEOMETRY_NAME=" + geom, "-lco", "SPATIAL_INDEX=GIST", "-gt", "unlimited"]
        if mode == "overwrite":
            argv += ["-overwrite"]
        elif mode == "append":
            argv += ["-append"]
        argv += if_args(src["drivers"]) + options + ["PG:", src["gdal"]]
        if src["layer"]:
            argv.append(src["layer"])
        info("destination : table %s.%s (%s)" % (schema, table, mode))
        try:
            ctx.run(argv, with_pg=True)
        except Failure as failure:
            if mode == "create" and "already exists" in str(failure):
                raise Failure("La table %s.%s existe déjà : choisissez mode overwrite (la remplacer) ou append (ajouter)." % (schema, table), "gdal", failure.detail) from None
            raise
        doc = parse_json(ctx.run(["ogrinfo", "-json", "-so", "-ro", "PG:", "%s.%s" % (schema, table)], with_pg=True, capture=True, quiet=True), "ogrinfo")
        result = summary.vector(doc)
        written = result["layers"]
        features = sum((l.get("features") or 0) for l in written)
        info("table %s.%s : %d objets, SRS %s" % (schema, table, features, (written[0].get("srs") or {}).get("authority") if written else None))
        destination = {"kind": "table", "schema": schema, "table": table, "mode": mode, "geometry_column": geom}
    else:
        fmt_name = params.env("GEO_FORMAT")
        if fmt_name is not None and fmt_name.strip() in params.MISSING_FORMATS:
            raise Failure(params.MISSING_FORMATS[fmt_name.strip()])
        fmt_name = params.choice("format", "GEO_FORMAT", tuple(params.VECTOR_FORMATS))
        fmt = params.VECTOR_FORMATS[fmt_name]
        if not fmt["multi"] and len(chosen) != 1:
            raise Failure("La source a %d couches et le format %s n'en tient qu'une : précisez « layer » parmi %s." % (len(chosen), fmt_name, archive.listing([l["name"] for l in chosen])))
        layer_name = params.env("GEO_LAYER_NAME")
        layer_name = params.plain_name("layer_name", layer_name, 63) if layer_name is not None else None
        if layer_name is not None and len(chosen) != 1:
            raise Failure("La source a %d couches : « layer_name » ne nomme qu'une couche, précisez « layer » parmi %s." % (len(chosen), archive.listing([l["name"] for l in chosen])))
        append_to = params.env("GEO_APPEND_TO")
        base = None
        if append_to is not None:
            # Une couche de plus dans un fichier d'une étape précédente (GeoPackage) : il est copié, complété, et rendu
            # sous son nom (ou « output »). Le fichier de l'étape précédente, lui, ne change pas.
            if fmt_name != "gpkg":
                raise Failure("« append_to » ajoute une couche à un GeoPackage : choisissez format gpkg (reçu : %s)." % fmt_name)
            base = params.input_path(append_to)
            errors.alias(base, os.path.relpath(base, os.path.realpath(os.environ.get("POAD_FILES_IN") or "/files/in")))
            if not base.lower().endswith(".gpkg"):
                raise Failure("« append_to » doit nommer un GeoPackage (.gpkg) d'une étape précédente (reçu : %s)." % params.short(append_to))
            fallback = os.path.basename(base)[: -len(".gpkg")]
        else:
            fallback = src["label"].split("/")[-1].split(".")[0] if not src["layer"] else src["layer"].split(".")[-1]
        name, path, deposit = destination_file(ctx, fmt_name, fmt["ext"], fallback)
        argv += ["-f", fmt["driver"]]
        if base is not None:
            existing = [l["name"] for l in parse_json(ctx.run(["ogrinfo", "-json", "-so", "-nocount", "-noextent", "-ro", "-if", "GPKG", base], capture=True, quiet=True), "ogrinfo").get("layers") or []]
            target = layer_name or (chosen[0]["name"] if len(chosen) == 1 else None)
            layer_mode = params.choice("layer_mode", "GEO_LAYER_MODE", params.MODES, "create")
            clash = [n for n in ([target] if target else [l["name"] for l in chosen]) if n in existing]
            if clash and layer_mode == "create":
                raise Failure("Le fichier %s a déjà la couche « %s » : donnez un autre « layer_name », ou layer_mode overwrite (la remplacer) ou append (ajouter les objets). Couches du fichier : %s." % (os.path.basename(base), params.short(clash[0]), archive.listing(existing)))
            shutil.copyfile(base, path)
            argv += ["-update"] + (["-overwrite"] if layer_mode == "overwrite" else ["-append"] if layer_mode == "append" else [])
            info("ajout à %s (couches : %s)" % (os.path.basename(base), archive.listing(existing)))
        for lco in fmt["lco"]:
            argv += ["-lco", lco]
        if layer_name is not None:
            argv += ["-nln", layer_name]
        argv += if_args(src["drivers"]) + options + [path, src["gdal"]]
        if src["layer"]:
            argv.append(src["layer"])
        info("destination : fichier %s (%s%s)" % (name, fmt["driver"], ", couche %s" % layer_name if layer_name else ""))
        ctx.run(argv, with_pg=src["pg"])
        if not os.path.exists(path):
            raise Failure("ogr2ogr n'a produit aucun fichier (source vide après filtre ?).", "no_layer")
        read_back = path if not name.lower().endswith(".zip") else "/vsizip/" + path
        doc = parse_json(ctx.run(["ogrinfo", "-json", "-so", "-al", "-ro", "-if", fmt["driver"], read_back], capture=True, quiet=True), "ogrinfo")
        result = summary.vector(doc)
        size = deliver(ctx, path, name, deposit)
        features = sum((l.get("features") or 0) for l in result["layers"])
        info("%d objets écrits dans %s" % (features, name))
        destination = {"kind": "file", "file": name, "format": fmt_name, "driver": fmt["driver"], "size": size}
    first = result["layers"][0] if result["layers"] else {}
    return {
        "operation": "convert",
        "source": {"label": src["label"], "layer": src["layer"], "layers": [l["name"] for l in chosen][:200]},
        "destination": destination,
        "file": destination.get("file"),
        "table": "%s.%s" % (destination["schema"], destination["table"]) if destination["kind"] == "table" else None,
        "features": features,
        "epsg": first.get("epsg"),
        "extent": first.get("extent"),
        "layers": result["layers"],
        "options": {k: v for k, v in used.items() if v is not None},
    }


def check_postgis(ctx):
    raw = ctx.run(["ogrinfo", "-json", "-ro", "-q", "PG:", "-sql", "select extversion from pg_extension where extname = 'postgis'", "-features"], with_pg=True, capture=True, quiet=True)
    try:
        doc = json.loads(raw.decode("utf-8", "replace") or "{}")
        feats = ((doc.get("layers") or [{}])[0] or {}).get("features") or []
    except (ValueError, AttributeError, IndexError):
        feats = []
    if not feats:
        raise Failure("PostGIS n'est pas installé dans la base du projet : ajoutez une migration « create extension if not exists postgis; ».")
    info("PostGIS %s dans la base du projet" % (feats[0].get("properties") or {}).get("extversion"))


def op_raster(ctx):
    src = open_source(ctx, "raster")
    if src["layer"] is not None:
        warn("« layer » ignoré pour un raster")
    fmt_name = params.choice("raster_format", "GEO_RASTER_FORMAT", tuple(params.RASTER_FORMATS), "cog")
    fmt = params.RASTER_FORMATS[fmt_name]
    compression = params.choice("compression", "GEO_COMPRESSION", params.COMPRESSIONS, "deflate").upper()
    s_srs = params.srs("s_srs", "GEO_S_SRS")
    t_srs = params.srs("t_srs", "GEO_T_SRS")
    box = params.bbox("bbox", "GEO_BBOX")
    box_srs = params.srs("bbox_srs", "GEO_BBOX_SRS")
    if box_srs and box is None:
        raise Failure("« bbox_srs » ne sert qu'avec « bbox ».")
    res = params.resolution("resolution", "GEO_RESOLUTION")
    resampling = params.choice("resampling", "GEO_RESAMPLING", params.RESAMPLINGS, "near")
    fallback = src["label"].split("/")[-1].split(".")[0]
    name, path, deposit = destination_file(ctx, fmt_name, fmt["ext"], fallback)
    source = src["gdal"]
    drivers = src["drivers"]
    if t_srs or s_srs or box or res:
        warped = os.path.join(ctx.work, "tmp", "reprojete.tif")
        errors.alias(warped, "le raster reprojeté (fichier intermédiaire)")
        argv = ["gdalwarp", "-overwrite", "-of", "GTiff", "-co", "TILED=YES", "-co", "BIGTIFF=IF_SAFER", "-wm", "256", "-r", resampling] + if_args(drivers)
        if s_srs:
            argv += ["-s_srs", s_srs]
        if t_srs:
            argv += ["-t_srs", t_srs]
        if box:
            argv += ["-te"] + [repr(x) for x in box]
            if box_srs:
                argv += ["-te_srs", box_srs]
        if res:
            argv += ["-tr", repr(res[0]), repr(res[1])]
        argv += [source, warped]
        ctx.run(argv)
        source, drivers = warped, ("GTiff",)
    argv = ["gdal_translate", "-of", fmt["driver"], "-co", "COMPRESS=" + compression, "-co", "BIGTIFF=IF_SAFER"] + if_args(drivers)
    if fmt_name == "gtiff":
        argv += ["-co", "TILED=YES"]
    else:
        argv += ["-co", "OVERVIEW_RESAMPLING=" + ("NEAREST" if resampling == "near" else resampling.upper())]
    argv += [source, path]
    info("destination : fichier %s (%s, %s)" % (name, fmt["driver"], compression))
    ctx.run(argv)
    doc = parse_json(ctx.run(["gdalinfo", "-json", "-if", "GTiff", path], capture=True, quiet=True), "gdalinfo")
    result = summary.raster(doc)
    size = deliver(ctx, path, name, deposit)
    info("raster %dx%d, %d bande(s), SRS %s" % (result["width"] or 0, result["height"] or 0, result["band_count"], (result["srs"] or {}).get("authority")))
    return {
        "operation": "raster",
        "source": {"label": src["label"]},
        "destination": {"kind": "file", "file": name, "format": fmt_name, "driver": fmt["driver"], "size": size},
        "file": name,
        "raster": result,
        "epsg": result["epsg"],
        "extent": result["extent"],
        "options": {k: v for k, v in {"s_srs": s_srs, "t_srs": t_srs, "bbox": box, "resolution": res, "resampling": resampling, "compression": compression}.items() if v is not None},
    }


def op_info(ctx):
    kind = params.choice("info_kind", "GEO_INFO_KIND", params.INFO_KINDS, "auto")
    if kind == "raster":
        return raster_info(ctx, open_source(ctx, "raster"))
    src = open_source(ctx, "vector")
    argv = ["ogrinfo", "-json", "-so", "-ro"] + if_args(src["drivers"]) + [src["gdal"]]
    argv += [src["layer"]] if src["layer"] else ["-al"]
    try:
        raw = ctx.run(argv, with_pg=src["pg"], capture=True)
        result = summary.vector(parse_json(raw, "ogrinfo"))
    except Failure as failure:
        if kind == "vector" or src["pg"] or not ("not recognized" in str(failure) or "Unable to open" in str(failure) or "unable to open" in str(failure)):
            raise
        result = None
    if result is None or (result["layer_count"] == 0 and kind == "auto" and not src["pg"]):
        info("pas de couche vecteur : lecture en raster")
        src["drivers"] = params.RASTER_INPUT_DRIVERS
        return raster_info(ctx, src)
    info("%s : %d couche(s), %s objets" % (result["driver"], result["layer_count"], sum((l.get("features") or 0) for l in result["layers"])))
    first = result["layers"][0] if result["layers"] else {}
    return {"operation": "info", "source": {"label": src["label"], "layer": src["layer"]}, "info": result, "kind": "vector",
            "features": sum((l.get("features") or 0) for l in result["layers"]), "epsg": first.get("epsg"), "extent": first.get("extent")}


def raster_info(ctx, src):
    raw = ctx.run(["gdalinfo", "-json"] + if_args(params.RASTER_INPUT_DRIVERS) + [src["gdal"]], capture=True)
    result = summary.raster(parse_json(raw, "gdalinfo"))
    info("%s : %sx%s, %d bande(s)" % (result["driver"], result["width"], result["height"], result["band_count"]))
    return {"operation": "info", "source": {"label": src["label"]}, "info": result, "kind": "raster", "epsg": result["epsg"], "extent": result["extent"]}


OPERATIONS = {"convert": op_convert, "raster": op_raster, "info": op_info}


def precheck(operation):
    """Tous les paramètres de l'opération validés AVANT de télécharger ou de lire quoi que ce soit : une erreur de
    saisie se dit tout de suite. Chaque opération les relit ensuite (mêmes fonctions, même résultat)."""
    layer = params.env("GEO_LAYER")
    if layer is not None:
        params.plain_name("layer", layer)
    if params.env("GEO_INPUT") is not None:
        params.input_path(params.env("GEO_INPUT"))
    if params.env("GEO_OBJECT") is not None:
        guard.object_path(params.env("GEO_OBJECT"))
    if params.env("GEO_SOURCE_TABLE") is not None and operation != "raster":
        params.table("source_table", "GEO_SOURCE_TABLE")
    if operation in ("convert", "raster"):
        params.srs("s_srs", "GEO_S_SRS")
        params.srs("t_srs", "GEO_T_SRS")
        params.bbox("bbox", "GEO_BBOX")
        params.srs("bbox_srs", "GEO_BBOX_SRS")
    if operation == "convert":
        params.where("where", "GEO_WHERE")
        params.column_list("select", "GEO_SELECT")
        params.choice("geometry_type", "GEO_GEOMETRY_TYPE", params.GEOMETRY_TYPES, "auto")
        params.choice("encoding", "GEO_ENCODING", params.ENCODINGS, "auto")
        params.boolean("make_valid", "GEO_MAKE_VALID")
        params.boolean("explode_collections", "GEO_EXPLODE_COLLECTIONS")
        if params.choice("destination", "GEO_DESTINATION", ("file", "table"), "file") == "table":
            params.table("table", "GEO_TABLE", required=True)
            params.choice("mode", "GEO_MODE", params.MODES, "create")
            require_pg("Une destination « table »")
            for key, var in (("layer_name", "GEO_LAYER_NAME"), ("append_to", "GEO_APPEND_TO"), ("layer_mode", "GEO_LAYER_MODE")):
                # layer_mode = create : ancienne valeur par défaut de la fiche (jusqu'à 1.2.1), posée par l'engine
                # même quand le paramètre ne s'affiche pas (destination table) ; sans effet, donc acceptée
                if key == "layer_mode" and (params.env(var) or "").strip() == "create":
                    continue
                if params.env(var) is not None:
                    raise Failure("« %s » ne sert qu'avec une destination fichier (vers une table, la couche est « table »)." % key)
        else:
            fmt = params.env("GEO_FORMAT")
            if fmt is not None and fmt.strip() in params.MISSING_FORMATS:
                raise Failure(params.MISSING_FORMATS[fmt.strip()])
            fmt = params.choice("format", "GEO_FORMAT", tuple(params.VECTOR_FORMATS))
            params.output_name("output", params.env("GEO_OUTPUT"), params.VECTOR_FORMATS[fmt]["ext"], "x")
            if params.env("GEO_LAYER_NAME") is not None:
                params.plain_name("layer_name", params.env("GEO_LAYER_NAME"), 63)
            if params.env("GEO_APPEND_TO") is not None:
                if fmt != "gpkg":
                    raise Failure("« append_to » ajoute une couche à un GeoPackage : choisissez format gpkg (reçu : %s)." % fmt)
                params.input_path(params.env("GEO_APPEND_TO"))
                params.choice("layer_mode", "GEO_LAYER_MODE", params.MODES, "create")
    if operation == "raster":
        fmt = params.choice("raster_format", "GEO_RASTER_FORMAT", tuple(params.RASTER_FORMATS), "cog")
        params.output_name("output", params.env("GEO_OUTPUT"), params.RASTER_FORMATS[fmt]["ext"], "x")
        params.choice("compression", "GEO_COMPRESSION", params.COMPRESSIONS, "deflate")
        params.resolution("resolution", "GEO_RESOLUTION")
        params.choice("resampling", "GEO_RESAMPLING", params.RESAMPLINGS, "near")
    if operation == "info":
        params.choice("info_kind", "GEO_INFO_KIND", params.INFO_KINDS, "auto")


def fail(failure):
    """Rend un échec : à l'utilisateur, un message lisible et un code stable (ligne d'erreur warn et résultat) ; au
    développeur, le message brut de GDAL sur une ligne debug (chemins internes, sans query string ni secret)."""
    if isinstance(failure, GdalFailure):
        code, message = errors.explain(str(failure))
    else:
        code, message = errors.own(str(failure), failure.code)
    if failure.detail:
        debug("gdal brut (code=%s) : %s" % (code, errors.detail(failure.detail)))
    report_failure(message, code)


def main():
    ctx = None
    failed = True
    try:
        ctx = Context()
        precheck(ctx.operation)
        info("gdal : opération %s (max %d s, %s en entrée au plus)" % (ctx.operation, ctx.max_seconds, guard.human(ctx.max_bytes)))
        result = OPERATIONS[ctx.operation](ctx)
        result["warnings"] = ctx.messages.summary()
        if ctx.messages.dropped:
            warn("%d autres lignes de GDAL non relayées (%d avertissements en tout)" % (ctx.messages.dropped, ctx.messages.warnings))
        result["duration_s"] = round(time.monotonic() - ctx.started, 2)
        send_output(result)
        failed = False
        info("terminé en %.1f s" % result["duration_s"])
        return 0
    except Failure as failure:
        fail(failure)
        return 1
    except SendError as error:
        warn("poad-step: " + str(error))
        return 1
    except MemoryError:
        report_failure("Mémoire insuffisante : augmentez la mémoire de l'étape ou réduisez la source.")
        return 1
    except Exception as error:  # noqa: BLE001 — tout échec doit être rendu à poad, sans trace qui pourrait porter un secret
        warn("erreur interne : %s: %s" % (type(error).__name__, error))
        report_failure("Erreur interne du connecteur gdal : %s." % type(error).__name__)
        return 1
    finally:
        if ctx is not None:
            ctx.cleanup(failed)


if __name__ == "__main__":
    sys.exit(main())
