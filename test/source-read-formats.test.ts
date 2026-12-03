// Tests des lecteurs de source-read ajoutés en 1.3.0 : ICS, XLSX, ODS, XML (RSS, Atom), KML, KMZ, GPX, le mode
// échantillon (sample) et le refus des fichiers piégés (archive zip piégée, trop d'entrées, XXE, « billion laughs »).
// Le vrai script tourne avec python3 face à un faux poad ; les fichiers d'essai sont produits par
// test/fixtures/make-formats.py (bibliothèque standard, déterministe).

import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { gzipSync } from "node:zlib";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const ROOT = resolve(import.meta.dir, "..");
const SCRIPT = join(ROOT, "connectors", "source-read", "run.py");
const PYTHON = Bun.which("python3");

const scratch = mkdtempSync(join(tmpdir(), "poad-source-read-formats-"));
const fixtures = join(scratch, "fixtures");
afterAll(() => rmSync(scratch, { recursive: true, force: true }));

let server: ReturnType<typeof Bun.serve>;
let stepUrl = "";
let origin = "";
const results: { path: string; body: string }[] = [];

beforeAll(() => {
  if (!PYTHON) return;
  const made = Bun.spawnSync([PYTHON, "-I", join(ROOT, "test", "fixtures", "make-formats.py"), fixtures]);
  if (made.exitCode !== 0) throw new Error(made.stderr.toString());
  server = Bun.serve({
    port: 0,
    hostname: "127.0.0.1",
    async fetch(request) {
      const url = new URL(request.url);
      // Origine d'une source (url) : les fichiers d'essai, en flux, sans taille annoncée pour certains
      if (url.pathname.startsWith("/fichiers/")) {
        const name = url.pathname.slice("/fichiers/".length);
        const gz = name.endsWith(".gz");
        const path = join(fixtures, gz ? name.slice(0, -3) : name);
        if (!existsSync(path)) return new Response("absent", { status: 404 });
        const bytes = readFileSync(path);
        return new Response(gz ? gzipSync(bytes) : bytes);
      }
      results.push({ path: url.pathname, body: await request.text() });
      return Response.json({ ok: true });
    },
  });
  stepUrl = `http://127.0.0.1:${server.port}/flows/v1/steps/etape`;
  origin = `http://127.0.0.1:${server.port}/fichiers`;
});
afterAll(() => server?.stop(true));

let counter = 0;

interface Run {
  exitCode: number;
  log: string;
  output?: any;
  error?: string;
  rows: Record<string, any>[];
}

/** Lance source-read sur un fichier d'essai (input) ou une adresse (url) ; params → SOURCE_* (objets en JSON) */
async function read(params: Record<string, unknown>, file?: string): Promise<Run> {
  const dir = join(scratch, `cas-${++counter}`);
  const filesIn = join(dir, "in");
  const filesOut = join(dir, "out");
  mkdirSync(join(filesIn, "t"), { recursive: true });
  mkdirSync(filesOut, { recursive: true });
  if (file) writeFileSync(join(filesIn, "t", file), readFileSync(join(fixtures, file)));
  const env: Record<string, string> = { PATH: process.env.PATH ?? "", POAD_STEP_URL: stepUrl, POAD_STEP_TOKEN: "jeton-test", POAD_FILES_IN: filesIn, POAD_FILES_OUT: filesOut, POAD_WORKDIR: dir };
  if (file) env.SOURCE_INPUT = `t/${file}`;
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined) continue;
    if (key === "allow_internal") env.POAD_SOURCE_READ_TEST_ALLOW_INTERNAL = "1";
    else env[`SOURCE_${key.toUpperCase()}`] = typeof value === "string" ? value : JSON.stringify(value);
  }
  const start = results.length;
  const child = Bun.spawn([PYTHON!, "-I", "-u", SCRIPT], { env, stdout: "pipe", stderr: "pipe" });
  const [stdout, stderr, exitCode] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
  const result = results.slice(start).find((r) => r.path.endsWith("/result"));
  const parsed = result ? JSON.parse(result.body) : {};
  const rowsFile = join(filesOut, "rows.jsonl");
  const text = existsSync(rowsFile) ? readFileSync(rowsFile, "utf8") : "";
  return { exitCode, log: stdout + stderr, output: parsed.output, error: parsed.error?.message, rows: text.split("\n").filter(Boolean).map((l) => JSON.parse(l)) };
}

