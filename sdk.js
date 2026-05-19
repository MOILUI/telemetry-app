/**
 * TelemetrySdk — SDK léger pour tracker events/erreurs/perf
 * Stratégie anti-gaspillage Firestore :
 *   - Bufferisation locale (localStorage) + flush groupé
 *   - 1 seul document Firestore par batch de N events
 *   - Flush toutes les FLUSH_INTERVAL ms OU quand buffer >= BATCH_SIZE
 *   - Pas de write si onglet caché (sauf beforeunload)
 */

(function (global) {
  "use strict";

  const VERSION = "1.0.0";
  const STORAGE_KEY = "__telemetry_buffer__";
  const BATCH_SIZE = 10;          // flush dès 10 events
  const FLUSH_INTERVAL = 8000;   // flush toutes les 8s

  // ── Config par défaut ──────────────────────────────────────────────────────
  let _cfg = {
    projectId: "",
    apiKey: "",
    appId: "",
    appName: "unknown",
    userId: null,
    debug: false,
  };

  let _db = null;
  let _flushTimer = null;
  let _sessionId = _uid();
  let _pageStart = Date.now();

  // ── Utilitaires ────────────────────────────────────────────────────────────
  function _uid() {
    return Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  }

  function _log(...args) {
    if (_cfg.debug) console.log("[Telemetry]", ...args);
  }

  // ── Buffer localStorage ────────────────────────────────────────────────────
  function _readBuffer() {
    try {
      return JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]");
    } catch { return []; }
  }

  function _writeBuffer(buf) {
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(buf)); } catch {}
  }

  function _pushEvent(event) {
    const buf = _readBuffer();
    buf.push(event);
    _writeBuffer(buf);
    _log("buffered", event.type, `(${buf.length}/${BATCH_SIZE})`);
    if (buf.length >= BATCH_SIZE) _flush();
  }

  // ── Flush vers Firestore ───────────────────────────────────────────────────
  async function _flush(force = false) {
    if (!_db) return;
    const buf = _readBuffer();
    if (!buf.length) return;
    if (!force && document.hidden) return; // pas de write si onglet caché

    _writeBuffer([]); // vider avant write pour éviter double-flush

    try {
      const { collection, addDoc, serverTimestamp } = await _importFirestore();

      // Regroupe en batches de BATCH_SIZE → 1 doc par batch
      for (let i = 0; i < buf.length; i += BATCH_SIZE) {
        const slice = buf.slice(i, i + BATCH_SIZE);
        await addDoc(collection(_db, "telemetry_batches"), {
          app: _cfg.appName,
          session: _sessionId,
          uid: _cfg.userId || null,
          ts: serverTimestamp(),
          events: slice,
          count: slice.length,
          v: VERSION,
        });
        _log(`flushed batch of ${slice.length} events`);
      }
    } catch (err) {
      _log("flush error — re-buffering", err.message);
      // Remettre en buffer si échec réseau
      const current = _readBuffer();
      _writeBuffer([...buf, ...current].slice(-50)); // max 50 en attente
    }
  }

  // Lazy import Firestore depuis le module global Firebase
  function _importFirestore() {
    return new Promise((resolve, reject) => {
      if (global.__firestore_exports__) return resolve(global.__firestore_exports__);
      // Ils sont injectés par le dashboard via window après init Firebase
      const check = setInterval(() => {
        if (global.__firestore_exports__) {
          clearInterval(check);
          resolve(global.__firestore_exports__);
        }
      }, 100);
      setTimeout(() => { clearInterval(check); reject(new Error("Firestore timeout")); }, 5000);
    });
  }

  // ── API publique ───────────────────────────────────────────────────────────
  const Telemetry = {

    /**
     * Initialise le SDK
     * @param {object} config - { projectId, apiKey, appId, appName, userId, debug }
     * @param {object} firestoreDb - instance Firestore déjà initialisée
     */
    init(config, firestoreDb) {
      Object.assign(_cfg, config);
      _db = firestoreDb;
      _sessionId = _uid();
      _pageStart = Date.now();

      // Flush périodique
      _flushTimer = setInterval(() => _flush(), FLUSH_INTERVAL);

      // Flush avant fermeture onglet
      window.addEventListener("beforeunload", () => {
        _pushEvent({ type: "page_exit", duration: Date.now() - _pageStart, url: location.href });
        _flush(true);
      });

      // Capturer erreurs globales
      window.addEventListener("error", (e) => {
        Telemetry.trackError(e.message, e.filename, e.lineno);
      });
      window.addEventListener("unhandledrejection", (e) => {
        Telemetry.trackError(String(e.reason), "promise", 0);
      });

      // Page view automatique
      Telemetry.trackPageView();
      _log("initialized", _cfg.appName, "session:", _sessionId);
      return Telemetry;
    },

    /** Tracker une page vue */
    trackPageView(url = location.href, title = document.title) {
      _pushEvent({ type: "page_view", url, title, ts: Date.now(), ref: document.referrer || null });
    },

    /** Tracker un event custom */
    track(name, props = {}) {
      _pushEvent({ type: "event", name, props, url: location.href, ts: Date.now() });
    },

    /** Tracker une erreur */
    trackError(message, source = "", line = 0) {
      _pushEvent({ type: "error", message: String(message).slice(0, 300), source, line, url: location.href, ts: Date.now() });
    },

    /** Tracker une métrique de performance */
    trackPerf(name, value, unit = "ms") {
      _pushEvent({ type: "perf", name, value, unit, url: location.href, ts: Date.now() });
    },

    /** Mesure auto des Core Web Vitals si disponibles */
    trackWebVitals() {
      if (!("PerformanceObserver" in window)) return;
      // LCP
      new PerformanceObserver((list) => {
        const e = list.getEntries().at(-1);
        if (e) Telemetry.trackPerf("LCP", Math.round(e.startTime));
      }).observe({ type: "largest-contentful-paint", buffered: true });

      // FID / INP
      new PerformanceObserver((list) => {
        list.getEntries().forEach(e => {
          Telemetry.trackPerf(e.entryType === "first-input" ? "FID" : "INP", Math.round(e.processingStart - e.startTime));
        });
      }).observe({ type: "first-input", buffered: true });

      // CLS
      let clsValue = 0;
      new PerformanceObserver((list) => {
        list.getEntries().forEach(e => { if (!e.hadRecentInput) clsValue += e.value; });
      }).observe({ type: "layout-shift", buffered: true });
      window.addEventListener("beforeunload", () => Telemetry.trackPerf("CLS", Math.round(clsValue * 1000) / 1000, "score"));
    },

    /** Flush manuel */
    flush: () => _flush(true),

    /** ID de session courant */
    get sessionId() { return _sessionId; },
  };

  global.Telemetry = Telemetry;
})(window);
