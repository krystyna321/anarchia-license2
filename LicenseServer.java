import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * Serwer licencji dla moda "Anarchia AutoBuyer".
 *
 * Uruchomienie:
 *   java licenseserver/LicenseServer.java                (port 8080, plik licenses.txt obok)
 *   java licenseserver/LicenseServer.java 9000 /sciezka/licenses.txt
 *
 * Plik licenses.txt - jedna linia na gracza:
 *   nick;true     -> licencja aktywna
 *   nick;false    -> licencja zablokowana (revoke)
 *   # ...         -> komentarz
 * Plik jest czytany na swiezo przy KAZDYM zapytaniu, wiec zmiany dzialaja od razu,
 * bez restartu serwera.
 *
 * Klucz gracza = HMAC-SHA256(SECRET, nick malymi literami), pierwsze 8 bajtow hex (jak w KeyGen).
 * SECRET musi byc IDENTYCZNY jak w SnipeMod.java w modzie.
 *
 * Odpowiedz serwera jest podpisana: token = HMAC-SHA256(SECRET, nick|nonce|exp|OK).
 * Dzieki temu podrobiony/offline serwer nie oszuka moda - nie zna SECRET-u.
 */
public class LicenseServer {
   // MUSI byc taki sam jak SECRET w SnipeMod.java (mod) i KeyGen.java (generator kluczy).
   private static final byte[] SECRET = new byte[]{
      (byte)0x5E, (byte)0xCA, (byte)0xC7, (byte)0x21, (byte)0xAC, (byte)0x45, (byte)0x3B, (byte)0x9F,
      (byte)0xA8, (byte)0xFB, (byte)0xEB, (byte)0x87, (byte)0x25, (byte)0x1C, (byte)0x0E, (byte)0xA1,
      (byte)0x23, (byte)0xA4, (byte)0x84, (byte)0x43, (byte)0x25, (byte)0xCF, (byte)0x0B, (byte)0x77,
      (byte)0xB0, (byte)0xF9, (byte)0x63, (byte)0x60, (byte)0x0D, (byte)0x0F, (byte)0x3D, (byte)0x7A
   };

   // jak dlugo (ms) mod moze uznawac licencje za wazna bez ponownego pytania serwera
   private static final long TOKEN_TTL_MS = 10 * 60 * 1000L;

   private static Path licenseFile;

   public static void main(String[] args) throws IOException {
      // port: argument -> zmienna srodowiskowa PORT (hostingi ja narzucaja) -> 8080
      int port;
      if (args.length >= 1) {
         port = Integer.parseInt(args[0]);
      } else if (System.getenv("PORT") != null) {
         port = Integer.parseInt(System.getenv("PORT").trim());
      } else {
         port = 8080;
      }

      licenseFile = Paths.get(args.length >= 2 ? args[1] : (System.getenv("LICENSES_FILE") != null ? System.getenv("LICENSES_FILE") : "licenses.txt"));
      if (!Files.exists(licenseFile)) {
         try {
            Files.write(licenseFile, "# nick;true/false  (true=aktywna, false=zablokowana)\n".getBytes(StandardCharsets.UTF_8));
            System.out.println("Utworzono pusty plik licencji: " + licenseFile.toAbsolutePath());
         } catch (IOException e) {
            System.out.println("Brak pliku licencji (bedzie uzyta tylko zmienna LICENSES): " + licenseFile);
         }
      }

      HttpServer server = HttpServer.create(new InetSocketAddress("0.0.0.0", port), 0);
      server.createContext("/check", LicenseServer::handleCheck);
      server.createContext("/", ex -> respond(ex, 200, "Anarchia license server OK"));
      server.setExecutor(null);
      server.start();
      System.out.println("Serwer licencji dziala na porcie " + port + ", plik: " + licenseFile.toAbsolutePath());
   }

   private static void handleCheck(HttpExchange ex) throws IOException {
      try {
         Map<String, String> q = parse(new String(ex.getRequestBody().readAllBytes(), StandardCharsets.UTF_8));
         String nick = q.getOrDefault("nick", "").trim();
         String key = q.getOrDefault("key", "").replaceAll("[^0-9A-Za-z]", "").toUpperCase(Locale.ROOT);
         String nonce = q.getOrDefault("nonce", "");

         String expectedKey = keyFor(nick);
         boolean keyOk = !expectedKey.isEmpty() && constEq(key, expectedKey);
         boolean active = isActive(nick);

         if (nick.isEmpty() || !keyOk || !active) {
            String reason = nick.isEmpty() ? "brak nicku" : (!keyOk ? "zly klucz" : "licencja zablokowana");
            System.out.println("ODMOWA  " + nick + "  (" + reason + ")");
            respond(ex, 200, "{\"ok\":false,\"reason\":\"" + reason + "\"}");
            return;
         }

         long exp = System.currentTimeMillis() + TOKEN_TTL_MS;
         String token = hmacHex(SECRET, (nick.toLowerCase(Locale.ROOT) + "|" + nonce + "|" + exp + "|OK").getBytes(StandardCharsets.UTF_8));
         System.out.println("OK      " + nick);
         respond(ex, 200, "{\"ok\":true,\"exp\":" + exp + ",\"token\":\"" + token + "\"}");
      } catch (Exception e) {
         respond(ex, 200, "{\"ok\":false,\"reason\":\"blad serwera\"}");
      }
   }

