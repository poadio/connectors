// postgres : le SQL de l'utilisateur ne passe jamais par l'interpréteur de psql (méta-commandes \!, \o |, \g |
// sans effet). Vrai run.sh, psql et serveur de la machine (initdb + pg_ctl dans un dossier temporaire) ;
// sauté sans eux. poad-step remplacé par un double qui écrit le résultat sur stdout.
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { existsSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const ROOT = join(import.meta.dir, "..");
const RUN = join(ROOT, "connectors", "postgres", "run.sh");
const tools = ["psql", "initdb", "pg_ctl"].map((t) => Bun.which(t));
const usable = tools.every(Boolean);

let dir = "";
let env: Record<string, string> = {};

beforeAll(() => {
  if (!usable) return;
  dir = mkdtempSync(join(tmpdir(), "poad-pg-"));
  const data = join(dir, "data");
  const init = Bun.spawnSync(["initdb", "-D", data, "-U", "postgres", "-A", "trust", "--no-sync"], { stdout: "ignore", stderr: "pipe" });
  if (init.exitCode !== 0) throw new Error(init.stderr.toString());
  const port = String(20000 + Math.floor(Math.random() * 20000));
  const start = Bun.spawnSync(["pg_ctl", "-D", data, "-l", join(dir, "log"), "-w", "-o", `-k ${dir} -p ${port} -c listen_addresses=''`, "start"], { stdout: "ignore", stderr: "pipe" });
  if (start.exitCode !== 0) throw new Error(start.stderr.toString());
  const lib = join(dir, "poad-step.sh");
  writeFileSync(lib, `poad_fail() { printf 'FAIL %s\\n' "$1"; exit 1; }\npoad_output_file() { printf 'OUT '; cat "$1"; }\n`);
  env = { PATH: process.env.PATH ?? "", POAD_LIB: lib, POAD_WORKDIR: dir, PGHOST: dir, PGPORT: port, PGUSER: "postgres", PGDATABASE: "postgres" };
});
afterAll(() => {
  if (!dir) return;
  Bun.spawnSync(["pg_ctl", "-D", join(dir, "data"), "-m", "immediate", "stop"], { stdout: "ignore", stderr: "ignore" });
  rmSync(dir, { recursive: true, force: true });
});

const run = (vars: Record<string, string>) => {
  const r = Bun.spawnSync(["sh", RUN], { env: { ...env, ...vars } });
  return r.stdout.toString() + r.stderr.toString();
};
const sql = (q: string) => Bun.spawnSync(["psql", "-X", "-At", "-c", q], { env }).stdout.toString().trim();

describe.skipIf(!usable)("postgres : exécution", () => {
  test("rows : lignes en JSON, point-virgule final, max_rows", () => {
    const out = run({ PG_SQL: "SELECT g AS n FROM generate_series(1, 5) g ;\n", PG_MAX_ROWS: "3" });
    expect(out).toContain('OUT {"rows" : [{"n":1}, \n {"n":2}, \n {"n":3}], "row_count" : 3, "truncated" : true}');
  });
  test("rows : chaînes avec % et $ intactes", () => {
    expect(run({ PG_SQL: "SELECT '100% $x$' AS t" })).toContain('"t":"100% $x$"');
  });
  test("execute : plusieurs instructions dans une transaction", () => {
    expect(run({ PG_MODE: "execute", PG_SQL: "CREATE TABLE t1(x int);\nINSERT INTO t1 VALUES (1), (2);" })).toContain('OUT {"rows":[]');
    expect(sql("SELECT count(*) FROM t1")).toBe("2");
    expect(run({ PG_MODE: "execute", PG_SQL: "INSERT INTO t1 VALUES (3); SELECT 1/0;" })).toContain("FAIL Le script SQL a échoué");
    expect(sql("SELECT count(*) FROM t1")).toBe("2");
  });
  test("méta-commandes psql : jamais exécutées (rows et execute)", () => {
    const flag = join(dir, "pwned");
    const attempts = [
      `\\! touch ${flag}`,
      `SELECT 1 AS a\n\\! touch ${flag}\n`,
      `SELECT 1 AS a \\g |touch ${flag}`,
      `\\o |touch ${flag}\nSELECT 1`,
      `SELECT 1;\n\\copy (SELECT 1) TO PROGRAM 'touch ${flag}'`,
    ];
    for (const q of attempts) {
      for (const mode of ["rows", "execute"]) {
        expect(run({ PG_MODE: mode, PG_SQL: q })).toContain("FAIL");
        expect(existsSync(flag)).toBe(false);
      }
    }
  });
  test("rows : sortie de l'enveloppe = une seule transaction, rien n'est gardé en cas d'erreur", () => {
    const out = run({ PG_SQL: "SELECT 1); CREATE TABLE evil(x int); SELECT 1/0; WITH poad_q AS (SELECT 1" });
    expect(out).toContain("FAIL");
    expect(sql("SELECT to_regclass('evil') IS NULL")).toBe("t");
  });
});
