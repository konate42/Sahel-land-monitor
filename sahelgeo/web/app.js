// Only these parameters are used to reopen a WebGIS view.
const address = new URL(window.location.href);
for (const key of [...address.searchParams.keys()]) {
  if (key !== "job" && key !== "compare") address.searchParams.delete(key);
}
if (address.href !== window.location.href) {
  window.history.replaceState(window.history.state, "", address);
}

const byId = id => document.getElementById(id);
const views = {
  dashboard: ["Tableau de bord", "Zone d’étude originale du Niger"],
  analysis: ["Analyses", "Sélection de la zone et des sources"],
  results: ["Résultats", "Carte, facteurs et exports"],
  comparison: ["Comparaison", "Évolution des classes sur l’emprise commune"],
  history: ["Historique", "Analyses enregistrées sur ce poste"]
};
let view = "dashboard";
let mapBounds, resultMapTitle;
let monitoring = false;
const publicationWarning = /^Carte expérimentale\s*[—–-]\s*validation terrain incomplète\.?$/i;
const setStatus = (message, error = false) => {
  monitoring = true;
  byId("job-monitor").hidden = false;
  byId("status").textContent = publicationWarning.test(message) ? "Analyse terminée." : message;
  byId("status").dataset.error = String(error);
};
function setProgress(value) {
  byId("progress").value = value;
  byId("progress-label").textContent = value + " %";
}

function showView(next) {
  if (next !== "comparison") {
    removeComparisonLayers();
    if (map && overlay && next !== "analysis") {
      overlay.addTo(map);
      noDataOverlay?.addTo(map);
    }
    if (next === "analysis") {
      overlay?.remove();
      noDataOverlay?.remove();
    }
    if (view === "comparison" || view === "analysis") {
      if (next !== "analysis") fitMap(mapBounds);
      byId("map-heading").textContent = resultMapTitle || "Carte de la zone d’étude";
      byId("map-caption").textContent = "Zone d’étude";
    }
  }
  if (next === "analysis") {
    byId("map-heading").textContent = "Sélection de la zone";
    fitMap(activeZoneBounds);
    byId("map-caption").textContent = activeZoneLabel();
  }
  view = next;
  if (map && selectedLayer) {
    if (next === "comparison") selectedLayer.remove();
    else selectedLayer.addTo(map);
  }
  refreshDiagnostic();
  for (const panel of document.querySelectorAll("[data-panel]")) panel.hidden = panel.dataset.panel !== next;
  for (const button of document.querySelectorAll("[data-view]")) {
    if (button.dataset.view === next) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  [byId("page-title").textContent, byId("page-description").textContent] = views[next];
  byId("job-monitor").hidden = !monitoring || next === "comparison";
  if (next === "history") refreshHistory();
}

function fitMap(bounds) {
  if (map && bounds) map.fitBounds(L.latLngBounds(bounds).pad(.1), {maxZoom: 14, animate: false});
}
const map = window.L ? L.map("map").setView([16.4, 9.4], 6) : null;
let geometry, selectedLayer, overlay, noDataOverlay, busy = false;
let standardZone, activeZoneBounds, zoneRevision = 0;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

const diagnosticRoot = "/assets/diagnostic/eau-hwsd-2024";
const diagnosticButton = byId("map-diagnostic");
const diagnosticLegend = byId("diagnostic-legend");
let diagnosticContext, diagnosticOverlay, diagnosticPopup, diagnosticData;
let diagnosticEnabled = false;

async function loadDiagnostic() {
  const metadata = await request(diagnosticRoot + ".json");
  const image = new Image();
  image.src = diagnosticRoot + ".png";
  await image.decode();
  const canvas = document.createElement("canvas");
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  const ctx = canvas.getContext("2d");
  ctx.drawImage(image, 0, 0);
  const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height);
  const display = ctx.createImageData(canvas.width, canvas.height);
  const colors = new Map(metadata.classes.map(([id, , color]) => [
    id, color.slice(1).match(/../g).map(value => parseInt(value, 16))
  ]));
  for (let i = 0; i < pixels.data.length; i += 4) {
    const color = colors.get(pixels.data[i] % 16);
    if (color) {
      display.data.set([...color, 255], i);
    }
  }
  ctx.putImageData(display, 0, 0);
  return {metadata, pixels, url: canvas.toDataURL(), bounds: L.latLngBounds(metadata.bounds)};
}

function describeDiagnostic(text) {
  const paragraph = document.createElement("p");
  paragraph.textContent = text;
  return paragraph;
}

function diagnosticIsActive() {
  return Boolean(map && diagnosticEnabled && diagnosticContext && ["dashboard", "results"].includes(view));
}