const sample = async (file: string, format: string, options?: unknown, rows = 100) => {
  const run = await read({ format, sample: String(rows), ...(options ? { options } : {}) }, file);
  expect(run.error).toBeUndefined();
  expect(run.exitCode).toBe(0);
  return { run, s: run.output.sample as { rows: any[]; fields: string[]; complete: boolean; details: Record<string, any>; options: Record<string, any>; format: string } };
};

describe.skipIf(!PYTHON)("source-read : ICS", () => {
  test("une ligne par VEVENT : fuseaux (zoneinfo, nom Windows, VTIMEZONE seul, X-WR-TIMEZONE), dépliage, échappements", async () => {
    const { s, run } = await sample("agenda.ics", "ics");
    const by = Object.fromEntries(s.rows.filter((r) => !r.recurrence_id).map((r) => [r.uid, r]));
    const concert = by["concert-2026@saint-exemple.fr"];
    expect(concert.summary).toBe("Concert de Noël, chorale & orgue");
    expect(concert.location).toBe("Église Saint-Martin; entrée libre");
    expect(concert.description).toBe("Programme :\n- Bach\n- Fauré\nRéservation conseillée, places limitées.");
    expect(concert.categories).toEqual(["Musique", "Gratuit", "Famille"]);
    expect(concert.geo).toEqual({ type: "Point", coordinates: [2.3522, 48.8566] });
    expect(concert.dtstart).toBe("2026-12-24T19:30:00Z"); // 20:30 à Paris, heure d'hiver
    expect(concert.dtend).toBe("2026-12-24T21:30:00Z");
    expect(concert.timezone).toBe("Europe/Paris");
    expect(concert.organizer).toBe("culture@saint-exemple.fr");
    expect(concert.organizer_name).toBe("Service culturel");
    expect(concert.sequence).toBe(2);
    expect(concert.calendar).toBe("Agenda culturel");
    const fete = by["fete-2027@saint-exemple.fr"];
    expect([fete.dtstart, fete.dtend, fete.all_day, fete.duration]).toEqual(["2027-01-01", "2027-01-02", true, "P1D"]);
    expect(by["outlook-1@saint-exemple.fr"].dtstart).toBe("2027-06-15T07:00:00Z"); // Romance Standard Time = Europe/Paris, été
    expect(by["comptoir@saint-exemple.fr"].dtstart).toBe("2027-01-15T12:00:00Z"); // VTIMEZONE du fichier : UTC-2
    expect(by["flottant@saint-exemple.fr"].dtstart).toBe("2027-03-01T07:00:00Z"); // X-WR-TIMEZONE
    const atelier = by["atelier@saint-exemple.fr"];
    expect(atelier.rrule).toBe("FREQ=WEEKLY;BYDAY=WE;UNTIL=20261202T170000Z");
    expect(atelier.exdate).toEqual(["2026-11-11T17:00:00Z"]);
    expect(s.rows).toHaveLength(9); // règle gardée : une ligne par événement, occurrences modifiées comprises
    expect(s.complete).toBe(true);
    expect(run.log).toContain("9 événement(s) VEVENT");
  });

  test("expand : occurrences de la fenêtre (heure d'été/hiver), EXDATE, occurrence déplacée et annulée, COUNT, 2e mardi", async () => {
    const { s } = await sample("agenda.ics", "ics", { expand: { until: "2027-06-30" } });
    const atelier = s.rows.filter((r) => r.uid === "atelier@saint-exemple.fr").map((r) => [r.instance, r.dtstart, r.summary]);
    expect(atelier).toEqual([
      ["2026-10-21T16:00:00Z", "2026-10-21T16:00:00Z", "Atelier théâtre"],
      ["2026-10-28T17:00:00Z", "2026-10-28T17:00:00Z", "Atelier théâtre"], // passage à l'heure d'hiver
      ["2026-11-04T17:00:00Z", "2026-11-04T17:00:00Z", "Atelier théâtre"],
      // 11/11 exclu (EXDATE), 18/11 déplacé au jeudi 19, 25/11 annulé
      ["2026-11-18T17:00:00Z", "2026-11-19T18:00:00Z", "Atelier théâtre (déplacé au jeudi)"],
      ["2026-12-02T17:00:00Z", "2026-12-02T17:00:00Z", "Atelier théâtre"], // UNTIL compris
    ]);
    expect(s.rows.filter((r) => r.uid === "conseil@saint-exemple.fr").map((r) => r.dtstart)).toEqual(["2027-01-12T17:30:00Z", "2027-02-09T17:30:00Z", "2027-03-09T17:30:00Z", "2027-04-13T17:30:00Z"]);
    expect(s.rows.find((r) => r.uid === "atelier@saint-exemple.fr" && r.instance === "2026-10-28T17:00:00Z")!.dtend).toBe("2026-10-28T18:30:00Z");
    expect(s.options).toEqual({ expand: { until: "2027-06-30" } });
    // Fenêtre étroite : seules les occurrences qui y tombent ; les événements simples restent
    const narrow = await sample("agenda.ics", "ics", { expand: { from: "2027-02-01", until: "2027-03-31" } });
    expect(narrow.s.rows.filter((r) => r.uid === "conseil@saint-exemple.fr").map((r) => r.instance)).toEqual(["2027-02-09T17:30:00Z", "2027-03-09T17:30:00Z"]);
    expect(narrow.s.rows.some((r) => r.uid === "concert-2026@saint-exemple.fr")).toBe(true);
  });

  test("chargement complet avec colonnes et conversions ; options refusées avec un message clair", async () => {
    const run = await read({ format: "ics", columns: { uid: {}, titre: { from: "summary" }, debut: { from: "dtstart", transform: "date" }, lieu: { from: "geo", transform: "geojson" }, journee: { from: "all_day", transform: "boolean" } } }, "agenda.ics");
    expect(run.error).toBeUndefined();
    expect(run.rows).toHaveLength(9);
    expect(run.rows[0]).toEqual({ uid: "concert-2026@saint-exemple.fr", titre: "Concert de Noël, chorale & orgue", debut: "2026-12-24T19:30:00Z", lieu: '{"type":"Point","coordinates":[2.3522,48.8566]}', journee: false });
    const noUntil = await read({ format: "ics", sample: "5", options: { expand: {} } }, "agenda.ics");
    expect(noUntil.error).toContain("ics.expand.until est obligatoire");
    const unknown = await read({ format: "ics", sample: "5", options: { develop: true } }, "agenda.ics");
    expect(unknown.error).toBe("Option(s) ics inconnue(s) : develop (connues : expand).");
    const notIcs = await read({ format: "ics", sample: "5" }, "equipements.kml");
    expect(notIcs.error).toContain("pas de BEGIN:VCALENDAR");
  });

  test("ICS compressé en gzip, lu à une adresse", async () => {
    const run = await read({ format: "ics", sample: "50", url: `${origin}/agenda.ics.gz`, allow_internal: true });
    expect(run.error).toBeUndefined();
    expect(run.output.sample.rows).toHaveLength(9);
  });
});

