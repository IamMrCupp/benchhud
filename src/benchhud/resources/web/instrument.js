// The instrument's look and drawing, shared by the meter, graph and instrument
// pages (#611). benchhud sends the theme with every message as CSS custom
// properties it built itself, so a theme change in Preferences shows on stream
// without reloading the source.

"use strict";

const QUANTITIES = ["voltage", "current", "power", "max_current"];
const PLACEHOLDER = "—";
const WAITING = "waiting for readings";

// Dress the page from the theme benchhud sent. Only the keys benchhud names
// are set, and only as custom properties.
function applyTheme(theme) {
  if (!theme) return;
  const root = document.documentElement;
  for (const [name, value] of Object.entries(theme.variables)) {
    if (name.startsWith("--")) root.style.setProperty(name, value);
  }
  document.body.classList.toggle("mono", Boolean(theme.mono));
  document.body.classList.toggle("layout-compact", theme.layout === "compact");
  document.body.classList.toggle("layout-strip", theme.layout !== "compact");
}

// Scale the case to fill the source it's in, keeping its shape: a source sized
// to sit beside something else (a card below it, say) gets a case exactly that
// wide (#615), and one smaller than the case shows all of it rather than let OBS
// cut it off (#611). The body's padding is kept clear on every side.
const SOURCE_MARGIN = 16;

// The case's scale as last fitted. The graph draws its canvas at this many
// pixels per CSS pixel too, or a case scaled up would stretch a small bitmap.
let caseScale = 1;

// The case last fitted, so it can be fitted again without waiting for a message.
let fitTarget = null;
let fitPlot = null;

// The graph last drawn, so a refit can draw it again at its new size.
let lastGraph = null;

// The least a graph is squeezed to, in CSS pixels, before the case scales down:
// a third of its height, which leaves room for a one-colour theme's legend line.
const MIN_PLOT = 32;

// `plot` is the graph that may give up height: in a source too short for the
// case at full width, the graph gets shorter so the case still fills the width
// (#652). Without one, or past MIN_PLOT, the whole case scales down.
function fitToSource(el, plot = null) {
  fitTarget = el;
  fitPlot = plot;
  el.style.transform = "";
  caseScale = 1;
  if (plot) plot.style.height = "";
  let box = el.getBoundingClientRect();
  if (!box.width || !box.height) return 1;
  if (plot && window.innerWidth > SOURCE_MARGIN) {
    const room = (window.innerHeight - SOURCE_MARGIN) * box.width / (window.innerWidth - SOURCE_MARGIN);
    const natural = plot.clientHeight;
    if (box.height > room && natural > MIN_PLOT) {
      plot.style.height = `${Math.max(MIN_PLOT, natural - (box.height - room)).toFixed(2)}px`;
      box = el.getBoundingClientRect();
    }
  }
  const scale = Math.min(
    (window.innerWidth - SOURCE_MARGIN) / box.width,
    (window.innerHeight - SOURCE_MARGIN) / box.height,
  );
  if (scale > 0 && Math.abs(scale - 1) > 0.001) {
    el.style.transformOrigin = "top left";
    el.style.transform = `scale(${scale.toFixed(3)})`;
    caseScale = scale;
  }
  return scale;
}

// Fit again when the source changes size, and once the 7-segment face is in.
// A first fit can run before the font has loaded and measure the case too
// narrow; filled to the source, it would then overflow it until the next
// message (#615). `document.fonts.ready` can resolve before the load has even
// started, so this asks for the face itself.
function refit() {
  if (!fitTarget) return;
  const reading = fitTarget.querySelector("[data-dmm-value]");
  if (reading) fitReading(reading);
  fitToSource(fitTarget, fitPlot);
  // The graph may have a new height, and its old bitmap would be stretched to it.
  if (lastGraph) drawGraph(lastGraph.canvas, lastGraph.data);
}

if (typeof window.addEventListener === "function") window.addEventListener("resize", refit);
if (document.fonts && typeof document.fonts.load === "function") {
  document.fonts.load('bold 34px "DSEG7"').then(refit, () => {});
}

// The unlit segments behind a value: every digit an 8, the rest kept, so the
// ghost lines up with the lit digits in the 7-segment face.
function ghostOf(value) {
  return value.replace(/[0-9]/g, "8").replace(/[-—]/g, "8");
}

// Fill a `.digits` element (a `.ghost` and a `.lit` span) with a value.
function setDigits(el, value) {
  const shown = value || PLACEHOLDER;
  el.querySelector(".lit").textContent = shown;
  el.querySelector(".ghost").textContent = shown === PLACEHOLDER ? "" : ghostOf(shown);
}