async function refreshDiagnostic() {
  diagnosticOverlay?.remove();
  diagnosticPopup?.remove();
  diagnosticOverlay = diagnosticPopup = undefined;
  diagnosticButton.disabled = !map || !diagnosticContext || !["dashboard", "results"].includes(view);
  diagnosticButton.setAttribute("aria-pressed", String(diagnosticIsActive()));
  diagnosticLegend.hidden = !diagnosticIsActive();
  if (diagnosticLegend.hidden) return;
  const context = diagnosticContext;
  const content = byId("diagnostic-content");
  if (context.year !== 2024) {
    content.replaceChildren(describeDiagnostic(context.year + " · Vérification annuelle non disponible"));
    return;
  }
  content.replaceChildren(describeDiagnostic("Chargement du diagnostic 2024…"));
  try {
    diagnosticData ||= loadDiagnostic();
    const data = await diagnosticData;
    if (context !== diagnosticContext || !diagnosticIsActive()) return;
    if (context.job !== data.metadata.job) {
      content.replaceChildren(describeDiagnostic("Diagnostic disponible pour la carte publiée de 2024, dans la zone NoData de l’est."));
      return;
    }
    if (!diagnosticOverlay) {
      diagnosticOverlay = L.imageOverlay(data.url, data.bounds, {zIndex: 10, opacity: 0.96}).addTo(map);
    }
    const list = document.createElement("ul");
    for (const [, name, color, area] of data.metadata.classes) {
      const row = document.createElement("li");
      const swatch = document.createElement("span");
      swatch.className = "legend";
      swatch.style.backgroundColor = color;
      row.append(swatch, name + " · " + surface(area) + " km²");
      list.append(row);
    }
    const zoom = document.createElement("button");
    zoom.type = "button";
    zoom.textContent = "Centrer sur la zone vérifiée";
    zoom.onclick = () => fitMap(data.bounds);
    content.replaceChildren(
      describeDiagnostic("Zone NoData de l’est · janvier à décembre 2024 · EC JRC/Google et HWSD v1.2"),
      list, zoom,
      describeDiagnostic("Bleus : hors domaine du modèle terrestre les mois où l’eau est observée. Cliquez sur la zone pour connaître le nombre de mois observés.")
    );
  } catch {
    diagnosticData = undefined;
    if (context === diagnosticContext && diagnosticIsActive()) {
      content.replaceChildren(describeDiagnostic("Impossible de charger le diagnostic. Désactivez puis réactivez le calque pour réessayer."));
    }
  }
}

diagnosticButton.onclick = () => {
  diagnosticEnabled = !diagnosticEnabled;
  refreshDiagnostic();
};

async function showDiagnosticPixel({latlng}) {
  const layer = diagnosticOverlay;
  if (!layer) return;
  const {metadata, pixels, bounds} = await diagnosticData;
  if (layer !== diagnosticOverlay || !bounds.contains(latlng)) return;
  const nw = map.project(bounds.getNorthWest(), 0);
  const se = map.project(bounds.getSouthEast(), 0);
  const point = map.project(latlng, 0);
  const x = Math.floor((point.x - nw.x) / (se.x - nw.x) * pixels.width);
  const y = Math.floor((point.y - nw.y) / (se.y - nw.y) * pixels.height);
  if (x < 0 || y < 0 || x >= pixels.width || y >= pixels.height) return;
  const offset = 4 * (y * pixels.width + x);
  const [classification, water, observed] = pixels.data.subarray(offset, offset + 3);
  const item = metadata.classes.find(row => row[0] === classification % 16);
  if (!item) return;
  const unit = ["", "WR · eaux intérieures", "NI · absence de données", "DS · dunes et sables mobiles"][water >> 4];
  const box = document.createElement("div");
  box.className = "diagnostic-popup";
  const title = document.createElement("strong");
  title.textContent = item[1];
  const limit = classification % 16 <= 3
    ? "Hors domaine du modèle terrestre les mois où l’eau est détectée. Le bleu ne décrit pas la présence d’eau en 2025 ou 2026."
    : "Un mois sans observation ne permet pas de conclure à l’absence d’eau. Le diagnostic ne fournit aucune valeur pédologique de remplacement.";
  box.append(title,
    describeDiagnostic("JRC Global Surface Water v1.5 · 2024 · eau détectée " + (water % 16) + " mois, " + observed + " mois observés sur 12."),
    describeDiagnostic("HWSD v1.2 · " + unit),
    describeDiagnostic("Facteurs manquants à 1 km : réserve en eau disponible, fragments grossiers et texture du sol"
      + (classification >= 16 ? ", ainsi que le facteur LS." : ".")),
    describeDiagnostic(limit));
  diagnosticPopup ||= L.popup({maxWidth: 300});
  diagnosticPopup.setLatLng(latlng).setContent(box).openOn(map);
}


