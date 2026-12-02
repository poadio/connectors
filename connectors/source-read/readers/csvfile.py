# Lecteur CSV, en flux (ligne à ligne). Séparateur deviné sur le début du fichier s'il n'est pas donné ; colonnes
# désignées par leur nom d'en-tête ou leur position « #N ». Rend des listes (une par ligne) : run.py prend chaque
# colonne à sa position (column.csv_index), fixée ici d'après l'en-tête.

import csv
import re

from .base import Failure, info, log

CSV_FIELD_LIMIT = 64 << 20  # un champ CSV peut porter une géométrie (WKT…)
HEAD_BYTES = 1 << 16

OPTIONS = ()


def sniff_delimiter(src, encoding):
    """Le séparateur qui découpe les premières lignes en un même nombre de champs (au moins 2) ; « , » sinon."""
    sample = src.head_text(encoding)
    lines = sample.splitlines()
    if len(src.head) == HEAD_BYTES and len(lines) > 1:
        lines = lines[:-1]  # dernière ligne peut-être coupée
    lines = [line for line in lines[:50] if line.strip()]
    best, best_fields = ",", 1
    for delimiter in (",", ";", "\t", "|"):
        try:
            counts = {len(record) for record in csv.reader(lines, delimiter=delimiter)}
        except csv.Error:
            continue
        if len(counts) == 1:
            fields = counts.pop()
            if fields > best_fields:
                best, best_fields = delimiter, fields
    return best


# Position d'une colonne CSV : « #1 » pour la première. Sert quand l'en-tête est vide ou en double (fichier exporté
# par pandas avec son index : première colonne sans nom ; deux colonnes « Prime Video »).
_POSITION_RE = re.compile(r"#([1-9][0-9]*)")
# Ce qu'écrivait l'assistant de la console avant meta 1.43.0 pour une colonne d'en-tête vide (« colonne_1 ») : relu
# comme sa position, seulement si l'en-tête à cette position est vide et qu'aucune colonne ne porte ce nom.
_LEGACY_EMPTY_RE = re.compile(r"colonne_([1-9][0-9]*)")


def csv_position(source):
    """« #3 » → 3 (position à partir de 1) ; None si source n'est pas une position."""
    if not isinstance(source, str):
        return None
    match = _POSITION_RE.fullmatch(source.strip())
    return int(match.group(1)) if match else None


def csv_column_index(source, header):
    """Index (à partir de 0) de la colonne « from » dans l'en-tête, ou None. Ordre : position « #N » (toujours une
    position, même si une colonne s'appelle « #N »), nom exact, nom sans espaces autour (première occurrence),
    numéro « 0 », « 1 »… (0 = première), puis l'ancien « colonne_N » d'une colonne d'en-tête vide."""
    if isinstance(source, int) and not isinstance(source, bool):
        return source
    position = csv_position(source)
    if position is not None:
        return position - 1 if position <= len(header) else None
    for index, name in enumerate(header):
        if name == source:
            return index
    wanted = source.strip()
    for index, name in enumerate(header):
        if name.strip() == wanted:
            return index
    if re.fullmatch(r"\d+", wanted):
        return int(wanted)
    legacy = _LEGACY_EMPTY_RE.fullmatch(wanted)
    if legacy:
        index = int(legacy.group(1)) - 1
        if index < len(header) and not header[index].strip():
            return index
    return None


def read_csv(src, options, columns):
    encoding = options["encoding"]
    if encoding.lower().replace("_", "-") in ("utf-8", "utf8"):
        encoding = "utf-8-sig"  # BOM éventuel retiré
    delimiter = options["delimiter"]
    if delimiter is None:
        delimiter = sniff_delimiter(src, encoding)
        if delimiter != ",":
            info("séparateur CSV détecté : %s" % ("tabulation" if delimiter == "\t" else "« %s »" % delimiter))
    csv.field_size_limit(CSV_FIELD_LIMIT)
    handle = src.text(encoding)
    reader = csv.reader(handle, delimiter=delimiter, quotechar=options["quote"], strict=False)
    if options["header"]:
        header = None
        for record in reader:
            if record:
                header = record
                break
        if header is None:
            return
        for column in columns:
            column.csv_index = csv_column_index(column.source, header)
            if column.csv_index is None:
                shown = ", ".join("« %s »" % h for h in header[:30])
                position = csv_position(column.source)
                if position is not None:
                    raise Failure("Colonne CSV introuvable : « %s » (pour « %s ») : l'en-tête n'a que %d colonne(s)." % (column.source, column.name, len(header)))
                raise Failure(
                    "Colonne CSV introuvable : « %s » (pour « %s »). En-tête : %s. Une colonne sans nom ou en double se désigne par sa position : \"#1\" pour la première."
                    % (column.source, column.name, shown)
                )
            if isinstance(column.source, str) and _LEGACY_EMPTY_RE.fullmatch(column.source.strip()) and column.source.strip() not in {h.strip() for h in header}:
                log("colonne « %s » : « %s » lu comme la colonne n° %d, à l'en-tête vide ; écrivez from: \"#%d\"" % (column.name, column.source, column.csv_index + 1, column.csv_index + 1))
    else:
        for column in columns:
            source = column.source
            position = csv_position(source)
            if position is not None:
                column.csv_index = position - 1
            elif isinstance(source, int) or re.fullmatch(r"\d+", str(source).strip()):
                column.csv_index = int(source)
            else:
                raise Failure("La colonne « %s » : sans en-tête (csv.header false), « from » est une position : \"#1\" pour la première (ou un numéro, 0 pour la première)." % column.name)
    number = 0
    for record in reader:
        if record:
            number += 1
            yield number, record


def read_records(src, options):
    """Échantillon : les lignes en dict { en-tête: valeur } (en-tête vide ou en double : « #N »)."""
    encoding = options["encoding"]
    if encoding.lower().replace("_", "-") in ("utf-8", "utf8"):
        encoding = "utf-8-sig"
    delimiter = options["delimiter"] or sniff_delimiter(src, encoding)
    csv.field_size_limit(CSV_FIELD_LIMIT)
    reader = csv.reader(src.text(encoding), delimiter=delimiter, quotechar=options["quote"], strict=False)
    header = None
    number = 0
    for record in reader:
        if not record:
            continue
        if header is None:
            if options["header"]:
                seen = set()
                header = []
                for index, name in enumerate(record):
                    name = name.strip()
                    if not name or name in seen:
                        name = "#%d" % (index + 1)
                    seen.add(name)
                    header.append(name)
                continue
            header = []
        number += 1
        yield number, {(header[i] if i < len(header) else "#%d" % (i + 1)): (v if v != "" else None) for i, v in enumerate(record)}


def read(src, options, ctx):
    """Contrat commun : options = { csv: options CSV, columns: colonnes déclarées }."""
    if ctx.sample:
        ctx.details["csv"] = {"delimiter": options["csv"]["delimiter"] or sniff_delimiter(src, "utf-8-sig" if options["csv"]["encoding"].lower().replace("_", "-") in ("utf-8", "utf8") else options["csv"]["encoding"])}
        yield from read_records(src, options["csv"])
    else:
        yield from read_csv(src, options["csv"], options["columns"])
