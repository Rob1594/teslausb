/* Trips and mileage log. Trips come from the Pi's GPS logs (copies/trips.json)
   and, for drives the Pi didn't log, from the Tesla telemetry in drive web
   copies (copies/index.json). Business marks and named places are saved
   through the builder's small API (/api/mileage). */
(function () {
  "use strict";

  var COPIES = "copies/";
  var API = "api/mileage";
  var MPH = 2.23694, MILE = 1609.344;
  var MONTHS = ["January", "February", "March", "April", "May", "June", "July",
                "August", "September", "October", "November", "December"];

  var $ = function (id) { return document.getElementById(id); };
  var state = { trips: [], log: { trips: {}, places: [] }, writable: false,
                month: null, current: null, track: null, map: null, layers: null };

  // ------------------------------------------------------------- helpers
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function parseLocal(s) {
    var m = /^(\d+)-(\d+)-(\d+)T(\d+):(\d+):(\d+)/.exec(s || "");
    return m ? new Date(+m[1], m[2] - 1, +m[3], +m[4], +m[5], +m[6]) : null;
  }
  function timeOf(d, seconds) {
    return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit",
      second: seconds ? "2-digit" : undefined });
  }
  function dayTitle(d) {
    var today = new Date(); today.setHours(0, 0, 0, 0);
    var that = new Date(d); that.setHours(0, 0, 0, 0);
    var diff = Math.round((today - that) / 86400000);
    if (diff === 0) return "Today";
    if (diff === 1) return "Yesterday";
    return d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  }
  function milesOf(m) { return m / MILE; }
  function mi1(m) { return milesOf(m).toFixed(1); }
  function minutesOf(t) { return Math.max(1, Math.round((t.end - t.start) / 60000)); }
  function minutesText(m) {
    if (m < 60) return m + " min";
    return Math.floor(m / 60) + " h" + (m % 60 ? " " + (m % 60) + " min" : "");
  }
  function monthKey(d) { return d.getFullYear() * 12 + d.getMonth(); }
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function isoDate(d) { return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
  function hhmm(d) { return pad(d.getHours()) + ":" + pad(d.getMinutes()); }

  function distance(a, b) {   // metres, haversine
    var r = 6371008.8, p1 = a[0] * Math.PI / 180, p2 = b[0] * Math.PI / 180;
    var dp = p2 - p1, dl = (b[1] - a[1]) * Math.PI / 180;
    var h = Math.pow(Math.sin(dp / 2), 2) + Math.cos(p1) * Math.cos(p2) * Math.pow(Math.sin(dl / 2), 2);
    return 2 * r * Math.asin(Math.min(1, Math.sqrt(h)));
  }

  // ------------------------------------------------------------- places + marks
  function placeAt(pos) {
    if (!pos) return null;
    var best = null, bestD = Infinity;
    (state.log.places || []).forEach(function (p) {
      var d = distance(pos, [p.lat, p.lon]);
      if (d <= p.radius && d < bestD) { best = p; bestD = d; }
    });
    return best;
  }
  function endName(t, which) {
    var p = placeAt(which === "start" ? t.start_pos : t.end_pos);
    if (p) return p.name;
    return (which === "start" ? t.city : t.end_city) || "";
  }
  function routeName(t) {
    var a = endName(t, "start"), b = endName(t, "end");
    if (a && b && a !== b) return a + " to " + b;
    if (a || b) return "Around " + (a || b);
    return "Trip";
  }
  /* Effective log entry: explicit marks win; otherwise a trip to or from a
     business place counts as business, with the place as its purpose. */
  function entry(t) {
    var mark = state.log.trips[t.id] || {};
    var bizPlace = null;
    [placeAt(t.end_pos), placeAt(t.start_pos)].forEach(function (p) {
      if (!bizPlace && p && p.business) bizPlace = p;
    });
    var business = mark.business != null ? mark.business : !!bizPlace;
    return {
      business: business,
      auto: mark.business == null && !!bizPlace ? bizPlace : null,
      purpose: mark.purpose || (business && bizPlace ? bizPlace.name : ""),
      note: mark.note || ""
    };
  }

  // ------------------------------------------------------------- data
  function getJSON(url) {
    return fetch(url, { cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error(String(r.status));
      return r.json();
    });
  }

  function load() {
    return Promise.all([
      getJSON(COPIES + "trips.json").catch(function () { return { trips: [] }; }),
      getJSON(COPIES + "index.json").catch(function () { return { events: [] }; }),
      getJSON(API).then(function (d) { state.writable = true; return d; })
        .catch(function () { state.writable = false; return null; })
    ]).then(function (res) {
      var gps = (res[0].trips || []).map(function (t) {
        var x = Object.assign({}, t);
        x.start = t.start_epoch * 1000;
        x.end = t.end_epoch * 1000;
        x.source = "gps";
        x.videos = [];
        return x;
      });
      var drives = (res[1].events || []).filter(function (e) {
        return e.kind === "recent" && e.has_telemetry;
      });
      var extra = [];
      drives.forEach(function (ev) {
        var s = parseLocal(ev.start), e = parseLocal(ev.end);
        if (!s || !e) return;
        var covered = false;
        gps.forEach(function (t) {
          if (s.getTime() < t.end && e.getTime() > t.start) {
            covered = true;
            t.videos.push(ev.id);
          }
        });
        if (covered) return;
        extra.push({ id: ev.id, source: "video", start: s.getTime(), end: e.getTime(),
          distance_m: ev.distance_m, max_speed: ev.max_speed, avg_speed: ev.avg_speed,
          city: ev.city, end_city: ev.end_city, start_pos: ev.start_pos,
          end_pos: ev.end_pos, bbox: ev.bbox, track: ev.telemetry, videos: [ev.id] });
      });
      state.trips = gps.concat(extra).sort(function (a, b) { return b.start - a.start; });
      if (res[2]) state.log = normalizeLog(res[2]);
      var note = $("note");
      note.textContent = state.writable ? "" :
        "Marks can't be saved right now: the builder's mileage API isn't answering.";
      if (state.month == null) {
        var want = location.hash.slice(1);
        var t = state.trips.filter(function (x) { return x.id === want; })[0] || state.trips[0];
        state.month = monthKey(t ? new Date(t.start) : new Date());
        render();
        if (t) open(t);
        else showEmpty();
      } else {
        render();
      }
    });
  }

  function normalizeLog(d) {
    return { trips: d.trips || {}, places: d.places || [] };
  }

  function save(path, body) {
    if (!state.writable) return Promise.reject(new Error("read-only"));
    setStatus("Saving");
    return fetch(API + path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "teslacam-web" },
      body: JSON.stringify(body)
    }).then(function (r) {
      return r.json().then(function (d) {
        if (!r.ok) throw new Error(d.error || ("error " + r.status));
        return d;
      });
    }).then(function (d) {
      state.log = normalizeLog(d);
      setStatus("Saved");
      return d;
    }).catch(function (e) {
      setStatus("Couldn't save: " + e.message, true);
      throw e;
    });
  }

  var statusTimer = null;
  function setStatus(text, bad) {
    var s = $("status");
    s.textContent = text;
    s.className = "status" + (bad ? " bad" : "");
    clearTimeout(statusTimer);
    if (text === "Saved") statusTimer = setTimeout(function () { s.textContent = ""; }, 2500);
  }

  // ------------------------------------------------------------- list
  function inMonth(key) {
    return state.trips.filter(function (t) { return monthKey(new Date(t.start)) === key; });
  }

  function stat(dl, label, value, unit, cls) {
    var d = el("div", cls || null);
    d.appendChild(el("dt", null, label));
    var dd = el("dd", null, value);
    if (unit) dd.appendChild(el("small", null, unit));
    d.appendChild(dd);
    dl.appendChild(d);
  }

  function render() {
    var key = state.month, list = inMonth(key);
    $("m-title").textContent = MONTHS[key % 12] + " " + Math.floor(key / 12);
    var keys = state.trips.map(function (t) { return monthKey(new Date(t.start)); });
    $("m-prev").disabled = !keys.some(function (k) { return k < key; });
    $("m-next").disabled = !keys.some(function (k) { return k > key; });

    var total = 0, biz = 0, mins = 0;
    list.forEach(function (t) {
      total += t.distance_m || 0;
      mins += minutesOf(t);
      if (entry(t).business) biz += t.distance_m || 0;
    });
    var tot = $("totals");
    tot.textContent = "";
    stat(tot, "Miles", mi1(total));
    stat(tot, "Business miles", mi1(biz), null, "bizmiles");
    stat(tot, "Trips", String(list.length));
    stat(tot, "Driving", minutesText(mins));
    $("x-month").disabled = !list.length;

    var days = $("days");
    days.textContent = "";
    var groups = [], byDay = {};
    list.forEach(function (t) {
      var d = new Date(t.start), k = isoDate(d);
      if (!byDay[k]) { byDay[k] = { date: d, trips: [] }; groups.push(byDay[k]); }
      byDay[k].trips.push(t);
    });
    groups.forEach(function (g) {
      var li = el("li", "day");
      var h = el("h3", null, dayTitle(g.date));
      var m = g.trips.reduce(function (a, t) { return a + (t.distance_m || 0); }, 0);
      h.appendChild(el("small", null, g.trips.length + (g.trips.length === 1 ? " trip, " : " trips, ") +
        mi1(m) + " mi"));
      li.appendChild(h);
      var ol = el("ol", "events");
      g.trips.forEach(function (t) {
        var item = el("li");
        var b = el("button", "event trip-row");
        b.type = "button";
        b.dataset.id = t.id;
        var e = entry(t);
        if (e.business) b.dataset.business = "true";
        if (state.current && state.current.id === t.id) b.setAttribute("aria-current", "true");
        var when = el("div", "t");
        when.appendChild(document.createTextNode(timeOf(new Date(t.start), false)));
        if (e.business) when.appendChild(el("span", "biz", "Business"));
        b.appendChild(when);
        b.appendChild(el("div", "p", routeName(t)));
        b.appendChild(el("div", "r", mi1(t.distance_m) + " mi in " + minutesText(minutesOf(t)) +
          (e.purpose ? ", " + e.purpose : "")));
        b.addEventListener("click", function () {
          open(t);
          if (window.matchMedia("(max-width: 860px)").matches) {
            $("detail").scrollIntoView({ behavior: "smooth", block: "start" });
          }
        });
        item.appendChild(b);
        ol.appendChild(item);
      });
      li.appendChild(ol);
      days.appendChild(li);
    });
    if (!list.length) {
      days.appendChild(el("li", "note", state.trips.length
        ? "No trips this month."
        : "No trips yet. They appear after the car's Pi archives its first GPS drive log."));
    }
    renderPlaces();
    renderPurposes();
  }

  function renderPlaces() {
    var ul = $("placelist");
    ul.textContent = "";
    var places = state.log.places || [];
    $("places").hidden = !places.length;
    places.forEach(function (p) {
      var li = el("li");
      li.appendChild(el("span", null, p.name));
      li.appendChild(el("small", null, (p.business ? "Business, " : "") + p.radius + " m"));
      var del = el("button", "text small", "Remove");
      del.type = "button";
      del.disabled = !state.writable;
      del.setAttribute("aria-label", "Remove " + p.name);
      del.addEventListener("click", function () {
        save("/place/remove", { id: p.id }).then(refresh, function () {});
      });
      li.appendChild(del);
      ul.appendChild(li);
    });
  }

  function renderPurposes() {
    var seen = {}, dl = $("purposes");
    dl.textContent = "";
    Object.keys(state.log.trips).forEach(function (k) {
      var p = state.log.trips[k].purpose;
      if (p) seen[p] = true;
    });
    (state.log.places || []).forEach(function (p) { if (p.business) seen[p.name] = true; });
    Object.keys(seen).sort().forEach(function (p) {
      var o = el("option"); o.value = p; dl.appendChild(o);
    });
  }

  function refresh() {
    render();
    if (state.current) fillForm(state.current);
  }

  // ------------------------------------------------------------- detail
  function showEmpty() {
    $("t-place").textContent = state.trips.length ? "Pick a trip" : "No trips yet";
    $("t-when").textContent = "";
    $("logform").hidden = true;
  }

  function open(t) {
    state.current = t;
    if (location.hash.slice(1) !== t.id) history.replaceState(null, "", "#" + t.id);
    Array.prototype.forEach.call(document.querySelectorAll(".trip-row"), function (b) {
      if (b.dataset.id === t.id) b.setAttribute("aria-current", "true");
      else b.removeAttribute("aria-current");
    });
    var s = new Date(t.start), e = new Date(t.end);
    $("t-place").textContent = routeName(t);
    $("t-when").textContent = s.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" }) +
      ", " + timeOf(s, false) + " to " + timeOf(e, false) + ". " +
      (t.source === "gps" ? "Logged by the Pi's GPS." : "From the car's own telemetry.");
    var v = $("t-video");
    if (t.videos && t.videos.length) {
      v.href = "./#" + t.videos[0];
      v.hidden = false;
    } else v.hidden = true;

    var dl = $("t-stats");
    dl.textContent = "";
    stat(dl, "Distance", mi1(t.distance_m), "mi");
    var mins = minutesOf(t);
    stat(dl, "Time", mins < 60 ? String(mins) : Math.floor(mins / 60) + ":" + pad(mins % 60),
         mins < 60 ? "min" : "h");
    stat(dl, "Top speed", String(Math.round((t.max_speed || 0) * MPH)), "mph");
    stat(dl, "Average moving", String(Math.round((t.avg_speed || 0) * MPH)), "mph");
    var best = bestRuns(t);
    Object.keys(best).forEach(function (k) {
      stat(dl, k + " mph", best[k].toFixed(2), "s");
    });
    fillForm(t);
    drawTrip(t);
  }

  function bestRuns(t) {
    var best = {};
    (t.runs || []).forEach(function (r) {
      Object.keys(r.times || {}).forEach(function (k) {
        var v = r.times[k];
        if (typeof v === "number" && (best[k] == null || v < best[k])) best[k] = v;
      });
    });
    return best;
  }

  function fillForm(t) {
    var e = entry(t), form = $("logform");
    form.hidden = false;
    var dis = !state.writable;
    $("f-business").checked = e.business;
    $("f-purpose").value = (state.log.trips[t.id] || {}).purpose || "";
    $("f-purpose").placeholder = e.purpose || "Who you went to see, and why";
    $("f-note").value = e.note;
    ["f-business", "f-purpose", "f-note", "p-name", "p-save", "p-business", "p-radius"].forEach(function (id) {
      $(id).disabled = dis;
    });
    var auto = $("f-auto");
    if (e.auto) {
      auto.textContent = "Counted as business because it goes to or from " + e.auto.name + ".";
      auto.hidden = false;
    } else auto.hidden = true;
    var here = placeAt(t.end_pos);
    $("p-name").value = here ? here.name : "";
    $("p-business").checked = here ? here.business : false;
    $("p-radius").value = String(here ? here.radius : 150);
    $("p-save").textContent = here ? "Update place" : "Save place";
    $("nameplace").querySelector("summary").textContent =
      here ? "Ended at " + here.name : "Name where this trip ended";
  }

  // ------------------------------------------------------------- map + graph
  function ensureMap() {
    if (state.map || !window.L) return state.map;
    state.map = L.map("map", { zoomControl: true, scrollWheelZoom: false });
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19, referrerPolicy: "strict-origin-when-cross-origin",
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }).addTo(state.map);
    state.layers = L.layerGroup().addTo(state.map);
    return state.map;
  }

  function drawTrip(t) {
    var map = ensureMap();
    state.track = null;
    $("speed").textContent = "";
    $("speedaxis").textContent = "";
    if (map) {
      state.layers.clearLayers();
      setTimeout(function () {
        map.invalidateSize();
        if (t.bbox) map.fitBounds([[t.bbox[0], t.bbox[1]], [t.bbox[2], t.bbox[3]]], { padding: [28, 28] });
      }, 0);
    }
    if (!t.track) return;
    fetch(COPIES + t.track, { cache: "force-cache" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (tr) {
        if (!tr || state.current !== t) return;
        state.track = tr;
        drawRoute(t, tr);
        drawSpeed(t, tr);
      })
      .catch(function () {});
  }

  function drawRoute(t, tr) {
    var map = ensureMap();
    if (!map) return;
    var segs = [], cur = [], lastT = -1;
    for (var i = 0; i < tr.t.length; i++) {
      if (tr.lat[i] == null) continue;
      if (lastT >= 0 && tr.t[i] - lastT > 5 && cur.length) { segs.push(cur); cur = []; }
      cur.push([tr.lat[i], tr.lon[i]]);
      lastT = tr.t[i];
    }
    if (cur.length) segs.push(cur);
    if (!segs.length) return;
    var route = L.polyline(segs, { color: "#63c7e6", weight: 4, opacity: .9 }).addTo(state.layers);
    var first = segs[0][0], ls = segs[segs.length - 1], last = ls[ls.length - 1];
    L.circleMarker(first, { radius: 5, color: "#e9eef3", weight: 2, fillColor: "#1b222c",
      fillOpacity: 1 }).bindTooltip(endName(t, "start") || "Start").addTo(state.layers);
    L.circleMarker(last, { radius: 5, color: "#e9eef3", weight: 2, fillColor: "#e9eef3",
      fillOpacity: 1 }).bindTooltip(endName(t, "end") || "End").addTo(state.layers);
    state.layers.cursor = L.circleMarker(first, { radius: 6, color: "#1b222c", weight: 2,
      fillColor: "#f3a83b", fillOpacity: 1 });
    map.fitBounds(route.getBounds(), { padding: [28, 28] });
  }

  var SVGNS = "http://www.w3.org/2000/svg";
  function svgEl(tag, attrs) {
    var e = document.createElementNS(SVGNS, tag);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    return e;
  }

  function drawSpeed(t, tr) {
    var svg = $("speed");
    svg.textContent = "";
    if (!tr.t.length) return;
    var dur = tr.t[tr.t.length - 1] || 1, W = 1000, H = 90;
    var top = Math.max(20, (t.max_speed || 0) * MPH);
    top = Math.ceil(top / 20) * 20;
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    // Grid lines every 20 mph.
    for (var g = 20; g < top; g += 20) {
      var y = H - g / top * (H - 4);
      svg.appendChild(svgEl("line", { x1: 0, x2: W, y1: y.toFixed(1), y2: y.toFixed(1), "class": "grid" }));
    }
    var step = Math.max(1, Math.floor(tr.t.length / 800));
    var cur = "", firstX = 0, lastX = 0, lastT = -1;
    function close() {
      if (!cur) return;
      svg.appendChild(svgEl("path", { d: "M" + firstX.toFixed(1) + " " + H + " L" + cur.slice(1) +
        " L" + lastX.toFixed(1) + " " + H + " Z", "class": "area" }));
      svg.appendChild(svgEl("path", { d: cur, "class": "line" }));
      cur = "";
    }
    for (var i = 0; i < tr.t.length; i += step) {
      var x = tr.t[i] / dur * W, yy = H - Math.min(1, tr.spd[i] * MPH / top) * (H - 4);
      if (lastT >= 0 && tr.t[i] - lastT > 5 * step) close();
      if (!cur) firstX = x;
      cur += (cur ? " L" : "M") + x.toFixed(1) + " " + yy.toFixed(1);
      lastX = x; lastT = tr.t[i];
    }
    close();
    var axis = $("speedaxis");
    axis.appendChild(el("span", null, timeOf(new Date(t.start), false)));
    axis.appendChild(el("span", null, top + " mph scale"));
    axis.appendChild(el("span", null, timeOf(new Date(t.start + dur * 1000), false)));
  }

  function trackIndex(sec) {
    var tr = state.track;
    var lo = 0, hi = tr.t.length - 1;
    while (lo < hi) {
      var mid = (lo + hi + 1) >> 1;
      if (tr.t[mid] <= sec) lo = mid; else hi = mid - 1;
    }
    return lo;
  }

  function speedHover(e) {
    var t = state.current, tr = state.track, tip = $("speedtip");
    if (!t || !tr || !tr.t.length) { tip.hidden = true; return; }
    var r = $("speedwrap").getBoundingClientRect();
    var frac = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
    var i = trackIndex(frac * tr.t[tr.t.length - 1]);
    tip.textContent = Math.round(tr.spd[i] * MPH) + " mph at " +
      timeOf(new Date(t.start + tr.t[i] * 1000), true);
    tip.style.left = (frac * r.width) + "px";
    tip.hidden = false;
    var c = state.layers && state.layers.cursor;
    if (c && tr.lat[i] != null) {
      c.setLatLng([tr.lat[i], tr.lon[i]]);
      if (!state.layers.hasLayer(c)) c.addTo(state.layers);
    }
  }
  function speedLeave() {
    $("speedtip").hidden = true;
    var c = state.layers && state.layers.cursor;
    if (c && state.layers.hasLayer(c)) state.layers.removeLayer(c);
  }

  // ------------------------------------------------------------- export
  function csvCell(v) {
    v = v == null ? "" : String(v);
    if (/^[=+\-@\t\r]/.test(v)) v = "'" + v;   // keep spreadsheets from running it
    return /[",\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v;
  }

  function exportCSV(trips, name) {
    var rows = [["Date", "Start", "End", "From", "To", "Miles", "Minutes", "Business",
                 "Purpose", "Note", "Source"]];
    var total = 0, biz = 0;
    trips.slice().sort(function (a, b) { return a.start - b.start; }).forEach(function (t) {
      var e = entry(t), s = new Date(t.start), en = new Date(t.end);
      var m = milesOf(t.distance_m || 0);
      total += m;
      if (e.business) biz += m;
      rows.push([isoDate(s), hhmm(s), hhmm(en), endName(t, "start"), endName(t, "end"),
                 m.toFixed(1), minutesOf(t), e.business ? "Yes" : "No", e.purpose, e.note,
                 t.source === "gps" ? "Pi GPS" : "Car telemetry"]);
    });
    rows.push([]);
    rows.push(["Total miles", "", "", "", "", total.toFixed(1)]);
    rows.push(["Business miles", "", "", "", "", biz.toFixed(1)]);
    var text = rows.map(function (r) { return r.map(csvCell).join(","); }).join("\r\n") + "\r\n";
    var url = URL.createObjectURL(new Blob(["﻿" + text], { type: "text/csv" }));
    var a = el("a");
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 5000);
  }

  // ------------------------------------------------------------- wiring
  function stepMonth(dir) {
    var keys = state.trips.map(function (t) { return monthKey(new Date(t.start)); })
      .filter(function (k) { return dir < 0 ? k < state.month : k > state.month; })
      .sort(function (a, b) { return dir < 0 ? b - a : a - b; });
    if (!keys.length) return;
    state.month = keys[0];
    render();
    var first = inMonth(state.month)[0];
    if (first) open(first);
  }
  $("m-prev").addEventListener("click", function () { stepMonth(-1); });
  $("m-next").addEventListener("click", function () { stepMonth(1); });
  $("x-month").addEventListener("click", function () {
    var y = Math.floor(state.month / 12), m = state.month % 12;
    exportCSV(inMonth(state.month), "mileage-" + y + "-" + pad(m + 1) + ".csv");
  });
  $("x-year").addEventListener("click", function () {
    var y = Math.floor(state.month / 12);
    exportCSV(state.trips.filter(function (t) { return new Date(t.start).getFullYear() === y; }),
              "mileage-" + y + ".csv");
  });

  $("f-business").addEventListener("change", function () {
    var t = state.current;
    if (!t) return;
    save("/trip", { id: t.id, business: this.checked }).then(refresh, refresh);
  });
  ["f-purpose", "f-note"].forEach(function (id) {
    $(id).addEventListener("change", function () {
      var t = state.current;
      if (!t) return;
      var body = { id: t.id };
      body[id === "f-purpose" ? "purpose" : "note"] = this.value;
      // Giving a purpose to an unmarked trip marks it as business.
      if (id === "f-purpose" && this.value.trim() && (state.log.trips[t.id] || {}).business == null) {
        body.business = true;
      }
      save("/trip", body).then(refresh, refresh);
    });
  });
  $("logform").addEventListener("submit", function (e) { e.preventDefault(); });
  $("p-save").addEventListener("click", function () {
    var t = state.current;
    if (!t || !t.end_pos) return;
    var name = $("p-name").value.trim();
    if (!name) { setStatus("Give the place a name first", true); $("p-name").focus(); return; }
    var here = placeAt(t.end_pos);
    var body = { name: name, lat: here ? here.lat : t.end_pos[0], lon: here ? here.lon : t.end_pos[1],
                 radius: +$("p-radius").value, business: $("p-business").checked };
    if (here) body.id = here.id;
    save("/place", body).then(function () {
      $("nameplace").open = false;
      refresh();
      open(t);
    }, function () {});
  });

  $("speedwrap").addEventListener("mousemove", speedHover);
  $("speedwrap").addEventListener("mouseleave", speedLeave);
  $("speedwrap").addEventListener("touchmove", function (e) {
    if (e.touches[0]) speedHover(e.touches[0]);
  }, { passive: true });
  $("speedwrap").addEventListener("touchend", speedLeave);

  document.addEventListener("keydown", function (e) {
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    if (e.metaKey || e.ctrlKey || e.altKey || !state.current) return;
    if (e.key === "j" || e.key === "k" || e.key === "ArrowDown" || e.key === "ArrowUp") {
      var list = inMonth(state.month), i = list.indexOf(state.current);
      var next = list[i + (e.key === "k" || e.key === "ArrowUp" ? -1 : 1)];
      if (next) { e.preventDefault(); open(next); }
    }
  });

  load().catch(function () {
    showEmpty();
    $("t-place").textContent = "Can't load trips";
  });
  setInterval(function () { if (!document.hidden) load().catch(function () {}); }, 60000);
})();