describe.skipIf(!PYTHON)("source-read : XLSX et ODS", () => {
  test("XLSX : feuille par nom, en-tête deviné sous un titre fusionné, dates, heures, formules calculées, fusion, erreurs", async () => {
    const { s, run } = await sample("mesures.xlsx", "xlsx", { sheet: "Mesures 2026" });
    expect(s.details.sheets).toEqual(["Lisez-moi", "Mesures 2026"]);
    expect(s.options).toEqual({ sheet: "Mesures 2026", header: 3 });
    expect(s.fields).toEqual(["Station", "Relevé le", "Heure", "Température (°C)", "Taux", "#6", "#7", "Commentaire"]);
    expect(s.rows[0]).toEqual({ Station: "Région Nord", "Relevé le": "2026-12-09", Heure: "09:00:00", "Température (°C)": 12.5, Taux: 0.25, "#6": 3, "#7": "Nord", Commentaire: "Relevé « manuel »" });
    // A4:A5 fusionnées : la région sur les deux lignes ; formule D4*2 : valeur calculée ; #DIV/0! : null
    expect(s.rows[1]).toEqual({ Station: "Région Nord", "Relevé le": "2026-12-10T16:30:00", Heure: "12:00:00", "Température (°C)": 25, Taux: null, "#6": true, "#7": "Sud", Commentaire: "Capteur remplacé" });
    // Format perso « 0.0" d" » : un nombre, pas une date ; résultat texte d'une formule ; booléen faux
    expect(s.rows[2]["Température (°C)"]).toBe(-3.25);
    expect(s.rows[2]["#6"]).toBe("gel");
    expect(s.rows[3]["#6"]).toBe(false);
    expect(s.rows[3]["Température (°C)"]).toBe(0.001);
    expect(run.output.problems.count).toBe(3); // #DIV/0!, #N/A, formule sans valeur calculée
    expect(run.output.problems.examples.map((e: any) => e.message)).toContain("formule sans valeur calculée");
    expect(run.log).toContain("feuille « Mesures 2026 » (2 feuille(s) dans le classeur), en-tête ligne 3");
  });

  test("XLSX : système de dates 1904, feuille par position, en-tête imposé ou absent", async () => {
    const d1904 = await sample("mesures-1904.xlsx", "xlsx", { sheet: 2 });
    expect(d1904.s.rows[0]["Relevé le"]).toBe("2026-12-09");
    expect(d1904.s.details.date1904).toBe(true);
    const noHeader = await sample("mesures.xlsx", "xlsx", { sheet: 2, header: false });
    // Ligne 1 : le titre, fusionné sur A1:F1, donc répété (sans en-tête, toute ligne est une donnée)
    expect(noHeader.s.rows[0]).toEqual({ "#1": "Mesures de décembre", "#2": "Mesures de décembre", "#3": "Mesures de décembre", "#4": "Mesures de décembre", "#5": "Mesures de décembre", "#6": "Mesures de décembre" });
    expect(noHeader.s.rows[1]["#2"]).toBe("Relevé le");
    const header4 = await sample("mesures.xlsx", "xlsx", { sheet: 2, header: 4 });
    expect(header4.s.fields[0]).toBe("Région Nord");
    const bad = await read({ format: "xlsx", sample: "5", options: { sheet: "Inconnue" } }, "mesures.xlsx");
    expect(bad.error).toBe("xlsx.sheet : pas de feuille « Inconnue ». Feuilles : « Lisez-moi », « Mesures 2026 ».");
    const tooFar = await read({ format: "xlsx", sample: "5", options: { sheet: 9 } }, "mesures.xlsx");
    expect(tooFar.error).toContain("pas de feuille n° 9, le classeur en a 2");
    const wrong = await read({ format: "ods", sample: "5" }, "mesures.xlsx");
    expect(wrong.error).toBe("Ce classeur est au format Excel (.xlsx) : déclarez format: xlsx.");
  });

  test("XLSX lu à une adresse (copie sur le disque de l'étape, retirée), chargement avec conversions", async () => {
    const run = await read({ format: "xlsx", url: `${origin}/mesures.xlsx`, allow_internal: true, options: { sheet: "Mesures 2026" }, columns: { station: { from: "Station" }, jour: { from: '["Relevé le"]', transform: "date" }, temperature: { from: '["Température (°C)"]', transform: "number" } } });
    expect(run.error).toBeUndefined();
    expect(run.rows).toEqual([
      { station: "Région Nord", jour: "2026-12-09", temperature: 12.5 },
      { station: "Région Nord", jour: "2026-12-10T16:30:00", temperature: 25 },
      { station: "Sud", jour: "2026-12-11", temperature: -3.25 },
      { station: "Sud", jour: "2026-12-12", temperature: 0.001 },
      { station: "ok", jour: null, temperature: null },
    ]);
    expect(run.log).toContain("XLSX copié sur le disque de l'étape");
    const leftovers = Bun.spawnSync(["sh", "-c", `ls ${join(scratch, `cas-${counter}`)}`]).stdout.toString();
    expect(leftovers).not.toContain("source-read-");
  });

  test("ODS : deuxième feuille, dates, heures, formule, pourcentage, paragraphes, fusion verticale, lignes répétées", async () => {
    const { s } = await sample("equipements.ods", "ods", { sheet: 2 });
    expect(s.details.sheets).toEqual(["Résumé", "Équipements & lieux"]);
    expect(s.options).toEqual({ sheet: "Équipements & lieux", header: 1 });
    expect(s.rows).toEqual([
      { Lieu: "Médiathèque", Ouverture: "2026-09-01", Horaire: "09:30:00", "Capacité": 120, Accessible: true, Notes: "Fermée le lundi\nWi-Fi  gratuit" },
      { Lieu: "Médiathèque", Ouverture: "2026-09-02T14:00:00", Horaire: null, "Capacité": 35.5, Accessible: false, Notes: 0.15 },
      { Lieu: "Gymnase", Ouverture: null, Horaire: null, "Capacité": 12, Accessible: null, Notes: null },
      { Lieu: "Gymnase", Ouverture: null, Horaire: null, "Capacité": 12, Accessible: null, Notes: null },
    ]);
    const byName = await sample("equipements.ods", "ods", { sheet: "équipements & lieux" });
    expect(byName.s.rows).toHaveLength(4);
  });
});