async function request(url, options) {
  const response = await fetch(url, options).catch(() => {
    throw new Error("Le service ne répond pas. Vérifiez que le WebGIS est démarré.");
  });
  if (!response.ok) {
    const info = await response.json().catch(() => ({}));
    throw new Error(typeof info.detail === "string" ? info.detail : `Requête refusée (${response.status}).`);
  }
  return response.json();
}

function activeZoneLabel() {
  if (!geometry) return "Zone standard indisponible";
  return geometry === standardZone ? "Zone standard · limite du Niger" : "Zone importée";
}

function selectZone(raw, standard = false) {
  if (raw?.type === "FeatureCollection" && raw.features.length === 1) raw = raw.features[0];
  const candidate = raw?.type === "Feature" ? raw.geometry : raw;
  const polygons = candidate?.type === "FeatureCollection"
    ? candidate.features.map(feature => feature.geometry) : [candidate];
  if (!polygons.length || polygons.some(polygon => !["Polygon", "MultiPolygon"].includes(polygon?.type))) {
    throw new Error("Le GeoJSON doit contenir un Polygon ou MultiPolygon.");
  }
  if (map) {
    const layer = L.geoJSON(candidate, { style: {color: "#097657", weight: 2, fillOpacity: 0.06} });
    if (!layer.getBounds().isValid()) throw new Error("La zone ne contient aucune coordonnée.");
    selectedLayer?.remove();
    selectedLayer = layer;
    if (view !== "comparison") selectedLayer.addTo(map);
    activeZoneBounds = layer.getBounds();
    fitMap(activeZoneBounds);
  }
  geometry = candidate;
  if (standard) standardZone = candidate;
  zoneRevision++;
  byId("source-status").textContent = "";
  byId("source-check").disabled = busy;
  byId("zone").dataset.error = "false";
  byId("zone").textContent = activeZoneLabel();
  if (view === "analysis") byId("map-caption").textContent = activeZoneLabel();
  byId("run").disabled = busy;
  byId("historical").disabled = busy;
}

if (map) {
  new ResizeObserver(() => map.invalidateSize({pan: false})).observe(byId("map"));
  const basemap = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, attribution: "&copy; OpenStreetMap contributors"
  }).addTo(map);
  byId("map-fit").onclick = () => fitMap(view === "comparison" && comparison ? comparison.bounds : (view === "analysis" ? activeZoneBounds : mapBounds || activeZoneBounds));
  byId("map-basemap").onclick = event => {
    if (map.hasLayer(basemap)) basemap.remove();
    else basemap.addTo(map);
    event.currentTarget.setAttribute("aria-pressed", String(map.hasLayer(basemap)));
  };
  map.on("mousemove", ({latlng}) => {
    byId("map-coordinates").textContent = latlng.lat.toFixed(4) + "°, " + latlng.lng.toFixed(4) + "°";
  });
  map.on("click", showDiagnosticPixel);
} else {
  byId("map-fit").disabled = byId("map-basemap").disabled = true;
  byId("map").textContent = "Bibliothèque cartographique indisponible. Vous pouvez importer une zone.";
}

async function restoreStandardZone(initial = false) {
  const button = byId("reset-zone");
  const revision = zoneRevision;
  button.disabled = true;
  try {
    if (view === "comparison" && !initial) showView("analysis");
    const data = standardZone || await request("/api/region");
    if (revision !== zoneRevision) return;
    selectZone(data, true);
  } catch (error) {
    byId("zone").dataset.error = "true";
    byId("zone").textContent = "La zone standard n’a pas pu être chargée. " + error.message;
    if (!initial) setStatus(byId("zone").textContent, true);
  } finally {
    button.disabled = false;
  }
}
byId("reset-zone").onclick = () => restoreStandardZone();
restoreStandardZone(true);

byId("import").onchange = async event => {
  const file = event.target.files[0];
  if (!file) return;
  event.target.value = "";
  const revision = ++zoneRevision;
  try {
    byId("zone").dataset.error = "false";
    if (file.name.toLowerCase().endsWith(".zip")) {
      byId("zone").textContent = "Lecture du shapefile…";
      const imported = await request("/api/import-shapefile", {method: "POST", body: file});
      if (revision === zoneRevision) selectZone(imported);
    } else {
      const imported = JSON.parse(await file.text());
      if (revision === zoneRevision) selectZone(imported);
    }
  } catch (error) {
    if (revision !== zoneRevision) return;
    byId("zone").dataset.error = "true";
    byId("zone").textContent = error instanceof SyntaxError ? "Le fichier GeoJSON n’est pas un JSON valide." : error.message;
  }
};

