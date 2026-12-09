# Ce qu'ont en commun les tableurs (XLSX, ODS) : options, en-tête, lignes.
#
# Options (bloc xlsx: ou ods: de la déclaration, paramètre « options » de l'étape) :
#   sheet   nom de la feuille (« Feuil1 ») ou sa position (1 = la première) ; par défaut la première visible ;
#   header  numéro de la ligne d'en-tête (1 = la première ligne de la feuille) ; par défaut la première ligne non
#           vide ; false : pas d'en-tête, les champs s'appellent « #1 », « #2 »… (position de la colonne).
#
# Un en-tête vide ou en double se lit par sa position « #N » (comme en CSV). Les lignes entièrement vides sont
# sautées ; une cellule vide vaut null. Une cellule fusionnée donne sa valeur à toute la zone fusionnée (hors
# en-tête : un titre fusionné sur plusieurs colonnes ne nomme que la première).

from .base import Failure, option_keys, positive_int

OPTIONS = ("sheet", "header")
MAX_COLUMNS = 16384


def parse_options(raw, label):
    raw = option_keys(raw, OPTIONS, label)
    out = {"sheet": None, "header": None}
    sheet = raw.get("sheet")
    if sheet is not None and sheet != "":
        if isinstance(sheet, bool) or not isinstance(sheet, (str, int)):
            raise Failure("%s.sheet : le nom de la feuille (texte) ou sa position (1 = la première)." % label)
        if isinstance(sheet, int):
            positive_int(sheet, "%s.sheet" % label, 1, 10000)
        out["sheet"] = sheet
    header = raw.get("header")
    if header is False:
        out["header"] = False
    elif header is True or header is None:
        out["header"] = None
    else:
        out["header"] = positive_int(header, "%s.header (numéro de la ligne d'en-tête, ou false)" % label, 1, 1048576)
    return out


def pick_sheet(names, visible, wanted, label):
    """Index de la feuille voulue parmi `names` (ordre du classeur)."""
    if not names:
        raise Failure("%s : le classeur n'a aucune feuille." % label)
    shown = ", ".join("« %s »" % n for n in names[:30])
    if wanted is None:
        for index, name in enumerate(names):
            if visible[index]:
                return index
        return 0
    if isinstance(wanted, int):
        if wanted > len(names):
            raise Failure("%s.sheet : pas de feuille n° %d, le classeur en a %d (%s)." % (label, wanted, len(names), shown))
        return wanted - 1
    for index, name in enumerate(names):
        if name == wanted:
            return index
    for index, name in enumerate(names):
        if name.strip().lower() == str(wanted).strip().lower():
            return index
    raise Failure("%s.sheet : pas de feuille « %s ». Feuilles : %s." % (label, wanted, shown))


def header_names(cells):
    """Noms des colonnes d'après la ligne d'en-tête : texte de la cellule ; vide ou en double → « #N »."""
    names = []
    seen = set()
    for index, value in enumerate(cells):
        text = "" if value is None else (value if isinstance(value, str) else _plain(value)).strip()
        if not text or text in seen or text.startswith("#") and text[1:].isdigit():
            text = "#%d" % (index + 1)
        seen.add(text)
        names.append(text)
    return names


