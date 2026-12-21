// ==================== CLEAN WORKSPACE UI: HR + UP CONTEXT, RIGHT PANEL TOGGLE & FULL-SCREEN MAP ====================
(function () {
  let isPanelOpen = true;
  let isFullMap = false;
  let isOverlaysCollapsed = false;
  let currentRegion = "gurgaon"; // "gurgaon" | "up" | "haryana_other"
  let lastCoords = { lat: 28.4595, lon: 77.0266 };

  // Gurgaon feasibility coverage envelope (covers Sohna, Manesar, New Gurgaon, SPR, Dwarka Exp, GCR)
  function detectRegion(lat, lon, nearestDistKm, upActive) {
    if (upActive) return "up";
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return "gurgaon";

    const inGurgaonBox = lat >= 28.20 && lat <= 28.56 && lon >= 76.72 && lon <= 77.22;
    if (inGurgaonBox && (nearestDistKm == null || nearestDistKm <= 18)) {
      return "gurgaon";
    }
    // Uttar Pradesh (Noida, Greater Noida, Ghaziabad, Jewar, Meerut, Agra, Lucknow, etc.)
    // Yamuna boundary around NCR is ~77.31E at Delhi/Noida and shifts east/west further south/north
    const inUp =
      (lon >= 77.31 && lat >= 23.5 && lat <= 30.6) ||
      (lon >= 77.22 && lat >= 28.50 && lat <= 29.9) ||
      (lat < 27.85 && lon >= 77.20);
    if (inUp) return "up";
    return "haryana_other";
  }

  function getEls() {
    const header = document.querySelector("header");
    const grid = document.querySelector("header + div.grid");
    const mapCol = document.getElementById("map")?.parentElement;
    const rightPanel = grid ? grid.children[1] : null;
    const overlayBox = mapCol ? mapCol.querySelector("div.absolute.bottom-4.left-4") : null;
    return { header, grid, mapCol, rightPanel, overlayBox };
  }

  function invalidateLeaflet() {
    if (typeof map !== "undefined" && map) {
      setTimeout(() => map.invalidateSize(true), 60);
      setTimeout(() => map.invalidateSize(true), 220);
    }
  }

  // ==================== 1. HEADER & WORKSPACE LAYOUT CONTROLS ====================
  function upgradeHeaderAndLayout() {
    const { header, mapCol, rightPanel, overlayBox } = getEls();
    if (!header || !mapCol || !rightPanel) return;

    // Update branding for Haryana + UP
    const h1 = header.querySelector("h1");
    if (h1) h1.textContent = "HR & UP Land Intelligence Portal";

    // Make header tidy and prevent top-right clipping
    header.classList.remove("h-16");
    header.classList.add("min-h-[56px]", "py-1.5");
    const controls = header.querySelector("div:last-child");
    if (controls) {
      controls.classList.remove("flex-wrap");
      controls.classList.add("flex-nowrap", "overflow-x-auto", "gap-1.5");

      const sectorJump = document.getElementById("sectorJump");
      if (sectorJump) {
        sectorJump.classList.add("max-w-[140px]");
        if (sectorJump.options[0]) sectorJump.options[0].textContent = "GGN Sectors...";
      }
      const latLonInput = document.getElementById("latLonInput");
      if (latLonInput) {
        latLonInput.classList.remove("w-44");
        latLonInput.classList.add("w-36");
      }
      const docxBtn = document.getElementById("exportDocxBtn");
      if (docxBtn) {
        docxBtn.textContent = "📄 Report (.docx)";
        docxBtn.classList.add("shrink-0");
      }

      // Add Right Panel Toggle button
      if (!document.getElementById("wsTogglePanelBtn")) {
        const panelBtn = document.createElement("button");
        panelBtn.id = "wsTogglePanelBtn";
        panelBtn.type = "button";
        panelBtn.title = "Show / Hide Right Panel";
        panelBtn.className = "shrink-0 px-2.5 py-1.5 rounded-lg bg-slate-700 hover:bg-slate-600 text-white font-bold text-xs border border-slate-500";
        panelBtn.textContent = "◫ Hide Panel";
        panelBtn.onclick = () => setPanelOpen(!isPanelOpen);
        controls.appendChild(panelBtn);
      }

      // Add Full-Screen Map button
      if (!document.getElementById("wsFullMapBtn")) {
        const fsBtn = document.createElement("button");
        fsBtn.id = "wsFullMapBtn";
        fsBtn.type = "button";
        fsBtn.title = "Full-Screen Map View (Esc to exit)";
        fsBtn.className = "shrink-0 px-2.5 py-1.5 rounded-lg bg-indigo-500 hover:bg-indigo-400 text-white font-extrabold text-xs shadow";
        fsBtn.textContent = "⛶ Full Map";
        fsBtn.onclick = () => setFullMap(!isFullMap);
        controls.appendChild(fsBtn);
      }
    }

    // Floating Right-Edge Tab to re-open Right Panel when collapsed
    if (!document.getElementById("wsReopenPanelTab")) {
      const tab = document.createElement("button");
      tab.id = "wsReopenPanelTab";
      tab.type = "button";
      tab.className = "hidden absolute top-1/2 -translate-y-1/2 right-0 z-[540] bg-slate-900/95 hover:bg-indigo-700 text-white text-xs font-extrabold px-2 py-3 rounded-l-xl shadow-xl border border-r-0 border-slate-600";
      tab.innerHTML = "◀<br/>P<br/>a<br/>n<br/>e<br/>l";
      tab.title = "Show Right Panel";
      tab.onclick = () => setPanelOpen(true);
      mapCol.appendChild(tab);
    }

    // Floating Full-Screen Map Toolbar (visible only in Full-Screen Map Mode)
    if (!document.getElementById("wsFullMapBar")) {
      const bar = document.createElement("div");
      bar.id = "wsFullMapBar";
      bar.className = "hidden absolute top-3 right-14 z-[560] bg-slate-900/95 backdrop-blur text-white rounded-xl shadow-xl border border-slate-600 px-2 py-1.5 flex items-center gap-1.5 text-xs";
      bar.innerHTML = `
        <button id="wsFsLayersBtn" type="button" class="px-2.5 py-1 rounded-lg bg-slate-700 hover:bg-slate-600 font-bold text-[11px]">🗺️ Layers</button>
        <button id="wsFsUpBtn" type="button" class="px-2.5 py-1 rounded-lg bg-fuchsia-500 hover:bg-fuchsia-400 text-slate-950 font-extrabold text-[11px]">UP Khasras</button>
        <button id="wsFsSetupBtn" type="button" class="px-2.5 py-1 rounded-lg bg-sky-500 hover:bg-sky-400 text-slate-950 font-bold text-[11px]">⚙️ Setup</button>
        <button id="wsFsPanelBtn" type="button" class="px-2.5 py-1 rounded-lg bg-slate-700 hover:bg-slate-600 font-bold text-[11px]">◫ Panel</button>
        <button id="wsFsExitBtn" type="button" class="px-2.5 py-1 rounded-lg bg-rose-600 hover:bg-rose-500 font-extrabold text-[11px]">✕ Exit Full Map</button>
      `;
      mapCol.appendChild(bar);

      document.getElementById("wsFsLayersBtn").onclick = () => setOverlaysCollapsed(!isOverlaysCollapsed);
      document.getElementById("wsFsUpBtn").onclick = () => {
        document.getElementById("upPanelToggleBtn")?.click();
      };
      document.getElementById("wsFsSetupBtn").onclick = () => {
        if (typeof openOverlayModal === "function") openOverlayModal();
      };
      document.getElementById("wsFsPanelBtn").onclick = () => setPanelOpen(!isPanelOpen);
      document.getElementById("wsFsExitBtn").onclick = () => setFullMap(false);
    }

    // Make the bottom-left GIS Map Overlays box collapsible so it doesn't clutter the map
    if (overlayBox && !document.getElementById("wsOverlayCollapseBtn")) {
      overlayBox.id = "gisOverlaysBox";
      const headerRow = overlayBox.firstElementChild;
      const bodyChildren = Array.from(overlayBox.children).slice(1);
      const bodyWrap = document.createElement("div");
      bodyWrap.id = "gisOverlaysBody";
      bodyWrap.className = "space-y-2";
      bodyChildren.forEach(ch => bodyWrap.appendChild(ch));
      overlayBox.appendChild(bodyWrap);

      if (headerRow) {
        const rightGroup = document.createElement("div");
        rightGroup.className = "flex items-center gap-2";
        const setupBtn = headerRow.querySelector("button");
        if (setupBtn) rightGroup.appendChild(setupBtn);

        const colBtn = document.createElement("button");
        colBtn.id = "wsOverlayCollapseBtn";
        colBtn.type = "button";
        colBtn.className = "px-1.5 py-0.5 rounded bg-slate-200 hover:bg-slate-300 text-slate-800 font-extrabold text-[11px] leading-none";
        colBtn.textContent = "−";
        colBtn.title = "Collapse / Expand GIS Map Overlays";
        colBtn.onclick = () => setOverlaysCollapsed(!isOverlaysCollapsed);
        rightGroup.appendChild(colBtn);
        headerRow.appendChild(rightGroup);
      }
    }

    // Keyboard shortcut: Esc exits Full Map
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && isFullMap) {
        setFullMap(false);
      }
    });
  }

  function setOverlaysCollapsed(collapsed) {
    isOverlaysCollapsed = !!collapsed;
    const body = document.getElementById("gisOverlaysBody");
    const box = document.getElementById("gisOverlaysBox");
    const btn = document.getElementById("wsOverlayCollapseBtn");
    if (body) body.classList.toggle("hidden", isOverlaysCollapsed);
    if (box) {
      box.classList.toggle("w-72", !isOverlaysCollapsed);
      box.classList.toggle("w-auto", isOverlaysCollapsed);
    }
    if (btn) btn.textContent = isOverlaysCollapsed ? "+" : "−";
  }

  function applyLayoutState() {
    const { header, mapCol, rightPanel } = getEls();
    const mapEl = document.getElementById("map");
    if (!header || !mapCol || !rightPanel || !mapEl) return;

    // Header visibility in Full Map mode
    header.classList.toggle("hidden", isFullMap);
    document.getElementById("wsFullMapBar")?.classList.toggle("hidden", !isFullMap);

    // Map height: 100vh in full map, calc(100vh - 56px) normally
    const hVal = isFullMap ? "100vh" : "calc(100vh - 56px)";
    mapEl.style.height = hVal;
    rightPanel.style.height = hVal;

    // Right panel visibility
    rightPanel.classList.toggle("hidden", !isPanelOpen);
    mapCol.classList.toggle("lg:col-span-6", isPanelOpen);
    mapCol.classList.toggle("lg:col-span-12", !isPanelOpen);

    // Update buttons & floating re-open tab
    const pBtn = document.getElementById("wsTogglePanelBtn");
    if (pBtn) pBtn.textContent = isPanelOpen ? "◫ Hide Panel" : "◫ Show Panel";

    const fsPBtn = document.getElementById("wsFsPanelBtn");
    if (fsPBtn) fsPBtn.textContent = isPanelOpen ? "◫ Hide Panel" : "◫ Show Panel";

    const reopenTab = document.getElementById("wsReopenPanelTab");
    if (reopenTab) reopenTab.classList.toggle("hidden", isPanelOpen);

    invalidateLeaflet();
  }

  function setPanelOpen(open) {
    isPanelOpen = !!open;
    applyLayoutState();
  }

  function setFullMap(full) {
    isFullMap = !!full;
    if (isFullMap) {
      isPanelOpen = false;
      setOverlaysCollapsed(true);
    } else {
      isPanelOpen = true;
      setOverlaysCollapsed(false);
    }
    applyLayoutState();
  }

  // ==================== 2. REGIONAL CONTEXT SWITCHER (CLEAN RIGHT PANEL OUTSIDE GURGAON) ====================
  function ensureRegionalContainer() {
    const { rightPanel } = getEls();
    if (!rightPanel) return null;

    let card = document.getElementById("wsRegionalPanel");
    if (!card) {
      card = document.createElement("div");
      card.id = "wsRegionalPanel";
      card.className = "hidden space-y-3";
      card.innerHTML = `
        <section id="wsRegionalHeader" class="bg-white rounded-2xl p-4 shadow-sm border border-slate-200 space-y-2.5">
          <div class="flex flex-wrap items-start justify-between gap-2">
            <div>
              <span id="wsRegionBadge" class="px-2.5 py-0.5 rounded-full text-[10px] font-extrabold uppercase bg-fuchsia-100 text-fuchsia-800">UTTAR PRADESH • LIVE CADASTRAL</span>
              <h2 id="wsRegionTitle" class="text-base font-extrabold text-slate-900 mt-1">Uttar Pradesh Land Intelligence</h2>
              <p id="wsRegionCoords" class="text-[11px] text-slate-500 font-mono">--</p>
            </div>
            <button id="wsJumpGgnBtn" type="button" class="px-2.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-bold text-[11px] shrink-0">
              ↗ Gurgaon Feasibility
            </button>
          </div>
          <p id="wsRegionNote" class="text-[11px] text-slate-600 leading-relaxed">
            Gurgaon feasibility tabs (FDP 2031, HARERA comps, DTCP bylaws & collector rates) are hidden outside Gurgaon so you get a clean cadastral workspace.
          </p>
          <div id="wsRegionActions" class="flex flex-wrap gap-2 pt-1">
            <button id="wsOpenUpDrawerBtn" type="button" class="px-3 py-1.5 rounded-lg bg-fuchsia-600 hover:bg-fuchsia-700 text-white font-bold text-xs">
              🗺️ Select UP District / Village
            </button>
            <button id="wsOpenHryOwnBtn" type="button" class="hidden px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-bold text-xs">
              📑 Jamabandi Ownership Tab
            </button>
          </div>
        </section>

        <!-- Clean Slot where UP BhuNaksha & Bhulekh Live card is mounted in UP mode -->
        <div id="wsUpCardSlot"></div>

        <!-- Clean Haryana-outside-Gurgaon Khasra card -->
        <div id="wsHryOtherCard" class="hidden bg-cyan-50/80 rounded-2xl p-4 shadow-sm border border-cyan-300 space-y-2 text-xs">
          <p class="text-[10px] font-extrabold uppercase text-cyan-900">Haryana State Khasra / Murabba & Village</p>
          <p id="wsHryOtherKhasra" class="text-xs font-bold text-slate-900">Zoom in (≥14) and click any cyan Khasra polygon on the map to inspect village/murabba/khasra details.</p>
          <div class="flex flex-wrap gap-2 pt-1">
            <a href="https://jamabandi.nic.in/land%20records/NakalRecord" target="_blank" class="px-2.5 py-1 rounded-lg bg-slate-900 text-white text-[10px] font-bold">Jamabandi Haryana ↗</a>
          </div>
        </div>
      `;
      rightPanel.insertBefore(card, rightPanel.firstChild);

      document.getElementById("wsJumpGgnBtn").onclick = () => {
        if (typeof map !== "undefined" && map) {
          map.setView([28.4595, 77.0266], 13);
        }
        const latInput = document.getElementById("latLonInput");
        if (latInput) latInput.value = "28.45950, 77.02660";
        if (typeof currentSite !== "undefined") {
          currentSite = { lat: 28.4595, lon: 77.0266, polygon: null };
        }
        // Close UP active overlay if user explicitly jumps back to Gurgaon
        document.getElementById("upClearBtn")?.click();
        setRegionMode("gurgaon", 28.4595, 77.0266);
        if (typeof runFeasibilityAnalysis === "function") {
          runFeasibilityAnalysis(false);
        }
      };

      document.getElementById("wsOpenUpDrawerBtn").onclick = () => {
        const drawer = document.getElementById("upDrawer");
        if (drawer && drawer.classList.contains("hidden")) {
          document.getElementById("upPanelToggleBtn")?.click();
        }
      };

      document.getElementById("wsOpenHryOwnBtn").onclick = () => {
        const ownSec = document.getElementById("tab_ownership");
        if (ownSec) ownSec.classList.toggle("hidden");
      };
    }
    return card;
  }

  function setRegionMode(region, lat, lon) {
    currentRegion = region;
    if (Number.isFinite(lat) && Number.isFinite(lon)) {
      lastCoords = { lat, lon };
    }
    const { rightPanel } = getEls();
    if (!rightPanel) return;

    const regionalPanel = ensureRegionalContainer();
    const ggnSiteBar = document.getElementById("corridorBadge")?.closest("section");
    const ggnTabBar = document.getElementById("tabBtn_overview")?.parentElement;
    const ggnTabs = ["tab_overview", "tab_bylaws", "tab_harera", "tab_collector", "tab_ownership"]
      .map(id => document.getElementById(id))
      .filter(Boolean);
    const docxBtn = document.getElementById("exportDocxBtn");
    const upCard = document.getElementById("upPlotInfoCard");
    const upSlot = document.getElementById("wsUpCardSlot");
    const tabOverview = document.getElementById("tab_overview");

    if (region === "gurgaon") {
      // FULL GURGAON FEASIBILITY MODE
      regionalPanel?.classList.add("hidden");
      ggnSiteBar?.classList.remove("hidden");
      ggnTabBar?.classList.remove("hidden");
      docxBtn?.classList.remove("hidden");
      // Return UP card back to tab_overview (hidden unless UP village active)
      if (upCard && tabOverview && upCard.parentElement !== tabOverview) {
        tabOverview.insertBefore(upCard, tabOverview.firstChild);
      }
      // Restore active Gurgaon tab
      if (typeof switchTab === "function") {
        const activeBtn = document.querySelector(".tab-btn.active");
        const tabKey = activeBtn ? activeBtn.id.replace("tabBtn_", "") : "overview";
        switchTab(tabKey);
      }
      return;
    }

    // BULLETPROOF: Hide EVERY direct child of rightPanel except #wsRegionalPanel!
    Array.from(rightPanel.children).forEach(ch => {
      if (ch.id === "wsRegionalPanel") {
        ch.classList.remove("hidden");
      } else {
        ch.classList.add("hidden");
      }
    });
    docxBtn?.classList.add("hidden");

    const badge = document.getElementById("wsRegionBadge");
    const title = document.getElementById("wsRegionTitle");
    const coordsEl = document.getElementById("wsRegionCoords");
    const noteEl = document.getElementById("wsRegionNote");
    const openUpBtn = document.getElementById("wsOpenUpDrawerBtn");
    const openHryOwnBtn = document.getElementById("wsOpenHryOwnBtn");
    const hryCard = document.getElementById("wsHryOtherCard");

    if (coordsEl) {
      coordsEl.textContent = `Coordinates: ${lastCoords.lat.toFixed(5)}, ${lastCoords.lon.toFixed(5)}`;
    }

    if (region === "up") {
      if (badge) {
        badge.textContent = "UTTAR PRADESH • LIVE BHUNAKSHA & BHULEKH";
        badge.className = "px-2.5 py-0.5 rounded-full text-[10px] font-extrabold uppercase bg-fuchsia-100 text-fuchsia-800";
      }
      if (title) title.textContent = "Uttar Pradesh Land Intelligence (75 Districts)";
      if (noteEl) {
        noteEl.textContent = "Gurgaon feasibility studies are automatically hidden while working in Uttar Pradesh. Use UP Khasras to load village maps, search Khasra/Gata numbers, and view live UP Bhulekh ownership.";
      }
      openUpBtn?.classList.remove("hidden");
      openHryOwnBtn?.classList.add("hidden");
      hryCard?.classList.add("hidden");

      // Mount UP BhuNaksha & Bhulekh Live card directly into the clean UP panel
      if (upCard && upSlot) {
        if (upCard.parentElement !== upSlot) upSlot.appendChild(upCard);
        upCard.classList.remove("hidden");
      }
    } else {
      // Rest of Haryana (outside Gurgaon)
      if (badge) {
        badge.textContent = "HARYANA STATE • CADASTRAL & OWNERSHIP";
        badge.className = "px-2.5 py-0.5 rounded-full text-[10px] font-extrabold uppercase bg-cyan-100 text-cyan-900";
      }
      if (title) title.textContent = "Haryana Land & Khasra Workspace (Outside Gurgaon)";
      if (noteEl) {
        noteEl.textContent = "Full development feasibility studies (FDP 2031, HARERA supply, DTCP sector bylaws) activate automatically for Gurgaon sites. Haryana state Khasra overlays & Jamabandi ownership remain active here.";
      }
      openUpBtn?.classList.add("hidden");
      openHryOwnBtn?.classList.remove("hidden");
      hryCard?.classList.remove("hidden");
      if (upCard && tabOverview && upCard.parentElement !== tabOverview) {
        tabOverview.insertBefore(upCard, tabOverview.firstChild);
        upCard.classList.add("hidden");
      }
      const khTxt = document.getElementById("ovKhasraInfo")?.textContent;
      const hryKh = document.getElementById("wsHryOtherKhasra");
      if (hryKh && khTxt && khTxt !== "--") hryKh.textContent = khTxt;
    }
  }

  // ==================== 3. HOOK INTO EXISTING DOSSIER, MAP OVERLAY & UP VILLAGE EVENTS ====================
  function hookExistingFunctions() {
    // Wrap renderDossier so outside-Gurgaon clicks switch cleanly instead of showing Sector 24 / Marketability
    if (typeof window.renderDossier === "function" && !window._wsWrappedDossier) {
      const origRenderDossier = window.renderDossier;
      window.renderDossier = function (d) {
        origRenderDossier(d);
        const s = d?.site || {};
        const lat = Number(s.lat);
        const lon = Number(s.lon);
        const distKm = s.nearest_sector_dist_km != null ? Number(s.nearest_sector_dist_km) : null;
        const upActiveControls = document.getElementById("upActiveControls");
        const isUpVillageLoaded = upActiveControls && !upActiveControls.classList.contains("hidden");
        const reg = detectRegion(lat, lon, distKm, isUpVillageLoaded && !(lat >= 28.20 && lat <= 28.56 && lon >= 76.72 && lon <= 77.22));
        setRegionMode(reg, lat, lon);
      };
      window._wsWrappedDossier = true;
    }

    // Wrap renderMapSiteOverlay so clicking in UP doesn't drop a "Near Sector 24 (39 km)" red pin + 5km Gurgaon ring
    if (typeof window.renderMapSiteOverlay === "function" && !window._wsWrappedOverlay) {
      const origRenderOverlay = window.renderMapSiteOverlay;
      window.renderMapSiteOverlay = function (d) {
        const s = d?.site || {};
        const lat = Number(s.lat);
        const lon = Number(s.lon);
        const distKm = s.nearest_sector_dist_km != null ? Number(s.nearest_sector_dist_km) : null;
        const reg = detectRegion(lat, lon, distKm, false);
        if (reg === "gurgaon") {
          origRenderOverlay(d);
        } else {
          if (typeof sitePinLayer !== "undefined" && sitePinLayer) {
            sitePinLayer.clearLayers();
            L.circleMarker([lat, lon], {
              radius: 7, color: "#ffffff", weight: 2.5,
              fillColor: reg === "up" ? "#c026d3" : "#0891b2", fillOpacity: 1
            }).bindPopup(`<b>Selected Point (${reg === "up" ? "Uttar Pradesh" : "Haryana"})</b><br/>${lat.toFixed(5)}, ${lon.toFixed(5)}`)
              .addTo(sitePinLayer);
          }
          if (typeof poiLayer !== "undefined" && poiLayer) poiLayer.clearLayers();
        }
      };
      window._wsWrappedOverlay = true;
    }

    // When user clicks "Load UP Village Map", switch right panel to UP mode cleanly
    const upLoadBtn = document.getElementById("upLoadVillBtn");
    if (upLoadBtn && !upLoadBtn.dataset.wsHooked) {
      upLoadBtn.dataset.wsHooked = "1";
      upLoadBtn.addEventListener("click", () => {
        const switchToUp = () => {
          const c = typeof map !== "undefined" && map ? map.getCenter() : lastCoords;
          setRegionMode("up", c.lat, c.lng ?? c.lon);
        };
        setTimeout(switchToUp, 500);
        setTimeout(switchToUp, 1800);
      });
    }

    // When user clears UP overlay, re-evaluate region from current map center
    const upClearBtn = document.getElementById("upClearBtn");
    if (upClearBtn && !upClearBtn.dataset.wsHooked) {
      upClearBtn.dataset.wsHooked = "1";
      upClearBtn.addEventListener("click", () => {
        const c = typeof map !== "undefined" && map ? map.getCenter() : lastCoords;
        const reg = detectRegion(c.lat, c.lng ?? c.lon, null, false);
        setRegionMode(reg, c.lat, c.lng ?? c.lon);
      });
    }
  }

  function boot() {
    upgradeHeaderAndLayout();
    ensureRegionalContainer();
    hookExistingFunctions();
    applyLayoutState();
    // Re-run hook once after up_layer.js finishes injecting its drawer buttons
    setTimeout(() => {
      upgradeHeaderAndLayout();
      hookExistingFunctions();
    }, 600);
  }

  window.addEventListener("DOMContentLoaded", boot);
  if (document.readyState !== "loading") boot();
})();
