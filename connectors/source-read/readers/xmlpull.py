# Lecture XML en flux, sûre : expat (pyexpat, bibliothèque standard) piloté à la main.
#
# Pourquoi pas xml.etree.iterparse tel quel : il ne donne pas la main sur la déclaration de type du document. Ici,
# tout DOCTYPE est refusé dès son ouverture, avant qu'une entité soit déclarée : pas d'entité externe (XXE, lecture
# d'un fichier de l'étape ou d'une adresse interne), pas d'expansion d'entités (« billion laughs »), pas de DTD
# externe. Les entités paramètres ne sont jamais lues. Un fichier de données n'a pas besoin de DTD.
#
# XmlPull(stream).events() rend les événements un par un, par paquets de 64 Kio lus :
#   ("start", nom, attributs)   ("text", texte)   ("end", nom)
# Un nom est « uri nom_local » quand l'élément a un espace de noms (séparateur : espace), sinon le nom local.
# qualified(nom) le rend lisible : « dc:creator » (préfixe déclaré par le document), « item » (espace par défaut).
#
# records(pull, chemins, ctx) en tire des enregistrements : chaque élément désigné par un des chemins devient un
# dict (attributs « @nom », enfants par nom, texte « #text » ou valeur simple), un à la fois.

import xml.parsers.expat as expat

from .base import MAX_DEPTH, MAX_RECORD_CHARS, Failure

SEP = " "
CHUNK = 1 << 16


def local(name):
    return name.rsplit(SEP, 1)[-1]


def uri(name):
    return name.rsplit(SEP, 1)[0] if SEP in name else ""


class XmlPull:
    def __init__(self, stream, label="XML"):
        self.stream = stream
        self.label = label
        self.prefixes = {}  # uri -> préfixe (le premier déclaré ; "" pour l'espace par défaut)
        self.root = None  # nom du premier élément
        self.depth = 0
        self._run = 0  # caractères du texte en cours (depuis la dernière balise)
        self._events = []
        p = expat.ParserCreate(namespace_separator=SEP)
        p.buffer_text = True
        p.buffer_size = CHUNK
        p.ordered_attributes = False
        p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
        p.StartDoctypeDeclHandler = self._doctype
        p.EntityDeclHandler = self._entity
        p.ExternalEntityRefHandler = self._external
        p.StartNamespaceDeclHandler = self._namespace
        p.StartElementHandler = self._start
        p.EndElementHandler = self._end
        p.CharacterDataHandler = self._text
        self.parser = p

    # --- refus
    def _doctype(self, *_args):
        raise Failure("%s refusé : déclaration DOCTYPE (DTD, entités). Un fichier de données n'en a pas besoin ; poad ne lit pas d'entité (protection contre XXE et l'expansion d'entités)." % self.label)

    def _entity(self, *_args):
        raise Failure("%s refusé : déclaration d'entité." % self.label)

    def _external(self, *_args):
        raise Failure("%s refusé : référence à une entité externe." % self.label)

    # --- événements
    def _namespace(self, prefix, uri_):
        if uri_ not in self.prefixes:
            self.prefixes[uri_] = prefix or ""

    def _start(self, name, attrs):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise Failure("%s refusé : plus de %d niveaux d'imbrication." % (self.label, MAX_DEPTH))
        if self.root is None:
            self.root = name
        self._run = 0
        self._events.append(("start", name, attrs))

    def _end(self, name):
        self.depth -= 1
        self._run = 0
        self._events.append(("end", name))

    def _text(self, data):
        # Un texte d'un seul tenant plus gros qu'une ligne n'est jamais lisible : refusé avant d'être gardé
        # (sinon un lecteur qui l'accumule, cellule, nom de dossier…, tiendrait tout en mémoire)
        self._run += len(data)
        if self._run > MAX_RECORD_CHARS:
            raise Failure("%s refusé : un texte de plus de %d Mio d'un seul tenant." % (self.label, MAX_RECORD_CHARS >> 20))
        self._events.append(("text", data))

    def qualified(self, name):
        if SEP not in name:
            return name
        u, l = name.rsplit(SEP, 1)
        prefix = self.prefixes.get(u, "")
        return prefix + ":" + l if prefix else l

    def events(self):
        while True:
            data = self.stream.read(CHUNK)
            final = not data
            try:
                self.parser.Parse(data or b"", final)
            except expat.ExpatError as error:
                raise Failure("%s illisible : %s (ligne %d, colonne %d)." % (self.label, expat.ErrorString(error.code), error.lineno, error.offset)) from None
            if self._events:
                batch, self._events = self._events, []
                yield from batch
            if final:
                return


