// ==================== LIVE UTTAR PRADESH BHUNAKSHA (ALL 75 DISTRICTS) v2 ====================
(function () {
  let upWmsLayer = null;
  let upPlotHighlightLayer = null;
  let activeUpVillage = null; // { gis_code, crs, georeferenced, warning, attribution, bounds, center }
  let upDistrictsLoaded = false;
  let upTileCount = 0;

  function esc(val) {
    return String(val ?? "").replace(/[&<>"']/g, ch => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[ch]));
  }

  function ensureUpPane() {
    if (!map) return "overlayPane";
    if (!map.getPane("upOverlayPane")) {
      const pane = map.createPane("upOverlayPane");
      // Above Google Satellite (200) and Master Plan 2031 raster overlay (400), below popups (700)
      pane.style.zIndex = "460";
      pane.style.pointerEvents = "none";
    }
    return "upOverlayPane";
  }

  function createUpTileLayer(gisCode, opacity) {
    const paneName = ensureUpPane();
    const cacheBust = Date.now();
    const UpLayer = L.TileLayer.extend({
      getTileUrl: function (coords) {
        const b = this._tileCoordsToBounds(coords);
        const sw = L.CRS.EPSG3857.project(b.getSouthWest());
        const ne = L.CRS.EPSG3857.project(b.getNorthEast());
        const bbox = `${sw.x},${sw.y},${ne.x},${ne.y}`;
        return `/api/up/wms-tile?gis_code=${encodeURIComponent(gisCode)}&bbox=${encodeURIComponent(bbox)}&width=256&height=256&_t=${cacheBust}`;
      }
    });
    const layer = new UpLayer("", {
      pane: paneName,
      opacity: opacity,
      tileSize: 256,
      maxZoom: 20,
      crossOrigin: true,
    });
    layer.on("tileload", function () {
      upTileCount += 1;
      const el = document.getElementById("upTileStats");
      if (el) el.textContent = `Tiles received: ${upTileCount}`;
    });
    layer.on("tileerror", function () {
      const el = document.getElementById("upTileStats");
      if (el) el.textContent = `Tile fetch error (check Uvicorn console)`;
    });
    return layer;
  }

  function injectUpUi() {
    const headerControls = document.querySelector("header > div:last-child");
    if (headerControls && !document.getElementById("upPanelToggleBtn")) {
      const btn = document.createElement("button");
      btn.id = "upPanelToggleBtn";
      btn.type = "button";
      btn.className = "px-3 py-1.5 rounded-lg bg-fuchsia-500 hover:bg-fuchsia-400 text-slate-950 font-extrabold text-xs shadow";
      btn.textContent = "🗺️ UP Khasras (75 Dist)";
      btn.onclick = toggleUpDrawer;
      headerControls.insertBefore(btn, headerControls.firstChild);
    }

    const mapCol = document.getElementById("map")?.parentElement;
    if (mapCol && !document.getElementById("upDrawer")) {
      const drawer = document.createElement("div");
      drawer.id = "upDrawer";
      drawer.className = "hidden absolute top-14 right-3 z-[550] bg-white/95 backdrop-blur rounded-2xl shadow-xl border border-fuchsia-300 p-3.5 text-xs w-80 space-y-2.5";
      drawer.innerHTML = `
        <div class="flex items-center justify-between border-b border-slate-100 pb-1.5">
          <div>
            <p class="font-extrabold text-fuchsia-900 text-xs">Uttar Pradesh BhuNaksha (Live)</p>
            <p class="text-[10px] text-slate-500">All 75 UP Districts • Khasra / Gata & Bhulekh</p>
          </div>
          <button type="button" onclick="window._upCloseDrawer()" class="text-slate-400 hover:text-slate-800 font-bold text-sm">✕</button>
        </div>

        <div class="space-y-1.5">
          <div>
            <label class="text-[10px] font-bold uppercase text-slate-500">1. District (जिला)</label>
            <select id="upDistSel" class="mt-0.5 w-full rounded-lg border border-slate-300 px-2 py-1.5 bg-white font-semibold text-xs">
              <option value="">Loading 75 UP Districts...</option>
            </select>
          </div>
          <div>
            <label class="text-[10px] font-bold uppercase text-slate-500">2. Tehsil (तहसील)</label>
            <select id="upTehSel" disabled class="mt-0.5 w-full rounded-lg border border-slate-300 px-2 py-1.5 bg-slate-50 font-semibold text-xs">
              <option value="">Select District first...</option>
            </select>
          </div>
          <div>
            <label class="text-[10px] font-bold uppercase text-slate-500">3. Village (ग्राम)</label>
            <select id="upVillSel" disabled class="mt-0.5 w-full rounded-lg border border-slate-300 px-2 py-1.5 bg-slate-50 font-semibold text-xs">
              <option value="">Select Tehsil first...</option>
            </select>
          </div>
        </div>

        <div class="flex items-center gap-2">
          <button id="upLoadVillBtn" type="button" disabled class="flex-1 py-1.5 rounded-lg bg-fuchsia-600 hover:bg-fuchsia-700 disabled:opacity-50 text-white font-bold text-xs">
            Load UP Village Map
          </button>
          <button id="upClearBtn" type="button" class="px-2.5 py-1.5 rounded-lg bg-slate-200 hover:bg-slate-300 text-slate-800 font-bold text-xs">
            Clear
          </button>
        </div>

        <div id="upActiveControls" class="hidden pt-2 border-t border-slate-100 space-y-2">
          <div class="flex items-center gap-2">
            <span class="text-[10px] font-bold text-slate-500">Opacity</span>
            <input id="upOpacity" type="range" min="0.15" max="1" step="0.05" value="0.90" class="w-full h-1.5 accent-fuchsia-600" />
          </div>
          <div class="flex items-center gap-1.5">
            <input id="upKhasraSearch" type="text" placeholder="Search Khasra/Gata (e.g. 300)" class="flex-1 rounded-lg border border-fuchsia-300 px-2 py-1 text-xs" />
            <button id="upKhasraSearchBtn" type="button" class="px-2.5 py-1 rounded-lg bg-slate-900 hover:bg-fuchsia-700 text-white font-bold text-[11px]">Find</button>
          </div>
          <p id="upStatusMsg" class="text-[10px] text-fuchsia-800 font-semibold leading-snug"></p>
          <p id="upTileStats" class="text-[10px] text-slate-500 font-mono"></p>
        </div>
      `;
      mapCol.appendChild(drawer);

      document.getElementById("upDistSel").onchange = onDistrictChange;
      document.getElementById("upTehSel").onchange = onTehsilChange;
      document.getElementById("upVillSel").onchange = () => {
        document.getElementById("upLoadVillBtn").disabled = !document.getElementById("upVillSel").value;
      };
      document.getElementById("upLoadVillBtn").onclick = loadSelectedUpVillage;
      document.getElementById("upClearBtn").onclick = clearUpOverlay;
      document.getElementById("upOpacity").oninput = function () {
        if (upWmsLayer) upWmsLayer.setOpacity(parseFloat(this.value));
      };
      document.getElementById("upKhasraSearchBtn").onclick = searchUpKhasraNo;
      document.getElementById("upKhasraSearch").addEventListener("keydown", e => {
        if (e.key === "Enter") searchUpKhasraNo();
      });
    }

    const tabOverview = document.getElementById("tab_overview");
    if (tabOverview && !document.getElementById("upPlotInfoCard")) {
      const card = document.createElement("div");
      card.id = "upPlotInfoCard";
      card.className = "hidden bg-fuchsia-50/80 rounded-2xl p-4 shadow-sm border border-fuchsia-300 space-y-2 text-xs";
      card.innerHTML = `
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-fuchsia-200 pb-2">
          <div>
            <span class="px-2 py-0.5 rounded-full bg-fuchsia-600 text-white text-[10px] font-bold">UP BHUNAKSHA & BHULEKH LIVE</span>
            <h3 id="upPlotTitle" class="text-sm font-extrabold text-slate-900 mt-1">--</h3>
            <p id="upPlotSub" class="text-[10px] text-slate-600">--</p>
          </div>
          <a href="https://upbhulekh.gov.in/" target="_blank" class="px-2.5 py-1 rounded-lg bg-slate-900 text-white text-[10px] font-bold">UP Bhulekh ↗</a>
        </div>
        <div id="upPlotWarn" class="hidden p-2 rounded-lg bg-amber-50 border border-amber-300 text-amber-900 text-[11px] font-semibold"></div>
        <div id="upUniqueCodeBar" class="hidden grid grid-cols-1 sm:grid-cols-3 gap-2 text-[11px]"></div>
        <div id="upPlotBody" class="bg-white rounded-xl p-3 border border-fuchsia-200 text-[11px] text-slate-800 whitespace-pre-wrap leading-relaxed max-h-72 overflow-y-auto">
          Click any Khasra / Gata on the active UP village map (or search a Khasra number) to pull live ownership details.
        </div>
      `;
      tabOverview.insertBefore(card, tabOverview.firstChild);
    }
  }

  window._upCloseDrawer = function () {
    document.getElementById("upDrawer")?.classList.add("hidden");
  };

  async function toggleUpDrawer() {
    const drawer = document.getElementById("upDrawer");
    if (!drawer) return;
    drawer.classList.toggle("hidden");
    if (!drawer.classList.contains("hidden") && !upDistrictsLoaded) {
      await loadUpDistricts();
    }
  }

  async function loadUpDistricts() {
    const sel = document.getElementById("upDistSel");
    sel.innerHTML = `<option value="">Loading 75 UP Districts...</option>`;
    try {
      const r = await fetch("/api/up/districts");
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || r.statusText);
      const items = d.items || [];
      sel.innerHTML = `<option value="">Select UP District (${items.length})...</option>` +
        items.map(it => `<option value="${esc(it.code)}">${esc(it.label)}</option>`).join("");
      upDistrictsLoaded = true;
    } catch (e) {
      sel.innerHTML = `<option value="">Error loading districts — retry</option>`;
      alert("UP BhuNaksha districts failed: " + e.message);
    }
  }

  async function onDistrictChange() {
    const dCode = document.getElementById("upDistSel").value;
    const tSel = document.getElementById("upTehSel");
    const vSel = document.getElementById("upVillSel");
    document.getElementById("upLoadVillBtn").disabled = true;
    vSel.disabled = true;
    vSel.innerHTML = `<option value="">Select Tehsil first...</option>`;
    if (!dCode) {
      tSel.disabled = true;
      tSel.innerHTML = `<option value="">Select District first...</option>`;
      return;
    }
    tSel.disabled = true;
    tSel.innerHTML = `<option value="">Loading Tehsils...</option>`;
    try {
      const r = await fetch(`/api/up/tehsils?district=${encodeURIComponent(dCode)}`);
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || r.statusText);
      const items = d.items || [];
      tSel.innerHTML = `<option value="">Select Tehsil (${items.length})...</option>` +
        items.map(it => `<option value="${esc(it.code)}">${esc(it.label)}</option>`).join("");
      tSel.disabled = false;
      tSel.classList.remove("bg-slate-50");
      tSel.classList.add("bg-white");
    } catch (e) {
      tSel.innerHTML = `<option value="">Failed to load Tehsils</option>`;
    }
  }

  async function onTehsilChange() {
    const dCode = document.getElementById("upDistSel").value;
    const tCode = document.getElementById("upTehSel").value;
    const vSel = document.getElementById("upVillSel");
    document.getElementById("upLoadVillBtn").disabled = true;
    if (!dCode || !tCode) {
      vSel.disabled = true;
      vSel.innerHTML = `<option value="">Select Tehsil first...</option>`;
      return;
    }
    vSel.disabled = true;
    vSel.innerHTML = `<option value="">Loading Villages...</option>`;
    try {
      const r = await fetch(`/api/up/villages?district=${encodeURIComponent(dCode)}&tehsil=${encodeURIComponent(tCode)}`);
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || r.statusText);
      const items = d.items || [];
      vSel.innerHTML = `<option value="">Select Village (${items.length})...</option>` +
        items.map(it => `<option value="${esc(it.code)}">${esc(it.label)}</option>`).join("");
      vSel.disabled = false;
      vSel.classList.remove("bg-slate-50");
      vSel.classList.add("bg-white");
    } catch (e) {
      vSel.innerHTML = `<option value="">Failed to load Villages</option>`;
    }
  }

  async function loadSelectedUpVillage() {
    const dCode = document.getElementById("upDistSel").value;
    const tCode = document.getElementById("upTehSel").value;
    const vCode = document.getElementById("upVillSel").value;
    if (!dCode || !tCode || !vCode) return;

    const btn = document.getElementById("upLoadVillBtn");
    const oldTxt = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Loading Village...";

    try {
      const r = await fetch(`/api/up/extent?district=${encodeURIComponent(dCode)}&tehsil=${encodeURIComponent(tCode)}&village=${encodeURIComponent(vCode)}`);
      const ext = await r.json();
      if (!r.ok) throw new Error(ext.detail || r.statusText);

      activeUpVillage = ext;
      upTileCount = 0;
      if (upWmsLayer) { map.removeLayer(upWmsLayer); upWmsLayer = null; }
      if (upPlotHighlightLayer) { map.removeLayer(upPlotHighlightLayer); upPlotHighlightLayer = null; }

      const card = document.getElementById("upPlotInfoCard");
      const warnEl = document.getElementById("upPlotWarn");
      card.classList.remove("hidden");
      document.getElementById("upActiveControls").classList.remove("hidden");
      document.getElementById("upPlotTitle").textContent = ext.attribution || `Village GIS Code: ${ext.gis_code}`;
      document.getElementById("upPlotSub").textContent = `CRS: ${ext.crs} • GIS Code: ${ext.gis_code} • Georeferenced: ${ext.georeferenced === false ? "No" : "Yes"}`;

      const hasValidBounds = ext.georeferenced !== false && Array.isArray(ext.bounds) && ext.bounds.length === 2;
      if (hasValidBounds) {
        warnEl.classList.add("hidden");
        warnEl.textContent = "";
        const op = parseFloat(document.getElementById("upOpacity").value) || 0.90;
        upWmsLayer = createUpTileLayer(ext.gis_code, op).addTo(map);
        map.fitBounds(ext.bounds, { padding: [24, 24], maxZoom: 16 });
        document.getElementById("upStatusMsg").textContent =
          `Active: ${ext.attribution || ext.gis_code} (${ext.crs}). Click any plot or search Khasra/Gata No.`;
        document.getElementById("upTileStats").textContent = "Requesting UP WMS tiles...";
      } else {
        warnEl.classList.remove("hidden");
        warnEl.textContent = ext.warning || "Village extent is not georeferenced inside Uttar Pradesh. Map stayed put instead of jumping south into the ocean.";
        document.getElementById("upStatusMsg").textContent =
          "Village map is not georeferenced on UP BhuNaksha — use Find box below for Khasra / Bhulekh ownership.";
        document.getElementById("upTileStats").textContent = "WMS skipped (local/non-georef coordinates)";
      }

      document.getElementById("upPlotBody").textContent =
        "Enter a Khasra / Gata number in the UP panel (Find) or click any parcel on a georeferenced village map to fetch live UP Bhulekh ownership details.";
    } catch (e) {
      alert("Could not load UP village extent: " + e.message);
    } finally {
      btn.disabled = false;
      btn.textContent = oldTxt;
    }
  }

  function clearUpOverlay() {
    activeUpVillage = null;
    if (upWmsLayer) { map.removeLayer(upWmsLayer); upWmsLayer = null; }
    if (upPlotHighlightLayer) { map.removeLayer(upPlotHighlightLayer); upPlotHighlightLayer = null; }
    document.getElementById("upActiveControls")?.classList.add("hidden");
    document.getElementById("upPlotInfoCard")?.classList.add("hidden");
  }

  function formatRawPlotInfo(data) {
    let infoTxt = (data.plot_info_formatted || data.plot_info_raw || "").trim();
    if (!infoTxt) {
      return "Plot found, but UP BhuNaksha returned empty ownership/ROR text for this Gata. Open UP Bhulekh above to verify.";
    }
    if (infoTxt.startsWith("<")) {
      infoTxt = infoTxt
        .replace(/<br\s*\/?>/gi, "\n")
        .replace(/<\/(?:p|div|tr|li|h\d|td)>/gi, "\n")
        .replace(/<[^>]+>/g, " ")
        .replace(/[ \t]+/g, " ")
        .replace(/\n{3,}/g, "\n\n")
        .trim();
    }
    return infoTxt;
  }

  function renderUpPlotResult(data) {
    const card = document.getElementById("upPlotInfoCard");
    card.classList.remove("hidden");
    if (upPlotHighlightLayer) { map.removeLayer(upPlotHighlightLayer); upPlotHighlightLayer = null; }

    if (!data || !data.found) {
      document.getElementById("upPlotTitle").textContent = "No UP Khasra / Gata found";
      document.getElementById("upPlotSub").textContent = activeUpVillage?.attribution || "";
      document.getElementById("upPlotBody").textContent = "Try a valid Khasra/Gata number or click directly inside a parcel boundary.";
      return;
    }

    document.getElementById("upPlotTitle").textContent = `UP Khasra / Gata No: ${data.khasra_no}`;
    document.getElementById("upPlotSub").textContent = `${data.attribution || activeUpVillage?.attribution || ""} • GIS Code: ${data.gis_code}`;
    document.getElementById("upPlotBody").textContent = formatRawPlotInfo(data);
    const uBar = document.getElementById("upUniqueCodeBar");
    if (uBar) {
      const uc = (data.unique_code || "").trim();
      const kh = (data.khata_no || "").trim();
      const ha = data.area_hectare != null ? `${data.area_hectare} ha (${data.area_acres} ac)` : "--";
      const clsLbl = data.land_class_label ? `<div class="text-[9px] text-slate-500 mt-0.5">${esc(data.land_class_label)}</div>` : "";
      const ucHtml = uc
        ? `<div class="flex items-center gap-1.5 mt-0.5"><span class="font-mono font-extrabold text-fuchsia-900 text-xs">${esc(uc)}</span><button type="button" onclick="window._upCopyUniqueCode('${esc(uc)}', this)" class="px-1.5 py-0.5 rounded bg-fuchsia-600 hover:bg-fuchsia-700 text-white text-[9px] font-bold">Copy</button></div>${clsLbl}`
        : `<div class="mt-0.5"><a href="${esc(data.unique_code_portal_url || "https://upbhulekh.gov.in/#/home")}" target="_blank" class="text-[10px] font-bold text-indigo-700 underline">Check Unique Code on UP Bhulekh ↗</a></div>`;
      uBar.innerHTML = `
        <div class="bg-white rounded-xl p-2 border border-fuchsia-200 sm:col-span-2">
          <div class="text-[9px] font-bold uppercase text-slate-500">UP Bhulekh 16-Digit Unique Code (यूनिक कोड)</div>
          ${ucHtml}
        </div>
        <div class="bg-white rounded-xl p-2 border border-fuchsia-200">
          <div class="text-[9px] font-bold uppercase text-slate-500">Khata / Area</div>
          <div class="font-extrabold text-slate-900 mt-0.5">Khata: ${esc(kh || "--")}</div>
          <div class="text-[10px] text-slate-600">${esc(ha)}</div>
        </div>
      `;
      uBar.classList.remove("hidden");
    }
    window._upCopyUniqueCode = function (code, btn) {
      navigator.clipboard?.writeText(code);
      if (btn) { const old = btn.textContent; btn.textContent = "Copied!"; setTimeout(() => btn.textContent = old, 1200); }
    };

    // Highlight & zoom ONLY if coordinates validated inside Uttar Pradesh
    if (data.georeferenced !== false && data.bbox_geojson && Array.isArray(data.bounds)) {
      upPlotHighlightLayer = L.geoJSON(data.bbox_geojson, {
        pane: ensureUpPane(),
        style: { color: "#d946ef", weight: 3, dashArray: "5,4", fillColor: "#d946ef", fillOpacity: 0.22 }
      }).addTo(map);
      if (data.center) {
        L.popup()
          .setLatLng([data.center.lat, data.center.lon])
          .setContent(`<b>UP Khasra / Gata: ${esc(data.khasra_no)}</b><br/><small>${esc(data.attribution || "")}</small>`)
          .openOn(map);
      }
    }
  }

  async function searchUpKhasraNo() {
    if (!activeUpVillage) return;
    const pno = (document.getElementById("upKhasraSearch").value || "").trim();
    if (!pno) return;
    const msg = document.getElementById("upStatusMsg");
    msg.textContent = `Searching Khasra / Gata ${pno}...`;
    try {
      const r = await fetch(`/api/up/plot-by-no?gis_code=${encodeURIComponent(activeUpVillage.gis_code)}&plot_no=${encodeURIComponent(pno)}&crs=${encodeURIComponent(activeUpVillage.crs || "")}`);
      const d = await r.json();
      renderUpPlotResult(d);
      if (d.found && d.georeferenced !== false && Array.isArray(d.bounds)) {
        map.fitBounds(d.bounds, { padding: [50, 50], maxZoom: 18 });
        msg.textContent = `Found Khasra / Gata ${d.khasra_no} (highlighted in magenta)`;
      } else if (d.found) {
        msg.textContent = `Found Khasra / Gata ${d.khasra_no} — ownership loaded (no valid map coords for zoom).`;
      } else {
        msg.textContent = `Khasra / Gata "${pno}" not found in this village.`;
      }
    } catch (e) {
      msg.textContent = `Search error: ${e.message}`;
    }
  }

  function attachMapClickHook() {
    if (typeof map === "undefined" || !map) {
      setTimeout(attachMapClickHook, 250);
      return;
    }
    map.on("click", async function (e) {
      if (!activeUpVillage || activeUpVillage.georeferenced === false || !Array.isArray(activeUpVillage.bounds)) return;
      const [[sLat, wLon], [nLat, eLon]] = activeUpVillage.bounds;
      const pad = 0.05;
      if (e.latlng.lat < sLat - pad || e.latlng.lat > nLat + pad || e.latlng.lng < wLon - pad || e.latlng.lng > eLon + pad) {
        return;
      }
      document.getElementById("upStatusMsg").textContent = `Looking up UP Khasra at ${e.latlng.lat.toFixed(5)}, ${e.latlng.lng.toFixed(5)}...`;
      try {
        const r = await fetch(
          `/api/up/plot-at-xy?gis_code=${encodeURIComponent(activeUpVillage.gis_code)}&lat=${e.latlng.lat}&lon=${e.latlng.lng}&crs=${encodeURIComponent(activeUpVillage.crs || "")}`
        );
        const d = await r.json();
        renderUpPlotResult(d);
        document.getElementById("upStatusMsg").textContent = d.found
          ? `Selected Khasra / Gata ${d.khasra_no} • ${activeUpVillage.attribution || ""}`
          : `No plot found at click — click inside a village boundary.`;
      } catch (err) {
        document.getElementById("upStatusMsg").textContent = `Plot lookup error: ${err.message}`;
      }
    });
  }

  window.addEventListener("DOMContentLoaded", function () {
    injectUpUi();
    attachMapClickHook();
  });
  if (document.readyState !== "loading") {
    injectUpUi();
    attachMapClickHook();
  }
})();