describe.skipIf(!PYTHON)("source-read : XML, RSS, Atom", () => {
  test("RSS : chemin channel/item déduit de la racine, attributs @, préfixes du document, listes", async () => {
    const { s, run } = await sample("actualites.rss", "xml");
    expect(s.options).toEqual({ records: "channel/item" });
    expect(s.rows).toHaveLength(3);
    expect(s.rows[0]["dc:creator"]).toBe("Service voirie");
    expect(s.rows[0].category).toEqual(["Voirie", "Circulation"]);
    expect(s.rows[0].guid).toEqual({ "@isPermaLink": "false", "#text": "actu-1" });
    expect(s.rows[0]["media:content"]["@url"]).toBe("https://saint-exemple.fr/img/lilas.jpg");
    expect(s.rows[0].description).toBe("<p>La rue sera <b>fermée</b> du 7 au 11 décembre.</p>");
    expect(s.rows[1].title).toBe("Marché de Noël & animations");
    // pubDate RFC 822 → date-heure ISO 8601 UTC (comme un agenda) : l'échantillon y voit un timestamptz
    expect(s.rows[0].pubDate).toBe("2026-12-01T08:00:00Z");
    expect(s.rows[1].pubDate).toBe("2026-12-02T09:30:00Z");
    expect(run.log).toContain("enregistrements « channel/item »");
    const full = await read({ format: "xml", columns: { guid: { from: '["guid"]["#text"]' }, titre: { from: "title" }, auteur: { from: '["dc:creator"]' }, image: { from: '["media:content"]["@url"]' } } }, "actualites.rss");
    expect(full.rows[0]).toEqual({ guid: "actu-1", titre: "Travaux rue des Lilas", auteur: "Service voirie", image: "https://saint-exemple.fr/img/lilas.jpg" });
  });

  test("Atom (espace de noms par défaut), chemin explicite avec un préfixe déclaré par l'option namespaces", async () => {
    const atom = await sample("deliberations.atom", "xml");
    expect(atom.s.options).toEqual({ records: "entry" });
    expect(atom.s.rows[0].link).toEqual({ "@href": "https://saint-exemple.fr/deliberations/2026-45", "@rel": "alternate" });
    const ns = await sample("deliberations.atom", "xml", { records: "/a:feed/a:entry", namespaces: { a: "http://www.w3.org/2005/Atom" } });
    expect(ns.s.rows).toHaveLength(2);
    const other = await sample("deliberations.atom", "xml", { records: "/a:feed/a:entry", namespaces: { a: "urn:autre" } });
    expect(other.s.rows).toHaveLength(0);
  });

  test("chemin deviné pour un XML quelconque en échantillon, exigé à la lecture", async () => {
    const { s } = await sample("equipements.kml", "xml");
    expect(s.details.candidates.length).toBeGreaterThan(0);
    const generic = await read({ format: "xml", columns: { a: {} } }, "randonnee.gpx");
    expect(generic.error).toContain("précisez le chemin des enregistrements (xml.records");
  });
});

