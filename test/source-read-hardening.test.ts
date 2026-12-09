// source-read : lecteurs face à des fichiers piégés (zones fusionnées XLSX démesurées, références de cellule
// hors norme, ...). Python 3 de la machine, modules readers/ importés directement.
import { describe, expect, test } from "bun:test";
import { join } from "node:path";

const DIR = join(import.meta.dir, "..", "connectors", "source-read");
const PYTHON = Bun.which("python3");

/** Exécute du Python avec readers importable ; `code` écrit un JSON sur stdout. Limite de mémoire : 512 Mio (Linux). */
async function py(code: string, timeoutMs = 20000): Promise<any> {
  const prelude = `import io, json, os, sys, zipfile, tempfile\nsys.path.insert(0, ${JSON.stringify(DIR)})\ntry:\n    import resource\n    resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))\nexcept Exception:\n    pass\nfrom readers import base, sheet, xlsx\n`;
  const child = Bun.spawn([PYTHON!, "-I", "-c", prelude + code], { env: { PATH: process.env.PATH ?? "" }, stdout: "pipe", stderr: "pipe" });
  const timer = setTimeout(() => child.kill(), timeoutMs);
  const [out, err, exit] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
  clearTimeout(timer);
  if (exit !== 0) throw new Error(`sortie ${exit} : ${err.slice(-2000)}`);
  return JSON.parse(out);
}

// Un classeur minimal : une feuille dont `rows` et `merges` sont du XML brut ; lu par xlsx.read
const XLSX = `
class Problems:
    def __init__(self): self.items = []
    def add(self, *a): self.items.append([str(x) for x in a])
class Src:
    compressed = False
    def __init__(self, path): self.path = path
def book(rows, merges=""):
    fd, path = tempfile.mkstemp(suffix=".xlsx"); os.close(fd)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="F" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + rows + '</sheetData>' + (('<mergeCells>' + merges + '</mergeCells>') if merges else '') + '</worksheet>')
    return path
def read(rows, merges=""):
    ctx = base.Context(Problems(), sample=True)
    out = [rec for _n, rec in xlsx.read(Src(book(rows, merges)), {"sheet": None, "header": None}, ctx)]
    return out
def inline(col, row, text): return '<c r="%s%d" t="inlineStr"><is><t>%s</t></is></c>' % (col, row, text)
`;

describe.skipIf(!PYTHON)("source-read : XLSX piégé", () => {
  test("100 000 zones fusionnées de 1 000 000 de lignes : ni explosion de mémoire ni lenteur", async () => {
    const r = await py(XLSX + `
rows = '<row r="1">' + inline("A", 1, "a") + inline("B", 1, "b") + '</row>' + ''.join('<row r="%d">%s</row>' % (n, inline("A", n, "x%d" % n)) for n in range(2, 6))
merges = ''.join('<mergeCell ref="B%d:B1000000"/>' % (2 + (k % 3)) for k in range(100000))
print(json.dumps(len(read(rows, merges))))`);
    expect(r).toBe(4);
  }, 30000);
  test("zone fusionnée sur une colonne démesurée (ZZZZZZ) : bornée", async () => {
    const r = await py(XLSX + `
rows = '<row r="1">' + inline("A", 1, "a") + '</row><row r="2">' + inline("A", 2, "v") + '</row><row r="3">' + inline("A", 3, "w") + '</row>'
out = read(rows, '<mergeCell ref="A2:ZZZZZZ3"/>')
print(json.dumps([len(out), out[1]["a"], sheet.column_index("ZZZZZZ2")]))`);
    expect(r).toEqual([2, "w", 16383]);
  });
  test("référence de ligne démesurée dans mergeCell : ignorée, pas d'erreur", async () => {
    const r = await py(XLSX + `
rows = '<row r="1">' + inline("A", 1, "a") + '</row><row r="2">' + inline("A", 2, "v") + '</row>'
print(json.dumps(len(read(rows, '<mergeCell ref="A2:A' + '9' * 5000 + '"/>'))))`);
    expect(r).toBe(1);
  });
  test("cellule de référence sans lettre (r = 123) : suit la précédente, pas d'IndexError", async () => {
    const r = await py(XLSX + `
rows = '<row r="1">' + inline("A", 1, "a") + inline("B", 1, "b") + '</row><row r="2"><c r="123" t="inlineStr"><is><t>u</t></is></c><c r="7" t="inlineStr"><is><t>v</t></is></c></row>'
print(json.dumps(read(rows)))`);
    expect(r).toEqual([{ a: "u", b: "v" }]);
  });
  test("zones fusionnées ordinaires : valeur répétée dans la zone, sous l'en-tête", async () => {
    const r = await py(XLSX + `
rows = '<row r="1">' + inline("A", 1, "a") + inline("B", 1, "b") + '</row>' + ''.join('<row r="%d">%s</row>' % (n, inline("A", n, "x%d" % n) + (inline("B", n, "m") if n == 2 else "")) for n in range(2, 6))
print(json.dumps([r["b"] for r in read(rows, '<mergeCell ref="B2:B4"/>')]))`);
    expect(r).toEqual(["m", "m", "m", null]);
  });
});

