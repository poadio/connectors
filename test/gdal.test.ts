// gdal : validation des paramètres, garde des adresses, archives, masquage (Python 3 de la machine, bibliothèque
// standard : les modules gdalstep/ n'importent pas GDAL), puis le vrai script dans l'image GDAL de la fiche face à un
// faux poad (sauté sans Docker ou sans l'image).
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { mkdtempSync, readFileSync, rmSync, mkdirSync, existsSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const ROOT = join(import.meta.dir, "..");
const DIR = join(ROOT, "connectors", "gdal");
const PYTHON = Bun.which("python3");
const IMAGE = JSON.parse(readFileSync(join(DIR, "fiche.json"), "utf8")).image as string;

/** Exécute du Python avec gdalstep importable ; `code` écrit un JSON sur stdout */
async function py(code: string, env: Record<string, string> = {}): Promise<any> {
  const prelude = `import json, os, sys\nsys.path.insert(0, ${JSON.stringify(DIR)})\nfrom gdalstep import params, guard, archive, step, tools\n`;
  const child = Bun.spawn([PYTHON!, "-I", "-c", prelude + code], { env: { PATH: process.env.PATH ?? "", ...env }, stdout: "pipe", stderr: "pipe" });
  const [out, err, exit] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
  if (exit !== 0) throw new Error(err);
  return JSON.parse(out);
}

/** Valide `fn(params)` avec les variables données ; rend la valeur ou { error } */
const check = (fn: string, env: Record<string, string>) =>
  py(`try:\n    print(json.dumps({"ok": ${fn}}))\nexcept step.Failure as e:\n    print(json.dumps({"error": str(e)}))`, env);

describe.skipIf(!PYTHON)("gdal : paramètres", () => {
  test("filtre where : expressions simples acceptées", async () => {
    for (const w of ["insee_dep = '30' AND population > 1000", "nom LIKE 'Saint%' OR code IN ('1', '2')", "date_crue IS NOT NULL", "NOT (n BETWEEN 1 AND 3)", "\"Nom commune\" = 'Alès'", "haut_nat >= 1.5e0"]) {
      expect(await check(`params.where("where", "W")`, { W: w })).toEqual({ ok: w });
    }
  });
  test("filtre where : point-virgule, commentaire, fonction, sous-requête, caractères refusés", async () => {
    const cases: [string, RegExp][] = [
      ["1=1; drop table x", /point-virgule/],
      ["1=1 -- x", /commentaire/],
      ["pg_read_file('/etc/passwd') = ''", /appel de fonction/],
      ["n in (select id from t)", /mot refusé « select »/],
      ["id = 1 union all", /mot refusé « union »/],
      ["a::text = 'x'", /caractère refusé « : »/],
      ["(a = 1", /parenthèses non fermées/],
      ["a = 1)", /parenthèse fermante/],
    ];
    for (const [w, re] of cases) {
      const r = await check(`params.where("where", "W")`, { W: w });
      expect(r.error).toMatch(re);
    }
  });
  test("SRS : autorité:code seulement, jamais de chaîne PROJ ni de WKT", async () => {
    expect(await check(`params.srs("t_srs", "S")`, { S: "epsg:4326" })).toEqual({ ok: "EPSG:4326" });
    expect(await check(`params.srs("t_srs", "S")`, { S: "IGNF:LAMB93" })).toEqual({ ok: "IGNF:LAMB93" });
    for (const s of ["+proj=longlat +nadgrids=@/proc/self/environ", "GEOGCS[\"x\"]", "/vsicurl/http://x/a.prj", "EPSG:4326 -overwrite"]) {
      expect((await check(`params.srs("t_srs", "S")`, { S: s })).error).toMatch(/autorité:code/);
    }
  });
  test("tables : schéma.table en minuscules, schémas système refusés", async () => {
    expect(await check(`params.table("table", "T")`, { T: "communes" })).toEqual({ ok: ["public", "communes"] });
    expect(await check(`params.table("table", "T")`, { T: "geo.reperes_crue" })).toEqual({ ok: ["geo", "reperes_crue"] });
    for (const [t, re] of [["auth.users", /schéma système/], ["_poad.credentials", /schéma système/], ["pg_temp.x", /schéma système/], ["Public.X", /minuscules/], ["a.b.c", /minuscules/], ["x;drop", /minuscules/]] as [string, RegExp][]) {
      expect((await check(`params.table("table", "T")`, { T: t })).error).toMatch(re);
    }
  });
  test("couches et colonnes : ni option, ni autre source", async () => {
    expect((await check(`params.plain_name("layer", os.environ["L"])`, { L: "-sql" })).error).toMatch(/sans « - » au début/);
    expect((await check(`params.plain_name("layer", os.environ["L"])`, { L: "/vsicurl/http://x" })).error).toMatch(/pas une source/);
    expect((await check(`params.plain_name("layer", os.environ["L"])`, { L: "PG:dbname=x" })).error).toMatch(/pas une source/);
    expect(await check(`params.column_list("select", "C")`, { C: "nom, insee_com" })).toEqual({ ok: ["nom", "insee_com"] });
  });
  test("emprise, résolution, nombres bornés, choix", async () => {
    expect(await check(`params.bbox("bbox", "B")`, { B: "3.5,43.5,4.5,44.5" })).toEqual({ ok: [3.5, 43.5, 4.5, 44.5] });
    expect((await check(`params.bbox("bbox", "B")`, { B: "4,43,3,44" })).error).toMatch(/xmin doit être inférieur/);
    expect((await check(`params.bbox("bbox", "B")`, { B: "1,2,nan,4" })).error).toMatch(/4 nombres/);
    expect(await check(`params.resolution("resolution", "R")`, { R: "10" })).toEqual({ ok: [10, 10] });
    expect((await check(`params.integer("max_input_mb", "M", params.MAX_INPUT_MB)`, { M: "99999" })).error).toMatch(/entier de 1 à 4096/);
    expect((await check(`params.choice("format", "F", tuple(params.VECTOR_FORMATS))`, { F: "geoparquet" })).error).toMatch(/valeur inconnue/);
  });
  test("fichiers : chemin sous /files/in, nom de fichier produit", async () => {
    const dir = mkdtempSync(join(tmpdir(), "gdal-in-"));
    mkdirSync(join(dir, "a"));
    await Bun.write(join(dir, "a", "x.zip"), "PK");
    try {
      expect((await check(`params.input_path(os.environ["I"])`, { I: "a/x.zip", POAD_FILES_IN: dir })).ok).toEndWith("/a/x.zip");
      expect((await check(`params.input_path(os.environ["I"])`, { I: "../etc/passwd", POAD_FILES_IN: dir })).error).toMatch(/refusé/);
      expect((await check(`params.input_path(os.environ["I"])`, { I: "a/y.zip", POAD_FILES_IN: dir })).error).toMatch(/Fichiers reçus : a\/x.zip/);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
    expect(await check(`params.output_name("output", "communes", (".gpkg",), "x")`, {})).toEqual({ ok: "communes.gpkg" });
    expect(await check(`params.output_name("output", None, (".shp.zip",), "repère crue")`, {})).toEqual({ ok: "rep_re_crue.shp.zip" });
    expect((await check(`params.output_name("output", "../x", (".gpkg",), "x")`, {})).error).toMatch(/nom de fichier refusé/);
  });
});

describe.skipIf(!PYTHON)("gdal : garde des adresses", () => {
  test("adresses internes refusées (IPv4, IPv6, ::ffff:, NAT64), publiques acceptées", async () => {
    const internal = ["127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "::1", "fe80::1", "fd00::1", "::ffff:10.0.0.1", "64:ff9b::a00:1", "64:ff9b:1::34d3:40a5"];
    const pub = ["8.8.8.8", "52.211.64.165", "2001:4860:4860::8888", "64:ff9b::34d3:40a5"];
    const r = await py(`print(json.dumps({"i": [guard.is_internal_ip(a) for a in ${JSON.stringify(internal)}], "p": [guard.is_internal_ip(a) for a in ${JSON.stringify(pub)}]}))`);
    expect(r.i.every(Boolean)).toBe(true);
    expect(r.p.some(Boolean)).toBe(false);
  });
  test("noms : engine, localhost, .svc, hôte de POAD_STEP_URL, projets poad hébergés (poad.io, poad.app, poad.dev)", async () => {
    const r = await py(
      `out = []\nfor h in ["engine", "localhost", "x.svc.cluster.local", "gw.poad.test", "abc.poad.io", "abc.app.poad.io", "poad.io", "abc.poad.app", "cerema---abc.poad.app", "abc--recette.poad.dev", "db.poad.dev", "carto.smmar.fr", "poad.application.fr"]:\n    try:\n        guard.resolve_public(h, 443)\n        out.append("ok")\n    except step.Failure as e:\n        out.append(str(e)[:20])\nprint(json.dumps(out))`,
      { POAD_STEP_URL: "http://gw.poad.test:8000/flows/v1/steps/s" },
    );
    expect(r.slice(0, 4).every((m: string) => m.startsWith("Adresse interne"))).toBe(true);
    expect(r.slice(4, 11).every((m: string) => m.startsWith("Adresse refusée"))).toBe(true);
  });
  test("un nom qui résout vers une adresse interne est refusé (pas de rebinding : l'adresse vérifiée est rendue)", async () => {
    const r = await py(`
import socket
answers = {"mix.exemple.org": ["52.211.64.165", "10.0.0.1"], "ok.exemple.org": ["52.211.64.165"]}
socket.getaddrinfo = lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (x, port)) for x in answers[host]]
out = []
for h in answers:
    try:
        out.append(guard.resolve_public(h, 443))
    except step.Failure:
        out.append("refus")
print(json.dumps(out))`);
    expect(r).toEqual(["refus", "52.211.64.165"]);
  });
});

describe.skipIf(!PYTHON)("gdal : archives et masquage", () => {
  test("ZIP : jeu de données choisi, plusieurs refusés sans inner_path, chemin hors archive refusé, bombe refusée", async () => {
    const dir = mkdtempSync(join(tmpdir(), "gdal-zip-"));
    try {
      const r = await py(`
import zipfile
d = ${JSON.stringify(dir)}
with zipfile.ZipFile(d + "/un.zip", "w") as z:
    for n in ("c/COMMUNE.shp", "c/COMMUNE.dbf", "c/COMMUNE.shx", "c/COMMUNE.prj", "lisezmoi.txt"):
        z.writestr(n, "x")
with zipfile.ZipFile(d + "/deux.zip", "w") as z:
    z.writestr("a.shp", "x"); z.writestr("b.gpkg", "x")
with zipfile.ZipFile(d + "/bombe.zip", "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("a.geojson", b"0" * (50 << 20))
out = []
for name, inner in (("un.zip", None), ("deux.zip", None), ("deux.zip", "b.gpkg"), ("deux.zip", "../x"), ("bombe.zip", None)):
    try:
        out.append(archive.gdal_path(d + "/" + name, "vector", inner)[0].replace(d, ""))
    except step.Failure as e:
        out.append(str(e)[:120])
print(json.dumps(out))`);
      expect(r[0]).toBe("/vsizip//un.zip/c/COMMUNE.shp");
      expect(r[1]).toMatch(/plusieurs jeux de données/);
      expect(r[2]).toBe("/vsizip//deux.zip/b.gpkg");
      expect(r[3]).toMatch(/chemin refusé/);
      expect(r[4]).toMatch(/décompresse/);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
  test("ZIP sans inner_path : une entrée de nom piégé (.., absolu, \\, contrôle) n'est jamais choisie (audit n°38)", async () => {
    const dir = mkdtempSync(join(tmpdir(), "gdal-zip-"));
    try {
      const r = await py(`
import zipfile
d = ${JSON.stringify(dir)}
out = []
for evil in ("../../etc/x.shp", "/abs/x.csv", "a\\\\..\\\\x.gpkg", "a/../b.geojson", "x\\x01.csv", "z/../../w.gdb/a"):
    with zipfile.ZipFile(d + "/p.zip", "w") as z:
        zi = zipfile.ZipInfo("tmp"); zi.filename = evil
        z.writestr(zi, "x")
    try:
        out.append(archive.gdal_path(d + "/p.zip", "vector", None)[0].replace(d, ""))
    except step.Failure as e:
        out.append(str(e)[:40])
with zipfile.ZipFile(d + "/q.zip", "w") as z:
    zi = zipfile.ZipInfo("tmp"); zi.filename = "../evil.shp"; z.writestr(zi, "x")
    z.writestr("bon/ok.shp", "x")
out.append(archive.gdal_path(d + "/q.zip", "vector", None)[0].replace(d, ""))
print(json.dumps(out))`);
      for (const x of r.slice(0, 6)) expect(x).toMatch(/^Aucune couche lisible/);
      expect(r[6]).toBe("/vsizip//q.zip/bon/ok.shp");
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
  test("masquage : mot de passe, jeton, JWT, query string, valeur de PGPASSWORD", async () => {
    const r = await py(
      `print(json.dumps([step.mask(t) for t in ["password=abc host=db", "Authorization: Bearer abc.def", "https://x.org/a.zip?token=s3cr3t", "FATAL: auth failed motdepasse-du-role", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"]]))`,
      { PGPASSWORD: "motdepasse-du-role" },
    );
    expect(r.join("\n")).not.toMatch(/abc|s3cr3t|motdepasse-du-role|eyJhbGci/);
  });
  test("environnement de GDAL : réseau coupé, PG* seulement à la demande, rien d'hérité", async () => {
    const r = await py(`print(json.dumps([tools.hardened_env(False), tools.hardened_env(True)]))`, { PGHOST: "db", PGPASSWORD: "x", GDAL_HTTP_PROXY: "", CPL_DEBUG: "ON", GEO_URL: "http://x" });
    expect(r[0].PGPASSWORD).toBeUndefined();
    expect(r[0].CPL_DEBUG).toBeUndefined();
    expect(r[0].CPL_VSIL_CURL_ALLOWED_EXTENSIONS).toBe(".poad-reseau-interdit");
    expect(r[0].GDAL_HTTP_PROXY).toBe("http://127.0.0.1:9");
    expect(r[0].PROJ_NETWORK).toBe("OFF");
    expect(r[0].GDAL_SKIP).toContain("VRT");
    expect(r[1].PGPASSWORD).toBe("x");
  });
});

describe.skipIf(!PYTHON)("gdal : rappel de l'étape", () => {
  test("résultat envoyé à l'engine en direct, jamais par le proxy de la sortie (jeton de l'étape)", async () => {
    const seen: string[] = [];
    const proxy = Bun.serve({ port: 0, fetch: (r) => (seen.push("proxy " + r.url), new Response("")) });
    const engine = Bun.serve({ port: 0, fetch: (r) => (seen.push("engine " + new URL(r.url).pathname + " " + r.headers.get("authorization")), new Response("{}")) });
    try {
      await py(`step.send_output({"ok": True})\nprint("1")`, {
        POAD_STEP_URL: `http://127.0.0.1:${engine.port}/step`,
        POAD_STEP_TOKEN: "jeton-etape",
        HTTP_PROXY: `http://127.0.0.1:${proxy.port}`,
        http_proxy: `http://127.0.0.1:${proxy.port}`,
      });
      expect(seen).toEqual(["engine /step/result Bearer jeton-etape"]);
    } finally {
      proxy.stop(true);
      engine.stop(true);
    }
  });
});

// --- Erreurs lisibles (gdal 1.2.1) : messages bruts réels de GDAL 3.13.3 (image de la fiche) en entrée -------------

/** errors.explain sur des messages bruts, avec des alias (chemin interne → nom connu) ; rend [[code, message], …] */
const explain = (raws: string[], aliases: [string, string][] = []) =>
  py(`from gdalstep import errors\nfor a, b in ${JSON.stringify(aliases)}:\n    errors.alias(a, b)\nprint(json.dumps([list(errors.explain(r)) for r in json.loads(os.environ["RAWS"])]))`, { RAWS: JSON.stringify(raws) });

describe.skipIf(!PYTHON)("gdal : erreurs lisibles", () => {
  const W = "/work/gdal-prkglly2/src";
  test("faux.zip (retour murex) : archive illisible, nom de l'objet, sans chemin interne ni conseil « Changing the filename »", async () => {
    const raw = `gdalinfo a échoué : ERROR 4: \`${W}/faux.zip' not recognized as being in a supported file format. Changing the filename to /vsizip/${W}/faux.zip may help it to be recognized.`;
    const [[code, message]] = await explain([raw], [[`${W}/faux.zip`, "depots/u1/faux.zip"]]);
    expect(code).toBe("archive");
    expect(message).toBe("Archive illisible : « depots/u1/faux.zip » n'est pas une archive ZIP valide (fichier abîmé, incomplet, vide, ou d'un autre format renommé).");
    // Sans alias déclaré : le nom du fichier seul, jamais /work
    const [[code2, bare]] = await explain([raw]);
    expect(code2).toBe("archive");
    expect(bare).toContain("« faux.zip »");
    for (const m of [message, bare]) expect(m).not.toMatch(/\/work|\/vsi|Changing the filename|ERROR/);
  });
  test("format non reconnu, vecteur ou raster", async () => {
    const r = await explain([
      `ogrinfo a échoué : ERROR 4: \`${W}/casse.geojson' not recognized as being in a supported file format.`,
      `gdal_translate a échoué : ERROR 4: \`${W}/pts.geojson' not recognized as being in a supported file format.`,
    ], [[`${W}/casse.geojson`, "telecharger/casse.geojson"]]);
    expect(r[0]).toEqual(["format", expect.stringMatching(/^Format non reconnu : « telecharger\/casse\.geojson » n'est pas un fichier géographique lisible par l'étape \(formats lus : Shapefile, GeoPackage/)]);
    expect(r[1]).toEqual(["format", expect.stringMatching(/^Format non reconnu : « pts\.geojson » n'est pas un raster lisible/)]);
  });
  test("système de coordonnées inconnu", async () => {
    const r = await explain([
      "ogr2ogr a échoué : ERROR 1: PROJ: internal_proj_create_from_database: crs not found: EPSG:999999; ERROR 1: Failed to process SRS definition: EPSG:999999",
      "ogr2ogr a échoué : ERROR 1: PROJ: internal_proj_create_from_database: crs not found: IGNF:NIMPORTE; ERROR 1: Failed to process SRS definition: IGNF:NIMPORTE",
    ]);
    expect(r[0]).toEqual(["crs", "Système de coordonnées inconnu : EPSG:999999. Donnez un code connu, par exemple EPSG:2154 (Lambert 93) ou EPSG:4326 (WGS 84)."]);
    expect(r[1][0]).toBe("crs");
    expect(r[1][1]).toContain("IGNF:NIMPORTE");
  });
  test("géométrie incompatible : FlatGeobuf, Shapefile", async () => {
    const r = await explain([
      "ogr2ogr a échoué : ERROR 1: ICreateFeature: Mismatched geometry type. Feature geometry type is Polygon, expected layer geometry type is Point; ERROR 1: Unable to write feature 0 from layer poly.; ERROR 1: Terminating translation prematurely after failed",
      "ogr2ogr a échoué : ERROR 1: Attempt to write non-point (POLYGON) geometry to point shapefile.; ERROR 1: Unable to write feature 0 from layer poly.; ERROR 1: Terminating translation prematurely after failed",
    ]);
    expect(r[0]).toEqual(["geometry", "Géométrie incompatible : un objet de type polygone ne va pas dans une couche de type point. Choisissez « geometry_type » (auto, keep, ou le type voulu)."]);
    expect(r[1]).toEqual(["geometry", "Géométrie incompatible : un objet de type polygone ne va pas dans un Shapefile de type point. Choisissez « geometry_type » (auto, keep, ou le type voulu)."]);
  });
  test("fichier introuvable : .shx absent d'un Shapefile zippé (sans « Set SHAPE_RESTORE_SHX… »), fichier, /vsigzip/", async () => {
    const r = await explain([
      `ogrinfo a échoué : ERROR 4: Unable to open /vsizip/${W}/sansshx.zip/communes.shx or /vsizip/${W}/sansshx.zip/communes.SHX. Set SHAPE_RESTORE_SHX config option to YES to restore or create it.`,
      `ogrinfo a échoué : ERROR 4: ${W}/absent.gpkg: No such file or directory`,
      `gdalinfo a échoué : ERROR 4: \`/vsigzip/${W}/b.tif.gz' does not exist in the file system, and is not recognized as a supported dataset name.`,
    ], [[`${W}/sansshx.zip`, "envoi/communes.zip"]]);
    expect(r[0]).toEqual(["not_found", "Shapefile incomplet : « envoi/communes.zip/communes.shx » est introuvable (un Shapefile a besoin de ses fichiers .shp, .shx et .dbf)."]);
    expect(r[1]).toEqual(["not_found", "Fichier introuvable : « absent.gpkg »."]);
    expect(r[2]).toEqual(["not_found", "Fichier introuvable : « b.tif.gz »."]);
  });
  test("couche absente ; le reste garde le message de GDAL, nettoyé (adresse sans query string, sans conseil)", async () => {
    const r = await explain([
      "ogrinfo a échoué : ERROR 1: Couldn't fetch requested layer absente.",
      "ogr2ogr a échoué : ERROR 1: Cannot write to /vsicurl/https://depot.example.org/c/a.gpkg?X-Amz-Signature=abc123&X-Amz-Credential=AKIA: read-only file system. You may want to use -skipfailures.",
    ], [["/work/gdal-x/out/a.gpkg", "a.gpkg"]]);
    expect(r[0]).toEqual(["layer_missing", "Couche « absente » introuvable dans la source."]);
    expect(r[1]).toEqual(["gdal", "GDAL : Cannot write to https://depot.example.org/c/a.gpkg: read-only file system."]);
  });
  test("ligne debug : message brut avec le chemin interne, sans query string ni secret", async () => {
    const r = await py(`from gdalstep import errors\nprint(json.dumps(errors.detail(os.environ["RAW"])))`, {
      RAW: "ogr2ogr a échoué : ERROR 1: /vsicurl/https://depot.example.org/a.zip?X-Amz-Signature=abc123 password=motdepasse /work/gdal-x/src/a.zip",
      PGPASSWORD: "motdepasse",
    });
    expect(r).toBe("ogr2ogr a échoué : ERROR 1: /vsicurl/https://depot.example.org/a.zip password=*** /work/gdal-x/src/a.zip");
  });
});

// --- Le vrai script dans l'image de la fiche ---------------------------------------------------------------------

const DOCKER = Bun.which("docker") && Bun.spawnSync(["docker", "image", "inspect", IMAGE]).exitCode === 0;

describe.skipIf(!DOCKER)("gdal : dans l'image GDAL", () => {
  let server: ReturnType<typeof Bun.serve>;
  let results: any[] = [];
  let objectCalls: string[] = [];
  let work = "";
  beforeAll(() => {
    work = mkdtempSync(join(tmpdir(), "gdal-run-"));
    mkdirSync(join(work, "in", "prep"), { recursive: true });
    server = Bun.serve({
      port: 0,
      hostname: "0.0.0.0",
      async fetch(req) {
        // Fichier envoyé (GET …/object, jeton de l'étape) : le Shapefile zippé préparé plus bas
        if (req.method === "GET" && new URL(req.url).pathname.endsWith("/s1/object")) {
          objectCalls.push(req.headers.get("authorization") ?? "");
          return existsSync(join(work, "in", "prep", "reperes.zip")) ? new Response(Bun.file(join(work, "in", "prep", "reperes.zip"))) : new Response("absent", { status: 404 });
        }
        if (req.method === "POST") results.push(await req.json());
        return Response.json({});
      },
    });
    // Un Shapefile zippé en Lambert 93, produit par GDAL dans l'image
    const geojson = JSON.stringify({ type: "FeatureCollection", features: [
      { type: "Feature", properties: { nom: "Nîmes", n: 1 }, geometry: { type: "Point", coordinates: [810000, 6302000] } },
      { type: "Feature", properties: { nom: "Alès", n: 2 }, geometry: { type: "Point", coordinates: [785000, 6337000] } },
    ] });
    Bun.write(join(work, "pts.geojson"), geojson);
  });
  afterAll(() => {
    server.stop(true);
    rmSync(work, { recursive: true, force: true });
  });

  const step = async (env: Record<string, string>) => {
    results = [];
    rmSync(join(work, "out"), { recursive: true, force: true });
    mkdirSync(join(work, "out"), { mode: 0o777 });
    const args = Object.entries(env).flatMap(([k, v]) => ["-e", `${k}=${v}`]);
    const child = Bun.spawn(
      ["docker", "run", "--rm", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--tmpfs", "/work:rw,exec,size=256m", "-w", "/work",
        "--add-host", "host.docker.internal:host-gateway",
        "-v", `${join(DIR, "run.py")}:/poad/run.sh:ro`, "-v", `${join(DIR, "gdalstep")}:/poad/gdalstep:ro`, "-v", `${join(work, "in")}:/files/in:ro`, "-v", `${join(work, "out")}:/files/out`,
        "-e", `POAD_STEP_URL=http://host.docker.internal:${server.port}/flows/v1/steps/s1`, "-e", "POAD_STEP_TOKEN=jeton-de-test", "-e", "POAD_WORKDIR=/work",
        "-e", "POAD_FILES_IN=/files/in", "-e", "POAD_FILES_OUT=/files/out", ...args, IMAGE, "python3", "-I", "-u", "/poad/run.sh"],
      { stdout: "pipe", stderr: "pipe" },
    );
    const [out, err, exit] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
    return { exit, log: out + err, result: results[0], files: existsSync(join(work, "out")) ? readdirSync(join(work, "out")) : [] };
  };

  test("préparation : Shapefile zippé en EPSG:2154", async () => {
    const p = Bun.spawnSync(["docker", "run", "--rm", "-v", `${work}:/d`, IMAGE, "sh", "-c",
      "ogr2ogr -a_srs EPSG:2154 -f 'ESRI Shapefile' /tmp/reperes.shp /d/pts.geojson && cd /tmp && python3 -c \"import zipfile,glob;z=zipfile.ZipFile('/d/in/prep/reperes.zip','w');[z.write(f) for f in glob.glob('reperes.*')];z.close()\""]);
    expect(p.exitCode).toBe(0);
  }, 60_000);

  test("convert : Shapefile zippé 2154 → GeoPackage 4326, résultat et fichier", async () => {
    const r = await step({ GEO_OPERATION: "convert", GEO_INPUT: "prep/reperes.zip", GEO_FORMAT: "gpkg", GEO_T_SRS: "EPSG:4326", GEO_OUTPUT: "reperes" });
    expect(r.exit).toBe(0);
    expect(r.files).toEqual(["reperes.gpkg"]);
    expect(r.result.output.features).toBe(2);
    expect(r.result.output.epsg).toBe(4326);
    expect(r.result.output.extent[0]).toBeGreaterThan(3);
    expect(r.log).toContain("ogr2ogr terminé");
    expect(r.log).not.toContain("jeton-de-test");
  }, 60_000);

  test("un GeoPackage à deux couches nommées : layer_name, puis append_to d'une étape précédente", async () => {
    const first = await step({ GEO_OPERATION: "convert", GEO_INPUT: "prep/reperes.zip", GEO_FORMAT: "gpkg", GEO_T_SRS: "EPSG:4326", GEO_OUTPUT: "livrable", GEO_LAYER_NAME: "reperes_wgs84" });
    expect(first.exit).toBe(0);
    expect(first.result.output.layers.map((l: any) => l.name)).toEqual(["reperes_wgs84"]);
    // Le fichier de l'étape précédente, tel que l'exécuteur le dépose sous /files/in/<étape>/
    mkdirSync(join(work, "in", "conv"), { recursive: true });
    Bun.write(join(work, "in", "conv", "livrable.gpkg"), Bun.file(join(work, "out", "livrable.gpkg")));
    await Bun.sleep(50);
    const second = await step({ GEO_OPERATION: "convert", GEO_INPUT: "prep/reperes.zip", GEO_FORMAT: "gpkg", GEO_APPEND_TO: "conv/livrable.gpkg", GEO_LAYER_NAME: "reperes_l93", GEO_WHERE: "n = 2" });
    expect(second.exit).toBe(0);
    expect(second.files).toEqual(["livrable.gpkg"]);
    const layers = second.result.output.layers.map((l: any) => [l.name, l.features, l.epsg]).sort();
    expect(layers).toEqual([["reperes_l93", 1, 2154], ["reperes_wgs84", 2, 4326]]);
    expect(second.log).toContain("ajout à livrable.gpkg");
    // Même nom de couche : refus clair par défaut, remplacée avec layer_mode overwrite
    const clash = await step({ GEO_OPERATION: "convert", GEO_INPUT: "prep/reperes.zip", GEO_FORMAT: "gpkg", GEO_APPEND_TO: "conv/livrable.gpkg", GEO_LAYER_NAME: "reperes_wgs84" });
    expect(clash.exit).toBe(1);
    expect(clash.result.error.message).toMatch(/déjà la couche « reperes_wgs84 ».*layer_mode overwrite/);
    expect(clash.files).toEqual([]);
    const over = await step({ GEO_OPERATION: "convert", GEO_INPUT: "prep/reperes.zip", GEO_FORMAT: "gpkg", GEO_APPEND_TO: "conv/livrable.gpkg", GEO_LAYER_NAME: "reperes_wgs84", GEO_LAYER_MODE: "overwrite", GEO_WHERE: "n = 1" });
    expect(over.exit).toBe(0);
    expect(over.result.output.layers.find((l: any) => l.name === "reperes_wgs84").features).toBe(1);
    // Couche source absente : le message nomme les couches de la source
    const absent = await step({ GEO_OPERATION: "convert", GEO_INPUT: "conv/livrable.gpkg", GEO_FORMAT: "gpkg", GEO_LAYER: "absente" });
    expect(absent.exit).toBe(1);
    expect(absent.result.error.message).toMatch(/Couche « absente » introuvable. Couches de la source : reperes_wgs84\./);
    // Hors GeoPackage, ou vers une table : refusé avant toute lecture
    const geojson = await step({ GEO_OPERATION: "convert", GEO_INPUT: "prep/reperes.zip", GEO_FORMAT: "geojson", GEO_APPEND_TO: "conv/livrable.gpkg" });
    expect(geojson.result.error.message).toMatch(/GeoPackage/);
    const table = await step({ GEO_OPERATION: "convert", GEO_INPUT: "prep/reperes.zip", GEO_DESTINATION: "table", GEO_TABLE: "public.x", GEO_LAYER_NAME: "y", PGHOST: "nulle-part" });
    expect(table.result.error.message).toMatch(/« layer_name » ne sert qu'avec une destination fichier/);
  }, 120_000);

  test("info : couches, champs, SRS 2154 dans la sortie", async () => {
    const r = await step({ GEO_OPERATION: "info", GEO_INPUT: "prep/reperes.zip" });
    expect(r.exit).toBe(0);
    const layer = r.result.output.info.layers[0];
    expect(layer.features).toBe(2);
    expect(layer.epsg).toBe(2154);
    expect(layer.fields.map((f: any) => f.name)).toEqual(["nom", "n"]);
  }, 60_000);

  test("info : fichier envoyé (object) lu auprès de poad avec le jeton de l'étape", async () => {
    objectCalls = [];
    const r = await step({ GEO_OPERATION: "info", GEO_OBJECT: "poad-sources/reperes/reperes.zip" });
    expect(r.exit).toBe(0);
    expect(objectCalls).toEqual(["Bearer jeton-de-test"]);
    expect(r.result.output.info.layers[0].features).toBe(2);
    expect(r.log).toContain("objet poad-sources/reperes/reperes.zip");
    const other = await step({ GEO_OPERATION: "info", GEO_OBJECT: "depots/u1/reperes.zip" });
    expect(other.exit).toBe(0);
    const bad = await step({ GEO_OPERATION: "info", GEO_OBJECT: "poad-sources/../x" });
    expect(bad.exit).toBe(1);
    expect(bad.result.error.message).toMatch(/<bucket>\/<chemin>/);
  }, 60_000);

  test("GDAL ne sort pas sur le réseau, même par /vsicurl/", async () => {
    const p = Bun.spawnSync(["docker", "run", "--rm", "-v", `${DIR}:/c:ro`, IMAGE, "python3", "-I", "-c",
      "import sys,subprocess;sys.path.insert(0,'/c');from gdalstep import tools;r=subprocess.run(['ogrinfo','-so','/vsicurl/https://raw.githubusercontent.com/OSGeo/gdal/master/autotest/ogr/data/poly.shp'],env=tools.hardened_env(),capture_output=True,timeout=60);print(r.returncode)"]);
    expect(p.stdout.toString().trim()).toBe("1");
  }, 90_000);

  test("faux.zip : erreur lisible et code rendus à poad, message brut sur une ligne debug", async () => {
    Bun.write(join(work, "in", "prep", "faux.zip"), "ceci n'est pas une archive\n");
    await Bun.sleep(50);
    const r = await step({ GEO_OPERATION: "info", GEO_INPUT: "prep/faux.zip" });
    expect(r.exit).toBe(1);
    expect(r.result.error).toEqual({ code: "archive", message: "Archive illisible : « prep/faux.zip » n'est pas une archive ZIP valide (fichier abîmé, incomplet, vide, ou d'un autre format renommé)." });
    expect(r.log).toContain("erreur code=archive : Archive illisible : « prep/faux.zip »");
    expect(r.log).toMatch(/\[debug\] gdal brut \(code=archive\) : gdalinfo a échoué : ERROR 4: `\/work\/gdal-[^/]+\/src\/faux\.zip' not recognized/);
    const sansZip = await step({ GEO_OPERATION: "convert", GEO_INPUT: "prep/faux.zip", GEO_FORMAT: "gpkg", GEO_T_SRS: "EPSG:999999" });
    expect(sansZip.result.error.code).toBe("archive");
    const crs = await step({ GEO_OPERATION: "convert", GEO_INPUT: "prep/reperes.zip", GEO_FORMAT: "gpkg", GEO_T_SRS: "EPSG:999999" });
    expect(crs.result.error).toEqual({ code: "crs", message: expect.stringMatching(/^Système de coordonnées inconnu : EPSG:999999\./) });
    expect(crs.files).toEqual([]);
  }, 90_000);

  test("paramètre invalide : échec clair rendu à poad, aucun fichier", async () => {
    const r = await step({ GEO_OPERATION: "convert", GEO_INPUT: "prep/reperes.zip", GEO_FORMAT: "gpkg", GEO_WHERE: "1=1; drop table x" });
    expect(r.exit).toBe(1);
    expect(r.result.error.message).toMatch(/point-virgule/);
    expect(r.files).toEqual([]);
  }, 60_000);

  test("adresse interne refusée avant toute requête (seconde barrière, devant la sortie)", async () => {
    const r = await step({ GEO_OPERATION: "info", GEO_URL: "http://169.254.169.254/latest/meta-data/", HTTP_PROXY: "http://127.0.0.1:9", HTTPS_PROXY: "http://127.0.0.1:9", NO_PROXY: "host.docker.internal" });
    expect(r.exit).toBe(1);
    expect(r.result.error.message).toMatch(/Adresse interne refusée/);
  }, 60_000);

  test("sans sortie (HTTP_PROXY absent) : aucune adresse téléchargée", async () => {
    const r = await step({ GEO_OPERATION: "info", GEO_URL: "https://example.org/a.geojson" });
    expect(r.exit).toBe(1);
    expect(r.result.error.message).toMatch(/Pas de sortie gardée/);
  }, 60_000);
});
