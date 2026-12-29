// Runs instrument.js (#611) against small stand-ins for the DOM and a canvas,
// then prints what it did as JSON. Usage: node instrument_harness.js SCRIPT SCENARIO
"use strict";

const fs = require("fs");
const vm = require("vm");

const [script, scenarioFile] = process.argv.slice(2);
const scenario = JSON.parse(fs.readFileSync(scenarioFile, "utf8"));

const properties = {};
const classes = new Set();

function element(extra = {}) {
  const el = {
    textContent: "",
    style: {},
    children: [],
    classes: new Set(),
    classList: {
      add(name) { el.classes.add(name); },
      toggle(name, on) { if (on) el.classes.add(name); else el.classes.delete(name); },
    },
    replaceChildren(...kids) { el.children = kids; },
    querySelector(selector) { return (el.parts || {})[selector] || null; },
    ...extra,
  };
  return el;
}

function digitsElement() {
  return element({ parts: { ".lit": element(), ".ghost": element() } });
}

const calls = [];
function context() {
  const ctx = { globalAlpha: 1, lineWidth: 1, shadowBlur: 0 };
  for (const name of ["setTransform", "clearRect", "beginPath", "moveTo", "lineTo", "fillText"]) {
    ctx[name] = () => {};
  }
  ctx.setLineDash = (dash) => { ctx.dash = dash; };
  ctx.stroke = () => calls.push({
    stroke: ctx.strokeStyle, width: ctx.lineWidth, alpha: ctx.globalAlpha,
    dash: ctx.dash || [], blur: ctx.shadowBlur, cap: ctx.lineCap,
  });
  return ctx;
}

// The page's listeners: what it asked to hear about, so a scenario can fire them.
const hooks = { resize: null, fontLoaded: null, fontAsked: null };

const sandbox = {
  console,
  window: {
    devicePixelRatio: 1,
    innerWidth: 0,
    innerHeight: 0,
    addEventListener(name, fn) { if (name === "resize") hooks.resize = fn; },
  },
  document: {
    createElement: () => element(),
    documentElement: { style: { setProperty(name, value) { properties[name] = value; } } },
    fonts: {
      load(spec) { hooks.fontAsked = spec; return { then(ok) { hooks.fontLoaded = ok; } }; },
    },
    body: { classList: {
      toggle(name, on) { if (on) classes.add(name); else classes.delete(name); },
    } },
  },
  getComputedStyle: () => ({ getPropertyValue: () => "" }),
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(script, "utf8"), sandbox);

