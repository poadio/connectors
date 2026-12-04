// Tests du connecteur source-read 1.1 : origines lues en flux (adresse http, fichier envoyé par la route
// /object de l'étape, gzip) et chargement direct en base (load : COPY FROM STDIN dans _poad.source_rows).
//
// Le chargement en base demande un vrai PostgreSQL : POAD_TEST_PG="hôte:port:utilisateur:mot de passe:base"
// (par exemple un conteneur postgres:17 lancé pour l'occasion). Sans lui, ces cas sont sautés.

import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { gzipSync } from "node:zlib";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const ROOT = resolve(import.meta.dir, "..");
const SCRIPT = join(ROOT, "connectors", "source-read", "run.py");
const PYTHON = Bun.which("python3");
const PG = process.env.POAD_TEST_PG ? process.env.POAD_TEST_PG.split(":") : null;
const PSQL_IMAGE = process.env.POAD_TEST_PG_IMAGE ?? "postgres:17";

const scratch = mkdtempSync(join(tmpdir(), "poad-source-load-"));
afterAll(() => rmSync(scratch, { recursive: true, force: true }));

// Ce que sert le faux poad : /object (fichier envoyé), /data/<nom> (adresse), et le résultat de l'étape
const served = new Map<string, () => Response>();
const seen: { method: string; path: string; search: string; headers: Record<string, string>; body: string }[] = [];
let server: ReturnType<typeof Bun.serve>;
let base = "";

beforeAll(() => {
  server = Bun.serve({
    port: 0,
    hostname: "127.0.0.1",
    async fetch(request) {
      const url = new URL(request.url);
      const body = request.method === "GET" ? "" : await request.text();
      seen.push({ method: request.method, path: url.pathname, search: url.search, headers: Object.fromEntries(request.headers), body });
      const make = served.get(url.pathname);
      if (make) return make();
      if (url.pathname.endsWith("/result")) return Response.json({ ok: true });
      return new Response("introuvable", { status: 404 });
    },
  });
  base = `http://127.0.0.1:${server.port}`;
});
afterAll(() => server.stop(true));

type Run = { exitCode: number; log: string; output?: Record<string, any>; error?: string; requests: typeof seen };

async function source(params: Record<string, unknown>, extraEnv: Record<string, string> = {}): Promise<Run> {
  const env: Record<string, string> = {
    PATH: process.env.PATH ?? "",
    POAD_STEP_URL: `${base}/flows/v1/steps/step-9`,
    POAD_STEP_TOKEN: "jeton-etape",
    POAD_FILES_OUT: scratch,
    POAD_WORKDIR: scratch,
    // Le faux poad sert les adresses sur 127.0.0.1 : la garde des adresses internes est levée pour ces essais
    // seulement (source-read-guard.test.ts l'essaie, elle) ; poad ne pose jamais cette variable
    POAD_SOURCE_READ_TEST_ALLOW_INTERNAL: "1",
    ...extraEnv,
  };
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined) continue;
    env[`SOURCE_${key.toUpperCase()}`] = typeof value === "string" ? value : JSON.stringify(value);
  }
  const start = seen.length;
  const child = Bun.spawn([PYTHON!, "-I", "-u", SCRIPT], { env, stdout: "pipe", stderr: "pipe" });
  const [stdout, stderr, exitCode] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
  const mine = seen.slice(start);
  const result = mine.find((r) => r.path.endsWith("/result"));
  const parsed = result ? JSON.parse(result.body) : {};
  return { exitCode, log: stdout + stderr, output: parsed.output, error: parsed.error?.message, requests: mine };
}

const pgEnv = (): Record<string, string> => (PG ? { PGHOST: PG[0]!, PGPORT: PG[1]!, PGUSER: PG[2]!, PGPASSWORD: PG[3]!, PGDATABASE: PG[4] ?? "postgres", PGSSLMODE: "disable" } : {});

/** Une requête SQL sur la base d'essai, par psql dans un conteneur (le mot de passe passe par l'environnement) */
async function psql(query: string): Promise<string> {
  const [host, port, user, password, db] = PG!;
  const child = Bun.spawn(["docker", "run", "--rm", "-e", "PGPASSWORD", PSQL_IMAGE, "psql", "-X", "-qAt", "-h", host === "127.0.0.1" ? "host.docker.internal" : host!, "-p", port!, "-U", user!, "-d", db ?? "postgres", "-v", "ON_ERROR_STOP=1", "-c", query], {
    env: { PATH: process.env.PATH ?? "", PGPASSWORD: password! },
    stdout: "pipe",
    stderr: "pipe",
  });
  const [out, err, code] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
  if (code !== 0) throw new Error(err);
  return out.trim();
}

