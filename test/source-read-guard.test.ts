// source-read : garde des adresses (mêmes règles que meta) et connexion à l'adresse vérifiée (pas de rebinding DNS).
// Python 3 de la machine, bibliothèque standard ; le script est chargé comme module (python3 -I).
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { join } from "node:path";

const ROOT = join(import.meta.dir, "..");
const SCRIPT = join(ROOT, "connectors", "source-read", "run.py");
const PYTHON = Bun.which("python3");

/** Exécute du Python avec le script chargé sous le nom « sr » ; rend stdout (JSON) */
async function py(code: string, env: Record<string, string> = {}): Promise<any> {
  const prelude = `import importlib.util, json, sys\nspec = importlib.util.spec_from_file_location("sr", ${JSON.stringify(SCRIPT)})\nsr = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(sr)\n`;
  const child = Bun.spawn([PYTHON!, "-I", "-c", prelude + code], { env: { PATH: process.env.PATH ?? "", ...env }, stdout: "pipe", stderr: "pipe" });
  const [out, err, exit] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
  if (exit !== 0) throw new Error(err);
  return JSON.parse(out);
}

let server: ReturnType<typeof Bun.serve>;
let port = 0;
beforeAll(() => {
  server = Bun.serve({
    port: 0,
    fetch(req) {
      const u = new URL(req.url);
      if (u.pathname === "/vers-interne") return new Response(null, { status: 302, headers: { Location: "http://10.0.0.1/secret" } });
      if (u.pathname === "/vers-localhost") return new Response(null, { status: 301, headers: { Location: "http://localhost:" + port + "/ok" } });
      return Response.json([{ a: 1 }]);
    },
  });
  port = server.port ?? 0;
});
afterAll(() => server.stop(true));

describe.skipIf(!PYTHON)("source-read : garde des adresses", () => {
  test("adresses internes : IPv4, IPv6, ::ffff:, NAT64 (64:ff9b::/96 jugé sur son IPv4)", async () => {
    const internal = ["127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "::1", "::", "fe80::1", "fd00::1", "::ffff:10.0.0.1", "::ffff:7f00:1", "64:ff9b::a00:1", "64:ff9b::7f00:1", "64:ff9b::10.0.0.1", "64:ff9b:1::34d3:40a5", "64:ff9b:0:0:1::34d3:40a5", "pas-une-ip"];
    const pub = ["8.8.8.8", "52.211.64.165", "172.32.0.1", "2001:4860:4860::8888", "64:ff9b::34d3:40a5", "64:ff9b::12c8:8cee"];
    const r = await py(`print(json.dumps({"i": [sr.is_internal_ip(a) for a in ${JSON.stringify(internal)}], "p": [sr.is_internal_ip(a) for a in ${JSON.stringify(pub)}]}))`);
    expect(r.i.every(Boolean)).toBe(true);
    expect(r.p.some(Boolean)).toBe(false);
  });
  test("noms internes : sans point, localhost, .internal, .svc, l'engine (POAD_STEP_URL)", async () => {
    const names = ["engine", "meta", "localhost", "api.localhost", "host.docker.internal", "x.svc.cluster.local", "foo.internal", "gw.poad.test", "metadata.google.internal"];
    const r = await py(`print(json.dumps([sr.is_internal_host(h) for h in ${JSON.stringify(names)}] + [sr.is_internal_host("ressources.data.sncf.com")]))`, { POAD_STEP_URL: "http://gw.poad.test:8000/flows/v1/steps/s" });
    expect(r.slice(0, -1).every(Boolean)).toBe(true);
    expect(r.at(-1)).toBe(false);
  });
  test("nom qui résout vers une adresse interne : refusé (127.0.0.1, 10.x, 169.254.169.254, ::1, 64:ff9b::a00:1)", async () => {
    for (const ip of ["127.0.0.1", "10.0.0.5", "169.254.169.254", "::1", "64:ff9b::a00:1"]) {
      const r = await py(`
import socket
socket.getaddrinfo = lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (${JSON.stringify(ip)}, port))]
try:
    sr.resolve_public("donnees.exemple.org", 443)
    print(json.dumps("accepté"))
except sr.Failure as e:
    print(json.dumps(str(e)))`);
      expect(r).toContain("Adresse interne refusée");
    }
  });
  test("une seule adresse interne parmi plusieurs suffit à refuser ; toutes publiques : la première est rendue", async () => {
    const r = await py(`
import socket
answers = {"mix.exemple.org": ["52.211.64.165", "10.0.0.1"], "ok.exemple.org": ["52.211.64.165", "64:ff9b::34d3:40a5"]}
socket.getaddrinfo = lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (x, port)) for x in answers[host]]
out = []
for h in answers:
    try:
        out.append(sr.resolve_public(h, 443))
    except sr.Failure as e:
        out.append("refus")
print(json.dumps(out))`);
    expect(r).toEqual(["refus", "52.211.64.165"]);
  });
  test("connexion vers l'adresse VÉRIFIÉE (une seule résolution), Host = nom d'origine", async () => {
    const r = await py(`
import socket
calls = {"resolve": 0, "connect": None}
def fake_getaddrinfo(host, port, *a, **k):
    calls["resolve"] += 1
    # Rebinding : une seconde résolution rendrait une adresse interne
    ip = "52.211.64.165" if calls["resolve"] == 1 else "127.0.0.1"
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
def fake_connect(address, timeout=None, *a, **k):
    calls["connect"] = list(address)
    raise OSError("essai : pas de réseau")
socket.getaddrinfo = fake_getaddrinfo
socket.create_connection = fake_connect
try:
    sr.open_public_url("http://donnees.exemple.org/a.json", {}, 5)
except OSError:
    pass
print(json.dumps(calls))`);
    expect(r).toEqual({ resolve: 1, connect: ["52.211.64.165", 80] });
  });
  test("redirection vers une adresse interne ou localhost : refusée à chaque saut", async () => {
    for (const path of ["/vers-interne", "/vers-localhost"]) {
      const r = await py(`
orig = sr.resolve_public
sr.resolve_public = lambda host, port: "127.0.0.1" if host == "public.exemple.org" else orig(host, port)
try:
    sr.open_public_url("http://public.exemple.org:${port}${path}", {}, 5)
    print(json.dumps("lu"))
except sr.Failure as e:
    print(json.dumps(str(e)))`);
      expect(r).toContain("Adresse interne refusée");
    }
  });
  test("l'étape refuse une adresse interne déclarée (sans la variable d'essai)", async () => {
    const child = Bun.spawn([PYTHON!, "-I", "-u", SCRIPT], {
      env: { PATH: process.env.PATH ?? "", POAD_STEP_URL: `http://127.0.0.1:${port}/flows/v1/steps/s`, POAD_STEP_TOKEN: "t", SOURCE_URL: "http://169.254.169.254/latest/meta-data", SOURCE_FORMAT: "json", SOURCE_COLUMNS: '{"a":{}}' },
      stdout: "pipe",
      stderr: "pipe",
    });
    const [out, err, code] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
    expect(code).not.toBe(0);
    expect(out + err).toContain("Adresse interne refusée");
  });
});
