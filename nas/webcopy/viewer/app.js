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
  var MPH = 2.23694, MILE = 1609.344;
  var GEARS = ["P", "D", "R", "N"];
  var G_RANGE = 0.8;  // g at the edge of the g-ball

  var $ = function (id) { return document.getElementById(id); };
  var canHover = window.matchMedia && window.matchMedia("(hover: hover)").matches;
  var video = $("video"), stage = $("stage"), seek = $("seek");
  var state = { events: [], kind: "all", current: null, zoom: -1, generated: 0,
                seeking: false, tel: null, telIdx: -1, map: null, layers: null };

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
    if (!r) return ev.kind === "recent" ? "Drive" : (KIND_NAMES[ev.kind] || "");
    r = r.replace(/^user_interaction_/, "").replace(/_/g, " ");
    return r.charAt(0).toUpperCase() + r.slice(1);
  }
  function place(ev) {
    if (ev.kind === "recent") {
      if (ev.city && ev.end_city && ev.city !== ev.end_city) return ev.city + " to " + ev.end_city;
      if (ev.city || ev.end_city) return "Around " + (ev.city || ev.end_city);
      return "Drive";
    }
    if (ev.street && ev.city) return ev.street + ", " + ev.city;
    return ev.city || ev.street || "Unknown place";
  }
  function miles(m) {
    var mi = m / MILE;
    return (mi < 10 ? mi.toFixed(1) : Math.round(mi).toString());
  }
  function tripMinutes(ev) {
    var a = parseLocal(ev.start), b = parseLocal(ev.end);
    return a && b ? Math.max(1, Math.round((b - a) / 60000)) : Math.round(ev.duration / 60);
  }
  function minutesText(m) {
    if (m < 60) return m + " min";
    return Math.floor(m / 60) + " h " + (m % 60 ? (m % 60) + " min" : "");
  }
  function rowDetail(ev) {
    if (ev.kind === "recent" && ev.has_telemetry) {
      return miles(ev.distance_m) + " mi in " + minutesText(tripMinutes(ev)).trim() +
        ", top " + Math.round(ev.max_speed * MPH) + " mph";
    }
    return reasonText(ev) + ", " + mmss(ev.duration);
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
      var drives = g.events.filter(function (e) { return e.kind === "recent"; });
      var others = g.events.length - drives.length;
      var bits = [];
      if (drives.length) {
        var m = drives.reduce(function (a, e) { return a + (e.distance_m || 0); }, 0);
        bits.push(drives.length + (drives.length === 1 ? " drive, " : " drives, ") + miles(m) + " mi");
      }
      if (others) bits.push(others + (others === 1 ? " event" : " events"));
      h.appendChild(el("small", null, bits.join(", ")));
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
        var thumb = el("span", "thumb");
        thumb.appendChild(img);
        if (ev.preview && canHover) {
          b.addEventListener("mouseenter", function () {
            if (thumb.querySelector("video")) return;
            var v = el("video");
            v.muted = true; v.loop = true; v.playsInline = true; v.autoplay = true;
            v.src = COPIES + ev.preview;
            thumb.appendChild(v);
          });
          b.addEventListener("mouseleave", function () {
            var v = thumb.querySelector("video");
            if (v) { v.removeAttribute("src"); v.load(); thumb.removeChild(v); }
          });
        }
        b.appendChild(thumb);
        var info = el("div");
        info.appendChild(el("div", "t", timeOf(parseLocal(ev.trigger || ev.start), false)));
        info.appendChild(el("div", "p", place(ev)));
        info.appendChild(el("div", "r", rowDetail(ev)));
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
    if (share.open) { shareViewButtons(); shareReset(); }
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
    var what;
    if (ev.kind === "recent") {
      what = ev.has_telemetry ? ", " + miles(ev.distance_m) + " miles in " +
        minutesText(tripMinutes(ev)).trim() + ", " + timeOf(start, false) + " to " +
        timeOf(parseLocal(ev.end), false) + ". " : ". ";
    } else {
      what = ", " + reasonText(ev).replace(/^./, function (c) { return c.toLowerCase(); }) +
        (trig ? " at " + timeOf(trig, true) : "") + ". ";
    }
    when.appendChild(document.createTextNode(what +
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
    if (share.open) shareOpen(false);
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
    state.tel = null;
    state.telIdx = -1;
    $("hud").hidden = true;
    $("graph").textContent = "";
    $("seekwrap").classList.remove("graph");
    renderTrip(ev);
    loadSense(ev);
    if (ev.telemetry) {
      fetch(COPIES + ev.telemetry, { cache: "force-cache" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (tel) {
          if (state.current !== ev || !tel) return;
          state.tel = tel;
          drawRoute(ev, tel);
          senseOnMap();
          drawGraph(ev, tel);
          update();
        })
        .catch(function () {});
    }
    update();
  }

  // ------------------------------------------------------------- HUD
  function telIndex(t) {
    var tel = state.tel;
    if (!tel || !tel.t.length) return -1;
    var lo = 0, hi = tel.t.length - 1;
    while (lo < hi) {
      var mid = (lo + hi + 1) >> 1;
      if (tel.t[mid] <= t) lo = mid; else hi = mid - 1;
    }
    return Math.abs(tel.t[lo] - t) <= 0.6 ? lo : -1;
  }

  function updateHud(t) {
    var i = telIndex(t), hud = $("hud"), tel = state.tel;
    if (i < 0) { hud.hidden = true; return; }
    hud.hidden = false;
    if (i === state.telIdx) return;
    state.telIdx = i;
    $("hud-speed").textContent = String(Math.round(tel.spd[i] * MPH));
    var gear = GEARS[tel.gear[i]] || "";
    var g = $("hud-gear");
    g.textContent = gear;
    g.className = "gear" + (gear === "R" ? " r" : "");
    $("hud-bl").className = "blinker left" + (tel.bl[i] ? " on" : "");
    $("hud-br").className = "blinker right" + (tel.br[i] ? " on" : "");
    var wheel = $("hud-wheel");
    wheel.className = "wheel" + (tel.ap[i] ? " ap" : "");
    wheel.firstElementChild.style.transform = "rotate(" + tel.steer[i] + "deg)";
    wheel.title = tel.ap[i] ? "Autopilot on" : "Steering";
    var pedal = $("hud-pedal");
    pedal.className = "pedal" + (tel.brk[i] ? " brake" : "");
    $("hud-pedal-fill").style.height = Math.max(0, Math.min(100, tel.acc[i])) + "%";
    // Felt force: speeding up pushes the dot back, a right turn pushes it left.
    if (!hudFromSense(t)) {
      var gx = Math.max(-1, Math.min(1, tel.gx[i] / G_RANGE));
      var gy = Math.max(-1, Math.min(1, tel.gy[i] / G_RANGE));
      var dot = $("hud-g");
      dot.setAttribute("cx", String(20 - gx * 16));
      dot.setAttribute("cy", String(20 + gy * 16));
    }
    if (state.layers && state.layers.pos && tel.lat[i] != null) {
      state.layers.pos.setLatLng([tel.lat[i], tel.lon[i]]);
    }
  }

  // ------------------------------------------------------------- speed graph
  var SVGNS = "http://www.w3.org/2000/svg";
  function svgEl(tag, attrs) {
    var e = document.createElementNS(SVGNS, tag);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    return e;
  }

  function drawGraph(ev, tel) {
    var graph = $("graph");
    graph.textContent = "";
    var dur = ev.duration || 1, W = 1000, H = 40, top = Math.max(ev.max_speed || 0, 20);
    graph.setAttribute("viewBox", "0 0 " + W + " " + H);
    // Downsample to about one point per 1/600 of the video, splitting at gaps.
    var step = Math.max(1, Math.floor(tel.t.length / 600));
    var cur = "", firstX = 0, lastX = 0, lastT = -1;
    function close() {
      if (!cur) return;
      graph.appendChild(svgEl("path", { d: "M" + firstX.toFixed(1) + " " + H + " L" + cur.slice(1) +
        " L" + lastX.toFixed(1) + " " + H + " Z", "class": "area" }));
      graph.appendChild(svgEl("path", { d: cur, "class": "line" }));
      cur = "";
    }
    for (var i = 0; i < tel.t.length; i += step) {
      var x = tel.t[i] / dur * W, y = H - Math.min(1, tel.spd[i] / top) * (H - 3);
      if (lastT >= 0 && tel.t[i] - lastT > 3) close();
      if (!cur) firstX = x;
      cur += (cur ? " L" : "M") + x.toFixed(1) + " " + y.toFixed(1);
      lastX = x; lastT = tel.t[i];
    }
    close();
    // Brake and Autopilot lanes along the bottom.
    function lane(key, cls, y) {
      var start = -1;
      for (var j = 0; j <= tel.t.length; j++) {
        var on = j < tel.t.length && tel[key][j];
        if (on && start < 0) start = j;
        if (!on && start >= 0) {
          var x1 = tel.t[start] / dur * W, x2 = tel.t[j - 1] / dur * W + 1;
          graph.appendChild(svgEl("rect", { x: x1.toFixed(1), y: y, width: Math.max(1.5, x2 - x1).toFixed(1),
                                             height: 2, "class": cls }));
          start = -1;
        }
      }
    }
    lane("ap", "ap", H - 2);
    lane("brk", "brk", H - 2);
    $("seekwrap").classList.add("graph");
  }

  function graphHover(e) {
    var ev = state.current, tel = state.tel, tip = $("graphtip");
    if (!ev || !tel) { tip.hidden = true; return; }
    var r = $("seekwrap").getBoundingClientRect();
    var frac = Math.max(0, Math.min(1, (e.clientX - r.left - 8) / (r.width - 16)));
    var t = frac * ev.duration;
    var i = telIndex(t);
    var d = wallClock(ev, t);
    if (i < 0 && !d) { tip.hidden = true; return; }
    tip.textContent = (i >= 0 ? Math.round(tel.spd[i] * MPH) + " mph" : "Parked") +
      (d ? " at " + timeOf(d, true) : "");
    tip.style.left = (8 + frac * (r.width - 16)) + "px";
    tip.hidden = false;
  }

  // ------------------------------------------------------------- Sense HAT
  // sense.json (made by the builder) holds the Pi's Sense HAT readings on the
  // video's own clock: lg forward g (+ speeding up), cg sideways g (+ left),
  // vg vertical g (bumps), yaw turn rate in deg/s (+ left), and marks
  // (joystick presses). The car's own accelerometer is in telemetry.json:
  // gy forward, gx sideways with + to the right.
  var LANES = [
    { key: "lg", car: "gy", carSign: 1, name: "Forward", note: "+ speeding up", range: 1.0, unit: "g" },
    { key: "cg", car: "gx", carSign: -1, name: "Sideways", note: "+ left", range: 1.0, unit: "g" },
    { key: "vg", name: "Bumps", note: "up and down", range: 0.5, unit: "g" },
    { key: "yaw", name: "Turn rate", note: "+ left", range: 50, unit: "°/s" }
  ];
  var GG_RANGE = 1.0, TRAIL = 3;
  var SODIUM = "#f3a83b", GLASS = "rgba(99, 199, 230, .85)", PAINT = "#e9eef3",
      FOG = "#8c99aa", KERB = "#2e3947";
  var sense = { data: null, win: 30, showCar: true, lastT: null, dragging: false, hud: "sense" };
  var BRAKE = "#e5534b";

  function lowerBound(arr, x) {
    var lo = 0, hi = arr.length;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if (arr[mid] < x) lo = mid + 1; else hi = mid;
    }
    return lo;
  }

  function loadSense(ev) {
    sense.data = null;
    sense.lastT = null;
    $("sensors").hidden = true;
    $("hud").querySelector(".gball").title = "G-force (car's sensor)";
    if (!ev.sense) return;
    fetch(COPIES + ev.sense, { cache: "force-cache" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (state.current !== ev || !d || !d.t || !d.t.length) return;
        sense.data = d;
        var sync = d.sync || {};
        $("sense-sync").textContent = sync.synced
          ? "Lined up with the car's own accelerometer, clip by clip."
          : "Lined up by the clocks only (too little driving to compare).";
        renderSenseMarks(ev, d.marks || []);
        renderBumps(ev, d.bumps || []);
        seekSenseMarks(ev, d);
        senseOnMap();
        $("sensors").hidden = false;
        state.telIdx = -1;
        drawSense(video.currentTime || 0, true);
      })
      .catch(function () {});
  }

  function renderSenseMarks(ev, marks) {
    var box = $("sense-marks");
    box.textContent = "";
    box.hidden = !marks.length;
    if (!marks.length) return;
    box.appendChild(el("span", null, "Marked with the joystick:"));
    marks.forEach(function (t) {
      var d = wallClock(ev, t);
      var b = el("button", "text");
      b.type = "button";
      b.appendChild(el("b", null, "\u25cf "));
      b.appendChild(document.createTextNode(d ? timeOf(d, true) : mmss(t)));
      b.addEventListener("click", function () { jumpTo(t, 5); });
      box.appendChild(b);
    });
  }

  function jumpTo(t, lead) {
    video.currentTime = Math.max(0, t - lead);
    video.play().catch(function () {});
  }

  // The drive's biggest jolts (from the builder), biggest first.
  function renderBumps(ev, bumps) {
    var box = $("sense-bumps");
    box.textContent = "";
    box.hidden = !bumps.length;
    if (!bumps.length) return;
    box.appendChild(el("span", null, "Biggest bumps:"));
    bumps.forEach(function (bump) {
      var d = wallClock(ev, bump.t);
      var b = el("button", "text");
      b.type = "button";
      b.appendChild(el("b", null, bump.g.toFixed(2) + " g"));
      b.appendChild(document.createTextNode(
        (bump.mph != null ? " at " + bump.mph + " mph" : "") + ", " + (d ? timeOf(d, false) : mmss(bump.t))));
      b.title = "Jump to 3 seconds before";
      b.addEventListener("click", function () { jumpTo(bump.t, 3); });
      box.appendChild(b);
    });
  }

  // Joystick marks and bumps on the main seek bar too.
  function seekSenseMarks(ev, d) {
    var marks = $("marks"), dur = ev.duration || 1;
    Array.prototype.slice.call(marks.querySelectorAll(".joy, .bump")).forEach(function (m) { m.remove(); });
    (d.bumps || []).forEach(function (b) {
      var i = el("i", "bump");
      i.style.left = (b.t / dur * 100) + "%";
      marks.appendChild(i);
    });
    (d.marks || []).forEach(function (t) {
      var i = el("i", "joy");
      i.style.left = (t / dur * 100) + "%";
      marks.appendChild(i);
    });
  }

  // Bumps on the route map, once both the map and the sensor data are in.
  function senseOnMap() {
    var d = sense.data, layers = state.layers;
    if (!d || !layers || !layers.group || layers.bumps || !state.tel) return;
    layers.bumps = true;
    (d.bumps || []).forEach(function (b) {
      if (b.lat == null) return;
      L.circleMarker([b.lat, b.lon], { radius: 5 + Math.min(4, (b.g - 0.3) * 10), color: "#1b222c",
        weight: 1.5, fillColor: BRAKE, fillOpacity: .95 })
        .bindTooltip("Bump " + b.g.toFixed(2) + " g" + (b.mph != null ? " at " + b.mph + " mph" : ""))
        .on("click", function () { jumpTo(b.t, 3); })
        .addTo(layers.group);
    });
    if (layers.pos) layers.pos.bringToFront();
  }

  // The g-ball over the video: Sense HAT (default when there is one) or car.
  function hudFromSense(t) {
    if (!sense.data || sense.hud !== "sense") return false;
    var i = senseAt(t);
    if (i < 0) return false;     // no Sense HAT reading here: the car's sensor
    var x = Math.max(-1, Math.min(1, sense.data.cg[i] / G_RANGE));
    var y = Math.max(-1, Math.min(1, sense.data.lg[i] / G_RANGE));
    var dot = $("hud-g");
    dot.setAttribute("cx", String(20 + x * 16));
    dot.setAttribute("cy", String(20 + y * 16));
    return true;
  }

  function fitCanvas(c) {
    var dpr = window.devicePixelRatio || 1;
    var w = c.clientWidth, h = c.clientHeight;
    if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) {
      c.width = Math.round(w * dpr);
      c.height = Math.round(h * dpr);
    }
    var ctx = c.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx: ctx, w: w, h: h };
  }

  function senseAt(t) {
    var d = sense.data, i = lowerBound(d.t, t);
    if (i > 0 && (i >= d.t.length || t - d.t[i - 1] < d.t[i] - t)) i--;
    return i < d.t.length && Math.abs(d.t[i] - t) <= 0.3 ? i : -1;
  }

  function drawSense(t, force) {
    if (!sense.data || $("sensors").hidden) return;
    if (!force && sense.lastT !== null && Math.abs(sense.lastT - t) < 0.02) return;
    sense.lastT = t;
    hudFromSense(t);
    drawChart(t);
    drawGG(t);
    readout(t);
  }

  function signed(v, digits) {
    return (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(digits);
  }

  function readout(t) {
    var d = sense.data, i = senseAt(t);
    function put(id, text, note) {
      var dd = $(id);
      dd.textContent = text;
      // Always a note line (blank when there's nothing to say), so the
      // readout keeps its height as the notes come and go.
      dd.appendChild(el("small", null, note || "\u00a0"));
    }
    if (i < 0) {
      ["sr-lg", "sr-cg", "sr-vg", "sr-yaw"].forEach(function (id) { put(id, "–"); });
      return;
    }
    var lg = d.lg[i], cg = d.cg[i], vg = d.vg[i], yaw = d.yaw[i];
    put("sr-lg", Math.abs(lg).toFixed(2) + " g",
        Math.abs(lg) < 0.03 ? "" : lg > 0 ? "speeding up" : "braking");
    put("sr-cg", Math.abs(cg).toFixed(2) + " g", Math.abs(cg) < 0.03 ? "" : cg > 0 ? "left" : "right");
    put("sr-vg", signed(vg, 2) + " g");
    put("sr-yaw", Math.abs(yaw).toFixed(0) + "°/s", Math.abs(yaw) < 2 ? "" : yaw > 0 ? "left" : "right");
  }

  function tickStep(win) { return win <= 10 ? 2 : win <= 30 ? 5 : 20; }

  function drawChart(t) {
    var d = sense.data, tel = state.tel;
    var f = fitCanvas($("sense-chart")), ctx = f.ctx, W = f.w, H = f.h;
    var axis = 20, laneH = (H - axis) / LANES.length, win = sense.win;
    var t0 = t - win / 2, t1 = t + win / 2;
    function xOf(v) { return (v - t0) / win * W; }
    ctx.clearRect(0, 0, W, H);
    ctx.font = "12px " + getComputedStyle(document.body).fontFamily;
    ctx.textBaseline = "top";

    // joystick marks behind everything
    (d.marks || []).forEach(function (m) {
      if (m < t0 || m > t1) return;
      ctx.fillStyle = "rgba(243, 168, 59, .16)";
      ctx.fillRect(xOf(m) - 1.5, 0, 3, H - axis);
    });

    LANES.forEach(function (lane, n) {
      var top = n * laneH, mid = top + laneH / 2, k = (laneH / 2 - 4) / lane.range;
      if (n) {
        ctx.fillStyle = KERB;
        ctx.fillRect(0, Math.round(top), W, 1);
      }
      ctx.strokeStyle = "rgba(140, 153, 170, .25)";
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 4]);
      ctx.beginPath(); ctx.moveTo(0, Math.round(mid) + .5); ctx.lineTo(W, Math.round(mid) + .5); ctx.stroke();
      ctx.setLineDash([]);
      ctx.save();
      ctx.beginPath(); ctx.rect(0, top + 1, W, laneH - 1); ctx.clip();
      function trace(times, values, sign, color, dash, width) {
        var i = Math.max(0, lowerBound(times, t0) - 1), prev = null;
        ctx.strokeStyle = color; ctx.lineWidth = width; ctx.setLineDash(dash);
        ctx.beginPath();
        for (; i < times.length && times[i] <= t1 + 0.5; i++) {
          var v = values[i];
          if (v == null) { prev = null; continue; }
          var x = xOf(times[i]), y = mid - sign * v * k;
          if (prev === null || times[i] - prev > 0.6) ctx.moveTo(x, y); else ctx.lineTo(x, y);
          prev = times[i];
        }
        ctx.stroke();
        ctx.setLineDash([]);
      }
      if (lane.car && sense.showCar && tel && tel[lane.car]) {
        trace(tel.t, tel[lane.car], lane.carSign, GLASS, [4, 3], 1.2);
      }
      trace(d.t, d[lane.key], 1, SODIUM, [], 1.7);
      if (lane.key === "vg") {
        ctx.fillStyle = BRAKE;
        (d.bumps || []).forEach(function (b) {
          if (b.t < t0 || b.t > t1) return;
          var x = xOf(b.t);
          ctx.beginPath();
          ctx.moveTo(x - 5, top + laneH - 3); ctx.lineTo(x + 5, top + laneH - 3); ctx.lineTo(x, top + laneH - 11);
          ctx.fill();
        });
      }
      ctx.restore();
      // lane label and its scale, on a backing so traces don't run through them
      var label = lane.name + "  ", note = lane.note;
      var full = ctx.measureText(label + note).width;
      ctx.fillStyle = "rgba(35, 44, 56, .82)";
      ctx.fillRect(4, top + 2, full + 8, 18);
      var scale = "\u00b1" + lane.range + " " + lane.unit, sw = ctx.measureText(scale).width;
      ctx.fillRect(W - sw - 12, top + 2, sw + 8, 18);
      ctx.fillStyle = PAINT;
      ctx.fillText(label, 8, top + 5);
      var lw = ctx.measureText(label).width;
      ctx.fillStyle = FOG;
      ctx.fillText(note, 8 + lw, top + 5);
      ctx.textAlign = "right";
      ctx.fillText(scale, W - 8, top + 5);
      ctx.textAlign = "left";
    });

    // time axis: seconds from now
    var step = tickStep(win);
    ctx.fillStyle = FOG;
    ctx.textAlign = "center";
    for (var s = Math.ceil(-win / 2 / step) * step; s <= win / 2; s += step) {
      var x = xOf(t + s);
      ctx.fillRect(Math.round(x), H - axis, 1, 4);
      if (s !== 0 && x > 16 && x < W - 16) ctx.fillText((s > 0 ? "+" : "−") + Math.abs(s) + " s", x, H - axis + 5);
    }
    ctx.textAlign = "left";
    // now
    ctx.fillStyle = PAINT;
    ctx.fillRect(Math.round(W / 2) - 1, 0, 2, H - axis + 4);
    ctx.textAlign = "center";
    ctx.fillText("now", W / 2, H - axis + 5);
    ctx.textAlign = "left";
  }

  function drawGG(t) {
    var d = sense.data, f = fitCanvas($("sense-gg")), ctx = f.ctx, S = f.w;
    var c = S / 2, k = (S / 2 - 8) / GG_RANGE;
    ctx.clearRect(0, 0, S, S);
    ctx.lineWidth = 1;
    [0.5, 1.0].forEach(function (r, n) {
      ctx.strokeStyle = n ? "#4a5666" : "#39434f";
      ctx.setLineDash(n ? [] : [3, 3]);
      ctx.beginPath(); ctx.arc(c, c, r * k, 0, Math.PI * 2); ctx.stroke();
    });
    ctx.setLineDash([]);
    ctx.strokeStyle = "#39434f";
    ctx.beginPath(); ctx.moveTo(c, 4); ctx.lineTo(c, S - 4); ctx.moveTo(4, c); ctx.lineTo(S - 4, c); ctx.stroke();
    ctx.fillStyle = FOG;
    ctx.font = "10px " + getComputedStyle(document.body).fontFamily;
    ctx.textBaseline = "top";
    ctx.fillText("0.5", c + 0.5 * k * 0.72 + 2, c - 0.5 * k * 0.72 - 12);
    ctx.fillText("1 g", c + k * 0.72 + 2, c - k * 0.72 - 12);
    // Felt force: speeding up pushes the dot back (down), a left turn pushes it right.
    var i = lowerBound(d.t, t - TRAIL), prev = null;
    ctx.lineCap = "round";
    for (; i < d.t.length && d.t[i] <= t; i++) {
      var x = c + Math.max(-1.1, Math.min(1.1, d.cg[i] / GG_RANGE)) * k;
      var y = c + Math.max(-1.1, Math.min(1.1, d.lg[i] / GG_RANGE)) * k;
      if (prev && d.t[i] - prev.t < 0.6) {
        var age = (t - d.t[i]) / TRAIL;
        ctx.strokeStyle = "rgba(243, 168, 59, " + (0.75 * (1 - age)).toFixed(3) + ")";
        ctx.lineWidth = 2;
        ctx.beginPath(); ctx.moveTo(prev.x, prev.y); ctx.lineTo(x, y); ctx.stroke();
      }
      prev = { t: d.t[i], x: x, y: y };
    }
    var j = senseAt(t);
    if (j >= 0) {
      ctx.fillStyle = SODIUM;
      ctx.beginPath();
      ctx.arc(c + Math.max(-1.1, Math.min(1.1, d.cg[j] / GG_RANGE)) * k,
              c + Math.max(-1.1, Math.min(1.1, d.lg[j] / GG_RANGE)) * k, 5, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  function chartSeek(e) {
    var ev = state.current;
    if (!ev || !sense.data) return;
    var r = $("sense-chart").getBoundingClientRect();
    var dt = ((e.clientX - r.left) / r.width - 0.5) * sense.win;
    video.currentTime = Math.max(0, Math.min(ev.duration || 0, (sense.base || 0) + dt));
    update();
  }

  // ------------------------------------------------------------- share clip
  // Pick up to a minute, choose cameras and the overlay; the builder's API
  // (clips.py) cuts it from the originals. On a phone the finished clip goes
  // straight to the share sheet (Messages, AirDrop); elsewhere it downloads.
  var SHARE_MAX = 60;
  var share = { open: false, start: 0, end: 0, view: "front", job: null, timer: null, file: null };

  function shareApi(path, body) {
    var opts = body ? { method: "POST", body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", "X-Requested-With": "teslacam-web" } } : {};
    return fetch("api/" + path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error(d.error || "the NAS didn't answer (" + r.status + ")");
        return d;
      });
    });
  }

  function clockAt(t, secs) {
    var d = state.current && wallClock(state.current, t);
    return d ? timeOf(d, secs !== false) : mmss(t);
  }

  function shareSet(start, end, keep) {
    var dur = (state.current && state.current.duration) || 0;
    start = Math.max(0, Math.min(start, dur - 1));
    end = Math.max(start + 1, Math.min(end, dur));
    if (end - start > SHARE_MAX) {
      if (keep === "end") start = end - SHARE_MAX; else end = start + SHARE_MAX;
    }
    share.start = Math.round(start * 10) / 10;
    share.end = Math.round(end * 10) / 10;
    $("share-start").textContent = clockAt(share.start);
    $("share-end").textContent = clockAt(share.end);
    var len = Math.round(share.end - share.start);
    $("share-len").textContent = len + (len === 1 ? " second" : " seconds");
    shareBand();
    shareReset();
  }

  function shareBand() {
    var marks = $("marks"), band = marks.querySelector(".sel"), ev = state.current;
    if (!share.open || !ev || !ev.duration) { if (band) band.remove(); return; }
    if (!band) { band = el("i", "sel"); marks.appendChild(band); }
    band.style.left = (share.start / ev.duration * 100) + "%";
    band.style.width = Math.max(0.4, (share.end - share.start) / ev.duration * 100) + "%";
  }

  // Forget a finished clip when the choices change.
  function shareReset() {
    if (share.timer) { clearTimeout(share.timer); share.timer = null; }
    share.job = null;
    share.file = null;
    $("share-make").disabled = false;
    $("share-make").hidden = false;
    $("share-bar").hidden = true;
    $("share-send").hidden = true;
    $("share-download").hidden = true;
    var msg = $("share-msg");
    msg.textContent = "";
    msg.className = "msg";
  }

  function shareViewButtons() {
    var ev = state.current, cam = $("share-cam");
    var zoomed = ev && ev.layout && state.zoom >= 0 ? ev.layout.cameras[state.zoom] : null;
    var named = zoomed && ["front"].indexOf(zoomed) < 0;
    cam.hidden = !named;
    if (named) {
      cam.dataset.view = zoomed;
      cam.textContent = ev.layout.labels[state.zoom] + " only";
    }
    if (zoomed && !share.touched) share.view = zoomed;
    if (cam.hidden && share.view === cam.dataset.view && share.view !== "front") share.view = "front";
    document.querySelectorAll("#share-view button").forEach(function (b) {
      b.setAttribute("aria-pressed", String(b.dataset.view === share.view && !b.hidden));
    });
  }

  function shareOpen(open) {
    share.open = open;
    $("share").hidden = !open;
    $("share-open").setAttribute("aria-expanded", String(open));
    if (open) {
      var t = video.currentTime || 0;
      share.touched = false;
      shareViewButtons();
      shareSet(t - 15, t + 10);
      shareList();
      $("share").scrollIntoView({ block: "nearest", behavior: "smooth" });
    } else {
      shareReset();
      shareBand();
    }
  }

  function shareMake() {
    var ev = state.current;
    if (!ev) return;
    shareReset();
    $("share-make").disabled = true;
    $("share-msg").textContent = "Asking the NAS…";
    shareApi("clip", { id: ev.id, start: share.start, end: share.end, view: share.view,
                       overlay: $("share-overlay").checked })
      .then(sharePoll)
      .catch(shareFail);
  }

  function sharePoll(st) {
    share.job = st.job;
    if (st.state === "done") return shareDone(st);
    if (st.state === "error") return shareFail(new Error(st.error || "couldn't make the clip"));
    $("share-bar").hidden = false;
    $("share-bar-fill").style.width = Math.round((st.progress || 0) * 100) + "%";
    $("share-msg").textContent = st.state === "queued" ? "Waiting for another clip to finish…" : "Making the clip…";
    share.timer = setTimeout(function () {
      var job = share.job;
      shareApi("clip/" + job).then(function (s2) {
        if (share.job === job) sharePoll(s2);
      }).catch(shareFail);
    }, 800);
  }

  function shareDone(st) {
    $("share-bar").hidden = true;
    $("share-make").hidden = true;
    var a = $("share-download");
    a.href = st.url;
    a.download = st.name;
    a.hidden = false;
    var mb = st.size ? " (" + (st.size / 1e6).toFixed(1) + " MB)" : "";
    $("share-msg").textContent = "Ready" + mb + ".";
    shareList();
    // The share sheet needs the file in hand when the button is pressed, so
    // fetch it now; Share… appears only where the browser can share files.
    if (!navigator.canShare) return;
    var job = share.job;
    fetch(st.url).then(function (r) { return r.blob(); }).then(function (blob) {
      if (share.job !== job) return;
      var file = new File([blob], st.name, { type: "video/mp4" });
      if (navigator.canShare({ files: [file] })) {
        share.file = file;
        $("share-send").hidden = false;
      }
    }).catch(function () {});
  }

  function shareFail(err) {
    $("share-bar").hidden = true;
    $("share-make").disabled = false;
    $("share-make").hidden = false;
    var msg = $("share-msg");
    msg.textContent = (err && err.message) || "Couldn't make the clip.";
    msg.className = "msg err";
  }

  function shareList() {
    shareApi("clips").then(function (d) {
      var ul = $("share-items");
      ul.textContent = "";
      (d.clips || []).slice(0, 20).forEach(function (c) {
        var li = el("li");
        var a = el("a", null, c.title);
        a.href = c.url;
        a.download = c.name;
        li.appendChild(a);
        li.appendChild(el("span", null, (c.size / 1e6).toFixed(1) + " MB"));
        ul.appendChild(li);
      });
      if (!(d.clips || []).length) ul.appendChild(el("li", null, "None yet."));
      $("share-list").querySelector("summary").textContent =
        "Clips you've made" + ((d.clips || []).length ? " (" + d.clips.length + ")" : "") +
        ", kept " + (d.keep_days || 30) + " days";
    }).catch(function () {});
  }

  // ------------------------------------------------------------- map + stats
  function ensureMap() {
    if (state.map || !window.L) return state.map;
    state.map = L.map("map", { zoomControl: true, attributionControl: true,
                               scrollWheelZoom: false });
    // OpenStreetMap's own tiles (no key needed), darkened in CSS to match.
    // OSM asks map pages to send a Referer, so tiles get the page's origin.
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19, referrerPolicy: "strict-origin-when-cross-origin",
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }).addTo(state.map);
    state.layers = { group: L.layerGroup().addTo(state.map), pos: null };
    return state.map;
  }

  function stat(dl, label, value, unit, wide) {
    var d = el("div", wide ? "wide" : null);
    d.appendChild(el("dt", null, label));
    var dd = el("dd", unit === null ? "route" : null, value);
    if (unit) dd.appendChild(el("small", null, unit));
    d.appendChild(dd);
    dl.appendChild(d);
  }

  function renderTrip(ev) {
    var trip = $("trip"), dl = $("stats");
    var hasPlace = ev.lat != null && ev.lon != null;
    trip.hidden = !(ev.has_telemetry || hasPlace);
    dl.textContent = "";
    if (trip.hidden) return;
    if (ev.has_telemetry) {
      stat(dl, "Distance", miles(ev.distance_m), "mi");
      var mins = tripMinutes(ev);
      if (mins < 60) stat(dl, "Time", String(mins), "min");
      else stat(dl, "Time", Math.floor(mins / 60) + ":" + ("0" + (mins % 60)).slice(-2), "h");
      stat(dl, "Top speed", String(Math.round(ev.max_speed * MPH)), "mph");
      stat(dl, "Average moving", String(Math.round(ev.avg_speed * MPH)), "mph");
      stat(dl, "Hardest cornering", ev.max_lat_g.toFixed(2), "g");
      stat(dl, "Hardest braking", ev.max_brake_g.toFixed(2), "g");
      stat(dl, "Quickest launch", ev.max_accel_g.toFixed(2), "g");
      stat(dl, "On Autopilot", String(Math.round((ev.autopilot_share || 0) * 100)), "%");
    } else {
      stat(dl, "Where", place(ev), null, true);
      stat(dl, "Footage", mmss(ev.duration), null);
      if (ev.missing_cameras) stat(dl, "Missing camera minutes", String(ev.missing_cameras), null);
    }
    var map = ensureMap();
    if (!map) return;
    state.layers.group.clearLayers();
    state.layers.pos = null;
    state.layers.bumps = false;
    setTimeout(function () {
      map.invalidateSize();
      if (!ev.has_telemetry && hasPlace) {
        L.circleMarker([ev.lat, ev.lon], { radius: 7, color: "#f3a83b", weight: 2,
          fillColor: "#f3a83b", fillOpacity: .5 }).addTo(state.layers.group);
        map.setView([ev.lat, ev.lon], 16);
      } else if (ev.bbox) {
        map.fitBounds([[ev.bbox[0], ev.bbox[1]], [ev.bbox[2], ev.bbox[3]]], { padding: [24, 24] });
      }
    }, 0);
  }

  function drawRoute(ev, tel) {
    var map = ensureMap();
    if (!map) return;
    var segs = [], cur = [], lastT = -1;
    for (var i = 0; i < tel.t.length; i++) {
      if (tel.lat[i] == null) continue;
      if (lastT >= 0 && tel.t[i] - lastT > 3 && cur.length) { segs.push(cur); cur = []; }
      cur.push([tel.lat[i], tel.lon[i]]);
      lastT = tel.t[i];
    }
    if (cur.length) segs.push(cur);
    if (!segs.length) return;
    var route = L.polyline(segs, { color: "#63c7e6", weight: 4, opacity: .9 })
      .addTo(state.layers.group);
    route.on("click", function (e) {
      // Jump the video to the closest point of the route.
      var best = -1, bestD = Infinity;
      for (var j = 0; j < tel.t.length; j++) {
        if (tel.lat[j] == null) continue;
        var d = Math.pow(tel.lat[j] - e.latlng.lat, 2) + Math.pow(tel.lon[j] - e.latlng.lng, 2);
        if (d < bestD) { bestD = d; best = j; }
      }
      if (best >= 0) video.currentTime = tel.t[best];
    });
    var first = segs[0][0], lastSeg = segs[segs.length - 1], last = lastSeg[lastSeg.length - 1];
    L.circleMarker(first, { radius: 5, color: "#e9eef3", weight: 2, fillColor: "#1b222c",
      fillOpacity: 1 }).bindTooltip("Start").addTo(state.layers.group);
    L.circleMarker(last, { radius: 5, color: "#e9eef3", weight: 2, fillColor: "#e9eef3",
      fillOpacity: 1 }).bindTooltip("End").addTo(state.layers.group);
    state.layers.pos = L.circleMarker(first, { radius: 7, color: "#1b222c", weight: 2,
      fillColor: "#f3a83b", fillOpacity: 1 }).addTo(state.layers.group);
    map.fitBounds(route.getBounds(), { padding: [24, 24] });
  }

  function currentRate() {
    var b = document.querySelector("#rate [aria-pressed=true]");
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
    if (state.tel) updateHud(t);
    if (sense.data) drawSense(t);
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
  document.querySelectorAll("#rate button").forEach(function (b) {
    b.addEventListener("click", function () {
      document.querySelectorAll("#rate button").forEach(function (o) {
        o.setAttribute("aria-pressed", String(o === b));
      });
      video.playbackRate = +b.dataset.rate;
    });
  });

  $("share-open").addEventListener("click", function () { shareOpen(!share.open); });
  $("share-close").addEventListener("click", function () { shareOpen(false); });
  document.querySelectorAll(".share-end").forEach(function (box) {
    var which = box.dataset.end;
    box.querySelectorAll("[data-adj]").forEach(function (b) {
      b.addEventListener("click", function () {
        var d = +b.dataset.adj;
        if (which === "start") shareSet(share.start + d, share.end, "start");
        else shareSet(share.start, share.end + d, "end");
      });
    });
    box.querySelector("[data-here]").addEventListener("click", function () {
      var t = video.currentTime || 0;
      if (which === "start") shareSet(t, Math.max(share.end, t + 1), "start");
      else shareSet(Math.min(share.start, t - 1), t, "end");
    });
  });
  $("share-preview").addEventListener("click", function () {
    video.currentTime = share.start;
    video.play().catch(function () {});
    var stopAt = share.end;
    function check() {
      if (video.currentTime >= stopAt) { video.pause(); video.removeEventListener("timeupdate", check); }
    }
    video.addEventListener("timeupdate", check);
  });
  document.querySelectorAll("#share-view button").forEach(function (b) {
    b.addEventListener("click", function () {
      share.view = b.dataset.view;
      share.touched = true;
      shareViewButtons();
      shareReset();
    });
  });
  $("share-overlay").addEventListener("change", shareReset);
  $("share-make").addEventListener("click", shareMake);
  $("share-send").addEventListener("click", function () {
    if (!share.file) return;
    navigator.share({ files: [share.file] }).catch(function () {});
  });

  document.querySelectorAll("#sense-window button").forEach(function (b) {
    b.addEventListener("click", function () {
      document.querySelectorAll("#sense-window button").forEach(function (o) {
        o.setAttribute("aria-pressed", String(o === b));
      });
      sense.win = +b.dataset.win;
      drawSense(video.currentTime || 0, true);
    });
  });
  document.querySelectorAll("#sense-hud button").forEach(function (b) {
    b.addEventListener("click", function () {
      document.querySelectorAll("#sense-hud button").forEach(function (o) {
        o.setAttribute("aria-pressed", String(o === b));
      });
      sense.hud = b.dataset.src;
      $("hud").querySelector(".gball").title = sense.hud === "sense" ? "G-force (Sense HAT)" : "G-force (car's sensor)";
      state.telIdx = -1;
      update();
      drawSense(video.currentTime || 0, true);
    });
  });
  $("sense-car").addEventListener("click", function () {
    sense.showCar = !sense.showCar;
    this.setAttribute("aria-pressed", String(sense.showCar));
    drawSense(video.currentTime || 0, true);
  });
  // Click on the chart to jump there; drag it sideways to scrub, like a map.
  var chart = $("sense-chart");
  chart.addEventListener("pointerdown", function (e) {
    if (!sense.data) return;
    sense.dragging = true;
    sense.moved = false;
    sense.base = video.currentTime || 0;
    sense.startX = e.clientX;
    chart.setPointerCapture(e.pointerId);
  });
  chart.addEventListener("pointermove", function (e) {
    if (!sense.dragging) return;
    if (Math.abs(e.clientX - sense.startX) > 4) sense.moved = true;
    if (!sense.moved) return;
    var r = chart.getBoundingClientRect();
    var dt = -(e.clientX - sense.startX) / r.width * sense.win;
    video.currentTime = Math.max(0, Math.min(state.current.duration || 0, sense.base + dt));
    update();
  });
  chart.addEventListener("pointerup", function (e) {
    if (sense.dragging && !sense.moved) chartSeek(e);
    sense.dragging = false;
  });
  chart.addEventListener("pointercancel", function () { sense.dragging = false; });
  window.addEventListener("resize", function () { drawSense(video.currentTime || 0, true); });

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
  $("seekwrap").addEventListener("mousemove", graphHover);
  $("seekwrap").addEventListener("mouseleave", function () { $("graphtip").hidden = true; });
  ["timeupdate", "play", "pause", "seeked", "ended", "loadedmetadata"].forEach(function (n) {
    video.addEventListener(n, update);
  });
  (function loop() {
    if (state.tel && !video.paused) updateHud(video.currentTime);
    if (sense.data && !video.paused) drawSense(video.currentTime);
    requestAnimationFrame(loop);
  })();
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