def _plain(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


class Rows:
    """Transforme les lignes d'une feuille ([(numéro de ligne, [valeurs])], valeurs à leur colonne) en
    enregistrements { en-tête: valeur }."""

    def __init__(self, header, ctx):
        self.header_row = header  # None (première ligne non vide), False, ou numéro
        self.names = None if header is not False else []
        self.ctx = ctx
        self.count = 0
        self.pending = []
        self.effective_header = 0 if header is False else (header or None)  # None : pas encore trouvé

    def _name(self, index):
        while len(self.names) <= index:
            self.names.append("#%d" % (len(self.names) + 1))
        return self.names[index]

    def feed(self, row_number, cells):
        """Une ligne de la feuille ; rend la liste des enregistrements qu'elle donne (vide : en-tête, ligne vide ou
        avant l'en-tête ; plusieurs : lignes gardées en attente de l'en-tête)."""
        empty = all(v is None or v == "" for v in cells)
        if self.names is None:
            if self.header_row is None:
                # En-tête deviné : la première ligne d'au moins deux cellules (un titre au-dessus du tableau n'en a
                # qu'une) ; après 10 lignes d'une seule cellule, la première d'entre elles (tableau d'une colonne)
                if empty:
                    return []
                filled = sum(1 for v in cells if v is not None and v != "")
                if filled < 2:
                    self.pending.append((row_number, cells))
                    if len(self.pending) < 10:
                        return []
                    first, rest = self.pending[0], self.pending[1:]
                    self.pending = []
                    self._header(*first)
                    return [r for n, c in rest for r in self.feed(n, c)]
                self.pending = []
                self._header(row_number, cells)
                return []
            if row_number < self.header_row:
                return []
            if row_number > self.header_row:
                # La ligne d'en-tête demandée était vide (absente du fichier) : en-têtes par position
                self.names = []
            else:
                self._header(row_number, cells)
                return []
        if empty:
            return []
        record = {}
        for index, name in enumerate(self.names):
            record[name] = cells[index] if index < len(cells) else None
        for index in range(len(self.names), len(cells)):
            if cells[index] is not None and cells[index] != "":
                record[self._name(index)] = cells[index]
        self.count += 1
        return [record]

    def finish(self):
        """Fin de la feuille : des lignes d'une seule cellule restées en attente forment un tableau d'une colonne."""
        if self.names is None and self.pending:
            first, rest = self.pending[0], self.pending[1:]
            self.pending = []
            self._header(*first)
            return [r for n, c in rest for r in self.feed(n, c)]
        return []

    def _header(self, row_number, cells):
        self.names = header_names(cells)
        self.effective_header = row_number
        self.ctx.details["header_row"] = row_number
        self.ctx.details["columns"] = list(self.names)


class Merges:
    """Zones fusionnées : la valeur de la cellule en haut à gauche, répétée dans la zone (hors ligne d'en-tête).

    Les zones sont balayées par ligne (triées par première ligne, actives tant que la ligne courante est dans la
    zone) : la mémoire suit le nombre de zones, jamais leur hauteur. Colonnes bornées à MAX_COLUMNS."""

    def __init__(self, ranges):
        # (première ligne, dernière ligne, première colonne, dernière colonne), index à partir de 1 / 0
        clean = []
        for top, bottom, left, right in ranges:
            left, right = max(0, left), min(right, MAX_COLUMNS - 1)
            if left > right or top < 1:
                continue
            if bottom > top or right > left:
                clean.append((top, bottom, left, right))
        self.ranges = sorted(clean)
        self.values = {}
        self._next = 0  # prochaine zone (par première ligne) pas encore active
        self._active = []
        self._last = 0

    def _at(self, row_number):
        if row_number < self._last:
            # Ligne qui recule (classeur hors norme) : on reprend le balayage depuis le début
            self._next, self._active = 0, []
        self._last = row_number
        while self._next < len(self.ranges) and self.ranges[self._next][0] <= row_number:
            self._active.append(self.ranges[self._next])
            self._next += 1
        self._active = [r for r in self._active if r[1] >= row_number]
        return self._active

    def apply(self, row_number, cells, header_row):
        found = self._at(row_number)
        if not found:
            return cells
        for r in found:
            top, _bottom, left, right = r
            if row_number == top:
                value = cells[left] if left < len(cells) else None
                self.values[r] = value
            else:
                value = self.values.get(r)
            # Pas de remplissage tant que l'en-tête n'est pas trouvé, ni dans l'en-tête et au-dessus (titre fusionné)
            if value is None or header_row is None or row_number <= header_row:
                continue
            while len(cells) <= right:
                cells.append(None)
            for col in range(left, right + 1):
                if cells[col] is None:
                    cells[col] = value
        return cells


def column_index(ref):
    """« AB12 » → 27 (index à partir de 0 de la colonne) ; -1 sans lettre (« 123 »). Borné à MAX_COLUMNS - 1 :
    « ZZZZZZ2 » ne fait pas un index de plusieurs centaines de millions."""
    index = 0
    for char in ref:
        if "A" <= char <= "Z":
            index = index * 26 + (ord(char) - 64)
        elif "a" <= char <= "z":
            index = index * 26 + (ord(char) - 96)
        else:
            break
        if index > MAX_COLUMNS:
            index = MAX_COLUMNS
    return index - 1


def row_of(ref):
    digits = "".join(c for c in ref if c.isdigit())
    return int(digits) if digits else None
