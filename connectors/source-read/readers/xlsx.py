# Lecteur XLSX (classeur Excel, Office Open XML) : une ligne par ligne de la feuille choisie.
#
# Le classeur est une archive zip (zipsafe : archives piégées refusées) ; chaque partie XML est lue en flux par
# xmlpull (DOCTYPE et entités refusés). La feuille est lue ligne à ligne : la mémoire tient en une ligne, plus la
# table des chaînes partagées (sharedStrings.xml, 2 millions de chaînes et 256 Mio au plus).
#
# Valeurs :
#   - nombre : entier s'il est entier, sinon décimal ;
#   - date : d'après le format de nombre de la cellule (styles.xml : formats intégrés 14 à 22, 45 à 47… et formats
#     personnalisés qui ont j/m/a ou h/s), système de dates 1900 (avec le faux 29 février 1900 d'Excel) ou 1904 ;
#     « AAAA-MM-JJ » pour un jour, « AAAA-MM-JJTHH:MM:SS » avec l'heure, « HH:MM:SS » pour une heure seule ;
#   - formule : la valeur calculée gardée par le classeur (<v>) ; sans valeur calculée, null (et un problème) ;
#   - texte : chaîne partagée, chaîne en ligne ou résultat texte d'une formule ; booléen ; erreur (#DIV/0!…) : null.
# Pas de .xls (ancien format binaire) : enregistrez-le en .xlsx.

import datetime
import posixpath
import re

from . import sheet as sheets
from .base import Failure
from .xmlpull import XmlPull, local
from .zipsafe import open_zip

OPTIONS = sheets.OPTIONS
MAX_SHARED_STRINGS = 2_000_000
MAX_SHARED_CHARS = 256 << 20
MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

# Formats intégrés qui sont des dates ou des heures (ECMA-376, 18.8.30 ; 27 à 36 et 50 à 58 : variantes asiatiques)
BUILTIN_DATE = {14: "date", 15: "date", 16: "date", 17: "date", 18: "time", 19: "time", 20: "time", 21: "time", 22: "datetime", 45: "time", 46: "time", 47: "time"}
BUILTIN_DATE.update({n: "date" for n in list(range(27, 37)) + list(range(50, 59))})


def parse_options(raw):
    return sheets.parse_options(raw, "xlsx")


def format_kind(code):
    """« dd/mm/yyyy » → date ; « hh:mm » → time ; « dd/mm/yyyy hh:mm » → datetime ; sinon None."""
    text = re.sub(r'"[^"]*"', "", code)  # textes entre guillemets
    text = re.sub(r"\\.", "", text)  # caractères échappés
    text = re.sub(r"\[(?:h+|m+|s+)\]", "h", text, flags=re.I)  # durées [h]:mm
    text = re.sub(r"\[[^\]]*\]", "", text)  # couleurs, conditions, langue
    text = text.split(";")[0].lower()
    if "general" in text or not text:
        return None
    has_date = bool(re.search(r"[dy]", text)) or ("m" in text and not re.search(r"[hs]", text))
    has_time = bool(re.search(r"[hs]", text))
    if has_date and has_time:
        return "datetime"
    if has_date:
        return "date"
    if has_time:
        return "time"
    return None