// Draw a reading wider than its room smaller, so the case never changes size
// with it (#652). offsetWidth is the laid-out width, whatever the transform.
function fitReading(el) {
  const room = el.querySelector(".room").offsetWidth;
  const lit = el.querySelector(".lit");
  const wide = lit.offsetWidth;
  const transform = room > 0 && wide > room ? `scale(${(room / wide).toFixed(3)})` : "";
  lit.style.transform = transform;
  el.querySelector(".ghost").style.transform = transform;
}

// "DMM" and the meter's mode, or just "DMM" when it reports none (no reading,
// or an error). Matches dmm_label in benchhud.overlay.instrument.
function dmmLabel(mode) {
  return mode && mode !== "DMM" ? `DMM ${mode}` : "DMM";
}

// The meter half: the DMM line and the four PSU readouts.
function renderMeter(root, data) {
  const r = data ? data.readout : null;
  root.querySelector("[data-dmm-mode]").textContent = dmmLabel(r ? r.dmm_mode : "");
  const reading = root.querySelector("[data-dmm-value]");
  setDigits(reading, r ? r.dmm_value : PLACEHOLDER);
  fitReading(reading);
  root.querySelector("[data-dmm-unit]").textContent = r ? r.dmm_unit : "";
  for (const q of QUANTITIES) {
    setDigits(root.querySelector(`[data-q="${q}"]`), r ? r[q] : PLACEHOLDER);
  }
}

function formatValue(value, unit) {
  if (value === null || value === undefined) return PLACEHOLDER;
  return `${value.toFixed(unit === "A" ? 3 : 2)} ${unit}`;
}

// The legend: each series' letter in its colour, with its live value unless
// the page shows the readouts right above it (`labelsOnly`).
function renderLegend(legend, data, labelsOnly) {
  const series = data ? data.series : [];
  legend.replaceChildren(...series.map((s, i) => {
    const span = document.createElement("span");
    span.style.color = s.colour;
    span.style.opacity = s.style ? s.style.alpha : 1;
    if (s.style && s.style.dash.length) span.classList.add("dashed");
    span.textContent = labelsOnly
      ? s.label
      : `${s.label} ${formatValue(data.latest ? data.latest[i] : null, s.unit)}`;
    return span;
  }));
}

function cssVar(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

// The trend: grid, the known-good curve (#263), then V, A, W. Each line is
// already normalised (x, y in 0..1, its own vertical range).
function drawGraph(canvas, data) {
  lastGraph = { canvas, data };
  const ratio = (window.devicePixelRatio || 1) * Math.max(1, caseScale);
  const w = canvas.clientWidth, h = canvas.clientHeight;
  canvas.width = Math.round(w * ratio);
  canvas.height = Math.round(h * ratio);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, w, h);

  ctx.strokeStyle = (data && data.theme && data.theme.grid) || cssVar("--grid", "rgba(255,255,255,0.1)");
  ctx.lineWidth = 1;
  for (let i = 1; i < 4; i++) {
    const y = Math.round((h * i) / 4) + 0.5;
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
  }
  for (let i = 1; i < 6; i++) {
    const x = Math.round((w * i) / 6) + 0.5;
    ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke();
  }

  const series = data ? data.series : [];
  const drawable = series.filter((s) => s.points.length >= 2);
  if (!drawable.length) {
    ctx.fillStyle = cssVar("--caption", "#8b93a1");
    ctx.font = "bold 12px sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(WAITING, w / 2, h / 2);
    return;
  }
  const at = ([x, y]) => [x * w, (1 - y) * (h - 6) + 3];
  const path = (points) => {
    ctx.beginPath();
    points.forEach((p, i) => {
      const [px, py] = at(p);
      if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
    });
    ctx.stroke();
  };
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  const reference = (data && data.reference) || [];
  if (reference.length >= 2) {
    ctx.strokeStyle = cssVar("--caption", "#8a93a3");
    ctx.lineWidth = 1.5;
    ctx.setLineDash([6, 4]);
    path(reference);
    ctx.setLineDash([]);
  }
  const glow = data && data.theme ? data.theme.glow : 0;
  for (const s of drawable) {
    const style = s.style || { width: 1, dash: [], alpha: 1 };
    const width = 1.8 * style.width;
    ctx.strokeStyle = s.colour;
    ctx.globalAlpha = style.alpha;
    ctx.lineWidth = width;
    ctx.setLineDash(style.dash.map((d) => d * width));
    // Flat ends on a dashed line: round caps eat the gaps that let a line
    // underneath show through (#612).
    ctx.lineCap = style.dash.length ? "butt" : "round";
    ctx.shadowColor = s.colour;
    ctx.shadowBlur = 6 * glow;
    path(s.points);
  }
  ctx.globalAlpha = 1;
  ctx.shadowBlur = 0;
  ctx.setLineDash([]);
}