describe.skipIf(!PYTHON)("source-read : origines en flux", () => {
  test("url : CSV lu en flux, en-têtes transmis, paramètres de l'adresse jamais au journal", async () => {
    served.set("/data/communes.csv", () => new Response("code;nom;pop\n01001;L'Abergement;776\n01002;Ambérieux;250\n", { headers: { "content-type": "text/csv" } }));
    const run = await source({ url: `${base}/data/communes.csv?jeton=secret-adresse`, headers: { Accept: "text/csv" }, format: "csv", columns: { code: {}, nom: {}, pop: { transform: "integer" } } });
    expect(run.error).toBeUndefined();
    expect(run.output).toMatchObject({ rows: 2, file: "rows.jsonl", problems: { count: 0 } });
    const get = run.requests.find((r) => r.path === "/data/communes.csv")!;
    expect(get.headers.accept).toBe("text/csv");
    expect(get.search).toBe("?jeton=secret-adresse");
    expect(run.log).toContain("séparateur CSV détecté");
    expect(run.log).not.toContain("secret-adresse");
    expect(run.log).not.toContain("Abergement");
  });

  test("object : GET <étape>/object avec le jeton de l'étape, gzip décompressé à la volée", async () => {
    const lines = Array.from({ length: 5000 }, (_, i) => JSON.stringify({ id: i, nom: `n${i}` })).join("\n");
    served.set("/flows/v1/steps/step-9/object", () => new Response(gzipSync(Buffer.from(lines))));
    const run = await source({ object: "poad-sources/essai/lignes.jsonl.gz", format: "jsonl", columns: { id: { transform: "integer" }, nom: {} } });
    expect(run.error).toBeUndefined();
    expect(run.output?.rows).toBe(5000);
    const get = run.requests.find((r) => r.path.endsWith("/object"))!;
    expect(get.headers.authorization).toBe("Bearer jeton-etape");
    expect(run.log).toContain("gzip");
    expect(run.log).not.toContain("jeton-etape");
  });

  test("object : GeoJSON (features devinées), JSON avec root", async () => {
    const geo = { type: "FeatureCollection", features: [{ type: "Feature", properties: { nom: "a" }, geometry: { type: "Point", coordinates: [1, 2] } }] };
    served.set("/flows/v1/steps/step-9/object", () => new Response(JSON.stringify(geo)));
    const run = await source({ object: "poad-sources/geo/points.geojson", format: "geojson", columns: { nom: {}, geom: { from: "geometry", transform: "geojson" } } });
    expect(run.error).toBeUndefined();
    expect(run.output?.rows).toBe(1);
  });

  test("object : tout bucket du projet (depots/<chemin>), lu de la même façon", async () => {
    served.set("/flows/v1/steps/step-9/object", () => new Response("code;valeur\n1;2,5\n"));
    const run = await source({ object: "depots/u1/mesures.csv", format: "csv", columns: { code: {}, valeur: {} } });
    expect(run.error).toBeUndefined();
    expect(run.output?.rows).toBe(1);
  });

  test("refus : aucune origine, deux origines, nom d'objet à risque, objet absent ou refusé", async () => {
    const columns = { a: {} };
    expect((await source({ format: "json", columns })).error).toStartWith("Rien à lire");
    expect((await source({ url: `${base}/x`, object: "poad-sources/a.json", format: "json", columns })).error).toStartWith("Une seule origine à la fois");
    for (const object of ["sans-bucket", "depots/../x.json", "depots/a//b.json", "depots/./a.json", "_poad/x.json", "Depots/a.json"])
      expect((await source({ object, format: "json", columns })).error).toContain("<bucket>/<chemin>");
    served.set("/flows/v1/steps/step-9/object", () => new Response("{}", { status: 403 }));
    expect((await source({ object: "poad-flows/run/x.json", format: "json", columns })).error).toContain("refusé");
    served.delete("/flows/v1/steps/step-9/object");
    const gone = await source({ object: "poad-sources/parti.json", format: "json", columns });
    expect(gone.error).toContain("HTTP 404");
    expect(gone.error).toContain("objet introuvable");
  });

  test("load sans credential : échec clair avant toute lecture", async () => {
    served.set("/data/a.json", () => new Response("[]"));
    const run = await source({ url: `${base}/data/a.json`, format: "json", columns: { a: {} }, load: "0b6f7a1e-1111-4222-8333-944444444444" });
    expect(run.error).toContain("credential project-db");
    expect(run.requests.some((r) => r.path === "/data/a.json")).toBe(false);
    expect((await source({ url: `${base}/data/a.json`, format: "json", columns: { a: {} }, load: "x'; drop" })).error).toContain("identifiant de l'exécution");
  });
});