   // Licencje z dwoch zrodel: pliku licenses.txt ORAZ zmiennej srodowiskowej LICENSES
   // (wygodne na hostingu - edytujesz w panelu). Oba uzywaja formatu "nick" lub "nick;false".
   // Wpisy mozna oddzielac nowa linia, przecinkiem lub srednikiem-par.
   private static boolean isActive(String nick) throws IOException {
      String want = nick.trim().toLowerCase(Locale.ROOT);
      Boolean fromEnv = scan(System.getenv("LICENSES"), want, true);
      if (fromEnv != null) {
         return fromEnv;
      }

      if (licenseFile != null && Files.exists(licenseFile)) {
         String content = new String(Files.readAllBytes(licenseFile), StandardCharsets.UTF_8);
         Boolean fromFile = scan(content, want, false);
         if (fromFile != null) {
            return fromFile;
         }
      }

      return false;
   }

   // zwraca true/false gdy znajdzie nick, null gdy go nie ma w tym zrodle
   private static Boolean scan(String data, String want, boolean envSource) {
      if (data == null) {
         return null;
      }

      // w zmiennej srodowiskowej dopuszczamy przecinki jako separatory wpisow
      String[] entries = envSource ? data.split("[\\r\\n,]+") : data.split("[\\r\\n]+");

      for (String e : entries) {
         e = e.trim();
         if (e.isEmpty() || e.startsWith("#")) {
            continue;
         }

         String[] p = e.split(";");
         if (p.length >= 1 && p[0].trim().toLowerCase(Locale.ROOT).equals(want)) {
            return p.length < 2 || p[1].trim().equalsIgnoreCase("true");
         }
      }

      return null;
   }

   static String keyFor(String nick) {
      if (nick == null || nick.trim().isEmpty()) {
         return "";
      }

      byte[] h = hmac(SECRET, nick.trim().toLowerCase(Locale.ROOT).getBytes(StandardCharsets.UTF_8));
      StringBuilder sb = new StringBuilder();

      for (int i = 0; i < 8; i++) {
         sb.append(String.format("%02X", h[i] & 0xFF));
      }

      return sb.toString();
   }

   private static byte[] hmac(byte[] secret, byte[] data) {
      try {
         Mac mac = Mac.getInstance("HmacSHA256");
         mac.init(new SecretKeySpec(secret, "HmacSHA256"));
         return mac.doFinal(data);
      } catch (Exception e) {
         throw new RuntimeException(e);
      }
   }

   private static String hmacHex(byte[] secret, byte[] data) {
      byte[] h = hmac(secret, data);
      StringBuilder sb = new StringBuilder();

      for (byte b : h) {
         sb.append(String.format("%02x", b & 0xFF));
      }

      return sb.toString();
   }

   private static boolean constEq(String a, String b) {
      if (a.length() != b.length()) {
         return false;
      }

      int r = 0;

      for (int i = 0; i < a.length(); i++) {
         r |= a.charAt(i) ^ b.charAt(i);
      }

      return r == 0;
   }

   private static Map<String, String> parse(String body) {
      Map<String, String> m = new HashMap<>();

      for (String part : body.split("&")) {
         int i = part.indexOf('=');
         if (i > 0) {
            m.put(
               java.net.URLDecoder.decode(part.substring(0, i), StandardCharsets.UTF_8),
               java.net.URLDecoder.decode(part.substring(i + 1), StandardCharsets.UTF_8)
            );
         }
      }

      return m;
   }

   private static void respond(HttpExchange ex, int code, String body) throws IOException {
      byte[] b = body.getBytes(StandardCharsets.UTF_8);
      ex.getResponseHeaders().set("Content-Type", "application/json; charset=utf-8");
      ex.sendResponseHeaders(code, b.length);

      try (OutputStream os = ex.getResponseBody()) {
         os.write(b);
      }
   }
}
