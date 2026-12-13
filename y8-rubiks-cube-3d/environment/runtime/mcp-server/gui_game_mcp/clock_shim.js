// Injected before any page script via Playwright context.add_init_script().
// Provides:
//   1. Deterministic PRNG (Math.random & crypto.getRandomValues) when seed != null.
//   2. Gated-rAF Virtual Clock ("virtual" mode) that freezes game time & rAF while the
//      LLM is thinking between MCP calls, and resumes smoothly during action execution.
(function (CONFIG) {
  "use strict";

  var seed = CONFIG && CONFIG.seed !== undefined ? CONFIG.seed : null;
  var hasSeed = seed !== null && seed !== undefined;
  var clockMode = (CONFIG && CONFIG.clockMode) || "virtual";
  // Derive deterministic epoch from seed so engines seeding PRNGs from Date.now() / _time()
  // (such as Unity 2017 WebGL) produce genuinely distinct scrambles per seed while preserving
  // the canonical epoch for default seed 20260401 and real wall time when seed === null ("random").
  var BASE_EPOCH_MS = 1700000000000; // 2023-11-14T22:13:20Z (canonical for seed 20260401)
  if (!hasSeed) {
    BASE_EPOCH_MS = window.Date.now();
  } else if (Number(seed) !== 20260401) {
    var sMix = Math.imul(((Number(seed) >>> 0) ^ 0x9E3779B9) >>> 0, 0x85EBCA6B) >>> 0;
    sMix = Math.imul((sMix ^ (sMix >>> 13)) >>> 0, 0xC2B2AE35) >>> 0;
    sMix = (sMix ^ (sMix >>> 16)) >>> 0;
    BASE_EPOCH_MS = 1700000000000 + ((sMix % 31536000) + 1) * 1000;
  }

  // -------------------------------------------------------------------------
  // 1. Deterministic PRNG (Mulberry32)
  // -------------------------------------------------------------------------
  if (seed !== null && seed !== undefined) {
    var state = (Number(seed) >>> 0) || 1;
    function nextUint32() {
      state = (state + 0x6D2B79F5) >>> 0;
      var t = Math.imul(state ^ (state >>> 15), 1 | state);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return (t ^ (t >>> 14)) >>> 0;
    }
    Math.random = function () {
      return nextUint32() / 4294967296;
    };
    if (window.crypto && typeof window.crypto.getRandomValues === "function") {
      try {
        var origGetRandomValues = window.crypto.getRandomValues.bind(window.crypto);
        Object.defineProperty(window.crypto, "getRandomValues", {
          configurable: true,
          writable: true,
          value: function (typedArray) {
            if (!typedArray || !typedArray.buffer) {
              return origGetRandomValues(typedArray);
            }
            var bytes = new Uint8Array(
              typedArray.buffer,
              typedArray.byteOffset,
              typedArray.byteLength
            );
            for (var i = 0; i < bytes.length; i++) {
              bytes[i] = nextUint32() & 0xff;
            }
            return typedArray;
          }
        });
      } catch (e) {
        // Fallback silently if crypto.getRandomValues is non-configurable.
      }
    }
  }

  // -------------------------------------------------------------------------
  // 2. Gated-rAF Virtual Clock
  // -------------------------------------------------------------------------
  var origPerfNow = window.performance.now.bind(window.performance);
  var origDate = window.Date;
  var origDateNow = origDate.now.bind(origDate);
  var origRAF = window.requestAnimationFrame.bind(window);
  var origCancelRAF = window.cancelAnimationFrame.bind(window);
  var origSetTimeout = window.setTimeout.bind(window);
  var origClearTimeout = window.clearTimeout.bind(window);
  var origSetInterval = window.setInterval.bind(window);
  var origClearInterval = window.clearInterval.bind(window);

  var engaged = false; // stays false during initial engine/WASM/IDBFS boot
  var engagedAtVNow = null;
  var engagedAtWallMs = null;
  var paused = false;
  var budgetUntil = null;
  var vNow = 0.0;
  var lastWallMs = origPerfNow();
  var rafPumpScheduled = false;
  var nextRafId = 1;
  var rafQueue = new Map();
  var nextTimerId = 100000;
  var timers = new Map(); // id -> { fn, args, due, interval, isInterval }
  var schedulePump = function () {};

  function syncWall() {
    var w = origPerfNow();
    if (!paused) {
      var delta = w - lastWallMs;
      if (delta < 0) delta = 0;
      if (engaged && delta > 33.333) delta = 33.333; // prevent huge Time.deltaTime spikes
      if (budgetUntil !== null && vNow + delta >= budgetUntil) {
        vNow = budgetUntil;
        paused = true;
        budgetUntil = null;
      } else {
        vNow += delta;
      }
    }
    lastWallMs = w;
    return vNow;
  }

  function markEngaged() {
    if (!engaged) {
      engagedAtVNow = syncWall();
      engagedAtWallMs = origPerfNow();
      engaged = true;
    }
  }

  function currentEpochMs() {
    if (clockMode === "virtual") {
      if (hasSeed) {
        // Pin Date.now() / _time() / _gettimeofday() to exact BASE_EPOCH_MS during cold boot
        // (!engaged) so boot-latency jitter can never cross a 1-second boundary and change
        // Unity's Random::SetSeed(_time(0)) across cold starts with the same fixed seed.
        if (!engaged) return BASE_EPOCH_MS;
        return Math.floor(BASE_EPOCH_MS + Math.max(0, syncWall() - engagedAtVNow));
      }
      return Math.floor(BASE_EPOCH_MS + syncWall());
    }
    if (hasSeed) {
      if (!engaged) return BASE_EPOCH_MS;
      return Math.floor(BASE_EPOCH_MS + Math.max(0, origPerfNow() - engagedAtWallMs));
    }
    return origDateNow();
  }

  if (clockMode === "virtual" || hasSeed) {
    // Override Date.now & no-arg new Date()
    var PatchedDate = function () {
      if (!(this instanceof PatchedDate)) {
        return new origDate(currentEpochMs()).toString();
      }
      if (arguments.length === 0) {
        return new origDate(currentEpochMs());
      }
      if (arguments.length === 1) {
        return new origDate(arguments[0]);
      }
      return new origDate(
        arguments[0],
        arguments[1],
        arguments.length > 2 ? arguments[2] : 1,
        arguments.length > 3 ? arguments[3] : 0,
        arguments.length > 4 ? arguments[4] : 0,
        arguments.length > 5 ? arguments[5] : 0,
        arguments.length > 6 ? arguments[6] : 0
      );
    };
    PatchedDate.prototype = origDate.prototype;
    PatchedDate.UTC = origDate.UTC;
    PatchedDate.parse = origDate.parse;
    PatchedDate.now = function () {
      return currentEpochMs();
    };
    window.Date = PatchedDate;
  }

  if (clockMode === "virtual") {
    // Override performance.now
    try {
      Object.defineProperty(window.performance, "now", {
        configurable: true,
        writable: true,
        value: function () {
          return syncWall();
        }
      });
    } catch (e) {}

    function drainTimers() {
      var now = syncWall();
      var toRun = [];
      timers.forEach(function (t, id) {
        if (t.due <= now) {
          toRun.push([id, t]);
        }
      });
      toRun.sort(function (a, b) { return a[1].due - b[1].due; });
      for (var i = 0; i < toRun.length; i++) {
        var id = toRun[i][0];
        var t = toRun[i][1];
        if (!timers.has(id)) continue;
        if (t.isInterval) {
          t.due = now + Math.max(t.interval, 16);
        } else {
          timers.delete(id);
        }
        try {
          if (typeof t.fn === "function") {
            t.fn.apply(window, t.args);
          }
        } catch (err) {
          console.error("vclock timer error:", err);
        }
      }
    }

    function pumpFrame() {
      rafPumpScheduled = false;
      if (paused) return;
      var ts = syncWall();
      drainTimers();
      var batch = Array.from(rafQueue.entries());
      rafQueue.clear();
      for (var i = 0; i < batch.length; i++) {
        try {
          batch[i][1](ts);
        } catch (err) {
          console.error("vclock rAF error:", err);
        }
      }
      if (!paused && (rafQueue.size > 0 || timers.size > 0 || budgetUntil !== null)) {
        schedulePump();
      }
    }

    schedulePump = function () {
      if (rafPumpScheduled || paused) return;
      rafPumpScheduled = true;
      origRAF(pumpFrame);
    };

    window.requestAnimationFrame = function (cb) {
      var id = nextRafId++;
      rafQueue.set(id, cb);
      if (!paused) schedulePump();
      return id;
    };

    window.cancelAnimationFrame = function (id) {
      rafQueue.delete(id);
    };

    window.setTimeout = function (fn, delay) {
      var args = Array.prototype.slice.call(arguments, 2);
      var ms = Math.max(0, Number(delay) || 0);
      if (!engaged) {
        return origSetTimeout.apply(window, arguments);
      }
      var id = nextTimerId++;
      timers.set(id, { fn: fn, args: args, due: syncWall() + ms, interval: 0, isInterval: false });
      if (!paused) schedulePump();
      return id;
    };

    window.clearTimeout = function (id) {
      if (timers.has(id)) {
        timers.delete(id);
      } else {
        origClearTimeout(id);
      }
    };

    window.setInterval = function (fn, delay) {
      var args = Array.prototype.slice.call(arguments, 2);
      var ms = Math.max(16, Number(delay) || 16);
      if (!engaged) {
        return origSetInterval.apply(window, arguments);
      }
      var id = nextTimerId++;
      timers.set(id, { fn: fn, args: args, due: syncWall() + ms, interval: ms, isInterval: true });
      if (!paused) schedulePump();
      return id;
    };

    window.clearInterval = function (id) {
      if (timers.has(id)) {
        timers.delete(id);
      } else {
        origClearInterval(id);
      }
    };
  }

  window.__VCLOCK__ = {
    mode: clockMode,
    seed: seed,
    engage: function () {
      markEngaged();
    },
    pause: function () {
      markEngaged();
      if (clockMode !== "virtual") return;
      syncWall();
      budgetUntil = null;
      paused = true;
    },
    resume: function () {
      if (clockMode !== "virtual") return;
      budgetUntil = null;
      lastWallMs = origPerfNow();
      paused = false;
      if (rafQueue.size > 0 || timers.size > 0) {
        schedulePump();
      }
    },
    resumeUntil: function (targetMs) {
      markEngaged();
      if (clockMode !== "virtual") return;
      var target = Number(targetMs);
      if (!Number.isFinite(target) || vNow >= target) {
        budgetUntil = null;
        paused = true;
        return;
      }
      budgetUntil = target;
      lastWallMs = origPerfNow();
      paused = false;
      schedulePump();
    },
    now: function () {
      return syncWall();
    },
    isPaused: function () {
      return paused;
    }
  };
})(window.__GUI_GAME_SHIM_CONFIG__ || {});
