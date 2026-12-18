const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const definitions = new Map();
const context = {
  HTMLElement: class {},
  customElements: { get: (key) => definitions.get(key), define: (key, value) => definitions.set(key, value) },
  window: {}, console,
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname, "../custom_components/nio/static/nio-car-card.js"), "utf8") +
  "\nthis.Card=NioPanoramaCard;this.keys=ENTITY_KEYS;this.groups=PANORAMA_GROUPS;this.escape=esc;this.resolve=resolveDeviceEntities;", context);
const card = new context.Card();
card._entities = { battery: "sensor.battery", tyre_sample_time: "sensor.sample", vehicle_state: "sensor.state" };
card._hass = { states: {}, config: { time_zone: "Asia/Shanghai" }, themes: { darkMode: false } };
assert.equal(card._value("battery"), "—");
for (const state of ["unknown", "unavailable"]) {
  card._hass.states["sensor.battery"] = { state, attributes: {} };
  assert.equal(card._value("battery"), "—");
}
card._hass.states["sensor.battery"] = { state: "0", attributes: { unit_of_measurement: "%" } };
assert.equal(card._value("battery"), "0 %");
card._hass.states["sensor.battery"].state = "89";
assert.equal(card._value("battery"), "89 %");
card._hass.states["sensor.battery"].state = "unavailable";
assert.equal(card._value("battery"), "—");
card._hass.states["sensor.sample"] = { state: "2026-12-17T15:23:52.638+08:00", attributes: {} };
assert.equal(card._value("tyre_sample_time"), "12/17 15:23");
card._hass.states["sensor.state"] = { state: "parked", attributes: {} };
assert.equal(card._value("vehicle_state"), "驻车");
assert.equal(context.groups.length, 6);
assert.equal(context.escape('<img onerror="bad" src=x>'), '&lt;img onerror=&quot;bad&quot; src=x&gt;');
assert(context.keys.indexOf("cdc_connected") < context.keys.indexOf("connected"));
for (const group of context.groups) {
  for (const [key] of [...(group.rows || []), ...(group.extra || [])]) assert(context.keys.includes(key), key);
  if (group.sample) assert(context.keys.includes(group.sample));
}
let registryCalls = 0;
const hass = { callWS: async () => { registryCalls++; return [
  { device_id: "own", unique_id: "vehicle_cdc_connected", entity_id: "binary_sensor.renamed_cdc" },
  { device_id: "own", unique_id: "vehicle_connected", entity_id: "binary_sensor.renamed_cloud" },
  { device_id: "other", unique_id: "other_battery", entity_id: "sensor.other" },
]; } };
(async () => {
  const result = await context.resolve(hass, "own");
  assert.equal(result.cdc_connected, "binary_sensor.renamed_cdc");
  assert.equal(result.connected, "binary_sensor.renamed_cloud");
  assert.equal(result.battery, undefined);
  await context.resolve(hass, "own");
  assert.equal(registryCalls, 1);
  console.log("Panorama frontend contracts passed: missing/zero/expired values, timestamps, escaping, six groups, renamed entities and shared registry.");
})().catch((error) => { console.error(error); process.exitCode = 1; });
