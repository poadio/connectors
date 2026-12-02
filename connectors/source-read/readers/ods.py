# Lecteur ODS (classeur OpenDocument : LibreOffice, Collabora…) : une ligne par ligne de la feuille choisie.
#
# Archive zip (zipsafe) ; content.xml lu en flux (xmlpull : DOCTYPE et entités refusés), ligne à ligne.
#
# Valeurs : nombre (float, percentage, currency : office:value, entier s'il est entier) ; date (office:date-value,
# « AAAA-MM-JJ » ou « AAAA-MM-JJTHH:MM:SS ») ; heure (office:time-value PT10H30M00S → « 10:30:00 ») ; booléen ;
# texte (paragraphes joints par un saut de ligne, espaces text:s, tabulations) ; formule : la valeur calculée,
# gardée par le tableur dans la cellule. Lignes et cellules répétées (number-rows-repeated…) dépliées, sauf les
# répétitions vides (un tableur en écrit des millions en fin de feuille). Cellules fusionnées (covered-table-cell) :
# la valeur de la cellule fusionnée, répétée dans la zone.

import re

from . import sheet as sheets
from .base import Failure
from .xmlpull import XmlPull, local
from .zipsafe import open_zip

OPTIONS = sheets.OPTIONS
MAX_REPEATED_ROWS = 1_000_000
_DURATION_RE = re.compile(r"-?P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?")
_TABLE_NAME_RE = re.compile(rb'<table:table\s[^>]*?table:name="([^"]*)"')


def parse_options(raw):
    return sheets.parse_options(raw, "ods")


def _attrs(raw):
    return {local(k): v for k, v in raw.items()}