// Pg.copy_in : la socket peut être « lisible » (enregistrement TLS sans donnée : ticket de session, KeyUpdate)
// sans qu'aucun message de la base n'arrive. Double de socket : select() la voit lisible, recv() bloquant
// attendrait pour toujours (ici : lève), recv() non bloquant répond « rien » comme ssl.SSLWantReadError.
const PG = `
import importlib.util, socket, ssl, struct
spec = importlib.util.spec_from_file_location("sr", ${JSON.stringify(join(DIR, "run.py"))})
sr = importlib.util.module_from_spec(spec); spec.loader.exec_module(sr)
class TlsLike:
    def __init__(self, replies):
        self.a, self.b = socket.socketpair()
        self.b.send(b"x")  # toujours lisible pour select()
        self.blocking = True
        self.replies = replies  # messages rendus au prochain recv() bloquant
        self.sent = []
    def fileno(self): return self.a.fileno()
    def setblocking(self, flag): self.blocking = flag
    def settimeout(self, t): self.blocking = t is None
    def sendall(self, data): self.sent.append(data[:1])
    def recv(self, n):
        if not self.blocking:
            raise ssl.SSLWantReadError()
        if not self.replies:
            raise RuntimeError("recv bloquant sans réponse : interblocage")
        return self.replies.pop(0)
def msg(kind, body=b""): return kind + struct.pack("!i", len(body) + 4) + body
`;

describe.skipIf(!PYTHON)("source-read : COPY sur socket TLS", () => {
  test("socket lisible sans donnée applicative : pas de recv bloquant, COPY terminé", async () => {
    const r = await py(PG + `
pg = object.__new__(sr.Pg)
pg.buffer = bytearray()
pg.sock = TlsLike([msg(b"G", b"\\0\\0\\0"), msg(b"C", b"COPY 3\\0") + msg(b"Z", b"I")])
pg.copy_in("COPY t FROM STDIN", iter([b"a\\n", b"b\\n", b"c\\n"]))
print(json.dumps([s.decode() for s in pg.sock.sent]))`);
    expect(r).toEqual(["Q", "d", "d", "d", "c"]);
  });
});