async function show(state) {
  const experimental = state.mode === "experimental";
  const base = experimental ? "/api/experimental-map/" : `/api/jobs/${state.id}/files/`;
  const results = byId("results");
  byId("result-empty").hidden = true;
  if (state.status === "complete") {
    const [meta, stats] = await Promise.all([request(base + "metadata.json"), request(base + "statistics.json")]);
    if (map) {
      overlay = L.imageOverlay(base + "preview.png", meta.preview_bounds, {opacity: .85}).addTo(map);
      if ((state.files || []).includes("nodata.png")) {
        noDataOverlay = L.imageOverlay(base + "nodata.png", meta.preview_bounds, {opacity: .65}).addTo(map);
      }
      mapBounds = L.latLngBounds(meta.preview_bounds);
      fitMap(mapBounds);
    }
    const heading = document.createElement("h3");
    heading.textContent = "Superficies classées";
    results.append(heading);
    const year = meta.analysis_year || state.year;
    diagnosticContext = {year, job: state.id};
    refreshDiagnostic();
    resultMapTitle = "Carte de dégradation · " + year;
    byId("map-heading").textContent = resultMapTitle;
    byId("map-caption").textContent = "Zone d’étude";
    for (const button of document.querySelectorAll("[data-year]")) {
      button.setAttribute("aria-pressed", String(Number(button.dataset.year) === year));
    }
    if (state.published) renderDashboard(year, stats);
    if (experimental) {
      const note = document.createElement("p");
      note.textContent = `${meta.prediction_cells} cellules classées · ${meta.outside_training_cells} hors plages ou catégories observées.`;
      results.append(note);
      if (meta.original_study) {
        const coverage = document.createElement("p");
        const number = value => value.toLocaleString("fr", {maximumFractionDigits: 2});
        coverage.textContent = `Zone d’étude originale · ${number(stats.coverage_percent)} % classés · ${number(stats.unknown_area_km2)} km² sans données.`;
        results.append(coverage);
        if (meta.revision) {
          const revision = document.createElement("p");
          revision.textContent = meta.revision;
          results.append(revision);
        }
      }
    }
    if (meta.transfer_experimental) {
      const coverage = document.createElement("p");
      const number = value => value.toLocaleString("fr", {maximumFractionDigits: 2});
      coverage.textContent = "Année " + state.year + " · " + number(stats.coverage_percent)
        + " % classés · " + number(stats.unknown_area_km2) + " km² sans données (en gris).";
      results.append(coverage);
    }
    results.append(classLegend(stats, true));
  }
  if (state.mode === "annual" && ["complete", "blocked_compatibility", "factors_ready", "factors_incomplete"].includes(state.status)) {
    const data = await request(base + "manifest.json");
    const heading = document.createElement("h3");
    const count = Object.values(data.factors).filter(factor => factor.valid_cells > 0).length;
    heading.textContent = `${count} facteurs calculés sur 11`;
    results.append(heading);
    const compatibility = data.rf_compatibility?.factors;
    const provenance = Object.values(data.source_provenance || {});
    const binaryRain = provenance.filter(source => source.binary_asset)
      .map(source => source.binary_asset.match(/[0-9]{8}/)?.[0])
      .filter(Boolean).map(day => day.slice(6) + "/" + day.slice(4, 6) + "/" + day.slice(0, 4));
    const statuses = {compatible: "RF compatible", incompatible: "RF incompatible",
      unverified: "RF à démontrer", unavailable: "Données indisponibles"};
    for (const [name, factor] of Object.entries(data.factors)) {
      const check = compatibility?.[name];
      const details = document.createElement("details");
      const title = document.createElement("summary");
      title.textContent = `${factor.name} · ${statuses[check?.status] || (factor.valid_cells ? "Calculé" : "Données indisponibles")}`;
      details.append(title);
      const lines = [
        factor.error || check?.reason || data.factors_blockers?.[name],
        `${factor.valid_cells ?? 0} / ${factor.zone_cells ?? data.zone_cells} cellules valides · ${factor.unit}`,
        factor.source_dataset,
        ["cumul", "inten"].includes(name) && binaryRain.length
          ? "Archive binaire officielle NOAA RFE 2.0 · " + binaryRain.join(", ") : null,
        name === "slope" && data.source_provenance?.pente_statique
          ? "Pente statique vérifiée avec les compléments MNT de la référence nationale." : null,
        factor.period?.type === "fixed" ? `Millésime fixe ${factor.period.year}` : null,
        factor.period?.type === "static" ? "Source statique" : null,
        factor.period?.composite_indices ? `${factor.period.composite_indices.length} composites` : null,
        factor.period?.provisional_composites?.length
          ? `Composites NDVI provisoires masqués · ${factor.period.provisional_composites.join(", ")}` : null,
        factor.period?.start ? `${factor.period.start} au ${factor.period.end}` : null,
        factor.input_coverage ? `${factor.input_coverage.available} / ${factor.input_coverage.expected} sources disponibles` : null,
        factor.method,
        factor.agrhymet ? `AGRHYMET · ${factor.agrhymet.detail}` : null,
        data.thematic_classes?.[name]?.status === "produite"
          ? data.thematic_classes[name].source : data.thematic_classes?.[name]?.reason,
      ];
      for (const value of lines.filter(Boolean)) {
        const paragraph = document.createElement("p");
        paragraph.textContent = value;
        details.append(paragraph);
      }
      if ((state.files || []).includes(name + ".tif")) {
        const link = document.createElement("a");
        link.href = base + name + ".tif";
        link.download = name + ".tif";
        link.textContent = factor.valid_cells ? "Télécharger le GeoTIFF" : "Télécharger le GeoTIFF NoData";
        details.append(link);
      }
      const thematic = data.thematic_classes?.[name]?.file;
      if (thematic && (state.files || []).includes(thematic)) {
        const link = document.createElement("a");
        link.href = base + thematic;
        link.download = thematic;
        link.textContent = "Télécharger les classes thématiques";
        const paragraph = document.createElement("p");
        paragraph.append(link);
        details.append(paragraph);
      }
      results.append(details);
    }
    for (const message of Object.values(data.source_errors || {})) {
      const error = document.createElement("p");
      error.textContent = message;
      results.append(error);
    }
  }
  const files = document.createElement("ul");
  files.className = "export-list";
  const exportLabels = {"prediction.tif": "Carte GeoTIFF", "statistics.csv": "Superficies CSV",
    "report.pdf": "Rapport PDF", "predictors.tif": "Pile des facteurs"};
  for (const file of state.files || []) {
    if (state.mode === "annual" && file.endsWith(".tif") && !file.startsWith("indice-")
        && file !== "predictors.tif" && file !== "prediction.tif") continue;
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.href = base + encodeURIComponent(file);
    link.download = file;
    link.textContent = exportLabels[file] || file;
    link.title = file;
    item.append(link);
    files.append(item);
  }
  if (files.childElementCount) {
    const heading = document.createElement("h3");
    heading.textContent = "Téléchargements";
    results.append(heading, files);
  } else if (!results.childElementCount) {
    byId("result-empty").hidden = false;
  }
}