describe.skipIf(!PYTHON)("source-read : KML, KMZ, GPX", () => {
  test("KML : Placemark à toute profondeur, dossiers, polygone à trou, MultiGeometry, gx:Track, ExtendedData", async () => {
    const { s } = await sample("equipements.kml", "kml");
    expect(s.rows.map((r) => [r.name, r.folder, r.geometry?.type])).toEqual([
      ["Parc des Tilleuls", "Équipements / Parcs / Nord", "Polygon"],
      ["Square Victor-Hugo", "Équipements / Parcs", "Point"],
      ["Boucle verte", "Équipements / Itinéraires", "LineString"],
      ["Deux arrêts", "Équipements / Itinéraires", "MultiPoint"],
      ["Trace du coureur", "Équipements / Itinéraires", "LineString"],
    ]);
    const parc = s.rows[0];
    expect(parc.geometry.coordinates).toHaveLength(2); // anneau extérieur et trou
    expect(parc.geometry.coordinates[0][0]).toEqual([2.35, 48.85]); // altitude écartée
    expect(parc.geometry.coordinates[1].at(-1)).toEqual([2.352, 48.852]); // anneau fermé
    expect([parc.id, parc.horaires, parc.code, parc.places, parc.style]).toEqual(["parc-1", "8h-20h", "P01", "120", "#vert"]);
    expect([s.rows[2].begin, s.rows[2].end, s.rows[1].when]).toEqual(["2026-04-01", "2026-10-31", "2026-06-01"]);
  });

  test("KMZ : doc.kml de l'archive, géométries chargées par transform geojson", async () => {
    const run = await read({ format: "kmz", columns: { nom: { from: "name" }, geom: { from: "geometry", transform: "geojson" } } }, "equipements.kmz");
    expect(run.error).toBeUndefined();
    expect(run.rows).toHaveLength(5);
    expect(JSON.parse(run.rows[1]!.geom)).toEqual({ type: "Point", coordinates: [2.3412, 48.8601] });
    expect(run.log).toContain("5 Placemark(s) (document doc.kml)");
  });

  test("GPX : points de passage, itinéraire, trace de deux segments ; option kinds", async () => {
    const { s } = await sample("randonnee.gpx", "gpx");
    expect(s.rows.map((r) => [r.kind, r.name, r.geometry.type, r.points ?? null])).toEqual([
      ["wpt", "Sommet", "Point", null],
      ["wpt", "Refuge", "Point", null],
      ["rte", "Accès", "LineString", 3],
      ["trk", "Montée", "MultiLineString", 4],
    ]);
    expect(s.rows[0]).toMatchObject({ ele: 4807, time: "2026-07-14T10:00:00Z", sym: "Summit", geometry: { type: "Point", coordinates: [6.8652, 45.8326] } });
    expect(s.rows[1].url).toBe("https://refuge.example/");
    expect(s.rows[3]).toMatchObject({ start_time: "2026-07-14T06:00:00Z", end_time: "2026-07-14T09:30:00Z" });
    const tracks = await sample("randonnee.gpx", "gpx", { kinds: ["trk"] });
    expect(tracks.s.rows.map((r) => r.kind)).toEqual(["trk"]);
    expect(tracks.s.options).toEqual({ kinds: ["trk"] });
    const bad = await read({ format: "gpx", sample: "5", options: { kinds: ["poi"] } }, "randonnee.gpx");
    expect(bad.error).toContain("gpx.kinds");
    const notGpx = await read({ format: "gpx", sample: "5" }, "actualites.rss");
    expect(notGpx.error).toBe("GPX illisible : la racine du document est <rss>, pas <gpx>.");
  });
});