def _number(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return int(value) if value.is_integer() and abs(value) < 2**53 else value


def _time(text):
    match = _DURATION_RE.fullmatch((text or "").strip())
    if not match:
        return text
    days, hours, minutes, seconds = match.groups()
    total = int(days or 0) * 24 + int(hours or 0)
    secs = float(seconds or 0)
    out = "%02d:%02d:%02d" % (total, int(minutes or 0), int(secs))
    return out


def _unescape_attr(name):
    return name.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'")


def _table_names(archive):
    names = []
    handle = archive.open("content.xml")
    tail = b""
    try:
        while True:
            chunk = handle.read(1 << 20)
            if not chunk:
                break
            data = tail + chunk
            last = data.rfind(b"<")
            scan, tail = (data[:last], data[last:]) if last > 0 and len(data) - last < 4096 else (data, b"")
            for m in _TABLE_NAME_RE.finditer(scan):
                names.append(_unescape_attr(m.group(1).decode("utf-8", "replace")))
    finally:
        handle.close()
    return names


def read(src, options, ctx):
    archive, cleanup = open_zip(src, ctx, "ODS")
    try:
        if not archive.find("content.xml"):
            if archive.find("xl/workbook.xml"):
                raise Failure("Ce classeur est au format Excel (.xlsx) : déclarez format: xlsx.")
            raise Failure("ODS illisible : pas de content.xml dans l'archive.")
        mimetype = archive.read_small("mimetype", 200).decode("ascii", "replace").strip() if archive.find("mimetype") else ""
        if mimetype and "spreadsheet" not in mimetype:
            raise Failure("ODS : ce document OpenDocument n'est pas un classeur (%s)." % mimetype[:80])
        names = _table_names(archive)
        ctx.details["sheets"] = names
        index = sheets.pick_sheet(names, [True] * len(names), options.get("sheet"), "ods")
        ctx.details["sheet"] = names[index]
        rows = sheets.Rows(options.get("header"), ctx)
        for row_number, cells in _rows(archive, index, ctx):
            for record in rows.feed(row_number, cells):
                yield row_number, record
            if ctx.late():
                break
        for record in rows.finish():
            yield 0, record
    finally:
        cleanup()


def _rows(archive, wanted, ctx):
    handle = archive.open("content.xml")
    try:
        table = -1
        inside = False
        depth_table = 0
        row_number = 0
        cells = None
        row_repeat = 1
        col = 0
        cell = None  # { value, repeat, covered, span_cols, span_rows, text, paragraphs }
        text_depth = 0  # dans un text:p (texte gardé)
        skip_depth = 0  # dans une annotation (texte ignoré)
        vertical = {}  # colonne → [valeur, lignes restantes] (fusion sur plusieurs lignes)
        horizontal = None  # (dernière colonne couverte, valeur) : fusion sur plusieurs colonnes, ligne en cours
        for event in XmlPull(handle, "ODS").events():
            kind = event[0]
            if kind == "start":
                name = local(event[1])
                if name == "table" and not inside:
                    table += 1
                    if table == wanted:
                        inside = True
                        depth_table = 0
                    continue
                if not inside:
                    continue
                if name == "table" :
                    depth_table += 1  # table imbriquée (rare) : ignorée
                    continue
                if depth_table:
                    continue
                attrs = _attrs(event[2])
                if name == "table-row":
                    cells = []
                    col = 0
                    horizontal = None
                    try:
                        row_repeat = max(1, int(attrs.get("number-rows-repeated", "1")))
                    except ValueError:
                        row_repeat = 1
                elif name in ("table-cell", "covered-table-cell") and cells is not None:
                    try:
                        repeat = max(1, int(attrs.get("number-columns-repeated", "1")))
                    except ValueError:
                        repeat = 1
                    cell = {"attrs": attrs, "repeat": repeat, "covered": name == "covered-table-cell", "text": [], "paragraphs": 0}
                elif cell is not None:
                    if name == "annotation":
                        skip_depth += 1
                    elif skip_depth:
                        pass
                    elif name in ("p", "h"):
                        if cell["paragraphs"]:
                            cell["text"].append("\n")
                        cell["paragraphs"] += 1
                        text_depth += 1
                    elif name == "s" and text_depth:
                        try:
                            cell["text"].append(" " * min(1000, int(attrs.get("c", "1"))))
                        except ValueError:
                            cell["text"].append(" ")
                    elif name == "tab" and text_depth:
                        cell["text"].append("\t")
                    elif name == "line-break" and text_depth:
                        cell["text"].append("\n")
            elif kind == "text":
                if cell is not None and text_depth and not skip_depth:
                    cell["text"].append(event[1])
            else:
                name = local(event[1])
                if not inside:
                    continue
                if name == "table":
                    if depth_table:
                        depth_table -= 1
                        continue
                    return
                if depth_table:
                    continue
                if name == "annotation" and skip_depth:
                    skip_depth -= 1
                elif name in ("p", "h") and text_depth:
                    text_depth -= 1
                elif name in ("table-cell", "covered-table-cell") and cell is not None and cells is not None:
                    value = None if cell["covered"] else _cell_value(cell)
                    attrs = cell["attrs"]
                    width = cell["repeat"]
                    for offset in range(width):
                        position = col + offset
                        if position >= sheets.MAX_COLUMNS:
                            break
                        current = value
                        if cell["covered"] or current is None:
                            if horizontal and position <= horizontal[0]:
                                current = horizontal[1]
                            elif position in vertical:
                                current = vertical[position][0]
                        if current is not None:
                            while len(cells) < position:
                                cells.append(None)
                            cells.append(current) if len(cells) == position else cells.__setitem__(position, current)
                        if value is None and not cell["covered"] and current is None and width > 1:
                            # cellules vides répétées : rien à écrire, on saute d'un coup
                            break
                    if not cell["covered"] and value is not None:
                        try:
                            span_cols = int(attrs.get("number-columns-spanned", "1"))
                            span_rows = int(attrs.get("number-rows-spanned", "1"))
                        except ValueError:
                            span_cols = span_rows = 1
                        if span_cols > 1:
                            horizontal = (col + span_cols - 1, value)
                        if span_rows > 1:
                            for c in range(col, min(col + span_cols, sheets.MAX_COLUMNS)):
                                vertical[c] = [value, span_rows]  # la ligne en cours compte (décrémentée à la fin)
                    col += width
                    cell = None
                elif name == "table-row" and cells is not None:
                    row_number += 1
                    first = row_number
                    row_number += row_repeat - 1
                    for c in list(vertical):
                        vertical[c][1] -= row_repeat
                        if vertical[c][1] <= 0:
                            del vertical[c]
                    if any(v is not None and v != "" for v in cells):
                        for n in range(min(row_repeat, MAX_REPEATED_ROWS)):
                            yield first + n, list(cells)
                        if ctx.late():
                            return
                    cells = None
    finally:
        handle.close()


def _cell_value(cell):
    attrs = cell["attrs"]
    kind = attrs.get("value-type")
    if kind in ("float", "percentage", "currency"):
        value = _number(attrs.get("value"))
        if value is not None:
            return value
    elif kind == "date":
        text = attrs.get("date-value", "").strip()
        if text:
            return text.split(".")[0] if "T" in text else text
    elif kind == "time":
        text = attrs.get("time-value")
        if text:
            return _time(text)
    elif kind == "boolean":
        text = attrs.get("boolean-value", "").strip().lower()
        if text in ("true", "false"):
            return text == "true"
    text = "".join(cell["text"])
    return text if text != "" else None