const noDataLabel = "NO/DATA";
const noDataHint = "Absence d'un ou plusieurs facteurs nécessaires à la classification, ou pixel hors domaine valide du traitement.";

function classLegend(stats, includePercentages = false) {
  const legend = document.createElement("ul");
  legend.className = "legend-list";
  for (const row of stats.class_rows) {
    const item = document.createElement("li");
    const swatch = document.createElement("span");
    swatch.className = "legend";
    swatch.style.backgroundColor = row.color;
    const name = document.createElement("span");
    name.textContent = row.label.replace(/^Dégradation /, "");
    const value = document.createElement("span");
    value.className = "class-value";
    value.textContent = surface(row.area_km2) + " km²";
    if (includePercentages && stats.classified_area_km2 > 0) {
      value.textContent += " · " + surface(100 * row.area_km2 / stats.classified_area_km2) + " %";
    }
    item.append(swatch, name, value);
    legend.append(item);
  }
  const noData = document.createElement("li");
  noData.title = noDataHint + " La superficie affichée concerne l’emprise étudiée.";
  const swatch = document.createElement("span");
  swatch.className = "legend";
  swatch.style.backgroundColor = "#777e87";
  noData.append(swatch, noDataLabel);
  if (Number.isFinite(stats.unknown_area_km2)) {
    const area = document.createElement("span");
    area.className = "class-value";
    area.textContent = surface(stats.unknown_area_km2) + " km²";
    noData.append(area);
  }
  legend.append(noData);
  return legend;
}

function renderDashboard(year, stats) {
  const coverage = document.createElement("div");
  coverage.className = "metric";
  const percentage = document.createElement("strong");
  percentage.textContent = surface(stats.coverage_percent) + " %";
  coverage.append(percentage, "Surface classée en " + year);
  const details = document.createElement("button");
  details.type = "button";
  details.textContent = "Consulter les résultats";
  details.onclick = () => showView("results");
  byId("dashboard-summary").replaceChildren(coverage, classLegend(stats), details);
}

let comparison, comparisonLayers = [];
const surface = value => value.toLocaleString("fr", {maximumFractionDigits: 2});
const comparisonAsset = name => "/api/national-comparison/files/" + name + "?version=" + comparison.assets[name];
const annualRaster = year => "/api/national-comparison/" + year + "/prediction.tif?version="
  + comparison.years[year].prediction_sha256;

function removeComparisonLayers() {
  comparisonLayers.forEach(layer => layer.remove());
  comparisonLayers = [];
}

