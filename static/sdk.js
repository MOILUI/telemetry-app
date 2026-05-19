/**
 * TelemetryCore SDK — Client JavaScript
 * Capture et envoie les événements vers le backend TelemetryCore
 *
 * Usage:
 *   const t = new TelemetrySDK({ endpoint: "http://localhost:8765", appVersion: "1.0.0" });
 *   t.track("button_click", { screen: "Home", button: "signup" });
 *   t.trackError(new Error("Something broke"), "HomeScreen");
 *   t.trackMetric("load_time_ms", 342, "ms");
 */

class TelemetrySDK {
    constructor(config = {}) {
        this.endpoint    = config.endpoint    || "http://localhost:8765";
        this.appVersion  = config.appVersion  || "1.0.0";
        this.platform    = config.platform    || this._detectPlatform();
        this.osVersion   = config.osVersion   || this._detectOS();
        this.country     = config.country     || "";
        this.batchSize   = config.batchSize   || 20;
        this.flushMs     = config.flushMs     || 3000;
        this.debug       = config.debug       || false;

        this.deviceId    = this._getOrCreateDeviceId();
        this.sessionId   = this._generateId();
        this._queue      = [];
        this._timer      = null;
        this._sessionStart = Date.now() / 1000;

        this._startSession();
        this._startFlushTimer();
        this._setupAutoCapture();

        if (this.debug) console.log(`[Telemetry] Init OK — device=${this.deviceId} session=${this.sessionId}`);
    }

    // ── API publique ──────────────────────────────────────────────────────

    /** Envoie un événement custom */
    track(eventName, properties = {}, eventType = "custom") {
        const event = {
            id:          this._generateId(),
            session_id:  this.sessionId,
            device_id:   this.deviceId,
            event_type:  eventType,
            event_name:  eventName,
            properties,
            platform:    this.platform,
            app_version: this.appVersion,
            os_version:  this.osVersion,
            country:     this.country,
            timestamp:   Date.now() / 1000,
        };
        this._queue.push(event);
        if (this._queue.length >= this.batchSize) this.flush();
        if (this.debug) console.log(`[Telemetry] track: ${eventName}`, properties);
        return this;
    }

    /** Capture un écran / page vue */
    trackScreen(screenName, properties = {}) {
        return this.track(screenName, { ...properties, screen: screenName }, "screen_view");
    }

    /** Capture un événement d'interface */
    trackAction(action, element, properties = {}) {
        return this.track(action, { element, ...properties }, "user_action");
    }

    /** Enregistre une erreur */
    trackError(error, screen = "", extra = {}) {
        const payload = {
            session_id:  this.sessionId,
            device_id:   this.deviceId,
            error_type:  error.name || "Error",
            message:     error.message || String(error),
            stack_trace: error.stack   || "",
            screen,
            timestamp:   Date.now() / 1000,
            ...extra,
        };
        this._post("/api/errors", payload);
        return this;
    }

    /** Enregistre une métrique de performance */
    trackMetric(name, value, unit = "") {
        const payload = {
            session_id: this.sessionId,
            device_id:  this.deviceId,
            name, value, unit,
            timestamp:  Date.now() / 1000,
        };
        this._post("/api/metrics", [payload]);
        return this;
    }

    /** Mesure le temps d'une opération async */
    async measure(name, fn, unit = "ms") {
        const t0 = performance.now();
        const result = await fn();
        this.trackMetric(name, Math.round(performance.now() - t0), unit);
        return result;
    }

    /** Vide la file d'événements vers le serveur */
    flush() {
        if (this._queue.length === 0) return;
        const batch = this._queue.splice(0, this.batchSize);
        this._post("/api/events", batch);
        if (this.debug) console.log(`[Telemetry] flush: ${batch.length} events`);
    }

    /** Termine la session proprement */
    endSession() {
        this.flush();
        this._post("/api/sessions/end", {
            session_id: this.sessionId,
            ended_at:   Date.now() / 1000,
        });
        clearInterval(this._timer);
    }

    // ── Interne ──────────────────────────────────────────────────────────

    _startSession() {
        this._post("/api/sessions/start", {
            session_id:  this.sessionId,
            device_id:   this.deviceId,
            platform:    this.platform,
            app_version: this.appVersion,
            os_version:  this.osVersion,
            country:     this.country,
            started_at:  this._sessionStart,
        });
    }

    _startFlushTimer() {
        this._timer = setInterval(() => this.flush(), this.flushMs);
    }

    _setupAutoCapture() {
        // Capture automatique des clics
        if (typeof document !== "undefined") {
            document.addEventListener("click", (e) => {
                const el = e.target;
                const name = el.dataset.telemetry || el.id || el.className || el.tagName;
                this.trackAction("click", name, {
                    tag:  el.tagName,
                    text: el.innerText?.slice(0, 50),
                    href: el.href || undefined,
                });
            }, true);

            // Capture des erreurs JS non gérées
            window.addEventListener("error", (e) => {
                this.trackError(e.error || new Error(e.message), window.location?.pathname);
            });

            // Capture des rejections de promesses
            window.addEventListener("unhandledrejection", (e) => {
                this.trackError(new Error(String(e.reason)), window.location?.pathname);
            });

            // Fin de session sur fermeture
            window.addEventListener("beforeunload", () => this.endSession());

            // Capture de navigation (SPA)
            const origPush = history.pushState;
            history.pushState = (...args) => {
                origPush.apply(history, args);
                this.trackScreen(window.location.pathname);
            };
        }
    }

    _post(path, data) {
        const url = `${this.endpoint}${path}`;
        if (typeof fetch !== "undefined") {
            fetch(url, {
                method:  "POST",
                headers: { "Content-Type": "application/json" },
                body:    JSON.stringify(data),
                keepalive: true,
            }).catch(() => {});
        }
    }

    _generateId() {
        return ([1e7]+-1e3+-4e3+-8e3+-1e11).replace(/[018]/g,
            c => (c^crypto.getRandomValues(new Uint8Array(1))[0]&15>>c/4).toString(16));
    }

    _getOrCreateDeviceId() {
        const key = "_tc_device_id";
        try {
            let id = localStorage.getItem(key);
            if (!id) { id = this._generateId(); localStorage.setItem(key, id); }
            return id;
        } catch {
            return this._generateId();
        }
    }

    _detectPlatform() {
        if (typeof navigator === "undefined") return "server";
        const ua = navigator.userAgent;
        if (/iPhone|iPad|iPod/.test(ua)) return "iOS";
        if (/Android/.test(ua))          return "Android";
        if (/Windows/.test(ua))          return "Windows";
        if (/Mac/.test(ua))              return "macOS";
        return "Web";
    }

    _detectOS() {
        if (typeof navigator === "undefined") return "";
        const ua = navigator.userAgent;
        const match = ua.match(/OS ([\d_]+)/) || ua.match(/Android ([\d.]+)/);
        return match ? match[1].replace(/_/g, ".") : navigator.platform || "";
    }
}

// Export pour Node.js / bundlers
if (typeof module !== "undefined") module.exports = TelemetrySDK;