describe.skipIf(!PYTHON || !PG)("source-read : chargement en base (COPY FROM STDIN)", () => {
  const RUN = "6a1f0c2e-0d1b-4a63-9e55-1c2d3e4f5a6b";
  beforeAll(async () => {
    await psql(`create schema if not exists _poad;
      drop table if exists _poad.source_rows;
      create unlogged table _poad.source_rows (line bigint generated always as identity, run_id text not null default coalesce(nullif(current_setting('poad.source_run', true), ''), 'inconnu'), doc jsonb not null, at timestamptz not null default now());`);
  });

  test("lignes chargées dans la transaction, run_id posé, nouvelle tentative sans doublon, caractère nul retiré", async () => {
    const data = [{ id: 1, nom: "a\u0000b", t: "x\ny\u0001" }, { id: 2, nom: "c'est \"cité\"", t: "\\u0000 gardé" }];
    served.set("/data/l.json", () => new Response(JSON.stringify(data)));
    const params = { url: `${base}/data/l.json`, format: "json", columns: { id: { transform: "integer" }, nom: {}, t: {} }, load: RUN };
    for (let attempt = 0; attempt < 2; attempt++) {
      const run = await source(params, pgEnv());
      expect(run.error).toBeUndefined();
      expect(run.output).toEqual({ loaded: true, rows: 2, problems: { count: 0, examples: [] } });
      expect(run.log).toContain("chargée(s) dans _poad.source_rows");
      expect(run.log).not.toContain(PG![3]!);
    }
    const out = await psql(`select json_agg(doc order by line) from _poad.source_rows where run_id = '${RUN}'`);
    expect(JSON.parse(out)).toEqual([
      { id: 1, nom: "ab", t: "x\ny\u0001" },
      { id: 2, nom: "c'est \"cité\"", t: "\\u0000 gardé" },
    ]);
  });

  test("échec de lecture au milieu : rien n'est chargé (transaction annulée)", async () => {
    const run2 = "7b2f0c2e-0d1b-4a63-9e55-1c2d3e4f5a6b";
    // 200 000 lignes valides, puis un octet illisible en UTF-8 : l'erreur arrive après plusieurs paquets envoyés
    const good = Array.from({ length: 200000 }, (_, i) => `${i};nom ${i}`).join("\n");
    served.set("/data/mauvais.csv", () => new Response(new Blob([`id;nom\n${good}\n`, new Uint8Array([0x31, 0x3b, 0xe9, 0x0a])])));
    const run = await source({ url: `${base}/data/mauvais.csv`, format: "csv", columns: { id: {}, nom: {} }, load: run2 }, pgEnv());
    expect(run.exitCode).toBe(1);
    expect(run.error).toContain("n'est pas encodé en utf-8");
    expect(await psql(`select count(*) from _poad.source_rows where run_id = '${run2}'`)).toBe("0");
  });

  test("table absente : l'erreur de la base est rendue telle quelle", async () => {
    await psql("alter table _poad.source_rows rename to source_rows_x");
    try {
      served.set("/data/a.json", () => new Response('[{"a":1}]'));
      const run = await source({ url: `${base}/data/a.json`, format: "json", columns: { a: {} }, load: RUN }, pgEnv());
      expect(run.error).toContain("refusé par la base");
      expect(run.error).toContain("source_rows");
    } finally {
      await psql("alter table _poad.source_rows_x rename to source_rows");
    }
  });

  test("mauvais mot de passe : refus clair, sans le mot de passe", async () => {
    served.set("/data/a.json", () => new Response('[{"a":1}]'));
    const run = await source({ url: `${base}/data/a.json`, format: "json", columns: { a: {} }, load: RUN }, { ...pgEnv(), PGPASSWORD: "pas-le-bon-mot" });
    expect(run.error).toContain("Connexion à la base refusée");
    expect(run.log).not.toContain("pas-le-bon-mot");
  });

  test(
    "gros CSV (1,5 million de lignes, ~110 Mo) en flux jusqu'à la base : mémoire bornée",
    async () => {
      const run3 = "8c3f0c2e-0d1b-4a63-9e55-1c2d3e4f5a6b";
      const total = 1_500_000;
      // Produit à la demande : le faux serveur non plus ne garde pas le fichier en mémoire
      served.set("/data/gros.csv", () => {
        let i = 0;
        const stream = new ReadableStream({
          pull(controller) {
            if (i === 0) controller.enqueue(new TextEncoder().encode("id,code,nom,valeur,date\n"));
            const parts: string[] = [];
            for (let k = 0; k < 20000 && i < total; k++, i++) parts.push(`${i},C${(i % 99999).toString().padStart(5, "0")},Commune numéro ${i} du jeu d'essai,${(i * 1.25).toFixed(2)},2026-01-${String((i % 28) + 1).padStart(2, "0")}\n`);
            if (parts.length) controller.enqueue(new TextEncoder().encode(parts.join("")));
            if (i >= total) controller.close();
          },
        });
        return new Response(stream);
      });
      const started = performance.now();
      const run = await source({ url: `${base}/data/gros.csv`, format: "csv", columns: { id: { transform: "integer" }, code: {}, nom: {}, valeur: { transform: "number" }, date: { transform: "date" } }, load: run3 }, pgEnv());
      const seconds = (performance.now() - started) / 1000;
      expect(run.error).toBeUndefined();
      expect(run.output?.rows).toBe(total);
      expect(await psql(`select count(*) from _poad.source_rows where run_id = '${run3}'`)).toBe(String(total));
      const peak = Number(/mémoire max ([\d.]+) Mio/.exec(run.log)![1]);
      console.log(`source-read load : ${total} lignes en ${seconds.toFixed(1)} s, mémoire max ${peak} Mio`);
      expect(peak).toBeLessThan(64);
      await psql(`delete from _poad.source_rows where run_id = '${run3}'`);
    },
    300_000,
  );
});
