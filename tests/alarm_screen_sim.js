// Runs the watch's alarm screen (watch/src/pilog.alarm.js) on a fake clock and a fake watch, for
// test_watch_alarm.py. Times in and out are seconds from the alarm time.
//   node alarm_screen_sim.js screen <pilog.alarm.js> '<scenario json>'
//     scenario: load (when the Pi's command loads the screen), alarmFile (the alarm time in pilog.alarm.json:
//     seconds from the real alarm, or null for no file), awakeFile ({t, at}, both seconds from the alarm),
//     press (the button), stop (a load() from outside, as the Pi's "stop" does), fullStorage (writes throw)
//   node alarm_screen_sim.js command '<json: js, pla, source, now, fullStorage>'
//     runs one line of the logger's JS as the watch's console would
const fs = require("fs"), vm = require("vm");
const ALARM = 1800000600;

function screen(src, sc) {
  let now, seq = 1, timers = {}, left = null, on = null, kill = null, ui = null;
  const files = {}, out = { pulses: [], buzzes: [], sent: [] };
  const rel = () => (now - ALARM * 1000) / 1000;
  if (sc.alarmFile !== null) files["pilog.alarm.json"] = { at: ALARM + (sc.alarmFile || 0) };
  if (sc.awakeFile) {
    files["pilog.awake.json"] = { t: ALARM + sc.awakeFile.t };
    if (sc.awakeFile.at !== undefined) files["pilog.awake.json"].at = ALARM + sc.awakeFile.at;
  }
  const add = (f, ms, every, args) => { const id = seq++; timers[id] = { f, t: now + (ms || 0), every, args }; return id; };
  const clear = (id) => { if (id === undefined) throw new Error("cleared every timer"); delete timers[id]; };
  const motor = (duty) => {
    if (on) out.pulses.push([on.t, on.duty, Math.round((rel() - on.t) * 1000)]);
    on = duty ? { t: rel(), duty } : null;
  };
  const g = new Proxy({}, { get: () => () => g });
  const sandbox = {
    Date: class extends Date { constructor(...a) { if (a.length) super(...a); else super(now); } static now() { return now; } },
    setTimeout: (f, ms, ...args) => add(f, ms, 0, args),
    setInterval: (f, ms) => add(f, ms, ms, []),
    clearTimeout: clear, clearInterval: clear,
    analogWrite: (pin, duty) => motor(duty),
    digitalWrite: (pin, value) => motor(value),
    D19: "D19", g, Math,
    require: () => ({
      readJSON: (name) => files[name],
      writeJSON: (name, value) => { if (sc.fullStorage) throw new Error("Unable to find or create file"); files[name] = value; },
    }),
    Bangle: {
      setLCDPower() {}, setLCDTimeout() {}, setUI: (o) => { ui = o; },
      buzz: (ms) => { out.buzzes.push(rel()); return { then: (f) => add(f, ms, 0, []) }; },
    },
    E: { on: (event, f) => { if (event === "kill") kill = f; } },
    NRF: { getSecurityStatus: () => ({ connected: true }) },
    Bluetooth: { println: (line) => out.sent.push(line) },
    load: () => { left = rel(); timers = {}; },
  };
  const other = add(() => {}, 3600000, 3600000, []);  // someone else's timer, e.g. the boot logger's
  now = (ALARM + sc.load) * 1000;
  timers[other].t += now;
  vm.runInNewContext(src, sandbox);
  const outside = [["press", () => ui.btn()], ["stop", () => { if (kill) kill(); sandbox.load(); }]]
    .filter(([name]) => sc[name] !== undefined).map(([name, f]) => ({ t: (ALARM + sc[name]) * 1000, f }));
  while (left === null) {
    const due = Object.entries(timers).filter(([id]) => +id !== other).sort((a, b) => a[1].t - b[1].t)[0];
    const next = outside[0] && (!due || outside[0].t < due[1].t) ? outside.shift() : null;
    if (next) { now = next.t; next.f(); continue; }
    if (!due || due[1].t > (ALARM + 1200) * 1000) break;
    const [id, timer] = due;
    now = timer.t;
    if (timer.every) timer.t += timer.every; else delete timers[id];
    timer.f(...timer.args);
  }
  out.left = left;
  out.motorLeftOn = on !== null;
  out.othersTimerKept = other in timers || left !== null;
  out.pla = sandbox.PLA;
  out.awakeFile = files["pilog.awake.json"] || null;
  return out;
}

function command(c) {
  const out = { loaded: null, wrote: null };
  const sandbox = {
    Date: { now: () => (ALARM + c.now) * 1000 },
    require: () => ({
      read: (name, offset, length) => (c.source === null ? undefined : c.source.substr(offset, length)),
      writeJSON: (name, value) => { if (c.fullStorage) throw new Error("Unable to find or create file"); out.wrote = value; },
    }),
    load: (name) => { out.loaded = name === undefined ? "clock" : name; },
  };
  sandbox.global = sandbox;
  if (c.pla !== undefined) sandbox.PLA = c.pla;
  vm.runInNewContext(c.js.replace("\x10", ""), sandbox);
  return out;
}

const mode = process.argv[2];
const result = mode === "screen"
  ? screen(fs.readFileSync(process.argv[3], "utf8"), JSON.parse(process.argv[4]))
  : command(JSON.parse(process.argv[3]));
console.log(JSON.stringify(result));