def serial_value(serial, kind, date1904):
    """Numéro de série Excel → texte ISO. None si hors des dates possibles."""
    if serial < 0 or serial > 2958465:  # au-delà du 31/12/9999
        return None
    days = int(serial)
    seconds = round((serial - days) * 86400)
    if seconds >= 86400:
        days += 1
        seconds -= 86400
    clock = datetime.time(seconds // 3600, (seconds % 3600) // 60, seconds % 60)
    if kind == "time" and serial < 1:
        return clock.isoformat()
    if date1904:
        day = datetime.date(1904, 1, 1) + datetime.timedelta(days=days)
    elif days == 60:
        return None  # 29/02/1900 : n'existe pas (héritage de Lotus 1-2-3)
    elif days < 60:
        if days == 0:
            return clock.isoformat()
        day = datetime.date(1899, 12, 31) + datetime.timedelta(days=days)
    else:
        day = datetime.date(1899, 12, 30) + datetime.timedelta(days=days)
    if kind == "date" and seconds == 0:
        return day.isoformat()
    return datetime.datetime.combine(day, clock).isoformat()


def _number(text):
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    if value.is_integer() and abs(value) < 2**53:
        return int(value)
    return value


def _rels(archive, part):
    """Relations d'une partie : { id: chemin dans l'archive }."""
    folder, name = posixpath.split(part)
    rels_path = posixpath.join(folder, "_rels", name + ".rels")
    if not archive.find(rels_path):
        return {}
    out = {}
    handle = archive.open(rels_path)
    try:
        for event in XmlPull(handle, "XLSX").events():
            if event[0] == "start" and local(event[1]) == "Relationship":
                attrs = event[2]
                target = attrs.get("Target", "")
                if attrs.get("TargetMode") == "External":
                    continue
                path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
                out[attrs.get("Id", "")] = path
    finally:
        handle.close()
    return out


def _workbook(archive):
    main = None
    if archive.find("_rels/.rels"):
        handle = archive.open("_rels/.rels")
        try:
            for event in XmlPull(handle, "XLSX").events():
                if event[0] == "start" and local(event[1]) == "Relationship" and event[2].get("Type", "").endswith("/officeDocument"):
                    main = event[2].get("Target", "").lstrip("/")
        finally:
            handle.close()
    main = main or "xl/workbook.xml"
    if not archive.find(main):
        if archive.find("content.xml"):
            raise Failure("Ce classeur est au format OpenDocument (.ods) : déclarez format: ods.")
        raise Failure("XLSX illisible : pas de classeur (xl/workbook.xml) dans l'archive.")
    rels = _rels(archive, main)
    sheets_ = []
    date1904 = False
    handle = archive.open(main)
    try:
        for event in XmlPull(handle, "XLSX").events():
            if event[0] != "start":
                continue
            name = local(event[1])
            if name == "sheet":
                attrs = event[2]
                rid = attrs.get(REL_NS + " id") or next((v for k, v in attrs.items() if local(k) == "id" and k != "sheetId"), "")
                sheets_.append({"name": attrs.get("name", ""), "path": rels.get(rid), "visible": attrs.get("state", "visible") == "visible"})
            elif name == "workbookPr":
                date1904 = event[2].get("date1904", "0").lower() in ("1", "true")
    finally:
        handle.close()
    return main, rels, sheets_, date1904


def _styles(archive, rels):
    """Pour chaque style de cellule (index de cellXfs) : date, time, datetime ou None."""
    path = next((p for p in rels.values() if p.endswith("styles.xml")), None)
    if not path or not archive.find(path):
        return []
    custom = {}
    kinds = []
    in_xfs = False
    handle = archive.open(path)
    try:
        for event in XmlPull(handle, "XLSX").events():
            if event[0] == "start":
                name = local(event[1])
                if name == "numFmt":
                    try:
                        custom[int(event[2].get("numFmtId", "-1"))] = format_kind(event[2].get("formatCode", ""))
                    except ValueError:
                        pass
                elif name == "cellXfs":
                    in_xfs = True
                elif name == "xf" and in_xfs:
                    try:
                        fmt = int(event[2].get("numFmtId", "0"))
                    except ValueError:
                        fmt = 0
                    kinds.append(custom[fmt] if fmt in custom else BUILTIN_DATE.get(fmt))
            elif event[0] == "end" and local(event[1]) == "cellXfs":
                in_xfs = False
    finally:
        handle.close()
    return kinds


def _shared_strings(archive, rels):
    path = next((p for p in rels.values() if p.endswith("sharedStrings.xml")), None)
    if not path or not archive.find(path):
        return []
    strings = []
    chars = 0
    current = None
    in_text = False
    phonetic = 0
    handle = archive.open(path)
    try:
        for event in XmlPull(handle, "XLSX").events():
            kind = event[0]
            if kind == "start":
                name = local(event[1])
                if name == "si":
                    current = []
                elif name == "rPh":
                    phonetic += 1
                elif name == "t" and current is not None and not phonetic:
                    in_text = True
            elif kind == "text":
                if in_text:
                    current.append(event[1])
            else:
                name = local(event[1])
                if name == "t":
                    in_text = False
                elif name == "rPh":
                    phonetic -= 1
                elif name == "si" and current is not None:
                    text = "".join(current)
                    chars += len(text)
                    strings.append(text)
                    current = None
                    if len(strings) > MAX_SHARED_STRINGS or chars > MAX_SHARED_CHARS:
                        raise Failure("XLSX trop gros : plus de %d chaînes partagées ou %d Mio de texte." % (MAX_SHARED_STRINGS, MAX_SHARED_CHARS >> 20))
    finally:
        handle.close()
    return strings


# Lignes sur 7 chiffres au plus (Excel : 1 048 576) : un nombre démesuré n'est pas converti
_MERGE_RE = re.compile(rb'<(?:\w+:)?mergeCell\s+ref="([A-Za-z]{1,8})(\d{1,7})(?::([A-Za-z]{1,8})(\d{1,7}))?"')


def _merges(archive, path):
    """Zones fusionnées de la feuille (balises <mergeCell>, après les données) : relevées sans analyser le XML."""
    ranges = []
    handle = archive.open(path)
    tail = b""
    try:
        while True:
            chunk = handle.read(1 << 20)
            if not chunk:
                break
            data = tail + chunk
            last = data.rfind(b"<")
            scan, tail = (data[:last], data[last:]) if last > 0 and len(data) - last < 200 else (data, b"")
            for m in _MERGE_RE.finditer(scan):
                c1, r1 = sheets.column_index(m.group(1).decode()), int(m.group(2))
                c2, r2 = (sheets.column_index(m.group(3).decode()), int(m.group(4))) if m.group(3) else (c1, r1)
                ranges.append((min(r1, r2), max(r1, r2), min(c1, c2), max(c1, c2)))
                if len(ranges) > 100000:
                    return ranges
    finally:
        handle.close()
    return ranges


def read(src, options, ctx):
    archive, cleanup = open_zip(src, ctx, "XLSX")
    try:
        _main, rels, book, date1904 = _workbook(archive)
        names = [s["name"] for s in book]
        ctx.details["sheets"] = names
        index = sheets.pick_sheet(names, [s["visible"] for s in book], options.get("sheet"), "xlsx")
        chosen = book[index]
        ctx.details["sheet"] = chosen["name"]
        ctx.details["date1904"] = date1904
        if not chosen["path"] or not archive.find(chosen["path"]):
            raise Failure("XLSX : la feuille « %s » n'est pas une feuille de données (graphique ?) ou est absente de l'archive." % chosen["name"])
        styles = _styles(archive, rels)
        strings = _shared_strings(archive, rels)
        merges = sheets.Merges(_merges(archive, chosen["path"]))
        rows = sheets.Rows(options.get("header"), ctx)
        number = 0
        for row_number, cells in _sheet_rows(archive, chosen["path"], styles, strings, date1904, ctx):
            if merges.ranges:
                cells = merges.apply(row_number, cells, rows.effective_header)
            for record in rows.feed(row_number, cells):
                number += 1
                yield row_number, record
            if ctx.late():
                break
        for record in rows.finish():
            yield 0, record
    finally:
        cleanup()


def _sheet_rows(archive, path, styles, strings, date1904, ctx):
    """(numéro de ligne, [valeurs]) pour chaque ligne de la feuille (lignes absentes : sautées)."""
    handle = archive.open(path)
    try:
        row_number = 0
        cells = None
        col = -1
        cell = None  # { t, s, v, is, f }
        text = None  # où va le texte en cours : "v", "is", "f" ou None
        inline_depth = 0
        for event in XmlPull(handle, "XLSX").events():
            kind = event[0]
            if kind == "start":
                name = local(event[1])
                attrs = event[2]
                if name == "row":
                    r = attrs.get("r")
                    row_number = int(r) if r and r.isdigit() else row_number + 1
                    cells = []
                    col = -1
                elif name == "c" and cells is not None:
                    ref = attrs.get("r")
                    at = sheets.column_index(ref) if ref else -1
                    # Sans référence, ou une référence sans lettre (« 123 ») : la cellule suit la précédente
                    col = at if at >= 0 else col + 1
                    if col >= sheets.MAX_COLUMNS:
                        col = sheets.MAX_COLUMNS - 1
                    cell = {"t": attrs.get("t", "n"), "s": attrs.get("s"), "v": [], "is": [], "f": False}
                elif cell is not None:
                    if name == "v":
                        text = "v"
                    elif name == "f":
                        cell["f"] = True
                    elif name == "is":
                        inline_depth = 1
                    elif name == "t" and inline_depth:
                        text = "is"
                    elif name == "rPh":
                        inline_depth = 0
            elif kind == "text":
                if text and cell is not None:
                    cell[text].append(event[1])
            else:
                name = local(event[1])
                if name in ("v", "t"):
                    text = None
                elif name == "is":
                    inline_depth = 0
                elif name == "c" and cell is not None and cells is not None:
                    value = _cell_value(cell, styles, strings, date1904, ctx, row_number, col)
                    if value is not None:
                        while len(cells) < col:
                            cells.append(None)
                        if len(cells) == col:
                            cells.append(value)
                        else:
                            cells[col] = value
                    cell = None
                elif name == "row" and cells is not None:
                    yield row_number, cells
                    cells = None
                elif name == "sheetData":
                    break
    finally:
        handle.close()


def _cell_value(cell, styles, strings, date1904, ctx, row, col):
    t = cell["t"]
    raw = "".join(cell["v"])
    if t == "inlineStr":
        return "".join(cell["is"]) or None
    if t == "s":
        if not raw:
            return None
        try:
            return strings[int(raw)]
        except (ValueError, IndexError):
            ctx.problems.add(row, "#%d" % (col + 1), raw, "chaîne partagée introuvable")
            return None
    if not raw:
        if cell["f"]:
            ctx.warn_once("xlsx-formula", "XLSX : formule(s) sans valeur calculée (classeur jamais recalculé) : null ; ouvrez-le et enregistrez-le dans un tableur")
            ctx.problems.add(row, "#%d" % (col + 1), "=…", "formule sans valeur calculée")
        return None
    if t == "str":
        return raw
    if t == "b":
        return raw.strip() in ("1", "true")
    if t == "e":
        ctx.problems.add(row, "#%d" % (col + 1), raw, "erreur dans la cellule (%s)" % raw)
        return None
    if t == "d":
        text = raw.strip()
        return text[:-1] if text.endswith("Z") else text
    number = _number(raw)
    if number is None:
        return raw
    style = cell["s"]
    if style is not None and style.isdigit():
        index = int(style)
        kind = styles[index] if index < len(styles) else None
        if kind:
            value = serial_value(float(number), kind, date1904)
            if value is None:
                ctx.problems.add(row, "#%d" % (col + 1), raw, "date impossible")
            return value
    return number