function clipComparison() {
  if (comparisonLayers.length !== 2) return;
  const image = comparisonLayers[1].getElement();
  if (!image) return;
  const bounds = image.getBoundingClientRect();
  const mapBounds = byId("map").getBoundingClientRect();
  const divider = mapBounds.left + mapBounds.width * Number(byId("comparison-slider").value) / 100;
  image.style.clipPath = "inset(0 0 0 " + Math.max(0, Math.min(bounds.width, divider - bounds.left)) + "px)";
}

function comparisonLink(label, href, filename) {
  const link = document.createElement("a");
  link.textContent = label;
  link.href = href;
  link.download = filename;
  return link;
}

function comparisonMatrix(pair, earlier, later) {
  const table = document.createElement("table");
  const caption = table.createCaption();
  caption.textContent = "Transitions en km² · lignes " + earlier + " · colonnes " + later;
  const header = table.createTHead().insertRow();
  for (const label of ["Classe", 1, 2, 3, 4, 5]) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = label;
    header.append(cell);
  }
  const body = table.createTBody();
  for (let from = 1; from <= 5; from++) {
    const row = body.insertRow();
    const label = document.createElement("th");
    label.scope = "row";
    label.textContent = from;
    row.append(label);
    for (const record of pair.rows.filter(record => record.from === from)) {
      const cell = row.insertCell();
      cell.textContent = record.area_km2.toLocaleString("fr", {maximumFractionDigits: 0});
      cell.title = surface(record.area_km2) + " km² · " + surface(record.percent) + " %";
    }
  }
  return table;
}

function updateComparison(fit = false) {
  const key = byId("comparison-pair").value;
  const [earlier, later] = key.split("-");
  const pair = comparison.pairs[key];
  byId("map-heading").textContent = "Comparaison · " + earlier + "–" + later;
  byId("map-caption").textContent = "Emprise commune aux trois années";
  const swipe = byId("comparison-mode").value === "swipe";
  byId("comparison-swipe").hidden = !swipe;
  removeComparisonLayers();
  if (map) {
    const names = swipe ? ["niger-" + earlier + ".png", "niger-" + later + ".png"] : [pair.preview];
    comparisonLayers = names.map(name => L.imageOverlay(comparisonAsset(name), comparison.bounds)
      .on("load", clipComparison)
      .on("error", () => setStatus("Une couche comparative n’a pas pu être chargée."))
      .addTo(map));
    if (fit) fitMap(comparison.bounds);
    clipComparison();
  }

  const caption = byId("comparison-caption");
  caption.textContent = (swipe ? earlier + " à gauche · " + later + " à droite. " : earlier + " → " + later + ". ")
    + surface(pair.changed_km2) + " km² changent de classe (" + surface(100 * pair.changed_km2 / comparison.common_km2)
    + " %) sur les " + surface(comparison.common_km2) + " km² classés les trois années.";
  const legend = document.createElement("ul");
  legend.className = "comparison-legend";
  const entries = swipe ? Object.values(comparison.classes) : Object.values(comparison.change);
  for (const [label, color] of [...entries, [noDataLabel, comparison.missing_color]]) {
    const item = document.createElement("li");
    const swatch = document.createElement("span");
    swatch.className = "legend";
    swatch.style.backgroundColor = color;
    item.append(swatch, label);
    if (label === noDataLabel) {
      item.title = noDataHint + (swipe ? "" : " Ce gris indique les zones dans l’emprise d’étude hors du masque commun.");
    }
    legend.append(item);
  }
  const provisional = document.createElement("p");
  if (comparison.years[later].provisional.length) {
    provisional.textContent = later + " · NDVI provisoire masqué · " + comparison.years[later].provisional.join(", ");
  }
  const downloads = document.createElement("div");
  downloads.className = "actions";
  downloads.append(
    comparisonLink("GeoTIFF " + earlier, annualRaster(earlier), "niger-" + earlier + "-degradation.tif"),
    comparisonLink("GeoTIFF " + later, annualRaster(later), "niger-" + later + "-degradation.tif"),
    comparisonLink("Changements GeoTIFF", comparisonAsset(pair.raster), pair.raster),
    comparisonLink("Matrice CSV", comparisonAsset(pair.table), pair.table));
  byId("comparison-results").replaceChildren(legend, comparisonMatrix(pair, earlier, later), downloads);
  if (provisional.textContent) byId("comparison-results").prepend(provisional);
}

