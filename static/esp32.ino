/*
 * TelemetryCore — ESP32 Client
 * Envoie des événements, métriques et erreurs vers TelemetryCore
 *
 * Bibliothèques requises (Arduino IDE) :
 *   - ArduinoJson (Benoit Blanchon) >= 6.x
 *   - HTTPClient (inclus dans esp32 board package)
 *
 * Configuration : remplir les 3 premières constantes
 */

#include <WiFi.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>

// ── À CONFIGURER ────────────────────────────────────────────────────────────
const char* WIFI_SSID     = "TON_WIFI";
const char* WIFI_PASS     = "TON_MOT_DE_PASSE";
const char* API_URL       = "https://VOTRE-APP.onrender.com";  // URL Render
// ─────────────────────────────────────────────────────────────────────────────

const char* APP_VERSION   = "1.0.0";
const char* PLATFORM      = "ESP32";
String      deviceId      = "";
String      sessionId     = "";

// ── Génère un UUID simple ────────────────────────────────────────────────────
String generateId() {
  char buf[37];
  uint32_t r1 = esp_random(), r2 = esp_random(),
           r3 = esp_random(), r4 = esp_random();
  snprintf(buf, sizeof(buf),
    "%08x-%04x-4%03x-%04x-%08x%04x",
    r1, r2 & 0xFFFF, r3 & 0x0FFF,
    (r3 >> 16) & 0x3FFF | 0x8000,
    r4, r2 >> 16);
  return String(buf);
}

// ── Envoie un JSON en POST ───────────────────────────────────────────────────
bool postJSON(const String& path, const String& payload) {
  if (WiFi.status() != WL_CONNECTED) return false;
  HTTPClient http;
  http.begin(String(API_URL) + path);
  http.addHeader("Content-Type", "application/json");
  int code = http.POST(payload);
  http.end();
  return (code == 200);
}

// ── Démarre une session ───────────────────────────────────────────────────────
void startSession() {
  sessionId = generateId();
  StaticJsonDocument<256> doc;
  doc["session_id"]  = sessionId;
  doc["device_id"]   = deviceId;
  doc["platform"]    = PLATFORM;
  doc["app_version"] = APP_VERSION;
  doc["os_version"]  = "Arduino";
  doc["country"]     = "FR";
  doc["started_at"]  = millis() / 1000.0;
  String out;
  serializeJson(doc, out);
  postJSON("/api/sessions/start", out);
  Serial.println("✅ Session démarrée : " + sessionId);
}

// ── Envoie un événement ───────────────────────────────────────────────────────
void trackEvent(const String& name, const String& type = "custom") {
  StaticJsonDocument<512> doc;
  JsonArray arr = doc.to<JsonArray>();
  JsonObject ev = arr.createNestedObject();
  ev["id"]          = generateId();
  ev["session_id"]  = sessionId;
  ev["device_id"]   = deviceId;
  ev["event_type"]  = type;
  ev["event_name"]  = name;
  ev["platform"]    = PLATFORM;
  ev["app_version"] = APP_VERSION;
  ev["timestamp"]   = millis() / 1000.0;
  JsonObject props  = ev.createNestedObject("properties");
  props["uptime_s"] = millis() / 1000;
  String out;
  serializeJson(doc, out);
  bool ok = postJSON("/api/events", out);
  Serial.println((ok ? "📡 Event: " : "❌ Event FAILED: ") + name);
}

// ── Envoie une métrique ───────────────────────────────────────────────────────
void trackMetric(const String& name, float value, const String& unit = "") {
  StaticJsonDocument<256> doc;
  JsonArray arr = doc.to<JsonArray>();
  JsonObject m  = arr.createNestedObject();
  m["session_id"] = sessionId;
  m["device_id"]  = deviceId;
  m["name"]       = name;
  m["value"]      = value;
  m["unit"]       = unit;
  m["timestamp"]  = millis() / 1000.0;
  String out;
  serializeJson(doc, out);
  postJSON("/api/metrics", out);
  Serial.printf("📊 Metric %s = %.2f %s\n", name.c_str(), value, unit.c_str());
}

// ── Envoie une erreur ─────────────────────────────────────────────────────────
void trackError(const String& type, const String& message) {
  StaticJsonDocument<256> doc;
  doc["session_id"] = sessionId;
  doc["device_id"]  = deviceId;
  doc["error_type"] = type;
  doc["message"]    = message;
  doc["timestamp"]  = millis() / 1000.0;
  String out;
  serializeJson(doc, out);
  postJSON("/api/errors", out);
  Serial.println("🔴 Error: " + type + " — " + message);
}

// ── Setup ─────────────────────────────────────────────────────────────────────
void setup() {
  Serial.begin(115200);
  delay(1000);

  // Connexion WiFi
  Serial.printf("📶 Connexion à %s...\n", WIFI_SSID);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  int tries = 0;
  while (WiFi.status() != WL_CONNECTED && tries++ < 20) {
    delay(500); Serial.print(".");
  }
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("\n❌ WiFi échoué");
    return;
  }
  Serial.println("\n✅ WiFi OK — IP: " + WiFi.localIP().toString());

  // Device ID basé sur l'adresse MAC
  uint8_t mac[6];
  WiFi.macAddress(mac);
  char macStr[18];
  snprintf(macStr, sizeof(macStr), "%02X:%02X:%02X:%02X:%02X:%02X",
           mac[0],mac[1],mac[2],mac[3],mac[4],mac[5]);
  deviceId = String(macStr);
  Serial.println("🔑 Device ID: " + deviceId);

  // Démarre la session
  startSession();

  // Événement de démarrage
  trackEvent("device_boot", "system");
}

// ── Loop ──────────────────────────────────────────────────────────────────────
void loop() {
  static unsigned long lastSend = 0;
  static int loopCount = 0;
  loopCount++;

  // Envoie des métriques toutes les 30 secondes
  if (millis() - lastSend >= 30000) {
    lastSend = millis();

    // Exemple : température interne du chip
    float temp = temperatureRead();
    trackMetric("cpu_temp", temp, "°C");

    // Heap libre
    trackMetric("free_heap", ESP.getFreeHeap(), "bytes");

    // RSSI WiFi
    trackMetric("wifi_rssi", WiFi.RSSI(), "dBm");

    // Événement périodique
    trackEvent("heartbeat", "system");

    Serial.printf("🔁 Loop #%d — heap: %d bytes\n", loopCount, ESP.getFreeHeap());
  }

  delay(100);
}
