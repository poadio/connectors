// gdal 1.1.0 : une source donnée par adresse se télécharge par le service de sortie de poad (HTTP_PROXY /
// HTTPS_PROXY, jeton de l'étape), qui juge chaque adresse, à chaque redirection. Python 3 de la machine ; le vrai
// poad-egress (support-egress, POAD_INFRA_DIR).
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { hasEgress, startEgress, type Egress } from "./support-egress";

const DIR = join(import.meta.dir, "..", "connectors", "gdal");
const PYTHON = Bun.which("python3");

async function py(code: string, env: Record<string, string> = {}): Promise<any> {
  const prelude = `import json, os, sys, time\nsys.path.insert(0, ${JSON.stringify(DIR)})\nfrom gdalstep import guard, step\n`;
  const child = Bun.spawn([PYTHON!, "-I", "-c", prelude + code], { env: { PATH: process.env.PATH ?? "", ...env }, stdout: "pipe", stderr: "pipe" });
  const [out, err, exit] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
  if (exit !== 0) throw new Error(err);
  return JSON.parse(out.trim().split("\n").pop()!);
}
const dl = (url: string, dest: string, env: Record<string, string>) =>
  py(`
try:
    size, final = guard.download(${JSON.stringify(url)}, ${JSON.stringify(dest)}, 1 << 20, time.monotonic() + 30)
    print(json.dumps({"size": size, "final": final}))
except step.Failure as e:
    print(json.dumps({"error": str(e)}))`, env);

let server: ReturnType<typeof Bun.serve>;
let egress: Egress;
let proxy: Record<string, string>;
let dir: string;
beforeAll(async () => {
  dir = mkdtempSync(join(tmpdir(), "gdal-egress-"));
  server = Bun.serve({
    port: 0,
    fetch(req) {
      const u = new URL(req.url);
      if (u.pathname === "/vers-interne") return new Response(null, { status: 302, headers: { Location: "http://10.0.0.1/secret" } });
      if (u.pathname === "/vers-fichier") return new Response(null, { status: 302, headers: { Location: "/a.geojson" } });
      return new Response('{"type":"FeatureCollection","features":[]}');
    },
  });
  if (hasEgress) {
    egress = await startEgress(["127.0.0.1"]);
    proxy = { HTTP_PROXY: egress.url, HTTPS_PROXY: egress.url, http_proxy: egress.url, https_proxy: egress.url, POAD_GDAL_TEST_ALLOW_INTERNAL: "1" };
  }
});
afterAll(() => {
  server.stop(true);
  egress?.stop();
  rmSync(dir, { recursive: true, force: true });
});

describe.skipIf(!PYTHON)("gdal : téléchargement par la sortie", () => {
  test("sans sortie : aucune adresse téléchargée", async () => {
    expect((await dl(`http://example.org/a.geojson`, join(dir, "x"), {})).error).toContain("Pas de sortie gardée");
  });
  test("seconde barrière : adresse interne refusée avant la sortie", async () => {
    const r = await dl("http://169.254.169.254/latest/meta-data", join(dir, "x"), { HTTP_PROXY: "http://127.0.0.1:9", HTTPS_PROXY: "http://127.0.0.1:9" });
    expect(r.error).toContain("Adresse interne refusée");
  });
  describe.skipIf(!hasEgress)("avec le vrai poad-egress", () => {
    test("téléchargée par la sortie, redirection suivie, journalisée sans query", async () => {
      const r = await dl(`http://127.0.0.1:${server.port}/vers-fichier?cle=secret`, join(dir, "a"), proxy);
      expect(r.size).toBe(42);
      expect(readFileSync(join(dir, "a"), "utf8")).toContain("FeatureCollection");
      expect(egress.lines.some((l) => l.includes('"path":"/a.geojson"') && l.includes('"status":200'))).toBe(true);
      expect(egress.lines.some((l) => l.includes("secret"))).toBe(false);
    });
    test("redirection vers une adresse interne : refusée par la sortie au saut suivant", async () => {
      expect((await dl(`http://127.0.0.1:${server.port}/vers-interne`, join(dir, "b"), proxy)).error).toContain("Adresse interne refusée");
    });
  });
});
