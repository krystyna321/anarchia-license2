// Serwer licencji do moda Kosmo-Rynek.
// Bez zewnętrznych bibliotek – wystarczy Node.js 18+.
//
// Zmienne środowiskowe (Render -> Environment):
//   LICENSE_SECRET  64-znakowy hex (ten sam, który jest wkompilowany w mod)
//   ADMIN_TOKEN     dowolne hasło do podglądu kluczy pod /admin
//   LICENSES, LICENSES2, LICENSES3, ...   wartość = nick gracza
//        (można wpisać kilka nicków po przecinku;
//         opcjonalnie data wygaśnięcia: nick|2026-12-31)

const http = require("http");
const crypto = require("crypto");

const SECRET_HEX = (process.env.LICENSE_SECRET || "").trim();
if (!/^[0-9a-fA-F]{64}$/.test(SECRET_HEX)) {
  console.error("Brak poprawnego LICENSE_SECRET (64 znaki hex).");
  process.exit(1);
}
const SECRET = Buffer.from(SECRET_HEX, "hex");
const ADMIN_TOKEN = process.env.ADMIN_TOKEN || "";
const TOKEN_TTL_MS = 60 * 60 * 1000; // ważność odpowiedzi: 1 godzina

function hmac(text) {
  return crypto.createHmac("sha256", SECRET).update(text, "utf8").digest();
}

// Klucz gracza = pierwsze 8 bajtów HMAC(nick małymi literami), wielkie hex (16 znaków).
function keyForNick(nick) {
  return hmac(nick.trim().toLowerCase()).subarray(0, 8).toString("hex").toUpperCase();
}

function normalizeKey(key) {
  return String(key || "").replace(/[^0-9A-Za-z]/g, "").toUpperCase();
}

// Czyta wszystkie zmienne LICENSES, LICENSES2, LICENSES3, ... (na żywo,
// więc po zmianie w Render wystarczy „Save and deploy”).
function loadLicenses() {
  const map = new Map(); // nick(lowercase) -> { nick, expires (ms|null) }
  for (const [name, value] of Object.entries(process.env)) {
    if (!/^LICENSES\d*$/.test(name)) continue;
    for (const part of String(value).split(",")) {
      const [nickRaw, dateRaw] = part.split("|");
      const nick = (nickRaw || "").trim();
      if (!nick) continue;
      let expires = null;
      if (dateRaw && dateRaw.trim()) {
        const t = Date.parse(dateRaw.trim() + "T23:59:59Z");
        if (!Number.isNaN(t)) expires = t;
      }
      map.set(nick.toLowerCase(), { nick, expires, source: name });
    }
  }
  return map;
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let data = "";
    req.on("data", (c) => {
      data += c;
      if (data.length > 4096) {
        reject(new Error("too large"));
        req.destroy();
      }
    });
    req.on("end", () => resolve(data));
    req.on("error", reject);
  });
}

function send(res, status, body, type = "application/json") {
  res.writeHead(status, { "Content-Type": type + "; charset=utf-8" });
  res.end(typeof body === "string" ? body : JSON.stringify(body));
}

function fail(res, reason) {
  // Mod czyta pole "reason" i pokazuje je graczowi.
  send(res, 200, { ok: false, reason });
}

async function handleCheck(req, res) {
  let params;
  try {
    params = new URLSearchParams(await readBody(req));
  } catch {
    return fail(res, "bledne zapytanie");
  }
  const nick = (params.get("nick") || "").trim();
  const key = normalizeKey(params.get("key"));
  const nonce = params.get("nonce") || "";

  if (!nick) return fail(res, "brak nicku");
  if (!nonce) return fail(res, "brak nonce");

  const lic = loadLicenses().get(nick.toLowerCase());
  if (!lic) return fail(res, "brak licencji dla tego nicku");

  const expected = Buffer.from(keyForNick(nick));
  const given = Buffer.from(key);
  if (given.length !== expected.length || !crypto.timingSafeEqual(given, expected)) {
    return fail(res, "zly klucz");
  }

  const now = Date.now();
  if (lic.expires !== null && lic.expires <= now) return fail(res, "licencja wygasla");

  let exp = now + TOKEN_TTL_MS;
  if (lic.expires !== null) exp = Math.min(exp, lic.expires);

  // Mod sprawdza: token == HMAC( nick_lowercase | nonce | exp | OK )  (hex)
  const token = hmac(`${nick.toLowerCase()}|${nonce}|${exp}|OK`).toString("hex");
  send(res, 200, { ok: true, exp, token });
}

function handleAdmin(req, res, url) {
  if (!ADMIN_TOKEN || url.searchParams.get("token") !== ADMIN_TOKEN) {
    return send(res, 403, "forbidden", "text/plain");
  }
  const lines = [];
  for (const { nick, expires, source } of loadLicenses().values()) {
    const k = keyForNick(nick).match(/.{4}/g).join("-");
    const until = expires ? new Date(expires).toISOString().slice(0, 10) : "bez limitu";
    lines.push(`${nick}\t${k}\t${until}\t(${source})`);
  }
  send(res, 200, lines.join("\n") || "brak licencji", "text/plain");
}

http
  .createServer(async (req, res) => {
    const url = new URL(req.url, "http://localhost");
    try {
      if (req.method === "POST" && url.pathname === "/check") return await handleCheck(req, res);
      if (req.method === "GET" && url.pathname === "/admin") return handleAdmin(req, res, url);
      if (req.method === "GET" && url.pathname === "/") return send(res, 200, "ok", "text/plain");
      send(res, 404, "not found", "text/plain");
    } catch (e) {
      console.error(e);
      send(res, 500, { ok: false, reason: "blad serwera" });
    }
  })
  .listen(process.env.PORT || 3000, () => console.log("Serwer licencji dziala"));
