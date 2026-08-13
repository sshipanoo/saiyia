/**
 * saiyia ESP32 minimal chat demo
 *
 * 1) Create a device token on your laptop (examples/curl_hardware_flow.md)
 * 2) Fill WIFI_*, SAIYIA_BASE, DEVICE_TOKEN below
 * 3) Flash; open Serial Monitor @ 115200
 * 4) Board POSTs one chat turn and prints the reply
 *
 * Board: ESP32 (Arduino core). Libraries: ArduinoJson (v6/v7).
 */

#include <WiFi.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>

// --- configure me -----------------------------------------------------------
const char* WIFI_SSID     = "YOUR_WIFI_SSID";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";

// No trailing slash. LAN example: "http://192.168.1.10:8000"
const char* SAIYIA_BASE   = "http://192.168.1.10:8000";

// From POST /api/v1/auth/devices  — never commit a real token to git
const char* DEVICE_TOKEN  = "saiyia_d_REPLACE_ME";
// ---------------------------------------------------------------------------

String chatOnce(const char* userText) {
  HTTPClient http;
  String url = String(SAIYIA_BASE) + "/api/v1/chat/completions";
  http.begin(url);
  http.addHeader("Content-Type", "application/json");
  http.addHeader("Authorization", String("Bearer ") + DEVICE_TOKEN);
  http.setTimeout(60000);

  // stream:false so we get one JSON body (easier on MCU than SSE)
  StaticJsonDocument<512> req;
  req["stream"] = false;
  JsonArray messages = req.createNestedArray("messages");
  JsonObject msg = messages.createNestedObject();
  msg["role"] = "user";
  msg["content"] = userText;

  String body;
  serializeJson(req, body);

  int code = http.POST(body);
  String resp = http.getString();
  http.end();

  if (code < 200 || code >= 300) {
    Serial.printf("HTTP %d: %s\n", code, resp.c_str());
    return "";
  }

  // OpenAI-compatible: choices[0].message.content
  DynamicJsonDocument doc(4096);
  DeserializationError err = deserializeJson(doc, resp);
  if (err) {
    Serial.printf("JSON error: %s\n", err.c_str());
    Serial.println(resp);
    return "";
  }
  const char* content = doc["choices"][0]["message"]["content"];
  if (!content) {
    Serial.println(resp);
    return "";
  }
  return String(content);
}

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println();
  Serial.println("saiyia ESP32 chat demo");

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.print("WiFi");
  while (WiFi.status() != WL_CONNECTED) {
    delay(400);
    Serial.print(".");
  }
  Serial.printf("\nIP %s\n", WiFi.localIP().toString().c_str());

  String reply = chatOnce("Say hello in one short sentence.");
  if (reply.length()) {
    Serial.println("--- assistant ---");
    Serial.println(reply);
    Serial.println("-----------------");
  } else {
    Serial.println("Chat failed. Check BASE URL, token, provider keys on server.");
  }
}

void loop() {
  // Extend: button → chatOnce(), or ASR WebSocket after wake word.
  delay(1000);
}