# ---------------------------------------------------------------------------
# Chemins d'enregistrements : « channel/item » (fin du chemin, à toute profondeur), « /rss/channel/item » (depuis la
# racine), « item », « atom:entry » (préfixe du document, ou de l'option namespaces), « * » (n'importe quel élément).


class Path:
    def __init__(self, text, namespaces=None):
        raw = text.strip()
        self.text = raw
        self.anchored = raw.startswith("/")
        parts = [p for p in raw.strip("/").split("/")]
        if not parts or any(not p.strip() for p in parts):
            raise Failure("Chemin d'enregistrements invalide : « %s » (par exemple channel/item)." % text)
        self.segments = []
        for part in parts:
            part = part.strip()
            if part.startswith("@"):
                raise Failure("Chemin d'enregistrements invalide : « %s » désigne un attribut, pas un élément." % text)
            prefix, _, name = part.rpartition(":")
            ns = None
            if prefix and namespaces and prefix in namespaces:
                ns = namespaces[prefix]
            self.segments.append((part, prefix, name, ns))

    def _match(self, segment, name, pull):
        part, prefix, wanted, ns = segment
        if part == "*":
            return True
        if local(name) != wanted:
            return False
        if not prefix:
            return True
        if ns is not None:
            return uri(name) == ns
        return pull.qualified(name) == part

    def matches(self, stack, pull):
        n = len(self.segments)
        if len(stack) < n or (self.anchored and len(stack) != n):
            return False
        tail = stack[-n:]
        return all(self._match(s, e, pull) for s, e in zip(self.segments, tail))


def to_value(node):
    """{ attrs, children, text } → valeur JSON : texte seul → texte ; sinon dict (« @attr », enfants, « #text »)."""
    out = {}
    for key, value in node["attrs"]:
        out["@" + key] = value
    multi = set()
    for key, value in node["children"]:
        if key in out:
            if key in multi:
                out[key].append(value)
            else:
                out[key] = [out[key], value]
                multi.add(key)
        else:
            out[key] = value
    text = "".join(node["text"]).strip()
    if not out:
        return text if text else None
    if text:
        out["#text"] = text
    return out


def records(pull, paths, ctx=None, context_local=None):
    """Enregistrements désignés par `paths` (liste de Path), un par un : (dict, nom qualifié, contexte).

    context_local : noms locaux d'éléments englobants (Folder, Document…) dont l'enfant <name> est rendu dans le
    contexte de chaque enregistrement (liste, du plus haut au plus proche)."""
    stack = []  # noms des éléments ouverts hors enregistrement
    names = []  # pour chacun : texte de son enfant <name> (contexte)
    building = []  # pile des nœuds de l'enregistrement en cours
    record_name = None
    size = 0
    name_text = None  # texte d'un <name> hors enregistrement, en cours
    for event in pull.events():
        kind = event[0]
        if building:
            if kind == "start":
                _, name, attrs = event
                node = {"name": pull.qualified(name), "attrs": [(pull.qualified(k), v) for k, v in attrs.items()], "children": [], "text": []}
                size += sum(len(k) + len(v) for k, v in attrs.items()) + len(name)
                building.append(node)
            elif kind == "text":
                building[-1]["text"].append(event[1])
                size += len(event[1])
            else:
                node = building.pop()
                value = to_value(node)
                if building:
                    building[-1]["children"].append((node["name"], value))
                else:
                    record = value if isinstance(value, dict) else ({"#text": value} if value is not None else {})
                    context = [n for n, keep in names if keep and n]
                    yield record, record_name, context
                    size = 0
                    if ctx is not None and ctx.late():
                        return
                if size > MAX_RECORD_CHARS:
                    raise Failure("Un enregistrement XML dépasse %d Mio : trop gros pour une ligne." % (MAX_RECORD_CHARS >> 20))
            continue
        if kind == "start":
            _, name, attrs = event
            stack.append(name)
            if any(p.matches(stack, pull) for p in paths):
                stack.pop()
                record_name = pull.qualified(name)
                building.append({"name": record_name, "attrs": [(pull.qualified(k), v) for k, v in attrs.items()], "children": [], "text": []})
                size = 0
                continue
            names.append([None, bool(context_local) and local(name) in context_local])
            name_text = [] if context_local and local(name) == "name" else None
        elif kind == "text":
            if name_text is not None:
                name_text.append(event[1])
        else:
            if stack:
                stack.pop()
                names.pop()
            if name_text is not None and names and names[-1][0] is None:
                names[-1][0] = "".join(name_text).strip()
            name_text = None