async function openComparison() {
  if (busy) return;
  busy = true;
  showView("comparison");
  byId("comparison-loading").hidden = false;
  byId("comparison-loading").dataset.error = "false";
  byId("comparison-loading").textContent = "Chargement des cartes comparatives…";
  byId("comparison-controls").hidden = true;
  try {
    comparison = await request("/api/national-comparison");
    if (view !== "comparison") return;
    overlay?.remove();
    noDataOverlay?.remove();
    updateComparison(true);
    byId("comparison-loading").hidden = true;
    byId("comparison-controls").hidden = false;
    const location = new URL(window.location.href);
    location.searchParams.delete("job");
    location.searchParams.set("compare", byId("comparison-pair").value);
    window.history.replaceState(null, "", location);
  } catch (error) {
    byId("comparison-loading").dataset.error = "true";
    byId("comparison-loading").textContent = error.message + " Sélectionnez à nouveau Comparaison pour réessayer.";
  } finally {
    busy = false;
  }
}
byId("comparison-pair").onchange = () => {
  updateComparison();
  const location = new URL(window.location.href);
  location.searchParams.set("compare", byId("comparison-pair").value);
  window.history.replaceState(null, "", location);
};
byId("comparison-mode").onchange = () => updateComparison();
byId("comparison-slider").oninput = clipComparison;
map?.on("move zoom zoomend resize", clipComparison);

function clearResults() {
  diagnosticContext = null;
  refreshDiagnostic();
  removeComparisonLayers();
  byId("results").replaceChildren();
  byId("result-empty").hidden = false;
  overlay?.remove();
  noDataOverlay?.remove();
  overlay = undefined;
  noDataOverlay = undefined;
  resultMapTitle = undefined;
  byId("map-heading").textContent = view === "analysis" ? "Sélection de la zone" : "Carte de la zone d’étude";
  byId("map-caption").textContent = "Zone d’étude";
}

async function follow(state, destination) {
  const url = "/api/jobs/" + state.id;
  if (destination !== "dashboard") {
    const location = new URL(window.location.href);
    location.searchParams.delete("compare");
    location.searchParams.set("job", state.id);
    window.history.replaceState(null, "", location);
  }
  byId("resume").hidden = true;
  const waiting = ["queued", "running"].includes(state.status);
  while (["queued", "running"].includes(state.status)) {
    setProgress(state.progress);
    setStatus(state.message);
    await sleep(900);
    state = await request(url);
  }
  setProgress(state.progress);
  setStatus(state.message, ["failed", "interrupted", "factors_incomplete", "blocked_compatibility"].includes(state.status));
  byId("resume").hidden = !state.can_resume || !["failed", "interrupted", "factors_incomplete"].includes(state.status);
  byId("resume").onclick = () => processJob(() => request(url + "/resume", {method: "POST"}));
  await show({...state, published: destination === "dashboard"});
  if (destination === "dashboard") monitoring = false;
  if (!waiting || view === "analysis" || view === "results") showView(destination);
  refreshHistory();
}

async function processJob(start, destination = "results") {
  if (busy) return;
  busy = true;
  byId("run").disabled = byId("historical").disabled = byId("resume").disabled = byId("source-check").disabled = true;
  setProgress(0);
  byId("resume").hidden = true;
  setStatus("Chargement de l’analyse…");
  clearResults();
  try {
    await follow(await start(), destination);
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    busy = false;
    byId("run").disabled = byId("historical").disabled = byId("source-check").disabled = !geometry;
    byId("resume").disabled = false;
  }
}

function analysisRequest(year) {
  return {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({year, geometry})};
}

async function checkSources(options) {
  const revision = zoneRevision;
  const info = await request("/api/annual-preflight", options);
  if (revision !== zoneRevision) return;
  const summary = info.ndvi_expected
    ? "Sources locales · NDVI " + info.ndvi_local + "/" + info.ndvi_expected
      + " · pluie " + info.rain_local + "/" + info.rain_expected
    : (info.season_in_cache ? "Saison repérée localement." : "Saison à rechercher au lancement.");
  const lines = [summary];
  if (info.provisional?.length) lines.push("NDVI provisoire masqué · " + info.provisional.join(", "));
  if (info.inside_static_ls === false) lines.push("Le LS90 exige le routage des bassins amont.");
  if (info.availability) lines.push(info.availability);
  lines.push(...(info.warnings || []));
  byId("source-status").dataset.error = "false";
  byId("source-status").textContent = lines.join(" · ");
}

byId("source-check").onclick = async () => {
  if (!geometry || !byId("year").reportValidity()) return;
  byId("source-check").disabled = true;
  byId("source-status").textContent = "Vérification…";
  try {
    await checkSources(analysisRequest(Number(byId("year").value)));
  } catch (error) {
    byId("source-status").dataset.error = "true";
    byId("source-status").textContent = error.message;
  } finally {
    byId("source-check").disabled = busy;
  }
};
byId("year").addEventListener("input", () => { byId("source-status").textContent = ""; });