const out = {};
if (scenario.theme !== undefined) {
  vm.runInContext("applyTheme", sandbox)(scenario.theme);
  out.properties = properties;
  out.classes = [...classes].sort();
}
if (scenario.ghosts) {
  out.ghosts = scenario.ghosts.map((v) => vm.runInContext("ghostOf", sandbox)(v));
}
if (scenario.dmmLabels) {
  out.dmmLabels = scenario.dmmLabels.map((m) => vm.runInContext("dmmLabel", sandbox)(m));
}
if (scenario.digits !== undefined) {
  const el = digitsElement();
  vm.runInContext("setDigits", sandbox)(el, scenario.digits);
  out.digits = { lit: el.parts[".lit"].textContent, ghost: el.parts[".ghost"].textContent };
}
if (scenario.legend) {
  const legend = element();
  vm.runInContext("renderLegend", sandbox)(legend, scenario.legend.data, scenario.legend.labelsOnly);
  out.legend = legend.children.map((c) => ({
    text: c.textContent, colour: c.style.color, opacity: c.style.opacity, dashed: c.classes.has("dashed"),
  }));
}
if (scenario.graph !== undefined) {
  const canvas = { clientWidth: 300, clientHeight: 100, getContext: context };
  vm.runInContext("drawGraph", sandbox)(canvas, scenario.graph);
  out.strokes = calls;
}
if (scenario.fit) {
  sandbox.window.innerWidth = scenario.fit.source[0];
  sandbox.window.innerHeight = scenario.fit.source[1];
  const [w, h] = scenario.fit.natural;
  const el = element({
    getBoundingClientRect() { return el.style.transform ? { width: 0, height: 0 } : { width: w, height: h }; },
  });
  el.style.transform = "scale(0.5)"; // left over from a smaller source
  out.fit = { scale: vm.runInContext("fitToSource", sandbox)(el), transform: el.style.transform };
}
if (scenario.fitThenGraph) {
  const f = scenario.fitThenGraph;
  sandbox.window.innerWidth = f.source[0];
  sandbox.window.innerHeight = f.source[1];
  const el = element({
    getBoundingClientRect() { return el.style.transform ? { width: 0, height: 0 } : { width: f.natural[0], height: f.natural[1] }; },
  });
  vm.runInContext("fitToSource", sandbox)(el);
  const canvas = { clientWidth: 300, clientHeight: 100, getContext: context };
  vm.runInContext("drawGraph", sandbox)(canvas, f.graph);
  out.canvas = { width: canvas.width, height: canvas.height };
}
if (scenario.refit) {
  // Fitted while the font is missing, then the case grows when it arrives.
  const f = scenario.refit;
  sandbox.window.innerWidth = f.source[0];
  sandbox.window.innerHeight = f.source[1];
  let natural = f.before;
  const el = element({
    getBoundingClientRect() { return el.style.transform ? { width: 0, height: 0 } : { width: natural[0], height: natural[1] }; },
  });
  vm.runInContext("fitToSource", sandbox)(el);
  out.refit = { asked: hooks.fontAsked, first: el.style.transform };
  natural = f.after;
  hooks.fontLoaded();
  out.refit.afterFont = el.style.transform;
  sandbox.window.innerWidth = f.resized[0];
  sandbox.window.innerHeight = f.resized[1];
  hooks.resize();
  out.refit.afterResize = el.style.transform;
}
if (scenario.fitWithPlot) {
  // A case whose height is the graph's plus `rest`, as the real one's is.
  const f = scenario.fitWithPlot;
  const plot = element();
  Object.defineProperty(plot, "clientHeight", { get: () => parseFloat(plot.style.height) || f.plot });
  const el = element({
    getBoundingClientRect() { return { width: f.width, height: f.rest + plot.clientHeight }; },
  });
  out.fitWithPlot = f.sources.map(([w, h]) => {
    sandbox.window.innerWidth = w;
    sandbox.window.innerHeight = h;
    const scale = vm.runInContext("fitToSource", sandbox)(el, plot);
    return { scale, plot: plot.clientHeight };
  });
  if (f.graph) {
    // Drawn, then the source changes under it with no new message.
    const canvas = plot;
    canvas.clientWidth = 300;
    canvas.getContext = context;
    vm.runInContext("drawGraph", sandbox)(canvas, f.graph);
    [sandbox.window.innerWidth, sandbox.window.innerHeight] = f.resized;
    hooks.resize();
    const ratio = Math.max(1, vm.runInContext("caseScale", sandbox));
    out.resized = { plot: plot.clientHeight, bitmap: canvas.height, expected: Math.round(plot.clientHeight * ratio) };
  }
}
if (scenario.readings) {
  const parts = { ".room": element({ offsetWidth: scenario.readings.room }), ".lit": element(), ".ghost": element() };
  const el = element({ parts });
  out.readings = scenario.readings.widths.map((width) => {
    parts[".lit"].offsetWidth = width;
    vm.runInContext("fitReading", sandbox)(el);
    return [parts[".lit"].style.transform, parts[".ghost"].style.transform];
  });
}
if (scenario.meter) {
  // renderMeter end to end, with a reading laid out `lit` wide in `room`.
  const digits = () => element({ parts: { ".lit": element({ offsetWidth: scenario.meter.lit }), ".ghost": element(), ".room": element({ offsetWidth: scenario.meter.room }) } });
  const parts = { "[data-dmm-mode]": element(), "[data-dmm-value]": digits(), "[data-dmm-unit]": element() };
  for (const q of ["voltage", "current", "power", "max_current"]) parts[`[data-q="${q}"]`] = digits();
  vm.runInContext("renderMeter", sandbox)(element({ parts }), { readout: scenario.meter.readout });
  out.meter = parts["[data-dmm-value]"].parts[".lit"].style.transform;
}
process.stdout.write(JSON.stringify(out));
