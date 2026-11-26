#include "net.h"
#include "ui.h"

#include <WiFi.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <ESPmDNS.h>
#include <WebSocketsServer.h>
#include <Preferences.h>
#include <ArduinoJson.h>

/* Transport: the device is the stable endpoint. It runs a WebSocket server
 * on :81 and the PC agent connects as a client, so the agent can be
 * restarted at will. Captive portal on :80 for first-time WiFi setup. */

static WebServer        http(80);
static DNSServer        dns;
static WebSocketsServer ws(81);

static bool     apMode     = false;
static uint32_t lastRetry  = 0;
static uint32_t lastLinkUi = 0;

/* --------------------------------------------------------------- web pages */

static const char PORTAL_PAGE[] PROGMEM = R"HTML(<!doctype html>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>CYD Pad setup</title>
<style>
body{font:16px system-ui;background:#101418;color:#e8edf2;margin:24px}
input{width:100%;box-sizing:border-box;padding:10px;margin:6px 0;border-radius:6px;border:1px solid #333;background:#1e252e;color:#fff}
button{width:100%;padding:12px;background:#2e7dff;color:#fff;border:0;border-radius:8px;font-size:16px}
p{color:#8a97a5;font-size:14px}
</style>
<h2>CYD Pad &mdash; WiFi setup</h2>
<form method=post action=/save>
<input name=ssid placeholder="WiFi name (2.4GHz only)" required>
<input name=pass type=password placeholder="Password">
<button>Save &amp; reboot</button>
</form>
<p>2.4GHz networks only. Credentials are stored on the device.</p>
)HTML";

static const char TEST_PAGE[] PROGMEM = R"HTML(<!doctype html>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>CYD Pad link test</title>
<style>
body{font:14px system-ui;background:#101418;color:#e8edf2;margin:16px}
button{padding:8px 12px;margin:2px;background:#2e7dff;color:#fff;border:0;border-radius:6px}
#log{background:#1e252e;padding:8px;height:55vh;overflow:auto;white-space:pre-wrap;border-radius:6px;font:12px monospace;margin-top:10px}
#st{font-weight:600}
</style>
<h2>CYD Pad &mdash; link test</h2>
<p>Status: <span id=st>connecting...</span></p>
<p>Tap buttons on the device and they appear below.</p>
<button onclick="send({t:'state',mic:true})">fake: mic muted</button>
<button onclick="send({t:'state',mic:false})">fake: mic live</button>
<button onclick="send({t:'state',now:'Daft Punk - One More Time'})">fake: now playing</button>
<button onclick="send({t:'toast',text:'hello from agent'})">fake: toast</button>
<div id=log></div>
<script>
var st=document.getElementById('st'), log=document.getElementById('log'), ws;
function add(s){log.textContent+=s+"\n"; log.scrollTop=1e9;}
function send(o){if(ws&&ws.readyState==1){ws.send(JSON.stringify(o)); add('>> '+JSON.stringify(o));}}
function conn(){
  ws=new WebSocket('ws://'+location.hostname+':81/');
  ws.onopen=function(){st.textContent='connected'; add('-- connected');};
  ws.onclose=function(){st.textContent='disconnected, retrying'; setTimeout(conn,1500);};
  ws.onmessage=function(e){add('<< '+e.data);};
}
conn();
</script>
)HTML";

static const char INFO_PAGE[] PROGMEM = R"HTML(<!doctype html>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>CYD Pad</title>
<style>body{font:16px system-ui;background:#101418;color:#e8edf2;margin:24px}a{color:#2e7dff}</style>
<h2>CYD Pad</h2>
<p>WebSocket endpoint: <code>ws://HOST:81/</code></p>
<p><a href="/test">Open the link test page</a></p>
)HTML";

/* ------------------------------------------------------------- websockets */

static void onWsEvent(uint8_t num, WStype_t type, uint8_t* payload, size_t len) {
  if (type == WStype_CONNECTED) {
    ws.sendTXT(num, "{\"t\":\"hi\",\"dev\":\"cyd-pad\",\"fw\":\"0.1\"}");
    return;
  }
  if (type == WStype_BIN) {
    /* Album art is sent in chunks: [0xA7][idx][total][len_lo][len_hi][data] */
    if (len >= 5 && payload[0] == 0xA7) {
      uint16_t n = (uint16_t)payload[3] | ((uint16_t)payload[4] << 8);
      if (len >= (size_t)5 + n)
        ui_art_chunk(payload[1], payload[2], payload + 5, n);
    }
    return;
  }
  if (type != WStype_TEXT) return;

  JsonDocument doc;
  if (deserializeJson(doc, (const char*)payload, len)) return;

  const char* t = doc["t"] | "";
  if (strcmp(t, "state") == 0) {
    ui_set_mic(doc["mic"] | false);
    if (doc["title"].is<const char*>()) ui_set_now(doc["title"]);
    else if (doc["now"].is<const char*>()) ui_set_now(doc["now"]);
    if (doc["artist"].is<const char*>()) ui_set_artist(doc["artist"]);
    ui_set_progress(doc["position"] | 0.0f, doc["duration"] | 0.0f);
    if (doc["apps"].is<JsonArray>()) {
      JsonArray a = doc["apps"];
      for (int i = 0; i < 4 && i < (int)a.size(); i++)
        ui_set_app(i, a[i] | "");
    }
  } else if (strcmp(t, "toast") == 0) {
    ui_toast(doc["text"] | "");
  }
}

/* -------------------------------------------------------------- http hooks */

static void handlePortal() { http.send_P(200, "text/html", PORTAL_PAGE); }
static void handleTest()   { http.send_P(200, "text/html", TEST_PAGE); }
static void handleInfo()   { http.send_P(200, "text/html", INFO_PAGE); }

static void handleState() {
  char b[96];
  snprintf(b, sizeof(b), "{\"ap\":%s,\"rssi\":%d,\"ip\":\"%s\"}",
           apMode ? "true" : "false",
           apMode ? 0 : WiFi.RSSI(),
           apMode ? WiFi.softAPIP().toString().c_str()
                  : WiFi.localIP().toString().c_str());
  http.send(200, "application/json", b);
}

static void handleSave() {
  String ssid = http.arg("ssid");
  String pass = http.arg("pass");
  if (!ssid.length()) { http.send(400, "text/plain", "ssid required"); return; }

  Preferences p;
  p.begin("wifi", false);
  p.putString("ssid", ssid);
  p.putString("pass", pass);
  p.end();

  http.send(200, "text/html",
            "<meta http-equiv='refresh' content='4;url=/'><h3>Saved. Rebooting...</h3>");
  delay(700);
  ESP.restart();
}

/* --------------------------------------------------------------- wifi boot */

static bool connectSta(const String& ssid, const String& pass) {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);            /* power save adds 100-300ms of jitter */
  WiFi.begin(ssid.c_str(), pass.c_str());

  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 12000) delay(100);
  return WiFi.status() == WL_CONNECTED;
}

static void startPortal() {
  apMode = true;
  WiFi.mode(WIFI_AP);
  WiFi.softAP("CYD-Pad");
  delay(200);

  dns.start(53, "*", WiFi.softAPIP());

  http.on("/", HTTP_GET, handlePortal);
  http.on("/save", HTTP_POST, handleSave);
  http.on("/test", HTTP_GET, handleTest);
  http.on("/api/state", HTTP_GET, handleState);
  http.onNotFound(handlePortal);
  http.begin();

  Serial.printf("AP portal: %s\n", WiFi.softAPIP().toString().c_str());
}

void net_begin() {
  Preferences p;
  /* readwrite so a first boot does not log a spurious
   * "nvs_open failed: NOT_FOUND" for the missing namespace. */
  p.begin("wifi", false);
  /* getString() logs an error when the key is absent, which is the normal
   * first-boot state, so check for the key first. */
  String ssid = p.isKey("ssid") ? p.getString("ssid", "") : String();
  String pass = p.isKey("pass") ? p.getString("pass", "") : String();
  p.end();

  if (ssid.length() && connectSta(ssid, pass)) {
    Serial.printf("wifi ok: %s\n", WiFi.localIP().toString().c_str());
    if (MDNS.begin("cyd-pad")) {
      MDNS.addService("cyd", "tcp", 81);
      Serial.println("mdns: cyd-pad.local");
    }
    http.on("/", HTTP_GET, handleInfo);
    http.on("/test", HTTP_GET, handleTest);
    http.on("/api/state", HTTP_GET, handleState);
    http.begin();
  } else {
    startPortal();
  }

  ws.begin();
  ws.onEvent(onWsEvent);

  ui_set_link(!apMode && WiFi.status() == WL_CONNECTED, WiFi.RSSI());
}

void net_loop() {
  if (apMode) dns.processNextRequest();
  http.handleClient();
  ws.loop();

  if (!apMode && WiFi.status() != WL_CONNECTED) {
    if (millis() - lastRetry > 5000) {
      lastRetry = millis();
      WiFi.reconnect();
    }
  }

  if (millis() - lastLinkUi > 2000) {
    lastLinkUi = millis();
    ui_set_link(!apMode && WiFi.status() == WL_CONNECTED, WiFi.RSSI());
  }
}

bool net_link_up() { return ws.connectedClients() > 0; }

void net_send_cmd(const char* id) {
  if (ws.connectedClients() == 0) {
    ui_toast("PC agent offline");
    return;
  }
  char b[96];
  snprintf(b, sizeof(b), "{\"t\":\"cmd\",\"id\":\"%s\"}", id);
  ws.broadcastTXT(b);
}

void net_send_raw(const char* json) {
  if (ws.connectedClients() > 0) ws.broadcastTXT(json);
}
