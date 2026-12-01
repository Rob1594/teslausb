/* Dashcam archive viewer: lists the web copies in copies/index.json and
   plays them. One video per event holds all six cameras in a 3x2 grid;
   picking a camera scales the video so that tile fills the frame. */
(function () {
  "use strict";

  var COPIES = "copies/";
  var KIND_NAMES = { sentry: "Sentry", saved: "Saved", recent: "Drive" };
  var REASONS = {
    sentry_aware_object_detection: "Something came close",
    sentry_aware_accel: "Bump detected",
    user_interaction_honk: "Saved with the horn",
    user_interaction_dashcam_icon_tapped: "Saved from the screen",
    user_interaction_dashcam_panel_save: "Saved from the screen",
    user_interaction_voice: "Saved by voice",
    user_interaction_dashcam_launcher_action_tapped: "Saved from the screen"
  };
  var LEAD_IN = 10;   // start this many seconds before the event moment

  var $ = function (id) { return document.getElementById(id); };
  var video = $("video"), stage = $("stage"), seek = $("seek");
  var state = { events: [], kind: "all", current: null, zoom: -1, generated: 0,
                seeking: false };

  // ------------------------------------------------------------- helpers
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function parseLocal(s) {   // "2026-11-30T17:34:39" as local wall time
    var m = /^(\d+)-(\d+)-(\d+)T(\d+):(\d+):(\d+)/.exec(s || "");
    return m ? new Date(+m[1], m[2] - 1, +m[3], +m[4], +m[5], +m[6]) : null;
  }
  function timeOf(d, seconds) {
    return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit",
      second: seconds ? "2-digit" : undefined });
  }
  function dayKey(d) {
    return d.getFullYear() + "-" + (d.getMonth() + 1) + "-" + d.getDate();
  }
  function dayTitle(d) {
    var today = new Date(); today.setHours(0, 0, 0, 0);
    var that = new Date(d); that.setHours(0, 0, 0, 0);
    var diff = Math.round((today - that) / 86400000);
    if (diff === 0) return "Today";
    if (diff === 1) return "Yesterday";
    return d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  }
  function mmss(t) {
    t = Math.max(0, Math.floor(t));
    var h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), s = t % 60;
    return (h ? h + ":" + (m < 10 ? "0" : "") : "") + m + ":" + (s < 10 ? "0" : "") + s;
  }
  function reasonText(ev) {
    var r = ev.reason || "";
    if (REASONS[r]) return REASONS[r];
    if (r.indexOf("sentry_aware_accel") === 0) return REASONS.sentry_aware_accel;
    if (!r) return KIND_NAMES[ev.kind] || "";
    r = r.replace(/^user_interaction_/, "").replace(/_/g, " ");
    return r.charAt(0).toUpperCase() + r.slice(1);
  }
  function place(ev) {
    if (ev.street && ev.city) return ev.street + ", " + ev.city;
    return ev.city || ev.street || "Unknown place";
  }
  function wallClock(ev, t) {
    var tl = ev.timeline || [];
    for (var i = 0; i < tl.length; i++) {
      var p = tl[i];
      if (t >= p.offset && t < p.offset + p.duration + 0.05) {
        var d = parseLocal(p.start);
        return d ? new Date(d.getTime() + (t - p.offset) * 1000) : null;
      }
    }
    return null;
  }

  // ------------------------------------------------------------- list
  function visible() {
    return state.events.filter(function (ev) {
      return state.kind === "all" || ev.kind === state.kind;
    });
  }

  function renderList() {
    var days = $("days");
    days.textContent = "";
    var groups = [], byKey = {};
    visible().forEach(function (ev) {
      var d = parseLocal(ev.start);
      if (!d) return;
      var k = dayKey(d);
      if (!byKey[k]) { byKey[k] = { date: d, events: [] }; groups.push(byKey[k]); }
      byKey[k].events.push(ev);
    });
    groups.forEach(function (g) {
      var li = el("li", "day");
      var h = el("h3", null, dayTitle(g.date));
      h.appendChild(el("small", null, g.events.length + (g.events.length === 1 ? " event" : " events")));
      li.appendChild(h);
      var ol = el("ol", "events");
      g.events.forEach(function (ev) {
        var item = el("li");
        var b = el("button", "event");
        b.type = "button";
        b.dataset.kind = ev.kind;
        b.dataset.id = ev.id;
        if (state.current && state.current.id === ev.id) b.setAttribute("aria-current", "true");
        var img = el("img");
        img.alt = "";
        img.loading = "lazy";
        img.src = COPIES + ev.thumb;
        b.appendChild(img);
        var info = el("div");
        info.appendChild(el("div", "t", timeOf(parseLocal(ev.trigger || ev.start), false)));
        info.appendChild(el("div", "p", place(ev)));
        info.appendChild(el("div", "r", reasonText(ev) + ", " + mmss(ev.duration)));
        b.appendChild(info);
        b.addEventListener("click", function () {
          open(ev, true);
          if (window.matchMedia("(max-width: 860px)").matches) {
            $("player").scrollIntoView({ behavior: "smooth", block: "start" });
          }
        });
        item.appendChild(b);
        ol.appendChild(item);
      });
      li.appendChild(ol);
      days.appendChild(li);
    });
    if (!groups.length) {
      var p = el("li", "note", state.events.length
        ? "Nothing here with this filter."
        : "No web copies yet. One is made for each Saved and Sentry event in the archive; the first ones appear a few minutes after the builder starts.");
      days.appendChild(p);
    }
  }

  // ------------------------------------------------------------- player
  function setZoom(i) {
    state.zoom = i;
    var ev = state.current;
    if (i < 0 || !ev) {
      video.style.transform = "";
      stage.classList.remove("zoomed");
      $("zoomlabel").hidden = true;
    } else {
      var col = i % 3, row = Math.floor(i / 3);
      video.style.transform = "scale(3) translate(" + (-col * 100 / 3) + "%, " + (-row * 50) + "%)";
      stage.classList.add("zoomed");
      $("zoomlabel").textContent = ev.layout.labels[i];
      $("zoomlabel").hidden = false;
    }
    Array.prototype.forEach.call($("cams").children, function (b) {
      b.setAttribute("aria-pressed", String(+b.dataset.cam === i));
    });
  }

  function renderCams(ev) {
    var cams = $("cams"), tiles = $("tiles");
    cams.textContent = ""; tiles.textContent = "";
    var all = el("button", null, "All cameras");
    all.type = "button"; all.dataset.cam = "-1";
    cams.appendChild(all);
    ev.layout.labels.forEach(function (label, i) {
      var b = el("button", null, label);
      b.type = "button"; b.dataset.cam = String(i);
      cams.appendChild(b);
      tiles.appendChild(el("span", null, label));
    });
    Array.prototype.forEach.call(cams.children, function (b) {
      b.addEventListener("click", function () { setZoom(+b.dataset.cam); });
    });
  }

  function renderMarks(ev) {
    var marks = $("marks");
    marks.textContent = "";
    if (!ev.duration) return;
    (ev.timeline || []).forEach(function (p, i) {
      if (i === 0) return;
      var prev = ev.timeline[i - 1];
      var expected = parseLocal(prev.start).getTime() + prev.duration * 1000;
      if (parseLocal(p.start).getTime() - expected > 5000) {
        var g = el("i", "gap");
        g.style.left = (p.offset / ev.duration * 100) + "%";
        g.title = "Camera was off";
        marks.appendChild(g);
      }
    });
    if (ev.trigger_at != null) {
      var t = el("i");
      t.style.left = (ev.trigger_at / ev.duration * 100) + "%";
      marks.appendChild(t);
    }
  }

  function open(ev, play) {
    state.current = ev;
    if (location.hash.slice(1) !== ev.id) history.replaceState(null, "", "#" + ev.id);
    Array.prototype.forEach.call(document.querySelectorAll(".event"), function (b) {
      if (b.dataset.id === ev.id) b.setAttribute("aria-current", "true");
      else b.removeAttribute("aria-current");
    });
    $("empty").hidden = true;
    $("place").textContent = place(ev);
    var when = $("when");
    when.textContent = "";
    when.appendChild(el("span", "kind " + ev.kind, KIND_NAMES[ev.kind] || ev.kind));
    var start = parseLocal(ev.start), trig = parseLocal(ev.trigger || "");
    when.appendChild(document.createTextNode(
      ", " + reasonText(ev).replace(/^./, function (c) { return c.toLowerCase(); }) +
      (trig ? " at " + timeOf(trig, true) : "") + ". " +
      start.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" }) +
      ", " + mmss(ev.duration) + " of footage."));
    var map = $("map-link");
    if (ev.lat != null && ev.lon != null) {
      map.href = "https://www.openstreetmap.org/?mlat=" + ev.lat + "&mlon=" + ev.lon +
        "#map=17/" + ev.lat + "/" + ev.lon;
      map.hidden = false;
    } else map.hidden = true;
    var dl = $("download-link");
    dl.href = COPIES + ev.video;
    dl.setAttribute("download", ev.id + ".mp4");
    dl.hidden = false;
    $("to-trigger").hidden = ev.trigger_at == null;
    var tw = ev.layout.tile[0], th = ev.layout.tile[1];
    stage.style.setProperty("--tile-ratio", String(tw / th));
    stage.style.setProperty("--mosaic-ratio", String(tw * 3 / (th * 2)));
    renderCams(ev);
    renderMarks(ev);
    setZoom(-1);
    video.src = COPIES + ev.video;
    video.playbackRate = currentRate();
    var startAt = ev.trigger_at != null ? Math.max(0, ev.trigger_at - LEAD_IN) : 0;
    video.addEventListener("loadedmetadata", function once() {
      video.removeEventListener("loadedmetadata", once);
      video.currentTime = Math.min(startAt, Math.max(0, video.duration - 1));
      if (play) video.play().catch(function () {});
    });
    seek.max = String(ev.duration || 1);
    update();
  }

  function currentRate() {
    var b = document.querySelector(".cluster [aria-pressed=true]");
    return b ? +b.dataset.rate : 1;
  }

  function update() {
    var ev = state.current;
    if (!ev) return;
    var t = video.currentTime || 0;
    var d = wallClock(ev, t);
    $("clock-time").textContent = d ? timeOf(d, true) : "--:--:--";
    $("clock-pos").textContent = mmss(t) + " / " + mmss(ev.duration);
    if (!state.seeking) seek.value = String(t);
    seek.style.setProperty("--p", (t / (ev.duration || 1) * 100) + "%");
    var playing = !video.paused && !video.ended;
    $("play-icon").setAttribute("d", playing ? "M7 5h4v14H7zM13 5h4v14h-4z" : "M8 5v14l11-7z");
    $("play").setAttribute("aria-label", playing ? "Pause" : "Play");
  }

  function togglePlay() {
    if (!state.current) return;
    if (video.paused || video.ended) video.play().catch(function () {});
    else video.pause();
  }

  // ------------------------------------------------------------- data
  function load() {
    return fetch(COPIES + "index.json", { cache: "no-store" })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (data) {
        state.generated = data.generated;
        state.events = data.events || [];
        var hasRecent = state.events.some(function (e) { return e.kind === "recent"; });
        document.querySelector('[data-kind="recent"]').hidden = !hasRecent;
        var note = $("note");
        note.textContent = "";
        if (data.encrypted) {
          note.appendChild(document.createTextNode(
            data.encrypted + (data.encrypted === 1 ? " encrypted event isn't" : " encrypted events aren't") +
            " listed here. Play them in "));
          var a = el("a", null, "TeslaCamPlayer");
          a.href = $("original-link").href;
          note.appendChild(a);
          note.appendChild(document.createTextNode("."));
        }
        renderList();
        if (state.current) {
          var same = state.events.filter(function (e) { return e.id === state.current.id; })[0];
          if (same) state.current = same;
        } else {
          var want = location.hash.slice(1);
          var ev = state.events.filter(function (e) { return e.id === want; })[0] || visible()[0];
          if (ev) open(ev, false);
          else { $("empty").textContent = "No web copies yet."; $("empty").hidden = false; }
        }
      })
      .catch(function () {
        $("empty").textContent = "Can't load the event list. The web copy builder may still be starting.";
        $("empty").hidden = false;
      });
  }

  function pollStatus() {
    fetch(COPIES + "status.json", { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (s) {
        var out = $("status");
        out.textContent = "";
        if (!s) return;
        if (s.state === "building") {
          out.appendChild(el("span", "busy",
            "Making web copies: event " + s.position + " of " + s.queued +
            ", minute " + s.piece + " of " + s.pieces));
        } else if (s.state === "idle") {
          var msg = s.ready + (s.ready === 1 ? " event ready" : " events ready");
          if (s.waiting) msg += ", " + s.waiting + " waiting for the archive to finish copying";
          out.textContent = msg;
        } else if (s.state === "error") {
          out.textContent = "The builder hit an error. Check the app's logs on the NAS.";
        }
      })
      .catch(function () {})
      .then(function () {
        return fetch(COPIES + "index.json", { method: "HEAD", cache: "no-store" });
      })
      .then(function (r) {
        var lm = r && r.headers.get("Last-Modified");
        if (lm && state.lastModified && lm !== state.lastModified) load();
        if (lm) state.lastModified = lm;
      })
      .catch(function () {});
  }

  // ------------------------------------------------------------- wiring
  $("original-link").href = location.protocol + "//" + location.hostname + ":5000/";

  document.querySelectorAll(".filters button").forEach(function (b) {
    b.addEventListener("click", function () {
      state.kind = b.dataset.kind;
      document.querySelectorAll(".filters button").forEach(function (o) {
        o.setAttribute("aria-pressed", String(o === b));
      });
      renderList();
    });
  });
  document.querySelectorAll(".cluster button").forEach(function (b) {
    b.addEventListener("click", function () {
      document.querySelectorAll(".cluster button").forEach(function (o) {
        o.setAttribute("aria-pressed", String(o === b));
      });
      video.playbackRate = +b.dataset.rate;
    });
  });

  $("play").addEventListener("click", togglePlay);
  $("to-trigger").addEventListener("click", function () {
    var ev = state.current;
    if (ev && ev.trigger_at != null) {
      video.currentTime = Math.max(0, ev.trigger_at - LEAD_IN);
      video.play().catch(function () {});
    }
  });
  stage.addEventListener("click", function (e) {
    if (!state.current) return;
    if (state.zoom >= 0) { setZoom(-1); return; }
    var r = stage.getBoundingClientRect();
    var col = Math.min(2, Math.floor((e.clientX - r.left) / r.width * 3));
    var row = Math.min(1, Math.floor((e.clientY - r.top) / r.height * 2));
    setZoom(row * 3 + col);
  });
  seek.addEventListener("input", function () {
    state.seeking = true;
    video.currentTime = +seek.value;
    update();
  });
  seek.addEventListener("change", function () { state.seeking = false; });
  ["timeupdate", "play", "pause", "seeked", "ended", "loadedmetadata"].forEach(function (n) {
    video.addEventListener(n, update);
  });
  video.addEventListener("waiting", function () { $("buffering").hidden = false; });
  ["playing", "canplay", "pause"].forEach(function (n) {
    video.addEventListener(n, function () { $("buffering").hidden = true; });
  });

  var fsTarget = $("player");
  ["fullscreenchange", "webkitfullscreenchange"].forEach(function (n) {
    document.addEventListener(n, function () {
      fsTarget.classList.toggle("fs", !!(document.fullscreenElement || document.webkitFullscreenElement));
    });
  });
  if (document.fullscreenEnabled || document.webkitFullscreenEnabled) {
    $("fullscreen").hidden = false;
    $("fullscreen").addEventListener("click", function () {
      if (document.fullscreenElement || document.webkitFullscreenElement) {
        (document.exitFullscreen || document.webkitExitFullscreen).call(document);
      } else {
        (fsTarget.requestFullscreen || fsTarget.webkitRequestFullscreen).call(fsTarget);
      }
    });
  }

  document.addEventListener("keydown", function (e) {
    if (e.target.tagName === "INPUT" && e.key !== " ") return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    var k = e.key;
    if (k === " " || k === "k") { e.preventDefault(); togglePlay(); }
    else if (k === "ArrowLeft") { e.preventDefault(); video.currentTime = Math.max(0, video.currentTime - 5); }
    else if (k === "ArrowRight") { e.preventDefault(); video.currentTime += 5; }
    else if (k === "0" || k === "Escape") setZoom(-1);
    else if (/^[1-6]$/.test(k)) setZoom(+k - 1);
    else if (k === "j" || k === "ArrowDown" || k === "ArrowUp") {
      var list = visible(), i = list.indexOf(state.current);
      var next = list[i + (k === "ArrowUp" ? -1 : 1)];
      if (next) { e.preventDefault(); open(next, true); }
    }
  });

  load();
  pollStatus();
  setInterval(pollStatus, 20000);
})();
