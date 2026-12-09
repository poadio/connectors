// http-request : plus de garde à lui ; il sort par le service de sortie de poad (proxy), et appelle une connexion
// nommée par elle (HTTP_CONNECTION). curl et sh de la machine, le vrai poad-egress (support-egress).
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { hasEgress, startEgress, type Egress } from "./support-egress";

const ROOT = join(import.meta.dir, "..");
const RUN = join(ROOT, "connectors", "http-request", "run.sh");
const hasCurl = !!Bun.which("curl");

const run = (env: Record<string, string>) => {
  const r = Bun.spawnSync(["sh", RUN], { env: { PATH: process.env.PATH ?? "", POAD_LIB: join(ROOT, "lib", "poad-step.sh"), ...env } });
  return r.stdout.toString() + r.stderr.toString();
};

let egress: Egress;
beforeAll(async () => {
  if (hasEgress) egress = await startEgress();
});
afterAll(() => egress?.stop());

describe.skipIf(!hasCurl)("http-request : sortie", () => {
  test("public_only sans sortie gardée : refusé", () => {
    expect(run({ HTTP_URL: "https://exemple.org/", HTTP_PUBLIC_ONLY: "true" })).toContain("pas de sortie gardée");
  });
  test("connexion : url est un chemin, la sortie est exigée", () => {
    expect(run({ HTTP_URL: "https://exemple.org/", HTTP_CONNECTION: "sncf", POAD_EGRESS_URL: "http://127.0.0.1:1" })).toContain("un chemin qui commence par /");
    expect(run({ HTTP_URL: "/v1", HTTP_CONNECTION: "sncf" })).toContain("demande le service de sortie");
  });
  describe.skipIf(!hasEgress)("avec le vrai poad-egress", () => {
    test("adresse interne : refusée par la sortie (proxy)", () => {
      const out = run({ HTTP_URL: "http://169.254.169.254/latest/", HTTP_PROXY: egress.url, http_proxy: egress.url });
      expect(out).toContain("403");
      expect(out).toContain("egress_internal_address");
    });
    test("connexion : appelée par /v1/connections/<nom><chemin>, avec le jeton de l'étape", async () => {
      const out = run({ HTTP_URL: "/v1/gares?q=1", HTTP_CONNECTION: "sncf", POAD_EGRESS_URL: egress.url, POAD_EGRESS_TOKEN: "x.y.z" });
      expect(out).toContain("GET [sncf] /v1/gares");
      await Bun.sleep(150); // spawnSync a bloqué la lecture du journal de la sortie
      // Sans meta ici, la sortie ne lit pas la connexion : preuve que l'appel lui est arrivé, sous ce nom
      expect(egress.lines.some((l) => l.includes('"connection":"sncf"') && l.includes('"path":"/v1/gares"'))).toBe(true);
    });
  });
});

describe.skipIf(!hasCurl)("http-request : chemin de connexion et en-têtes réservés", () => {
  const conn = { HTTP_CONNECTION: "sncf", POAD_EGRESS_URL: "http://127.0.0.1:1" };
  test("segment . ou .. (même encodé) refusé avant toute requête", () => {
    for (const u of ["/v1/../autre/x", "/v1/%2E%2e/x", "/v1/a%2f..%2fb", "/v1/./x", "/v1/..", "/v1/a\\b", "/v1/a%5c..%5cb"]) {
      expect(run({ HTTP_URL: u, ...conn })).toContain("ni segment « . » ou « .. »");
    }
  });
  test("points dans un nom ou dans la query : acceptés", () => {
    for (const u of ["/v1/a.b/c..d", "/v1/x?next=../y", "/v1/group%2Fproj"]) {
      const out = run({ HTTP_URL: u, ...conn });
      expect(out).not.toContain("ni segment");
      expect(out).toContain("GET [sncf]");
    }
  });
  test("en-têtes réservés refusés (headers et identifiant)", () => {
    for (const h of ["X-Poad-Egress-Token", "x-poad-user", "Host", "Proxy-Authorization", "Transfer-Encoding", "X-Forwarded-For"]) {
      expect(run({ HTTP_URL: "https://exemple.org/", HTTP_HEADERS: JSON.stringify({ [h]: "v" }) })).toContain("En-tête réservé");
    }
    expect(run({ HTTP_URL: "https://exemple.org/", HTTP_AUTH_HEADER: "X-Poad-User", HTTP_AUTH_VALUE: "v" })).toContain("En-tête réservé");
  });
});

describe.skipIf(!hasCurl)("http-request : corps borné sans save_as", () => {
  let server: ReturnType<typeof Bun.serve>;
  beforeAll(() => {
    server = Bun.serve({ port: 0, hostname: "127.0.0.1", fetch: (req) => {
      const u = new URL(req.url);
      if (u.pathname === "/big") return new Response("a".repeat(3_000_000));
      if (u.pathname === "/stream") return new Response(new ReadableStream({ start(c) { for (let i = 0; i < 40; i++) c.enqueue(new TextEncoder().encode("b".repeat(100_000))); c.close(); } }));
      return Response.json({ a: 1 });
    } });
  });
  afterAll(() => server?.stop(true));
  // Asynchrone : le serveur tourne dans ce processus, spawnSync le bloquerait
  const out = async (path: string) => {
    const dir = mkdtempSync(join(tmpdir(), "poad-http-"));
    const lib = join(dir, "lib.sh");
    writeFileSync(lib, `. ${join(ROOT, "lib", "poad-step.sh")}\npoad_output_file() { printf 'OUT '; cat "$1"; }\npoad_fail() { printf 'FAIL %s\\n' "$1"; exit 1; }\n`);
    const child = Bun.spawn(["sh", RUN], { env: { PATH: process.env.PATH ?? "", POAD_LIB: lib, POAD_WORKDIR: dir, HTTP_URL: `http://127.0.0.1:${server.port}${path}` }, stdout: "pipe", stderr: "pipe" });
    const [o, e] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
    rmSync(dir, { recursive: true, force: true });
    return o + e;
  };
  test("corps de 3 Mo : coupé à 256 Kio, taille annoncée", async () => {
    const o = await out("/big");
    expect(o).toContain("la suite n'est pas téléchargée");
    expect(o).toContain('"body_size":3000000');
    expect(o).toContain('"body_truncated":true');
  });
  test("sans Content-Length : 262145", async () => {
    const o = await out("/stream");
    expect(o).toContain('"body_size":262145');
    expect(o).toContain('"body_truncated":true');
  });
  test("petit JSON : entier, body_json", async () => {
    expect(await out("/s")).toContain('"body_json":{"a":1}');
  });
});