describe.skipIf(!PYTHON)("source-read : fichiers piégés refusés proprement", () => {
  test("XXE et « billion laughs » : DOCTYPE refusé avant toute entité, en XML comme dans un classeur", async () => {
    for (const file of ["xxe.xml", "billion-laughs.xml"]) {
      const run = await read({ format: "xml", sample: "5" }, file);
      expect(run.exitCode).toBe(1);
      expect(run.error).toContain("XML refusé : déclaration DOCTYPE");
      expect(run.log).not.toContain("root:"); // rien de /etc/passwd
    }
    const xlsx = await read({ format: "xlsx", sample: "5", options: { sheet: 2 } }, "xxe.xlsx");
    expect(xlsx.error).toContain("XLSX refusé : déclaration DOCTYPE");
  });

  test("archive piégée (taux de compression) et archive à 10 000 entrées et plus", async () => {
    const started = Date.now();
    const bomb = await read({ format: "xlsx", sample: "5", options: { sheet: 2 } }, "bombe.xlsx");
    expect(bomb.error).toMatch(/Archive refusée : « xl\/worksheets\/sheet2\.xml » est compressé \d+ fois \(200 au plus\)/);
    expect(Date.now() - started).toBeLessThan(10000); // refusée sans décompresser
    const entries = await read({ format: "kmz", sample: "5" }, "entrees.kmz");
    expect(entries.error).toBe("Archive refusée : 10002 entrées (10000 au plus).");
    const notZip = await read({ format: "xlsx", sample: "5" }, "agenda.ics");
    expect(notZip.error).toBe("XLSX illisible : ce n'est pas une archive zip valide.");
  });
});

