// Tests du connecteur source-read : le vrai script (connectors/source-read/run.py)
// tourne avec python3 face à un faux poad (serveur HTTP local), sur des
// fichiers d'exemple déposés dans un /files/in temporaire.

import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";

const ROOT = resolve(import.meta.dir, "..");
const SCRIPT = join(ROOT, "connectors", "source-read", "run.py");
const PYTHON = Bun.which("python3");

const scratch = mkdtempSync(join(tmpdir(), "poad-source-read-"));
afterAll(() => rmSync(scratch, { recursive: true, force: true }));

interface Recorded {
  method: string;
  path: string;
  authorization: string | null;
  body: string;
}

const requests: Recorded[] = [];
let server: ReturnType<typeof Bun.serve>;
let stepUrl = "";

beforeAll(() => {
  server = Bun.serve({
    port: 0,
    hostname: "127.0.0.1",
    async fetch(request) {
      const url = new URL(request.url);
      requests.push({ method: request.method, path: url.pathname, authorization: request.headers.get("authorization"), body: await request.text() });
      return Response.json({ ok: true });
    },
  });
  stepUrl = `http://127.0.0.1:${server.port}/flows/v1/steps/step-7`;
});
afterAll(() => server.stop(true));

let counter = 0;

interface Run {
  exitCode: number;
  stderr: string;
  output?: { rows: number; file: string; problems: { count: number; examples: Record<string, unknown>[] } };
  error?: string;
  rows: Record<string, unknown>[];
  requests: Recorded[];
}

/**
 * Lance le connecteur. `files` : contenu de /files/in (chemin relatif → texte ou octets).
 * `params` : SOURCE_INPUT, SOURCE_FORMAT… ; un objet est passé en JSON, comme le fait le moteur.
 */
async function source(files: Record<string, string | Uint8Array>, params: Record<string, unknown>, options: { filesOut?: boolean } = {}): Promise<Run> {
  const dir = join(scratch, `cas-${++counter}`);
  const filesIn = join(dir, "in");
  const filesOut = join(dir, "out");
  mkdirSync(filesIn, { recursive: true });
  mkdirSync(filesOut, { recursive: true });
  for (const [name, content] of Object.entries(files)) {
    mkdirSync(dirname(join(filesIn, name)), { recursive: true });
    writeFileSync(join(filesIn, name), content);
  }
  const env: Record<string, string> = {
    PATH: process.env.PATH ?? "",
    POAD_STEP_URL: stepUrl,
    POAD_STEP_TOKEN: "jeton-test",
    POAD_FILES_IN: filesIn,
    POAD_WORKDIR: dir,
  };
  if (options.filesOut !== false) env.POAD_FILES_OUT = filesOut;
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined) continue;
    env[`SOURCE_${key.toUpperCase()}`] = typeof value === "string" ? value : JSON.stringify(value);
  }
  const start = requests.length;
  const child = Bun.spawn([PYTHON!, "-I", "-u", SCRIPT], { env, stdout: "pipe", stderr: "pipe" });
  const [stdout, stderr, exitCode] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
  const mine = requests.slice(start);
  const result = mine.find((request) => request.path.endsWith("/result"));
  const parsed = result ? JSON.parse(result.body) : {};
  const rowsFile = join(filesOut, "rows.jsonl");
  const text = existsSync(rowsFile) ? readFileSync(rowsFile, "utf8") : (mine.find((request) => request.method === "PUT")?.body ?? "");
  return {
    exitCode,
    stderr: stdout + stderr,
    output: parsed.output,
    error: parsed.error?.message,
    rows: text.split("\n").filter(Boolean).map((line) => JSON.parse(line)),
    requests: mine,
  };
}