describe.skipIf(!PYTHON)("source-read : XML piégé", () => {
  test("un texte d'un seul tenant de plus de 32 Mio (nom de dossier KML) : refusé, pas tenu en mémoire", async () => {
    const r = await py(`
from readers import xmlpull
def chunks():
    # <Folder><name> puis 40 Mio de « a » d'un seul tenant
    yield b"<kml><Document><Folder><name>"
    for _ in range(40):
        yield b"a" * (1 << 20)
    yield b"</name></Folder></Document></kml>"
class Big:
    def __init__(self): self.it = chunks()
    def read(self, n=-1): return next(self.it, b"")
pull = xmlpull.XmlPull(Big(), label="KML")
try:
    list(xmlpull.records(pull, [xmlpull.Path("Placemark")], None, context_local=("Folder", "Document")))
    print(json.dumps("lu"))
except base.Failure as e:
    print(json.dumps(str(e)))`);
    expect(r).toContain("plus de 32 Mio");
  }, 30000);
  test("textes ordinaires découpés : rien de refusé", async () => {
    const r = await py(`
from readers import xmlpull
data = b"<r>" + b"".join(b"<i><v>" + b"x" * 1000 + b"</v></i>" for _ in range(50000)) + b"</r>"
pull = xmlpull.XmlPull(io.BytesIO(data))
print(json.dumps(sum(1 for _ in xmlpull.records(pull, [xmlpull.Path("i")]))))`);
    expect(r).toBe(50000);
  }, 30000);
});

// ICS : une règle piégée ne casse pas la lecture et ne fait pas exploser la mémoire (audit P2)
const ICS = `
from readers import ics
class Problems:
    def __init__(self): self.items = []
    def add(self, *a): self.items.append([str(x) for x in a])
class Src:
    def __init__(self, path): self.path = path
    def text(self, encoding, newline=""): return open(self.path, encoding=encoding, newline=newline)
def run(body):
    fd, p = tempfile.mkstemp(suffix=".ics"); os.write(fd, body.encode()); os.close(fd)
    ctx = base.Context(Problems(), sample=True)
    rows = [r for _n, r in ics.read(Src(p), ics.parse_options({"expand": {"until": "2027-01-03"}}), ctx)]
    return [len(rows), [x[3] for x in ctx.problems.items]]
def ev(rule, extra=""):
    return "BEGIN:VCALENDAR\\r\\n" + extra + "BEGIN:VEVENT\\r\\nUID:a\\r\\nDTSTART:20270101T090000\\r\\nSUMMARY:x\\r\\nRRULE:" + rule + "\\r\\nEND:VEVENT\\r\\nEND:VCALENDAR\\r\\n"
`;

describe.skipIf(!PYTHON)("source-read : ICS piégé", () => {
  test("BYHOUR × BYMINUTE × BYSECOND : valeurs répétées dédoublonnées, produit démesuré non développé", async () => {
    const r = await py(ICS + `
dup = ",".join(["1"] * 400)
all_ = lambda n: ",".join(str(i) for i in range(n))
print(json.dumps([run(ev("FREQ=DAILY;BYHOUR=%s;BYMINUTE=%s;BYSECOND=%s" % (dup, dup, dup))), run(ev("FREQ=DAILY;BYHOUR=%s;BYMINUTE=%s;BYSECOND=%s" % (all_(24), all_(60), all_(60))))]))`);
    expect(r[0][0]).toBe(3);
    expect(r[1][0]).toBe(1);
    expect(r[1][1][0]).toContain("au-delà de 1440");
  }, 30000);
  test("INTERVAL démesuré : règle illisible, événement gardé une fois (pas d'OverflowError)", async () => {
    const r = await py(ICS + `print(json.dumps([run(ev("FREQ=WEEKLY;INTERVAL=" + "9" * 20)), run(ev("FREQ=HOURLY;INTERVAL=" + "9" * 20))]))`);
    for (const x of r) expect(x).toEqual([1, ["règle illisible : événement gardé une fois"]]);
  });
  test("VTIMEZONE avec une date impossible (mois 13) : partie ignorée, le reste lu", async () => {
    const r = await py(ICS + `
tz = "BEGIN:VTIMEZONE\\r\\nTZID:X\\r\\nBEGIN:STANDARD\\r\\nDTSTART:20261399T990000\\r\\nTZOFFSETTO:+0100\\r\\nTZOFFSETFROM:+0100\\r\\nRDATE:20261340T000000\\r\\nEND:STANDARD\\r\\nEND:VTIMEZONE\\r\\n"
print(json.dumps(run(ev("FREQ=DAILY", tz))))`);
    expect(r[0]).toBe(3);
  });
});