describe.skipIf(!PYTHON)("source-read : mode échantillon", () => {
  test("borné en lignes, sans fichier ni base ; « load » ignoré ; anciens formats aussi", async () => {
    const two = await read({ format: "ics", sample: "2", load: "abc" }, "agenda.ics");
    expect(two.output.sample.rows).toHaveLength(2);
    expect(two.output.sample.complete).toBe(false);
    expect(two.rows).toEqual([]); // pas de rows.jsonl
    expect(two.log).toContain("« load » ignoré pour un échantillon");
    const bad = await read({ format: "ics", sample: "0" }, "agenda.ics");
    expect(bad.error).toContain("« sample » est un nombre de lignes (1 à 1000)");
    const dir = join(scratch, "csv-sample");
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(fixtures, "petit.csv"), "id;nom;\n1;Alpha;x\n2;Bêta;y\n");
    const csv = await sample("petit.csv", "csv");
    expect(csv.s.rows).toEqual([{ id: "1", nom: "Alpha", "#3": "x" }, { id: "2", nom: "Bêta", "#3": "y" }]);
    expect(csv.s.details.csv).toEqual({ delimiter: ";" });
  });

  test("sans sortie gardée, aucune adresse n'est lue, en échantillon comme en lecture", async () => {
    // La garde des adresses est dans poad-egress (test/source-read-guard.test.ts)
    const run = await read({ format: "ics", sample: "5", url: `${origin}/agenda.ics` });
    expect(run.error).toContain("Pas de sortie gardée");
  });
});