describe.skipIf(!PYTHON)("source-read", () => {
  test("JSON : tableau racine, chemins à points et crochets, colonnes déclarées seulement", async () => {
    const data = [
      { id: 1, nom: " Alpha ", centre: { type: "Point", coordinates: [2.35, 48.85] }, tags: ["a", "b"], extra: "ignoré" },
      { id: 2, nom: "Beta", centre: { type: "Point", coordinates: [5.37, 43.3] } },
      { id: 3 },
    ];
    const run = await source(
      { "telecharger/source.json": JSON.stringify(data) },
      {
        input: "telecharger/source.json",
        format: "json",
        columns: {
          ident: { from: "id", transform: "integer" },
          nom: { from: "nom", transform: "trim" },
          lon: { from: "centre.coordinates[0]", transform: "number" },
          lat: { from: "centre.coordinates.1" },
          premier_tag: { from: "tags[0]" },
          dernier_tag: { from: "tags[-1]" },
        },
      },
    );
    expect(run.error).toBeUndefined();
    expect(run.exitCode).toBe(0);
    expect(run.output).toEqual({ rows: 3, file: "rows.jsonl", problems: { count: 0, examples: [] } });
    expect(run.rows).toEqual([
      { ident: 1, nom: "Alpha", lon: 2.35, lat: 48.85, premier_tag: "a", dernier_tag: "b" },
      { ident: 2, nom: "Beta", lon: 5.37, lat: 43.3, premier_tag: null, dernier_tag: null },
      { ident: 3, nom: null, lon: null, lat: null, premier_tag: null, dernier_tag: null },
    ]);
    // Le résultat part par le contrat de l'étape, rien n'est déposé par PUT quand /files/out existe
    expect(run.requests.map((request) => `${request.method} ${request.path}`)).toEqual(["POST /flows/v1/steps/step-7/result"]);
    expect(run.requests[0]!.authorization).toBe("Bearer jeton-test");
    // Le journal ne cite aucune valeur du fichier, ni le jeton
    expect(run.stderr).not.toContain("Alpha");
    expect(run.stderr).not.toContain("jeton-test");
  });

  test("JSON : root désigne un tableau imbriqué, from par défaut = nom de la colonne", async () => {
    const doc = { meta: { total: 2, notes: [1, 2, { x: "}" }] }, data: { items: [{ nom: "a", "clé.point": 1 }, { nom: "b" }] } };
    const run = await source({ "s/doc.json": JSON.stringify(doc, null, 2) }, { input: "s/doc.json", format: "json", root: "data.items", columns: { nom: {}, cle: { from: '["clé.point"]' } } });
    expect(run.error).toBeUndefined();
    expect(run.rows).toEqual([
      { nom: "a", cle: 1 },
      { nom: "b", cle: null },
    ]);
  });

  test("JSON : erreurs claires sur root", async () => {
    const files = { "s/doc.json": JSON.stringify({ data: { items: { pas: "un tableau" } } }) };
    const columns = { nom: {} };
    const missing = await source(files, { input: "s/doc.json", format: "json", root: "data.lignes", columns });
    expect(missing.exitCode).toBe(1);
    expect(missing.error).toContain("root introuvable : pas de clé « lignes » dans data");
    const notArray = await source(files, { input: "s/doc.json", format: "json", root: "data.items", columns });
    expect(notArray.error).toBe("root « data.items » ne désigne pas un tableau.");
    const noRoot = await source(files, { input: "s/doc.json", format: "json", columns });
    expect(noRoot.error).toContain("La racine du fichier n'est pas un tableau (c'est un objet) : précisez « root »");
  });

  test("JSON illisible ou tronqué : échec, sans fichier laissé", async () => {
    const columns = { a: {} };
    const broken = await source({ "s/a.json": '[{"a": 1}, {"a": }]' }, { input: "s/a.json", format: "json", columns });
    expect(broken.exitCode).toBe(1);
    expect(broken.error).toStartWith("JSON illisible");
    expect(broken.rows).toEqual([]);
    const truncated = await source({ "s/a.json": '[{"a": 1}, {"a": 2' }, { input: "s/a.json", format: "json", columns });
    expect(truncated.error).toStartWith("JSON illisible");
    const latin1 = await source({ "s/a.json": new Uint8Array([0x5b, 0x7b, 0x22, 0x61, 0x22, 0x3a, 0x22, 0xe9, 0x22, 0x7d, 0x5d]) }, { input: "s/a.json", format: "json", columns });
    expect(latin1.error).toContain("n'est pas encodé en UTF-8");
  });

  test("GeoJSON : une ligne par Feature, raccourci de propriété, géométrie en texte GeoJSON", async () => {
    const collection = {
      type: "FeatureCollection",
      name: "exemple",
      features: [
        { type: "Feature", id: "f1", properties: { nom: "Place", code: "75056", id: "p1" }, geometry: { type: "Point", coordinates: [2.35, 48.85] } },
        { type: "Feature", id: "f2", properties: { nom: "Sans géométrie" }, geometry: null },
        { type: "Feature", properties: { nom: "Mauvaise" }, geometry: { type: "Cercle", rayon: 3 } },
      ],
    };
    const run = await source(
      { "dl/zones.geojson": JSON.stringify(collection) },
      {
        input: "dl/zones.geojson",
        format: "geojson",
        columns: { ident: { from: "id" }, prop_id: { from: "properties.id" }, nom: { from: "nom", transform: "text" }, code: { from: "code", transform: "integer" }, geom: { from: "geometry", transform: "geojson" } },
      },
    );
    expect(run.error).toBeUndefined();
    expect(run.rows).toEqual([
      // « id » : la propriété id si elle existe, sinon l'id de la Feature
      { ident: "p1", prop_id: "p1", nom: "Place", code: 75056, geom: '{"type":"Point","coordinates":[2.35,48.85]}' },
      { ident: "f2", prop_id: null, nom: "Sans géométrie", code: null, geom: null },
      { ident: null, prop_id: null, nom: "Mauvaise", code: null, geom: null },
    ]);
    expect(run.output?.problems).toEqual({ count: 1, examples: [{ row: 3, column: "geom", value: '{"type": "Cercle", "rayon": 3}', message: "pas une géométrie GeoJSON" }] });
  });

  test("GeoJSON : un tableau de Features à la racine est accepté", async () => {
    const features = [{ type: "Feature", properties: { nom: "x" }, geometry: { type: "LineString", coordinates: [[0, 0], [1, 1]] } }];
    const run = await source({ "dl/l.geojson": JSON.stringify(features) }, { input: "dl/l.geojson", format: "geojson", columns: { nom: {}, g: { from: "geometry", transform: "geojson" } } });
    expect(run.rows).toEqual([{ nom: "x", g: '{"type":"LineString","coordinates":[[0,0],[1,1]]}' }]);
  });

  test("CSV : en-tête, guillemets, saut de ligne dans un champ, BOM, champ vide = null", async () => {
    const csv = '﻿nom,"ville, pays",population,actif\r\n"Dupont ""Jo""",Lyon,"1 234",oui\r\n"Ligne\nsur deux",Paris,,non\r\n\r\nSeul\r\n';
    const run = await source(
      { "dl/data.csv": csv },
      { input: "dl/data.csv", format: "csv", columns: { nom: {}, ville: { from: "ville, pays" }, population: { transform: "integer" }, actif: { transform: "boolean" } } },
    );
    expect(run.error).toBeUndefined();
    expect(run.rows).toEqual([
      { nom: 'Dupont "Jo"', ville: "Lyon", population: 1234, actif: true },
      { nom: "Ligne\nsur deux", ville: "Paris", population: null, actif: false },
      { nom: "Seul", ville: null, population: null, actif: null },
    ]);
  });

  test("CSV : séparateur « ; » détecté, encodage windows-1252, sans en-tête par numéro", async () => {
    const bytes = new Uint8Array([...Buffer.from("Gen"), 0xe8, ...Buffer.from("ve;12,5\nZ"), 0xfc, ...Buffer.from("rich;3\n")]);
    const withHeader = await source({ "dl/w.csv": bytes }, { input: "dl/w.csv", format: "csv", csv: { header: false, encoding: "windows-1252" }, columns: { ville: { from: 0 }, valeur: { from: "1", transform: "number" } } });
    expect(withHeader.error).toBeUndefined();
    expect(withHeader.stderr).toContain("séparateur CSV détecté : « ; »");
    expect(withHeader.rows).toEqual([
      { ville: "Genève", valeur: 12.5 },
      { ville: "Zürich", valeur: 3 },
    ]);
    const utf8 = await source({ "dl/w.csv": bytes }, { input: "dl/w.csv", format: "csv", csv: { header: false }, columns: { ville: { from: 0 } } });
    expect(utf8.exitCode).toBe(1);
    expect(utf8.error).toContain("précisez csv.encoding");
  });

  test("CSV : séparateur explicite (tabulation) et colonne d'en-tête absente", async () => {
    const tsv = "a\tb\n1\t2\n";
    const ok = await source({ "x/t.tsv": tsv }, { input: "x/t.tsv", format: "csv", csv: { delimiter: "\t" }, columns: { b: { transform: "integer" } } });
    expect(ok.rows).toEqual([{ b: 2 }]);
    const missing = await source({ "x/t.tsv": tsv }, { input: "x/t.tsv", format: "csv", csv: { delimiter: "\t" }, columns: { c: {} } });
    expect(missing.error).toBe('Colonne CSV introuvable : « c » (pour « c »). En-tête : « a », « b ». Une colonne sans nom ou en double se désigne par sa position : "#1" pour la première.');
  });

  test("CSV pandas : index sans en-tête lu par sa position « #1 », en-têtes en double, espaces autour, BOM", async () => {
    // Export pandas (to_csv avec l'index) : première colonne sans nom ; « Prime Video » deux fois ; «  Title » avec espaces
    const csv = "\uFEFF, Title ,Year,Prime Video,Prime Video,\r\n0,Breaking Bad,2008,1,0,x\r\n1,Dark,2017,0,1,y\r\n";
    const run = await source(
      { "dl/p.csv": csv },
      {
        input: "dl/p.csv",
        format: "csv",
        columns: {
          colonne_1: { from: "#1", transform: "integer" },
          title: { from: "Title" },
          year: { from: "Year", transform: "integer" },
          prime_video: { from: "Prime Video", transform: "integer" },
          prime_video_2: { from: "#5", transform: "integer" },
          colonne_6: { from: "#6" },
        },
      },
    );
    expect(run.error).toBeUndefined();
    expect(run.rows).toEqual([
      { colonne_1: 0, title: "Breaking Bad", year: 2008, prime_video: 1, prime_video_2: 0, colonne_6: "x" },
      { colonne_1: 1, title: "Dark", year: 2017, prime_video: 0, prime_video_2: 1, colonne_6: "y" },
    ]);
    // Position au-delà de l'en-tête : message clair
    const beyond = await source({ "dl/p.csv": csv }, { input: "dl/p.csv", format: "csv", columns: { x: { from: "#9" } } });
    expect(beyond.error).toBe("Colonne CSV introuvable : « #9 » (pour « x ») : l'en-tête n'a que 6 colonne(s).");
    // Ce qu'écrivait meta 1.42.0 (« colonne_1 » pour l'en-tête vide) : relu comme « #1 », avec une ligne de journal
    const legacy = await source({ "dl/p.csv": csv }, { input: "dl/p.csv", format: "csv", columns: { colonne_1: { from: "colonne_1", transform: "integer" } } });
    expect(legacy.error).toBeUndefined();
    expect(legacy.rows).toEqual([{ colonne_1: 0 }, { colonne_1: 1 }]);
    expect(legacy.stderr).toContain('écrivez from: "#1"');
    // « colonne_2 » ne désigne pas une colonne qui a un nom
    const named = await source({ "dl/p.csv": csv }, { input: "dl/p.csv", format: "csv", columns: { t: { from: "colonne_2" } } });
    expect(named.error).toContain("Colonne CSV introuvable : « colonne_2 »");
    expect(named.error).toContain("« Prime Video », « Prime Video »");
  });

  test("CSV point-virgule : en-tête vide et en double, sans en-tête par position", async () => {
    const csv = ";nom;nom\n7;a;b\n8;c;d\n";
    const run = await source({ "dl/s.csv": csv }, { input: "dl/s.csv", format: "csv", columns: { id: { from: "#1", transform: "integer" }, nom: { from: "nom" }, nom_2: { from: "#3" } } });
    expect(run.error).toBeUndefined();
    expect(run.stderr).toContain("séparateur CSV détecté : « ; »");
    expect(run.rows).toEqual([
      { id: 7, nom: "a", nom_2: "b" },
      { id: 8, nom: "c", nom_2: "d" },
    ]);
    // « #N » est toujours une position, même quand une colonne s'appelle « #1 »
    const hash = await source({ "dl/h.csv": "a;#1\n1;2\n" }, { input: "dl/h.csv", format: "csv", columns: { x: { from: "#1" } } });
    expect(hash.rows).toEqual([{ x: "1" }]);
    const noHeader = await source({ "dl/n.csv": "1;2\n3;4\n" }, { input: "dl/n.csv", format: "csv", csv: { header: false }, columns: { a: { from: "#2" }, b: { from: 0 } } });
    expect(noHeader.rows).toEqual([
      { a: "2", b: "1" },
      { a: "4", b: "3" },
    ]);
  });

  test("JSON et GeoJSON : une clé vide se lit par [\"\"]", async () => {
    const json = await source({ "s/e.json": JSON.stringify([{ "": 5, a: { "": "x" } }]) }, { input: "s/e.json", format: "json", columns: { vide: { from: '[""]', transform: "integer" }, sous: { from: 'a[""]' } } });
    expect(json.error).toBeUndefined();
    expect(json.rows).toEqual([{ vide: 5, sous: "x" }]);
    const geo = { type: "FeatureCollection", features: [{ type: "Feature", properties: { "": "p", nom: "n" }, geometry: null }] };
    const g = await source({ "s/e.geojson": JSON.stringify(geo) }, { input: "s/e.geojson", format: "geojson", columns: { vide: { from: '[""]' }, vide_long: { from: 'properties[""]' }, nom: {} } });
    expect(g.error).toBeUndefined();
    expect(g.rows).toEqual([{ vide: "p", vide_long: "p", nom: "n" }]);
  });

  test("JSONL : une ligne par objet, ligne illisible comptée et ignorée", async () => {
    const jsonl = '{"a": 1, "b": {"c": "x"}}\n\n{"a": "deux"}\npas du json\n{"a": 3}\n';
    const run = await source({ "s/l.jsonl": jsonl }, { input: "s/l.jsonl", format: "jsonl", columns: { a: { transform: "integer" }, c: { from: "b.c" } } });
    expect(run.error).toBeUndefined();
    expect(run.rows).toEqual([
      { a: 1, c: "x" },
      { a: null, c: null },
      { a: 3, c: null },
    ]);
    expect(run.output?.problems.count).toBe(2);
    expect(run.output?.problems.examples).toEqual([
      { row: 3, column: "a", value: "deux", message: "pas un nombre" },
      { row: 4, value: "pas du json", message: "ligne JSON illisible (Expecting value), ignorée" },
    ]);
  });

  test("transformations : catalogue fermé, valeur non convertible = null + problème", async () => {
    const rows = [
      { v: "12,5", i: "12.0", b: "OUI", d: "31/01/2024", t: 12, j: { k: [1] } },
      { v: "1 234.5", i: 7, b: 0, d: "2024-02-29", t: true, j: "texte" },
      { v: "1,234.5", i: "12.5", b: "peut-être", d: "2024-02-30", t: { a: 1 }, j: null },
      { v: "abc", i: "x", b: true, d: "2024-01-31T10:30:00+02:00", t: "  garde  ", j: 1.5 },
      { v: 3, i: 1e3, b: "f", d: "2024-01-31 08:00", t: null, j: [] },
      { v: true, i: false, b: "", d: "hier", t: "", j: false },
    ];
    const run = await source(
      { "s/t.json": JSON.stringify(rows) },
      {
        input: "s/t.json",
        format: "json",
        columns: { v: { transform: "number" }, i: { transform: "integer" }, b: { transform: "boolean" }, d: { transform: "date" }, t: { transform: "text" }, j: { transform: "json" }, tt: { from: "t", transform: "trim" } },
      },
    );
    expect(run.error).toBeUndefined();
    expect(run.rows).toEqual([
      { v: 12.5, i: 12, b: true, d: "2024-01-31", t: "12", j: { k: [1] }, tt: "12" },
      { v: 1234.5, i: 7, b: false, d: "2024-02-29", t: "true", j: "texte", tt: "true" },
      { v: 1234.5, i: null, b: null, d: null, t: '{"a":1}', j: null, tt: '{"a":1}' },
      { v: null, i: null, b: true, d: "2024-01-31T08:30:00Z", t: "  garde  ", j: 1.5, tt: "garde" },
      { v: 3, i: 1000, b: false, d: "2024-01-31T08:00:00", t: null, j: [], tt: null },
      { v: null, i: null, b: null, d: null, t: "", j: false, tt: null },
    ]);
    const problems = run.output!.problems;
    expect(problems.examples.map((p) => `${p.row}:${p.column}:${p.message}`)).toEqual([
      "3:i:nombre non entier",
      "3:b:pas un booléen",
      "3:d:date impossible",
      "4:v:pas un nombre",
      "4:i:pas un nombre",
      "6:v:booléen, pas un nombre",
      "6:i:booléen, pas un nombre",
      "6:d:date non reconnue (attendu : AAAA-MM-JJ, JJ/MM/AAAA ou date-heure ISO)",
    ]);
    expect(problems.count).toBe(8);
  });

  test("problèmes : tous comptés, 20 exemples au plus, valeur citée tronquée", async () => {
    const rows = Array.from({ length: 50 }, (_, i) => ({ n: `pas-un-nombre-${"x".repeat(i === 0 ? 200 : 1)}` }));
    const run = await source({ "s/p.json": JSON.stringify(rows) }, { input: "s/p.json", format: "json", columns: { n: { transform: "number" } } });
    expect(run.output?.rows).toBe(50);
    expect(run.output?.problems.count).toBe(50);
    expect(run.output?.problems.examples).toHaveLength(20);
    expect(String(run.output?.problems.examples[0]!.value)).toHaveLength(81);
    expect(run.rows.every((row) => row.n === null)).toBe(true);
  });

  test("échecs clairs : paramètres, fichier absent, chemin hors de /files/in", async () => {
    const files = { "telecharger/source.json": "[]" };
    const noColumns = await source(files, { input: "telecharger/source.json", format: "json" });
    expect(noColumns.error).toBe("Aucune colonne déclarée : le paramètre « columns » est obligatoire.");
    const emptyColumns = await source(files, { input: "telecharger/source.json", format: "json", columns: {} });
    expect(emptyColumns.error).toBe("Aucune colonne déclarée : « columns » est vide.");
    const badTransform = await source(files, { input: "telecharger/source.json", format: "json", columns: { a: { transform: "upper" } } });
    expect(badTransform.error).toContain("transformation inconnue : « upper »");
    const badFormat = await source(files, { input: "telecharger/source.json", format: "parquet", columns: { a: {} } });
    expect(badFormat.error).toContain("« format » doit valoir json, geojson, csv, jsonl, ics, xlsx, ods, xml, kml, kmz, gpx");
    const absent = await source(files, { input: "telecharger/autre.json", format: "json", columns: { a: {} } });
    expect(absent.error).toBe("Fichier introuvable : « telecharger/autre.json ». Fichiers reçus : telecharger/source.json.");
    const escape = await source(files, { input: "../../etc/passwd", format: "json", columns: { a: {} } });
    expect(escape.error).toContain("Chemin de fichier refusé");
    for (const run of [noColumns, emptyColumns, badTransform, badFormat, absent, escape]) {
      expect(run.exitCode).toBe(1);
      expect(run.stderr).toContain("erreur : ");
    }
    const empty = await source(files, { input: "telecharger/source.json", format: "json", columns: { a: {} } });
    expect(empty.output).toEqual({ rows: 0, file: "rows.jsonl", problems: { count: 0, examples: [] } });
  });

  test("sans /files/out, rows.jsonl est déposé par PUT avec le jeton de l'étape", async () => {
    const run = await source({ "s/a.json": '[{"a":"é"}]' }, { input: "s/a.json", format: "json", columns: { a: {} } }, { filesOut: false });
    expect(run.error).toBeUndefined();
    expect(run.requests.map((request) => `${request.method} ${request.path}`)).toEqual(["PUT /flows/v1/steps/step-7/files/rows.jsonl", "POST /flows/v1/steps/step-7/result"]);
    expect(run.requests[0]!.authorization).toBe("Bearer jeton-test");
    expect(run.rows).toEqual([{ a: "é" }]);
  });

  test(
    "gros GeoJSON (35 000 features avec géométries) : lu en flux, mémoire bornée",
    async () => {
      // Polygones de 40 sommets : ~ 60 Mo. Chaque ligne est vérifiée (les coupures de blocs tombent partout).
      const count = 35000;
      const parts: string[] = ['{"type":"FeatureCollection","features":['];
      for (let i = 0; i < count; i++) {
        const ring = Array.from({ length: 40 }, (_, k) => [Number((2 + i / 1e4 + Math.cos(k) / 100).toFixed(7)), Number((45 + Math.sin(k) / 100).toFixed(7))]);
        ring.push(ring[0]!);
        const feature = { type: "Feature", properties: { id: i, nom: `zone ${i}`, surface: `${i},5` }, geometry: { type: "Polygon", coordinates: [ring] } };
        parts.push((i ? "," : "") + JSON.stringify(feature));
      }
      parts.push("]}");
      const text = parts.join("");
      const run = await source({ "dl/gros.geojson": text }, { input: "dl/gros.geojson", format: "geojson", columns: { id: { transform: "integer" }, nom: {}, surface: { transform: "number" }, geom: { from: "geometry", transform: "geojson" } } });
      expect(run.error).toBeUndefined();
      expect(run.output?.rows).toBe(count);
      expect(run.output?.problems.count).toBe(0);
      for (let i = 0; i < count; i += 997) {
        expect(run.rows[i]!.id).toBe(i);
        expect(run.rows[i]!.surface).toBe(i + 0.5);
        expect(JSON.parse(String(run.rows[i]!.geom)).coordinates[0]).toHaveLength(41);
      }
      const peak = /mémoire max ([\d.]+) Mio/.exec(run.stderr);
      expect(peak).not.toBeNull();
      const peakMib = Number(peak![1]);
      console.log(`source-read : ${(text.length / 1048576).toFixed(1)} Mio lus, mémoire max ${peakMib} Mio`);
      expect(peakMib).toBeLessThan(120);
    },
    120_000,
  );
});
