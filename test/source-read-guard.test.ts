// source-read : plus de garde à lui. Une adresse se lit par le service de sortie de poad (HTTP_PROXY / HTTPS_PROXY),
// qui refuse une adresse interne, à chaque redirection. Python 3 de la machine ; le vrai poad-egress (support-egress).
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { join } from "node:path";
import { hasEgress, startEgress, type Egress } from "./support-egress";

const SCRIPT = join(import.meta.dir, "..", "connectors", "source-read", "run.py");
const PYTHON = Bun.which("python3");

async function py(code: string, env: Record<string, string> = {}): Promise<any> {
  const prelude = `import importlib.util, json, sys\nspec = importlib.util.spec_from_file_location("sr", ${JSON.stringify(SCRIPT)})\nsr = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(sr)\n`;
  const child = Bun.spawn([PYTHON!, "-I", "-c", prelude + code], { env: { PATH: process.env.PATH ?? "", ...env }, stdout: "pipe", stderr: "pipe" });
  const [out, err, exit] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
  if (exit !== 0) throw new Error(err);
  return JSON.parse(out);
}
const read = (url: string, env: Record<string, string>) =>
  py(`
try:
    r = sr.open_public_url(${JSON.stringify(url)}, {}, 5)
    print(json.dumps(r.read().decode()))
except sr.Failure as e:
    print(json.dumps("refus : " + str(e)))`, env);

let server: ReturnType<typeof Bun.serve>;
let egress: Egress;
let proxy: Record<string, string>;
beforeAll(async () => {
  server = Bun.serve({
    port: 0,
    fetch(req) {
      const u = new URL(req.url);
      if (u.pathname === "/vers-interne") return new Response(null, { status: 302, headers: { Location: "http://10.0.0.1/secret" } });
      if (u.pathname === "/vers-meta") return new Response(null, { status: 301, headers: { Location: "http://169.254.169.254/latest/" } });
      return Response.json([{ a: 1 }]);
    },
  });
  if (hasEgress) {
    egress = await startEgress(["127.0.0.1"]);
    proxy = { HTTP_PROXY: egress.url, HTTPS_PROXY: egress.url, http_proxy: egress.url, https_proxy: egress.url };
  }
});
afterAll(() => {
  server.stop(true);
  egress?.stop();
});

describe.skipIf(!PYTHON)("source-read : lecture par la sortie", () => {
  test("sans sortie gardée : aucune adresse lue", async () => {
    expect(await read(`http://127.0.0.1:${server.port}/a.json`, {})).toContain("Pas de sortie gardée");
  });
  describe.skipIf(!hasEgress)("avec le vrai poad-egress", () => {
    test("adresse permise : lue par la sortie, journalisée sans query", async () => {
      expect(await read(`http://127.0.0.1:${server.port}/a.json?cle=secret`, proxy)).toBe('[{"a":1}]');
      expect(egress.lines.some((l) => l.includes('"path":"/a.json"') && !l.includes("secret"))).toBe(true);
    });
    test("adresse interne : refusée par la sortie", async () => {
      expect(await read("http://169.254.169.254/latest/meta-data", proxy)).toContain("Adresse interne refusée");
    });
    test("redirection vers une adresse interne : refusée au saut suivant", async () => {
      for (const path of ["/vers-interne", "/vers-meta"]) expect(await read(`http://127.0.0.1:${server.port}${path}`, proxy)).toContain("Adresse interne refusée");
    });
  });
});