function run(historical) {
  if (!geometry || (!historical && !byId("year").reportValidity())) return;
  processJob(async () => {
    const options = analysisRequest(historical ? 2025 : Number(byId("year").value));
    if (!historical) {
      setStatus("Vérification de l’année et de la zone…");
      await checkSources(options);
    }
    return request(historical ? "/api/historical-jobs" : "/api/jobs", options);
  });
}
byId("run").onclick = () => run(false);
byId("historical").onclick = () => run(true);
request("/api/annual-catalog").then(data => {
  for (const year of data.years) {
    const option = document.createElement("option");
    option.value = year;
    byId("available-years").append(option);
  }
  byId("catalog").textContent = data.years.length ? "Saisons en cache · " + data.years.join(", ")
    : "Aucune saison complète repérée en cache.";
  if (data.revised) byId("catalog").textContent += " Les autres années sont recherchées au lancement.";
}).catch(() => { byId("catalog").textContent = "Inventaire des archives indisponible."; });
function openJob(id, destination = "results") {
  if (!id) return;
  processJob(async () => {
    const state = await request("/api/jobs/" + id);
    return state;
  }, destination);
}

const historyLabels = {queued: "En attente", running: "En cours", complete: "Terminée",
  interrupted: "Interrompue", failed: "En échec", factors_incomplete: "Sources incomplètes",
  factors_ready: "Facteurs prêts", blocked_compatibility: "RF incompatible"};
let historyOffset = 0;

async function refreshHistory() {
  try {
    const data = await request("/api/jobs?offset=" + historyOffset);
    const select = byId("saved-job");
    select.length = 1;
    for (const job of data.jobs) {
      const date = new Date(job.created_at).toLocaleString("fr");
      select.add(new Option(job.year + " · " + date + " · " + (historyLabels[job.status] || job.status), job.id));
    }
    byId("history").hidden = !data.total;
    byId("history-feedback").hidden = Boolean(data.total);
    byId("history-feedback").textContent = "Aucune analyse enregistrée.";
    byId("history-next").hidden = historyOffset + data.jobs.length >= data.total;
    byId("history-previous").hidden = !historyOffset;
  } catch (error) {
    byId("history").hidden = true;
    byId("history-feedback").hidden = false;
    byId("history-feedback").textContent = error.message;
  }
}
byId("history-next").onclick = () => { historyOffset += 100; refreshHistory(); };
byId("history-previous").onclick = () => { historyOffset = Math.max(0, historyOffset - 100); refreshHistory(); };
byId("saved-job").onchange = event => { openJob(event.target.value); event.target.value = ""; };
refreshHistory();
const query = address.searchParams;
const previous = query.get("job");
if (["2024-2025", "2025-2026"].includes(query.get("compare"))) {
  byId("comparison-pair").value = query.get("compare");
  openComparison();
} else if (previous && /^[a-f0-9]{32}$/.test(previous)) openJob(previous);
let experimentalPDF = false;
let experimentalStudy = false;
byId("experimental").onclick = async () => {
  if (busy) return;
  busy = true;
  clearResults();
  try {
    const files = ["prediction.tif", "statistics.csv", "metadata.json"];
    if (experimentalPDF) files.push("report.pdf");
    if (experimentalStudy) files.push("facteurs-agrhymet.zip");
    await show({mode: "experimental", status: "complete", files, published: true});
    monitoring = false;
    showView("dashboard");
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    busy = false;
  }
};
request("/api/capabilities").then(data => {
  const published = Object.entries(data.national_jobs || {});
  for (const [year, id] of published) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = year;
    button.dataset.year = year;
    button.setAttribute("aria-pressed", "false");
    button.setAttribute("aria-label", "Afficher la carte " + year + " de la zone d’étude");
    button.onclick = () => openJob(id, "dashboard");
    byId("national-maps").append(button);
  }
  byId("historical").hidden = !data.historical;
  byId("experimental").hidden = !data.experimental_map;
  experimentalPDF = data.experimental_pdf;
  experimentalStudy = data.experimental_study;
  if (data.experimental_study_revised) {
    byId("experimental").textContent = "2025";
    byId("experimental").dataset.year = "2025";
    byId("experimental").setAttribute("aria-label", "Afficher la carte révisée de la zone d’étude 2025");
    byId("national-maps").insertBefore(byId("experimental"), byId("national-maps").querySelector('[data-year="2026"]'));
  } else if (experimentalStudy) {
    byId("experimental").textContent = "Afficher la carte de la zone d’étude 2025";
  }
  byId("dashboard-summary").textContent = "Sélectionnez une carte publiée.";
  if (!busy && view === "dashboard" && !query.has("job") && !query.has("compare") && published.length) {
    openJob(published.at(-1)[1], "dashboard");
  }
}).catch(error => { byId("dashboard-summary").textContent = error.message; });

for (const button of document.querySelectorAll("[data-view], [data-go]")) {
  button.onclick = () => {
    const next = button.dataset.view || button.dataset.go;
    if (next === "comparison") openComparison();
    else showView(next);
  };
}


