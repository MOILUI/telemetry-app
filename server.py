#!/usr/bin/env python3
"""
TelemetryCore — Backend API + Static File Server
Sert le dashboard, le SDK et expose toute l'API REST
Usage: python server.py
"""

import sqlite3
import json
import uuid
import time
import os
import mimetypes
from datetime import datetime, timedelta
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import threading

# ─── Config ──────────────────────────────────────────────────────────────────
PORT    = int(os.environ.get("PORT", 8765))
DB_PATH = os.environ.get("DB_PATH", "telemetry.db")
STATIC  = os.path.join(os.path.dirname(__file__), "static")

# ─── Base de données ──────────────────────────────────────────────────────────

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    c.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id          TEXT PRIMARY KEY,
            session_id  TEXT NOT NULL,
            device_id   TEXT NOT NULL,
            event_type  TEXT NOT NULL,
            event_name  TEXT NOT NULL,
            properties  TEXT,
            platform    TEXT,
            app_version TEXT,
            os_version  TEXT,
            country     TEXT,
            timestamp   REAL NOT NULL,
            created_at  TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id           TEXT PRIMARY KEY,
            device_id    TEXT NOT NULL,
            platform     TEXT,
            app_version  TEXT,
            os_version   TEXT,
            country      TEXT,
            started_at   REAL NOT NULL,
            ended_at     REAL,
            duration_s   REAL,
            screen_count INTEGER DEFAULT 0,
            event_count  INTEGER DEFAULT 0
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS metrics (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id  TEXT NOT NULL,
            device_id   TEXT NOT NULL,
            metric_name TEXT NOT NULL,
            value       REAL NOT NULL,
            unit        TEXT,
            timestamp   REAL NOT NULL
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS errors (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id  TEXT NOT NULL,
            device_id   TEXT NOT NULL,
            error_type  TEXT NOT NULL,
            message     TEXT,
            stack_trace TEXT,
            screen      TEXT,
            resolved    INTEGER DEFAULT 0,
            timestamp   REAL NOT NULL
        )
    """)

    c.execute("CREATE INDEX IF NOT EXISTS idx_events_ts     ON events(timestamp)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_events_type   ON events(event_type)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_events_device ON events(device_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_metrics_name  ON metrics(metric_name)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_errors_type   ON errors(error_type)")

    conn.commit()
    conn.close()
    print(f"✅ DB initialisée : {DB_PATH}")


# ─── Handler HTTP ─────────────────────────────────────────────────────────────

class TelemetryHandler(BaseHTTPRequestHandler):

    def log_message(self, fmt, *args):
        pass  # silence logs HTTP par défaut

    def cors(self):
        self.send_header("Access-Control-Allow-Origin",  "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Api-Key")

    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type",   "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.cors()
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, content_type):
        try:
            with open(path, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type",   content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control",  "no-cache")
            self.cors()
            self.end_headers()
            self.wfile.write(body)
        except FileNotFoundError:
            self.send_json({"error": "File not found"}, 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.end_headers()

    # ── Routes GET ────────────────────────────────────────────────────────

    def do_GET(self):
        parsed = urlparse(self.path)
        path   = parsed.path.rstrip("/") or "/"
        params = parse_qs(parsed.query)

        # ── Fichiers statiques ──
        if path == "/" or path == "/index.html":
            self.send_file(os.path.join(STATIC, "index.html"), "text/html; charset=utf-8")
        elif path == "/sdk.js":
            self.send_file(os.path.join(STATIC, "sdk.js"), "application/javascript")
        elif path == "/esp32.ino":
            self.send_file(os.path.join(STATIC, "esp32.ino"), "text/plain")

        # ── API ──
        elif path == "/api/health":
            self.send_json({"status": "ok", "ts": time.time(), "version": "1.0.0"})
        elif path == "/api/stats/overview":
            self._stats_overview(params)
        elif path == "/api/stats/events":
            self._stats_events(params)
        elif path == "/api/stats/metrics":
            self._stats_metrics(params)
        elif path == "/api/stats/errors":
            self._stats_errors(params)
        elif path == "/api/stats/devices":
            self._stats_devices(params)
        elif path == "/api/stats/retention":
            self._stats_retention(params)
        else:
            self.send_json({"error": "Not found"}, 404)

    # ── Routes POST ───────────────────────────────────────────────────────

    def do_POST(self):
        path   = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", 0))
        body   = json.loads(self.rfile.read(length)) if length else {}

        if path == "/api/events":
            self._ingest_events(body)
        elif path == "/api/sessions/start":
            self._start_session(body)
        elif path == "/api/sessions/end":
            self._end_session(body)
        elif path == "/api/metrics":
            self._ingest_metrics(body)
        elif path == "/api/errors":
            self._ingest_error(body)
        else:
            self.send_json({"error": "Not found"}, 404)

    # ── Ingestion ─────────────────────────────────────────────────────────

    def _ingest_events(self, body):
        events = body if isinstance(body, list) else [body]
        conn   = sqlite3.connect(DB_PATH)
        c      = conn.cursor()
        ok     = 0
        for ev in events:
            try:
                c.execute("""
                    INSERT INTO events
                        (id,session_id,device_id,event_type,event_name,
                         properties,platform,app_version,os_version,country,timestamp)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    ev.get("id", str(uuid.uuid4())),
                    ev.get("session_id", ""),
                    ev.get("device_id",  ""),
                    ev.get("event_type", "custom"),
                    ev.get("event_name", "unknown"),
                    json.dumps(ev.get("properties", {})),
                    ev.get("platform",    "unknown"),
                    ev.get("app_version", ""),
                    ev.get("os_version",  ""),
                    ev.get("country",     ""),
                    ev.get("timestamp",   time.time()),
                ))
                ok += 1
            except Exception:
                pass
        conn.commit()
        conn.close()
        self.send_json({"inserted": ok})

    def _start_session(self, body):
        conn = sqlite3.connect(DB_PATH)
        conn.execute("""
            INSERT OR IGNORE INTO sessions
                (id,device_id,platform,app_version,os_version,country,started_at)
            VALUES (?,?,?,?,?,?,?)
        """, (
            body.get("session_id", str(uuid.uuid4())),
            body.get("device_id",  ""),
            body.get("platform",    ""),
            body.get("app_version", ""),
            body.get("os_version",  ""),
            body.get("country",     ""),
            body.get("started_at",  time.time()),
        ))
        conn.commit()
        conn.close()
        self.send_json({"ok": True})

    def _end_session(self, body):
        conn  = sqlite3.connect(DB_PATH)
        ended = body.get("ended_at", time.time())
        conn.execute("""
            UPDATE sessions SET ended_at=?, duration_s=ended_at-started_at WHERE id=?
        """, (ended, body.get("session_id")))
        conn.commit()
        conn.close()
        self.send_json({"ok": True})

    def _ingest_metrics(self, body):
        metrics = body if isinstance(body, list) else [body]
        conn    = sqlite3.connect(DB_PATH)
        for m in metrics:
            conn.execute("""
                INSERT INTO metrics (session_id,device_id,metric_name,value,unit,timestamp)
                VALUES (?,?,?,?,?,?)
            """, (m.get("session_id",""), m.get("device_id",""),
                  m.get("name",""),       m.get("value",0),
                  m.get("unit",""),       m.get("timestamp", time.time())))
        conn.commit()
        conn.close()
        self.send_json({"ok": True})

    def _ingest_error(self, body):
        conn = sqlite3.connect(DB_PATH)
        conn.execute("""
            INSERT INTO errors
                (session_id,device_id,error_type,message,stack_trace,screen,timestamp)
            VALUES (?,?,?,?,?,?,?)
        """, (body.get("session_id",""), body.get("device_id",""),
              body.get("error_type","RuntimeError"), body.get("message",""),
              body.get("stack_trace",""), body.get("screen",""),
              body.get("timestamp", time.time())))
        conn.commit()
        conn.close()
        self.send_json({"ok": True})

    # ── Stats ─────────────────────────────────────────────────────────────

    def _stats_overview(self, params):
        since = float(params.get("since", [time.time() - 86400*7])[0])
        conn  = sqlite3.connect(DB_PATH)
        c     = conn.cursor()

        total_events   = c.execute("SELECT COUNT(*) FROM events   WHERE timestamp  >= ?", (since,)).fetchone()[0]
        total_sessions = c.execute("SELECT COUNT(*) FROM sessions WHERE started_at >= ?", (since,)).fetchone()[0]
        unique_devices = c.execute("SELECT COUNT(DISTINCT device_id) FROM events WHERE timestamp >= ?", (since,)).fetchone()[0]
        total_errors   = c.execute("SELECT COUNT(*) FROM errors   WHERE timestamp  >= ?", (since,)).fetchone()[0]
        avg_duration   = c.execute("SELECT AVG(duration_s) FROM sessions WHERE started_at >= ? AND duration_s IS NOT NULL", (since,)).fetchone()[0] or 0

        daily = []
        for i in range(7, -1, -1):
            d0 = time.time() - 86400*(i+1)
            d1 = time.time() - 86400*i
            n  = c.execute("SELECT COUNT(*) FROM events WHERE timestamp BETWEEN ? AND ?", (d0,d1)).fetchone()[0]
            daily.append({"label": (datetime.now()-timedelta(days=i)).strftime("%d/%m"), "count": n})

        top_events = c.execute("""
            SELECT event_name, COUNT(*) as n FROM events WHERE timestamp >= ?
            GROUP BY event_name ORDER BY n DESC LIMIT 8
        """, (since,)).fetchall()

        platforms = c.execute("""
            SELECT platform, COUNT(DISTINCT device_id) as n FROM events WHERE timestamp >= ?
            GROUP BY platform ORDER BY n DESC
        """, (since,)).fetchall()

        conn.close()
        self.send_json({
            "total_events":   total_events,
            "total_sessions": total_sessions,
            "unique_devices": unique_devices,
            "total_errors":   total_errors,
            "avg_session_s":  round(avg_duration, 1),
            "daily_trend":    daily,
            "top_events":     [{"name": r[0], "count": r[1]} for r in top_events],
            "platforms":      [{"name": r[0], "devices": r[1]} for r in platforms],
        })

    def _stats_events(self, params):
        since = float(params.get("since", [time.time() - 86400*7])[0])
        conn  = sqlite3.connect(DB_PATH)
        rows  = conn.execute("""
            SELECT event_type,event_name,COUNT(*) as n,MIN(timestamp),MAX(timestamp)
            FROM events WHERE timestamp >= ?
            GROUP BY event_type,event_name ORDER BY n DESC LIMIT 50
        """, (since,)).fetchall()
        conn.close()
        self.send_json([{
            "type": r[0], "name": r[1], "count": r[2],
            "first_seen": datetime.fromtimestamp(r[3]).strftime("%Y-%m-%d %H:%M"),
            "last_seen":  datetime.fromtimestamp(r[4]).strftime("%Y-%m-%d %H:%M"),
        } for r in rows])

    def _stats_metrics(self, params):
        since = float(params.get("since", [time.time() - 86400*7])[0])
        conn  = sqlite3.connect(DB_PATH)
        rows  = conn.execute("""
            SELECT metric_name,AVG(value),MIN(value),MAX(value),COUNT(*),unit
            FROM metrics WHERE timestamp >= ? GROUP BY metric_name ORDER BY metric_name
        """, (since,)).fetchall()
        conn.close()
        self.send_json([{
            "name": r[0], "avg": round(r[1],2),
            "min": round(r[2],2), "max": round(r[3],2),
            "samples": r[4], "unit": r[5]
        } for r in rows])

    def _stats_errors(self, params):
        since = float(params.get("since", [time.time() - 86400*7])[0])
        conn  = sqlite3.connect(DB_PATH)
        c     = conn.cursor()
        summary = c.execute("""
            SELECT error_type,COUNT(*) as n,MAX(timestamp) FROM errors WHERE timestamp >= ?
            GROUP BY error_type ORDER BY n DESC LIMIT 20
        """, (since,)).fetchall()
        recent = c.execute("""
            SELECT error_type,message,screen,timestamp FROM errors WHERE timestamp >= ?
            ORDER BY timestamp DESC LIMIT 10
        """, (since,)).fetchall()
        conn.close()
        self.send_json({
            "summary": [{"type":r[0],"count":r[1],"last_seen":datetime.fromtimestamp(r[2]).strftime("%Y-%m-%d %H:%M")} for r in summary],
            "recent":  [{"type":r[0],"message":r[1],"screen":r[2],"ts":datetime.fromtimestamp(r[3]).strftime("%Y-%m-%d %H:%M")} for r in recent],
        })

    def _stats_devices(self, params):
        since = float(params.get("since", [time.time() - 86400*7])[0])
        conn  = sqlite3.connect(DB_PATH)
        c     = conn.cursor()
        countries   = c.execute("SELECT country,COUNT(DISTINCT device_id) FROM events WHERE timestamp>=? GROUP BY country ORDER BY 2 DESC LIMIT 10", (since,)).fetchall()
        os_versions = c.execute("SELECT os_version,COUNT(DISTINCT device_id) FROM events WHERE timestamp>=? GROUP BY os_version ORDER BY 2 DESC LIMIT 10", (since,)).fetchall()
        app_versions= c.execute("SELECT app_version,COUNT(DISTINCT device_id) FROM events WHERE timestamp>=? GROUP BY app_version ORDER BY 2 DESC", (since,)).fetchall()
        conn.close()
        self.send_json({
            "countries":    [{"name":r[0],"devices":r[1]} for r in countries],
            "os_versions":  [{"name":r[0],"devices":r[1]} for r in os_versions],
            "app_versions": [{"name":r[0],"devices":r[1]} for r in app_versions],
        })

    def _stats_retention(self, params):
        conn = sqlite3.connect(DB_PATH)
        c    = conn.cursor()
        base = c.execute("SELECT COUNT(DISTINCT device_id) FROM events WHERE timestamp BETWEEN ? AND ?",
                         (time.time()-86400*30, time.time()-86400*23)).fetchone()[0] or 1
        retention = []
        for day in [1,3,7,14,30]:
            s = time.time() - 86400*(30-day)
            e = s + 86400
            returned = c.execute("""
                SELECT COUNT(DISTINCT device_id) FROM events WHERE timestamp BETWEEN ? AND ?
                AND device_id IN (SELECT DISTINCT device_id FROM events WHERE timestamp BETWEEN ? AND ?)
            """, (s,e, time.time()-86400*30, time.time()-86400*23)).fetchone()[0]
            retention.append({"day": f"J+{day}", "pct": round(returned/base*100, 1)})
        conn.close()
        self.send_json({"retention": retention, "base_users": base})


# ─── Main ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    init_db()
    server = HTTPServer(("0.0.0.0", PORT), TelemetryHandler)
    print(f"🚀 TelemetryCore démarré → http://0.0.0.0:{PORT}")
    print(f"   Dashboard : http://localhost:{PORT}/")
    print(f"   SDK       : http://localhost:{PORT}/sdk.js")
    print(f"   Health    : http://localhost:{PORT}/api/health")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n⛔ Arrêt du serveur")
